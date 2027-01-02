"""Optional generated Lovelace panel. Nothing is persisted in dashboard storage."""
from __future__ import annotations

from hashlib import blake2s
import json

from homeassistant.components import frontend
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML
from homeassistant.components.lovelace.dashboard import LovelaceConfig
from homeassistant.helpers.json import cached_json_fragment

from .const import DASHBOARD_PATH as PATH
from .groups import inventory, resolve_groups
from .layout import arrange, camera_row, default_rank, display_name
from .slots import MAX_CAMERAS
from .security import Bindings, bindings

TITLE = "Blink Multiview"


def _button(name, target, icon):
    return {
        "type": "button", "name": name, "icon": "mdi:" + icon,
        "icon_height": "30px", "show_state": False,
        "tap_action": {"action": "navigate", "navigation_path": f"/{PATH}/{target}"},
        "hold_action": {"action": "none"},
    }


def _refresh(items, *, group=False):
    count = len(items)
    tap = {
        "action": "perform-action", "perform_action": "blink_private_live.refresh_snapshots",
        "target": {"entity_id": list(items)},
    }
    if group:
        tap["confirmation"] = {
            "text": f"Request new photos from {count} cameras? This can wake each one. Live or offline cameras are skipped."
        }
    return {
        "type": "button", "name": "Refresh all thumbnails" if group else "Refresh photo",
        "icon": "mdi:refresh", "icon_height": "30px" if group else "20px",
        "show_state": False, "tap_action": tap, "hold_action": {"action": "none"},
        "double_tap_action": {"action": "none"},
    }


def _retry_tile(picture, name, reference):
    """Native conditional cards detach just the failed player until an explicit retry."""
    entity = picture["entity"]

    def when(state, card):
        return {"type": "conditional", "conditions": [
            {"condition": "state", "entity": entity,
             "attribute": "multiview_retry", "state": state},
        ], "card": card}

    def notice(label, icon, tap=None):
        button = {
            "type": "button", "name": label, "icon": "mdi:" + icon,
            "icon_height": "26px", "show_state": False,
            "tap_action": tap or {"action": "none"},
            "hold_action": {"action": "none"}, "double_tap_action": {"action": "none"},
        }
        return _stack({"type": "heading", "heading_style": "title", "heading": name}, button)

    tap = {"action": "perform-action", "perform_action": "blink_private_live.retry_live_view",
           "data": {"camera": entity, "tile": reference}}
    return _stack(
        # Home Assistant remembers the transport on each picture card.
        # Only one branch can mount. A fresh branch asks for capabilities
        # again after an ordinary WebRTC failure and sees the HLS hint.
        when("clear", picture),
        when("alternate", dict(picture)),
        when("resting", notice("Camera resting", "timer-sand")),
        when("ready", notice("Retry live", "refresh", tap)),
        when("unsupported", notice("Live unavailable", "video-off-outline")),
        {"type": "conditional", "conditions": [
            {"condition": "state", "entity": entity, "state": "unavailable"}],
         "card": notice("Unavailable", "alert-circle-outline")},
    )


def _grid(cards, *, phone=False):
    n = len(cards)
    columns = min(n, 2 if phone or n <= 4 else 3 if n <= 6 else 4)
    return {"type": "grid", "columns": columns, "square": False, "cards": cards}


def _players(items, labels, tiles):
    """Only an explicitly opened, unlocked group mounts video players."""
    cards = []
    for entity in items:
        name = labels.get(entity, entity)
        picture = {**_thumbnail(entity), "name": name, "show_name": True, "camera_view": "live"}
        reference = (tiles or {}).get(entity)
        cards.append(_retry_tile(picture, name, reference) if reference else picture)
    return _grid(cards)


def _photo_path(entity):
    """Keep names out of the address and preserve the target across reordering."""
    return "photo-" + blake2s(entity.encode(), digest_size=12).hexdigest()


def _offline_badge(entity):
    """Show only a reported outage, even if an unavailable state retains attributes."""
    return {"type": "conditional", "conditions": [
        {"condition": "state", "entity": entity, "state_not": ["unknown", "unavailable"]},
        {"condition": "state", "entity": entity,
         "attribute": "blink_connectivity", "state": "Offline"},
    ], "card": {**_text('<ha-alert alert-type="error"><b>Offline</b></ha-alert>'),
                "text_only": True}}


