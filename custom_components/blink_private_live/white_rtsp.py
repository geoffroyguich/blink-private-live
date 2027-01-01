"""Read an explicitly offered White RTSPS session on an already verified TLS stream.

The caller owns admission, TLS, deadlines, cancellation and closing. This module
has no socket opener. Both control messages and media stay on the supplied pair.
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

from .relay import StreamFailed

_BAD_REPLY = "RTSP response was malformed"
_BAD_MEDIA = "RTSP video was not MPEG-TS over RTP"
_BAD_TRACK = "RTSP video track was not usable on this connection"
_TRANSPORT = "RTP/AVP/TCP;unicast;interleaved=0-1"


def _address(url: str):
    if not re.fullmatch(r"[!-~]{1,4096}", url) or "\\" in url or "#" in url:
        raise StreamFailed(_BAD_TRACK)
    parts = urlsplit(url)
    if not parts.hostname or parts.username is not None or parts.port == 0:
        raise StreamFailed(_BAD_TRACK)
    return parts


def _track(base: str, control: str) -> str:
    """Resolve one video control on the admitted server. Ignore SDP network addresses."""
    if control in ("", "*"):
        return base
    origin = _address(base)
    if control.startswith(("rtsp://", "rtsps://")):
        target = _address(control)
        if target.hostname != origin.hostname or target.port != origin.port:
            raise StreamFailed(_BAD_TRACK)
        return origin._replace(path=target.path, query=target.query).geturl()
    if not re.fullmatch(r"[a-zA-Z0-9_./=~-]{1,512}", control) or control.startswith("//"):
        raise StreamFailed(_BAD_TRACK)
    if ".." in control.split("/"):
        raise StreamFailed(_BAD_TRACK)
    path = control if control.startswith("/") else origin.path.rstrip("/") + "/" + control
    return origin._replace(path=path).geturl()


def _video_uri(uri: str, body: bytes) -> str:
    """Accept the static MPEG-TS RTP payload type 33 on the advertised video track."""
    video = found = False
    control = ""
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith(b"m="):
            fields = line.split()
            video = (
                len(fields) >= 4
                and fields[0] == b"m=video"
                and fields[1].isdigit()
                and fields[2] in (b"RTP/AVP", b"RTP/AVP/TCP")
                and b"33" in fields[3:]
            )
            if video and found:
                raise StreamFailed(_BAD_TRACK)
            found |= video
        elif video and line.startswith(b"a=control:"):
            if control:
                raise StreamFailed(_BAD_TRACK)
            control = line[10:].strip().decode("ascii")
        elif video and line.lower().startswith(b"a=rtpmap:"):
            fields = line[9:].split()
            if fields[:1] == [b"33"] and [part.upper() for part in fields[1:]] != [b"MP2T/90000"]:
                raise StreamFailed(_BAD_MEDIA)
    if not found:
        raise StreamFailed(_BAD_MEDIA)
    return _track(uri, control)


def _video(packet: bytes) -> bytes:
    """Remove RTPv2 header, contributing sources, optional extension and padding."""
    end = len(packet)
    if end < 12 or packet[0] >> 6 != 2 or packet[1] & 127 != 33:
        raise StreamFailed(_BAD_MEDIA)
    start = 12 + 4 * (packet[0] & 15)
    if packet[0] & 0x10:
        if start + 4 > end:
            raise StreamFailed(_BAD_MEDIA)
        words = int.from_bytes(packet[start + 2 : start + 4], "big")
        start += 4 + 4 * words
    if packet[0] & 0x20:
        if not packet[-1]:
            raise StreamFailed(_BAD_MEDIA)
        end -= packet[-1]
    if end <= start or (end - start) % 188 or any(packet[i] != 0x47 for i in range(start, end, 188)):
        raise StreamFailed(_BAD_MEDIA)
    return packet[start:end]


async def _reply(reader, sequence: int):
    # The initial R has already been consumed to distinguish a reply from media.
    header = b"R" + await reader.readuntil(b"\r\n\r\n")
    if len(header) > 16384:
        raise StreamFailed(_BAD_REPLY)
    lines = header[:-4].split(b"\r\n")
    status = re.fullmatch(rb"RTSP/1\.0 ([1-5][0-9]{2})(?: [^\r\n]*)?", lines[0])
    if not status:
        raise StreamFailed(_BAD_REPLY)
    fields = {}
    for line in lines[1:]:
        name, colon, value = line.partition(b":")
        name = name.lower()
        if not colon or not re.fullmatch(rb"[a-z0-9_-]+", name) or name == b"transfer-encoding":
            raise StreamFailed(_BAD_REPLY)
        if name in (b"content-length", b"content-type", b"session", b"transport", b"cseq"):
            if name in fields:
                raise StreamFailed(_BAD_REPLY)
            fields[name] = value.strip()
    # A single request is outstanding. Some Blink relays always report CSeq 1.
    if fields.get(b"cseq") not in (b"1", str(sequence).encode()):
        raise StreamFailed(_BAD_REPLY)
    size = fields.get(b"content-length", b"0")
    if not re.fullmatch(rb"\d{1,5}", size) or int(size) > 32768:
        raise StreamFailed(_BAD_REPLY)
    return int(status[1]), fields, int(size)


def _session(fields: dict[bytes, bytes]) -> str:
    if b"transport" in fields:
        transport = fields[b"transport"].lower().split(b";")
        options = [option.strip() for option in transport[1:]]
        pairs = [option for option in options if option.startswith(b"interleaved=")]
        if transport[0].strip() != b"rtp/avp/tcp" or b"multicast" in options or pairs != [b"interleaved=0-1"]:
            raise StreamFailed("RTSP server did not agree to interleaved video")
    if b"session" not in fields:
        return ""
    value = fields[b"session"].split(b";", 1)[0].strip()
    if not re.fullmatch(rb"[A-Za-z0-9_.+~-]{1,256}", value):
        raise StreamFailed(_BAD_REPLY)
    return "Session: " + value.decode("ascii") + "\r\n"


async def play(reader, writer, uri: str, deliver, note):
    """Run one RTSP handshake, then deliver TS until clean EOF or cancellation."""
    try:
        if _address(uri).scheme != "rtsps":
            raise StreamFailed(_BAD_TRACK)
        track = uri
        session = ""
        received = False
        for seq, method in enumerate(("OPTIONS", "DESCRIBE", "SETUP", "PLAY", None), 1):
            if method:
                target = track if method == "SETUP" else uri
                extra = {
                    "OPTIONS": "",
                    "DESCRIBE": "Accept: application/sdp\r\n",
                    "SETUP": f"Transport: {_TRANSPORT}\r\n",
                    "PLAY": session,
                }[method]
                note(f"RTSP {method}")
                request = f"{method} {target} RTSP/1.0\r\nCSeq: {seq}\r\n{extra}\r\n"
                writer.write(request.encode("ascii"))
                await writer.drain()
            # Even before PLAY's response, a complete media frame can appear
            # wherever the next RTSP response would otherwise begin.
            while True:
                first = await reader.read(1)
                if not first:
                    if not method and received:
                        return
                    raise StreamFailed("RTSP connection ended before playback")
                if first == b"R" and method:
                    break
                if first != b"$" or seq < 3:
                    raise StreamFailed(_BAD_REPLY)
                frame = await reader.readexactly(3)
                size = int.from_bytes(frame[1:], "big")
                if not size or frame[0] > 1:
                    raise StreamFailed(_BAD_MEDIA)
                data = await reader.readexactly(size)
                if frame[0] == 0:  # Channel 1 is RTCP.
                    await deliver(_video(data))
                    received = True
                await asyncio.sleep(0)
            status, headers, length = await _reply(reader, seq)
            note(f"RTSP {method} {status}")
            if status != 200:
                raise StreamFailed(f"RTSP {method} returned status {status}")
            body = await reader.readexactly(length)
            if method == "DESCRIBE":
                mime = headers.get(b"content-type", b"application/sdp").split(b";", 1)[0]
                if mime.strip().lower() != b"application/sdp":
                    raise StreamFailed(_BAD_TRACK)
                track = _video_uri(uri, body)
            elif method == "SETUP":
                session = _session(headers)
    except StreamFailed:
        raise
    except asyncio.IncompleteReadError:
        raise StreamFailed("RTSP message was cut short") from None
    except (ValueError, asyncio.LimitOverrunError):
        raise StreamFailed(_BAD_REPLY) from None
    except OSError:
        raise StreamFailed("RTSP connection was interrupted") from None
