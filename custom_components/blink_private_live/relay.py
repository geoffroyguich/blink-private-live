"""Loopback-only, battery-aware relay between Home Assistant and one BlinkPy live view.

Home Assistant is given a stable ``tcp://127.0.0.1:<port>`` address per camera.
Nothing is sent to Blink until a local consumer connects to that address.

The rules follow the Blink app's own for battery cameras: a live view shows a
limited time of video (30 s there), and continuing takes a deliberate action.
Home Assistant has no "Continue?" button, so here the action is opening the
camera again.

* Every local consumer of a camera shares ONE Blink session. Home Assistant can
  open two at once (its HLS worker and go2rtc); neither may wake the camera twice.
* A session ends when the last consumer leaves, when the viewing time is used
  up, or when no video arrives in time. BlinkPy is always asked to stop it.
* When a session ends while consumers are still connected, the connections that
  received video are kept open but silent. They get no more video, and nothing
  they do (staying, or reconnecting on their own) wakes the camera again. Only
  a fresh request from Home Assistant (``arm()``), or a long quiet period,
  allows the next one.
* A consumer that never received any video is disconnected instead: go2rtc
  waits for the first bytes of a stream without any time limit, and a silent
  connection would block that camera in go2rtc for good. After such a failed
  start the camera rests a little; a player that retries at once is turned
  away without waking it.
* The camera rests between live views; a consumer that arrives during the rest
  waits for it instead of being turned away.
* A camera BlinkPy cannot play is remembered and not woken again.
* A daily ceiling on live seconds is the last line of defence.

Only the Python standard library is used here. The Home Assistant glue lives
in camera.py, and what is specific to Blink's live-view protocol in live.py.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from time import monotonic
from typing import Any

_LOGGER = logging.getLogger(__name__)

DAY_SECONDS = 86400.0
START_ATTEMPTS = 3  # Blink sometimes answers "busy" without a stream address
START_RETRY_DELAY = 2.0
STOP_GRACE_SECONDS = 15.0  # upper bound for the clean-up of one session
SHORT_VIEW_SECONDS = 10.0  # Blink ending a view sooner than this is worth a warning

# Why the most recent live view ended (shown as an entity attribute).
ENDED_NONE = "none yet"
ENDED_VIEWER = "viewer closed the stream"
ENDED_LIMIT = "viewing time used up"
ENDED_UPSTREAM = "Blink ended the stream"
ENDED_FAILED = "could not start"
ENDED_UNSUPPORTED = "not supported by BlinkPy for this camera"
ENDED_STOPPED = "integration stopped"

# A session that ends for one of these reasons still had a consumer attached.
_ENDED_WHILE_WATCHED = (ENDED_LIMIT, ENDED_UPSTREAM, ENDED_FAILED)


class StreamRefused(Exception):
    """Blink did not start the live view (busy, offline, throttled). Worth another try.

    The text is a short reason from a fixed vocabulary plus Blink's code number.
    """


class StreamUnsupported(Exception):
    """Blink offered a transport that cannot be played. The text names it."""


class StreamFailed(Exception):
    """The live view cannot go ahead, and trying again at once would not help.

    The text says why, in words that are safe to log.
    """


def _diagnostics_of(error: Exception) -> str:
    """The line that whoever raised this error attached to it, if any."""
    text = getattr(error, "diagnostics", "")
    return text if isinstance(text, str) else ""


def _observation(stream: Any, protocol: str | None, reason: str) -> tuple[str | None, str]:
    """Report the latest offer and media data. Never infer browser playback."""
    try:
        facts = getattr(stream, "_pl", None)
        protocol = getattr(facts, "offered_protocol", protocol)
        if type(protocol) is not str or protocol not in ("IMMIS", "RTSPS", "RTSP", "Other"):
            protocol = None
        if reason == ENDED_UNSUPPORTED:
            return protocol, "Unsupported offer"
        if getattr(facts, "first_video", None) is not None and getattr(facts, "video_bytes", 0) > 0:
            return protocol, "Video data received"
        if protocol:
            return protocol, "No video received"
    except Exception:
        # A reporting problem must never prevent release of the camera slot.
        return None, "Unavailable"
    return None, "No protocol observed"


class _Tap:
    """A consumer's writer as BlinkPy sees it.

    Reports the first video written to the consumer, and keeps the decision to
    close the consumer's connection with the relay: BlinkPy closes every client
    when a stream stops, which would make Home Assistant's players reconnect.
    """

    def __init__(self, writer: asyncio.StreamWriter, on_video: Callable[[], None]) -> None:
        self._writer = writer
        self._on_video: Callable[[], None] | None = on_video

    def write(self, data: bytes) -> None:
        on_video, self._on_video = self._on_video, None
        if on_video is not None:
            on_video()
        self._writer.write(data)

    def close(self) -> None:
        """Ignored on purpose; see the class description."""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._writer, name)


class LocalLiveRelay:
    """One camera's local listener and its (at most one) Blink live session."""

    def __init__(
        self,
        camera: Callable[[], Any | None],
        global_lock: Any,
        *,
        start_seconds: float,
        view_seconds: float,
        cooldown_seconds: float,
        rearm_quiet_seconds: float = 90.0,
        failed_rest_seconds: float = 15.0,
        daily_live_seconds: float = 0.0,
        name: str = "Camera",
        open_stream: Callable[[Any], Awaitable[Any]] | None = None,
        send_stop: Callable[[Any, Any], Awaitable[None]] | None = None,
        describe: Callable[[Any], str] | None = None,
        diagnose: Callable[[Any], str] | None = None,
        on_change: Callable[[], None] | None = None,
        on_refused: Callable[[], None] | None = None,
    ) -> None:
        self._camera = camera
        self._global_lock = global_lock
        self._start_seconds = start_seconds
        self._view_seconds = view_seconds
        self._cooldown_seconds = cooldown_seconds
        self._rearm_quiet_seconds = rearm_quiet_seconds
        self._failed_rest_seconds = failed_rest_seconds
        self._daily_live_seconds = daily_live_seconds
        self._name = name
        # How to ask Blink for a stream (default: BlinkPy's own camera.init_livestream()),
        # how to tell Blink that one is over, and how to sum one up for the log.
        self._open_stream = open_stream
        self._send_stop = send_stop
        self._describe = describe
        self._diagnose = diagnose
        self._on_change = on_change
        self._on_refused = on_refused

        self._server: asyncio.AbstractServer | None = None
        self._server_lock = asyncio.Lock()
        self._closed = False

        self._session: asyncio.Task | None = None
        self._ending = False
        self.session_serial = 0  # counts the live views that local consumers have asked for
        self._stream: Any | None = None  # BlinkPy stream that consumers may join
        self._waiting: list[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []
        self._viewers: dict[asyncio.StreamWriter, asyncio.StreamReader] = {}
        self._fed: set[asyncio.StreamWriter] = set()  # viewers that have received video
        self._joins: set[asyncio.Task] = set()
        self._lingering: set[asyncio.Task] = set()
        self._nobody_left: asyncio.Future | None = None
        self._deadline: asyncio.Timeout | None = None
        self._hard_stop = float("inf")
        self._video_at: float | None = None

        self._next_start = 0.0
        self._no_start_before = 0.0  # end of the rest after a live view that showed nothing
        self._held = False
        self._last_attempt = 0.0
        self._usage: deque[tuple[float, float]] = deque()  # (ended at, seconds)
        self._allowance_logged = False

        self.unsupported = False
        self.live = False
        self.last_protocol: str | None = None
        self.last_evidence = "No attempt yet"
        self.last_ended = ENDED_NONE
        self.last_detail = ""
        self.last_diagnostics = ""  # what Blink's answer and its video server looked like
        self.start_failed = False  # the most recent live view ended without any video
        self._failure_unreported = False

    # ------------------------------------------------------------------ facts
    def _used(self) -> float:
        now = monotonic()
        while self._usage and now - self._usage[0][0] > DAY_SECONDS:
            self._usage.popleft()
        return sum(seconds for _, seconds in self._usage)

    def live_seconds_today(self) -> int:
        """Live seconds used in the last 24 hours."""
        return round(self._used())

    def _allowance_left(self) -> float:
        if self._daily_live_seconds <= 0:
            return float("inf")
        return max(0.0, self._daily_live_seconds - self._used())

    def _notify(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change()
            except Exception as exc:  # the relay must never fail because of the UI
                _LOGGER.debug("%s: state update failed (%s)", self._name, type(exc).__name__)

    def arm(self) -> None:
        """Home Assistant asked for the stream anew: a view was opened (again).

        This is the "Continue?" of the Blink app. It lifts the pause that follows
        a live view which ended while it was still being watched. The rest between
        live views and the daily ceiling still apply.

        Right after a live view that showed nothing, the request is most likely a
        player trying again by itself (the dashboard does, one second later), so
        it does not count until the camera has rested.
        """
        if monotonic() < self._no_start_before:
            return
        self._held = False

    def resting(self) -> bool:
        """True while the camera rests after a live view that showed nothing."""
        return monotonic() < self._no_start_before

    @property
    def busy(self) -> bool:
        """True while a live view is being prepared, is running or is being closed."""
        return self._session is not None

    @staticmethod
    def _feed_closing(stream: Any) -> bool:
        """PrivateLiveStream may be finishing its stop request inside feed().

        Video can end before feed() returns. A failed sign-in can also reach
        the closing request without starting the video loop. Plain BlinkPy
        streams have neither of these integration-owned signals.
        """
        lost = getattr(stream, "_pl_lost", None)
        closing = getattr(stream, "_pl_done_lock", None)
        return (lost is not None and lost.is_set()) or (
            closing is not None and closing.locked()
        )

    @property
    def ending(self) -> bool:
        """True while a live view that is over is still being closed (Blink is being told)."""
        return self._session is not None and (
            self._ending
            or self._feed_closing(self._stream)
            or (self._nobody_left is not None and self._nobody_left.done())
        )

    @property
    def active(self) -> bool:
        """True while a live view is being prepared or is running: a consumer may join it."""
        return self._session is not None and not self.ending

    def would_refuse(self) -> str | None:
        """Why a consumer that connected now, after arm(), would be turned away; None if it would not.

        For whoever is about to start a consumer (Home Assistant's stream worker):
        a consumer that is turned away retries by itself, later, when nobody may be
        watching any more. Asking first avoids starting it.
        """
        if self._session is not None:
            return "previous live view is still closing" if self.ending else None
        return self._blocked(monotonic())

    async def settled(self, seconds: float) -> bool:
        """Wait until a live view that is being closed has been closed. False if that takes too long."""
        session = self._session
        if session is None or not self.ending:
            return True
        await asyncio.wait({session}, timeout=seconds)
        return not self.ending

    def release(self) -> None:
        """Hang up on the consumers of a live view that is over and that are still connected.

        They are normally kept, silent, until they leave by themselves (see
        _linger). Home Assistant's own stream worker cannot be stopped while it
        waits on such a connection, so the camera entity calls this before it
        replaces or removes that worker.
        """
        for task in tuple(self._lingering):
            task.cancel()

    def take_failed_start(self) -> bool:
        """True once after each live view that ended without any video."""
        unreported, self._failure_unreported = self._failure_unreported, False
        return unreported

    # --------------------------------------------------------------- listener
    async def url(self) -> str | None:
        """Return the stable local address. Does not contact Blink."""
        async with self._server_lock:
            if self._closed or self.unsupported:
                return None
            if self._server is None:
                self._server = await asyncio.start_server(
                    self._accept, host="127.0.0.1", port=0, backlog=8
                )
            port = self._server.sockets[0].getsockname()[1]
            return f"tcp://127.0.0.1:{port}"

    def _refusal(self, now: float) -> str | None:
        """Why this new local connection must not be served, or None to serve it."""
        if self._closed:
            return "stopped"
        if self.unsupported:
            return "camera not supported"
        if self._session is not None:
            if not self.ending:
                return None  # join the session that is starting or running
            return "previous live view is still closing"
        # Nobody is being served: serving this connection would wake the camera.
        if now < self._no_start_before:
            return "resting after a live view that did not start"
        if self._held:
            quiet = now - self._last_attempt
            self._last_attempt = now
            if quiet < self._rearm_quiet_seconds:
                return "paused until the camera is opened again"
            self._held = False
        return self._blocked(now)

    def _limit_reason(self) -> str:
        if getattr(self._global_lock, "limit", 1) > 1:
            return "simultaneous camera limit reached"
        return "another camera is live"

    def _blocked(self, now: float) -> str | None:
        """Why no live view can start right now, whoever asks. Remembers nothing about the asking."""
        if self._closed:
            return "stopped"
        if self.unsupported:
            return "camera not supported"
        if now < self._no_start_before:
            return "resting after a live view that did not start"
        if self._allowance_left() <= 0:
            if not self._allowance_logged:
                self._allowance_logged = True
                _LOGGER.warning(
                    "%s: the daily live-view allowance (%d s in 24 h) is used up; "
                    "live view is off until older sessions are more than a day old",
                    self._name,
                    self._daily_live_seconds,
                )
            return "daily allowance used"
        self._allowance_logged = False
        if self._global_lock.locked():
            return self._limit_reason()
        if self._camera() is None:
            return "camera unavailable"
        return None

    def _turned_away(self, reason: str) -> None:
        """A local consumer was not served. Whoever started it should not let it try again by itself."""
        _LOGGER.debug("%s: local connection refused (%s)", self._name, reason)
        if self._on_refused is not None:
            try:
                self._on_refused()
            except Exception as exc:  # the relay must never fail because of its owner
                _LOGGER.debug("%s: refusal not passed on (%s)", self._name, type(exc).__name__)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        reason = self._refusal(monotonic())
        if reason is not None:
            writer.close()
            self._turned_away(reason)
            return
        self._waiting.append((reader, writer))
        if self._session is None:
            self.session_serial += 1
            self._session = asyncio.create_task(self._run())
            self._session.add_done_callback(self._session_done)
        elif self._stream is not None:
            self._admit()

    def _session_done(self, task: asyncio.Task) -> None:
        if self._session is task:
            self._session = None
        self._ending = False
        if not task.cancelled() and task.exception() is not None:
            _LOGGER.warning(
                "%s: live view clean-up failed (%s)", self._name, type(task.exception()).__name__
            )

    # ---------------------------------------------------------------- viewers
    def _drop_departed(self) -> None:
        """Forget waiting consumers that hung up before the camera was woken."""
        staying = []
        for reader, writer in self._waiting:
            if reader.at_eof() or writer.is_closing():
                writer.close()
            else:
                staying.append((reader, writer))
        self._waiting = staying

    def _admit(self) -> None:
        """Attach every waiting consumer to the running BlinkPy stream."""
        stream = self._stream
        waiting, self._waiting = self._waiting, []
        for reader, writer in waiting:
            self._viewers[writer] = reader
            task = asyncio.create_task(self._serve_consumer(stream, reader, writer))
            self._joins.add(task)
            task.add_done_callback(self._joins.discard)

    async def _serve_consumer(
        self, stream: Any, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Run BlinkPy's join for one consumer; it returns when the consumer hangs up."""
        try:
            await stream.join(reader, _Tap(writer, lambda: self._video_started(writer)))
        except asyncio.CancelledError:
            raise  # the session is ending; _clean_up decides what happens to the socket
        except Exception as exc:
            _LOGGER.debug("%s: local consumer failed (%s)", self._name, type(exc).__name__)
        self._viewers.pop(writer, None)
        self._fed.discard(writer)
        writer.close()
        left = self._nobody_left
        if self._everyone_left() and left is not None and not left.done():
            left.set_result(None)

    def _everyone_left(self) -> bool:
        return not self._waiting and not self._viewers

    def _video_started(self, writer: asyncio.StreamWriter) -> None:
        """First video reached a consumer: from here the viewing time runs."""
        self._fed.add(writer)
        deadline = self._deadline
        if self._video_at is not None or deadline is None:
            return
        self._video_at = monotonic()
        loop = asyncio.get_running_loop()
        try:
            deadline.reschedule(min(loop.time() + self._view_seconds, self._hard_stop))
        except RuntimeError:
            pass  # the session is already ending

    async def _linger(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Keep the connection of a consumer whose live view ended open, silent, until it hangs up.

        Closing it instead would make Home Assistant's players log errors and
        reconnect in a loop for as long as the view stays open.
        """
        try:
            while await reader.read(65536):
                pass
        except OSError:
            pass
        finally:
            writer.close()

    # ---------------------------------------------------------------- session
    async def _open(self, camera: Any, *, multi: bool = False) -> Any:
        """Ask Blink for a live stream, retrying its transient 'busy' answer."""
        # A group must not turn a busy answer into a burst of retries.
        attempts = 1 if multi else START_ATTEMPTS
        for attempt in range(1, attempts + 1):
            try:
                if self._open_stream is not None:
                    return await self._open_stream(camera)
                return await camera.init_livestream()
            except StreamRefused:
                if attempt == attempts:
                    raise
            except KeyError as err:
                # BlinkPy found no stream address in Blink's reply.
                if err.args != ("server",) or attempt == attempts:
                    raise
            _LOGGER.debug("%s: Blink did not start the live view, trying again", self._name)
            await asyncio.sleep(START_RETRY_DELAY)
        raise RuntimeError("unreachable")

    async def _run(self) -> None:
        acquired = False
        started: float | None = None
        camera = stream = feed = None
        reason = ENDED_FAILED
        problem = ""  # what went wrong, in words that are safe to log
        protocol = None
        looked = ""  # what Blink's answer looked like, when no stream came of it
        turned_away = ""  # why the consumers were not served at all, if they were not
        try:
            # The camera rests between live views. A consumer that arrives early waits
            # here instead of being turned away, so opening a view again just works.
            rest = self._next_start - monotonic()
            if rest > 0:
                await asyncio.sleep(rest)
            self._drop_departed()
            if not self._waiting:
                return  # whoever asked has gone: do not wake the camera
            # No await between this check and acquire(): the last slot cannot be taken twice.
            if self._global_lock.locked():
                turned_away = self._limit_reason()
                return
            await self._global_lock.acquire()
            acquired = True
            camera = self._camera()
            if camera is None:
                turned_away = "camera unavailable"
                return
            if self._open_stream is None and not callable(getattr(camera, "init_livestream", None)):
                turned_away = "camera not supported"
                return
            loop = asyncio.get_running_loop()
            multi = getattr(self._global_lock, "limit", 1) > 1
            self._video_at = None
            self.start_failed = False
            self._hard_stop = loop.time() + self._allowance_left()
            # First the time allowed for video to arrive; _video_started() then
            # replaces it with the viewing time.
            deadline = asyncio.timeout_at(min(loop.time() + self._start_seconds, self._hard_stop))
            self._deadline = deadline
            self._nobody_left = loop.create_future()
            self.live = True
            _LOGGER.info("%s: starting live view", self._name)
            self._notify()
            try:
                async with deadline:
                    # Space the initial BlinkPy calls. Never serialize video,
                    # status checks, White WebRTC signalling or cleanup.
                    gate = self._global_lock.start_lock if multi else nullcontext()
                    async with gate:
                        if multi:
                            await self._global_lock.pace_start()
                            self._drop_departed()
                            if self._closed or not self._waiting:
                                reason = ENDED_VIEWER
                                return
                            if self._camera() is not camera:
                                turned_away = "camera changed during startup"
                                return
                        started = monotonic()
                        stream = await self._open(camera, multi=multi)
                    self._stream = stream
                    self._admit()
                    # One pass of the event loop: BlinkPy registers the consumers, and the
                    # join of a consumer that already hung up finishes straight away.
                    await asyncio.sleep(0)
                    if self._everyone_left():
                        reason = ENDED_VIEWER
                        return
                    feed = asyncio.create_task(stream.feed())
                    await asyncio.wait({feed, self._nobody_left}, return_when=asyncio.FIRST_COMPLETED)
                    if self._everyone_left():
                        reason = ENDED_VIEWER
                    elif feed.done() and not feed.cancelled() and feed.exception() is not None:
                        # Never log exception text: it can contain addresses or tokens.
                        # (StreamFailed is ours and carries words chosen for the log.)
                        failure = feed.exception()
                        if isinstance(failure, StreamFailed):
                            problem = str(failure)
                        else:
                            problem = f"failed with {type(failure).__name__}"
                    else:
                        reason = ENDED_UPSTREAM
            except TimeoutError:
                if started is None:
                    # No start request was made. Apply the failed-start rest
                    # without billing the time behind another camera.
                    started = monotonic()
                    problem = "timed out waiting for another camera to start"
                elif not deadline.expired():
                    problem = "Blink did not answer in time"
                elif self._video_at is not None or loop.time() >= self._hard_stop:
                    reason = ENDED_LIMIT
                else:
                    problem = f"no video arrived within {self._start_seconds:.0f} s"
            except (NotImplementedError, StreamUnsupported) as err:
                # This offer cannot be used. Do not infer what Blink might offer later.
                reason = ENDED_UNSUPPORTED
                self.unsupported = True
                looked = _diagnostics_of(err)
                protocol = getattr(err, "offered_protocol", None)
                offered = f" ({err})" if isinstance(err, StreamUnsupported) and str(err) else ""
                problem = (
                    f"Blink offered an unsupported transport{offered} for this request. "
                    "Live view is paused until the integration is reloaded"
                )
            except StreamRefused as err:
                problem = f"Blink did not start the live view ({err})"
                looked = _diagnostics_of(err)
                protocol = getattr(err, "offered_protocol", None)
            except StreamFailed as err:
                problem = str(err)
                looked = _diagnostics_of(err)
                protocol = getattr(err, "offered_protocol", None)
            except KeyError as err:
                if err.args == ("server",):
                    problem = "Blink returned no stream address (camera busy, offline or throttled)"
                else:
                    problem = "failed with KeyError"
            except asyncio.CancelledError:
                reason = ENDED_STOPPED
                raise
            except Exception as exc:
                problem = f"failed with {type(exc).__name__}"
        finally:
            self._ending = True
            self._stream = None
            self._deadline = None
            # Consumers that were shown video by a live view which then ended under them
            # are kept connected but silent; all others are disconnected.
            watched = started is not None and reason in _ENDED_WHILE_WATCHED
            try:
                await self._clean_up(camera, stream, feed, keep_consumers=watched)
            finally:
                now = monotonic()
                if started is not None:
                    seconds = now - started
                    self._usage.append((now, seconds))
                    self._next_start = now + self._cooldown_seconds
                    self.last_protocol, self.last_evidence = _observation(stream, protocol, reason)
                    self.last_ended = reason
                    self.start_failed = watched and self._video_at is None and reason != ENDED_LIMIT
                    if watched:
                        self._held = True
                        self._last_attempt = now
                    if self.start_failed:
                        self._no_start_before = now + self._failed_rest_seconds
                        self._failure_unreported = True
                    summary = self._summary(stream, self._describe)
                    detail = "; ".join(part for part in (problem, summary) if part)
                    self.last_detail = detail
                    self.last_diagnostics = self._summary(stream, self._diagnose) or looked
                    # One line per live view. A warning when it did not go as asked: something
                    # failed, or Blink ended it before it had shown much (or anything).
                    cut_short = reason == ENDED_UPSTREAM and (
                        self._video_at is None or now - self._video_at < SHORT_VIEW_SECONDS
                    )
                    _LOGGER.log(
                        logging.WARNING if problem or cut_short else logging.INFO,
                        "%s: live view ended after %.0f s (%s)%s",
                        self._name, seconds, reason, f": {detail}" if detail else "",
                    )
                    if self.last_diagnostics:
                        # For a live view that showed nothing this belongs next to the line
                        # above; for one that played it is only wanted for comparing.
                        _LOGGER.log(
                            logging.WARNING if self.start_failed or problem else logging.DEBUG,
                            "%s: what Blink's answer and its video server looked like: %s",
                            self._name, self.last_diagnostics,
                        )
                if acquired:
                    self._global_lock.release()
                self.live = False
                self._nobody_left = None
                self._notify()
                if turned_away:
                    self._turned_away(turned_away)

    def _summary(self, stream: Any, how: Callable[[Any], str] | None) -> str:
        """A line about the live view, in the words of whoever provided the stream."""
        if stream is None or how is None:
            return ""
        try:
            return str(how(stream) or "")
        except Exception as exc:  # a report must never get in the way of the clean-up
            _LOGGER.debug("%s: no summary of the live view (%s)", self._name, type(exc).__name__)
            return ""

    async def _clean_up(
        self, camera: Any, stream: Any, feed: asyncio.Task | None, *, keep_consumers: bool
    ) -> None:
        """Stop BlinkPy, make sure Blink is told to stop, and settle the local consumers."""
        # BlinkPy tells Blink to stop from the polling loop inside feed(), which only
        # runs once its media connection exists. If feed() never got that far (nobody
        # left to serve, still connecting, or the connection failed) we must do it.
        blinkpy_will_stop = (
            feed is not None
            and getattr(stream, "target_writer", None) is not None
            and not (feed.done() and not feed.cancelled() and feed.exception() is not None)
        )
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                _LOGGER.warning("%s: BlinkPy stream stop failed (%s)", self._name, type(exc).__name__)
        try:
            async with asyncio.timeout(STOP_GRACE_SECONDS):
                if feed is not None:
                    # An upstream disconnect can put feed() in its own bounded
                    # teardown before the viewer leaves. Cancelling it there
                    # interrupts the stop request or its one remaining retry.
                    if not feed.done() and not self._feed_closing(stream):
                        feed.cancel()
                    await asyncio.gather(feed, return_exceptions=True)
                    # BlinkPy sends its stop request from a task of its own, and a cancelled
                    # feed() returns without waiting for it. Wait here, so the request has
                    # really gone out before the camera is released or Home Assistant exits.
                    unfinished = self._tasks_of(stream)
                    if unfinished:
                        await asyncio.wait(unfinished)
                if stream is not None and not blinkpy_will_stop and self._send_stop is not None:
                    await self._send_stop(camera, stream)
        except TimeoutError:
            _LOGGER.warning("%s: stopping the live view took too long", self._name)
        except Exception as exc:
            _LOGGER.warning("%s: could not confirm the stop with Blink (%s)", self._name, type(exc).__name__)

        joins = tuple(self._joins)
        for task in joins:
            task.cancel()
        if joins:
            await asyncio.gather(*joins, return_exceptions=True)
        waiting, self._waiting = self._waiting, []
        viewers, self._viewers = self._viewers, {}
        fed, self._fed = self._fed, set()
        consumers = waiting + [(reader, writer) for writer, reader in viewers.items()]
        leaving = []
        for reader, writer in consumers:
            # Only a consumer that has been shown video may stay, silent. One that got
            # nothing is still waiting for the first bytes, and go2rtc waits for those
            # without a time limit: it must be told that nothing is coming.
            if keep_consumers and not self._closed and writer in fed:
                task = asyncio.create_task(self._linger(reader, writer))
                self._lingering.add(task)
                task.add_done_callback(self._lingering.discard)
            else:
                leaving.append(writer)
        for writer in leaving:
            writer.close()
        for writer in leaving:
            try:
                async with asyncio.timeout(2):
                    await writer.wait_closed()
            except (OSError, TimeoutError):
                pass

    @staticmethod
    def _tasks_of(stream: Any) -> set[asyncio.Task]:
        """Tasks still running a method of this BlinkPy stream object."""
        current = asyncio.current_task()
        found = set()
        for task in asyncio.all_tasks():
            if task is current or task.done():
                continue
            frame = getattr(task.get_coro(), "cr_frame", None)
            if frame is not None and frame.f_locals.get("self") is stream:
                found.add(task)
        return found

    # ------------------------------------------------------------------ close
    async def close(self) -> None:
        """Stop listening and end the current session, telling Blink to stop."""
        async with self._server_lock:
            self._closed = True
            server, self._server = self._server, None
            if server is not None:
                server.close()  # stop accepting; existing connections are ended below
            session = self._session
            if session is not None and not session.done():
                # A session that is already cleaning up must not be cancelled again:
                # that would abort the stop request to Blink.
                if not self._ending:
                    session.cancel()
                await asyncio.wait({session}, timeout=STOP_GRACE_SECONDS + 5)
            # Anything still connected is dropped here: consumers kept after their live
            # view ended, and any accepted a moment ago whose session never got to run.
            lingering = tuple(self._lingering)
            for task in lingering:
                task.cancel()
            if lingering:
                await asyncio.gather(*lingering, return_exceptions=True)
            waiting, self._waiting = self._waiting, []
            viewers, self._viewers = self._viewers, {}
            for writer in [writer for _, writer in waiting] + list(viewers):
                writer.close()
            if server is not None:
                try:
                    async with asyncio.timeout(5):
                        await server.wait_closed()
                except TimeoutError:
                    pass
