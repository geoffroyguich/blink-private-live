"""White relay approval using HA's OptionsFlow class, without booting HA."""

import hashlib
import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

try:
    from homeassistant import config_entries
except ImportError:
    config_entries = None

HOST = "media.test.example"


@unittest.skipIf(config_entries is None, "Home Assistant is not installed")
class WhiteRelayOptionsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        package = ModuleType("white_options_under_test")
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {package.__name__: package}), patch.dict(config_entries.HANDLERS):
            cls.module = importlib.import_module(package.__name__ + ".config_flow")

    def setUp(self):
        self.entry = SimpleNamespace(entry_id="lab", options={"unrelated": True})
        self.flow = self.module.PrivateLiveConfigFlow.async_get_options_flow(self.entry)
        self.flow.handler = self.entry.entry_id
        context = SimpleNamespace(server_memories=[
            {"pending_white_host": HOST}, {"pending_white_host": "user@invalid.test/path"},
        ])
        self.flow.hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_get_known_entry=lambda key: self.entry),
            data={self.module.DOMAIN: {self.entry.entry_id: context}},
        )

    async def test_pending_host_is_only_for_comparison(self):
        form = await self.flow.async_step_init()
        self.assertEqual(form["description_placeholders"]["pending"], HOST)
        self.assertNotIn("white_host", form["data_schema"]({}))
        result = await self.flow.async_step_init({"verified": True})
        self.assertEqual(result["data"], {"unrelated": True})

    async def test_direct_mode_opt_in_and_rollback(self):
        key = self.module.WHITE_WEBRTC
        form = await self.flow.async_step_init()
        self.assertIs(form["data_schema"]({})[key], False)
        result = await self.flow.async_step_init({key: True})
        self.assertEqual(result["data"], {"unrelated": True, key: True})
        self.entry.options = result["data"]
        form = await self.flow.async_step_init()
        self.assertTrue(form["data_schema"]({})[key])
        result = await self.flow.async_step_init({key: False})
        self.assertEqual(result["data"], {"unrelated": True})

    async def test_direct_mode_does_not_approve(self):
        key = self.module.WHITE_WEBRTC
        for values in ({"white_host": HOST}, {"verified": True}, {"white_host": HOST, "verified": True}):
            result = await self.flow.async_step_init({key: True, **values})
            self.assertEqual(result["errors"]["base"], "choose_route")

    async def test_rejected_submissions(self):
        for data in (
            {"white_host": HOST},
            {"white_host": HOST, "verified": True, "clear": True},
            *({"white_host": value, "verified": True} for value in (
                "192.0.2.1", "*.test.example", HOST + ":8560", "https://" + HOST, "user@" + HOST,
            )),
        ):
            with self.subTest(data=data):
                result = await self.flow.async_step_init(data)
                self.assertTrue(result["errors"])
                self.assertNotIn("white_host_hash", self.entry.options)

    async def test_digest_only_then_preserve_then_clear(self):
        approved = await self.flow.async_step_init({"white_host": HOST.upper(), "verified": True})
        expected = {"unrelated": True, "white_host_hash": hashlib.sha256(HOST.encode("ascii")).hexdigest()}
        self.assertEqual(approved["data"], expected)
        self.entry.options = approved["data"]
        preserved = await self.flow.async_step_init({"white_host": ""})
        self.assertEqual(preserved["data"], expected)
        removed = await self.flow.async_step_init({"clear": True})
        self.assertEqual(removed["data"], {"unrelated": True})

    async def test_camera_limit_is_opt_in_and_preserves_white(self):
        cap, direct = self.module.OPTION, self.module.WHITE_WEBRTC
        self.entry.options[direct] = True
        form = await self.flow.async_step_init()
        self.assertEqual(form["data_schema"]({})[cap], 1)
        fields = form["data_schema"]({cap: 5.0})
        result = await self.flow.async_step_init(fields)
        self.assertEqual(result["data"], {"unrelated": True, direct: True, cap: 5})
        self.assertIs(type(result["data"][cap]), int)
        self.entry.options = result["data"]
        form = await self.flow.async_step_init()
        self.assertEqual(form["data_schema"]({})[cap], 5)
        result = await self.flow.async_step_init({cap: 1})
        self.assertEqual(result["data"], {"unrelated": True, direct: True})

    async def test_saved_five_survives_upgrade_and_selector_round_trip_to_ten(self):
        cap, direct = self.module.OPTION, self.module.WHITE_WEBRTC
        saved = {"unrelated": True, direct: True, cap: 5}
        self.entry.options = saved.copy()
        form = await self.flow.async_step_init()
        self.assertEqual(form["data_schema"]({})[cap], 5)
        unchanged = await self.flow.async_step_init({direct: True})
        self.assertEqual(unchanged["data"], saved)
        for limit in (6, 7, 8, 9, 10, 5):
            with self.subTest(limit=limit):
                fields = form["data_schema"]({cap: float(limit)})
                result = await self.flow.async_step_init(fields)
                self.assertEqual(result["data"], {**saved, cap: limit})
                self.assertIs(type(result["data"][cap]), int)
                self.entry.options = result["data"]
                form = await self.flow.async_step_init()
                self.assertEqual(form["data_schema"]({})[cap], limit)

    async def test_camera_limit_invalid_submissions(self):
        cap = self.module.OPTION
        for value in [None, True, 0, 1.2, 9.5, 11, "5", {}, float("nan")]:
            result = await self.flow.async_step_init({cap: value})
            self.assertEqual(result["errors"][cap], "invalid_limit")
            self.assertEqual(self.module.configured_limit({cap: value}), 1)


if __name__ == "__main__":
    unittest.main()