def _photo_view(entity, name):
    """One full-width cached still. Neither the photo nor the back button opens a player."""
    # The native header already names the camera and provides an arrow.
    # Leave the entire image visible, with a second way back below it.
    back = {**_button("Back to Snapshots", "home", "arrow-left"), "show_icon": False}
    return {"type": "panel", "title": name, "path": _photo_path(entity), "subview": True,
            "back_path": f"/{PATH}/home",
            "cards": [_stack(_thumbnail(entity), _offline_badge(entity), back)]}


def _photo_tile(entity, name, *, phone, refresh):
    """Snapshots opens a larger cached photo. Only Live View opens a viewer."""
    picture = {**_thumbnail(entity), "name": name, "show_name": not phone}
    cards = []
    if phone:
        cards.append({"type": "heading", "heading_style": "title", "heading": name})
    cards.extend((picture, _offline_badge(entity)))
    if refresh:
        picture["tap_action"] = {"action": "navigate",
                                 "navigation_path": f"/{PATH}/{_photo_path(entity)}"}
        button = _refresh([entity])
        if phone:
            button["show_icon"] = False
        cards.append(button)
        # Keep the age mounted even when the recent refresh result expires.
        # The card reads only this tile's existing HA state.
        cards.append({**_text(_photo_note(entity, phone=phone)), "text_only": True})
    else:
        picture["tap_action"] = {"action": "more-info"}
    return _stack(*cards)


def _photo_grids(items, labels, *, refresh):
    """Apply complementary screen conditions only to stills, never to players."""
    wide = "(min-width: 768px)"
    return [
        {"type": "conditional",
         "conditions": [{"condition": "screen", "media_query": query}],
         "card": _grid([
             _photo_tile(entity, labels.get(entity, entity), phone=phone, refresh=refresh)
             for entity in items
         ], phone=phone)}
        for query, phone in (("not all and " + wide, True), (wide, False))
    ]


# A refresh has one outcome per camera. A split cache update may change it
# on a later poll. Only render fixed text, even when a state is unavailable.
_PHOTO_RESULT = """{% set s = state_attr(e, 'snapshot_refresh') -%}
{% set f = state_attr(e, 'snapshot_freshness') -%}
{% set result = (
    'unavailable' if not has_value(e) else
    f if f in ['newer_photo', 'time_only', 'image_only', 'unconfirmed'] else
    'pending' if s in ['Queued', 'Requesting photo', 'Waiting for photo'] else
    'skipped' if s in ['Skipped', 'Skipped live view', 'Skipped unavailable'] else
    'failed' if s == 'Request failed' else
    'unconfirmed' if s == 'Update unconfirmed' else
    'image_only' if s == 'Image changed' else ''
) -%}
"""
_AGE = """{% set stamp = as_timestamp(state_attr(e, 'snapshot_time'), none) if has_value(e) else none -%}
{% set current = as_timestamp(now()) -%}
{% set age = ((current - stamp) / 60) | int if stamp != none and 0 < stamp <= current else -1 -%}
"""
_AGE_TEXT = """{% if age < 0 %}Unknown{% elif age < 1 %}Just now{% elif age < 60 %}{{ age }} min ago{% elif age < 1440 %}{{ age // 60 }} h {{ age % 60 }} min ago{% else %}{{ age // 1440 }} d {{ (age % 1440) // 60 }} h ago{% endif %}"""


