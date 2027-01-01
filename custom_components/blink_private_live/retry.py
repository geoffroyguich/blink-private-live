"""One failed Multiview tile can be re-opened without reloading its siblings."""
from __future__ import annotations

import asyncio
from time import monotonic
from uuid import uuid4

import voluptuous as vol

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, service

from .const import DAILY_LIVE_SECONDS, DOMAIN, RETRY_REST_SECONDS, START_SECONDS
from .readings import readings
from .snapshots import visible

ACTION = "retry_live_view"


class RetryGate:
    """The timer only exposes a button. Only a tap re-enables the player."""

    def __init__(self, notify):
        self._notify = notify
        self._handle = None
        self._until = 0.0
        self._hls_until = 0.0
        self._closed = False
        self.state = "clear"
        self._next_player = "alternate"
        # Identify this entity instance in stale dashboards without a camera
        # serial, Blink ID or persistent registry ID. This is not authorization.
        self.reference = uuid4().hex

    @property
    def prefer_hls(self):
        """Briefly offer HLS alone to the replacement player on a relay camera."""
        return not self._closed and monotonic() < self._hls_until

    def started(self):
        # A WebRTC player remembers its transport even after detaching.
        # Switch to the other conditional card on the first retry. Keep
        # reusing that HLS player on subsequent failures of this attempt.
        # A later regular opening can start on either branch.
        if self.state in ("clear", "alternate") and not self.prefer_hls:
            self._next_player = "alternate" if self.state == "clear" else "clear"

    def ended(self):
        self._hls_until = 0.0

    def failed(self, until=0.0):
        self.ended()
        if self._closed:
            return
        if self._handle:
            self._handle.cancel()
        now = monotonic()
        self._until = max(now + RETRY_REST_SECONDS, until)
        self.state = "resting"
        self._handle = asyncio.get_running_loop().call_later(self._until - now, self._ready)

    def _ready(self):
        self._handle = None
        if self._closed or self.state != "resting":
            return
        remaining = self._until - monotonic()
        if remaining > 0:
            self._handle = asyncio.get_running_loop().call_later(remaining, self._ready)
            return
        self.state = "ready"
        self._notify()

    def retry(self, *, direct=False):
        if self._closed or self.state != "ready" or monotonic() < self._until:
            raise HomeAssistantError("Wait for Retry live on a failed camera.")
        # go2rtc can omit the URL of an active MPEG-TS producer. Then HA
        # cannot parse its stream list to open another WebRTC feed. Route
        # this one manual retry through HA's HLS player. If the page has
        # gone away, expire the hint without creating any player or timer.
        self._hls_until = 0.0 if direct else monotonic() + START_SECONDS
        self.state = "clear" if direct else self._next_player
        self._notify()

    def close(self):
        self._closed = True
        if self._handle:
            self._handle.cancel()
            self._handle = None


def register_retry(hass):
    """No stream creation or Blink requests here. An open tile supplies the viewer."""
    async def retry(call):
        if not call.context.user_id:
            raise HomeAssistantError("A signed-in administrator is required.")
        matches = [
            (ctx, cam) for ctx in hass.data.get(DOMAIN, {}).values()
            if ctx.dashboard is not None and ctx.photos and not ctx.photos.closed
            for cam in ctx.dashboard_cameras
            if cam.entity_id == call.data["camera"] and visible(cam)
            and cam.retry_gate.reference == call.data["tile"]
        ]
        if len(matches) != 1:
            raise HomeAssistantError("The camera changed. Reopen Blink Multiview.")
        ctx, cam = matches[0]
        # Synchronous checks and reset on the HA loop. The real connection
        # still goes through the normal admission and cooldown checks.
        source = cam._current_camera()
        if source is None or readings(source)["blink_connectivity"] == "Offline":
            raise HomeAssistantError("Blink last reported this camera offline or unavailable.")
        if ctx.session_lock.locked():
            raise HomeAssistantError("The simultaneous camera limit has been reached.")
        relay = cam._relay
        if relay is None or not cam.supported_features:
            raise HomeAssistantError("Live view is unavailable for this camera.")
        if cam.direct_white:
            if (relay.disabled or relay.call is not None or monotonic() < relay.until
                    or (DAILY_LIVE_SECONDS and DAILY_LIVE_SECONDS - relay.seconds() < 1)):
                raise HomeAssistantError("This camera is busy, resting or at its viewing limit.")
        elif relay.busy or relay.would_refuse():
            raise HomeAssistantError("This camera is busy, resting or at its viewing limit.")
        cam.retry_gate.retry(direct=cam.direct_white)

    service.async_register_admin_service(
        hass, DOMAIN, ACTION, retry,
        vol.Schema({vol.Required("camera"): cv.entity_id,
                    vol.Required("tile"): vol.All(str, vol.Match(r"^[0-9a-f]{32}\Z"))},
                   extra=vol.PREVENT_EXTRA),
    )
