"""Offline checks for the shared dashboard order, favourites and Security targets."""

import importlib
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

try:
    from homeassistant import config_entries
except ImportError:
    config_entries = None


def camera(i):
    entity = f"camera.fixture_{i}"
    record = NS(id=f"{i:032x}", entity_id=entity, name=None, disabled=False, hidden=False)
    return NS(entity_id=entity, registry_entry=record, direct_white=i == 4,
              name=f"Fixture {i:02} Private Live")


def nodes(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from nodes(value)
    elif isinstance(obj, list):
        for child in obj:
            yield from nodes(child)


def images(view, mode="auto"):
    return [node["entity"] for node in nodes(view) if node.get("camera_view") == mode]


@unittest.skipIf(config_entries is None, "Home Assistant is not installed")
class LayoutTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_layout_test")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}), patch.dict(config_entries.HANDLERS):
            cls.flow_module = importlib.import_module(pkg.__name__ + ".config_flow")
            cls.ui = importlib.import_module(pkg.__name__ + ".dashboard")

    def setUp(self):
        self.cameras = [camera(i) for i in range(5)]
        self.ids = [c.registry_entry.id for c in self.cameras]
        self.entities = [c.entity_id for c in self.cameras]
        self.default = [self.entities[4], *self.entities[:4]]
        self.original = {"show_dashboard": True, "max_live_cameras": 5, "white_webrtc": True,
                         "white_host_hash": "c" * 64, "other": True}
        self.entry = NS(entry_id="fixture", options=self.original.copy())
        self.context = NS(dashboard_cameras=self.cameras, dashboard=object(), server_memories=[],
                          session_lock=NS(limit=5))
        self.hass = NS(config_entries=NS(async_get_known_entry=lambda key: self.entry),
                       data={self.flow_module.DOMAIN: {self.entry.entry_id: self.context}},
                       states=NS(get=lambda entity: None))
        self.flow = self.flow_module.PrivateLiveConfigFlow.async_get_options_flow(self.entry)
        self.flow.handler, self.flow.hass = self.entry.entry_id, self.hass

    async def editor(self, **changes):
        start = await self.flow.async_step_init()
        form = await self.flow.async_step_init(start["data_schema"]({"manage_layout": True, **changes}))
        self.assertEqual(form["step_id"], "layout")
        return form["data_schema"]

    async def save(self, **choices):
        schema = await self.editor()
        result = await self.flow.async_step_layout(schema(choices))
        self.assertEqual(result["type"], "create_entry", result.get("errors"))
        self.entry.options = result["data"]

    async def views(self):
        def binding(hass, camera):
            i = int(camera.registry_entry.id, 16)
            # Cameras 0 and 3 share a system, but need not be adjacent.
            alarm = f"alarm_control_panel.system_{0 if i == 3 else i}"
            return self.ui.Bindings(alarm, f"switch.test_{i}", f"binary_sensor.test_{i}")

        self.context.options = self.entry.options
        with patch.object(self.ui, "bindings", binding):
            result = await self.ui.Multiview(self.hass, self.context).async_load(False)
        return {view["path"]: view for view in result["views"]}

    def assert_order(self, views, expected):
        for path in ("home", "live", "status", "security"):
            # Snapshots and Live View contain separate phone and wide grids.
            self.assertEqual(images(views[path]), expected * (2 if path in ("home", "live") else 1))
            self.assertFalse(images(views[path], "live"))

    async def test_form_uses_native_handles_and_shows_unpinned_base_order(self):
        self.entry.options.update(camera_order=self.ids, favourites=self.ids[3:])
        schema = await self.editor()
        values = {key.schema: key.description["suggested_value"] for key in schema.schema
                  if key.description}
        self.assertEqual(values, {"camera_order": self.entities, "favourites": self.ids[3:]})
        config = schema.schema["camera_order"].config
        self.assertTrue(config["multiple"] and config["reorder"])
        self.assertEqual(config["include_entities"], self.entities)

    async def test_unedited_default_is_dynamic_and_cancellation_is_inert(self):
        await self.editor(max_live_cameras=2)
        self.assertEqual(self.entry.options, self.original)
        await self.save(camera_order=self.default, favourites=[])
        self.assertEqual(self.entry.options, self.original)
        await self.save(favourites=[self.ids[2]])
        self.assertNotIn("camera_order", self.entry.options)
        self.cameras[3].name = "A camera"
        await self.assert_dashboard_indices([2, 4, 3, 0, 1])

    async def assert_dashboard_indices(self, indices):
        self.assert_order(await self.views(), [self.entities[i] for i in indices])

    async def test_order_saved_only_as_registry_ids_and_renames_follow_camera(self):
        await self.save(camera_order=self.entities[::-1], favourites=[self.ids[2]])
        self.assertEqual(self.entry.options, {**self.original, "camera_order": self.ids[::-1],
                                             "favourites": [self.ids[2]]})
        c = self.cameras[2]
        c.entity_id = c.registry_entry.entity_id = "camera.renamed"
        c.name = "Renamed"
        self.entities[2] = c.entity_id
        views = await self.views()
        self.assert_order(views, [c.entity_id, self.entities[4], self.entities[3], *self.entities[1::-1]])
        for path in ("home", "live", "security", "status"):
            self.assertIn("★ Renamed", str(views[path]))
        self.assertNotIn(self.ids[2], json.dumps(views))

    async def test_duplicate_display_names_keep_distinct_labels_and_targets(self):
        self.hass.states.get = lambda entity: NS(name="Driveway Private Live")
        schema = await self.editor()
        labels = {row["label"] for row in schema.schema["favourites"].config["options"]}
        self.assertEqual(labels, {f"Driveway · {e}" for e in self.entities})
        await self.save(favourites=[self.ids[2]])
        await self.assert_dashboard_indices([2, 4, 0, 1, 3])

    async def test_security_system_row_and_motion_commands_remain_identical(self):
        before = (await self.views())["security"]
        await self.save(camera_order=self.entities, favourites=[self.ids[2], self.ids[0]])
        views = await self.views()
        self.assert_order(views, [self.entities[i] for i in (0, 2, 1, 3, 4)])
        after = views["security"]
        self.assertEqual(before["sections"][0], after["sections"][0])
        self.assertEqual(len(after["sections"][0]["cards"]), 5)  # heading + four systems
        def commands(view):
            return sorted(json.dumps(n, sort_keys=True) for n in nodes(view)
                          if n.get("action") == "perform-action")
        self.assertEqual(commands(before), commands(after))
        rows = [card["cards"][0] for card in after["sections"][1]["cards"][1:]]
        self.assertEqual(rows[0]["badges"], rows[3]["badges"])
        self.assertNotEqual(rows[0]["badges"], rows[1]["badges"])
        self.assertEqual([r["heading"].startswith("★ ") for r in rows], [True, True, False, False, False])

    async def test_saved_pair_keeps_members_order_target_and_preference(self):
        key = "a" * 32
        group = {"name": "Entrances", "id": key, "members": self.ids[1::-1]}
        self.entry.options.update(camera_groups=[group], preferred_group=key)
        before = await self.views()
        await self.save(camera_order=self.entities[::-1], favourites=self.ids[2:])
        after = await self.views()
        self.assertEqual(after["saved-" + key], before["saved-" + key])
        self.assertEqual(images(after["saved-" + key], "live"), self.entities[1::-1])
        self.assertEqual(self.entry.options["preferred_group"], key)
        self.assertEqual(self.entry.options["camera_groups"], [group])
        self.assertFalse(any(p.startswith("pair") for p in after))

    async def test_automatic_pair_uses_first_two_and_old_route_is_retired(self):
        self.assertIn("pair", await self.views())
        await self.save(camera_order=self.entities, favourites=self.ids[1:3])
        views = await self.views()
        self.assertNotIn("pair", views)
        path, = [p for p in views if p.startswith("pair-")]
        self.assertEqual(images(views[path], "live"), self.entities[1:3])
        self.assertEqual(images(views["all"], "live"), [self.entities[i] for i in (1, 2, 0, 3, 4)])
        self.context.session_lock.limit = 1
        locked = await self.views()
        self.assertFalse(images(locked[path], "live"))
        self.assertFalse(images(locked["all"], "live"))

    async def test_more_than_ten_can_be_ordered_without_raising_limit(self):
        self.cameras.extend(camera(i) for i in range(5, 12))
        reverse = [c.entity_id for c in self.cameras[::-1]]
        await self.save(camera_order=reverse)
        views = await self.views()
        self.assert_order(views, reverse)
        self.assertNotIn("all", views)
        pages = [images(v, "live") for path, v in views.items() if path.startswith("group-")]
        self.assertEqual(pages, [reverse[:5], reverse[5:10], reverse[10:]])

    async def test_partial_order_keeps_omitted_and_new_cameras(self):
        await self.save(camera_order=self.entities[2:4])
        self.cameras.append(camera(5))
        self.assert_order(await self.views(), [self.entities[i] for i in (2, 3, 4, 0, 1)]
                          + ["camera.fixture_5"])

    async def test_hidden_and_disabled_cameras_recover_positions_and_stars(self):
        await self.save(camera_order=self.entities, favourites=self.ids[1:3])
        self.cameras[1].registry_entry.hidden = True
        self.cameras[2].registry_entry.disabled = True
        await self.assert_dashboard_indices([0, 3, 4])
        await self.save(camera_order=[self.entities[i] for i in (3, 0, 4)], favourites=[self.ids[4]])
        self.cameras[1].registry_entry.hidden = False
        self.cameras[2].registry_entry.disabled = False
        self.assertEqual(self.entry.options["camera_order"], [self.ids[i] for i in (3, 1, 2, 0, 4)])
        await self.assert_dashboard_indices([1, 2, 4, 3, 0])

    async def test_clear_stars_then_explicit_reset_restores_defaults(self):
        await self.save(camera_order=self.entities, favourites=self.ids[1:])
        await self.save(favourites=[])
        await self.assert_dashboard_indices(range(5))
        self.assertNotIn("favourites", self.entry.options)
        await self.save(reset_layout=True, favourites=self.ids)
        self.assertEqual(self.entry.options, self.original)
        self.assert_order(await self.views(), self.default)

    async def test_stale_or_malformed_saved_preferences_never_hide_or_reassign(self):
        for invalid in (None, {}, [[]], [self.ids[2]] * 2, ["camera.foreign"], ["b" * 32]):
            with self.subTest(invalid=invalid):
                self.entry.options.update(camera_order=invalid, favourites=invalid)
                self.assert_order(await self.views(), self.default)

    async def test_reject_unknown_duplicate_and_cross_field_values(self):
        await self.editor()
        for field, bad in (("camera_order", self.ids), ("camera_order", ["camera.other"]),
                           ("favourites", self.entities), ("favourites", ["d" * 32]),
                           ("camera_order", self.entities * 2), ("favourites", self.ids * 2)):
            result = await self.flow.async_step_layout({field: bad})
            self.assertEqual(result["errors"], {field: "invalid_layout"})
        self.assertEqual(self.entry.options, self.original)

    async def test_registry_id_reassigned_while_editing_aborts(self):
        await self.editor()
        self.cameras[1].registry_entry.id = "f" * 32
        result = await self.flow.async_step_layout({"camera_order": self.entities})
        self.assertEqual(result["reason"], "cameras_changed")
        self.assertEqual(self.entry.options, self.original)

    async def test_concurrent_edit_before_or_during_layout_aborts(self):
        start = await self.flow.async_step_init()
        self.entry.options["max_live_cameras"] = 3
        result = await self.flow.async_step_init(start["data_schema"]({"manage_layout": True}))
        self.assertEqual(result["reason"], "options_changed")
        await self.editor()
        self.entry.options["max_live_cameras"] = 4
        self.assertEqual((await self.flow.async_step_layout({"reset_layout": True}))["reason"],
                         "options_changed")
        self.assertEqual(self.entry.options["max_live_cameras"], 4)

    async def test_one_editor_at_a_time(self):
        form = await self.flow.async_step_init({"manage_layout": True, "manage_groups": True})
        self.assertEqual(form["errors"], {"manage_layout": "choose_editor"})

    async def test_no_eligible_cameras(self):
        for c in self.cameras:
            c.registry_entry.disabled = True
        result = await self.flow.async_step_init({"manage_layout": True})
        self.assertEqual(result["reason"], "no_layout_cameras")