def _photo_note(entity, *, phone=False):
    """Blink's reported age and, separately, the latest manual refresh outcome."""
    label = "" if phone else "Snapshot age · "
    return (
        "{% set e = " + json.dumps(entity) + " -%}\n" + _AGE + _PHOTO_RESULT
        + '<ha-icon icon="mdi:clock-outline"></ha-icon> ' + label + "**" + _AGE_TEXT + "**"
        + """

{% if result == 'newer_photo' -%}
<ha-alert alert-type="success"><b>New photo</b></ha-alert>
{%- elif result == 'image_only' -%}
<ha-alert alert-type="warning"><b>Image changed</b><br>Time pending</ha-alert>
{%- elif result == 'time_only' -%}
<ha-alert alert-type="warning"><b>Time updated</b><br>Image unconfirmed</ha-alert>
{%- elif result == 'pending' -%}
<ha-alert alert-type="info">{{ 'Queued' if s == 'Queued' else 'Waiting for photo' }}</ha-alert>
{%- elif result == 'skipped' -%}
<ha-alert alert-type="info">{{ 'Skipped · live' if s == 'Skipped live view' else 'Skipped · unavailable' if s == 'Skipped unavailable' else 'Skipped' }}</ha-alert>
{%- elif result == 'failed' -%}
<ha-alert alert-type="error">Request failed</ha-alert>
{%- elif result == 'unconfirmed' -%}
<ha-alert alert-type="warning">No update confirmed</ha-alert>
{%- elif result == 'unavailable' -%}
<ha-alert alert-type="warning">Unavailable</ha-alert>
{%- endif %}"""
    )


def _progress(items):
    return """
{% set ns = namespace(pending=0, newer_photo=0, image_only=0, time_only=0, skipped=0, failed=0, unconfirmed=0) -%}
{% for e in """ + json.dumps(items) + """ -%}
""" + _PHOTO_RESULT + """
{%- if result == 'newer_photo' %}{% set ns.newer_photo = ns.newer_photo + 1 %}
{%- elif result == 'image_only' %}{% set ns.image_only = ns.image_only + 1 %}
{%- elif result == 'time_only' %}{% set ns.time_only = ns.time_only + 1 %}
{%- elif result == 'pending' %}{% set ns.pending = ns.pending + 1 %}
{%- elif result == 'skipped' %}{% set ns.skipped = ns.skipped + 1 %}
{%- elif result == 'failed' %}{% set ns.failed = ns.failed + 1 %}
{%- elif result == 'unconfirmed' %}{% set ns.unconfirmed = ns.unconfirmed + 1 %}
{%- endif -%}
{% endfor -%}
{% if ns.pending + ns.newer_photo + ns.image_only + ns.time_only + ns.skipped + ns.failed + ns.unconfirmed > 0 %}
**Recent refreshes**{% if ns.newer_photo %} · {{ ns.newer_photo }} new photo{{ 's' if ns.newer_photo != 1 else '' }}{% endif %}{% if ns.image_only %} · {{ ns.image_only }} image{{ 's' if ns.image_only != 1 else '' }} changed (time pending){% endif %}{% if ns.time_only %} · {{ ns.time_only }} timestamp only{% endif %}{% if ns.pending %} · {{ ns.pending }} pending{% endif %}{% if ns.skipped %} · {{ ns.skipped }} skipped{% endif %}{% if ns.failed %} · {{ ns.failed }} failed{% endif %}{% if ns.unconfirmed %} · {{ ns.unconfirmed }} unconfirmed{% endif %}
{% endif %}"""


# All photos are served by the existing camera entity from BlinkPy's local cache.
# Never embed an image URL or access token in dashboard configuration.
def _thumbnail(entity):
    return {
        "type": "picture-entity", "entity": entity, "camera_view": "auto",
        "show_name": False, "show_state": False, "aspect_ratio": "16:9", "fit_mode": "contain",
        **{key: {"action": "none"} for key in ("tap_action", "hold_action", "double_tap_action")},
    }


def _stack(*cards, title=None, row=False):
    stack = {"type": "horizontal-stack" if row else "vertical-stack", "cards": list(cards)}
    if title:
        stack["title"] = title
    return stack


def _text(content, title=None):
    card = {"type": "markdown", "content": content}
    if title:
        card["title"] = title
    return card


# Only HA entity IDs enter these templates. Never infer connectivity from idle,
# or use a cached Online attribute when the source entity is unavailable.
_REPORT = """{% set e = ENTITY -%}
{% set status = state_attr(e, 'blink_connectivity') if has_value(e) else none -%}
"""

