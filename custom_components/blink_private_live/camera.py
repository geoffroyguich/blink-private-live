"""Cached snapshots and private live relay for existing Blink cameras."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.device_registry import DeviceInfo

from .const import (
    COOLDOWN_SECONDS,
    DAILY_LIVE_SECONDS,
    DOMAIN,
    HLS_ALONGSIDE_WEBRTC,
    REARM_QUIET_SECONDS,
    RETRY_REST_SECONDS,
    SEND_LIVEVIEW_TOKEN,
    START_SECONDS,
    TRUST_ALL_LISTED_CERTIFICATES,
    VIDEO_SERVER_CHECK,
    VIEW_SECONDS,
    WHITE_WEBRTC,
)
from .models import family, model_name
from .relay import ENDED_FAILED, ENDED_UPSTREAM, LocalLiveRelay, StreamFailed
from .retry import RetryGate
from .snapshots import Photo, metadata

_LOGGER = logging.getLogger(__name__)

try:
    from .white_rtc import Direct
except Exception:
    # Never fall back to a legacy liveview on a camera selected for direct use.
    Direct = None

try:
    # The live stream that checks the video server, signs in with the token and
    # ends a live view properly; see live.py.
    from .live import describe, diagnose, open_live_stream, tell_blink_done

    _LIVE_PROBLEM = ""
except Exception as exc:  # a file of this integration is missing, or BlinkPy is laid out differently
    describe = diagnose = open_live_stream = tell_blink_done = None
    _LIVE_PROBLEM = type(exc).__name__

# How long a request for a stream waits for a live view that is just being closed.
SETTLE_SECONDS = 6.0


def _check_mode() -> str:
    """VIDEO_SERVER_CHECK as it is understood. Anything unknown is read as the strictest."""
    mode = VIDEO_SERVER_CHECK.strip().lower() if isinstance(VIDEO_SERVER_CHECK, str) else ""
    return mode if mode in ("require", "auto", "off") else "require"


def _live_view_off() -> str:
    """Why live view is switched off for the whole installation, if it is.

    When this integration's own stream code cannot be loaded, BlinkPy's stream is
    NOT used in its place: that one sends the sign-in to whoever answers. Only
    someone who has set the check to "off" has asked for exactly that.
    """
    if open_live_stream is None and _check_mode() != "off":
        return (
            "live view is switched off: the part of this integration that checks Blink's video "
            f"server could not be loaded ({_LIVE_PROBLEM}), and the unchecked connection is not used instead"
        )
    return ""


async def async_setup_entry(hass, entry, async_add_entities):
    context = hass.data[DOMAIN][entry.entry_id]
    off = _live_view_off()
    if off:
        _LOGGER.error(
            "Blink Private Live: %s. The cameras keep their cached images. Check that every file of "
            "the integration is in place and restart Home Assistant",
            off,
        )
    elif open_live_stream is None:
        _LOGGER.warning(
            "Blink Private Live: its own stream code could not be loaded (%s). VIDEO_SERVER_CHECK is "
            '"off", so BlinkPy\'s own live stream is used as it is',
            _LIVE_PROBLEM,
        )
    elif _check_mode() != "require":
        _LOGGER.warning(
            'Blink Private Live: VIDEO_SERVER_CHECK is "%s". A video server that has not proved that '
            "it is Blink's is still signed in to (see const.py)",
            _check_mode(),
        )
    entities = []
    seen: set[str] = set()
    for source_id in context.source_ids:
        source = hass.config_entries.async_get_entry(source_id)
        cameras = getattr(getattr(getattr(source, "runtime_data", None), "api", None), "cameras", None)
        for camera in (cameras or {}).values():
            serial = str(getattr(camera, "serial", "") or "")
            if not serial or serial in seen:
                continue
            if not callable(getattr(camera, "init_livestream", None)):
                continue
            seen.add(serial)
            use_direct = (
                entry.options.get(WHITE_WEBRTC) is True
                and str(getattr(camera, "product_type", "")).lower() == "white"
            )
            cls = DirectWhiteCamera if use_direct else PrivateLiveCamera
            entities.append(cls(source_id, camera, context, entry))
    async_add_entities(entities)


def _recording(stream: Any) -> bool:
    """Whether Home Assistant is writing a recording from this stream object."""
    try:
        return any(name != "hls" for name in stream.outputs())
    except Exception:
        return False


async def _tell_blink_to_stop(camera: Any, stream: Any) -> None:
    """End a live view that was never streamed (and so never stopped by the stream itself)."""
    if tell_blink_done is not None:
        await tell_blink_done(camera, stream)
        return
    command_id = getattr(stream, "command_id", None)
    sync = getattr(camera, "sync", None)
    if command_id is None or sync is None:
        return
    # Already imported by the official Blink integration; this is the same call
    # BlinkPy makes at the end of a normal live view.
    from blinkpy import api

    await api.request_command_done(sync.blink, camera.network_id, command_id)


class PrivateLiveCamera(Camera):
    direct_white = False
    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(self, source_id, camera, context, entry):
        super().__init__()
        self._source_id = source_id
        self._private_entry = entry
        self._live_context = context
        self._serial = str(camera.serial)
        name = str(getattr(camera, "name", None) or self._serial)
        self._attr_name = f"{name} Private Live"
        # The serial alone: stable if the official integration is removed and
        # added again, and free of characters that need escaping in go2rtc.
        self._attr_unique_id = f"{self._serial}-private-live"
        self._attr_supported_features = (
            CameraEntityFeature(0) if _live_view_off() else CameraEntityFeature.STREAM
        )
        code = model_name(camera)
        label = family(camera)
        self._identity = {
            "blink_model_code": code,
            "blink_model_family": label,
            "live_view_path": "Direct WebRTC" if self.direct_white else "Blink relay",
        }
        device_model = label if label != "Unknown" else "Camera"
        if code and code != "unlisted":
            device_model = f"{label} · {code}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._serial)},
            name=self._attr_name,
            manufacturer="Blink",
            model=device_model,
        )
        self._photo = Photo()
        self.retry_gate = RetryGate(self.async_write_ha_state)
        self._observed_live = False
        self._preload_warned = False
        # What live views of this camera have found out about Blink's video server.
        self._server_memory: dict = {}
        context.server_memories.append(self._server_memory)
        # Home Assistant's own stream object (HLS) belongs to one live view: the
        # relay's number of the live view it serves or served, once there is one.
        self._hls_lock = asyncio.Lock()
        self._stream_serial: int | None = None
        self._relay = self._make_backend(context, name)
        if self._relay is not None:
            context.relays.append(self._relay)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        # Only refresh metadata. A limit change must never arm a stream.
        listeners = self._live_context.limit_listeners
        refresh = self.async_write_ha_state
        cameras = self._live_context.dashboard_cameras
        cameras.add(self)
        self.async_on_remove(lambda: cameras.discard(self))
        self.async_on_remove(self.retry_gate.close)
        listeners.add(refresh)
        self.async_on_remove(lambda: listeners.discard(refresh))

    def _make_backend(self, context, name):
        return LocalLiveRelay(
            self._camera_for_live,
            context.session_lock,
            start_seconds=START_SECONDS,
            view_seconds=VIEW_SECONDS,
            cooldown_seconds=COOLDOWN_SECONDS,
            rearm_quiet_seconds=REARM_QUIET_SECONDS,
            failed_rest_seconds=RETRY_REST_SECONDS,
            daily_live_seconds=DAILY_LIVE_SECONDS,
            name=name,
            open_stream=self._open_stream,
            send_stop=_tell_blink_to_stop,
            describe=describe,
            diagnose=diagnose,
            on_change=self._relay_changed,
            on_refused=self._relay_refused,
        )

    async def _open_stream(self, camera: Any) -> Any:
        """Ask Blink for a live view, signing in to its video server as the Blink app does."""
        if open_live_stream is None:
            off = _live_view_off()
            if off:
                raise StreamFailed(off)
            return await camera.init_livestream()  # the check is "off": BlinkPy's own stream
        # Home Assistant updates this entry in place when options are saved.
        # A change takes effect on the next request without reloading cameras.
        approved = self._private_entry.options.get("white_host_hash")
        if approved:
            self._server_memory["white_host_hash"] = approved
        else:
            self._server_memory.pop("white_host_hash", None)
        return await open_live_stream(
            camera,
            send_token=SEND_LIVEVIEW_TOKEN,
            check=_check_mode(),
            memory=self._server_memory,
            accept_listed=TRUST_ALL_LISTED_CERTIFICATES is True,
        )

    def _current_camera(self):
        """Find this camera in whatever the official Blink integration holds right now.

        Looked up on every use, by serial number, so the entity keeps working after
        the official integration reloads or the camera is renamed in the Blink app.
        """
        if self.hass is None:
            return None
        source = self.hass.config_entries.async_get_entry(self._source_id)
        if source is None or source.state is not ConfigEntryState.LOADED:
            return None
        coordinator = getattr(source, "runtime_data", None)
        if coordinator is None or not getattr(coordinator, "last_update_success", False):
            return None
        cameras = getattr(getattr(coordinator, "api", None), "cameras", None) or {}
        for camera in cameras.values():
            if str(getattr(camera, "serial", "")) == self._serial:
                return camera
        return None

    def _camera_for_live(self):
        """The camera, unless Home Assistant is set to keep this stream open all the time."""
        settings = getattr(self.stream, "dynamic_stream_settings", None)
        if getattr(settings, "preload_stream", False):
            return None
        return self._current_camera()

    def _relay_changed(self) -> None:
        if self._relay.unsupported:
            # No live view for this model: stop offering it, keep the cached image.
            self._attr_supported_features = CameraEntityFeature(0)
        if self.hass is None or self.entity_id is None:
            return
        if self.stream is not None and self._stream_serial is None and self._relay.active:
            self._stream_serial = self._relay.session_serial  # this live view runs through it
        if self._relay.live:
            if not self._observed_live:
                self.retry_gate.started()
            self._observed_live = True
        elif self._observed_live:
            self._observed_live = False
            if self._relay.last_ended in (ENDED_FAILED, ENDED_UPSTREAM):
                self.retry_gate.failed()
            else:
                self.retry_gate.ended()
        if self._relay.take_failed_start() and self.stream is not None:
            # Home Assistant's own stream worker (HLS) would go on retrying a stream
            # that never started for as long as it exists, and wake the camera much
            # later, when nobody is looking any more. End it; opening the camera
            # again makes a new one.
            stream, self.stream = self.stream, None
            self._stream_serial = None
            self.hass.async_create_task(self._stop_stream_worker(stream))
        self.async_write_ha_state()

    def _relay_refused(self) -> None:
        """A local consumer was turned away while no live view was running or starting.

        If that consumer is Home Assistant's own stream worker, it would now try
        again by itself, later and later, and could wake the camera when nobody is
        watching any more. End it. (A recording in progress is left alone.)
        """
        stream = self.stream
        if stream is None or self.hass is None or self._relay.active or _recording(stream):
            return
        self.stream = None
        self._stream_serial = None
        self.hass.async_create_task(self._stop_stream_worker(stream))

    def _stale(self, stream) -> bool:
        """Whether Home Assistant's stream object belongs to a live view that is over."""
        if self._stream_serial is None:
            return False  # no live view has run through it yet
        return not (self._relay.active and self._stream_serial == self._relay.session_serial)

    async def _retire(self, stream) -> None:
        """Take a stream object of a live view that is over out of use, with its old pictures."""
        if _recording(stream):
            # Home Assistant is still writing a recording from it: only its HLS
            # output goes, so that nothing old is handed out as live.
            try:
                output = stream.outputs().get("hls")
                if output is not None:
                    await stream.remove_provider(output)
            except Exception as exc:
                _LOGGER.debug("%s: removing the old HLS output failed (%s)", self._attr_name, type(exc).__name__)
            return
        self.stream = None
        self._stream_serial = None
        # Its worker may sit on a connection that is kept open for it, and can only
        # be stopped once that connection ends.
        self._relay.release()
        await self._stop_stream_worker(stream)

    async def _stop_stream_worker(self, stream) -> None:
        try:
            await stream.stop()
        except Exception as exc:
            _LOGGER.debug("%s: stopping the stream worker failed (%s)", self._attr_name, type(exc).__name__)

    @property
    def available(self):
        return self._current_camera() is not None

    @property
    def extra_state_attributes(self):
        return {
            **metadata(self),
            "multiview_retry": self.retry_gate.state if self._attr_supported_features else "unsupported",
            "max_live_cameras": self._live_context.session_lock.limit,
            **self._identity,
            "last_live_protocol": self._relay.last_protocol,
            "last_live_evidence": self._relay.last_evidence,
            "last_live_view": self._relay.last_ended,
            "last_live_view_detail": self._relay.last_detail or _live_view_off(),
            # What Blink's answer and its video server looked like, in the same form
            # for a camera that plays and for one that does not (see live.py).
            "last_live_view_diagnostics": self._relay.last_diagnostics,
            "live_seconds_last_24h": self._relay.live_seconds_today(),
        }

    @property
    def camera_capabilities(self):
        """Tell the dashboard to use WebRTC alone when Home Assistant can provide it.

        Offered both, the dashboard starts HLS and WebRTC together and drops HLS once
        WebRTC plays, but Home Assistant's HLS worker then stays connected for another
        30-60 s, which would keep a battery camera awake after the view is closed.
        Home Assistant marks this property as final; if a later release changes how it
        works, this falls back to the stock behaviour.
        """
        capabilities = super().camera_capabilities
        try:
            kinds = capabilities.frontend_stream_types
            if not self.direct_white and self.retry_gate.prefer_hls:
                hls = {kind for kind in kinds if getattr(kind, "value", kind) == "hls"}
                if hls:
                    return replace(capabilities, frontend_stream_types=hls)
            if HLS_ALONGSIDE_WEBRTC:
                return capabilities
            without_hls = {kind for kind in kinds if getattr(kind, "value", kind) != "hls"}
            if without_hls and without_hls != kinds:
                return replace(capabilities, frontend_stream_types=without_hls)
        except Exception:
            pass
        return capabilities

    async def _preload_enabled(self) -> bool:
        """'Preload stream' keeps a stream open permanently: never do that on battery."""
        try:
            from homeassistant.components.camera import get_dynamic_camera_stream_settings

            settings = await get_dynamic_camera_stream_settings(self.hass, self.entity_id)
        except Exception:
            return False
        enabled = bool(getattr(settings, "preload_stream", False))
        if enabled and not self._preload_warned:
            _LOGGER.warning(
                "%s: 'Preload stream' is switched on for this camera, so live view is off. "
                "Preloading would keep a battery camera awake; switch it off in the camera's settings",
                self._attr_name,
            )
        self._preload_warned = enabled
        return enabled

    async def async_camera_image(self, width=None, height=None):
        """Return only an existing image: never request a snapshot."""
        camera = self._current_camera()
        image = getattr(camera, "image_from_cache", None)
        return bytes(image) if image else None

    async def stream_source(self):
        if _live_view_off() or self._relay.unsupported or not self.available:
            return None
        if await self._preload_enabled():
            return None
        # A quick WebRTC reopen can arrive while Blink is still answering
        # the previous stop request. Wait before arming so the previous
        # session cannot overwrite the new request as it finishes.
        if self._relay.ending and not await self._relay.settled(SETTLE_SECONDS):
            _LOGGER.info("%s: previous live view is still closing", self._attr_name)
            return None
        self._relay.arm()
        return await self._relay.url()

    async def async_create_stream(self):
        # Home Assistant calls this for every HLS request (a view being opened, or
        # play_stream / record), but asks stream_source() only the first time.
        if _live_view_off() or self._relay.unsupported or not self.available:
            return None
        if await self._preload_enabled():
            return None
        async with self._hls_lock:
            if self._relay.ending and not await self._relay.settled(SETTLE_SECONDS):
                # The live view before this one is still being closed, and Blink has
                # not answered yet. Nothing can start cleanly now.
                _LOGGER.info("%s: asked for a stream while the last live view is still closing", self._attr_name)
                return None
            refusal = self._relay.would_refuse()
            if refusal is not None:
                # A consumer would be turned away right now (the camera rests after a
                # failed start, another camera is live, ...). Home Assistant's stream
                # worker would then try again by itself, later and later, and could
                # wake the camera when nobody is watching any more: do not start one.
                # (Home Assistant words this refusal as "does not support play stream".)
                _LOGGER.info("%s: not starting a stream now (%s)", self._attr_name, refusal)
                return None
            stream = self.stream
            if stream is not None and self._stale(stream):
                # Left over from a live view that is over. It holds that view's pictures
                # and would hand them out as "live". A new request gets a new one.
                await self._retire(stream)
            self._relay.arm()
            before = self.stream
            made = await super().async_create_stream()
            if made is not None and made is not before:
                self._stream_serial = self._relay.session_serial if self._relay.active else None
            return made

    async def async_will_remove_from_hass(self):
        # Signal the worker to stop and close its sockets together. Waiting for
        # the worker first can stall when the relay finishes a live view during
        # unload and keeps that worker's connection open but silent.
        stream, self.stream = self.stream, None
        if stream is not None:
            await asyncio.gather(self._stop_stream_worker(stream), self._relay.close())
        else:
            await self._relay.close()
        if self._relay in self._live_context.relays:
            self._live_context.relays.remove(self._relay)
        # Several cameras may have identical (or empty) dictionaries.
        memories = getattr(self._live_context, "server_memories", None)
        if memories is not None:
            memories[:] = [item for item in memories if item is not self._server_memory]
        await super().async_will_remove_from_hass()


