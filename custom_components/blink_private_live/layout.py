"""Multiview preferences reference HA registry entries, never camera names."""

from __future__ import annotations

from .groups import member_ids

ORDER = "camera_order"
FAVOURITES = "favourites"


def saved_ids(options, field):
    """Ignore corrupt preferences without hiding any cameras."""
    values = options.get(field, ())
    if member_ids(values) and len(values) == len(set(values)):
        return tuple(values)
    return ()


def display_name(value, fallback):
    """Keep display names out of executable expressions and template content."""
    if not isinstance(value, str) or any(char in value for char in "{}"):
        return fallback
    return " ".join(value.split())[:96] or fallback


def camera_row(hass, camera):
    """Use the same current display name in the options form and on the panel."""
    entity = camera.entity_id
    state = hass.states.get(entity)
    label = state.name if state is not None else camera.name or entity
    title = display_name(label.removesuffix(" Private Live"), "Blink camera")
    return (not camera.direct_white, title, entity)


def default_rank(row):
    """The original direct-White first, then alphabetical order."""
    return row[0], row[1].casefold(), row[2]


def arrange(rows, available, options, *, pin=True):
    """Apply the base order, then move starred cameras to the front stably."""
    order = saved_ids(options, ORDER)
    ranks = {available[key].entity_id: index
             for index, key in enumerate(order) if key in available}
    stars = {available[key].entity_id
             for key in saved_ids(options, FAVOURITES) if key in available}

    def rank(row):
        entity = row[2]
        return (pin and entity not in stars, ranks.get(entity, len(order)), default_rank(row))

    return sorted(rows, key=rank), stars


def updated_layout(options, available, order, favourites):
    """Save explicit changes only. Temporarily hidden cameras retain their slots."""
    result = dict(options)
    for field, selected in ((ORDER, order), (FAVOURITES, favourites)):
        if selected is None:
            continue
        old = saved_ids(options, field)
        # Only the visible entries were editable. Keep absent registry IDs
        # in place if the user edits other cameras while one is hidden.
        merged = list(selected)
        for index, key in enumerate(old):
            if key not in available:
                merged.insert(index, key)
        if merged:
            result[field] = merged
        else:
            result.pop(field, None)
    return result