# HA supplies the icons and theme colors. Keep the words visible in every theme.
_STATUS = _REPORT + _AGE + """\
Last report

{% if status == 'Online' -%}
<ha-alert alert-type="success"><b>Online</b></ha-alert>
{%- elif status == 'Offline' -%}
<ha-alert alert-type="error"><b>Offline</b></ha-alert>
{%- elif is_state(e, 'unavailable') -%}
<ha-alert alert-type="warning"><b>No data</b></ha-alert>
{%- else -%}
<ha-alert alert-type="warning"><b>Unknown</b></ha-alert>
{%- endif %}

Snapshot age<br>**""" + _AGE_TEXT + "**"


# Label the *observed* upstream protocol separately from the configured path.
# Direct WebRTC never sends media through this integration.
_IDENTITY = """{% set e = ENTITY -%}
{% set model = state_attr(e, 'blink_model_family') -%}
{% set code = state_attr(e, 'blink_model_code') -%}
{% set protocol = state_attr(e, 'last_live_protocol') -%}
{% set evidence = state_attr(e, 'last_live_evidence') -%}
{% set direct = state_attr(e, 'live_view_path') == 'Direct WebRTC' -%}
{% if has_value(e) -%}
Model family · **{{ model or 'Unknown' }}**{% if code and code != 'unlisted' %} (`{{ code }}`){% endif %}<br>
{% if evidence and evidence != 'No attempt yet' -%}
Last live request · {% if protocol %}**{{ protocol }}** · {% elif direct %}Direct WebRTC · {% endif %}{{ evidence }}
{%- else -%}
{{ 'Direct WebRTC' if direct else 'Blink relay' }} · No live request yet
{%- endif %}
{%- else -%}
Model and live details unavailable
{%- endif %}"""


_METRICS = """{% set e = ENTITY -%}
{% set battery = state_attr(e, 'blink_battery') or 'Unknown' -%}
{% set wifi = state_attr(e, 'blink_wifi_dbm') -%}
{% set sync = state_attr(e, 'blink_sync_signal') -%}
{% set temp = state_attr(e, 'blink_temperature') -%}
<ha-icon icon="mdi:{{ 'battery-alert' if battery == 'Low' else 'battery-check-outline' if battery == 'OK' else 'battery-unknown' }}"></ha-icon> Battery · **{{ battery }}**

<ha-icon icon="mdi:thermometer"></ha-icon> Temp · **{% if temp is number %}{{ temp }} {{ state_attr(e, 'blink_temperature_unit') }}{% else %}Unknown{% endif %}**

<ha-icon icon="mdi:wifi"></ha-icon> Wi-Fi · **{% if wifi is number %}{{ wifi | int }} dBm{% else %}Unknown{% endif %}**

<ha-icon icon="mdi:access-point"></ha-icon> Sync signal · **{{ sync if sync is number else 'Unknown' }}**"""


def _status_card(entity, name):
    left = _stack(_thumbnail(entity), _text(_STATUS.replace("ENTITY", json.dumps(entity))))
    right = _text(_METRICS.replace("ENTITY", json.dumps(entity)))
    identity = _text(_IDENTITY.replace("ENTITY", json.dumps(entity)))
    return _stack(_stack(left, right, row=True), identity, title=name)


def _inert(*, tile=False):
    """Suppress Lovelace's implicit more-info and switch icon toggle actions."""
    prefixes = ("", "icon_") if tile else ("",)
    return {prefix + gesture + "_action": {"action": "none"}
            for prefix in prefixes for gesture in ("tap", "hold", "double_tap")}


def _security_tap(camera, control, enabled, text, *, system=False):
    return {
        "action": "perform-action",
        "perform_action": ("blink_private_live.set_system_armed" if system
                           else "blink_private_live.set_camera_motion"),
        "data": {"camera": camera, "control": control, "enabled": enabled},
        "confirmation": {"text": text},
    }


def _when(control, state, card):
    return {"type": "conditional", "conditions": [
        {"condition": "state", "entity": control, "state": state}
    ], "card": card}


