"""Native options forms and local group resolution without starting a camera."""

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


def camera(index):
    entity = f"camera.test_{index}"
    return NS(entity_id=entity, name=f"Fixture {index} Private Live",
              registry_entry=NS(hidden=False, disabled=False, entity_id=entity,
                                id=f"{index:032x}", name=None))


@unittest.skipIf(config_entries is None, "Home Assistant is not installed")
class GroupOptionsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        package = ModuleType("group_flow_test")
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {package.__name__: package}), patch.dict(config_entries.HANDLERS):
            cls.flow_module = importlib.import_module(package.__name__ + ".config_flow")
            cls.groups = importlib.import_module(package.__name__ + ".groups")

    def setUp(self):
        self.original = {"show_dashboard": True, "white_webrtc": True, "max_live_cameras": 5,
                         "unrelated": True}
        self.entry = NS(entry_id="fixture", options=self.original.copy())
        self.cameras = [camera(n) for n in range(1, 12)]
        self.keys = [c.registry_entry.id for c in self.cameras]
        self.context = NS(dashboard_cameras=self.cameras, dashboard=object(), server_memories=[])
        self.hass = NS(config_entries=NS(async_get_known_entry=lambda key: self.entry),
                       data={self.flow_module.DOMAIN: {self.entry.entry_id: self.context}})
        self.flow = self.flow_module.PrivateLiveConfigFlow.async_get_options_flow(self.entry)
        self.flow.handler, self.flow.hass = self.entry.entry_id, self.hass

    async def begin(self, **settings):
        start = await self.flow.async_step_init()
        data = start["data_schema"]({"manage_groups": True, **settings})
        form = await self.flow.async_step_init(data)
        self.assertEqual(form["step_id"], "groups")
        return form

    async def edit(self, key="new"):
        form = await self.begin()
        return await self.flow.async_step_groups(form["data_schema"]({"group": key}))

    async def save(self, name="Pair", members=None, preferred=True, key="new"):
        form = await self.edit(key)
        data = form["data_schema"]({"name": name, "members": members or self.keys[:2],
                                    "preferred": preferred})
        result = await self.flow.async_step_group(data)
        self.assertEqual(result["type"], "create_entry", result.get("errors"))
        self.entry.options = result["data"]
        return self.entry.options["camera_groups"][0 if key != "new" else -1]["id"]

    def resolve(self):
        return self.groups.resolve_groups(self.entry.options, self.cameras)

    async def test_manage_groups_position_and_labels(self):
        form = await self.flow.async_step_init()
        keys = [str(k) for k in form["data_schema"].schema]
        self.assertEqual(keys, ["show_dashboard", "max_live_cameras", "manage_groups", "manage_layout",
                                "white_webrtc", "white_host", "verified", "clear"])
        base = Path(__file__).resolve().parents[1] / "custom_components/blink_private_live"
        for name in ("strings.json", "translations/en.json"):
            step = json.loads((base / name).read_text())["options"]["step"]["init"]
            self.assertEqual(list(step["data"]), keys)
            self.assertIn(step["data"]["manage_groups"], step["description"])
            self.assertNotIn("{pending}", step["description"])
            self.assertIn("{pending}", step["data_description"]["white_host"])
            self.assertIn("{saved}", step["data_description"]["clear"])

    async def test_saved_group_preference_and_relay_survive_unchanged_form(self):
        await self.save("Outdoor", self.keys[3::-1], preferred=False)
        pair = await self.save("Entrances", self.keys[2::-2])
        self.entry.options["white_host_hash"] = "a" * 64
        saved = self.entry.options.copy()
        form = await self.flow.async_step_init()
        defaults = form["data_schema"]({})
        self.assertFalse(defaults["manage_groups"])
        self.assertFalse(defaults["verified"])
        self.assertFalse(defaults["clear"])
        self.assertTrue(defaults["white_webrtc"])
        self.assertEqual(form["description_placeholders"]["saved"], "Yes")
        self.assertEqual((await self.flow.async_step_init(defaults))["data"], saved)
        self.assertEqual(saved["preferred_group"], pair)

    async def test_untrusted_host_never_populates_a_group_form(self):
        raw = "unverified.example.org"
        self.context.server_memories.extend([{"pending_white_host": raw},
                                             {"pending_white_host": "ftp://bad/path"}])
        form = await self.flow.async_step_init()
        self.assertEqual(form["description_placeholders"], {"pending": raw, "saved": "No"})
        self.assertNotIn("white_host", form["data_schema"]({}))
        groups_form = await self.begin()
        self.assertNotIn(raw, str(groups_form))
        self.assertEqual(self.entry.options, self.original)

    async def test_defaults_and_cancel_do_not_touch_options(self):
        self.assertEqual(self.resolve(), ([], None))
        self.assertEqual((await self.flow.async_step_init({}))["data"], self.original)
        await self.begin(max_live_cameras=10)
        self.assertEqual(self.entry.options, self.original)

    async def test_pair_order_no_identifiers_other_than_registry_ids(self):
        selected = [self.keys[3], self.keys[1]]
        key = await self.save(" Cour   arrière  ", selected)
        rows, preferred = self.resolve()
        self.assertEqual(rows, [(key, "Cour arrière", ("camera.test_4", "camera.test_2"))])
        self.assertEqual(preferred, key)
        options = {**self.original, "camera_groups": [
            {"id": key, "name": "Cour arrière", "members": selected}], "preferred_group": key}
        self.assertEqual(self.entry.options, options)
        self.assertEqual((await self.flow.async_step_init({"max_live_cameras": 4}))["data"],
                         {**options, "max_live_cameras": 4})

    async def test_all_ten_and_stable_saved_order(self):
        key = await self.save("Ten", self.keys[9::-1], False)
        pair = await self.save()
        rows, preferred = self.resolve()
        self.assertEqual(rows[0], (key, "Ten", tuple(f"camera.test_{n}" for n in range(10, 0, -1))))
        self.assertEqual(rows[1][0], pair)
        self.assertEqual(preferred, pair)
        self.assertEqual(self.entry.options["max_live_cameras"], 5)

    async def test_duplicate_labels_are_disambiguated(self):
        self.cameras[1].registry_entry.name = self.cameras[0].name
        self.cameras[3].registry_entry.hidden = True
        self.cameras[4].registry_entry.disabled = True
        form = await self.edit()
        selector = form["data_schema"].schema["members"]
        labels = {opt["value"]: opt["label"] for opt in selector.config["options"]}
        self.assertTrue(selector.config["multiple"])
        self.assertNotIn(self.keys[3], labels)
        self.assertNotIn(self.keys[4], labels)
        self.assertIn(self.cameras[0].entity_id, labels[self.keys[0]])
        self.assertIn(self.cameras[1].entity_id, labels[self.keys[1]])

    async def test_duplicate_or_invalid_group_names(self):
        await self.save("Front porch")
        await self.edit()
        for name, reason in [(" FRONT  PORCH ", "duplicate_group"), ("", "invalid_group_name"),
                             ("{{ test }}","invalid_group_name"), ("x" * 33, "invalid_group_name"),
                             ("<test>", "invalid_group_name")]:
            result = await self.flow.async_step_group({"name": name, "members": self.keys[:2]})
            self.assertEqual(result["errors"], {"name": reason})

    async def test_rejects_duplicate_single_large_and_foreign_lists(self):
        await self.edit()
        for members in (self.keys[:1], self.keys[:1] * 2, self.keys, self.keys[:1]+["f"*32], []):
            result = await self.flow.async_step_group({"name": "Test", "members": members})
            self.assertEqual(result["errors"], {"members": "invalid_members"})
        result = await self.flow.async_step_group({"name": "Test", "members": self.keys[:3],
                                                  "preferred": True})
        self.assertEqual(result["errors"], {"preferred": "invalid_pair"})

    async def test_edit_change_rotates_url_and_preserves_group_position(self):
        before = await self.save()
        other = await self.save("Another", self.keys[2:4], False)
        after = await self.save("New pair", self.keys[5:7], True, key=before)
        self.assertNotEqual(after, before)
        groups, preferred = self.resolve()
        self.assertEqual(preferred, after)
        self.assertEqual([group[0] for group in groups], [after, other])

    async def test_uncheck_restores_auto_pair(self):
        key = await self.save()
        form = await self.edit(key)
        defaults = {k.schema: k.description["suggested_value"] for k in form["data_schema"].schema}
        self.assertTrue(defaults["preferred"])
        self.assertEqual(defaults["members"], self.keys[:2])
        self.assertEqual(await self.save(key=key, preferred=False), key)
        self.assertNotIn("preferred_group", self.entry.options)
        self.assertIsNone(self.resolve()[1])

    async def test_delete_preferred_pair_works_without_cameras(self):
        key = await self.save()
        self.cameras.clear()
        form = await self.begin()
        result = await self.flow.async_step_groups(form["data_schema"]({
            "group": key, "delete_group": True}))
        self.assertEqual(result["data"], self.original)

    async def test_new_group_cannot_be_removed(self):
        await self.save()
        await self.begin()
        result = await self.flow.async_step_groups({"group": "new", "delete_group": True})
        self.assertEqual(result["errors"], {"group": "select_group"})

    async def test_rename_and_reassigned_entity_id(self):
        key = await self.save()
        first = self.cameras[0]
        first.name = "Renamed"
        first.entity_id = first.registry_entry.entity_id = "camera.changed"
        self.assertEqual(self.resolve()[0][0][2], ("camera.changed", "camera.test_2"))
        self.cameras[0] = camera(24)
        self.cameras[0].entity_id = self.cameras[0].registry_entry.entity_id = "camera.test_1"
        self.assertEqual(self.resolve(), ([(key, "Pair", None)], key))

    async def test_disabled_hidden_or_missing_blocks_group_and_keeps_edit_placeholder(self):
        key = await self.save()
        first = self.cameras[0]
        first.registry_entry.disabled = True
        self.assertEqual(self.resolve(), ([(key, "Pair", None)], key))
        first.registry_entry.disabled = False
        first.registry_entry.hidden = True
        self.assertEqual(self.resolve(), ([(key, "Pair", None)], key))
        self.cameras.pop(0)
        form = await self.edit(key)
        picker = form["data_schema"].schema["members"]
        self.assertIn("Unavailable camera", str(picker.config["options"]))
        result = await self.flow.async_step_group({"name":"Retry","members":self.keys[:2]})
        self.assertEqual(result["errors"], {"members": "invalid_members"})
        await self.save("Replacement", self.keys[1:3], key=key)
        self.assertEqual(self.resolve()[0][0][2], ("camera.test_2", "camera.test_3"))

    async def test_revalidates_hidden_at_submit(self):
        form = await self.edit()
        data = form["data_schema"]({"name":"Pair", "members": self.keys[:2]})
        self.cameras[1].registry_entry.hidden = True
        result = await self.flow.async_step_group(data)
        self.assertEqual(result["errors"], {"members": "invalid_members"})

    async def test_conflicting_options_abort(self):
        await self.edit()
        self.entry.options["max_live_cameras"] = 7
        result = await self.flow.async_step_group({"name":"Pair", "members": self.keys[:2]})
        self.assertEqual(result["reason"], "options_changed")

    async def test_bad_stored_group_cannot_inject_link_or_change_members(self):
        await self.save()
        record = self.entry.options["camera_groups"][0]
        record["members"] = self.keys[:1] * 2
        self.assertIsNone(self.resolve()[0][0][2])
        record["id"] = "../home"
        self.assertEqual(self.resolve(), ([],None))
        blocked = await self.flow.async_step_init({"manage_groups":True})
        self.assertEqual(blocked["reason"], "invalid_groups")

    async def test_ambiguous_camera_rejected(self):
        await self.save()
        self.cameras.append(camera(1))
        self.assertIsNone(self.resolve()[0][0][2])

    async def test_invalid_stored_types_fail_closed(self):
        for malformed in (42, True, "bad", [None], {}, [{"name": "Test"}]):
            self.entry.options["camera_groups"] = malformed
            self.assertEqual(self.resolve(), ([], None))
            result = await self.flow.async_step_init({"manage_groups":True})
            self.assertEqual(result["reason"], "invalid_groups")
        self.entry.options.pop("camera_groups")
        key = await self.save()
        self.entry.options["camera_groups"][0]["members"] = [{"bad": "data"}]
        self.assertIsNone(self.resolve()[0][0][2])
        self.assertEqual((await self.edit(key))["reason"], "invalid_groups")
        result = await self.flow.async_step_groups({"group": key, "delete_group": True})
        self.assertEqual(result["data"], self.original)

    async def test_missing_member_is_mandatory_to_replace(self):
        key = await self.save("Trio", self.keys[:3], False)
        self.cameras.pop(2)
        form = await self.edit(key)
        suggested = {k.schema: k.description["suggested_value"] for k in form["data_schema"].schema}
        self.assertEqual(suggested["members"], self.keys[:3])
        data = form["data_schema"](suggested)
        data["name"] = "Renamed trio"
        result = await self.flow.async_step_group(data)
        self.assertEqual(result["errors"], {"members": "invalid_members"})

    async def test_another_pair_becomes_preferred(self):
        first = await self.save()
        second = await self.save("Another", self.keys[2:4])
        self.assertEqual(self.resolve()[1], second)
        await self.begin()
        removed = await self.flow.async_step_groups({"group": first, "delete_group": True})
        self.assertEqual(removed["data"]["preferred_group"], second)

    async def test_cannot_set_a_group_with_fewer_than_two_visible_cameras(self):
        self.cameras[:] = self.cameras[:1]
        self.assertEqual((await self.edit())["reason"], "too_few_cameras")

    async def test_settings_and_group_are_saved_together(self):
        await self.begin(max_live_cameras=7)
        await self.flow.async_step_groups({"group": "new"})
        result = await self.flow.async_step_group({"name": "Test", "members": self.keys[:3]})
        self.assertEqual(result["data"]["max_live_cameras"], 7)
        self.assertTrue(result["data"]["white_webrtc"])
        self.assertTrue(result["data"]["show_dashboard"])
        self.assertEqual(result["data"]["camera_groups"][0]["name"], "Test")
