"""Single-view native HA WebRTC signalling for opt-in Blink White cameras.

Media goes between the HA viewer and the negotiated peer. Only exchange
signalling here. Never issue a parallel REST live-view command.
"""
from __future__ import annotations

import asyncio
from collections import Counter, deque
from contextlib import suppress
import json
from time import monotonic
from uuid import uuid4

from aiohttp import WSMsgType
from homeassistant.components.camera import WebRTCAnswer, WebRTCCandidate, WebRTCError
from webrtc_models import RTCIceCandidateInit

from . import white_cloud
from .const import (
    COOLDOWN_SECONDS, DAILY_LIVE_SECONDS, RETRY_REST_SECONDS, START_SECONDS, VIEW_SECONDS,
)
from .relay import DAY_SECONDS, ENDED_FAILED, ENDED_LIMIT, ENDED_NONE, ENDED_STOPPED, ENDED_UPSTREAM, ENDED_VIEWER
from .white_sdp import Offer, SignalError, candidate_line

GATHER = 2.0  # bounded gathering since Blink may need candidates in the offer
END_METHODS = ("close", "error", "session_ended", "session_failed")
KNOWN = ("session_created", "session_started", "sdp", "ice", "ping", "pong",
         "stream_duration_warning", *END_METHODS)
CLOSE_WAIT = 2.0  # give Blink time to process close before dropping the socket
BUSY_REST = 300.0
# A session handle is an opaque JSON field returned only on this same socket.
# Bound the echo without assuming the handle has the length of a UUID.
MAX_SESSION_CHARS = 16 * 1024


def _session_problem(value):
    """Return a fixed reason, never the identifier or any part of it."""
    if type(value) is int:
        return None if 0 < value < 2**64 else "number out of range"
    if type(value) is not str:
        return "unsupported type"
    if len(value) > MAX_SESSION_CHARS:
        return "too long"
    if not value.isascii():
        return "non-ASCII"
    if not value.isprintable():
        return "control characters"
    if not value.strip() or value == "0":
        return "empty or zero"
    return None


def _session_shape(value):
    """Only report enough information to test the previous 256-character limit."""
    if value is None:
        return "none"
    if type(value) is int:
        return "integer"
    return "text over 256" if len(value) > 256 else "text up to 256"


def _compact(packet):
    return json.dumps(packet, separators=(",", ":"))


def _error(send, phrase):
    with suppress(Exception):  # an unsubscribed viewer has no signalling channel
        send(WebRTCError("blink_white_webrtc", phrase))


def _number(value):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 4:
        value = int(value)
    return value if type(value) is int and 0 <= value < 10000 else None


def _receive(message):
    if message.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
        raise SignalError("Blink closed the signalling socket")
    try:
        item = json.loads(message.data)
    except (ValueError, TypeError, RecursionError):
        raise SignalError("Invalid Blink signalling reply") from None
    if not isinstance(item, dict) or not isinstance(item.get("body", {}), dict):
        raise SignalError("Invalid Blink signalling reply")
    return item


