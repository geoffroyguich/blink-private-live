"""Offline regression tests for manual group retries and the new live subviews."""
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

try:
    import homeassistant
except ImportError:
    homeassistant = None


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for child in obj.values():
            yield from walk(child)
    if isinstance(obj, (tuple, list)):
        for child in obj:
            yield from walk(child)


def players(obj, state="clear"):
    if isinstance(obj, (list, tuple)):
        return [e for child in obj for e in players(child, state)]
    if not isinstance(obj, dict):
        return []
    if obj.get("type") == "conditional":
        for check in obj["conditions"]:
            if check.get("attribute") == "multiview_retry" and check["state"] != state:
                return []
    if obj.get("camera_view") == "live":
        return [obj["entity"]]
    return [e for val in obj.values() for e in players(val, state)]


@unittest.skipIf(homeassistant is None, "Needs Home Assistant")
class RetryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_retry_test")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}):
            cls.rt = import_module(pkg.__name__ + ".retry")
            cls.ui = import_module(pkg.__name__ + ".dashboard")

    async def asyncSetUp(self):
        self.clock = Mock(return_value=50.0)
        self.enterContext(patch.object(self.rt, "monotonic", self.clock))
        self.cam, self.other = [self.make(i) for i in (1, 2)]
        self.ctx = NS(dashboard=object(), photos=NS(closed=False),
                      dashboard_cameras=[self.cam, self.other], session_lock=NS(locked=lambda: False))
        hass = NS(data={self.rt.DOMAIN: {"one": self.ctx}})
        with patch.object(self.rt.service, "async_register_admin_service") as register:
            self.rt.register_retry(hass)
            owner, dom, name, self.handler, self.schema = register.call_args.args
            self.assertIs(owner, hass)
            self.assertEqual((dom, name), ("blink_private_live","retry_live_view"))
        self.payload = {"camera": self.cam.entity_id, "tile": self.cam.retry_gate.reference}

    def make(self, i):
        gate = self.rt.RetryGate(Mock())
        self.addCleanup(gate.close)
        return NS(entity_id=f"camera.unit_{i}", retry_gate=gate, supported_features=2,
                  direct_white=False, registry_entry=NS(disabled=False, hidden=False),
                  _current_camera=lambda: NS(status="online"),
                  _relay=NS(busy=False, would_refuse=Mock(return_value=None)))

    def ready(self):
        gate = self.cam.retry_gate
        gate.failed()
        self.clock.return_value += self.rt.RETRY_REST_SECONDS
        gate._handle.cancel()
        gate._ready()
        self.assertEqual(gate.state, "ready")
        self.cam.retry_gate._notify.reset_mock()

    async def press(self, payload=None, user="admin"):
        data = self.schema(payload or self.payload)
        await self.handler(NS(context=NS(user_id=user), data=data))

    async def test_no_tap_no_reset_even_after_a_long_wait(self):
        self.ready()
        self.clock.return_value += 300.0
        self.cam.retry_gate._ready()
        self.assertEqual(self.cam.retry_gate.state, "ready")
        self.cam.retry_gate._notify.assert_not_called()
        self.cam._relay.would_refuse.assert_not_called()

    async def test_timer_uses_longest_rest_and_cancels_previous_callback(self):
        gate = self.cam.retry_gate
        gate.failed()
        first = gate._handle
        gate.failed(350)
        self.assertTrue(first.cancelled())
        gate._handle.cancel()
        self.clock.return_value = 349
        gate._ready()
        self.assertEqual(gate.state, "resting")
        gate._notify.assert_not_called()
        with self.assertRaises(self.rt.HomeAssistantError):
            await self.press()
        gate._handle.cancel()
        self.clock.return_value = 350
        gate._ready()
        gate._notify.assert_called_once()
        await self.press()
        self.assertEqual(gate.state, "alternate")

    async def test_close_cancels_timer_and_blocks_late_callbacks(self):
        gate = self.cam.retry_gate
        gate.failed()
        timer = gate._handle
        gate.close()
        self.assertTrue(timer.cancelled())
        self.clock.return_value = 200
        gate._ready()
        gate.failed()
        gate._notify.assert_not_called()
        with self.assertRaises(self.rt.HomeAssistantError):
            await self.press()

    async def test_retry_only_this_tile_and_reject_duplicate(self):
        self.ready()
        await self.press()
        self.cam.retry_gate._notify.assert_called_once()
        self.other.retry_gate._notify.assert_not_called()
        self.other._relay.would_refuse.assert_not_called()
        self.assertEqual(self.cam.retry_gate.state, "alternate")
        with self.assertRaises(self.rt.HomeAssistantError):
            await self.press()

    async def test_reject_mismatched_tile_missing_camera_hidden_disabled_and_no_user(self):
        self.ready()
        for data in [dict(self.payload, camera="camera.expired"),
                     dict(self.payload, tile=self.other.retry_gate.reference)]:
            with self.assertRaises(self.rt.HomeAssistantError):
                await self.press(data)
        with self.assertRaises(self.rt.HomeAssistantError):
            await self.press(user=None)
        for obj, attr, value in ((self.cam.registry_entry, "hidden", True),
                                 (self.cam.registry_entry, "disabled", True),
                                 (self.ctx, "dashboard", None),
                                 (self.ctx.photos, "closed", True),
                                 (self.cam, "_current_camera", lambda: NS(status="offline")),
                                 (self.cam, "_current_camera", lambda: None),
                                 (self.cam, "supported_features", 0)):
            with self.subTest(attr=attr), patch.object(obj, attr, value):
                with self.assertRaises(self.rt.HomeAssistantError):
                    await self.press()
        self.cam.retry_gate._notify.assert_not_called()

    async def test_invalid_action_arguments(self):
        for data in [dict(self.payload, tile=""), dict(self.payload, more=True),
                     dict(self.payload, tile="f"*32+"\n"), {"camera": "camera.unit_1"}]:
            with self.assertRaises(self.rt.vol.Invalid):
                await self.press(data)

    async def test_busy_limited_and_full_never_release(self):
        self.ready()
        for obj, attr, value in ((self.cam._relay, "busy", True),
                                 (self.cam._relay, "would_refuse", lambda: "daily allowance used"),
                                 (self.ctx.session_lock, "locked", lambda: True)):
            with patch.object(obj, attr, value), self.assertRaises(self.rt.HomeAssistantError):
                await self.press()
        self.assertEqual(self.cam.retry_gate.state, "ready")
        self.cam.retry_gate._notify.assert_not_called()

    async def test_direct_white_admission(self):
        self.ready()
        self.cam.direct_white = True
        self.cam._relay = NS(disabled=False, call=None, until=0.0, seconds=lambda: 0)
        for key, value in (("disabled", True), ("call", object()), ("until", 600),
                           ("seconds", lambda: self.rt.DAILY_LIVE_SECONDS)):
            with patch.object(self.cam._relay, key, value), self.assertRaises(self.rt.HomeAssistantError):
                await self.press()
        self.cam.retry_gate._notify.assert_not_called()
        await self.press()
        self.cam.retry_gate._notify.assert_called_once()

    async def test_hls_hint_is_targeted_and_expires_without_a_viewer(self):
        self.ready()
        self.assertFalse(self.cam.retry_gate.prefer_hls)
        await self.press()
        self.assertTrue(self.cam.retry_gate.prefer_hls)
        self.assertFalse(self.other.retry_gate.prefer_hls)
        self.clock.return_value += self.rt.START_SECONDS
        self.assertFalse(self.cam.retry_gate.prefer_hls)

    async def test_hls_hint_resets_on_session_end_and_never_applies_to_white(self):
        self.ready()
        await self.press()
        gate = self.cam.retry_gate
        self.assertTrue(gate.prefer_hls)
        gate.ended()
        self.assertFalse(gate.prefer_hls)
        self.ready()
        gate.retry(direct=True)
        self.assertFalse(gate.prefer_hls)

    async def test_retry_uses_a_fresh_player_then_reuses_only_the_hls_branch(self):
        gate = self.cam.retry_gate
        gate.started()
        self.ready()
        await self.press()
        self.assertEqual(gate.state, "alternate")
        gate.started()
        self.clock.return_value += 25
        self.ready()
        await self.press()
        self.assertEqual(gate.state, "alternate")
        gate.ended()
        self.assertEqual(gate.state, "alternate")
        gate.started()
        self.ready()
        await self.press()
        self.assertEqual(gate.state, "clear")
        self.assertTrue(gate.prefer_hls)

    def views(self, count, limit, members):
        items = [f"camera.unit_{i}" for i in range(count)]
        tiles = {item: f"{i:032x}" for i, item in enumerate(items)}
        key = "e" * 32
        saved = [(key, "Doors", members), ("c"*32, "Outside", tuple(reversed(items)))]
        info = self.ui.build_dashboard(items,limit,tiles=tiles,saved=saved,preferred=key)
        views = {v["path"]:v for v in info["views"]}
        self.assertEqual(len(views),len(info["views"]))
        return views, tiles, "saved-"+key

    def test_group_order_retry_bindings_and_no_players_on_tabs(self):
        for count in (5, 7, 10):
            pair = ["camera.unit_4","camera.unit_1"]
            views, tiles, path = self.views(count,count,pair)
            self.assertNotIn("pair",views)
            self.assertEqual(players(views[path]), pair)
            self.assertEqual(players(views["saved-"+"c"*32]), list(reversed(tiles)))
            for tab in ("home","live","status","security"):
                self.assertFalse(players(views[tab]))
                self.assertNotIn("retry_live_view", str(views[tab]))
            for label in ("Doors", "Outside", "Watch two", "Watch all", "My groups", "saved-"):
                self.assertNotIn(label, str(views["home"]))
            buttons = {c.get("name"): c["tap_action"] for c in walk(views["live"])
                       if c.get("type") == "button"}
            self.assertEqual(buttons["Watch two"], buttons["Doors"])
            self.assertTrue(buttons["Doors"]["navigation_path"].endswith("/"+path))
            self.assertEqual(views[path]["back_path"], "/blink-multiview/live")
            self.assertNotIn("Tap a lock", str(views["live"]))
            for v in views.values():
                self.assertEqual(players(v), players(v, "alternate"))
                for phase in ("ready","resting","unsupported"):
                    self.assertEqual(players(v, phase), [])
                calls = [c["data"] for c in walk(v) if c.get("perform_action") ==
                         "blink_private_live.retry_live_view"]
                self.assertEqual(calls, [{"camera": e,"tile":tiles[e]} for e in players(v)])
                for c in calls:
                    self.schema(c)

    def test_no_partial_launch_for_missing_duplicate_or_oversized_pair(self):
        for members in (None, ("camera.unit_0","camera.unit_0"),
                        ("camera.unit_1","camera.unit_55"), ("camera.unit_1",),
                        ("camera.unit_1","camera.unit_2","camera.unit_3")):
            views, tiles, path = self.views(5,5,members)
            self.assertNotIn("pair",views)
            self.assertFalse(players(views[path]))
            self.assertIn("locked-"+path, str(views["live"]))
            self.assertNotIn(path, str(views["home"]))
            self.assertIn("Tap a lock", str(views["live"]))
            self.assertIn("Group unavailable", str(views["locked-"+path]))
            self.assertEqual(players(views["all"]), list(tiles))

    def test_locked_group_has_neither_players_nor_retry(self):
        views, _, path = self.views(10,1,["camera.unit_3","camera.unit_2"])
        self.assertIn("locked-"+path, str(views["live"]))
        self.assertNotIn(path, str(views["home"]))
        self.assertFalse(players(list(views.values())))
        self.assertNotIn("retry_live_view", str(views))
