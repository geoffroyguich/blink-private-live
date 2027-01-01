"""Manual snapshots through the existing official Blink camera entities only."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic

import voluptuous as vol

from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er, service
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN
from .readings import readings

ACTION = "refresh_snapshots"
# BlinkPy 0.25.9 uses integer seconds and requires a gap strictly greater than 5.
SPACING = 6.1
DOUBLE_TAP = 15
CALL_LIMIT = 35
MAX_QUEUE_AGE = 180
CACHE_WAIT = 390  # Allow at least one normal five-minute official poll.
RESULT_TTL = 240


def _fingerprint(camera):
    """Short-lived in-process comparison only. Never expose or store media."""
    image = getattr(camera, "image_from_cache", None)
    return hash(image) if isinstance(image, bytes) and image else None


@dataclass
class Photo:
    status: str = ""
    previous: int | None = None
    deadline: float = 0
    next_allowed: float = 0

    def finish(self, result):
        self.status = result
        self.previous = None
        self.deadline = monotonic() + RESULT_TTL

    def observe(self, camera):
        if self.status == "Waiting for photo":
            current = _fingerprint(camera)
            if current is not None and current != self.previous:
                self.finish("Image changed")
            elif monotonic() >= self.deadline:
                self.finish("Update unconfirmed")
        elif self.status and self.deadline and monotonic() >= self.deadline:
            self.status = ""
            self.deadline = 0


def visible(entity):
    record = entity.registry_entry
    return record is None or not (record.disabled or record.hidden)


def _metric(hass):
    return hass.config.units.temperature_unit != UnitOfTemperature.FAHRENHEIT


def metadata(entity):
    camera = entity._current_camera()
    return {**readings(camera, celsius=_metric(entity.hass)),
            "snapshot_refresh": entity._photo.status}


def _official(hass, entity):
    # A user can rename either entity. Do not derive one entity ID from another.
    registry = er.async_get(hass)
    target = registry.async_get_entity_id("camera", "blink", f"{entity._serial}-camera")
    record = registry.async_get(target) if target else None
    if (not record or record.config_entry_id != entity._source_id or record.disabled
            or record.platform != "blink"):
        return None
    state = hass.states.get(target)
    if not state or state.state == "unavailable":
        return None
    return target


def _busy(entity):
    relay = entity._relay
    return bool(getattr(relay, "busy", False) or getattr(relay, "call", None) is not None)


def register(hass):
    async def refresh(call):
        ids = list(dict.fromkeys(call.data["entity_id"]))
        # A stale dashboard must never resolve to everything, a different platform,
        # or an entity now hidden by the owner.
        choices = {
            entity.entity_id: (ctx.photos, entity)
            for ctx in hass.data.get(DOMAIN, {}).values()
            if ctx.photos and not ctx.photos.closed
            for entity in tuple(ctx.dashboard_cameras) if visible(entity)
        }
        if not ids or any(name not in choices for name in ids):
            raise HomeAssistantError("Select current Blink Private Live cameras. Reload the dashboard.")
        for name in ids:
            queue, entity = choices[name]
            queue.add(entity, call.context)

    service.async_register_admin_service(
        hass, DOMAIN, ACTION, refresh, vol.Schema({vol.Required("entity_id"): cv.entity_ids})
    )


class PhotoQueue:
    """One short-lived worker per integration. No time-based camera requests."""

    def __init__(self, hass, entry, ctx):
        self.hass, self.entry, self.ctx = hass, entry, ctx
        self.jobs = deque()
        self.pending = set()
        self.worker = None
        self.next_dispatch = 0
        self.closed = False

    def attach(self):
        # Sample only local BlinkPy objects. Handles official integration reloads
        # and never schedules a cloud refresh, snapshot or live view.
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self.observe, timedelta(seconds=15))
        )
        self.entry.async_on_unload(self.close)

    @callback
    def observe(self, _now):
        if self.closed:
            return
        for entity in tuple(self.ctx.dashboard_cameras):
            entity._photo.observe(entity._current_camera())
            attrs = metadata(entity)
            state = self.hass.states.get(entity.entity_id)
            available = entity.available
            if (not state or (state.state != "unavailable") != available
                    or (available and any(state.attributes.get(k) != v for k, v in attrs.items()))):
                entity.async_write_ha_state()

    @callback
    def close(self):
        self.closed = True
        self.jobs.clear()
        self.pending.clear()
        if self.worker:
            self.worker.cancel()

    def add(self, entity, context):
        now = monotonic()
        if self.closed or entity in self.pending:
            return
        photo = entity._photo
        if now < photo.next_allowed:
            return
        if _busy(entity):
            photo.finish("Skipped live view")
            entity.async_write_ha_state()
            return
        self.pending.add(entity)
        self.jobs.append((entity, context, now))
        photo.status = "Queued"
        photo.deadline = 0
        photo.previous = None
        entity.async_write_ha_state()
        if self.worker is None or self.worker.done():
            self.worker = self.entry.async_create_background_task(
                self.hass, self._run(), "Blink manual snapshots", eager_start=False
            )

    async def _run(self):
        try:
            await self._drain()
        finally:
            # Deduplicate earlier cameras until the entire batch drains.
            self.pending.clear()
            self.jobs.clear()

    async def _drain(self):
        while self.jobs and not self.closed:
            entity, context, queued = self.jobs.popleft()
            try:
                delay = self.next_dispatch - monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                if self.closed or entity not in self.ctx.dashboard_cameras:
                    continue
                await self._one(entity, context, queued)
            except Exception:
                # No upstream error strings, credentials, addresses or IDs in attributes.
                entity._photo.finish("Request failed")
            finally:
                if not self.closed and entity in self.ctx.dashboard_cameras:
                    entity.async_write_ha_state()

    async def _one(self, entity, context, queued):
        photo = entity._photo
        if not visible(entity) or monotonic() - queued > MAX_QUEUE_AGE:
            photo.finish("Skipped")
            return
        camera = entity._current_camera()
        target = _official(self.hass, entity) if camera is not None else None
        if not target or readings(camera)["blink_connectivity"] == "Offline":
            photo.finish("Skipped unavailable")
            return
        if _busy(entity):
            photo.finish("Skipped live view")
            return
        photo.previous = _fingerprint(camera)
        photo.status = "Requesting photo"
        entity.async_write_ha_state()
        self.next_dispatch = monotonic() + SPACING
        try:
            async with asyncio.timeout(CALL_LIMIT):
                await self.hass.services.async_call(
                    "blink", "trigger_camera", {"entity_id": target},
                    blocking=True, context=context,
                )
        except TimeoutError:
            photo.finish("Update unconfirmed")
            return
        finally:
            photo.next_allowed = monotonic() + DOUBLE_TAP
        photo.status = "Waiting for photo"
        photo.deadline = monotonic() + CACHE_WAIT
        photo.observe(entity._current_camera())
