"""Resolve saved groups by Home Assistant registry ID, never by camera name."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
import re

from .slots import MAX_CAMERAS

GROUPS = "camera_groups"
PREFERRED = "preferred_group"
_ID = re.compile(r"[0-9a-f]{32}")
_ENTITY = re.compile(r"camera\.[a-z0-9_]+")


def _valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def group_name(value):
    """Normalize whitespace. Names are plain labels, never routes or templates."""
    if not isinstance(value, str):
        return None
    name = " ".join(value.split())
    if not 1 <= len(name) <= 32 or not name.isprintable() or any(c in name for c in "{}<>"):
        return None
    return name


def inventory(cameras):
    """Only accept visible, unambiguous entities on this Private Live entry."""
    rows = []
    for camera in cameras:
        record = getattr(camera, "registry_entry", None)
        key = getattr(record, "id", None)
        entity = getattr(camera, "entity_id", None)
        if (not _valid_id(key) or not isinstance(entity, str) or not _ENTITY.fullmatch(entity)
                or record.hidden or record.disabled
                or getattr(record, "entity_id", entity) != entity):
            continue
        rows.append((key, entity, camera))
    ids = Counter(key for key, _, _ in rows)
    entities = Counter(entity for _, entity, _ in rows)
    return {key: camera for key, entity, camera in rows
            if ids[key] == 1 and entities[entity] == 1}


def member_ids(members):
    """Check the stored shape before showing any saved reference in a form."""
    return isinstance(members, (list, tuple)) and all(_valid_id(key) for key in members)


def valid_members(members, available):
    return (member_ids(members) and 2 <= len(members) <= MAX_CAMERAS
            and all(key in available for key in members)
            and len(members) == len(set(members)))


def saved_groups(options):
    """Return unambiguous group records in insertion order."""
    raw = options.get(GROUPS)
    if not isinstance(raw, (list, tuple)):
        return {}
    rows = [row for row in raw if isinstance(row, Mapping) and _valid_id(row.get("id"))
            and group_name(row.get("name"))]
    ids = Counter(row["id"] for row in rows)
    names = Counter(group_name(row["name"]).casefold() for row in rows)
    return {row["id"]: row for row in rows
            if ids[row["id"]] == 1 and names[group_name(row["name"]).casefold()] == 1}


def resolve_groups(options, cameras):
    """A missing member blocks its entire group and any preferred pair using it."""
    groups = saved_groups(options)
    available = inventory(cameras) if groups else {}
    result = []
    preferred = None
    for key, row in groups.items():
        members = row.get("members")
        entities = None
        if valid_members(members, available):
            entities = tuple(available[m].entity_id for m in members)
        if key == options.get(PREFERRED) and isinstance(members, (list, tuple)) and len(members) == 2:
            preferred = key
        result.append((key, group_name(row["name"]), entities))
    return result, preferred
