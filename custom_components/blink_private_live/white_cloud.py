"""Authenticated discovery and signalling for the optional White WebRTC path.

The media relay supplied by a liveview response is never contacted here. See
https://github.com/fronzbot/blinkpy/issues/1375 for the observed signalling API.
Only the existing Blink access token is read. BlinkPy owns its renewal.
"""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
import json
import re
import secrets
import socket
from uuid import uuid4

import aiohttp

from .live import _public, _public_context

_SIGNAL = "wss://api.prod.signalling.blink.amazon.dev/ws"
_MAX_BODY = 2 * 1024 * 1024
_BAD_ACCOUNT = "Blink account or camera identity is unavailable or inconsistent"
_BAD_TARGET = "no unique matching White camera in Blink homescreen"
_NO_DEVICE = "matching White camera has no valid WebRTC device number"


class CloudError(Exception):
    """Only fixed local descriptions and actual HTTP status codes are safe to show."""


@dataclass(frozen=True, repr=False)
class _Target:
    account: int
    network: int
    camera: int
    serial: str
    base: str
    token: str


def _number(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value):
        value = int(value)
    return value if type(value) is int and 0 < value < 2**64 else None


def _target(camera) -> _Target:
    sync = camera.sync
    blink = sync.blink
    auth = blink.auth
    account = _number(blink.account_id)
    network = _number(camera.network_id)
    camera_id = _number(camera.camera_id)
    serial = camera.serial
    if (
        str(camera.product_type).lower() != "white"
        or not account or account != _number(auth.account_id)
        or not network or network != _number(sync.network_id)
        or not camera_id or not isinstance(serial, str) or not serial
    ):
        raise CloudError(_BAD_ACCOUNT)
    region = auth.region_id
    if not isinstance(region, str) or not re.fullmatch(r"[a-z][a-z0-9]{0,15}", region):
        raise CloudError("unrecognized Blink region")
    base = f"https://rest-{region}.immedia-semi.com"
    if base != blink.urls.base_url:
        raise CloudError("unexpected Blink account server")
    token = auth.token
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,16384}", token):
        raise CloudError("existing Blink authorization unavailable")
    return _Target(account, network, camera_id, serial, base, token)


def _device_id(home, target: _Target, *, cached=False) -> int:
    """Select by account, network and camera number. Never use display names.

    BlinkPy handles both flat and nested device records in homescreen v4.
    The v3 cache is usable only with a matching serial. The account-scoped
    v4 list may omit the serial, but a conflicting value is always rejected.
    """
    if not isinstance(home, dict) or not isinstance(home.get("cameras"), list):
        raise CloudError("no camera list in Blink homescreen")
    account = home.get("account")
    if isinstance(account, dict) and "id" in account and _number(account["id"]) != target.account:
        raise CloudError(_BAD_ACCOUNT)
    if "account_id" in home and _number(home["account_id"]) != target.account:
        raise CloudError(_BAD_ACCOUNT)

    found = None
    for row in home["cameras"]:
        if not isinstance(row, dict):
            continue
        parts = [row]
        if isinstance(row.get("device"), dict):
            parts.append(row["device"])

        def numbers(key):
            return {_number(part[key]) for part in parts if part.get(key) is not None}

        ids, networks = numbers("id"), numbers("network_id")
        if target.camera not in ids or target.network not in networks:
            continue
        if found is not None or ids != {target.camera} or networks != {target.network}:
            raise CloudError(_BAD_TARGET)
        if numbers("account_id") - {target.account}:
            raise CloudError(_BAD_ACCOUNT)
        serials = [part[key] for part in parts for key in ("serial", "serial_number")
                   if part.get(key) not in (None, "")]
        if (cached and not serials) or any(s != target.serial for s in serials):
            raise CloudError(_BAD_TARGET)
        for part in parts:
            if str(part.get("type") or "white").lower() not in {"white", "camera", "cameras"}:
                raise CloudError(_BAD_TARGET)
        ring_ids = numbers("ring_device_id")
        if len(ring_ids) != 1 or None in ring_ids:
            raise CloudError(_NO_DEVICE)
        found = ring_ids.pop()
    if found is None:
        raise CloudError(_BAD_TARGET)
    return found


class _PublicResolver(aiohttp.ThreadedResolver):
    """Inspect the same DNS result that the connector will use, before TLS."""

    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await super().resolve(host, port, family)
        if not records or any(not _public(record["host"]) for record in records):
            raise CloudError("Blink service did not resolve exclusively to public addresses")
        return records


async def _refuse_redirect(_session, _context, params):
    # ws_connect does not expose the allow_redirects option. This hook runs
    # before aiohttp follows a Location, including a same-host redirect.
    params.response.close()
    raise CloudError("Blink WebRTC redirect refused")


def _http_error(stage, status):
    if type(status) is int and 100 <= status <= 599:
        return CloudError(f"Blink {stage} returned HTTP {status}")
    return CloudError(f"Blink {stage} request failed")


async def _lookup(session, target, headers):
    url = f"{target.base}/api/v4/accounts/{target.account}/homescreen"
    async with session.get(url, headers=headers, allow_redirects=False) as response:
        if response.status != 200:
            raise _http_error("homescreen", response.status)
        payload = bytearray()
        async for block in response.content.iter_chunked(65536):
            if len(payload) + len(block) > _MAX_BODY:
                raise CloudError("Blink homescreen was too large")
            payload.extend(block)
        return _device_id(json.loads(payload), target)


@asynccontextmanager
async def connect(camera):
    """Yield a verified signalling socket and one matching device number."""
    async with AsyncExitStack() as stack:
        stage = "account"
        try:
            target = _target(camera)
            headers = {
                "Authorization": f"Bearer {target.token}",
                "User-Agent": "Blink-Private-Live/0.1.8",
            }
            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(_refuse_redirect)
            session = await stack.enter_async_context(aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=await _public_context(), resolver=_PublicResolver()),
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
                trace_configs=[trace],
                timeout=aiohttp.ClientTimeout(total=9, sock_connect=5),
            ))
            stage = "homescreen"
            try:
                device = _device_id(getattr(camera.sync.blink, "homescreen", None), target, cached=True)
            except CloudError:
                device = await _lookup(session, target, headers)

            if _target(camera) != target:
                raise CloudError("Blink account or camera changed during lookup")
            stage = "signalling"
            ws = await stack.enter_async_context(session.ws_connect(
                _SIGNAL,
                headers={
                    **headers,
                    "X-Sig-API-Version": "4.1",
                    "X-Sig-Auth-Type": "blink_oauth",
                    "X-Sig-Client-ID": "blink_android-" + secrets.token_hex(32),
                    "X-App-Correlation-ID": str(uuid4()),
                },
                timeout=aiohttp.ClientWSTimeout(ws_close=0.75),
                max_msg_size=256 * 1024,
            ))
            if _target(camera) != target:
                raise CloudError("Blink account or camera changed during signalling")
        except CloudError:
            raise
        except aiohttp.ClientResponseError as exc:
            raise _http_error(stage, exc.status) from None
        except aiohttp.ClientSSLError:
            raise CloudError(f"Blink {stage} TLS verification failed") from None
        except TimeoutError:
            raise CloudError(f"Blink {stage} timed out") from None
        except Exception:
            # HTTP exceptions may include headers, URLs, server text or identifiers.
            raise CloudError(f"Blink {stage} unavailable") from None
        yield ws, device