class DirectWhiteCamera(PrivateLiveCamera):
    """Native WebRTC on model white only. Never provide a relay or HLS URL."""

    direct_white = True

    def _make_backend(self, context, name):
        if Direct is None or _live_view_off() or _check_mode() != "require":
            self._attr_supported_features = CameraEntityFeature(0)
            _LOGGER.error("Direct White WebRTC unavailable. Check component files and strict mode")
            return None
        return Direct(context.session_lock, self._direct_camera, self._write_direct)

    def _direct_camera(self):
        camera = self._current_camera()
        if (camera is None or self._private_entry.options.get(WHITE_WEBRTC) is not True
                or model_name(camera) != "white"):
            return None
        return camera

    def _write_direct(self):
        if self.hass is not None and self.entity_id is not None:
            if self._relay.call is None and self._relay.result in (ENDED_FAILED, ENDED_UPSTREAM):
                self.retry_gate.failed(self._relay.until)
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self):
        if self._relay is None:
            return {
                **metadata(self),
                "max_live_cameras": self._live_context.session_lock.limit,
                "multiview_retry": "unsupported",
                **self._identity,
                "last_live_protocol": None,
                "last_live_evidence": "Unavailable",
                "last_live_view": "unavailable",
                "last_live_view_detail": "White WebRTC needs a complete installation and strict mode",
                "last_live_view_diagnostics": "direct WebRTC disabled",
                "live_seconds_last_24h": 0,
            }
        return {**metadata(self), **self._identity, **self._relay.attributes(),
                "multiview_retry": self.retry_gate.state,
                "max_live_cameras": self._live_context.session_lock.limit}

    async def stream_source(self):
        return None

    async def async_create_stream(self):
        return None

    async def async_handle_async_webrtc_offer(self, offer_sdp, session_id, send_message):
        if self._relay is None:
            return
        # Register before any await. A dashboard can close while preloading
        # settings or the camera list are being read.
        self._relay.offer(self.hass, session_id, offer_sdp, send_message, self._preload_enabled)

    async def async_on_webrtc_candidate(self, session_id, candidate):
        if self._relay is not None:
            self._relay.candidate(session_id, candidate)

    def close_webrtc_session(self, session_id):
        if self._relay is not None:
            self._relay.stop(session_id)

    async def async_will_remove_from_hass(self):
        if self._relay is not None:
            await self._relay.close()
            if self._relay in self._live_context.relays:
                self._live_context.relays.remove(self._relay)
        memories = self._live_context.server_memories
        memories[:] = [item for item in memories if item is not self._server_memory]
        await Camera.async_will_remove_from_hass(self)