def _system_card(alarm, label, members):
    """One state tile per system. Native alarm-modes would skip our confirmation."""
    names = ", ".join(name for _, name in members[:5])
    if len(members) > 5:
        names += f" and {len(members) - 5} more"
    camera = members[0][0]
    status = {"type": "tile", "entity": alarm, "name": label,
              "color": "green", **_inert(tile=True)}

    def mode_button(arm, selected):
        button = {
            "type": "button", "name": "Arm system" if arm else "Disarm system",
            "show_name": False, "show_state": False, "icon_height": "32px",
            "icon": "mdi:lock" if arm else "mdi:shield-off",
            "color": ("green" if arm else "grey") if selected else "secondary-text",
            **_inert(),
        }
        if selected:
            button["name"] = "Armed away" if arm else "Disarmed"
        else:
            button["icon"] += "-outline"
            text = (f"{'Arm' if arm else 'Disarm'} {label} ({names})? This affects the entire Blink "
                    "system, including any cameras hidden from this dashboard.")
            button["tap_action"] = _security_tap(camera, alarm, arm, text, system=True)
        return button

    # Both current-mode buttons are inert. Unknown and transitional states
    # match neither row, leaving just the read-only status.
    return _stack(status, *(
        _when(alarm, state, _stack(mode_button(False, not armed),
                                   mode_button(True, armed), row=True))
        for state, armed in (("disarmed", False), ("armed_away", True))
    ))


def _detection_card(camera, name, switch):
    if not switch:
        return _text("Detection unavailable")
    variants = []
    for state, enabled in (("off", True), ("on", False)):
        text = (f"{'Enable' if enabled else 'Disable'} motion detection on {name}? "
                "This changes one camera and leaves system arming unchanged.")
        variants.append(_when(switch, state, {
            "type": "tile", "entity": switch, "name": "Detection",
            "icon": "mdi:motion-sensor", "color": "amber", **_inert(tile=True),
            "tap_action": _security_tap(camera, switch, enabled, text),
        }))
    variants.append({"type": "conditional", "conditions": [
        {"condition": "state", "entity": switch, "state_not": ["on", "off"]}
    ], "card": _text("Detection unavailable")})
    return _stack(*variants)


_MONITORING = _REPORT + """\
{% set system = SYSTEM_STATE -%}
{% set detection = DETECTION_STATE -%}
{% if status == 'Offline' -%}
<ha-alert alert-type="error"><b>Offline</b></ha-alert>
{%- elif status == 'Online' and system == 'disarmed' -%}
<ha-alert alert-type="info"><b>Disarmed</b></ha-alert>
{%- elif status == 'Online' and system == 'armed_away' and detection == 'off' -%}
<ha-alert alert-type="warning"><b>Detection disabled</b></ha-alert>
{%- elif status == 'Online' and system == 'armed_away' and detection == 'on' -%}
<ha-alert alert-type="success"><b>Monitoring</b></ha-alert>
{%- else -%}
<ha-alert alert-type="warning"><b>Unknown</b></ha-alert>
{%- endif %}"""


def _monitoring_card(entity, binding):
    """Summarize the reported settings, independently of the last motion event."""
    def state(key):
        return f"states({json.dumps(key)})" if key else "none"

    content = (_MONITORING.replace("ENTITY", json.dumps(entity))
               .replace("SYSTEM_STATE", state(binding.alarm))
               .replace("DETECTION_STATE", state(binding.switch)))
    return {**_text(content), "text_only": True}


def _security_camera(entity, name, binding, label, *, starred=False):
    heading = "★ " + name if starred else name
    title = {"type": "heading", "heading": heading, "heading_style": "title", **_inert()}
    if binding.alarm:
        title["badges"] = [{
            "type": "entity", "entity": binding.alarm, "name": label,
            "show_icon": True, "show_state": True, "state_content": "name",
            "color": "green", **_inert(),
        }]
    else:
        title["heading"] = f"{heading} · System unavailable"
    motion = ({"type": "tile", "name": "Motion", "entity": binding.motion,
               "color": "amber", **_inert(tile=True)}
              if binding.motion else _text("Motion unavailable"))
    controls = _stack(motion, _detection_card(entity, name, binding.switch))
    preview = _stack(_thumbnail(entity), _monitoring_card(entity, binding))
    return _stack(title, _stack(preview, controls, row=True))


