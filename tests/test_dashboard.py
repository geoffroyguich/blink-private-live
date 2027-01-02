"""Dashboard generation and the lifetime of the optional panel."""

from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

try:
    # Load HA's native dependencies before the temporary sys.modules patch.
    # Reimporting D-Bus inside a second test fixture breaks its type checks.
    from homeassistant import config_entries
except ImportError:
    config_entries = None


def players(node, mode="live"):
    if isinstance(node, list):
        return [entity for child in node for entity in players(child, mode)]
    if not isinstance(node, dict):
        return []
    if node.get("type") == "conditional":
        # Test the wide branch here. A separate check below covers both branches.
        if node["conditions"][0].get("media_query","").startswith("not all"):
            return []
        return players(node["card"], mode)
    if node.get("camera_view") == mode:
        return [node["entity"]]
    return players(node.get("sections", node.get("cards", [])), mode)


@unittest.skipIf(config_entries is None, "Home Assistant is not installed")
class DashboardTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_dashboard_test")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}):
            cls.ui = import_module(pkg.__name__ + ".dashboard")

    def layout(self, count, limit):
        self.items = [f"camera.fixture_{i}" for i in range(count)]
        data = self.ui.build_dashboard(self.items, limit)
        views = {view["path"]: view for view in data["views"]}
        self.assertEqual(len(views), len(data["views"]))
        self.assertEqual(next(iter(views)), "home")
        for path in ("home", "live"):
            self.assertEqual(players(views[path]), [])
            self.assertEqual(players(views[path], "auto"), self.items)
        return views

    def test_ten_and_halves(self):
        views = self.layout(10, 10)
        self.assertEqual(players(views["pair"]), self.items[:2])
        self.assertEqual(players(views["all"]), self.items)
        self.assertEqual(players(views["group-1"]) + players(views["group-2"]), self.items)

    def test_group_requires_sufficient_limit_on_every_layout(self):
        for count in range(1, 14):
            for limit in range(1, 11):
                for view in self.layout(count, limit).values():
                    self.assertLessEqual(len(players(view)), limit)
                    if view["path"].startswith("locked-"):
                        self.assertEqual(players(view), [])

    def test_partial_group_is_never_launched(self):
        views = self.layout(10, 5)
        self.assertEqual(len(players(views["group-2"])), 5)
        self.assertFalse(players(views["all"]))
        self.assertIn("Camera limit is 5", str(views["all"]))
        self.assertIn("/blink-multiview/locked-all", str(views["live"]))
        self.assertNotIn("/blink-multiview/locked-all", str(views["home"]))
        raised = self.layout(10, 10)
        self.assertFalse(players(raised["locked-all"]))

    def test_no_cameras_and_one_camera(self):
        empty = self.layout(0, 1)
        self.assertEqual(len(empty), 4)
        for path in ("home", "live"):
            self.assertFalse(any(node.get("action") for node in self.walk(empty[path])))
        single = self.layout(1, 1)
        self.assertEqual(len(single), 5)
        self.assertEqual(sum(v.get("subview", False) for v in single.values()), 1)
        self.assertNotIn("navigation_path", str(single["live"]))
        self.assertNotIn("Refresh all", str(single["home"]))
        self.assertIn("Refresh photo", str(single["home"]))
        self.assertIn("more-info", str(single["live"]))

    def test_more_than_ten(self):
        views = self.layout(13, 10)
        self.assertNotIn("all", views)
        self.assertEqual(players(views["group-3"]), self.items[10:])

    async def test_hidden_disabled_and_untrusted_display_names(self):
        def entry(number, hidden, disabled):
            return SimpleNamespace(entity_id=f"camera.item_{number}", direct_white=False,
                                   registry_entry=SimpleNamespace(hidden=hidden, disabled=disabled))
        hass = SimpleNamespace(states=SimpleNamespace(get=lambda key: SimpleNamespace(
            name="{{ sensitive_example }} Private Live")))
        context = SimpleNamespace(dashboard_cameras=[
            entry(1, False, False), entry(2, True, False), entry(3, False, True)],
            session_lock=SimpleNamespace(limit=10))
        board = self.ui.Multiview(hass, context)
        config = await board.async_load(False)
        for tab in config["views"]:
            self.assertEqual(players(tab, "auto"), ["camera.item_1"])
            self.assertNotIn("camera.item_2", str(tab))
            self.assertNotIn("camera.item_3", str(tab))
        self.assertNotIn("sensitive_example", str(config))

    def test_foreign_owner_not_removed(self):
        ui = self.ui
        foreign = object()
        panels = {ui.PATH: foreign}
        dashboards = {ui.PATH: foreign}
        hass = SimpleNamespace(data={
            ui.frontend.DATA_PANELS: panels,
            ui.LOVELACE_DATA: SimpleNamespace(dashboards=dashboards),
        })
        panel = ui.Multiview(hass, None)
        panel._panel = object()
        panel.remove()
        self.assertIs(dashboards[ui.PATH], foreign)
        self.assertIs(panels[ui.PATH], foreign)

    def test_public_tabs_keep_old_routes_and_groups_return_to_live(self):
        for n in (0, 1, 2, 5, 7, 10, 11, 13):
            views = self.layout(n, 5)
            visible = [(v["path"], v["title"]) for v in views.values() if not v.get("subview")]
            self.assertEqual(visible, [("home", "Snapshots"), ("live", "Live View"),
                                       ("status", "Status"), ("security", "Security")])
            for v in views.values():
                if v.get("subview"):
                    photo = v["path"].startswith("photo-")
                    target = "home" if photo else "live"
                    self.assertEqual(v["back_path"], f"/blink-multiview/{target}")
                    buttons = [node for node in self.walk(v)
                               if node.get("tap_action", {}).get("action") == "navigate"]
                    self.assertEqual([node["tap_action"]["navigation_path"] for node in buttons],
                                     [v["back_path"]])
                    self.assertEqual(buttons[0]["name"], "Back to Snapshots" if photo else "Back to Live View")

    def test_snapshot_and_live_instructions_belong_to_their_tabs(self):
        views = self.layout(7, 5)
        def hints(path):
            return " ".join(node["content"] for node in self.walk(views[path])
                            if node.get("type") == "markdown").replace("**", "").lower()

        snapshots, live = hints("home"), hints("live")
        for note in ("snapshot_refresh", "recent refreshes", "5 min"):
            self.assertIn(note, snapshots)
            self.assertNotIn(note, live)
        for note in ("limit 5", "30 s", "tap a photo or group"):
            self.assertIn(note, live)
            self.assertNotIn(note, snapshots)
        self.assertIn("7 cameras", snapshots)
        self.assertIn("7 cameras", live)
        self.assertIn("tap a photo to enlarge", snapshots)
        self.assertNotIn("enlarge", live)
        self.assertNotIn("return to cameras", str(views).lower())

    def test_snapshot_actions_target_only_photos_and_live_actions_only_open_viewers(self):
        for n in (1, 2, 5, 7, 10, 11):
            views = self.layout(n, 10)
            home, live = views["home"], views["live"]
            for node in self.walk(home):
                if node.get("action") == "navigate":
                    route = node["navigation_path"]
                    self.assertRegex(route, r"^/blink-multiview/photo-[0-9a-f]{24}$")
                    self.assertTrue(views[route.split("/")[-1]]["subview"])
                    continue
                if node.get("action") not in (None, "none"):
                    self.assertEqual(node["action"], "perform-action")
                    self.assertEqual(node["perform_action"], "blink_private_live.refresh_snapshots")
            self.assertNotIn("refresh_snapshots", str(live))
            self.assertNotIn("Refresh photo", str(live))
            self.assertNotIn("Refresh all", str(live))
            for node in self.walk(live):
                self.assertIn(node.get("action"), (None, "none", "navigate", "more-info"))
                if node.get("action") == "navigate":
                    prefix = "/blink-multiview/"
                    self.assertTrue(node["navigation_path"].startswith(prefix))
                    self.assertTrue(views[node["navigation_path"].removeprefix(prefix)]["subview"])

    def test_watch_all_uses_visible_camera_count_and_never_configured_maximum(self):
        for count, limit in ((5, 10), (7, 5), (7, 10), (10, 10), (11, 10)):
            views = self.layout(count, limit)
            all_buttons = [node for node in self.walk(views["live"])
                           if node.get("name", "").startswith("Watch all")]
            if count > 10:
                self.assertEqual(all_buttons, [])
                continue
            self.assertEqual([node["name"] for node in all_buttons], [f"Watch all {count}"])
            route = "locked-all" if count > limit else "all"
            self.assertEqual(all_buttons[0]["tap_action"]["navigation_path"], f"/blink-multiview/{route}")

    def test_thumbnails_have_no_actions(self):
        for n in (0,1,5,10,13):
            views = self.layout(n, 5)
            for path in ("status", "security"):
                view = views[path]
                self.assertEqual(sorted(players(view,"auto")),sorted(self.items))
                self.assertFalse(players(view))
                self.assertNotIn("refresh_snapshots",str(view))
                for card in self.walk(view):
                    if card.get("type")=="picture-entity":
                        for key in ("tap_action","hold_action","double_tap_action"):
                            self.assertEqual(card[key],{"action":"none"})
                for private in ("token=","camera_proxy","access_token","initial_image"):
                    self.assertNotIn(private,str(view))

    @classmethod
    def walk(cls, node):
        if isinstance(node,dict):
            yield node
            for child in node.values():
                yield from cls.walk(child)
        if isinstance(node,list):
            for child in node:
                yield from cls.walk(child)

    def test_shared_arming_and_individual_motion(self):
        ids = ["camera.private_a","camera.private_b","camera.private_c"]
        names = ["Door","Garage","Garden"]
        systems = ["alarm_control_panel.north","alarm_control_panel.north","alarm_control_panel.south"]
        controls = {e:self.ui.Bindings(systems[i],f"switch.cam_{i}",f"binary_sensor.cam_{i}")
                    for i,e in enumerate(ids)}
        layout=self.ui.build_dashboard(ids,3,cameras=[(True,n,e) for n,e in zip(names,ids)],
            controls=controls,names={systems[0]:"North",systems[-1]:"South"})
        sec=next(tab for tab in layout["views"] if tab["path"] == "security")
        self.assertEqual(sec["type"], "sections")
        self.assertEqual(sec["max_columns"], 2)
        system_section, camera_section = sec["sections"]
        self.assertEqual(system_section["cards"][0]["heading"], "Blink systems")
        state_cards = system_section["cards"][1:]
        self.assertEqual([c["cards"][0]["entity"] for c in state_cards], systems[::2])
        self.assertFalse(players(system_section, "auto"))
        self.assertEqual(camera_section["cards"][0]["heading"], "Cameras")
        for block, entity, name, system in zip(camera_section["cards"][1:], ids, names, systems, strict=True):
            self.assertEqual(players(block, "auto"), [entity])
            heading = block["cards"][0]
            self.assertEqual(heading["heading"], name)
            self.assertEqual(heading["badges"][0]["entity"], system)
        actions = [c for c in self.walk(sec) if c.get("action")=="perform-action"]
        self.assertEqual(len(actions),10)
        for action in actions:
            self.assertTrue(action["confirmation"]["text"])
            self.assertIn(action["perform_action"], ("blink_private_live.set_system_armed",
                                                      "blink_private_live.set_camera_motion"))
            data=action["data"]
            self.assertIn(data["camera"],ids)
            self.assertIs(type(data["enabled"]),bool)
            if data["control"] == systems[0]:
                for name in names[:2]:
                    self.assertIn(name,action["confirmation"]["text"])
                self.assertNotIn(names[2],action["confirmation"]["text"])
        for key in set(systems) | {b.switch for b in controls.values()}:
            self.assertCountEqual([a["data"]["enabled"] for a in actions if a["data"]["control"]==key],
                                  [True,False])

    def test_security_mode_is_explicit_and_current_mode_is_inert(self):
        card = self.ui._system_card("alarm_control_panel.hub", "Hub", [("camera.a", "A")])
        state, disarmed, armed = card["cards"]
        self.assertEqual(state["type"], "tile")
        self.assertEqual(state["entity"], "alarm_control_panel.hub")
        self.assertNotIn("features", state)
        for key in ("tap_action", "hold_action", "double_tap_action"):
            self.assertEqual(state[key], {"action": "none"})
            self.assertEqual(state["icon_" + key], {"action": "none"})
        for readout, row, active in (("disarmed", disarmed, 0), ("armed_away", armed, 1)):
            self.assertEqual(row["conditions"], [
                {"condition": "state", "entity": state["entity"], "state": readout}
            ])
            self.assertEqual(row["card"]["type"], "horizontal-stack")
            modes = row["card"]["cards"]
            self.assertEqual(len(modes), 2)
            self.assertEqual(modes[active]["tap_action"], {"action": "none"})
            self.assertTrue(modes[0]["icon"].startswith("mdi:shield-off"))
            self.assertTrue(modes[1]["icon"].startswith("mdi:lock"))
            for mode in modes:
                for gesture in ("hold_action", "double_tap_action"):
                    self.assertEqual(mode[gesture], {"action": "none"})
            tap = modes[1-active]["tap_action"]
            self.assertEqual(tap["perform_action"], "blink_private_live.set_system_armed")
            self.assertEqual(tap["data"], {
                "enabled": not bool(active), "camera": "camera.a", "control": state["entity"]
            })
            self.assertIn("entire Blink system", tap["confirmation"]["text"])

    def test_security_confirmations_for_long_system(self):
        card = self.ui._system_card("alarm_control_panel.hub", "Hub",
                                    [(f"camera.c{i}", f"Cam {i}") for i in range(9)])
        actions = [n for n in self.walk(card) if n.get("action") == "perform-action"]
        self.assertEqual(len(actions), 2)
        for tap in actions:
            text = tap["confirmation"]["text"]
            self.assertIn("Cam 0, Cam 1, Cam 2, Cam 3, Cam 4 and 4 more", text)
            self.assertIn("hidden", text)

    def test_motion_tile_is_read_only_and_detection_uses_confirmed_setter(self):
        b = self.ui.Bindings("alarm_control_panel.home", "switch.door", "binary_sensor.door")
        card = self.ui._security_camera("camera.door", "Door", b, "Home")
        heading, row = card["cards"]
        self.assertEqual(heading["heading"], "Door")
        self.assertEqual(heading["badges"][0]["entity"], b.alarm)
        self.assertEqual(row["type"], "horizontal-stack")
        thumbnail, body = row["cards"]
        self.assertEqual(players(thumbnail, "auto"), ["camera.door"])
        motion, detector = body["cards"]
        self.assertEqual((motion["type"], motion["entity"]), ("tile", b.motion))
        self.assertEqual(motion["tap_action"], {"action": "none"})
        off, on, other = detector["cards"]
        for value, variant, enabled in (("off", off, True), ("on", on, False)):
            self.assertEqual(variant["conditions"], [
                {"condition": "state", "entity": b.switch, "state": value}])
            tile = variant["card"]
            self.assertEqual((tile["type"], tile["entity"]), ("tile", b.switch))
            tap = tile["tap_action"]
            self.assertEqual(tap["perform_action"], "blink_private_live.set_camera_motion")
            self.assertEqual(tap["data"], {
                "camera": "camera.door", "control": b.switch, "enabled": enabled})
            self.assertIn("Door", tap["confirmation"]["text"])
            self.assertIn("one camera", tap["confirmation"]["text"])
        self.assertCountEqual(other["conditions"][0]["state_not"], ["on", "off"])
        self.assertNotIn("perform_action", str(other))
        for tile in (motion, off["card"], on["card"]):
            for key in ("icon_tap_action", "icon_hold_action", "icon_double_tap_action",
                        "hold_action", "double_tap_action"):
                self.assertEqual(tile[key], {"action": "none"})

    def test_partial_security_mapping_keeps_thumbnail_without_borrowing_controls(self):
        view = self.ui._security_view(
            [(False, "A", "camera.a"), (True, "B", "camera.b")],
            {"camera.a": self.ui.Bindings("alarm_control_panel.first", "switch.a"),
             "camera.b": self.ui.Bindings(motion="binary_sensor.b")},
            {"alarm_control_panel.first": "blink First"})
        systems, cameras = view["sections"]
        self.assertEqual(systems["cards"][1]["cards"][0]["name"], "Blink First")
        self.assertEqual(players(view, "auto"), ["camera.a", "camera.b"])
        incomplete = cameras["cards"][2]
        self.assertNotIn("perform_action", str(incomplete))
        self.assertNotIn("alarm_control_panel.first", str(incomplete))
        self.assertIn("System unavailable", str(incomplete))
        self.assertIn("Detection unavailable", str(incomplete))
        self.assertIn("binary_sensor.b", str(incomplete))
        self.assertIn("Motion unavailable", str(cameras["cards"][1]))

    def test_missing_security_target_stays_read_only(self):
        layout=self.layout(2,2)
        self.assertNotIn("perform_action",str(layout["security"]))
        self.assertIn("unavailable",str(layout["security"]))
        self.assertNotIn("perform_action",str(layout["status"]))

    def test_no_display_name_in_templates(self):
        ids=["camera.ha_1"]
        cameras=[(True,"West <door> & gate",ids[0])]
        binding=self.ui.Bindings("alarm_control_panel.w","switch.w","binary_sensor.w")
        layout=self.ui.build_dashboard(ids,1,cameras=cameras,controls={ids[0]:binding},
                                       names={binding.alarm:"Porch"})
        for card in self.walk(layout):
            if card.get("type")=="markdown":
                self.assertNotIn("West",card["content"])
                self.assertNotIn("Porch",card["content"])

    def test_both_screen_widths_have_exactly_one_copy_per_camera(self):
        for n in range(1, 14):
            views = self.layout(n, 1)
            for path in ("home", "live"):
                with self.subTest(cameras=n, tab=path):
                    wrappers = views[path]["cards"][0]["cards"][-2:]
                    self.assertEqual([branch["conditions"] for branch in wrappers], [
                        [{"condition": "screen", "media_query": "not all and (min-width: 768px)"}],
                        [{"condition": "screen", "media_query": "(min-width: 768px)"}],
                    ])
                    widths = (min(n, 2), min(n, 2 if n <= 4 else 3 if n <= 6 else 4))
                    for branch, columns in zip(wrappers, widths, strict=True):
                        grid = branch["card"]
                        self.assertEqual(grid["columns"], columns)
                        self.assertEqual(players(grid, "auto"), self.items)
                        self.assertEqual(players(grid, "live"), [])
                        for entity, cell in zip(self.items, grid["cards"], strict=True):
                            picture, = [c for c in cell["cards"] if c["type"] == "picture-entity"]
                            self.assertEqual(picture["entity"], entity)
                            for key in ("hold_action", "double_tap_action"):
                                self.assertEqual(picture[key], {"action": "none"})
                            if path == "live":
                                self.assertEqual(picture["tap_action"], {"action": "more-info"})
                                self.assertIs(cell["cards"][-2], picture)
                                continue
                            self.assertEqual(picture["tap_action"], {
                                "action": "navigate", "navigation_path": "/blink-multiview/" + self.ui._photo_path(entity)})
                            self.assertIs(cell["cards"][-4], picture)
                            button, caption = cell["cards"][-2:]
                            self.assertIn("snapshot_time", caption["content"])
                            self.assertIn("mdi:clock-outline", caption["content"])
                            self.assertNotIn("conditions", caption)
                            self.assertEqual(caption["type"], "markdown")
                            self.assertTrue(caption["text_only"])
                            self.assertIn("snapshot_freshness", caption["content"])
                            self.assertIn(entity, caption["content"])
                            self.assertNotIn("tap_action", caption)
                            self.assertEqual(button["name"], "Refresh photo")
                            tap = button["tap_action"]
                            self.assertEqual(tap["target"], {"entity_id": [entity]})
                            self.assertEqual(tap["perform_action"], "blink_private_live.refresh_snapshots")

    async def test_phone_name_above_picture_and_short_wide_label(self):
        entity = SimpleNamespace(entity_id="camera.test_private_live",
                                 direct_white=False, registry_entry=None)
        hass = SimpleNamespace(states=SimpleNamespace(get=lambda key: SimpleNamespace(
            name="Side Entrance Private Live")))
        ctx = SimpleNamespace(dashboard_cameras=[entity],session_lock=SimpleNamespace(limit=1))
        dashboard = await self.ui.Multiview(hass,ctx).async_load(False)
        for tab in dashboard["views"][:2]:
            thin, wide = tab["cards"][0]["cards"][-2:]
            heading, picture, *buttons = thin["card"]["cards"][0]["cards"]
            self.assertEqual(heading["heading"], "Side Entrance")
            self.assertFalse(picture["show_name"])
            self.assertEqual(picture["entity"], "camera.test_private_live")
            desktop = wide["card"]["cards"][0]["cards"][0]
            self.assertEqual(desktop["name"], "Side Entrance")
            self.assertTrue(desktop["show_name"])
            self.assertEqual([b["type"] for b in buttons],
                             ["conditional", "button", "markdown"] if tab["path"] == "home" else ["conditional"])
            self.assertEqual([b["name"] for b in buttons if b["type"] == "button"],
                             ["Refresh photo"] if tab["path"] == "home" else [])

    def test_enlargement_is_one_inert_cached_photo_and_back_navigation(self):
        views = self.layout(10, 1)
        photos = {key: v for key, v in views.items() if key.startswith("photo-")}
        self.assertEqual(len(photos), len(self.items))
        for thumbnail in self.walk(views["home"]):
            if thumbnail.get("type") != "picture-entity":
                continue
            photo = photos[thumbnail["tap_action"]["navigation_path"].split("/")[-1]]
            self.assertEqual(photo["type"], "panel")
            self.assertEqual(players(photo, "auto"), [thumbnail["entity"]])
            self.assertFalse(players(photo))
            for node in self.walk(photo):
                self.assertIn(node.get("action"), (None, "none", "navigate"))
                if node.get("type") == "picture-entity":
                    self.assertEqual(node["fit_mode"], "contain")
                    for key in ("tap_action", "hold_action", "double_tap_action"):
                        self.assertEqual(node[key], {"action": "none"})
            for forbidden in ("camera_proxy", "token=", "perform_action", "more-info", "retry_live_view"):
                self.assertNotIn(forbidden, str(photo))

    def test_photo_routes_stay_bound_on_reordering_and_renaming(self):
        def targets(items):
            cameras = [(True, f"Room {i}", e) for i, e in enumerate(items)]
            config = self.ui.build_dashboard(items, 2, cameras=cameras)
            return {v["path"]: players(v, "auto") for v in config["views"] if v["path"].startswith("photo-")}
        ids = ["camera.hall", "camera.garage", "camera.room"]
        routes = targets(ids)
        self.assertEqual(routes, targets(ids[::-1]))
        self.assertNotIn(self.ui._photo_path(ids[1]), targets(ids[::2]))
        for route in routes:
            self.assertRegex(route, r"^photo-[0-9a-f]{24}$")

    def test_offline_flag_is_local_to_each_still_and_ignores_unavailable(self):
        views = self.layout(5, 5)
        for key in ("home", "live", *(k for k in views if k.startswith("photo-"))):
            page = views[key]
            pictures = [c["entity"] for c in self.walk(page) if c.get("type") == "picture-entity"]
            badges = [c for c in self.walk(page) if c.get("type") == "conditional"
                      and c["card"].get("type") == "markdown"]
            self.assertEqual(len(badges), len(pictures))
            for badge, entity in zip(badges, pictures, strict=True):
                self.assertEqual(badge["conditions"], [
                    {"condition": "state", "entity": entity, "state_not": ["unknown", "unavailable"]},
                    {"condition": "state", "entity": entity, "attribute": "blink_connectivity",
                     "state": "Offline"},
                ])
                self.assertIn('alert-type="error"><b>Offline</b>', badge["card"]["content"])
                self.assertNotIn("action", str(badge))

    def test_no_breakpoints_or_double_players_in_live_subviews(self):
        for n in (2,5,10):
            views=self.layout(n,n)
            self.assertEqual(players(views["all"]),self.items)
            self.assertNotIn("media_query",str(views["all"]))
            self.assertNotIn("refresh_snapshots",str(views["all"]))
            self.assertNotIn("media_query",str(views["status"]))
            self.assertNotIn("media_query",str(views["security"]))
