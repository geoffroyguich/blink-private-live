"""Manual snapshots through the existing official Blink camera entities only."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from time import monotonic, time

import voluptuous as vol

from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er, service
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN
from .readings import readings, thumbnail_epoch

ACTION = "refresh_snapshots"
# BlinkPy 0.25.9 uses integer seconds and requires a gap strictly greater than 5.
SPACING = 6.1
DOUBLE_TAP = 15
CALL_LIMIT = 35
MAX_QUEUE_AGE = 180
CACHE_WAIT = 390  # Allow at least one normal five-minute official poll.
RESULT_TTL = 15 * 60  # Shared by the batch, including queue and cache wait.


def _fingerprint(camera):
    """Short-lived in-process comparison only. Never expose or store media."""
    image = getattr(camera, "image_from_cache", None)
    return hash(image) if isinstance(image, bytes) and image else None


@dataclass
class Photo:
    """Evidence in the local cache since the latest manual request for this camera."""

    status: str = ""
    freshness: str | None = None
    previous: int | None = None
    requested_at: float | None = None
    ignored_stamps: set[int] = field(default_factory=set, repr=False)
    deadline: float = 0
    expires: float = 0
    next_allowed: float = 0

    def begin(self, camera):
        # Compare Blink's integer UTC timestamp with dispatch, not the click.
        # Other cameras may have spent minutes in the same queue.
        self.previous = _fingerprint(camera)
        self.requested_at = time()
        existing = thumbnail_epoch(getattr(camera, "thumbnail", None))
        if existing is not None and existing > self.requested_at:
            self.ignored_stamps.add(existing)
        self.status = "Requesting photo"

    def _newer_stamp(self, camera):
        stamp = thumbnail_epoch(getattr(camera, "thumbnail", None))
        if stamp is None or stamp <= self.requested_at:
            return False
        # Never promote a future stamp simply because the clock caught up.
        if stamp > time():
            self.ignored_stamps.add(stamp)
        return stamp not in self.ignored_stamps

    def _forget(self):
        self.previous = self.requested_at = None
        self.ignored_stamps.clear()

    def finish(self, result):
        self.status = result
        self.deadline = self.expires
        if result == "Update unconfirmed":
            # A service timeout or slow official poll can still deliver a photo.
            self.freshness = self.freshness or "unconfirmed"
        else:
            self._forget()

    def observe(self, camera):
        if not self.deadline:
            return
        now = monotonic()
        if now >= self.expires:
            self._forget()
            self.status, self.freshness = "", None
            self.deadline = self.expires = 0
            return
        if self.requested_at is None:
            return
        if self.status == "Waiting for photo" and now >= self.deadline:
            self.finish("Update unconfirmed")

        # BlinkPy can replace the image and the thumbnail metadata separately.
        # A cold cache filling up is not evidence of a changed picture.
        current = _fingerprint(camera)
        changed = self.previous is not None and current is not None and current != self.previous
        newer = self._newer_stamp(camera)
        if changed and newer:
            self.freshness = "newer_photo"
            self.finish("Image changed")
        elif changed:
            self.status, self.freshness = "Image changed", "image_only"
            self.deadline = self.expires
        elif newer and self.status != "Image changed":
            self.freshness = "time_only"


def visible(entity):
    record = entity.registry_entry
    return record is None or not (record.disabled or record.hidden)


def _metric(hass):
    return hass.config.units.temperature_unit != UnitOfTemperature.FAHRENHEIT


def metadata(entity):
    camera = entity._current_camera()
    return {**readings(camera, celsius=_metric(entity.hass)),
            "snapshot_refresh": entity._photo.status,
            "snapshot_freshness": entity._photo.freshness}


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
        # Keep the first result visible as long as the last one in this action.
        expires = monotonic() + RESULT_TTL
        for name in ids:
            queue, entity = choices[name]
            queue.add(entity, call.context, expires=expires)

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

    def add(self, entity, context, *, expires):
        now = monotonic()
        if self.closed or entity in self.pending:
            return
        if now < entity._photo.next_allowed:
            return
        entity._photo = photo = Photo(status="Queued", expires=expires)
        if _busy(entity):
            photo.finish("Skipped live view")
            entity.async_write_ha_state()
            return
        self.pending.add(entity)
        self.jobs.append((entity, context, now))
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
        photo.begin(camera)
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