def _security_view(cameras, controls, names, *, favourites=(), system_order=None):
    """Display preferences never rearrange or re-target the system controls."""
    systems, labels = {}, {}
    system_rows = cameras if system_order is None else system_order
    for _, name, entity in system_rows:
        binding = controls.get(entity, Bindings())
        alarm = binding.alarm
        if alarm:
            label = names.get(alarm, "Blink system")
            labels[alarm] = "Blink " + label[6:] if label.startswith("blink ") else label
            systems.setdefault(alarm, []).append((entity, name))

    def section(title, cards, columns):
        return {"type": "grid", "column_span": 2, "cards": [
            {"type": "heading", "heading": title, "heading_style": "title",
             "grid_options": {"columns": "full", "rows": "auto"}},
            *({**card, "grid_options": {"columns": columns, "rows": "auto"}} for card in cards),
        ]}

    if not cameras:
        return _tab("security", "Security", [])
    alarms = [_system_card(key, labels[key], members) for key, members in systems.items()]
    if not alarms:
        alarms.append(_text("System controls unavailable. Reload when Blink is available."))
    tiles = []
    for _, name, entity in cameras:
        binding = controls.get(entity, Bindings())
        tiles.append(_security_camera(entity, name, binding, labels.get(binding.alarm),
                                      starred=entity in favourites))
    return {"title": "Security", "path": "security", "type": "sections", "max_columns": 2,
            "sections": [section("Blink systems", alarms, 6 if len(alarms) > 1 else 12),
                         section("Cameras", tiles, 12)]}


def _tab(path, title, cards):
    return {"title": title, "path": path, "type": "masonry",
            "cards": cards or [_text("No visible Blink Private Live cameras.")]}


def _overview(cameras, controls):
    """Count visible cameras using the same last reports and bindings as Security."""
    rows = []
    for _, _, entity in cameras:
        binding = controls.get(entity, Bindings())
        rows.append([entity, binding.alarm or "", binding.switch or ""])
    return """{% set rows = """ + json.dumps(rows) + """ -%}
{% set n = namespace(online=0, offline=0, monitoring=0, low=0, missing=0) -%}
{% for e, alarm, switch in rows -%}
  {% set status = state_attr(e, 'blink_connectivity') if has_value(e) else none -%}
  {% set battery = state_attr(e, 'blink_battery') if has_value(e) else none -%}
  {% if status == 'Online' -%}
    {% set n.online = n.online + 1 -%}
    {% if alarm and switch and is_state(alarm, 'armed_away') and is_state(switch, 'on') -%}
      {% set n.monitoring = n.monitoring + 1 -%}
    {% endif -%}
  {% elif status == 'Offline' -%}
    {% set n.offline = n.offline + 1 -%}
  {% endif -%}
  {% if battery == 'Low' -%}
    {% set n.low = n.low + 1 -%}
  {% elif battery != 'OK' -%}
    {% set n.missing = n.missing + 1 -%}
  {% endif -%}
{% endfor -%}
{% set unknown = rows | count - n.online - n.offline -%}
**System overview** · {{ rows | count }} camera{{ 's' if rows | count != 1 else '' }} · Last reports

<ha-icon icon="mdi:check-circle-outline"></ha-icon> **{{ n.online }} online** · <ha-icon icon="mdi:alert-circle-outline"></ha-icon> **{{ n.offline }} offline**{% if unknown %} · {{ unknown }} unknown{% endif %}

<ha-icon icon="mdi:shield-check-outline"></ha-icon> **{{ n.monitoring }} monitoring** · <ha-icon icon="mdi:battery-alert-variant-outline"></ha-icon> **{{ n.low }} low battery**{% if n.missing %} · {{ n.missing }} battery unknown{% endif %}"""


def _status_view(cameras, controls):
    if not cameras:
        return _tab("status", "Status", [])
    cards = [{**_text(_overview(cameras, controls)),
              "grid_options": {"columns": "full", "rows": "auto"}}]
    cards.extend({**_status_card(entity, name), "grid_options": {"columns": 12, "rows": "auto"}}
                 for _, name, entity in cameras)
    return {"title": "Status", "path": "status", "type": "sections", "max_columns": 3,
            "sections": [{"type": "grid", "column_span": 3, "cards": cards}]}


