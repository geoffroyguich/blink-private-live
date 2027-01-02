"""Manual snapshot, selection, lifecycle and dashboard separation tests."""
import asyncio
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch, AsyncMock, Mock, call

class Entity:
    def __init__(self, name, m):
        self._serial, self._source_id = name, "entry"
        self.entity_id = "camera.private_" + name
        self.registry_entry = NS(disabled=False, hidden=False)
        self._relay = NS(busy=False)
        self.camera = NS(image_from_cache=b"old", status="online")
        self._photo = m.Photo()
        self.async_write_ha_state = Mock()

    def _current_camera(self):
        return self.camera

    @property
    def available(self):
        return self.camera is not None

class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    NOW = 1700000100

    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_testing_snapshots")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}):
            cls.m = import_module(pkg.__name__ + ".snapshots")
            cls.ui = import_module(pkg.__name__ + ".dashboard")

    def setUp(self):
        m = self.m
        self.a, self.b = Entity("a", m), Entity("b", m)
        self.sender = AsyncMock()
        self.ctx = NS(dashboard_cameras={self.a, self.b})
        self.hass = NS(services=NS(async_call=self.sender),
            data={m.DOMAIN: {"private": self.ctx}}, states=NS(get=Mock(return_value=NS(state="idle",attributes={}))),
            config=NS(units=NS(temperature_unit="°C")))
        self.a.hass = self.b.hass = self.hass
        self.entry = NS(async_create_background_task=lambda hass,coro,*args,**kw: asyncio.create_task(coro))
        self.ctx.photos = self.q = m.PhotoQueue(self.hass,self.entry,self.ctx)
        self.addCleanup(self.q.close)
        self.reg = Mock()
        self.reg.async_get.return_value = NS(config_entry_id="entry",disabled=False,platform="blink")
        self.reg.async_get_entity_id.side_effect = lambda d,p,k: "camera.renamed_" + k.split("-")[0]
        self.enterContext(patch.object(m.er, "async_get", return_value=self.reg))
        self.enterContext(patch.object(m, "SPACING", 0))
        self.wall = self.enterContext(patch.object(m, "time", return_value=self.NOW + .25))
        reg = self.enterContext(patch.object(m.service,"async_register_admin_service"))
        m.register(self.hass)
        self.route, self.schema = reg.call_args.args[3:5]
        self.user = object()

    async def request(self,*names):
        await self.route(NS(data=self.schema({"entity_id":list(names)}),context=self.user))

    def expected(self, name):
        return call("blink","trigger_camera",{"entity_id":"camera.renamed_"+name},blocking=True,context=self.user)

    def stamp(self, offset):
        return f"https://example.invalid/thumb?ts={self.NOW + offset}&token=secret"

    def freshness(self, entity):
        attrs = self.m.metadata(entity)
        self.assertNotIn("secret", str(attrs))
        self.assertNotIn("example.invalid", str(attrs))
        self.assertNotIn("previous", attrs)
        return attrs["snapshot_freshness"]

    async def test_single_renamed_context_and_repeat(self):
        await self.request(self.a.entity_id,self.a.entity_id)
        await self.q.worker
        await self.request(self.a.entity_id)
        await self.q.worker
        self.assertEqual(self.sender.await_args_list,[self.expected("a")])
        self.reg.async_get_entity_id.assert_called_once_with("camera","blink","a-camera")
        self.assertEqual(self.a._photo.status,"Waiting for photo")
        self.assertIsNone(self.freshness(self.a))

    async def test_reject_mixed_or_hidden_without_partial_dispatch(self):
        for name in ["camera.foreign",self.b.entity_id]:
            self.b.registry_entry.hidden=True
            with self.assertRaises(self.m.HomeAssistantError):
                await self.request(self.a.entity_id,name)
        self.assertFalse(self.q.jobs)
        self.assertIsNone(self.q.worker)
        self.sender.assert_not_called()

    async def test_no_duplicate_after_first_cooldown_during_batch(self):
        async def handoff(*args,**kw):
            if args[2]["entity_id"]=="camera.renamed_b":
                self.a._photo.next_allowed=0
                await self.request(self.a.entity_id,self.b.entity_id)
        self.sender.side_effect=handoff
        await self.request(self.a.entity_id,self.b.entity_id)
        await self.q.worker
        self.assertEqual(self.sender.await_args_list,[self.expected("a"),self.expected("b")])
        self.assertFalse(self.q.pending)

    async def test_live_at_click_and_before_dispatch(self):
        self.a._relay = NS(call=object())
        await self.request(self.a.entity_id,self.b.entity_id)
        self.b._relay.busy=True
        await self.q.worker
        self.sender.assert_not_called()
        self.assertEqual([e._photo.status for e in (self.a,self.b)], ["Skipped live view"]*2)

    async def test_mismatched_source_ignored(self):
        self.reg.async_get.return_value.config_entry_id="other"
        await self.request(self.a.entity_id)
        await self.q.worker
        self.sender.assert_not_called()
        self.assertEqual(self.a._photo.status,"Skipped unavailable")

    async def test_offline_missing_and_hidden_at_dispatch(self):
        self.a.camera.status="offline"
        self.b.camera=None
        await self.request(self.a.entity_id,self.b.entity_id)
        await self.q.worker
        self.assertEqual([e._photo.status for e in (self.a,self.b)],["Skipped unavailable"]*2)
        self.a.camera.status="online"
        await self.request(self.a.entity_id)
        self.a.registry_entry.hidden=True
        await self.q.worker
        self.sender.assert_not_called()
        self.assertEqual(self.a._photo.status,"Skipped")

    async def test_expired_queue_does_not_wake(self):
        with patch.object(self.m,"MAX_QUEUE_AGE",-1):
            await self.request(self.a.entity_id)
            await self.q.worker
        self.sender.assert_not_called()
        self.assertEqual(self.a._photo.status,"Skipped")

    async def test_timeout_and_error_sanitized_no_retry(self):
        self.sender.side_effect=[TimeoutError(),RuntimeError("secret")]
        await self.request(self.a.entity_id,self.b.entity_id)
        await self.q.worker
        self.assertEqual(self.a._photo.status,"Update unconfirmed")
        self.assertEqual(self.b._photo.status,"Request failed")
        self.assertEqual(self.freshness(self.a), "unconfirmed")
        self.assertIsNone(self.freshness(self.b))
        self.assertNotIn("secret",str(self.m.metadata(self.b)))
        self.assertEqual(self.sender.await_count,2)

    async def test_confirmation_requires_changed_bytes(self):
        await self.request(self.a.entity_id)
        await self.q.worker
        photo=self.a._photo
        self.a.camera.thumbnail="https://example.invalid/?ts=1700000000"
        self.q.observe(None)
        self.assertEqual(photo.status,"Waiting for photo")
        self.a.camera.image_from_cache=b"updated"
        self.q.observe(None)
        self.assertEqual(photo.status,"Image changed")
        self.assertEqual(self.freshness(self.a), "image_only")
        # Keep comparing while the timestamp lags, then clear all evidence.
        with patch.object(self.m, "monotonic", return_value=photo.expires):
            self.q.observe(None)
        self.assertEqual(photo.status,"")
        self.assertIsNone(photo.previous)
        self.assertIsNone(self.freshness(self.a))
        self.assertEqual(self.sender.await_count,1)

    async def test_bytes_then_time_strictly_after_dispatch(self):
        self.a.camera.thumbnail = self.stamp(-600)
        await self.request(self.a.entity_id)
        await self.q.worker
        self.wall.return_value = self.NOW + 10
        self.a.camera.image_from_cache = b"new"
        for offset in (-600, -30, 0):
            self.a.camera.thumbnail = self.stamp(offset)
            self.q.observe(None)
            self.assertEqual(self.freshness(self.a), "image_only")
        self.a.camera.thumbnail = self.stamp(1)
        self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "newer_photo")
        self.assertIsNone(self.a._photo.previous)
        self.sender.assert_awaited_once()

    async def test_time_first_needs_bytes_before_reporting_newer_photo(self):
        await self.request(self.a.entity_id)
        await self.q.worker
        self.wall.return_value = self.NOW + 20
        self.a.camera.thumbnail = self.stamp(10)
        self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "time_only")
        with patch.object(self.m, "monotonic", return_value=self.a._photo.deadline + 1):
            self.q.observe(None)
            self.assertEqual(self.freshness(self.a), "time_only")
            self.a.camera.image_from_cache = b"new"
            self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "newer_photo")
        self.sender.assert_awaited_once()

    async def test_no_change_claim_from_cold_or_empty_baseline(self):
        self.a.camera.image_from_cache = None
        self.b.camera.image_from_cache = b""
        await self.request(self.a.entity_id, self.b.entity_id)
        await self.q.worker
        self.wall.return_value = self.NOW + 20
        self.a.camera.image_from_cache = self.b.camera.image_from_cache = b"newly loaded"
        self.b.camera.thumbnail = self.stamp(10)
        self.q.observe(None)
        self.assertIsNone(self.freshness(self.a))
        self.assertEqual(self.freshness(self.b), "time_only")
        with patch.object(self.m, "monotonic", return_value=self.b._photo.deadline + 1):
            self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "unconfirmed")
        self.assertEqual(self.freshness(self.b), "time_only")
        self.assertEqual(self.sender.await_count, 2)

    async def test_bad_or_future_timestamp_never_promoted_by_clock_alone(self):
        self.a.camera.thumbnail = self.stamp(10)
        await self.request(self.a.entity_id)
        await self.q.worker
        self.a.camera.image_from_cache = b"new"
        for value in (None, "malformed", self.stamp(2) + "&ts=1700000102", self.stamp(15)):
            self.a.camera.thumbnail = value
            self.q.observe(None)
            self.assertEqual(self.freshness(self.a), "image_only")
        self.wall.return_value = self.NOW + 30
        for offset in (10, 15):
            self.a.camera.thumbnail = self.stamp(offset)
            self.q.observe(None)
            self.assertEqual(self.freshness(self.a), "image_only")
        self.a.camera.thumbnail = self.stamp(25)
        self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "newer_photo")
        self.assertFalse(self.a._photo.ignored_stamps)
        self.sender.assert_awaited_once()

    async def test_changed_then_reverted_image_is_not_paired_with_later_time(self):
        await self.request(self.a.entity_id)
        await self.q.worker
        self.a.camera.image_from_cache = b"changed"
        self.q.observe(None)
        self.wall.return_value = self.NOW + 30
        self.a.camera.thumbnail = self.stamp(25)
        for value in (b"old", None, b""):
            self.a.camera.image_from_cache = value
            self.q.observe(None)
            self.assertEqual(self.freshness(self.a), "image_only")
        self.sender.assert_awaited_once()

    async def test_dispatch_times_are_individual_but_expiry_is_shared(self):
        async def handoff(*args, **kwargs):
            if args[2]["entity_id"] == "camera.renamed_a":
                self.wall.return_value = self.NOW + 20
        self.sender.side_effect = handoff
        await self.request(self.a.entity_id, self.b.entity_id)
        await self.q.worker
        self.assertEqual(self.a._photo.expires, self.b._photo.expires)
        self.a.camera.image_from_cache = self.b.camera.image_from_cache = b"changed"
        self.a.camera.thumbnail = self.b.camera.thumbnail = self.stamp(10)
        self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "newer_photo")
        self.assertEqual(self.freshness(self.b), "image_only")
        with patch.object(self.m, "monotonic", return_value=self.a._photo.expires - 1):
            self.q.observe(None)
        self.assertEqual(self.freshness(self.a), "newer_photo")
        self.assertEqual(self.freshness(self.b), "image_only")
        with patch.object(self.m, "monotonic", return_value=self.a._photo.expires):
            self.q.observe(None)
        for entity in (self.a, self.b):
            self.assertIsNone(self.freshness(entity))
            self.assertEqual(entity._photo.status, "")
        self.assertEqual(self.sender.await_count, 2)

    async def test_unconfirmed_can_recover_without_another_request(self):
        self.sender.side_effect = [None, TimeoutError()]
        await self.request(self.a.entity_id, self.b.entity_id)
        await self.q.worker
        with patch.object(self.m, "monotonic", return_value=self.a._photo.deadline + 60):
            self.q.observe(None)
            for entity in (self.a, self.b):
                self.assertEqual(self.freshness(entity), "unconfirmed")
                entity.camera.thumbnail = self.stamp(15)
                entity.camera.image_from_cache = b"new"
            self.wall.return_value = self.NOW + 450
            self.q.observe(None)
        for entity in (self.a, self.b):
            self.assertEqual(self.freshness(entity), "newer_photo")
        self.assertEqual(self.sender.await_count, 2)

    async def test_expired_cache_evidence_does_not_resurrect_result(self):
        await self.request(self.a.entity_id)
        await self.q.worker
        self.wall.return_value = self.NOW + 901
        self.a.camera.image_from_cache = b"too late"
        self.a.camera.thumbnail = self.stamp(5)
        with patch.object(self.m, "monotonic", return_value=self.a._photo.expires + 1):
            self.q.observe(None)
            self.q.observe(None)
        self.assertIsNone(self.freshness(self.a))
        self.assertEqual(self.a._photo.status, "")
        self.sender.assert_awaited_once()

    async def test_double_tap_keeps_evidence_but_new_manual_skip_clears_it(self):
        await self.request(self.a.entity_id)
        await self.q.worker
        self.a.camera.image_from_cache = b"new"
        self.q.observe(None)
        self.a._relay.busy = True
        await self.request(self.a.entity_id)
        self.assertEqual(self.freshness(self.a), "image_only")
        with patch.object(self.m, "monotonic", return_value=self.a._photo.next_allowed + 1):
            await self.request(self.a.entity_id)
        self.assertEqual(self.a._photo.status, "Skipped live view")
        self.assertIsNone(self.freshness(self.a))
        self.sender.assert_awaited_once()

    async def test_absent_image_and_late_receipt(self):
        await self.request(self.a.entity_id)
        await self.q.worker
        self.a.camera.image_from_cache=None
        with patch.object(self.m,"monotonic",return_value=self.a._photo.deadline+1):
            self.q.observe(None)
        self.assertEqual(self.a._photo.status,"Update unconfirmed")
        self.sender.assert_awaited_once()

    async def test_cancel_on_unload(self):
        started=asyncio.Event()
        async def busy(*args,**kw):
            started.set()
            await asyncio.Event().wait()
        self.sender.side_effect=busy
        await self.request(self.a.entity_id,self.b.entity_id)
        await asyncio.wait_for(started.wait(),1)
        self.q.close()
        with self.assertRaises(asyncio.CancelledError):
            await self.q.worker
        self.assertFalse(self.q.jobs or self.q.pending)
        self.sender.assert_awaited_once()

    async def test_caches_no_rewrite_when_unchanged(self):
        self.ctx.dashboard_cameras={self.a}
        self.hass.states.get.return_value=NS(state="idle",attributes=self.m.metadata(self.a))
        self.q.observe(None)
        self.a.async_write_ha_state.assert_not_called()
        self.a.camera=None
        self.q.observe(None)
        self.a.async_write_ha_state.assert_called_once()
        self.sender.assert_not_called()

    def test_four_tabs_and_manual_targets(self):
        def taps(tree):
            if isinstance(tree,dict):
                if "perform_action" in tree:
                    yield tree
                for child in tree.values():
                    yield from taps(child)
            if isinstance(tree,list):
                for child in tree:
                    yield from taps(child)
        ids=[self.a.entity_id,self.b.entity_id]
        layout=self.ui.build_dashboard(ids,1)
        home, live, status, security = layout["views"][:4]
        self.assertEqual([tab["path"] for tab in (home, live, status, security)],
                         ["home", "live", "status", "security"])
        common=home["cards"][0]["cards"][:-2]
        self.assertEqual(common[0]["name"], "Refresh all thumbnails")
        self.assertIn("2 cameras", common[0]["tap_action"]["confirmation"]["text"])
        for branch in home["cards"][0]["cards"][-2:]:
            actions=list(taps(common+[branch]))
            self.assertEqual([a["target"]["entity_id"] for a in actions],[ids,ids[:1],ids[1:]])
            self.assertIn("confirmation",actions[0])
        self.assertEqual(list(taps(layout["views"][1:])),[])
        self.assertEqual(list(taps(status)),[])
        self.assertIn("camera_view",str(status))
        self.assertNotIn("'camera_view': 'live'", str(status))
        for key in ("blink_battery","blink_wifi_dbm","blink_temperature","blink_connectivity","snapshot_time"):
            self.assertIn(key,str(status))
            if key == "blink_connectivity":
                self.assertIn(key, str(home))
                self.assertIn(key, str(live))
                continue
            if key == "snapshot_time":
                self.assertIn(key, str(home))
            else:
                self.assertNotIn(key, str(home))
            self.assertNotIn(key,str(live))
