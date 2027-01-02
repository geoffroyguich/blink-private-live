"""Reopen and shutdown races. Use test_live's local server and a minimal HA camera."""

import asyncio
import importlib.util
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import test_live as fixture


class CameraBase:
    """The HA camera methods used by these tests, including its stream cache."""

    stream = None

    async def async_create_stream(self):
        if self.stream is None and await self.stream_source():
            self.stream = SimpleNamespace(outputs=lambda: {"hls": None}, stop=mock.AsyncMock())
        return self.stream

    async def async_will_remove_from_hass(self):
        pass


def camera_module():
    """Import the production camera class without starting Home Assistant."""
    spec = importlib.util.spec_from_file_location(
        "private_live_under_test.camera", fixture.COMPONENT / "camera.py"
    )
    module = importlib.util.module_from_spec(spec)
    modules = {
        "homeassistant.components.camera": SimpleNamespace(Camera=CameraBase, CameraEntityFeature=int),
        "homeassistant.config_entries": SimpleNamespace(ConfigEntryState=object),
        "homeassistant.helpers.device_registry": SimpleNamespace(DeviceInfo=dict),
    }
    with mock.patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


@unittest.skipIf(fixture.blink_api is None, "BlinkPy is not installed")
class CleanupTests(fixture.LiveCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(mock.patch.object(fixture.live, "DONE_SECONDS", 0.16))
        self.done_answers = ["hang", 404]
        self.module = camera_module()
        self.relay, self.guard = self.relay_for()
        cls = self.module.PrivateLiveCamera
        self.entity = cls.__new__(cls)
        self.entity._relay = self.relay
        self.entity._current_camera = lambda: self.camera
        self.entity._preload_enabled = mock.AsyncMock(return_value=False)
        self.entity._attr_name = "Garden"
        self.entity._hls_lock = asyncio.Lock()
        self.entity._stream_serial = None
        self.entity._live_context = SimpleNamespace(relays=[self.relay])

    async def pending_stop(self, behaviour="close"):
        self.video.behaviour = behaviour
        url = await self.entity.stream_source()
        reader, writer = await self.connect(int(url.rsplit(":", 1)[1]))
        async with asyncio.timeout(2):
            while not self.done_calls:
                await asyncio.sleep(0.005)
        self.assertTrue(self.guard.locked())
        return reader, writer

    def check_retry(self):
        self.assertFalse(self.guard.locked())
        self.assertEqual(len(self.done_calls), 2)
        self.assertIn("HTTP 404", self.relay.last_detail)

    async def test_viewer_leaves_during_pending_stop(self):
        _, viewer = await self.pending_stop()
        viewer.close()
        async with asyncio.timeout(2):
            while self.relay.busy:
                await asyncio.sleep(0.005)
        self.check_retry()

    async def test_relay_closes_during_pending_stop(self):
        await self.pending_stop()
        await asyncio.wait_for(self.relay.close(), 2)
        self.check_retry()

    async def test_webrtc_reopens_after_upstream_disconnect(self):
        await self.pending_stop("drop")
        url = await asyncio.wait_for(self.entity.stream_source(), 2)
        self.check_retry()
        self.video.told_to_stop.clear()
        self.video.behaviour = "play"
        reader, _ = await self.connect(int(url.rsplit(":", 1)[1]))
        self.assertEqual(await asyncio.wait_for(reader.readexactly(188), 2), fixture.PACKET)
        self.assertEqual(self.liveview_calls, 2)

    async def test_webrtc_wait_is_bounded_without_cancelling_stop(self):
        await self.pending_stop("drop")
        with mock.patch.object(self.module, "SETTLE_SECONDS", 0.01):
            self.assertIsNone(await self.entity.stream_source())
        self.assertTrue(self.guard.locked())
        self.assertTrue(await self.relay.settled(2))
        self.check_retry()

    async def test_hls_does_not_reuse_worker_after_upstream_disconnect(self):
        old = await self.entity.async_create_stream()
        await self.pending_stop("drop")
        self.entity._stream_serial = self.relay.session_serial
        new = await asyncio.wait_for(self.entity.async_create_stream(), 2)
        self.check_retry()
        self.assertIsNotNone(new)
        self.assertIsNot(old, new)
        old.stop.assert_awaited_once()

    async def test_unload_frees_hls_worker_waiting_for_eof(self):
        self.relay._view_seconds = 0.08
        worker = await self.entity.async_create_stream()
        reader, _ = await self.pending_stop("play")
        worker.stop = reader.read  # wait until the relay actually closes the socket
        await asyncio.wait_for(self.entity.async_will_remove_from_hass(), 2)
        self.check_retry()
        self.assertTrue(reader.at_eof())


if __name__ == "__main__":
    unittest.main()