def _view(path, title, cards, *, subview=False):
    view = {"type": "panel", "title": title, "path": path,
            "cards": [{"type": "vertical-stack", "cards": cards}]}
    if subview:
        view.update(subview=True, back_path=f"/{PATH}/live")
    return view


def _notice(needed, limit):
    return (
        f"**Camera limit is {limit}.** This group needs {needed}. "
        "In Settings → Devices & services → Blink Private Live → Configure, "
        f"set **Maximum simultaneous cameras** to {needed} or more. "
        "Return to Live View and refresh the dashboard after saving."
    )


def build_dashboard(items, limit, *, cameras=None, controls=None, names=None,
                    saved=(), preferred=None, tiles=None, favourites=(), system_order=None):
    """Render four named tabs. All live groups stay hidden subviews."""
    if cameras is None:
        cameras = [(True, entity, entity) for entity in items]
    count = len(items)
    labels = {e: ("★ " + name if e in favourites else name) for _, name, e in cameras}
    display = [(regular, labels[e], e) for regular, _, e in cameras]
    groups = []
    pair = next((row for row in saved if row[0] == preferred), None)
    if count >= 3 and not pair:
        groups.append(("pair", "Watch two", items[:2]))
    if count > 5:
        for start in range(0, count, 5):
            end = min(start + 5, count)
            label = f"Cameras {start + 1}–{end}" if end > start + 1 else f"Camera {end}"
            groups.append((f"group-{1 + start // 5}", label, items[start:end]))
    if 2 <= count <= MAX_CAMERAS:
        groups.append(("all", f"Watch all {count}", items))

    buttons, custom, subviews = [], [], []
    def add_group(path, title, members, target):
        ready = members is not None and len(members) <= limit
        icon = "view-grid-outline" if path == "all" else "video-outline"
        warning_path = "locked-" + path
        target.append(_button(title, path if ready else warning_path,
                              icon if ready else "lock-outline"))
        back = _button("Back to Live View", "live", "stop-circle-outline" if ready else "arrow-left")
        if members is None:
            warning = ("**Group unavailable.** A saved camera is hidden, disabled or missing. "
                       "In Blink Private Live → Configure → Manage camera groups, edit this group. "
                       "No cameras were started.")
        elif ready:
            warning = "This group is now available. Return to Live View and select it to start."
        else:
            warning = _notice(len(members), limit)
        message = _text(warning)
        subviews.append(_view(warning_path, title, [back, message], subview=True))
        content = _players(members, labels, tiles) if ready else message
        subviews.append(_view(path, title, [back, content], subview=True))

    for path, title, members in groups:
        if path != "all" and system_order is not None and system_order != cameras:
            # An old automatic pair or numbered link must not open a different
            # set of cameras after a layout edit. Saved groups have their own IDs.
            path += "-" + blake2s(json.dumps(members).encode(), digest_size=12).hexdigest()
        add_group(path, title, members, buttons)
    for key, title, members in saved:
        # A changed group gets a new URL. Never put a camera name in a path.
        if (not members or not 2 <= len(members) <= MAX_CAMERAS
                or len(set(members)) != len(members) or not set(members) <= set(items)
                or (key == preferred and len(members) != 2)):
            members = None
        add_group("saved-" + key, title, members, custom)
        if key == preferred:
            # Refer to one subview, with exactly one player per camera.
            buttons.insert(0, {**custom[-1], "name": "Watch two"})

    photos, live = [], []
    if count > 1:
        photos.append(_refresh(items, group=True))
    if buttons:
        live.append({"type": "grid", "columns": min(len(buttons), 4),
                     "square": False, "cards": buttons})
    if custom:
        live.append({"type": "grid", "title": "My groups · Tap to watch",
                     "columns": min(len(custom), 2), "square": False, "cards": custom})

    if items:
        total = f"**{count} camera{'s' if count != 1 else ''}**"
        photos.append(_text(f"{total} · Tap a photo to enlarge it. Updates can take 5 min or more. Results stay for 15 min.\n\n" + _progress(items)))
        photos.extend(_photo_grids(items, labels, refresh=True))
        subviews.extend(_photo_view(entity, labels.get(entity, entity)) for entity in items)

        target = "a photo or group" if count > 1 else "a photo"
        hint = f"{total} · Limit **{limit}** · Tap {target} for up to 30 s of live video."
        if any(b["icon"] == "mdi:lock-outline" for b in buttons + custom):
            hint += " Tap a lock for details."
        live.append(_text(hint))
        live.extend(_photo_grids(items, labels, refresh=False))
    else:
        empty = "No active Private Live entities. Check Blink, then reload Blink Private Live."
        photos.append(_text(empty))
        live.append(_text(empty))

    return {"title": TITLE, "views": [
        _view("home", "Snapshots", photos), _view("live", "Live View", live),
        _status_view(display, controls or {}),
        _security_view(cameras, controls or {}, names or {},
                       favourites=favourites, system_order=system_order), *subviews,
    ]}


