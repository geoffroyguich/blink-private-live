"""Blink live view through Home Assistant's BlinkPy, with its gaps closed.

Home Assistant 2026.12 ships BlinkPy 0.25.9, whose live stream

* signs in to Blink's video server with an empty token. BlinkPy 0.26.0 sends
  the token Blink hands out with every live view, as the Blink app does, and
  its notes say that the video servers ask for it. (In December 2026 four real
  cameras played without it; a fifth played neither without it nor with it.);
* reads with ``StreamReader.read()``, which may return less than was asked for,
  and then gives up on a healthy stream (also fixed in BlinkPy 0.26.0);
* notices that Blink dropped a live view only at its next status poll, up to
  15 s later, and logs the drop as a traceback;
* tells Blink that the live view is over as soon as one status answer is not the
  expected one, while the video may still be playing (all BlinkPy versions);
* logs an HTTP 404 answer to the closing "done" request as a connection error;
* never checks who is at the other end of the video connection (all BlinkPy
  versions switch the certificate check off), so that whoever answers at the
  address is sent the sign-in. From 0.26 on that sign-in carries the live-view
  token.

This module closes those gaps for this integration only, by subclassing
BlinkPy's stream. BlinkPy itself and Home Assistant's Blink integration are not
modified, and the subclass behaves the same on BlinkPy 0.25.9, 0.26 and 0.27.

What this module puts into the log or into an entity attribute is assembled
from fixed phrases, timings, counts and code numbers. Text supplied by a server
is never copied, and neither is an address, a serial number, an id or a token.
Where a word of Blink's is reported (a field name, a command state, a message
type), it is reported only if it is on a list in this file, and then in this
file's own spelling; anything else is counted or called "unlisted".
One value is worked out from what a video server presents: the first 16 digits
of the SHA-256 fingerprint of a certificate that is not the expected one. It
names that certificate and says nothing about the account or the camera.

Two lines are made of each live view. describe() says how it went.
diagnose() says what Blink's answer and its video server looked like, in the
same form for a camera that plays and for one that does not, so that the two
can be laid side by side.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import re
import socket
import ssl
import time
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlsplit

from blinkpy import api
from blinkpy.livestream import BlinkLiveStream

from .blink_certificate import (
    BLINK_CERTIFICATE_DER,
    BLINK_CERTIFICATE_NOT_AFTER,
    BLINK_CERTIFICATE_NOT_BEFORE,
    BLINK_CERTIFICATE_SHA256,
    LISTED_CERTIFICATE_SHA256,
)
from .relay import StreamFailed, StreamRefused, StreamUnsupported
from . import white_relay, white_rtsp

_LOGGER = logging.getLogger(__name__)

FRAME_HEADER_BYTES = 9  # message type (1), sequence (4), payload length (4)
SIGN_IN_BYTES = 122  # BlinkPy's sign-in packet
TOKEN_LENGTH_AT = 30  # 4-byte length of the token field, always 64
TOKEN_AT = 34
TOKEN_BYTES = 64
MAX_PAYLOAD_BYTES = 1 << 20  # video frames are a few hundred bytes; this is a sanity limit
VIDEO = 0x00
ACCEPTED = 0x06  # sent by the video server once it has taken the sign-in, before any video
TS_SYNC = 0x47
STATUS_OK = 908  # Blink's "command succeeded"
DEFAULT_POLL_SECONDS = 15.0
MAX_DONE_ATTEMPTS = 2  # the closing request is made once, and once more if it got no reply
DONE_SECONDS = 5.0  # how long one closing request may take
DONE_RETRY_PAUSE = 0.5  # before the second one
VIDEO_PORT = 443  # standard IMMIS path. White's separate routes have their own rules.
BLINK_DOMAIN = "immedia-semi.com"  # a video server named by host name has to be under it
RESOLVE_SECONDS = 5.0  # for looking such a name up
CONNECT_SECONDS = 5.0  # for one address to take the connection, handshake included
MAX_ADDRESSES = 4  # of a host name's addresses, how many are tried
LAST_LOOK_SECONDS = 3.0  # for one status question after a live view that showed nothing

# The names under which Blink's answer may carry a value, in BlinkPy 0.26's order.
TOKEN_KEYS = ("liveview_token", "liveViewToken", "token")
COMMAND_KEYS = ("command_id", "commandId")
INTERVAL_KEYS = ("polling_interval", "pollingIntervalInSeconds")

# Labels from Blink that may appear in a report. Anything else is "unlisted".
KNOWN_MODELS = frozenset(
    {"white", "xt", "xt2", "catalina", "sedona", "hawk", "owl", "lotus", "superior", "mini", "doorbell"}
)
KNOWN_TRANSPORTS = frozenset({"immis", "rtsps", "rtsp"})

# What a video server has to do before anything is sent to it (VIDEO_SERVER_CHECK).
CHECK_REQUIRE = "require"  # prove that it is Blink's, or it is sent nothing
CHECK_AUTO = "auto"  # a server that has not proved it is signed in to without the token
CHECK_OFF = "off"  # no check, as in BlinkPy


def _first(answer: dict, keys: tuple[str, ...]) -> Any:
    """The first of these fields that is present, as BlinkPy 0.26 reads them."""
    for key in keys:
        if answer.get(key) is not None:
            return answer[key]
    return None


def _token_of(answer: dict) -> str | None:
    """The live-view token from Blink's answer to the live-view request, if it is usable.

    Only that answer is looked at, never the account's own sign-in tokens.
    """
    value = _first(answer, TOKEN_KEYS)
    return value if isinstance(value, str) and value.strip() else None


def _command_of(answer: dict) -> int | None:
    """The number of the live-view command in Blink's answer, if it is a usable one.

    It goes into the address of the closing request, so nothing but a plain
    number is let through.
    """
    value = _first(answer, COMMAND_KEYS)
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _usable_interval(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _code(answer: dict) -> str:
    """Blink's code number from an answer. Its message text is never used."""
    for key in ("status_code", "code"):
        value = answer.get(key)
        if isinstance(value, str) and value.isdigit() and len(value) <= 4:
            value = int(value)
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 9999:
            return f"code {value}"
    return "no code given"


def model_name(camera: Any) -> str | None:
    """Blink's name for the camera's model family, if it is one of the known ones."""
    value = getattr(camera, "product_type", None)
    if not isinstance(value, str) or not value:
        return None
    return value.lower() if value.lower() in KNOWN_MODELS else "unlisted"


def _transport(server: str) -> str:
    scheme = server.split("://", 1)[0].lower()
    return scheme if scheme in KNOWN_TRANSPORTS else "another transport"


def _sign_in_shape(camera: Any, answer: dict) -> str:
    """The sizes of what goes into the sign-in packet. Sizes only, never the values."""
    try:
        address = urlsplit(str(answer.get("server") or ""))
        connection = address.path.split("/")[-1].split("__")[0]
        client_id = "yes" if parse_qs(address.query).get("client_id") else "no"
        return (
            f"serial {len(str(getattr(camera, 'serial', '') or ''))}, connection id {len(connection)}, "
            f"client id {client_id}, token {len(_token_of(answer) or '')} characters"
        )
    except Exception:
        return ""


