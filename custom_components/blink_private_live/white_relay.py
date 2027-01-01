"""Blink White's model-specific media routes. No DNS or I/O in this module."""
from __future__ import annotations

import hashlib
import ipaddress
import re
from urllib.parse import parse_qs, urlsplit

from .relay import StreamFailed

WHITE_PORT = 8560
RTSPS_PORT = 332
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SEGMENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SERIAL = re.compile(r"[A-Za-z0-9]{1,16}")


def normalize_host(value: str) -> str:
    """Only one literal public DNS name. Reject wildcard, port, credentials and unusual IP forms."""
    if not isinstance(value, str) or not value.isascii():
        return ""
    name = value.lower().removesuffix(".")
    labels = name.split(".")
    if (len(name) > 253 or len(labels) < 3 or not labels[-1].isalpha()
            or len(labels[-1]) < 2 or not all(_LABEL.fullmatch(x) for x in labels)
            or any(x.startswith("xn--") for x in labels)
            or labels[-1] in {"localhost", "local", "home", "lan", "internal", "arpa", "onion"}):
        return ""
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return name
    return ""


def host_digest(value: str) -> str:
    """A local comparison value, never an automatic approval."""
    name = normalize_host(value)
    return hashlib.sha256(name.encode("ascii")).hexdigest() if name else ""


def clean_uri(raw: str):
    if (not isinstance(raw, str) or len(raw) > 2048 or not raw.isascii()
            or any(ord(c) < 33 or ord(c) > 126 or c in "\\#" for c in raw)):
        raise StreamFailed("invalid White video server address")
    try:
        url = urlsplit(raw)
        if (not url.hostname or url.username is not None or url.password is not None
                or url.port == 0 or url.netloc.endswith(":") or "%" in url.netloc):
            raise ValueError
    except (TypeError, ValueError):
        raise StreamFailed("invalid White video server address") from None
    return url


def white_name(raw: str, serial: str, token: str | None, memory: dict) -> str:
    """Only an answer for this camera with its own connection and live token is eligible."""
    memory.pop("pending_white_host", None)
    url = clean_uri(raw)
    name = normalize_host(url.hostname)
    conn, marker, tail = url.path.removeprefix("/").partition("__IMDS_")
    if (url.scheme != "immis" or url.port != WHITE_PORT or not name
            or "?" in raw or not marker or not _SEGMENT.fullmatch(conn) or len(conn) != 16
            or not isinstance(serial, str) or not _SERIAL.fullmatch(serial) or serial != tail
            or not isinstance(token, str) or not token.isascii() or not 1 <= len(token) <= 64
            or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        raise StreamFailed("nothing was sent because the White relay address, camera or token did not match")
    if not name.endswith(".immedia-semi.com") and host_digest(name) != memory.get("white_host_hash"):
        memory["pending_white_host"] = name
        raise StreamFailed(
            "White relay on port 8560 needs independent hostname verification in Blink Private Live "
            "options. No video connection or sign-in was attempted"
        )
    return name


def rtsp_address(raw: str):
    """Require Blink to explicitly select encrypted interleaved RTSP."""
    url = clean_uri(raw)
    flags = parse_qs(url.query, keep_blank_values=True).get("blinkRTSP", [])
    if (url.scheme != "rtsps" or url.port not in (None, RTSPS_PORT, 443)
            or flags not in (["true"], ["1"]) or not url.path.startswith("/")
            or len(url.path) < 2 or url.path.startswith("//") or ".." in url.path):
        raise StreamFailed("unsupported White RTSPS address or transport flag")
    return url
