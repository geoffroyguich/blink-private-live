"""Resolve existing Blink entities locally and target only explicit admin commands."""

from __future__ import annotations

from dataclasses import dataclass

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er, service

from .const import DOMAIN

SYSTEM = "set_system_armed"
MOTION = "set_camera_motion"
_SCHEMA = vol.Schema({
    vol.Required("camera"): cv.entity_id,
    vol.Required("control"): cv.entity_id,
    vol.Required("enabled"): bool,
}, extra=vol.PREVENT_EXTRA)
_STALE = "The Blink control is unavailable or changed. Reload Blink Multiview."


@dataclass(frozen=True, slots=True)
class Bindings:
    """Only Home Assistant entity IDs may appear in the dashboard configuration."""

    alarm: str | None = None
    switch: str | None = None
    motion: str | None = None


def bindings(hass: HomeAssistant, entity) -> Bindings:
    """Match the official integration using its registry keys, never display names."""
    source_id = getattr(entity, "_source_id", None)
    serial = getattr(entity, "_serial", None)
    private_id = getattr(getattr(entity, "_private_entry", None), "entry_id", None)
    if not source_id or not serial or not private_id:
        return Bindings()
    registry = er.async_get(hass)

    def resolve(domain, unique, platform="blink", entry=source_id):
        key = registry.async_get_entity_id(domain, platform, unique)
        record = registry.async_get(key) if key else None
        if (not record or record.disabled or record.hidden or record.platform != platform
                or record.config_entry_id != entry or record.unique_id != unique
                or record.entity_id != key or not key.startswith(domain + ".")):
            return None
        state = hass.states.get(key)
        if not state or state.state in ("unknown", "unavailable"):
            return None
        if domain == "alarm_control_panel" and state.state not in ("armed_away", "disarmed"):
            return None
        if domain in ("switch", "binary_sensor") and state.state not in ("on", "off"):
            return None
        return key

    if (resolve("camera", f"{serial}-private-live", DOMAIN, private_id) != entity.entity_id
            or not resolve("camera", f"{serial}-camera")):
        return Bindings()
    # _current_camera checks the coordinator is loaded and its last update succeeded.
    camera = entity._current_camera()
    if camera is None:
        return Bindings()
    source = hass.config_entries.async_get_entry(source_id)
    api = getattr(getattr(source, "runtime_data", None), "api", None)
    cameras = getattr(api, "cameras", {}) or {}
    matches = [cam for cam in cameras.values() if str(getattr(cam, "serial", "")) == serial]
    if len(matches) != 1 or matches[0] is not camera:
        return Bindings()

    alarm = None
    sync = getattr(camera, "sync", None)
    hub_serial = getattr(sync, "serial", None)
    if hub_serial:
        modules = getattr(api, "sync", {}) or {}
        hubs = [mod for mod in modules.values() if getattr(mod, "serial", None) == hub_serial]
        members = getattr(sync, "cameras", {}) or {}
        if len(hubs) == 1 and hubs[0] is sync and any(cam is camera for cam in members.values()):
            alarm = resolve("alarm_control_panel", hub_serial)
    return Bindings(
        alarm=alarm,
        switch=resolve("switch", f"{serial}-motion_enabled"),
        motion=resolve("binary_sensor", f"{serial}-motion_detected"),
    )


def register_security(hass: HomeAssistant) -> None:
    """Register two narrow, explicit state setters. No toggles, groups or retries."""
    active: set[str] = set()

    async def change(call: ServiceCall) -> None:
        # async_register_admin_service validates credentials for user calls but
        # permits system contexts. These controls require an authenticated admin.
        if not call.context.user_id:
            raise HomeAssistantError("A signed-in administrator is required.")
        matches = [
            entity for ctx in hass.data.get(DOMAIN, {}).values()
            if ctx.photos and not ctx.photos.closed
            for entity in ctx.dashboard_cameras if entity.entity_id == call.data["camera"]
        ]
        if len(matches) != 1:
            raise HomeAssistantError(_STALE)
        current = bindings(hass, matches[0])
        enabled = call.data["enabled"]
        if call.service == SYSTEM:
            key = current.alarm
            domain = "alarm_control_panel"
            action = "alarm_arm_away" if enabled else "alarm_disarm"
        else:
            key = current.switch
            domain = "switch"
            action = "turn_on" if enabled else "turn_off"
        if key is None or key != call.data["control"]:
            raise HomeAssistantError(_STALE)
        if key in active:
            raise HomeAssistantError("A request for this control is already in progress.")
        active.add(key)
        try:
            await hass.services.async_call(
                domain, action, {"entity_id": key}, blocking=True, context=call.context
            )
        finally:
            active.discard(key)

    for name in (SYSTEM, MOTION):
        service.async_register_admin_service(hass, DOMAIN, name, change, _SCHEMA)