# ------------------------------------------------- who is the video server?
#
# Before anything is written to a video server, two things have to hold.
#
# Where it is. Blink's answer has to name a place on the public internet, on
# the standard port for the common route: a numeric address, or a host name
# under Blink's own domain whose addresses are all public. The connection is
# made to an address that was checked, never to the name anew.
#
# Who it is. One of two proofs, and the TLS handshake makes the server show
# that it holds the key to whatever it presents:
#
# * the certificate that Blink's own app trusts for these connections (see
#   blink_certificate.py): _judge() accepts exactly that one, while it is in
#   date. This is what a server named by number has to present;
# * for a server named by a host name under Blink's domain, a certificate that
#   the public authorities vouch for under that name (the ordinary check of a
#   web server). Blink's app accepts the same for such names, and one of the
#   cameras this was tried with in 2026 is served this way.
def _is_number(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # IPv6 addresses that stand for an IPv4 one


def _public(address: str) -> bool:
    """Whether a numeric address is one on the public internet."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not parsed.is_global or parsed.is_multicast:
        return False
    if parsed.version == 6 and (parsed in _NAT64 or int(parsed) >> 32 == 0):
        # An IPv4 address written into an IPv6 one: the IPv4 address is what counts.
        inner = ipaddress.ip_address(int(parsed) & 0xFFFFFFFF)
        return inner.is_global and not inner.is_multicast
    return True


def _under_blinks_domain(host: str) -> bool:
    name = host.lower().rstrip(".")
    return name.isascii() and name.endswith("." + BLINK_DOMAIN)


async def _resolve(host: str, port: int) -> list[str]:
    """The addresses of a host name (the test suite replaces this)."""
    loop = asyncio.get_running_loop()
    found = await asyncio.wait_for(
        loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), RESOLVE_SECONDS
    )
    addresses: list[str] = []
    for entry in found:
        address = str(entry[4][0])
        if address not in addresses:
            addresses.append(address)
    return addresses


async def _admit(target: Any) -> tuple[list[str], int, str | None]:
    """Decide where the video connection may go, from the address in Blink's answer.

    Returns (the numeric addresses that may be connected to, the port, the host
    name the server was given by or None). Raises StreamFailed, in words that
    are safe to log, if the address is not one a Blink video server can have.
    Nothing has been connected to at this point.
    """
    try:
        host, port = target.hostname or "", target.port
        with_login = target.username is not None or target.password is not None
    except ValueError:
        host, port, with_login = "", 0, False
    if port is None:
        port = VIDEO_PORT  # none given: the one port there is, as in Blink's app
    if not host or with_login or not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise StreamFailed("nothing was sent, because Blink's answer named no usable video server address")
    if port != VIDEO_PORT:
        raise StreamFailed(
            f"nothing was sent, because Blink's answer named a video server on port {port}, "
            f"and only port {VIDEO_PORT} is accepted"
        )
    if _is_number(host):
        if not _public(host):
            # Blink's video servers are on the public internet. An address inside the
            # home network, or this machine itself, is not one of them.
            raise StreamFailed(
                "nothing was sent, because Blink's answer named a video server that is not on the public internet"
            )
        return [host], port, None
    name = host.rstrip(".")
    if not _under_blinks_domain(name):
        raise StreamFailed(
            "nothing was sent, because Blink's answer named a video server by a host name outside Blink's domain"
        )
    return await _resolve_public(name, port)


async def _resolve_public(name: str, port: int) -> tuple[list[str], int, str]:
    """Reject the complete DNS answer on any private result, then connect by address."""
    try:
        addresses = await _resolve(name, port)
    except (OSError, TimeoutError):
        addresses = []
    if not addresses:
        raise StreamFailed("nothing was sent, because the video server's host name could not be looked up")
    if not all(_public(address) for address in addresses):
        raise StreamFailed(
            "nothing was sent, because the video server's host name leads to an address "
            "that is not on the public internet"
        )
    # IPv4 first: a home network without a working IPv6 route is common.
    addresses.sort(key=lambda address: ":" in address)
    return addresses[:MAX_ADDRESSES], port, name


def _plain_context() -> ssl.SSLContext:
    """BlinkPy's own settings for this connection: encrypted, and OpenSSL checks no certificate.

    The TLS handshake still makes the server prove that it holds the key to the
    certificate it presents; _judge() then decides whether that certificate is
    Blink's. (This is how a pinned certificate is checked.)
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


_authorities: ssl.SSLContext | None = None


def _build_public_context() -> ssl.SSLContext:
    """The ordinary check of a server that has a host name: public authorities, and the name."""
    context = ssl.create_default_context()
    try:
        import certifi  # the list of authorities Home Assistant itself uses

        context.load_verify_locations(cafile=certifi.where())
    except Exception:  # the system's own list has been loaded above
        pass
    return context


async def _public_context() -> ssl.SSLContext:
    global _authorities
    if _authorities is None:
        # Reading the authorities touches the disk: not in the event loop.
        _authorities = await asyncio.get_running_loop().run_in_executor(None, _build_public_context)
    if _authorities.verify_mode != ssl.CERT_REQUIRED or not _authorities.check_hostname:
        raise StreamFailed("nothing was sent, because the check of public certificates could not be set up")
    return _authorities


async def _connect(
    addresses: list[str], port: int, context: ssl.SSLContext, name: str | None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """An encrypted connection to the first of these checked addresses that takes one.

    With a name, the name is what the server is asked for (and, with a checking
    context, what its certificate has to be for); the connection itself goes to
    the numeric address. An address that does not answer within CONNECT_SECONDS
    is given up for the next one. A failed handshake is not tried again
    elsewhere.
    """
    failure: OSError | None = None
    for address in addresses:
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                if name is None:
                    return await asyncio.open_connection(address, port, ssl=context)
                return await asyncio.open_connection(address, port, ssl=context, server_hostname=name)
        except ssl.SSLError:
            raise
        except OSError as err:  # that address does not answer (in time): the next one
            failure = err
    raise failure if failure is not None else OSError("no address")


async def _open_public(
    addresses: list[str], port: int, name: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
    """Connect to a server named by host name, checked the ordinary way. None if it does not pass."""
    try:
        return await _connect(addresses, port, await _public_context(), name)
    except StreamFailed:
        raise
    except (OSError, TimeoutError):  # every connection, TLS and certificate error
        return None


def _in_date() -> bool:
    return BLINK_CERTIFICATE_NOT_BEFORE <= time.time() <= BLINK_CERTIFICATE_NOT_AFTER


def _judge(ssl_object: Any, accept_listed: bool = False) -> tuple[str | None, str | None]:
    """Whether the server on an encrypted connection holds the key to Blink's own certificate.

    Returns (how it proved it, None) or (None, why it has not). Nothing has been
    sent to the server at this point.
    """
    try:
        certificate = ssl_object.getpeercert(binary_form=True)
    except Exception:
        certificate = None
    if not certificate:
        return None, "it presented no certificate"
    digest = hashlib.sha256(certificate).hexdigest()
    number = 0
    if BLINK_CERTIFICATE_DER and digest == BLINK_CERTIFICATE_SHA256:
        number = 1
    elif digest in LISTED_CERTIFICATE_SHA256:
        number = LISTED_CERTIFICATE_SHA256.index(digest) + 2
    if not number:
        return None, (
            "it did not present one of the certificates listed for Blink's app, "
            f"but one whose SHA-256 begins {digest[:16]}"
        )
    if number > 1 and not accept_listed:
        return None, (
            f"it presented number {number} of the ten certificates that another project lists for "
            "Blink's app, of which only the first is accepted (TRUST_ALL_LISTED_CERTIFICATES is off)"
        )
    if not _in_date():
        return None, "it presented a certificate of Blink's that is out of date by this machine's clock"
    if number == 1:
        return "Blink's own certificate", None
    return f"number {number} of the ten certificates listed for Blink's app", None


# --------------------------------------------------- what did it look like?
#
# For diagnose(): the form of Blink's answer, of the address in it, and of
# what the video server sent. Names are taken from the lists below and are
# printed in this file's spelling; what a field holds is reduced to a length,
# a count, yes or no, or a number that says nothing about the account.
PLAIN_FIELDS = (
    "server", "command_id", "commandId", "parent_command_id", "video_id", "media_id", "id",
    "network_id", "camera_id", "account_id", "join_state", "created_at", "updated_at",
    "message", "code", "status", "status_code", "status_msg",
)  # fmt: skip
NUMBER_FIELDS = (
    "polling_interval", "pollingIntervalInSeconds", "duration", "continue_interval",
    "continue_warning", "extended_duration",
)  # fmt: skip
FLAG_FIELDS = ("is_mclv", "first_joiner", "join_available", "new_command", "submit_logs")
SESSION_TYPES = ("lv", "elv")
KNOWN_FIELDS = frozenset(PLAIN_FIELDS + TOKEN_KEYS + NUMBER_FIELDS + FLAG_FIELDS + ("type", "options"))
OTHER_DOMAINS = ("amazonaws.com", "cloudfront.net", "amazon.com", "blinkforhome.com")
COMMAND_STATES = ("new", "running", "done", "complete", "error", "failed", "timeout", "cancelled")
COMMAND_STAGES = ("rest", "cs_db", "cs_sent", "sm", "dev", "is", "lv", "vs", "lfr")
COMMAND_COUNTS = ("sm_ack", "lfr_ack", "attempts")
MAX_KINDS = 12  # message types counted one by one; any beyond are counted together
MESSAGE_NAMES = {
    0x00: "video",
    0x06: "sign-in accepted",
    0x07: "terminate",
    0x08: "terminated",
    0x0A: "keep-alive",
    0x12: "latency figures",
    0x14: "inline command",
    0x15: "accessory message",
    0x17: "session command",
    0x18: "session message",
}
_REPLY = re.compile(rb"(HTTP|RTSP)/\d\.\d (\d{3})[ \r\n]")
_VERSION = re.compile(r"\d+(\.\d+){1,3}")


def _blinkpy_version() -> str:
    try:
        from importlib.metadata import version

        found = version("blinkpy")
    except Exception:
        return "of an unknown version"
    return found if _VERSION.fullmatch(found) else "of an unlisted version"


_BLINKPY = _blinkpy_version()


def _plain_number(value: Any) -> str:
    if value is None:
        return "(empty)"
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1_000_000:
        return f"{value:g}"
    return "(not a plain number)"


def _yes_no(value: Any) -> str:
    if value is None:
        return "(empty)"
    return "yes" if value is True else "no" if value is False else "(neither yes nor no)"


def _listed(value: Any, known: tuple[str, ...]) -> str:
    """A word of Blink's, if it is one of the known ones."""
    if value is None:
        return "not given"
    return value if isinstance(value, str) and value in known else "unlisted"


def _answer_shape(answer: dict) -> str:
    """Which known fields Blink's answer to the live-view request has, and the harmless part of them."""
    parts = []
    for key in PLAIN_FIELDS:
        if key in answer:
            parts.append(key if answer[key] is not None else f"{key} (empty)")
    for key in TOKEN_KEYS:
        if key in answer:
            value = answer[key]
            parts.append(f"{key} of {len(value)} characters" if isinstance(value, str) else f"{key} (not text)")
    for key in NUMBER_FIELDS:
        if key in answer:
            parts.append(f"{key} {_plain_number(answer[key])}")
    for key in FLAG_FIELDS:
        if key in answer:
            parts.append(f"{key} {_yes_no(answer[key])}")
    if "type" in answer:
        parts.append(f"type {_listed(answer['type'], SESSION_TYPES)}")
    if "options" in answer:
        options = answer["options"]
        if isinstance(options, dict):
            text = f"options with {len(options)} entr{'y' if len(options) == 1 else 'ies'}"
            if "poor_connection" in options:
                text += f" (poor_connection {_yes_no(options['poor_connection'])})"
            parts.append(text)
        else:
            parts.append("options (not a set of entries)")
    others = sum(1 for key in answer if key not in KNOWN_FIELDS)
    if others:
        parts.append(f"{others} other field(s)")
    return ", ".join(parts) or "none of the known fields"


def _host_shape(host: str) -> str:
    if not host:
        return "no host"
    if _is_number(host):
        return "a numeric address" if _public(host) else "a numeric address that is not on the public internet"
    name = host.lower().rstrip(".")
    labels = name.count(".") + 1
    if _under_blinks_domain(name):
        where = "under Blink's domain"
    else:
        where = "outside Blink's domain"
        for domain in OTHER_DOMAINS:
            if name.isascii() and name.endswith("." + domain):
                where = f"outside Blink's domain (under {domain})"
    return f"a host name of {labels} parts {where}"


def _address_shape(server: Any, serial: str) -> str:
    """The form of the video address in Blink's answer. Its parts are counted and compared, never repeated."""
    if not isinstance(server, str) or "://" not in server:
        return "none in the answer"
    try:
        address = urlsplit(server)
        host = address.hostname or ""
        with_login = address.username is not None or address.password is not None
        try:
            port: Any = address.port
        except ValueError:
            port = "unreadable"
        query = parse_qs(address.query, keep_blank_values=True)
    except ValueError:
        return "one that cannot be read"
    parts = [_transport(server), _host_shape(host)]
    parts.append("no port given" if port is None else f"port {port}")
    if with_login:
        parts.append("with a login part")
    segments = [segment for segment in address.path.split("/") if segment]
    head, marker, tail = (segments[-1] if segments else "").partition("__")
    parts.append(f"path of {len(segments)} part(s)")
    parts.append(f"connection id of {len(head)} characters")
    if not marker:
        parts.append("no __ marker")
    elif tail.startswith("IMDS_"):
        rest = tail[len("IMDS_") :]
        same = "the camera's serial" if serial and rest == serial else "not the camera's serial"
        parts.append(f"__IMDS_ marker followed by {len(rest)} characters ({same})")
    else:
        parts.append(f"a __ marker that is not __IMDS_, followed by {len(tail)} characters")
    named = []
    if "client_id" in query:
        value = query["client_id"][0]
        if value.isascii() and value.isdigit():
            named.append(f"client_id of {len(value)} digits")
        else:
            named.append("client_id that is not a number")
    if "blinkRTSP" in query:
        value = query["blinkRTSP"][0].lower()
        named.append(f"blinkRTSP {value}" if value in ("true", "false") else "blinkRTSP with another value")
    others = sum(1 for key in query if key not in ("client_id", "blinkRTSP"))
    if others:
        named.append(f"{others} other entr{'y' if others == 1 else 'ies'}")
    parts.append("query: " + ", ".join(named) if named else "no query")
    if address.fragment:
        parts.append("with a fragment")
    return ", ".join(parts)


def _commands(answer: dict) -> list:
    commands = answer.get("commands")
    return commands if isinstance(commands, list) else []


def _status_shape(answer: Any, command_id: Any) -> str:
    """What Blink says about a live-view command, in listed words and plain numbers."""
    if not isinstance(answer, dict):
        return "no answer"
    complete = answer.get("complete")
    parts = ["complete" if complete is True else "not complete" if complete is False else "completeness not given"]
    parts.append(_code(answer))
    for command in _commands(answer):
        if isinstance(command, dict) and command.get("id") == command_id:
            parts.append(
                f"command {_listed(command.get('state_condition'), COMMAND_STATES)} "
                f"at stage {_listed(command.get('state_stage'), COMMAND_STAGES)}"
            )
            for key in COMMAND_COUNTS:
                value = command.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 99:
                    parts.append(f"{key} {value}")
            break
    else:
        parts.append("command not listed")
    return ", ".join(parts)


def _strange(data: bytes) -> str:
    """What a video server sent that is not one of its messages. The bytes are never repeated."""
    match = _REPLY.match(data)
    if match:
        family = "HTTP" if match.group(1) == b"HTTP" else "RTSP"
        return f"a reply in {family} with status {int(match.group(2))}"
    if data and all(32 <= byte < 127 or byte in (9, 10, 13) for byte in data):
        return "text that is not an HTTP or RTSP reply"
    return "bytes that are neither text nor one of its messages"


async def _more(reader: Any) -> bytes:
    """A little of what follows, if it is there already (to tell what kind of thing it is)."""
    try:
        return await asyncio.wait_for(reader.read(64), 0.2)
    except (OSError, TimeoutError):
        return b""


def _tls_text(writer: Any) -> str | None:
    try:
        version = writer.get_extra_info("ssl_object").version()
    except Exception:
        return None
    return version if version in ("TLSv1.2", "TLSv1.3") else "another TLS version"


def _kinds_text(book: dict[int, int], early: bool = False) -> str:
    parts = []
    for kind in sorted(key for key in book if key >= 0):
        name = MESSAGE_NAMES.get(kind)
        if early and kind == VIDEO:
            name = "video channel, not a video packet"
        parts.append(f"type {kind}{f' ({name})' if name else ''} x{book[kind]}")
    if book.get(-1):
        parts.append(f"further types x{book[-1]}")
    return ", ".join(parts)


class _Facts:
    """What one live view amounted to. Harmless facts only, for one log line."""

    def __init__(
        self, camera: Any, answer: dict, send_token: bool, check: str, answer_shape: str | None = None
    ) -> None:
        self.model = model_name(camera)
        self.route: str | None = None
        self.rtsp_stage: str | None = None
        self.shape = _sign_in_shape(camera, answer)
        # For diagnose(): the form of Blink's answer and of the address in it.
        self.answer_shape = answer_shape if answer_shape is not None else _answer_shape(answer)
        self.address_shape = _address_shape(answer.get("server"), str(getattr(camera, "serial", "") or ""))
        self.resolved = 0  # how many addresses the video server's host name led to
        self.tls: str | None = None  # the TLS version of the video connection
        self.sign_in_bytes: int | None = None  # the size of the sign-in packet
        self.kinds: dict[int, int] = {}  # whole messages from the video server, by type number
        self.early: dict[int, int] = {}  # the same, before the first video
        self.early_bytes = 0
        self.accepted: float | None = None  # when the video server took the sign-in
        self.strange: str | None = None  # what it sent that is not one of its messages
        self.leftover = 0  # bytes of a message that was cut off at the end
        self.cut_kind: int | None = None  # and its type number, if that had arrived
        self.asked = 0  # status questions put to Blink, and how many were answered
        self.answered = 0
        self.statuses: list[tuple[float, str]] = []  # the first two answers and the latest
        self.last_look: str | None = None  # the answer after a view that showed nothing
        self.token_offered = _token_of(answer) is not None
        self.token_unusable = _first(answer, TOKEN_KEYS) is not None and not self.token_offered
        self.send_token = send_token
        self.check = check
        self.check_unknown = False  # VIDEO_SERVER_CHECK had a value that is not one of the three
        self.proved: str | None = None  # how the video server proved that it is Blink's
        self.not_proved: str | None = None  # or why it has not
        self.turned_back = False  # nothing was sent to the video server
        self.token_withheld = False  # signed in as BlinkPy itself does, without the added token
        self.signed_in: str | None = None  # "token", "empty" or "unknown", once the packet is built
        self.opened: float | None = None  # when the sign-in was sent
        self.first_video: float | None = None
        self.last_video: float | None = None
        self.video_bytes = 0
        self.stopped_here = False  # this side closed the connection
        self.lost: str | None = None  # how Blink's side ended it
        self.lost_at: float | None = None
        self.blink_said: str | None = None  # Blink's own code, when it reports a failure
        self.done_attempts = 0  # how often the closing "done" request was made
        self.done: int | None = None  # the HTTP status it was answered with, if it was answered

    def note(self, kind: int, size: int) -> None:
        """Count one whole message from the video server, by its type number."""
        early = self.first_video is None
        for book in (self.kinds, self.early) if early else (self.kinds,):
            # The known types always have a line of their own; of the others, a dozen.
            key = kind if kind in book or kind in MESSAGE_NAMES or len(book) < MAX_KINDS else -1
            book[key] = book.get(key, 0) + 1
        if early:
            self.early_bytes += size
            if kind == ACCEPTED and self.accepted is None:
                self.accepted = monotonic()

    def keep_status(self, shape: str) -> None:
        """Remember the first two status answers and the latest, with their times."""
        at = monotonic() - self.opened if self.opened is not None else 0.0
        if len(self.statuses) < 3:
            self.statuses.append((at, shape))
        else:
            self.statuses[-1] = (at, shape)


class PrivateLiveStream(BlinkLiveStream):
    """BlinkPy's live stream with the gaps described at the top of this module closed.

    The layout of the sign-in packet, the keep-alive messages and the handling
    of local consumers are BlinkPy's own, unchanged.
    """

    def __init__(
        self,
        camera: Any,
        answer: dict,
        *,
        send_token: bool = True,
        check: str = CHECK_REQUIRE,
        memory: dict | None = None,
        accept_listed: bool = False,
        answer_shape: str | None = None,
    ) -> None:
        super().__init__(camera, answer)
        # BlinkPy 0.26 and later build the sign-in packet from this attribute.
        self.liveview_token = _token_of(answer) if send_token else None
        self._pl_accept_listed = accept_listed is True
        check = check.strip().lower() if isinstance(check, str) else ""
        known = check in (CHECK_REQUIRE, CHECK_AUTO, CHECK_OFF)
        # A value that is not understood is read as the strictest one.
        self._pl = _Facts(camera, answer, send_token, check if known else CHECK_REQUIRE, answer_shape)
        self._pl.check_unknown = not known
        # Whether this camera's video server has proved itself since Home Assistant started.
        self._pl_memory = memory if memory is not None else {}
        self._raw_media = answer["server"]
        self._rtsp = _transport(self._raw_media) == "rtsps"
        if self._pl.model == "white":
            self._pl_memory.pop("pending_white_host", None)
        self._pl_lost = asyncio.Event()
        self._pl_done_lock = asyncio.Lock()

    # ------------------------------------------------------------- sign-in
    def get_auth_header(self) -> bytearray:
        """BlinkPy's sign-in packet, with the live-view token in its token field."""
        header = bytearray(super().get_auth_header())
        token = (self.liveview_token or "").encode("utf-8")[:TOKEN_BYTES]
        field = slice(TOKEN_AT, TOKEN_AT + TOKEN_BYTES)
        if (
            token
            and len(header) == SIGN_IN_BYTES
            and header[TOKEN_LENGTH_AT:TOKEN_AT] == TOKEN_BYTES.to_bytes(4, "big")
            and not any(header[field])
        ):
            # BlinkPy before 0.26 leaves the field empty (zero bytes as a placeholder).
            header[TOKEN_AT : TOKEN_AT + len(token)] = token
        self._pl.sign_in_bytes = len(header)
        if len(header) != SIGN_IN_BYTES:
            self._pl.signed_in = "unknown"  # a BlinkPy with a different packet; left as it built it
        else:
            sent = bytes(header[field]).rstrip(b"\x00")
            self._pl.signed_in = "token" if token and sent == token else "empty"
        return header

    async def _turn_back(self, why: str) -> None:
        """Close a connection on which nothing has been sent, and fail the live view."""
        self._pl.turned_back = True
        writer = self.target_writer
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2)
            except (OSError, TimeoutError):
                pass
        raise StreamFailed(f"nothing was sent to Blink's video server, because {why}")

    async def auth(self) -> None:
        """Connect to Blink's video server and sign in.

        Before the sign-in is written, this decides where the connection may go
        (_admit) and looks at who has answered:

        require  a server that has not proved that it is Blink's is sent nothing;
        auto     such a server is sent the sign-in without the live-view token,
                 on every BlinkPy version. Once this camera's video server has
                 proved itself, one that cannot is sent nothing (until the
                 integration is reloaded or Home Assistant restarts);
        off      no look at all: BlinkPy's own connection and sign-in.
        """
        facts, memory = self._pl, self._pl_memory
        if self._rtsp or (facts.model == "white" and self.target.port == white_relay.WHITE_PORT):
            try:
                await self._white_connect()
            except StreamFailed:
                facts.turned_back = True
                raise
            return
        if facts.check == CHECK_OFF:
            await super().auth()
            facts.tls = _tls_text(self.target_writer)
            facts.opened = monotonic()
            return
        try:
            addresses, port, name = await _admit(self.target)
        except StreamFailed:
            facts.turned_back = True
            raise
        if name is not None:
            facts.resolved = len(addresses)
            # A server with a name under Blink's domain: the ordinary check of its
            # certificate, against the public authorities and that name.
            connection = await _open_public(addresses, port, name)
            if connection is not None:
                self.target_reader, self.target_writer = connection
                facts.proved = "a public certificate for its name under Blink's domain"
        if facts.proved is None:
            # The connection BlinkPy itself makes, to an address that was checked.
            # Nothing is sent on it yet; _judge() looks for Blink's own certificate.
            self.target_reader, self.target_writer = await _connect(addresses, port, _plain_context(), name)
            facts.proved, facts.not_proved = _judge(
                self.target_writer.get_extra_info("ssl_object"), self._pl_accept_listed
            )
        facts.tls = _tls_text(self.target_writer)
        if facts.proved is not None:
            memory["proved"] = True
        elif facts.check == CHECK_REQUIRE:
            await self._turn_back(f"it could not prove who it is: {facts.not_proved}")
        elif memory.get("proved"):
            await self._turn_back(
                f"it could not prove who it is, and this camera's video server could earlier in this run: "
                f"{facts.not_proved}"
            )
        else:
            # "auto", and never proved for this camera: signed in to without the
            # live-view token, whatever the BlinkPy version.
            facts.token_withheld = bool(self.liveview_token)
            self.liveview_token = None
        self.target_writer.write(self.get_auth_header())
        await self.target_writer.drain()
        facts.opened = monotonic()

    async def _white_connect(self) -> None:
        """Use only a transport explicitly returned for this camera. Never guess a new destination."""
        facts = self._pl
        if facts.model != "white" or facts.check != CHECK_REQUIRE:
            raise StreamFailed("the White compatibility route requires strict verification")
        if self._rtsp:
            facts.route = "White explicit RTSPS"
            url = white_relay.rtsp_address(self._raw_media)
            # Reuse full admission for public literals and Blink DNS names. The
            # already validated explicit RTSP port is used for resolution and TLS.
            host, port = url.hostname, url.port or white_relay.RTSPS_PORT
            if _is_number(host):
                if not _public(host):
                    raise StreamFailed("White RTSPS requires a public video address")
                addresses, name = [host], None
            elif white_relay.normalize_host(host) and _under_blinks_domain(host):
                addresses, _, name = await _resolve_public(host, port)
            else:
                raise StreamFailed("White RTSPS requires a verified Blink destination")
        else:
            facts.route = "White IMMIS 8560"
            name = white_relay.white_name(
                self._raw_media, self.camera.serial, self.liveview_token, self._pl_memory
            )
            addresses, port, name = await _resolve_public(name, white_relay.WHITE_PORT)
        facts.resolved = len(addresses)
        if name is not None:
            connection = await _open_public(addresses, port, name)
            if connection is None:
                raise StreamFailed("White relay TLS or hostname verification failed, nothing was sent")
            self.target_reader, self.target_writer = connection
            facts.proved = ("public certificate for the approved White relay name"
                            if not _under_blinks_domain(name) else "public certificate for a Blink host")
        else:
            self.target_reader, self.target_writer = await _connect(addresses, port, _plain_context(), None)
            facts.proved, facts.not_proved = _judge(
                self.target_writer.get_extra_info("ssl_object"), False
            )
            if not facts.proved:
                await self._turn_back("the White RTSPS server did not present Blink's certificate")
        self._pl_memory["proved"] = True
        facts.tls = _tls_text(self.target_writer)
        if not self._rtsp:
            header = self.get_auth_header()
            if len(header) != SIGN_IN_BYTES or facts.signed_in != "token":
                facts.signed_in = None
                facts.sign_in_bytes = None
                await self._turn_back("the White sign-in packet was not usable")
            self.target_writer.write(header)
            await self.target_writer.drain()
        facts.opened = monotonic()

    async def _receive_rtsp(self) -> None:
        facts = self._pl
        def stage(text: str) -> None:
            facts.rtsp_stage = text
        async def deliver(data: bytes) -> None:
            now = monotonic()
            if facts.first_video is None:
                facts.first_video = now
            facts.last_video = now
            facts.video_bytes += len(data)
            for writer in list(self.clients):
                if writer.is_closing():
                    continue
                try:
                    writer.write(data)
                    await writer.drain()
                except OSError:
                    continue
        try:
            await white_rtsp.play(self.target_reader, self.target_writer, self._raw_media, deliver, stage)
        finally:
            if not facts.stopped_here:
                facts.lost = "ended the RTSPS stream"
                facts.lost_at = monotonic()
            self._pl_lost.set()
            self.target_writer.close()

    # ---------------------------------------------------------------- video
    async def feed(self) -> None:
        """Connect, then run video, keep-alive and status polling side by side.

        The same on every BlinkPy version: a connection that cannot be made
        raises. Telling Blink that the live view is over belongs to this
        teardown and to nothing else: it happens once, here, however the live
        view ends (also when it is cancelled before the three loops have run).
        """
        try:
            await self.auth()
            await self._until_the_video_ends()
        finally:
            self.stop()
            try:
                await self._last_look()
            finally:
                await self._tell_done()

    async def _until_the_video_ends(self) -> None:
        """Run video, keep-alive and status questions until the video connection is over."""
        video = asyncio.ensure_future(self._receive_rtsp() if self._rtsp else self.recv())
        if self._rtsp:
            others = asyncio.gather(self.poll(), return_exceptions=True)
        else:
            others = asyncio.gather(self.send(), self.poll(), return_exceptions=True)
        # Without the video connection the other two have nothing left to do.
        # (BlinkPy's keep-alive loop would only notice at its next turn, up to a
        # second later, and Blink would be told that much later.)
        video.add_done_callback(lambda _done: others.cancel())
        outcome = (await asyncio.gather(video, others, return_exceptions=True))[0]
        if isinstance(outcome, Exception):
            raise outcome

    async def recv(self) -> None:
        """Copy video from Blink to the local consumers, one whole frame at a time."""
        facts = self._pl
        reader = self.target_reader
        lost: str | None = None
        unfinished, kind = 0, -1  # bytes already read of the message that is being read, and its type
        try:
            while True:
                unfinished = 0
                header = await reader.readexactly(FRAME_HEADER_BYTES)
                kind, length = header[0], int.from_bytes(header[5:9], "big")
                if length == 0:
                    facts.note(kind, FRAME_HEADER_BYTES)  # for example "sign-in accepted"
                    continue
                if length > MAX_PAYLOAD_BYTES:
                    lost = "sent data this integration does not understand"
                    facts.strange = _strange(header + await _more(reader))
                    break
                unfinished = FRAME_HEADER_BYTES
                payload = await reader.readexactly(length)
                if kind != VIDEO or payload[0] != TS_SYNC:
                    # Other messages (session commands, audio set-up) are not video.
                    facts.note(kind, FRAME_HEADER_BYTES + length)
                    continue
                now = monotonic()
                if facts.first_video is None:
                    facts.first_video = now
                facts.note(kind, FRAME_HEADER_BYTES + length)
                facts.last_video = now
                facts.video_bytes += length
                for writer in list(self.clients):
                    if writer.is_closing():
                        continue
                    try:
                        writer.write(payload)
                        await writer.drain()
                    except OSError:
                        pass  # that consumer has gone; its join() notices and tidies up
                await asyncio.sleep(0)
        except asyncio.IncompleteReadError as cut:
            lost = "closed the connection"
            if unfinished:  # in the middle of a message whose header had arrived
                facts.leftover, facts.cut_kind = unfinished + len(cut.partial), kind
            elif cut.partial:  # in the middle of a header
                facts.leftover = len(cut.partial)
                if not facts.kinds:
                    facts.strange = _strange(bytes(cut.partial))
        except (ConnectionResetError, BrokenPipeError):
            lost = "reset the connection"
        except ssl.SSLError as err:
            # Blink's servers often end a live view with data after the TLS goodbye.
            ordinary = err.reason == "APPLICATION_DATA_AFTER_CLOSE_NOTIFY"
            lost = "closed the connection" if ordinary else "broke the encrypted connection"
        except OSError as err:
            lost = f"connection failed ({type(err).__name__})"
        finally:
            if lost is not None and not facts.stopped_here and facts.lost is None:
                facts.lost = lost
                facts.lost_at = monotonic()
            # Wake the status polling now, instead of at its next turn up to 15 s later.
            self._pl_lost.set()
            writer = self.target_writer
            if writer is not None and not writer.is_closing():
                writer.close()

    def stop(self) -> None:
        if not self._pl_lost.is_set():
            self._pl.stopped_here = True
        super().stop()

    # --------------------------------------------------------------- status
    def _poll_seconds(self) -> float:
        interval = self.polling_interval
        if _usable_interval(interval):
            return min(max(float(interval), 1.0), 60.0)
        return DEFAULT_POLL_SECONDS

    def _command_finished(self, answer: dict) -> bool:
        for command in _commands(answer):
            if isinstance(command, dict) and command.get("id") == self.command_id:
                return command.get("state_condition") not in ("new", "running")
        return False

    async def poll(self) -> None:
        """Ask Blink how the live view is doing while the video connection is up.

        This loop only asks. It never ends a live view and never tells Blink
        that one is over: an answer that is missing, or is not the expected
        one, may be a passing error while the video plays on. Such an answer
        goes into the report and the question is asked again at the next turn.
        (BlinkPy's own loop stops at the first such answer and sends "done".)
        """
        camera = self.camera
        interval = self._poll_seconds()
        while self.command_id is not None and not self._pl_lost.is_set():
            self._pl.asked += 1
            try:
                answer = await api.request_command_status(
                    camera.sync.blink, camera.network_id, self.command_id
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a failed question is asked again at the next turn
                _LOGGER.debug("Live view status check failed (%s)", type(exc).__name__)
                answer = None
            if isinstance(answer, dict):
                self._pl.answered += 1
                self._pl.keep_status(_status_shape(answer, self.command_id))
                if answer.get("status_code", 0) != STATUS_OK:
                    self._pl.blink_said = _code(answer)
                elif self._command_finished(answer):
                    break  # nothing more to ask; the connection ends in its own time
                else:
                    self._pl.blink_said = None  # it was a passing error
            try:
                await asyncio.wait_for(self._pl_lost.wait(), interval)
            except TimeoutError:
                pass

    async def _last_look(self) -> None:
        """After a live view that Blink's side ended before any video: ask once how its command stands.

        The status questions stop the moment the video connection ends, often
        before the first answer is in. What Blink says about the command at
        that point is the best hint at why nothing came. One question, with a
        time limit, before Blink is told that the live view is over.
        """
        facts = self._pl
        if facts.first_video is not None or facts.lost is None or self.command_id is None:
            return
        answer = None
        try:
            async with asyncio.timeout(LAST_LOOK_SECONDS):
                answer = await api.request_command_status(
                    self.camera.sync.blink, self.camera.network_id, self.command_id
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # no answer is an answer here
            _LOGGER.debug("Status question after the live view failed (%s)", type(exc).__name__)
        facts.last_look = _status_shape(answer, self.command_id)

    async def _tell_done(self) -> None:
        try:
            await tell_blink_done(self.camera, self)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # must not hide how the live view itself ended
            _LOGGER.debug("Could not tell Blink the live view is over (%s)", type(exc).__name__)


# -------------------------------------------------------------------- requests
async def _mark_done(blink: Any, network_id: Any, command_id: Any) -> int | None:
    """Make the closing "done" request for a live-view command.

    Returns the HTTP status of Blink's answer, or None when there was no answer
    (BlinkPy has then logged why). BlinkPy's own call cannot tell the two apart:
    for a 404, a network failure and a timeout alike it logs "Connection error
    ... possibly down or throttled".
    """
    url = f"{blink.urls.base_url}/network/{network_id}/command/{command_id}/done/"
    response = await api.http_post(blink, url, json=False)
    status = getattr(response, "status", None)
    release = getattr(response, "release", None)
    if callable(release):
        try:
            release()
        except Exception:  # the request has been made; nothing depends on this
            pass
    if not isinstance(status, int):
        return None
    if 200 <= status < 300 or status == 404:
        # A 404 is what other projects report, and what the lab's stand-in gives,
        # once the video connection has been closed. It is an answer, not a fault.
        # What it says about the camera itself is not known; the status is recorded.
        _LOGGER.debug("Blink answered HTTP %s to the closing request", status)
    else:
        _LOGGER.warning("Blink answered HTTP %s to the closing request of a live view", status)
    return status


async def _call_off(camera: Any, command_id: Any) -> None:
    """Tell Blink that a live view it has started will not be used."""
    if command_id is None:
        return
    for attempt in range(MAX_DONE_ATTEMPTS):
        if attempt:
            await asyncio.sleep(DONE_RETRY_PAUSE)
        try:
            async with asyncio.timeout(DONE_SECONDS):
                if await _mark_done(camera.sync.blink, camera.network_id, command_id) is not None:
                    return
        except Exception as exc:
            _LOGGER.debug("Could not call off the live view (%s)", type(exc).__name__)


async def tell_blink_done(camera: Any, stream: Any) -> None:
    """Make sure Blink has been told that this live view is over.

    The request is made once. If it gets no reply within DONE_SECONDS it is
    made once more, and that is all: Blink's side ends an abandoned live view
    by itself. Safe to call from several places; a reply, or the two attempts,
    settle it for good.
    """
    command_id = getattr(stream, "command_id", None)
    sync = getattr(camera, "sync", None)
    if command_id is None or sync is None:
        return
    lock = getattr(stream, "_pl_done_lock", None)
    if lock is None:  # a plain BlinkPy stream
        await api.request_command_done(sync.blink, camera.network_id, command_id)
        return
    async with lock:
        facts = stream._pl
        while facts.done is None and facts.done_attempts < MAX_DONE_ATTEMPTS:
            if facts.done_attempts:
                await asyncio.sleep(DONE_RETRY_PAUSE)
            facts.done_attempts += 1
            try:
                async with asyncio.timeout(DONE_SECONDS):
                    facts.done = await _mark_done(sync.blink, camera.network_id, command_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a timeout or a failed request: no reply
                _LOGGER.debug("Closing request got no reply (%s)", type(exc).__name__)
        if facts.done is not None and hasattr(stream, "_command_done"):
            stream._command_done = True  # BlinkPy 0.26+: it need not ask again


async def open_live_stream(
    camera: Any,
    *,
    send_token: bool = True,
    check: str = CHECK_REQUIRE,
    memory: dict | None = None,
    accept_listed: bool = False,
) -> PrivateLiveStream:
    """Ask Blink to start a live view of ``camera`` and return the stream for it.

    This is the request BlinkPy's ``camera.init_livestream()`` makes. It is made
    here because BlinkPy 0.25.9 keeps only three fields of Blink's answer and
    drops the rest, including the token the video server asks for.

    Raises StreamRefused when Blink does not start a live view, StreamUnsupported
    when it offers a transport that cannot be played, and StreamFailed when its
    answer cannot be used. Whenever Blink has started the camera and the live
    view will not be used, Blink is told so, provided its answer says which
    command to call off.
    """
    sync = camera.sync
    white = model_name(camera) == "white"
    if white and memory is not None:
        memory.pop("pending_white_host", None)
    if white:
        # One v6 POST. Omit the optional null motion timestamp, as used
        # by other White-capable clients. Blink chooses the actual route.
        blink = sync.blink
        ids = [str(n) for n in (blink.account_id, sync.network_id, camera.camera_id)]
        if not all(re.fullmatch(r"[0-9]{1,20}", n) for n in ids):
            raise StreamFailed("White camera identifiers unavailable")
        url = (f"{blink.urls.base_url}/api/v6/accounts/{ids[0]}"
               f"/networks/{ids[1]}/cameras/{ids[2]}/liveview")
        answer = await api.http_post(blink, url, data='{"intent":"liveview"}')
    else:
        answer = await api.request_camera_liveview(
            sync.blink, sync.network_id, camera.camera_id, camera_type=camera.camera_type
        )
    if not isinstance(answer, dict):
        raise StreamRefused("no answer")
    answer = dict(answer)
    answer_shape = _answer_shape(answer)
    command_id = _command_of(answer)
    server = answer.get("server")
    if not isinstance(server, str) or "://" not in server:
        await _call_off(camera, command_id)
        raise _looked_at(StreamRefused(_code(answer)), camera, answer)
    transport = _transport(server)
    if transport != "immis" and not (white and transport == "rtsps"):
        # Blink has started the camera for a transport that cannot be played here.
        # BlinkPy's own call would leave it running.
        await _call_off(camera, command_id)
        raise _looked_at(StreamUnsupported(transport), camera, answer)
    if command_id is None:
        # Without the command's number Blink could never be told that this live view
        # is over, and the camera would run until Blink gives up on it by itself.
        raise _looked_at(
            StreamFailed(
                "Blink's answer named no usable command number, so the live view could not have been "
                "ended on request; it was not started here, and no closing request could be made"
            ),
            camera,
            answer,
        )
    # BlinkPy 0.25.9 reads these two under one name only, and fails without them.
    answer["command_id"] = command_id
    interval = _first(answer, INTERVAL_KEYS)
    answer["polling_interval"] = interval if _usable_interval(interval) else DEFAULT_POLL_SECONDS
    try:
        return PrivateLiveStream(
            camera,
            answer,
            send_token=send_token,
            check=check,
            memory=memory,
            accept_listed=accept_listed,
            answer_shape=answer_shape,
        )
    except Exception as exc:
        await _call_off(camera, command_id)
        failed = StreamFailed(f"Blink's answer could not be used ({type(exc).__name__})")
        raise _looked_at(failed, camera, answer) from None


# ------------------------------------------------------------------- reporting
def describe(stream: Any) -> str:
    """One line on how a live view went, from fixed phrases, timings, counts and code numbers."""
    facts = getattr(stream, "_pl", None)
    if not isinstance(facts, _Facts):
        return ""
    parts = []
    if facts.route == "White explicit RTSPS":
        if facts.opened is not None:
            parts.append(f"RTSPS media received: {facts.video_bytes} bytes")
            if facts.rtsp_stage:
                parts.append(facts.rtsp_stage)
    elif facts.turned_back:
        pass  # the reason is the problem line itself
    elif facts.opened is None:
        parts.append("Blink's video server was not reached")
    elif facts.first_video is None:
        if facts.lost is not None and facts.lost_at is not None:
            parts.append(
                f"Blink's video server {facts.lost} {facts.lost_at - facts.opened:.1f} s "
                "after sign-in, before any video"
            )
        else:
            parts.append("Blink's video server kept the connection open but had sent no video")
    else:
        seconds = (facts.last_video or facts.first_video) - facts.first_video
        text = (
            f"first video {facts.first_video - facts.opened:.1f} s after sign-in, "
            f"{facts.video_bytes / 1000:.0f} kB in {seconds:.1f} s"
        )
        if seconds >= 1.0:
            text += f" ({facts.video_bytes / 1000 / seconds:.0f} kB/s)"
        if facts.lost is not None:
            text += f", then Blink's video server {facts.lost}"
        parts.append(text)
    if facts.signed_in == "token":
        parts.append("signed in with the live-view token")
    elif facts.signed_in == "unknown":
        parts.append("signed in with a packet from BlinkPy in a layout this integration does not know")
    elif facts.signed_in == "empty":
        if facts.token_withheld:
            parts.append(
                "signed in without the live-view token, which is kept from a video server "
                "that has not proved who it is"
            )
        elif facts.token_unusable:
            parts.append("signed in without a token (the one Blink sent was not usable text)")
        elif not facts.token_offered:
            parts.append("signed in without a token (Blink sent none)")
        elif not facts.send_token:
            parts.append("signed in without the token (SEND_LIVEVIEW_TOKEN is off)")
        else:
            parts.append("signed in without the token (BlinkPy's sign-in packet had no room for it)")
    if facts.opened is not None:
        if facts.check == CHECK_OFF:
            parts.append("video server identity not checked (VIDEO_SERVER_CHECK is off)")
        elif facts.proved:
            parts.append(f"video server identity verified ({facts.proved})")
        elif facts.not_proved:
            parts.append(f"video server identity NOT verified ({facts.not_proved})")
    if facts.check_unknown:
        parts.append('VIDEO_SERVER_CHECK has a value that is not known and was read as "require"')
    if facts.blink_said:
        parts.insert(0, f"Blink reported {facts.blink_said}")
    if facts.done is not None:
        parts.append(f"closing request answered HTTP {facts.done}")
    elif facts.done_attempts:
        asked = "asked twice" if facts.done_attempts > 1 else "asked once"
        parts.append(f"closing request got no reply ({asked})")
    if facts.model:
        parts.append(f"camera model {facts.model}")
    if facts.first_video is None and facts.lost is not None and facts.shape:
        # Turned away at the door: the sizes of what was presented may explain it.
        parts.append(f"sign-in sizes: {facts.shape}")
    return "; ".join(parts)


def _looked_at(error: Exception, camera: Any, answer: dict) -> Exception:
    """Give an error about Blink's answer the line diagnose() would have made of that answer."""
    try:
        serial = str(getattr(camera, "serial", "") or "")
        error.diagnostics = "; ".join(  # type: ignore[attr-defined]
            (
                f"BlinkPy {_BLINKPY}",
                f"answer: {_answer_shape(answer)}",
                f"address: {_address_shape(answer.get('server'), serial)}",
                "video server: not contacted",
            )
        )
    except Exception:  # a report must never get in the way
        pass
    return error


def _server_text(facts: _Facts) -> str:
    """What the video server did, as far as the messages it sent show."""
    if facts.opened is None:
        return "nothing was sent to it"
    parts = []
    if facts.accepted is not None:
        parts.append(f"took the sign-in {facts.accepted - facts.opened:.1f} s after it was sent")
    else:
        parts.append("sent no message that takes the sign-in (type 6)")
    if facts.early:
        parts.append(
            f"before the first video {sum(facts.early.values())} message(s) in "
            f"{facts.early_bytes} bytes: {_kinds_text(facts.early, early=True)}"
        )
    elif facts.first_video is None:
        parts.append("sent no whole message at all")
    if facts.first_video is not None:
        parts.append(f"first video {facts.first_video - facts.opened:.1f} s after sign-in")
        parts.append(f"in all: {_kinds_text(facts.kinds)}")
    if facts.strange:
        parts.append(f"what it sent was {facts.strange}")
    if facts.leftover:
        cut = f" of type {facts.cut_kind}" if facts.cut_kind is not None else ""
        parts.append(f"a message{cut} was cut off after {facts.leftover} bytes")
    if facts.lost is not None and facts.lost_at is not None:
        parts.append(f"it {facts.lost} {facts.lost_at - facts.opened:.1f} s after sign-in")
    return ", ".join(parts)


def _status_text(facts: _Facts) -> str:
    """What Blink said about the live-view command while it ran, and after a view that showed nothing."""
    parts = [f"{facts.asked} question(s), {facts.answered} answered"]
    for index, (at, shape) in enumerate(facts.statuses):
        latest = "the latest " if index == 2 and facts.answered > 3 else ""
        parts.append(f"{latest}{at:.1f} s after sign-in ({shape})")
    if facts.last_look is not None:
        parts.append(f"asked once more after the connection ended ({facts.last_look})")
    return ", ".join(parts)


def diagnose(stream: Any) -> str:
    """One line on what Blink's answer and its video server looked like.

    The same form for every live view, so that the line of a camera that plays
    and the line of one that does not can be compared. Fixed phrases, listed
    words, lengths, counts, times and code numbers only.
    """
    facts = getattr(stream, "_pl", None)
    if not isinstance(facts, _Facts):
        return ""
    parts = [
        f"BlinkPy {_BLINKPY}",
        f"answer: {facts.answer_shape}",
        f"address: {facts.address_shape}",
    ]
    if facts.route:
        parts.append(f"route: {facts.route}")
    if facts.rtsp_stage:
        parts.append(f"RTSPS: {facts.rtsp_stage}")
    connection = []
    if facts.resolved:
        connection.append(f"its name led to {facts.resolved} address(es)")
    if facts.tls:
        connection.append(facts.tls)
    if facts.proved:
        connection.append(f"identity verified ({facts.proved})")
    elif facts.check == CHECK_OFF and facts.opened is not None:
        connection.append("identity not checked")
    elif facts.not_proved:
        connection.append("identity not verified")
    if connection:
        parts.append("connection: " + ", ".join(connection))
    if facts.sign_in_bytes is not None:
        how = {"token": "with the token", "empty": "without a token", "unknown": "in an unknown layout"}
        parts.append(
            f"sign-in: {facts.sign_in_bytes} bytes {how.get(facts.signed_in or '', '')} ({facts.shape})".replace(
                "  ", " "
            )
        )
    if facts.route == "White explicit RTSPS":
        parts.append(f"RTSPS media: {facts.video_bytes} bytes")
    else:
        parts.append(f"video server: {_server_text(facts)}")
    parts.append(f"status: {_status_text(facts)}")
    return "; ".join(parts)
