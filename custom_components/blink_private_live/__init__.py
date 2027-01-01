"""Expose live cameras from the already authenticated core Blink integration."""

import asyncio
import logging
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import DOMAIN, SHOW_DASHBOARD, WHITE_WEBRTC
from .retry import register_retry
from .slots import SessionSlots, configured_limit
from .snapshots import PhotoQueue, register
from .security import register_security

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.CAMERA]


@dataclass
class LiveContext:
    """Which Blink entries to follow, shared camera slots, and the open relays."""

    source_ids: list[str]
    session_lock: SessionSlots
    relays: list = field(default_factory=list)
    limit_listeners: set = field(default_factory=set, repr=False)
    dashboard_cameras: set = field(default_factory=set, repr=False)
    options: dict = field(default_factory=dict, repr=False)
    dashboard: object | None = field(default=None, repr=False)
    photos: PhotoQueue | None = field(default=None, repr=False)
    server_memories: list[dict] = field(default_factory=list, repr=False)


async def async_setup(hass, config):
    register(hass)
    register_security(hass)
    register_retry(hass)
    return True


def _sync_dashboard(hass, context, enabled):
    """Only the integration's single generated panel is ours to manage."""
    try:
        panel = context.dashboard
        if enabled and panel is None:
            from .dashboard import Multiview
            panel = Multiview(hass, context)
            if problem := panel.install():
                _LOGGER.warning("Could not add Blink Multiview (%s)", problem)
            else:
                context.dashboard = panel
        elif panel is not None:
            if enabled:
                panel.changed()
            else:
                panel.remove()
                context.dashboard = None
    except Exception as exc:
        _LOGGER.warning("Blink Multiview unavailable (%s)", type(exc).__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    source_ids = [
        source.entry_id
        for source in hass.config_entries.async_entries("blink")
        if source.state is ConfigEntryState.LOADED
        and getattr(getattr(getattr(source, "runtime_data", None), "api", None), "cameras", None)
    ]
    if not source_ids:
        raise ConfigEntryNotReady("No loaded official Blink cameras found")
    context = LiveContext(source_ids, SessionSlots(configured_limit(entry.options)))
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = context
    context.options = dict(entry.options)
    context.photos = PhotoQueue(hass, entry, context)

    async def _stop_live_views(_event) -> None:
        context.photos.close()
        # Home Assistant does not unload integrations when it shuts down, so end any
        # running live view here while Blink can still be told to stop.
        await asyncio.gather(*(relay.close() for relay in tuple(context.relays)), return_exceptions=True)

    stop_listener = hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _stop_live_views)
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        stop_listener()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise
    entry.async_on_unload(stop_listener)
    context.photos.attach()
    _sync_dashboard(hass, context, entry.options.get(SHOW_DASHBOARD) is True)
    entry.async_on_unload(lambda: _sync_dashboard(hass, context, False))
    direct = entry.options.get(WHITE_WEBRTC) is True

    async def _options_changed(hass, updated):
        # An old listener may still have a scheduled callback after unload.
        if (updated.state is not ConfigEntryState.LOADED
                or hass.data.get(DOMAIN, {}).get(updated.entry_id) is not context):
            return
        # HA determines the camera's native WebRTC support when creating it.
        if direct != (updated.options.get(WHITE_WEBRTC) is True):
            await hass.config_entries.async_reload(updated.entry_id)
        else:
            # Retain cooldowns and rolling usage when changing only the limit.
            limit = configured_limit(updated.options)
            if limit != context.session_lock.limit:
                context.session_lock.resize(limit)
                for notify in tuple(context.limit_listeners):
                    notify()
            context.options = dict(updated.options)
            _sync_dashboard(hass, context, updated.options.get(SHOW_DASHBOARD) is True)

    entry.async_on_unload(entry.add_update_listener(_options_changed))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
