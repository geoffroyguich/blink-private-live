"""Render both dashboard indicators with Home Assistant's real template engine."""

from importlib import import_module
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template


class IndicatorTests(unittest.IsolatedAsyncioTestCase):
    camera = "camera.front"
    system = "alarm_control_panel.home"
    switch = "switch.front"
    motion = "binary_sensor.front"

    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_indicators_test")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}):
            cls.ui = import_module(pkg.__name__ + ".dashboard")

    async def asyncSetUp(self):
        self.hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        self.addCleanup(self.hass.import_executor.shutdown)
        self.set_state = self.hass.states.async_set
        self.report("Online")
        self.set_state(self.system, "armed_away")
        self.set_state(self.switch, "on")
        self.set_state(self.motion, "off")
        self.binding = self.ui.Bindings(self.system, self.switch, self.motion)
        self.monitor = self.indicator(self.camera, self.binding)
        card = self.ui._status_card(self.camera, "Front")
        self.status = Template(card["cards"][0]["cards"][0]["cards"][1]["content"], self.hass)

    def report(self, connectivity, state="idle"):
        self.set_state(self.camera, state, {"blink_connectivity": connectivity})

    def indicator(self, entity, binding):
        block = self.ui._security_camera(entity, "Camera", binding, "Home")
        card = block["cards"][1]["cards"][0]["cards"][1]
        self.assertEqual(set(card), {"type", "text_only", "content"})
        self.assertEqual(card["type"], "markdown")
        return Template(card["content"], self.hass)

    def check(self, template, color, label):
        result = template.async_render(parse_result=False)
        self.assertEqual(result.count("<ha-alert"), 1)
        self.assertIn(f'<ha-alert alert-type="{color}"><b>{label}</b></ha-alert>', result)
        return result

    async def test_last_report_and_snapshot_age(self):
        result = self.check(self.status, "success", "Online")
        self.assertIn("Last report", result)
        self.assertIn("Snapshot age", result)
        self.assertIn("Unknown", result)
        self.report("Offline")
        self.check(self.status, "error", "Offline")

    async def test_offline_wins_over_every_security_combination(self):
        self.report("Offline")
        for system in ("armed_away", "disarmed", "unavailable"):
            for switch in ("on", "off", "unknown"):
                self.set_state(self.system, system)
                self.set_state(self.switch, switch)
                self.check(self.monitor, "error", "Offline")
        self.check(self.indicator(self.camera, self.ui.Bindings()), "error", "Offline")

    async def test_source_loss_hides_stale_online(self):
        self.report("Online", state="unavailable")
        self.check(self.status, "warning", "No data")
        self.check(self.monitor, "warning", "Unknown")
        self.hass.states.async_remove(self.camera)
        self.check(self.status, "warning", "Unknown")
        self.check(self.monitor, "warning", "Unknown")

    async def test_unknown_never_echoes_report_or_implies_monitoring(self):
        for value in (None, "Unknown", True, "private detail"):
            self.report(value)
            for template in (self.status, self.monitor):
                result = self.check(template, "warning", "Unknown")
                self.assertNotIn("private detail", result)
                self.assertNotIn("Monitoring", result)

    async def test_monitoring_depends_on_settings_not_motion_events(self):
        for motion in ("off", "on", "unavailable"):
            self.set_state(self.motion, motion)
            self.check(self.monitor, "success", "Monitoring")
        self.set_state(self.switch, "off")
        self.check(self.monitor, "warning", "Detection disabled")

    async def test_disarmed_system_blocks_both_switch_positions(self):
        self.set_state(self.system, "disarmed")
        for switch in ("off", "on"):
            self.set_state(self.switch, switch)
            self.check(self.monitor, "info", "Disarmed")

    async def test_shared_system_independent_detection_and_connectivity(self):
        self.set_state("camera.back", "idle", {"blink_connectivity": "Online"})
        self.set_state("switch.back", "off")
        back = self.indicator("camera.back", self.ui.Bindings(self.system, "switch.back"))
        self.check(self.monitor, "success", "Monitoring")
        self.check(back, "warning", "Detection disabled")
        self.report("Offline")
        self.set_state(self.system, "disarmed")
        self.check(self.monitor, "error", "Offline")
        self.check(back, "info", "Disarmed")

    async def test_unmatched_or_transitional_controls_fail_closed(self):
        for binding in (self.ui.Bindings(), self.ui.Bindings(self.system),
                        self.ui.Bindings(switch=self.switch)):
            self.check(self.indicator(self.camera, binding), "warning", "Unknown")
        for state in ("unknown", "unavailable", "arming", "triggered", "armed_home"):
            self.set_state(self.system, state)
            self.check(self.monitor, "warning", "Unknown")
        self.set_state(self.system, "armed_away")
        self.set_state(self.switch, "unavailable")
        self.check(self.monitor, "warning", "Unknown")

    async def test_monitoring_tracks_only_bound_entities(self):
        info = self.monitor.async_render_to_info()
        self.assertEqual(info.entities, {self.camera, self.system, self.switch})
        self.assertFalse(info.all_states)
        self.assertFalse(info.has_time)

    def overview(self, cameras, bindings):
        rows = [(False, f"Room {i}", key) for i, key in enumerate(cameras)]
        view = self.ui._status_view(rows, bindings)
        card = view["sections"][0]["cards"][0]
        self.assertEqual(card["grid_options"]["columns"], "full")
        self.assertNotIn("action", card)
        self.assertNotIn("Room", card["content"])
        return Template(card["content"], self.hass)

    async def test_overview_reports_each_visible_camera_once(self):
        ids = [self.camera, "camera.back", "camera.porch", "camera.office", "camera.deck"]
        rows = [("Online", "OK"), ("Online", "Low"), ("Offline", "Low"),
                ("Unknown", None), ("Online", "OK")]
        for entity, (state, battery) in zip(ids, rows, strict=True):
            self.set_state(entity, "idle", {"blink_connectivity": state, "blink_battery": battery})
        self.set_state("switch.back", "off")
        controls = {self.camera: self.binding,
                    "camera.back": self.ui.Bindings(self.system, "switch.back"),
                    "camera.porch": self.binding}
        summary = self.overview(ids, controls)
        value = summary.async_render(parse_result=False)
        for label in ("5 cameras", "3 online", "1 offline", "1 unknown", "1 monitoring",
                      "2 low battery", "1 battery unknown"):
            self.assertIn(label, value)
        self.set_state("switch.back", "on")
        self.assertIn("2 monitoring", summary.async_render(parse_result=False))
        self.set_state(self.system, "disarmed")
        self.assertIn("0 monitoring", summary.async_render(parse_result=False))

    async def test_overview_source_loss_never_reuses_stale_attributes(self):
        template = self.overview([self.camera], {self.camera: self.binding})
        for state in ("unknown", "unavailable", None):
            if state:
                self.set_state(self.camera, state, {"blink_connectivity": "Offline", "blink_battery": "Low"})
            else:
                self.hass.states.async_remove(self.camera)
            result = template.async_render(parse_result=False)
            for text in ("1 camera ·", "0 online", "0 offline", "1 unknown", "0 monitoring",
                         "0 low battery", "1 battery unknown"):
                self.assertIn(text, result)

    async def test_overview_monitors_only_complete_matching_controls(self):
        for binding in (self.ui.Bindings(), self.ui.Bindings(self.system), self.ui.Bindings(switch=self.switch)):
            template = self.overview([self.camera], {self.camera: binding})
            self.assertIn("0 monitoring", template.async_render(parse_result=False))
        template = self.overview([self.camera], {self.camera: self.binding})
        for alarm, switch in (("arming", "on"), ("armed_away", "unknown"), ("unavailable", "on")):
            self.set_state(self.system, alarm)
            self.set_state(self.switch, switch)
            self.assertIn("0 monitoring", template.async_render(parse_result=False))

    async def test_overview_reacts_to_cached_values_without_global_polling(self):
        self.set_state(self.camera, "idle", {"blink_connectivity": "Online", "blink_battery": "OK"})
        template = self.overview([self.camera], {self.camera: self.binding, "camera.hidden": self.binding})
        info = template.async_render_to_info()
        self.assertEqual(info.entities, {self.camera, self.system, self.switch})
        self.assertFalse(info.all_states)
        self.assertFalse(info.has_time)
        self.assertNotIn("unknown", template.async_render(parse_result=False))
        self.set_state(self.camera, "idle", {"blink_connectivity": "private text", "blink_battery": "secret"})
        result = template.async_render(parse_result=False)
        self.assertIn("1 unknown", result)
        self.assertIn("1 battery unknown", result)
        self.assertNotIn("private text", result)
        self.assertNotIn("secret", result)
