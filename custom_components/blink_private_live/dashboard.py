"""Optional generated Lovelace panel. Nothing is persisted in dashboard storage."""
from __future__ import annotations

from homeassistant.components import frontend
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_YAML
from homeassistant.components.lovelace.dashboard import LovelaceConfig
from homeassistant.helpers.json import cached_json_fragment

from .const import DASHBOARD_PATH as PATH
from .slots import MAX_CAMERAS

TITLE = "Blink Multiview"


def _button(name, target, icon):
    return {
        "type": "button", "name": name, "icon": "mdi:" + icon,
        "icon_height": "30px", "show_state": False,
        "tap_action": {"action": "navigate", "navigation_path": f"/{PATH}/{target}"},
        "hold_action": {"action": "none"},
    }


def _grid(items, *, live):
    n = len(items)
    columns = min(n, 2 if n <= 4 else 3 if n <= 6 else 4)
    return {
        "type": "grid", "columns": columns, "square": False,
        "cards": [{
            "type": "picture-entity", "entity": entity_id,
            "camera_view": "live" if live else "auto",
            "show_state": False, "show_name": True, "aspect_ratio": "16:9", "fit_mode": "contain",
            "tap_action": {"action": "none" if live else "more-info"},
            "hold_action": {"action": "none"},
        } for entity_id in items],
    }


def _view(path, title, cards):
    view = {"type": "panel", "title": title, "path": path,
            "cards": [{"type": "vertical-stack", "cards": cards}]}
    if path == "home":
        view["icon"] = "mdi:cctv"
    else:
        view.update(subview=True, back_path=f"/{PATH}/home")
    return view


def _notice(needed, limit):
    return (
        f"**Camera limit is {limit}.** This group needs {needed}. "
        "In Settings → Devices & services → Blink Private Live → Configure, "
        f"set **Maximum simultaneous cameras** to {needed} or more. "
        "Return to Snapshots and refresh the dashboard after saving."
    )


def build_dashboard(items, limit):
    """Use entity IDs only. Home Assistant resolves the names in the viewer."""
    count = len(items)
    groups = []
    if count >= 3:
        groups.append(("pair", "Watch two", items[:2]))
    if count > 5:
        for start in range(0, count, 5):
            end = min(start + 5, count)
            label = f"Cameras {start + 1}–{end}" if end > start + 1 else f"Camera {end}"
            groups.append((f"group-{1 + start // 5}", label, items[start:end]))
    if 2 <= count <= MAX_CAMERAS:
        groups.append(("all", f"Watch all {count}", items))

    buttons, subviews = [], []
    for path, title, members in groups:
        ready = len(members) <= limit
        icon = "view-grid-outline" if path == "all" else "video-outline"
        # A refresh on a warning page must never launch a group when its
        # limit has since changed. Keep warning URLs separate from live URLs.
        warning_path = "locked-" + path
        buttons.append(_button(title, path if ready else warning_path,
                               icon if ready else "lock-outline"))
        back = _button("Close live view · Back to snapshots", "home", "stop-circle-outline")
        warning = (_notice(len(members), limit) if not ready else
                   "This group is now available. Return to Snapshots and select it to start.")
        message = {"type": "markdown", "content": warning}
        subviews.append(_view(warning_path, title, [back, message]))
        subviews.append(_view(path, title, [back, _grid(members, live=True) if ready else message]))

    home = []
    if not items:
        help_text = "No active Private Live entities. Check Blink, then reload Blink Private Live."
    else:
        help_text = (
            f"**{count} camera{'s' if count != 1 else ''}** · Limit **{limit}** · "
            "Tap a snapshot for one camera. Live views last up to 30 seconds."
        )
        largest = max((len(group) for _, _, group in groups), default=1)
        if largest > limit:
            help_text += "\n\n" + _notice(largest, limit)
        if count > MAX_CAMERAS:
            help_text += "\n\nUse the groups above for installations with more than ten cameras."
    if buttons:
        home.append({"type": "grid", "columns": min(len(buttons), 4),
                     "square": False, "cards": buttons})
    home.append({"type": "markdown", "content": help_text})
    if items:
        home.append(_grid(items, live=False))
    return {"title": TITLE, "views": [_view("home", "Snapshots", home), *subviews]}


def installation_problem(hass):
    data = hass.data.get(LOVELACE_DATA)
    if data is None or "frontend" not in hass.config.components or hass.config.recovery_mode:
        return "dashboard_unavailable"
    if PATH in data.dashboards or frontend.async_panel_exists(hass, PATH):
        return "dashboard_conflict"
    return None


class Multiview(LovelaceConfig):
    """Read-only native dashboard with no file, stored layout or custom JS."""

    def __init__(self, hass, context):
        super().__init__(hass, PATH, {
            "mode": MODE_YAML, "icon": "mdi:cctv", "title": TITLE,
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
        cameras = []
        for camera in tuple(self._context.dashboard_cameras):
            record = camera.registry_entry
            if record is not None and (record.disabled or record.hidden):
                continue
            entity = camera.entity_id
            if not entity or not entity.startswith("camera."):
                continue
            state = self.hass.states.get(entity)
            label = state.name if state is not None else camera.name or entity
            cameras.append((not camera.direct_white, label.removesuffix(" Private Live"), entity))
        cameras.sort(key=lambda row: (row[0], row[1].casefold(), row[2]))
        return build_dashboard(
            [entity for _, _, entity in cameras], self._context.session_lock.limit
        )

    def install(self):
        """Register only on a free route. There is no yield between check and registration."""
        if problem := installation_problem(self.hass):
            return problem
        panels = self.hass.data[frontend.DATA_PANELS]
        dashboards = self.hass.data[LOVELACE_DATA].dashboards
        frontend.async_register_built_in_panel(
            self.hass, "lovelace", frontend_url_path=PATH, sidebar_title=TITLE,
            sidebar_icon="mdi:cctv", require_admin=True, show_in_sidebar=True,
            config={"mode": MODE_YAML},
        )
        self._panel = panels[PATH]
        dashboards[PATH] = self
        return None

    def changed(self):
        self._config_updated()

    def remove(self):
        """Never unregister a dashboard or a panel owned by someone else."""
        data = self.hass.data.get(LOVELACE_DATA)
        if data is not None and data.dashboards.get(PATH) is self:
            del data.dashboards[PATH]
        if self._panel is not None and self.hass.data.get(frontend.DATA_PANELS, {}).get(PATH) is self._panel:
            frontend.async_remove_panel(self.hass, PATH)
        self._panel = None
