"""In-memory RTSP tests. No connections, Home Assistant or credentials."""

import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path

_package = types.ModuleType("white_rtsp_under_test")
_package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
sys.modules[_package.__name__] = _package
rtsp = importlib.import_module(_package.__name__ + ".white_rtsp")

URI = "rtsps://unit.invalid:443/private-path?blinkRTSP=true"
SDP = b"v=0\r\nm=video 0 RTP/AVP 33\r\na=rtpmap:33 MP2T/90000\r\n"
TS = b"\x47" + bytes(187)
RTP = bytes([128, 33]) + bytes(10)


def reply(body=b"", extra=b"", seq=1, status=200):
    return (f"RTSP/1.0 {status} private-message\r\nCSeq: {seq}\r\nContent-Length: {len(body)}\r\n"
            .encode() + extra + b"\r\n" + body)


def frame(packet=RTP + TS, channel=0):
    return b"$" + bytes([channel]) + len(packet).to_bytes(2, "big") + packet


class Writer:
    def __init__(self):
        self.requests = []

    def write(self, payload):
        self.requests.append(payload)

    async def drain(self):
        await asyncio.sleep(0)


class WhiteTests(unittest.IsolatedAsyncioTestCase):
    async def play(self, data, uri=URI):
        self.output, self.notes = [], []
        self.writer = Writer()
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()

        async def deliver(payload):
            self.output.append(payload)

        await rtsp.play(reader, self.writer, uri, deliver, self.notes.append)

    async def rejected(self, data, uri=URI):
        with self.assertRaises(rtsp.StreamFailed) as caught:
            await self.play(data, uri)
        self.assertEqual(self.output, [])
        report = str(caught.exception) + repr(self.notes)
        for secret in ("private", "unit.invalid", "blinkRTSP"):
            self.assertNotIn(secret, report)

    async def test_fixed_cseq_early_video_no_session_or_transport(self):
        await self.play(reply() + reply(SDP) + frame() + reply() + frame(b"rtcp", 1)
                        + frame(RTP + TS * 2) + reply() + frame())
        self.assertEqual(self.output, [TS, TS * 2, TS])
        self.assertEqual(self.notes[-1], "RTSP PLAY 200")
        methods = ("OPTIONS", "DESCRIBE", "SETUP", "PLAY")
        for i, method in enumerate(methods, 1):
            request = self.writer.requests[i - 1]
            self.assertTrue(request.startswith(f"{method} {URI} RTSP/1.0\r\nCSeq: {i}\r\n".encode()))
            self.assertNotIn(b"Session:", request)
        self.assertIn(b"Accept: application/sdp", self.writer.requests[1])
        self.assertIn(b"RTP/AVP/TCP;unicast;interleaved=0-1", self.writer.requests[2])

    async def test_session_relative_track_extension_padding_and_marker(self):
        body = SDP + b"a=control:trackID=0\r\nm=audio 0 RTP/AVP 0\r\na=control:unused\r\n"
        setup = b"Session: private-session;timeout=30\r\nTransport: RTP/AVP/TCP;interleaved=0-1\r\n"
        packet = bytes([0xB1, 0xA1]) + bytes(14) + b"\x00\x00\x00\x01" + bytes(4) + TS + b"\0\x02"
        await self.play(reply() + reply(body, seq=2) + reply(extra=setup, seq=3)
                        + reply(seq=4) + frame(packet))
        self.assertEqual(self.output, [TS])
        self.assertIn(b"/private-path/trackID=0?blinkRTSP=true ", self.writer.requests[2])
        self.assertIn(b"Session: private-session\r\n", self.writer.requests[3])
        self.assertNotIn("private", repr(self.notes))

    async def test_bad_description_and_external_control(self):
        for body in (b"", SDP.replace(b"33", b"96"), SDP.replace(b"MP2T", b"H264"),
                     SDP + b"a=control:rtsps://other.invalid:443/private-path\r\n",
                     SDP + b"a=control://other.invalid/private-path\r\n",
                     SDP + b"a=control:../private-path\r\n"):
            await self.rejected(reply() + reply(body))
            self.assertEqual(len(self.writer.requests), 2)

    async def test_no_redirect_or_authentication(self):
        for status in (302, 401, 403, 404):
            await self.rejected(reply(status=status, extra=b"Location: rtsps://private.invalid/\r\n"))
            self.assertEqual(len(self.writer.requests), 1)
            self.assertEqual(self.notes[-1], f"RTSP OPTIONS {status}")

    async def test_bad_session_and_transport(self):
        for header in (b"Session: private\ninjection\r\n", b"Transport: RTP/AVP;unicast\r\n",
                       b"Transport: RTP/AVP/TCP;interleaved=2-3\r\n"):
            await self.rejected(reply() + reply(SDP) + reply(extra=header))
            self.assertEqual(len(self.writer.requests), 3)

    async def test_bad_replies(self):
        for data in (reply(seq=2), reply(extra=b"Content-Length: 9\r\n"),
                     reply(extra=b"Name: " + b"x" * 17000 + b"\r\n"), reply(b"x" * 32769),
                     b"RTSP/1.0 200", b"private", reply() + reply(SDP)[:-8]):
            await self.rejected(data)

    async def test_bad_media_and_eof(self):
        ready = reply() + reply(SDP) + reply() + reply()
        for bad in (b"", frame()[:-1], frame(channel=2), frame(b"x"), frame(RTP + TS[:-1]),
                    frame(RTP + TS + bytes(188)), frame(RTP + bytes(188)),
                    frame(b"\x80\x60" + bytes(10) + TS), frame(bytes(12) + TS),
                    frame(b"\xa0\x21" + bytes(10) + TS), frame(b"\x90\x21" + bytes(10))):
            await self.rejected(ready + bad)

    async def test_reject_invalid_request_uri_before_write(self):
        for url in (URI.replace("rtsps:", "rtsp:"), URI.replace("unit", "private@unit"),
                    URI + "\r\nprivate", URI + "#private"):
            await self.rejected(b"", uri=url)
            self.assertFalse(self.writer.requests)

    async def test_cancellation_is_propagated(self):
        task = asyncio.create_task(rtsp.play(asyncio.StreamReader(), Writer(), URI, None, lambda _: None))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