class _Call:
    """Ephemeral signalling state. Only counters and fixed phrases may leave it."""

    def __init__(self, key, offer, send):
        self.key = key
        self.offer = offer
        self.send = send
        self.task = None
        self.start = monotonic()
        self.attempt = self.sent = self.answer = None
        self.embedded = self.late_sent = self.late_total = 0
        self.initial = "no offer written"
        self.replies = Counter()
        self.drops = Counter()
        self.session_drops = Counter()
        self.answer_ice = 0
        self.frames = self.late_replies = self.compat = self.bad = 0
        self.first_reply = None
        self.code = None
        self.dialog, self.riid = str(uuid4()), uuid4().hex
        self.session = self.device = None
        self.stop_reason = self.failure = ""
        self.closed_by_peer = self.finishing = self.busy = False
        self.close_result = "not needed"
        self.early = asyncio.Event()
        self.outgoing = asyncio.Queue(maxsize=64)
        self.queued = []
        self.remote_count = 0
        self.interval = 10
        self.activated = False
        self.phase = "starting"

    def diagnostic(self):
        answer = "none" if self.answer is None else f"{self.answer - self.sent:.1f} s"
        state = "sent" if self.sent else "pending" if self.attempt else "not sent"
        elapsed = f" at {self.sent - self.start:.1f} s" if self.sent else ""
        methods = ", ".join(f"{k} {n}" for k, n in sorted(self.replies.items()))
        first = "" if self.first_reply is None else f", first at {self.first_reply:.1f} s"
        code = "" if self.code is None else f", Blink code {self.code}"
        reasons = ", ".join(f"{k} {n}" for k, n in sorted(self.session_drops.items()))
        return (f"White direct WebRTC, {self.phase}, live request {state}{elapsed}, "
                f"{self.initial}, browser ICE {len(self.offer.known)} (embedded {self.embedded}, "
                f"queued {self.late_total - self.late_sent}, sent late {self.late_sent}), "
                f"received {self.frames}{first} ({methods or 'none parsed'}), "
                f"invalid {self.bad}, during cleanup {self.late_replies}, "
                f"rejected (dialog {self.drops['dialog']}, device {self.drops['device']}, "
                f"session {self.drops['session']}), matched placeholder {self.compat}{code}, "
                f"session {'assigned' if self.session else 'not assigned'}, "
                f"ID format {_session_shape(self.session)}, ID rejects ({reasons or 'none'}), "
                f"SDP answer {answer}, Blink ICE {self.remote_count} separate, "
                f"{self.answer_ice} in answer, activation {'sent' if self.activated else 'not sent'}, "
                f"close {self.close_result}. Playback can only be confirmed in the viewer.")

    def timeout_detail(self):
        if self.attempt is None:
            return "Timed out before sending the offer"
        if self.sent is None:
            return "Timed out writing the WebRTC offer"
        if not self.frames:
            return "Timed out with no signalling messages from Blink"
        if self.busy:
            return "Camera busy (Blink code 41). Close other viewers and wait five minutes"
        if self.late_replies == self.frames:
            return "Timed out before the first signalling message (late reply)"
        if self.drops.total() == self.frames:
            return "Timed out after rejecting unmatched signalling messages"
        if not self.session:
            return "Timed out after receiving messages without a usable session"
        if not self.answer:
            return "Timed out with a session but no usable SDP answer"
        return "Timed out during WebRTC activation"

    def parse(self, message):
        # Count data frames BEFORE any checks. Never include server strings
        # (including unknown method names), candidate values, IDs or SDP.
        if message.type in (WSMsgType.TEXT, WSMsgType.BINARY):
            self.frames += 1
            if self.finishing:
                self.late_replies += 1
            if self.first_reply is None:
                self.first_reply = monotonic() - self.start
        try:
            item = _receive(message)
        except SignalError:
            if message.type in (WSMsgType.TEXT, WSMsgType.BINARY):
                self.bad += 1
            raise
        method = item.get("method")
        self.replies[method if method in KNOWN else "other"] += 1
        return item

    def add(self, candidate):
        if self.stop_reason or self.finishing:
            return
        if not candidate.candidate:
            self.early.set()
            return
        ice = self.offer.candidate(candidate, self.attempt is None)
        if ice:
            self.outgoing.put_nowait(ice)
            self.late_total += 1

    async def request(self, ws, method, **fields):
        body = {"doorbot_id": self.device, **fields}
        if self.session:
            body["session_id"] = self.session
        await ws.send_json({"dialog_id": self.dialog, "riid": self.riid,
                            "method": method, "body": body}, dumps=_compact)

    def belongs(self, item):
        """Keep all real binding checks even for errors and late replies."""
        body = item.get("body", {})
        dialog = item.get("dialog_id")
        method = item.get("method")
        if dialog not in (None, "", self.dialog):
            self.drops["dialog"] += 1
            return False
        placeholder = False
        if "doorbot_id" in body:
            device = body["doorbot_id"]
            if type(device) not in (str, int) or str(device) != str(self.device):
                # Some signalling envelopes may use an empty device field.
                # Only tolerate this on an exact match to our random dialog.
                if dialog == self.dialog and (device is None or type(device) in (int, str)
                                               and device in ("", "0", 0)):
                    placeholder = True
                else:
                    self.drops["device"] += 1
                    return False
        sid = body.get("session_id")
        if sid is not None:
            problem = _session_problem(sid)
            if problem is None:
                if self.session is not None and sid != self.session:
                    self.drops["session"] += 1
                    self.session_drops["conflict"] += 1
                    return False
                # An unrecognised envelope must not lock out the real session.
                if method in KNOWN:
                    self.session = sid
            elif (method in END_METHODS and self.session is None
                  and type(sid) in (str, int) and sid in ("", "0", 0)):
                # A refusal before session creation has no valid session ID.
                # It may report an error, never bind or activate a session.
                placeholder = True
            else:
                self.drops["session"] += 1
                self.session_drops[problem] += 1
                return False
        if placeholder:
            self.compat += 1
        if method in END_METHODS:
            reason = body.get("reason")
            self.code = _number(reason.get("code") if isinstance(reason, dict)
                                else body.get("code", reason))
            self.busy = self.code == 41
        return True

    async def handle(self, ws, item, changed):
        if not self.belongs(item):
            return
        method, body = item.get("method"), item.get("body", {})
        if method in END_METHODS:
            self.closed_by_peer = True
            if self.busy:
                raise SignalError("Camera busy (Blink code 41). Close other viewers and wait five minutes")
            suffix = "" if self.code is None else f" (code {self.code})"
            raise SignalError("Blink ended the WebRTC session" + suffix)
        info = body.get("session_info")
        if isinstance(info, dict) and (interval := _number(info.get("ping_interval"))):
            self.interval = min(60, interval)
        if method == "ping" and self.session:
            await self.request(ws, "pong")
        if method == "ice" and self.remote_count < 64:
            line = candidate_line(body.get("ice"))
            index = _number(body.get("mlineindex", 0))
            if line and index is not None and index < len(self.offer.groups) - 1:
                self.remote_count += 1
                msg = WebRTCCandidate(RTCIceCandidateInit(line, sdp_m_line_index=index))
                if self.answer:
                    self.send(msg)
                else:
                    self.queued.append(msg)
        if method == "sdp" and self.answer is None and body.get("type", "answer") == "answer":
            sdp = self.offer.answer(body.get("sdp"))
            self.answer_ice = sum(line.startswith("a=candidate:") for line in sdp.splitlines())
            self.answer = monotonic()
            self.send(WebRTCAnswer(sdp))
            for msg in self.queued:
                self.send(msg)
            self.queued.clear()
            self.phase = "answer delivered"
        if self.session and self.answer and not self.activated:
            await self.request(ws, "activate_session")
            self.activated = True
            changed()

    async def signal(self, ws, deadline, max_end, changed):
        remaining = self.start + GATHER - monotonic()
        if remaining > 0 and not self.early.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(self.early.wait(), remaining)
        if self.stop_reason:
            return
        self.phase = "writing offer"
        self.initial = self.offer.summary()
        self.embedded = len(self.offer.known)
        self.attempt = monotonic()
        await self.request(ws, "live_view", sdp=self.offer.text(),
                           stream_options={"video_enabled": True, "audio_enabled": self.offer.audio})
        # A completed local write is not a remote acknowledgement.
        self.sent = monotonic()
        self.phase = "waiting for Blink"
        tasks = set()
        incoming = outgoing = None
        ping_at = None
        try:
            while not self.stop_reason:
                if incoming is None:
                    incoming = asyncio.create_task(ws.receive())
                    tasks.add(incoming)
                if self.session and outgoing is None:
                    outgoing = asyncio.create_task(self.outgoing.get())
                    tasks.add(outgoing)
                now = monotonic()
                if self.session and ping_at is None:
                    ping_at = now + self.interval
                if ping_at and now >= ping_at:
                    await self.request(ws, "ping")
                    ping_at = now + self.interval
                limit = max_end if not self.answer else min(max_end, self.answer + VIEW_SECONDS)
                if self.activated:
                    deadline.reschedule(limit)
                wait = None if ping_at is None else max(0, ping_at - now)
                done, _ = await asyncio.wait(tasks, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                if self.stop_reason:
                    return
                if incoming in done:
                    tasks.remove(incoming)
                    result, incoming = incoming.result(), None
                    item = self.parse(result)
                    await self.handle(ws, item, changed)
                if outgoing is not None and outgoing in done:
                    tasks.remove(outgoing)
                    await self.request(ws, "ice", **outgoing.result())
                    self.late_sent += 1
                    outgoing = None
        finally:
            # Keep an already received session number if the viewer just left.
            if incoming is not None and incoming.done() and not incoming.cancelled():
                with suppress(Exception):
                    self.belongs(self.parse(incoming.result()))
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def finish(self, ws):
        if not self.attempt:
            return
        if self.closed_by_peer or ws.closed:
            self.close_result = "peer closed"
            return
        self.close_result = "no session number"
        try:
            if not self.session:
                # A browser can leave between sending the offer and receiving
                # Blink's session number. Give its response a short grace period.
                async with asyncio.timeout(1.5):
                    while not self.session:
                        item = self.parse(await ws.receive())
                        if self.belongs(item) and item.get("method") in END_METHODS:
                            self.close_result = "peer closed"
                            return
            self.close_result = "send failed"
            async with asyncio.timeout(1):
                await self.request(ws, "close", reason={"code": 0, "text": ""})
            self.close_result = "sent"
            async with asyncio.timeout(CLOSE_WAIT):
                while not ws.closed:
                    message = await ws.receive()
                    if message.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
                        break
                    item = self.parse(message)
                    if self.belongs(item) and item.get("method") == "close":
                        self.close_result = "acknowledged"
                        break
        except Exception:
            pass  # result records the last stage reached, never a transport exception


class Direct:
    """One viewer at a time, using the same guard as the other cameras."""

    def __init__(self, lock, camera, changed):
        self.lock = lock
        self.camera = camera
        self.changed = changed
        self.call = None
        self.history = deque()
        self.until = 0.0
        self.disabled = False
        self.result = ENDED_NONE
        self.detail = "Direct Blink WebRTC enabled"
        self.diagnostic = "White direct WebRTC, no offer yet"
        self.last_protocol = None
        self.last_evidence = "No attempt yet"

    def seconds(self):
        now = monotonic()
        while self.history and self.history[0][0] < now - DAY_SECONDS:
            self.history.popleft()
        return sum(seconds for _, seconds in self.history)

    def attributes(self):
        return {"last_live_protocol": self.last_protocol, "last_live_evidence": self.last_evidence,
                "last_live_view": self.result, "last_live_view_detail": self.detail,
                "last_live_view_diagnostics": self.call.diagnostic() if self.call else self.diagnostic,
                "live_seconds_last_24h": round(self.seconds())}

    def refuse(self, send, text):
        self.result = ENDED_FAILED
        self.detail = text
        self.diagnostic = "White direct WebRTC, no request sent"
        self.last_protocol = None
        self.last_evidence = "No request sent"
        self.changed()
        _error(send, text)

    def offer(self, hass, key, text, send, preload):
        if self.disabled or self.call:
            _error(send, "Camera is already in use or closing")
            return
        if monotonic() < self.until:
            _error(send, "Camera is resting. Close this viewer and try later")
            return
        if self.lock.locked():
            self.refuse(send, "Another Blink camera is in use")
            return
        try:
            offer = Offer(text)
        except SignalError as exc:
            self.refuse(send, str(exc))
            return
        room = DAILY_LIVE_SECONDS - self.seconds() if DAILY_LIVE_SECONDS else 86400.0
        if room < 1:
            self.refuse(send, "Daily viewing limit reached")
            return
        call = self.call = _Call(key, offer, send)
        # Set the key before the first await so close and ICE cannot race registration.
        call.task = hass.async_create_background_task(
            self._run(call, preload, room), "Blink White live view", eager_start=False
        )

    def candidate(self, key, candidate):
        if self.call and self.call.key == key:
            self.call.add(candidate)

    def stop(self, key, why=ENDED_VIEWER):
        call = self.call
        if call and call.key == key and not call.stop_reason and not call.finishing:
            call.stop_reason = why
            if call.phase != "starting":
                call.task.cancel()

    async def close(self):
        self.disabled = True
        if call := self.call:
            self.stop(call.key, ENDED_STOPPED)
            await asyncio.gather(call.task, return_exceptions=True)

    async def _run(self, call, preload, room):
        result = ENDED_FAILED
        try:
            if call.stop_reason:
                return
            if self.lock.locked():
                raise SignalError("Another Blink camera is in use")
            async with self.lock:
                call.phase = "checking camera"
                max_end = call.start + room
                async with asyncio.timeout_at(min(call.start + START_SECONDS, max_end)) as timeout:
                    if await preload():
                        raise SignalError("Switch off stream preloading for this camera")
                    camera = self.camera()
                    if camera is None:
                        raise SignalError("White camera unavailable")
                    call.phase = "connecting"
                    async with white_cloud.connect(camera) as (ws, device):
                        call.device = device
                        try:
                            if camera is not self.camera():
                                raise SignalError("Blink camera changed while connecting")
                            call.phase = "gathering browser ICE"
                            await call.signal(ws, timeout, max_end, self.changed)
                        finally:
                            call.finishing = True
                            if not timeout.expired():
                                timeout.reschedule(None)
                            await call.finish(ws)
        except asyncio.CancelledError:
            call.stop_reason = call.stop_reason or ENDED_STOPPED
        except TimeoutError:
            if call.activated:
                result = ENDED_LIMIT
            else:
                call.failure = call.timeout_detail()
        except (white_cloud.CloudError, SignalError) as exc:
            call.failure = str(exc)
            if call.answer:
                result = ENDED_UPSTREAM
        except Exception:
            call.failure = "WebRTC connection failed"
        finally:
            now = monotonic()
            if call.attempt:
                self.history.append((now, now - call.attempt))
            rest = COOLDOWN_SECONDS if call.activated else RETRY_REST_SECONDS
            self.until = now + (BUSY_REST if call.busy else rest)
            self.result = call.stop_reason or result
            detail = call.failure or self.result
            # A browser may close at its own deadline, before our timeout fires.
            # Preserve what blocked startup even if the viewer closed first.
            if not call.session and call.session_drops and not call.answer:
                detail += ". No session accepted. Check ID rejects in diagnostics"
            self.detail = "White direct WebRTC. " + detail
            # A local offer alone says nothing about Blink's response. Media flows
            # directly to the browser, so even a valid answer cannot prove playback.
            self.last_protocol = "WebRTC" if call.answer is not None else None
            self.last_evidence = (
                "SDP answer received" if call.answer is not None else
                "No SDP answer" if call.sent is not None else "No request sent"
            )
            self.diagnostic = call.diagnostic()
            self.call = None
            self.changed()
            # Say so when the viewing time is used up, too. Told nothing, Home
            # Assistant's player keeps the last picture until its connection has
            # died and then starts again by itself, after the rest is over: one
            # view left open became one view after another. Told, it starts again
            # at once, is refused during the rest, and stops.
            if not call.stop_reason and (call.failure or result == ENDED_LIMIT):
                _error(call.send, call.failure or "The live view reached its time limit. "
                                                  "Open the camera again to continue")