def installation_problem(hass, path=PATH):
    data = hass.data.get(LOVELACE_DATA)
    if data is None or "frontend" not in hass.config.components or hass.config.recovery_mode:
        return "dashboard_unavailable"
    if path in data.dashboards or frontend.async_panel_exists(hass, path):
        return "dashboard_conflict"
    return None


class Multiview(LovelaceConfig):
    """Native dashboard built from current entities and integration options."""

    route = PATH
    title = TITLE
    icon = "mdi:cctv"

    def __init__(self, hass, context):
        super().__init__(hass, self.route, {
            "mode": MODE_YAML, "icon": self.icon, "title": self.title,
            "require_admin": True, "show_in_sidebar": True,
        })
        self._context = context
        self._panel = None

    @property
    def mode(self):
        return MODE_YAML

    async def async_get_info(self):
        return {"mode": self.mode, "views": len((await self.async_load(False))["views"])}

    async def async_json(self, force):
        return cached_json_fragment(await self.async_load(force))

    async def async_load(self, force):
        cameras, controls, names, tiles = [], {}, {}, {}
        sources = tuple(self._context.dashboard_cameras)
        for camera in sources:
            record = camera.registry_entry
            if record is not None and (record.disabled or record.hidden):
                continue
            entity = camera.entity_id
            if not entity or not entity.startswith("camera."):
                continue
            if gate := getattr(camera, "retry_gate", None):
                tiles[entity] = gate.reference
            cameras.append(camera_row(self.hass, camera))
            link = controls[entity] = bindings(self.hass, camera)
            if link.alarm and link.alarm not in names:
                alarm = self.hass.states.get(link.alarm)
                names[link.alarm] = display_name(alarm.name if alarm else None, "Blink system")
        options = getattr(self._context, "options", {})
        system_order = sorted(cameras, key=default_rank)
        cameras, favourites = arrange(cameras, inventory(sources), options)
        saved, preferred = resolve_groups(options, sources)
        return build_dashboard(
            [entity for _, _, entity in cameras], self._context.session_lock.limit,
            cameras=cameras, controls=controls, names=names,
            favourites=favourites, system_order=system_order,
            saved=saved, preferred=preferred, tiles=tiles,
        )

    def install(self):
        """Register only on a free route. There is no yield between check and registration."""
        if problem := installation_problem(self.hass, self.route):
            return problem
        panels = self.hass.data[frontend.DATA_PANELS]
        dashboards = self.hass.data[LOVELACE_DATA].dashboards
        frontend.async_register_built_in_panel(
            self.hass, "lovelace", frontend_url_path=self.route, sidebar_title=self.title,
            sidebar_icon=self.icon, require_admin=True, show_in_sidebar=True,
            config={"mode": MODE_YAML},
        )
        self._panel = panels[self.route]
        dashboards[self.route] = self
        return None

    def changed(self):
        self._config_updated()

    def remove(self):
        """Never unregister a dashboard or a panel owned by someone else."""
        data = self.hass.data.get(LOVELACE_DATA)
        if data is not None and data.dashboards.get(self.route) is self:
            del data.dashboards[self.route]
        if self._panel is not None and self.hass.data.get(frontend.DATA_PANELS, {}).get(self.route) is self._panel:
            frontend.async_remove_panel(self.hass, self.route)
        self._panel = None
