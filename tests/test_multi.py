"""Mixed White WebRTC and local stream admission using loopback and synthetic peers."""

import asyncio
from contextlib import asynccontextmanager
import importlib
from unittest import IsolatedAsyncioTestCase, mock, skipIf

import test_relay as streams
import test_white_rtc as white

slots = importlib.import_module("private_live_under_test.slots")


@skipIf(white.rtc is None, "Home Assistant is not installed")
class MixedCameraTests(IsolatedAsyncioTestCase):
    start = white.WhiteSessionTests.start
    sent = white.WhiteSessionTests.sent
    joined = white.WhiteSessionTests.joined

    async def asyncSetUp(self):
        self.pool = slots.SessionSlots(1)
        self.addCleanup(self.check_released)
        await white.WhiteSessionTests.asyncSetUp(self)
        self.lock = self.direct.lock = self.pool
        self.local = streams.RelayTests()
        await self.local.asyncSetUp()
        self.local.guard = self.pool
        self.addAsyncCleanup(self.local.asyncTearDown)

    def check_released(self):
        # Also runs after cases that intentionally leave some cameras active.
        self.assertEqual(self.pool.active, 0)
        self.assertFalse(self.pool.locked())

    def camera(self, **kwargs):
        camera = streams.FakeCamera(**kwargs)
        return camera, self.local.make_relay(camera, start=8, view=15)

    async def video(self, reader):
        # Ten regular cameras need at least 3.6 seconds to launch at production spacing.
        self.assertEqual(await asyncio.wait_for(reader.readexactly(188), 9), streams.PACKET)

    async def watch(self, relay):
        reader, writer = await self.local.connect(relay)
        await self.video(reader)
        return reader, writer

    def refuse_white(self):
        events = []
        self.direct.offer(self.hass, "competing-view", white.OFFER, events.append, self.preload)
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], white.WebRTCError)

    async def leave_white(self, task):
        self.direct.stop(white.KEY)
        await asyncio.wait_for(asyncio.shield(task), 3)
        await self.sent("close")
        self.assertTrue(self.ws.closed)
        self.assertTrue(self.ws.outgoing.empty())

    async def test_single_camera_blocks_the_other_path_in_both_directions(self):
        camera, relay = self.camera()
        _, writer = await self.watch(relay)
        self.refuse_white()
        self.assertFalse(self.connects)
        self.assertIsNone(self.direct.call)
        writer.close()
        await self.local.until(lambda: not relay.busy)
        task = await self.joined()
        self.assertTrue(await self.local.refused(relay))
        self.assertEqual(camera.opens, 1)
        await self.leave_white(task)

    async def test_four_relays_and_white_share_five_slots(self):
        self.pool.resize(5)
        group = [self.camera() for _ in range(4)]
        task, *views = await asyncio.gather(self.joined(), *(self.watch(r) for _, r in group))
        self.assertEqual(self.pool.active, 5)
        self.assertTrue(self.pool.locked())
        # Another consumer of a running local feed shares its camera's slot.
        shared, _ = await self.watch(group[0][1])
        views[0][1].close()
        await self.video(shared)
        self.assertEqual([c.opens for c, _ in group], [1] * 4)
        self.assertEqual(self.pool.active, 5)
        # A second White offer cannot disturb the active White browser.
        self.refuse_white()
        self.assertEqual(len(self.connects), 1)
        extra, relay = self.camera()
        self.assertTrue(await self.local.refused(relay))
        self.assertEqual(extra.opens, 0)
        await self.leave_white(task)
        self.assertEqual(self.pool.active, 4)
        self.assertFalse(self.pool.locked())
        await self.watch(relay)
        self.assertEqual(self.pool.active, 5)
        self.assertTrue(all(r.live for _, r in group))
        await asyncio.gather(*(r.close() for r in self.local.relays))
        self.assertEqual([c.stop_requests_by_blinkpy for c, _ in group], [1] * 4)
        self.assertEqual(extra.stop_requests_by_blinkpy, 1)
        self.check_released()

    async def test_eleven_simultaneous_readers_wake_and_stop_only_ten_cameras(self):
        self.pool.resize(10)
        group = [self.camera() for _ in range(11)]
        views = await asyncio.gather(*(self.local.connect(r) for _, r in group))
        replies = await asyncio.wait_for(
            asyncio.gather(*(reader.read(1) for reader, _ in views)), 9)
        self.assertEqual(replies.count(b""), 1)
        self.assertEqual(replies.count(streams.PACKET[:1]), 10)
        self.assertEqual(self.pool.active, 10)
        self.refuse_white()
        self.assertFalse(self.connects)
        expected = [int(bool(reply)) for reply in replies]
        self.assertEqual([c.opens for c, _ in group], expected)
        # Signal departure with FIN and drain outstanding packets. Discarding
        # unread data can send a TCP reset while FakeStream writes a packet.
        active = [view for view, reply in zip(views, replies) if reply]
        for _, writer in active:
            writer.write_eof()
        await asyncio.wait_for(asyncio.gather(*(reader.read() for reader, _ in active)), 3)
        for _, writer in views:
            writer.close()
        await self.local.until(lambda: all(not r.busy for _, r in group))
        self.check_released()
        self.assertEqual([c.stop_requests_by_blinkpy for c, _ in group], expected)
        self.assertEqual([c.opens for c, _ in group], expected)

    async def test_live_limit_change_from_five_to_ten_without_restarting_feeds(self):
        self.pool.resize(5)
        group = [self.camera() for _ in range(9)]
        task, *first = await asyncio.gather(
            self.joined(), *(self.watch(r) for _, r in group[:4]))
        self.assertTrue(self.pool.locked())
        self.pool.resize(10)
        self.assertEqual(self.pool.active, 5)
        self.assertFalse(self.pool.locked())
        last = await asyncio.gather(*(self.watch(r) for _, r in group[4:]))
        self.assertEqual(self.pool.active, 10)
        self.assertTrue(self.direct.call.activated)
        self.assertEqual(len(self.connects), 1)
        await asyncio.gather(*(self.video(reader) for reader, _ in first + last))
        self.assertEqual([c.opens for c, _ in group], [1] * 9)
        extra, relay = self.camera()
        self.assertTrue(await self.local.refused(relay))
        self.assertEqual(extra.opens, 0)
        await self.leave_white(task)
        self.assertEqual(self.pool.active, 9)
        self.assertTrue(all(r.live for _, r in group))
        await asyncio.gather(*(r.close() for _, r in group))
        self.check_released()
        self.assertEqual([c.stop_requests_by_blinkpy for c, _ in group], [1] * 9)
        self.assertEqual(extra.opens, 0)

    async def test_two_white_sessions_are_independent_alongside_eight_regular_cameras(self):
        self.pool.resize(10)
        first = await self.joined()
        second_camera = object()
        second_ws = white.FakeSocket()
        second_session = "second-fixture-session"

        @asynccontextmanager
        async def connect(camera):
            self.assertIs(camera, second_camera)
            try:
                yield second_ws, white.DEVICE + 1
            finally:
                second_ws.closed = True

        self.enterContext(mock.patch.object(white.rtc.white_cloud, "connect", connect))
        second = white.rtc.Direct(self.pool, lambda: second_camera, lambda: None)
        self.addAsyncCleanup(second.close)
        events = []
        second.offer(self.hass, "second-white", white.OFFER, events.append, self.preload)
        request = await asyncio.wait_for(second_ws.outgoing.get(), 3)
        self.assertEqual(request["method"], "live_view")
        self.assertEqual(request["body"]["doorbot_id"], white.DEVICE + 1)
        second_ws.reply("session_created", session_id=second_session)
        second_ws.reply("sdp", sdp=white.ANSWER)
        activation = await asyncio.wait_for(second_ws.outgoing.get(), 3)
        self.assertEqual(activation["method"], "activate_session")
        self.assertEqual(activation["body"]["session_id"], second_session)
        group = [self.camera() for _ in range(8)]
        await asyncio.gather(*(self.watch(r) for _, r in group))
        self.assertEqual(self.pool.active, 10)
        await self.leave_white(first)
        self.assertEqual(self.pool.active, 9)
        self.assertTrue(second.call.activated)
        self.assertFalse(second_ws.closed)
        await second.close()
        closing = await asyncio.wait_for(second_ws.outgoing.get(), 3)
        self.assertEqual(closing["method"], "close")
        self.assertEqual(closing["body"]["session_id"], second_session)
        self.assertTrue(second_ws.closed)
        self.assertTrue(second_ws.outgoing.empty())
        self.assertEqual(self.pool.active, 8)
        self.assertTrue(all(r.live for _, r in group))
        await asyncio.gather(*(r.close() for _, r in group))
        self.check_released()
        self.assertEqual([c.stop_requests_by_blinkpy for c, _ in group], [1] * 8)

    async def test_excess_simultaneous_starts_are_refused_without_delayed_wakes(self):
        self.pool.resize(3)
        task = await self.joined()
        group = [self.camera() for _ in range(6)]
        connections = await asyncio.gather(*(self.local.connect(r) for _, r in group))
        replies = await asyncio.wait_for(
            asyncio.gather(*(reader.read(1) for reader, _ in connections)), 3)
        self.assertEqual(replies.count(streams.PACKET[:1]), 2)
        self.assertEqual(replies.count(b""), 4)
        self.assertEqual(self.pool.active, 3)
        self.assertEqual(sum(c.opens for c, _ in group), 2)
        await self.leave_white(task)
        for _, writer in connections:
            writer.close()
        await self.local.until(lambda: all(not r.busy for _, r in group))
        self.check_released()
        self.assertEqual(sum(c.opens for c, _ in group), 2)
        self.assertEqual(sum(c.stop_requests_by_blinkpy for c, _ in group), 2)

    async def test_two_offers_in_same_turn_compete_for_one_remaining_slot(self):
        self.pool.resize(2)
        _, relay = self.camera()
        await self.watch(relay)
        other_events = []
        other_camera = object()
        other = white.rtc.Direct(self.pool, lambda: other_camera, lambda: None)
        self.addAsyncCleanup(other.close)
        # Both offer() calls see a free slot before their background tasks run.
        task = self.start()
        other.offer(self.hass, "other-white", white.OFFER, other_events.append, self.preload)
        second = other.call.task
        await self.sent("live_view")
        await asyncio.wait_for(asyncio.shield(second), 3)
        self.assertIsInstance(other_events[0], white.WebRTCError)
        self.assertEqual(self.pool.active, 2)
        self.assertEqual(len(self.connects), 1)
        self.ws.reply("session_created", session_id=white.SESSION)
        self.ws.reply("sdp", sdp=white.ANSWER)
        await self.sent("activate_session")
        await self.leave_white(task)
        self.assertEqual(self.pool.active, 1)
        self.assertTrue(relay.live)

    async def test_simultaneous_shutdown_during_five_pending_starts(self):
        self.pool.resize(5)
        task = self.start()
        await self.sent("live_view")  # no SDP or remote session yet
        group = [self.camera(silent=True) for _ in range(4)]
        connections = await asyncio.gather(*(self.local.connect(r) for _, r in group))
        await self.local.until(lambda: all(
            c.stream and c.stream.target_writer and c.stream.clients for c, _ in group))
        self.assertEqual(self.pool.active, 5)
        await asyncio.gather(self.direct.close(), *(r.close() for _, r in group))
        self.assertTrue(task.done())
        self.assertTrue(self.ws.closed)
        self.assertEqual([c.stop_requests_by_blinkpy for c, _ in group], [1] * 4)
        for reader, _ in connections:
            self.assertEqual(await asyncio.wait_for(reader.read(1), 1), b"")
        self.check_released()

    async def test_each_failed_start_releases_only_its_own_slot(self):
        self.pool.resize(2)
        camera, relay = self.camera()
        reader, _ = await self.watch(relay)
        self.preload.return_value = True
        await asyncio.wait_for(self.start(), 3)
        self.assertFalse(self.connects)
        self.assertEqual(self.pool.active, 1)
        broken, bad = self.camera(feed_error=OSError("synthetic failure"))
        self.assertTrue(await self.local.refused(bad))
        await self.local.until(lambda: not bad.busy)
        self.assertEqual(broken.opens, 1)
        self.assertEqual(len(self.local.own_stops), 1)
        self.assertIs(self.local.own_stops[0][0], broken)
        self.assertEqual(self.pool.active, 1)
        _, replacement = self.camera()
        await self.watch(replacement)
        self.assertEqual(self.pool.active, 2)
        await self.video(reader)
        self.assertTrue(relay.live)
        self.assertEqual(camera.opens, 1)

    async def test_shrinking_limit_drains_existing_sessions_without_interrupting_them(self):
        self.pool.resize(3)
        task = await self.joined()
        _, a = self.camera()
        _, b = self.camera()
        camera, waiting = self.camera()
        first, second = await asyncio.gather(self.watch(a), self.watch(b))
        self.pool.resize(1)
        self.assertEqual(self.pool.active, 3)
        self.assertTrue(await self.local.refused(waiting))
        await self.video(first[0])
        await self.video(second[0])
        await self.leave_white(task)
        await a.close()
        self.assertEqual(self.pool.active, 1)
        self.assertTrue(await self.local.refused(waiting))
        self.assertEqual(camera.opens, 0)
        await b.close()
        await self.watch(waiting)
        self.assertEqual(camera.opens, 1)

    async def test_white_limit_and_automatic_retry_leave_the_other_video_alone(self):
        self.pool.resize(2)
        camera, relay = self.camera()
        await self.watch(relay)
        self.enterContext(mock.patch.object(white.rtc, "VIEW_SECONDS", 0.3))
        task = await self.joined()
        await asyncio.wait_for(asyncio.shield(task), 3)
        await self.sent("close")
        self.assertEqual(self.direct.result, white.rtc.ENDED_LIMIT)
        self.assertEqual(self.pool.active, 1)
        self.refuse_white()
        self.assertEqual(len(self.connects), 1)
        self.assertTrue(relay.live)
        self.assertEqual(camera.opens, 1)
        self.assertEqual(camera.stop_requests_by_blinkpy, 0)

    async def test_departed_reader_during_launch_gate_never_wakes_camera(self):
        self.pool.resize(2)
        camera, relay = self.camera()
        async with self.pool.start_lock:
            _, writer = await self.local.connect(relay)
            await self.local.until(lambda: self.pool.active == 1)
            writer.close()
            await writer.wait_closed()
            await self.local.until(lambda: relay._waiting[0][0].at_eof())
        await self.local.until(lambda: not relay.busy)
        self.assertEqual(camera.opens, 0)
        self.assertEqual(relay.live_seconds_today(), 0)

    async def test_group_does_not_retry_busy_camera(self):
        self.pool.resize(5)
        camera, relay = self.camera(answers=[KeyError("server"), None])
        self.assertTrue(await self.local.refused(relay))
        await self.local.until(lambda: not relay.busy)
        self.assertEqual(camera.opens, 1)

    async def test_launches_spaced_and_start_calls_serialized(self):
        self.pool.resize(3)
        events = []
        async def launch(camera):
            events.append(("start", asyncio.get_running_loop().time()))
            stream = await camera.init_livestream()
            events.append(("end", asyncio.get_running_loop().time()))
            return stream
        relays = [self.local.make_relay(streams.FakeCamera(delay=0.47),
                  open_stream=launch, start=4, view=12) for _ in range(2)]
        await asyncio.gather(*(self.watch(r) for r in relays))
        self.assertEqual([e for e, _ in events], ["start", "end", "start", "end"])
        self.assertGreaterEqual(events[2][1] - events[0][1], 0.4)
        self.assertEqual(self.pool.active, 2)

    async def test_capacity_is_nonqueueing_and_bounded(self):
        await self.pool.acquire()
        with self.assertRaises(RuntimeError):
            await self.pool.acquire()
        self.pool.release()
        with self.assertRaises(RuntimeError):
            self.pool.release()
        for invalid in (-1, True, 11, 1.9):
            with self.assertRaises(ValueError):
                self.pool.resize(invalid)
