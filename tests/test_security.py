"""Offline security routing tests. No Blink account or live services."""

import asyncio
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import homeassistant  # Initialize Home Assistant's schema adapter before importing the integration.


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_testing_security")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}):
            cls.m = import_module(pkg.__name__ + ".security")

    def setUp(self):
        self.rows, self.index, self.states = {}, {}, {}
        self.api = NS(cameras={}, sync={})
        self.sync = NS(cameras={}, serial="secret_z")
        self.api.sync["hub"] = self.sync
        self.ctx = NS(photos=NS(closed=False), dashboard_cameras=[])
        self.sender = AsyncMock()
        self.user = NS(user_id="admin")
        self.hass = NS(
            services=NS(async_call=self.sender),
            data={self.m.DOMAIN: {"private": self.ctx}},
            states=self.states,
            config_entries=NS(async_get_entry=lambda key: NS(runtime_data=NS(api=self.api))),
        )
        registry = NS(
            async_get=self.rows.get,
            async_get_entity_id=lambda d,p,k: self.index.get((d,p,k)),
        )
        self.enterContext(patch.object(self.m.er, "async_get", return_value=registry))
        self.a = self.camera("a")
        self.b = self.camera("b")
        self.alarm = self.record("alarm_control_panel.system", self.sync.serial, "disarmed")
        reg = self.enterContext(patch.object(self.m.service, "async_register_admin_service"))
        self.m.register_security(self.hass)
        self.routes = {x.args[2]: x.args[3:] for x in reg.call_args_list}

    def record(self, key, unique, state, platform="blink", entry="official"):
        self.index[(key.split(".")[0], platform, unique)] = key
        self.rows[key] = NS(entity_id=key, unique_id=unique, config_entry_id=entry,
                            platform=platform, disabled=False, hidden=False)
        self.states[key] = NS(state=state)
        return key

    def camera(self, name):
        serial = "secret_" + name
        key = self.record("camera.custom_" + name, serial+"-private-live", "idle", self.m.DOMAIN, "private")
        self.record("camera.official_" + name, serial+"-camera", "idle")
        self.record("binary_sensor.detect_" + name, serial+"-motion_detected", "off")
        self.record("switch.control_" + name, serial+"-motion_enabled", "off")
        cam = NS(sync=self.sync, serial=serial)
        self.api.cameras[name] = self.sync.cameras[name] = cam
        entity = NS(_serial=serial, _source_id="official", _current_camera=lambda: cam,
                    entity_id=key, _private_entry=NS(entry_id="private"))
        self.ctx.dashboard_cameras.append(entity)
        return entity

    async def change(self, name, control, enabled=True, entity=None):
        handler, schema = self.routes[name]
        data = schema({"camera": (entity or self.a).entity_id, "control": control, "enabled": enabled})
        await handler(NS(context=self.user, service=name, data=data))

    async def reject(self, *args):
        with self.assertRaises(self.m.HomeAssistantError):
            await self.change(*args)
        self.sender.assert_not_awaited()

    def test_identity_and_system_membership_without_serial_output(self):
        a = self.m.bindings(self.hass, self.a)
        b = self.m.bindings(self.hass, self.b)
        self.assertEqual(a.alarm, b.alarm)
        self.assertEqual(a, self.m.Bindings(self.alarm, "switch.control_a", "binary_sensor.detect_a"))
        self.assertNotEqual(a.switch, b.switch)
        self.assertNotIn("secret", repr(a))
        self.sender.assert_not_called()

    async def test_exact_commands_and_context(self):
        self.assertEqual(set(self.routes), {"set_system_armed","set_camera_motion"})
        for service, target, enabled, action in [
            (self.m.SYSTEM, self.alarm, True, "alarm_arm_away"),
            (self.m.SYSTEM, self.alarm, False, "alarm_disarm"),
            (self.m.MOTION, "switch.control_a", True, "turn_on"),
            (self.m.MOTION, "switch.control_a", False, "turn_off"),
        ]:
            await self.change(service, target, enabled)
            self.sender.assert_awaited_once_with(target.split(".")[0], action,
                {"entity_id": target}, blocking=True, context=self.user)
            self.sender.reset_mock()

    async def test_overbroad_targets_and_wrong_data_rejected(self):
        _, schema = self.routes[self.m.SYSTEM]
        for bad in ({"enabled":"false"}, {"enabled":1}, {"camera":["camera.custom_a"]},
                    {"control":"all"}, {"area_id":"kitchen"}, {"entity_id":"all"}):
            data = {"camera":self.a.entity_id, "control":self.alarm, "enabled":True, **bad}
            with self.assertRaises(self.m.vol.Invalid):
                schema(data)
        await self.reject(self.m.SYSTEM, "switch.control_a")
        await self.reject(self.m.MOTION, self.alarm)
        await self.reject(self.m.MOTION, "switch.control_b")

    async def test_renamed_switch_saved_control_is_stale(self):
        new = self.record("switch.now_renamed", "secret_a-motion_enabled", "off")
        await self.reject(self.m.MOTION, "switch.control_a")
        await self.change(self.m.MOTION, new)
        self.sender.assert_awaited_once()

    async def test_duplicate_private_id_and_closed_entry(self):
        self.ctx.dashboard_cameras.append(self.a)
        await self.reject(self.m.SYSTEM, self.alarm)
        self.ctx.dashboard_cameras.pop()
        self.ctx.photos.closed = True
        await self.reject(self.m.MOTION, "switch.control_a")

    async def test_hidden_missing_and_disabled(self):
        for key in ("camera.custom_a", "camera.official_a", self.alarm):
            row = self.rows[key]
            for field in ("disabled","hidden"):
                setattr(row,field,True)
                await self.reject(self.m.SYSTEM, self.alarm)
                setattr(row,field,False)
            state = self.states.pop(key)
            await self.reject(self.m.SYSTEM, self.alarm)
            self.states[key] = state
        self.rows["binary_sensor.detect_a"].hidden = True
        self.assertIsNone(self.m.bindings(self.hass,self.a).motion)

    async def test_foreign_platform_or_config_entry(self):
        row = self.rows["switch.control_a"]
        for field in ("unique_id", "config_entry_id", "platform", "entity_id"):
            old = getattr(row,field)
            setattr(row,field,"unrelated")
            await self.reject(self.m.MOTION, "switch.control_a")
            setattr(row,field,old)

    async def test_invalid_or_transitional_states(self):
        for val in ("unknown","arming","unavailable","triggered"):
            self.states[self.alarm].state = val
            await self.reject(self.m.SYSTEM,self.alarm)

    async def test_ambiguous_or_missing_sync_module(self):
        self.api.sync["other"] = NS(serial=self.sync.serial)
        await self.reject(self.m.SYSTEM,self.alarm)
        del self.api.sync["other"]
        del self.sync.cameras["a"]
        await self.reject(self.m.SYSTEM,self.alarm)
        self.assertEqual(self.m.bindings(self.hass,self.a).switch,"switch.control_a")

    async def test_changed_camera_and_duplicate_serial(self):
        self.api.cameras["other"] = NS(serial=self.a._serial)
        await self.reject(self.m.MOTION,"switch.control_a")
        del self.api.cameras["other"]
        self.a._current_camera = lambda: None
        await self.reject(self.m.MOTION,"switch.control_a")

    async def test_no_system_context_bypass(self):
        self.user.user_id = None
        await self.reject(self.m.SYSTEM,self.alarm)

    async def test_duplicate_system_change_is_not_queued(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def occupied(*args, **kw):
            entered.set()
            await release.wait()
        self.sender.side_effect = occupied
        task = asyncio.create_task(self.change(self.m.SYSTEM,self.alarm))
        try:
            await asyncio.wait_for(entered.wait(),1)
            with self.assertRaises(self.m.HomeAssistantError):
                await self.change(self.m.SYSTEM,self.alarm,False,self.b)
        finally:
            release.set()
            await task
        self.sender.assert_awaited_once()
