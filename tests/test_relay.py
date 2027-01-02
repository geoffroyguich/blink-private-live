"""Relay tests. No Home Assistant, Blink account, external servers, or packages required.

The fake stream below behaves like blinkpy 0.25.9's BlinkLiveStream where it matters:

* join() serves one local consumer until it hangs up, and stops the stream when
  the last one has gone;
* feed() connects, then runs a video loop and a polling loop side by side; when
  feed() is cancelled it returns at once and leaves the polling loop to send
  Blink the stop request on its own;
* stop() closes every client and may be called any number of times.
"""

import asyncio
import importlib.util
import unittest
from pathlib import Path
from urllib.parse import urlsplit

path = Path(__file__).resolve().parents[1] / "custom_components/blink_private_live/relay.py"
spec = importlib.util.spec_from_file_location("private_live_relay", path)
relay_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay_module)
LocalLiveRelay = relay_module.LocalLiveRelay
relay_module.START_RETRY_DELAY = 0.01

PACKET = b"G" + b"\x00" * 187  # one MPEG-TS sized packet


class FakeStream:
    def __init__(self, camera):
        self.camera = camera
        self.command_id = 4711
        self.clients = []
        self.target_writer = None  # BlinkPy sets this once its media connection exists
        self.stopped = asyncio.Event()
        self.over = asyncio.Event()  # Blink has ended the live view

    async def join(self, reader, writer):
        self.clients.append(writer)
        try:
            while not writer.is_closing():
                if not await reader.read(1024):
                    break
        finally:
            self.clients.remove(writer)
            if not writer.is_closing():
                writer.close()
            if not self.clients:
                self.stop()

    async def feed(self):
        await asyncio.sleep(self.camera.connect_seconds)  # connecting to Blink's media server
        if self.camera.feed_error is not None:
            raise self.camera.feed_error  # media connection failed before streaming
        self.target_writer = object()
        try:
            await asyncio.gather(self._video(), self._poll())
        finally:
            self.stop()

    async def _video(self):
        await asyncio.sleep(self.camera.wake_seconds)  # the camera waking up
        while not self.stopped.is_set() and not self.camera.silent:
            for writer in list(self.clients):
                if not writer.is_closing():
                    writer.write(PACKET)
                    await writer.drain()
            await asyncio.sleep(0.01)
        await self.stopped.wait()

    async def _poll(self):
        try:
            await self.over.wait()
        finally:
            # BlinkPy sends Blink the stop request here, and it takes a moment.
            await asyncio.sleep(self.camera.stop_request_seconds)
            self.camera.stop_requests_by_blinkpy += 1

    def stop(self):
        self.stopped.set()
        for writer in self.clients:
            if not writer.is_closing():
                writer.close()

    def blink_ends(self):
        """Blink's side ends the live view: the video stops and the polling loop notices."""
        self.stopped.set()
        self.over.set()


class FakeCamera:
    def __init__(self, *, delay=0.0, answers=(), feed_error=None, stop_request_seconds=0.0,
                 connect_seconds=0.0, wake_seconds=0.0, silent=False):
        self.opens = 0
        self.stream = None
        self.delay = delay
        self.answers = list(answers)  # exceptions to raise on successive starts
        self.feed_error = feed_error
        self.stop_request_seconds = stop_request_seconds
        self.connect_seconds = connect_seconds
        self.wake_seconds = wake_seconds
        self.silent = silent
        self.stop_requests_by_blinkpy = 0

    async def init_livestream(self):
        self.opens += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.answers:
            answer = self.answers.pop(0)
            if answer is not None:
                raise answer
        self.stream = FakeStream(self)
        return self.stream


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.camera = FakeCamera()
        self.guard = asyncio.Lock()
        self.relays = []
        self.writers = []
        self.own_stops = []  # stop requests the relay had to send itself
        self.changes = 0

    def make_relay(self, camera=None, *, start=1.0, view=0.6, cooldown=0.15, quiet=0.5, daily=0.0, getter=None,
                   open_stream=None, describe=None, failed_rest=0.4, diagnose=None, on_refused=None):
        camera = self.camera if camera is None else camera

        async def send_stop(cam, stream):
            self.own_stops.append((cam, stream))

        def changed():
            self.changes += 1

        relay = LocalLiveRelay(
            getter or (lambda: camera),
            self.guard,
            start_seconds=start,
            view_seconds=view,
            cooldown_seconds=cooldown,
            rearm_quiet_seconds=quiet,
            failed_rest_seconds=failed_rest,
            daily_live_seconds=daily,
            name="Garden",
            open_stream=open_stream,
            send_stop=send_stop,
            describe=describe,
            diagnose=diagnose,
            on_change=changed,
            on_refused=on_refused,
        )
        self.relays.append(relay)
        return relay

    async def connect(self, relay):
        url = urlsplit(await relay.url())
        self.assertEqual(url.hostname, "127.0.0.1")
        reader, writer = await asyncio.open_connection(url.hostname, url.port)
        self.writers.append(writer)
        return reader, writer

    async def refused(self, relay):
        reader, writer = await self.connect(relay)
        data = await asyncio.wait_for(reader.read(), 1)
        writer.close()
        return data == b""

    async def until(self, condition, seconds=3.0):
        deadline = asyncio.get_running_loop().time() + seconds
        while not condition():
            self.assertLess(asyncio.get_running_loop().time(), deadline, "condition not met in time")
            await asyncio.sleep(0.01)

    async def drain(self, reader, silence=0.25):
        """Read until nothing has arrived for a while. Returns (bytes read, hung up?)."""
        total = 0
        while True:
            try:
                chunk = await asyncio.wait_for(reader.read(65536), silence)
            except asyncio.TimeoutError:
                return total, False
            if not chunk:
                return total, True
            total += len(chunk)

    async def asyncTearDown(self):
        for relay in self.relays:
            await relay.close()
        for writer in self.writers:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    # ------------------------------------------------------------- basics
    async def test_address_is_stable_and_does_not_wake_camera(self):
        relay = self.make_relay()
        first = await relay.url()
        self.assertEqual(first, await relay.url())
        self.assertTrue(first.startswith("tcp://127.0.0.1:"))
        self.assertEqual(self.camera.opens, 0)
        await relay.close()
        self.assertIsNone(await relay.url())

    async def test_stream_forwards_and_leaving_stops_blink(self):
        relay = self.make_relay()
        reader, writer = await self.connect(relay)
        self.assertEqual(await asyncio.wait_for(reader.readexactly(188 * 3), 1), PACKET * 3)
        self.assertTrue(relay.live)
        writer.close()
        await writer.wait_closed()
        await self.until(lambda: not relay.live)
        self.assertEqual(self.camera.opens, 1)
        self.assertEqual(self.camera.stop_requests_by_blinkpy, 1)
        self.assertEqual(self.own_stops, [])
        self.assertEqual(relay.last_ended, relay_module.ENDED_VIEWER)
        self.assertFalse(self.guard.locked())
        self.assertGreaterEqual(self.changes, 2)

    async def test_two_consumers_share_one_blink_session(self):
        relay = self.make_relay(view=5)
        first, first_writer = await self.connect(relay)
        await asyncio.wait_for(first.readexactly(188), 1)
        second, second_writer = await self.connect(relay)
        await asyncio.wait_for(second.readexactly(188), 1)
        self.assertEqual(self.camera.opens, 1)
        first_writer.close()
        await first_writer.wait_closed()
        await asyncio.wait_for(second.readexactly(188 * 5), 1)  # still streaming
        self.assertTrue(relay.live)
        second_writer.close()
        await self.until(lambda: not relay.live)
        self.assertEqual(self.camera.opens, 1)
        self.assertEqual(self.camera.stop_requests_by_blinkpy, 1)

    async def test_only_one_camera_at_a_time(self):
        first, second_camera = self.make_relay(view=5), FakeCamera()
        reader, _ = await self.connect(first)
        await asyncio.wait_for(reader.readexactly(188), 1)
        second = self.make_relay(second_camera, view=5)
        self.assertTrue(await self.refused(second))
        self.assertEqual(second_camera.opens, 0)

    async def test_refused_without_waking_when_camera_is_unavailable(self):
        relay = self.make_relay(getter=lambda: None)
        self.assertTrue(await self.refused(relay))
        self.assertEqual(self.camera.opens, 0)
        self.assertFalse(self.guard.locked())

    # --------------------------------------------------- viewing time
    async def test_viewing_time_runs_from_the_first_video(self):
        # 0.4 s until video, then 0.4 s of viewing: longer than either limit alone.
        camera = FakeCamera(wake_seconds=0.4)
        relay = self.make_relay(camera, start=0.7, view=0.4)
        loop = asyncio.get_running_loop()
        began = loop.time()
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 2)
        first_video = loop.time() - began
        await self.until(lambda: not relay.live)
        total = loop.time() - began
        self.assertGreaterEqual(first_video, 0.35)
        self.assertGreaterEqual(total - first_video, 0.35)
        self.assertLess(total - first_video, 0.8)
        self.assertEqual(relay.last_ended, relay_module.ENDED_LIMIT)
        self.assertEqual(camera.stop_requests_by_blinkpy, 1)

    async def test_at_the_limit_the_consumer_stays_connected_but_gets_no_more_video(self):
        relay = self.make_relay(view=0.3)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.live)
        _, hung_up = await self.drain(reader)
        self.assertFalse(hung_up)  # no hang-up, so the player has nothing to reconnect for
        more, hung_up = await self.drain(reader)
        self.assertEqual((more, hung_up), (0, False))
        self.assertEqual(self.camera.opens, 1)
        await relay.close()  # unloading does close it
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")

    async def test_a_view_left_open_cannot_wake_the_camera_again(self):
        relay = self.make_relay(view=0.3, cooldown=0.05, quiet=0.5)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.live)
        # A player that reconnects on its own (every 0.1 s for 1.2 s, far beyond the
        # rest between live views) is refused every time.
        for _ in range(12):
            self.assertTrue(await self.refused(relay))
            await asyncio.sleep(0.1)
        self.assertEqual(self.camera.opens, 1)
        # Only after it has stayed away for the quiet period does one get through.
        await asyncio.sleep(0.6)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(self.camera.opens, 2)

    async def test_opening_the_camera_again_continues_at_once(self):
        relay = self.make_relay(view=0.3, cooldown=0.05, quiet=60)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.live)
        self.assertTrue(await self.refused(relay))  # the old view reconnecting by itself
        relay.arm()  # Home Assistant asks for the stream anew: the camera was opened again
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(self.camera.opens, 2)

    async def test_reopening_during_the_rest_waits_for_it_instead_of_failing(self):
        relay = self.make_relay(view=5, cooldown=0.4)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        writer.close()
        await self.until(lambda: not relay.live)
        loop = asyncio.get_running_loop()
        asked = loop.time()
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 2)
        self.assertGreaterEqual(loop.time() - asked, 0.3)  # the camera got its rest
        self.assertEqual(self.camera.opens, 2)

    async def test_giving_up_during_the_rest_does_not_wake_the_camera(self):
        relay = self.make_relay(view=5, cooldown=0.4)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        writer.close()
        await self.until(lambda: not relay.live)
        _, impatient = await self.connect(relay)
        await asyncio.sleep(0.1)
        impatient.close()
        await impatient.wait_closed()
        await asyncio.sleep(0.6)
        self.assertEqual(self.camera.opens, 1)
        self.assertFalse(self.guard.locked())

    async def test_no_video_in_time_gives_up(self):
        camera = FakeCamera(silent=True)
        relay = self.make_relay(camera, start=0.3, view=5)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        self.assertEqual(relay.last_ended, relay_module.ENDED_FAILED)
        self.assertEqual(camera.stop_requests_by_blinkpy, 1)
        self.assertTrue(await self.refused(relay))  # and it is not retried automatically
        self.assertEqual(camera.opens, 1)

    async def test_a_start_that_hangs_is_given_up(self):
        class SlowCamera:
            async def init_livestream(self):
                await asyncio.Future()

        relay = self.make_relay(SlowCamera(), start=0.2)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await asyncio.sleep(0.1)
            self.assertTrue(relay.live)
            await self.until(lambda: not relay.live)
        self.assertEqual(relay.last_ended, relay_module.ENDED_FAILED)
        self.assertFalse(self.guard.locked())

    # ------------------------------------------ a live view that shows nothing
    async def test_a_consumer_that_got_no_video_is_told_that_none_is_coming(self):
        # go2rtc waits for the first bytes of a stream without any time limit. Kept
        # connected and silent, it would block that camera until Home Assistant restarts.
        camera = FakeCamera(silent=True)
        relay = self.make_relay(camera, start=0.3, view=5)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            reader, _ = await self.connect(relay)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")  # disconnected, not left waiting
        self.assertTrue(relay.start_failed)
        self.assertEqual(relay._lingering, set())
        self.assertTrue(relay.take_failed_start())  # reported to the camera entity once
        self.assertFalse(relay.take_failed_start())

    async def test_a_consumer_that_was_shown_video_is_kept_when_blink_ends_the_view(self):
        relay = self.make_relay(view=5)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.camera.stream.blink_ends()
        with self.assertLogs(relay_module._LOGGER, "WARNING"):  # after less than a second of video
            await self.until(lambda: not relay.live)
        self.assertEqual(relay.last_ended, relay_module.ENDED_UPSTREAM)
        self.assertFalse(relay.start_failed)
        self.assertFalse(relay.take_failed_start())
        _, hung_up = await self.drain(reader)
        self.assertFalse(hung_up)
        self.assertEqual(len(relay._lingering), 1)

    async def test_a_player_retrying_at_once_after_a_failed_start_does_not_wake_the_camera(self):
        camera = FakeCamera(silent=True)
        relay = self.make_relay(camera, start=0.2, view=5, cooldown=0.01, failed_rest=0.5)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        camera.silent = False
        self.assertTrue(relay.resting())  # what the camera entity asks before making an HLS worker
        for _ in range(3):  # the dashboard asks Home Assistant for the stream again one second later
            relay.arm()
            self.assertTrue(await self.refused(relay))
        self.assertEqual(camera.opens, 1)
        self.assertFalse(self.guard.locked())
        await asyncio.sleep(0.55)
        self.assertFalse(relay.resting())

    async def test_after_the_rest_opening_the_camera_again_tries_again(self):
        camera = FakeCamera(silent=True)
        relay = self.make_relay(camera, start=0.2, view=5, cooldown=0.01, failed_rest=0.3)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        camera.silent = False
        relay.arm()  # too early: does not count
        await asyncio.sleep(0.35)
        self.assertTrue(await self.refused(relay))  # a reconnect alone is not enough either
        relay.arm()  # the camera is opened again
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(camera.opens, 2)
        self.assertFalse(relay.start_failed)

    async def test_a_viewer_who_leaves_before_the_video_causes_no_rest(self):
        camera = FakeCamera(wake_seconds=0.5)
        relay = self.make_relay(camera, view=5, cooldown=0.01, failed_rest=5)
        _, writer = await self.connect(relay)
        await self.until(lambda: camera.opens == 1)
        writer.close()
        await self.until(lambda: not relay.live)
        self.assertEqual(relay.last_ended, relay_module.ENDED_VIEWER)
        self.assertFalse(relay.start_failed)
        camera.wake_seconds = 0.0
        await asyncio.sleep(0.05)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(camera.opens, 2)

    # ------------------------------------------------- other protections
    async def test_unsupported_camera_is_woken_once_and_never_again(self):
        camera = FakeCamera(answers=[NotImplementedError("Unsupported: rtsps://secret-host/x")])
        relay = self.make_relay(camera, cooldown=0.01, quiet=0.01)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, _ = await self.connect(relay)
            self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
            await self.until(lambda: not relay.live)
        self.assertTrue(relay.unsupported)
        self.assertNotIn("secret-host", " ".join(logs.output))
        self.assertIsNone(await relay.url())
        await asyncio.sleep(0.05)
        relay.arm()
        port = relay._server.sockets[0].getsockname()[1]
        for _ in range(3):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            self.writers.append(writer)
            self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        self.assertEqual(camera.opens, 1)

    async def test_daily_allowance_is_a_hard_ceiling(self):
        relay = self.make_relay(view=0.2, cooldown=0.01, quiet=60, daily=0.3)
        loop = asyncio.get_running_loop()
        began = loop.time()
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.live)
        first = loop.time() - began
        relay.arm()
        began = loop.time()
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.live)
        self.assertLess(loop.time() - began, first)  # cut short by what was left
        relay.arm()
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            self.assertTrue(await self.refused(relay))
        self.assertIn("allowance", " ".join(logs.output))
        self.assertEqual(self.camera.opens, 2)

    async def test_blink_busy_answer_is_retried(self):
        camera = FakeCamera(answers=[KeyError("server"), None])
        relay = self.make_relay(camera, view=5)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(camera.opens, 2)

    # ------------------------------------ streams from a provider (live.py)
    async def test_a_stream_provider_replaces_blinkpys_own_call(self):
        class BareCamera:  # nothing BlinkPy's own call could be made on
            connect_seconds = wake_seconds = stop_request_seconds = 0.0
            feed_error = None
            silent = False
            stop_requests_by_blinkpy = 0

        camera = BareCamera()
        opened = []

        async def open_stream(cam):
            opened.append(cam)
            return FakeStream(cam)

        relay = self.make_relay(camera, view=5, open_stream=open_stream)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(opened, [camera])

    async def test_a_refusal_that_passes_is_tried_again(self):
        answers = [relay_module.StreamRefused("307: busy"), None]

        async def open_stream(cam):
            answer = answers.pop(0)
            if answer is not None:
                raise answer
            return FakeStream(cam)

        relay = self.make_relay(view=5, open_stream=open_stream)
        with self.assertNoLogs(relay_module._LOGGER, "WARNING"):
            reader, _ = await self.connect(relay)
            await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(answers, [])

    async def test_a_lasting_refusal_is_reported_in_blinks_words(self):
        attempts = []

        async def open_stream(cam):
            attempts.append(cam)
            raise relay_module.StreamRefused("307: System is busy, please wait")

        relay = self.make_relay(open_stream=open_stream)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            await self.connect(relay)
            await self.until(lambda: attempts and not relay.live)
        self.assertEqual(len(attempts), relay_module.START_ATTEMPTS)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("307: System is busy, please wait", logs.output[0])
        self.assertIn("307: System is busy, please wait", relay.last_detail)
        self.assertEqual(relay.last_ended, relay_module.ENDED_FAILED)
        self.assertFalse(self.guard.locked())
        self.assertTrue(await self.refused(relay))  # not retried until the camera is opened anew
        self.assertEqual(len(attempts), relay_module.START_ATTEMPTS)

    async def test_a_failure_the_provider_explains_is_reported_in_its_words_and_not_retried(self):
        attempts = []

        async def open_stream(cam):
            attempts.append(cam)
            raise relay_module.StreamFailed("Blink's answer could not be used (KeyError)")

        relay = self.make_relay(open_stream=open_stream)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, _ = await self.connect(relay)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            await self.until(lambda: not relay.live)
        self.assertEqual(len(attempts), 1)  # unlike a refusal, not tried again
        self.assertEqual(len(logs.records), 1)
        self.assertIn("(could not start): Blink's answer could not be used (KeyError)", logs.output[0])
        self.assertTrue(relay.start_failed)
        self.assertFalse(self.guard.locked())

    async def test_a_stream_that_explains_why_it_failed_is_reported_in_its_words(self):
        class Refusing(FakeStream):
            async def feed(self):
                raise relay_module.StreamFailed("nothing was sent to Blink's video server")

        async def open_stream(cam):
            return Refusing(cam)

        relay = self.make_relay(open_stream=open_stream)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, _ = await self.connect(relay)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            await self.until(lambda: not relay.live)
        self.assertIn("(could not start): nothing was sent to Blink's video server", logs.output[0])
        self.assertEqual(len(self.own_stops), 1)  # the relay calls the camera off itself

    async def test_an_unplayable_transport_from_the_provider_is_remembered(self):
        attempts = []

        async def open_stream(cam):
            attempts.append(cam)
            raise relay_module.StreamUnsupported("rtsps")

        relay = self.make_relay(cooldown=0.01, quiet=0.01, open_stream=open_stream)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, _ = await self.connect(relay)
            self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
            await self.until(lambda: not relay.live)
        self.assertTrue(relay.unsupported)
        self.assertEqual(relay.last_ended, relay_module.ENDED_UNSUPPORTED)
        self.assertIn("(rtsps)", logs.output[0])
        self.assertIsNone(await relay.url())
        relay.arm()
        port = relay._server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.writers.append(writer)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        self.assertEqual(len(attempts), 1)

    async def test_the_providers_summary_is_logged_once_and_kept(self):
        relay = self.make_relay(view=5, describe=lambda stream: "first video 1.0 s after sign-in")
        with self.assertLogs(relay_module._LOGGER, "INFO") as logs:
            reader, writer = await self.connect(relay)
            await asyncio.wait_for(reader.readexactly(188), 1)
            writer.close()
            await self.until(lambda: not relay.live)
        self.assertEqual([record.levelname for record in logs.records], ["INFO", "INFO"])  # start, end
        self.assertIn("(viewer closed the stream): first video 1.0 s after sign-in", logs.output[-1])
        self.assertEqual(relay.last_detail, "first video 1.0 s after sign-in")

    async def test_a_failed_live_view_is_one_warning_with_cause_and_summary(self):
        camera = FakeCamera(silent=True)
        relay = self.make_relay(camera, start=0.3, view=5, describe=lambda stream: "signed in with the live-view token")
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("(could not start): no video arrived within 0 s; signed in with the live-view token", logs.output[0])
        self.assertEqual(relay.last_detail, "no video arrived within 0 s; signed in with the live-view token")

    async def test_a_summary_that_fails_does_not_disturb_the_clean_up(self):
        def describe(stream):
            raise RuntimeError("secret-test-token")

        relay = self.make_relay(view=5, describe=describe)
        with self.assertLogs(relay_module._LOGGER, "DEBUG") as logs:
            reader, writer = await self.connect(relay)
            await asyncio.wait_for(reader.readexactly(188), 1)
            writer.close()
            await self.until(lambda: not relay.live)
        self.assertNotIn("secret-test-token", " ".join(logs.output))
        self.assertEqual(relay.last_detail, "")
        self.assertEqual(self.camera.stop_requests_by_blinkpy, 1)
        self.assertFalse(self.guard.locked())

    # ---------------------------------------------------------- diagnostics
    async def test_the_providers_diagnostics_are_kept_for_every_view_and_logged_for_a_failed_start(self):
        relay = self.make_relay(view=5, cooldown=0.01, diagnose=lambda stream: "address: immis, port 443")
        self.assertEqual(relay.last_diagnostics, "")
        with self.assertLogs(relay_module._LOGGER, "DEBUG") as logs:
            reader, writer = await self.connect(relay)
            await asyncio.wait_for(reader.readexactly(188), 1)
            writer.close()
            await self.until(lambda: not relay.busy)
        self.assertEqual(relay.last_diagnostics, "address: immis, port 443")
        shown = [record for record in logs.records if "looked like" in record.getMessage()]
        self.assertEqual([record.levelname for record in shown], ["DEBUG"])  # it played: only for comparing
        self.camera.silent = True
        relay._start_seconds = 0.2
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            await self.connect(relay)
            await self.until(lambda: self.camera.opens == 2 and not relay.busy)
        self.assertEqual(len(logs.records), 2)
        self.assertIn("Garden: what Blink's answer and its video server looked like: address: immis, port 443",
                      logs.output[1])

    async def test_diagnostics_that_come_with_an_error_are_kept(self):
        for error, expected in (
            (relay_module.StreamUnsupported("rtsps"), "address: rtsps"),
            (relay_module.StreamFailed("the answer could not be used"), "address: rtsps"),
            (relay_module.StreamRefused("code 307"), "address: rtsps"),
            (relay_module.StreamFailed("another one"), ""),  # none attached
        ):
            with self.subTest(error=type(error).__name__, expected=expected):
                if expected:
                    error.diagnostics = expected

                async def open_stream(cam, error=error):
                    raise error

                relay = self.make_relay(FakeCamera(), cooldown=0.01, open_stream=open_stream)
                with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
                    reader, _ = await self.connect(relay)
                    self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
                    await self.until(lambda relay=relay: not relay.busy)
                self.assertEqual(relay.last_diagnostics, expected)
                self.assertEqual(len(logs.records), 2 if expected else 1)
                await relay.close()
                self.guard = asyncio.Lock()

    async def test_diagnostics_that_are_not_text_or_that_fail_do_not_disturb_the_clean_up(self):
        error = relay_module.StreamFailed("the answer could not be used")
        error.diagnostics = {"secret-test-token": 1}

        async def open_stream(cam):
            raise error

        relay = self.make_relay(cooldown=0.01, open_stream=open_stream)
        with self.assertLogs(relay_module._LOGGER, "DEBUG") as logs:
            reader, _ = await self.connect(relay)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            await self.until(lambda: not relay.busy)
        self.assertEqual(relay.last_diagnostics, "")

        def diagnose(stream):
            raise RuntimeError("secret-test-token")

        again = self.make_relay(view=5, diagnose=diagnose, describe=lambda stream: "it played")
        with self.assertLogs(relay_module._LOGGER, "DEBUG") as more:
            reader, writer = await self.connect(again)
            await asyncio.wait_for(reader.readexactly(188), 1)
            writer.close()
            await self.until(lambda: not again.busy)
        self.assertEqual(again.last_diagnostics, "")
        self.assertEqual(again.last_detail, "it played")
        self.assertNotIn("secret-test-token", " ".join(logs.output + more.output))
        self.assertFalse(self.guard.locked())

    # --------------------------------- what the owner of a consumer can ask
    async def test_each_live_view_that_is_asked_for_has_a_number(self):
        relay = self.make_relay(view=5, cooldown=0.01)
        self.assertEqual(relay.session_serial, 0)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        second_reader, second_writer = await self.connect(relay)  # joins the same live view
        await asyncio.wait_for(second_reader.readexactly(188), 1)
        self.assertEqual(relay.session_serial, 1)
        writer.close()
        second_writer.close()
        await self.until(lambda: not relay.busy)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertEqual(relay.session_serial, 2)
        self.assertEqual(self.camera.opens, 2)

    async def test_a_live_view_is_active_until_it_ends_and_ending_until_blink_has_been_told(self):
        camera = FakeCamera(stop_request_seconds=0.3)
        relay = self.make_relay(camera, view=5)
        self.assertFalse(relay.active or relay.ending)
        self.assertTrue(await relay.settled(0.01))  # nothing is being closed
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertTrue(relay.active)
        self.assertFalse(relay.ending)
        self.assertIsNone(relay.would_refuse())  # a consumer could join
        self.assertTrue(await relay.settled(0.01))
        writer.close()
        await self.until(lambda: relay.ending)
        self.assertFalse(relay.active)
        self.assertTrue(relay.busy)
        self.assertEqual(relay.would_refuse(), "previous live view is still closing")
        self.assertFalse(await relay.settled(0.05))  # Blink has not been told yet
        self.assertEqual(camera.stop_requests_by_blinkpy, 0)
        self.assertTrue(await relay.settled(2.0))  # waits for it
        self.assertEqual(camera.stop_requests_by_blinkpy, 1)
        self.assertFalse(relay.busy or relay.ending or relay.active)

    async def test_asking_whether_a_consumer_would_be_refused_changes_nothing(self):
        camera = FakeCamera(silent=True)
        relay = self.make_relay(camera, start=0.2, failed_rest=0.4, cooldown=0.01)
        self.assertIsNone(relay.would_refuse())
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.busy)
        # resting after a live view that showed nothing
        for _ in range(3):
            self.assertEqual(relay.would_refuse(), "resting after a live view that did not start")
        self.assertEqual(camera.opens, 1)
        await asyncio.sleep(0.45)
        relay.arm()
        self.assertIsNone(relay.would_refuse())
        self.assertIsNone(relay.would_refuse())  # asking is not using it up
        self.assertEqual(camera.opens, 1)
        # another camera is live
        await self.guard.acquire()
        self.assertEqual(relay.would_refuse(), "another camera is live")
        self.guard.release()
        self.assertIsNone(relay.would_refuse())

    async def test_a_paused_relay_would_serve_whoever_opens_the_camera_anew_and_asking_lifts_nothing(self):
        relay = self.make_relay(view=0.3, cooldown=0.01, quiet=30)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.busy)
        self.assertEqual(relay.last_ended, relay_module.ENDED_LIMIT)
        # Paused until the camera is opened again. Whoever asks first is about to do just that.
        self.assertIsNone(relay.would_refuse())
        self.assertIsNone(relay.would_refuse())
        # The asking has not lifted the pause: a player that only reconnects is still turned away.
        self.assertTrue(await self.refused(relay))
        self.assertEqual(self.camera.opens, 1)
        relay.arm()
        again, _ = await self.connect(relay)
        await asyncio.wait_for(again.readexactly(188), 2)
        self.assertEqual(self.camera.opens, 2)

    async def test_what_a_consumer_would_be_refused_for(self):
        gone = self.make_relay(getter=lambda: None)
        self.assertEqual(gone.would_refuse(), "camera unavailable")
        capped = self.make_relay(daily=0.5, view=5, cooldown=0.01)
        reader, writer = await self.connect(capped)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await asyncio.sleep(0.6)
        await self.until(lambda: not capped.busy)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            self.assertEqual(capped.would_refuse(), "daily allowance used")
        self.assertEqual(capped.would_refuse(), "daily allowance used")
        unsupported = self.make_relay()
        unsupported.unsupported = True
        self.assertEqual(unsupported.would_refuse(), "camera not supported")
        closed = self.make_relay()
        await closed.close()
        self.assertEqual(closed.would_refuse(), "stopped")

    async def test_the_owner_is_told_when_a_consumer_is_turned_away(self):
        told = []
        camera = FakeCamera(silent=True)
        # Leave a real gap between the two gates, even under a loaded CI runner.
        # Previously a 50 ms delay could let both expire before the second check.
        relay = self.make_relay(camera, start=0.2, failed_rest=0.4, quiet=30, cooldown=0.01,
                                on_refused=lambda: told.append(1))
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.busy)
        self.assertEqual(told, [])  # a live view that was tried is not a refusal
        self.assertTrue(relay.resting())
        self.assertTrue(await self.refused(relay))  # the camera rests: turned away at the door
        self.assertEqual(len(told), 1)
        await self.until(lambda: not relay.resting())
        self.assertIsNone(relay.would_refuse())  # explicit reopen would now work
        self.assertTrue(await self.refused(relay))  # automatic reconnect is still refused
        self.assertEqual(len(told), 2)
        self.assertEqual(camera.opens, 1)

    async def test_the_owner_is_told_when_another_camera_is_live(self):
        told = []
        relay = self.make_relay(on_refused=lambda: told.append(1), cooldown=0.01)
        await self.guard.acquire()
        self.assertTrue(await self.refused(relay))
        await self.until(lambda: len(told) == 1)
        self.guard.release()
        self.assertEqual(self.camera.opens, 0)
        # and when the other camera took the lock while this one's consumer waited out the rest
        other_told = []
        waiting = self.make_relay(on_refused=lambda: other_told.append(1), cooldown=0.01)
        waiting._next_start = asyncio.get_running_loop().time() + 0.2  # rests a little
        reader, _ = await self.connect(waiting)
        await asyncio.sleep(0.05)
        await self.guard.acquire()
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
        await self.until(lambda: len(other_told) == 1)
        self.guard.release()
        self.assertEqual(self.camera.opens, 0)

    async def test_a_served_consumer_is_no_refusal_and_a_failing_owner_does_not_break_the_relay(self):
        told = []

        def owner():
            told.append(1)
            raise RuntimeError("secret-test-token")

        escaped = []  # what the event loop was left to deal with
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: escaped.append(context))
        relay = self.make_relay(view=5, cooldown=0.01, on_refused=owner)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        writer.close()
        await self.until(lambda: not relay.busy)
        self.assertEqual(told, [])
        await self.guard.acquire()
        with self.assertLogs(relay_module._LOGGER, "DEBUG") as logs:
            self.assertTrue(await self.refused(relay))
            await self.until(lambda: len(told) == 1)
            await asyncio.sleep(0.05)
        self.guard.release()
        self.assertEqual(escaped, [])  # the owner's fault stayed with the relay
        self.assertIn("refusal not passed on (RuntimeError)", " ".join(logs.output))
        self.assertNotIn("secret-test-token", " ".join(logs.output))
        reader, writer = await self.connect(relay)  # the relay still works
        await asyncio.wait_for(reader.readexactly(188), 1)

    async def test_busy_covers_the_whole_life_of_a_live_view(self):
        camera = FakeCamera(wake_seconds=0.1)
        relay = self.make_relay(camera, view=5)
        self.assertFalse(relay.busy)
        reader, writer = await self.connect(relay)
        await self.until(lambda: camera.opens == 1)
        self.assertTrue(relay.busy)  # being prepared
        await asyncio.wait_for(reader.readexactly(188), 1)
        self.assertTrue(relay.busy)  # running
        writer.close()
        await self.until(lambda: not relay.busy)
        self.assertFalse(relay.live)

    async def test_release_hangs_up_on_viewers_of_a_view_that_is_over(self):
        camera = FakeCamera()
        relay = self.make_relay(camera, view=0.3)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await self.until(lambda: not relay.live and not relay.busy)
        # the view is over, the viewer still connected: its connection is kept open
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(reader.read(), 0.3)  # (reads until the other side hangs up)
        relay.release()
        await asyncio.wait_for(reader.read(), 1)  # now the other side has hung up
        self.assertEqual(camera.opens, 1)
        relay.release()  # with nobody left: nothing to do

    async def test_release_leaves_a_running_view_alone(self):
        camera = FakeCamera()
        relay = self.make_relay(camera, view=5)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        relay.release()
        await asyncio.wait_for(reader.readexactly(188 * 3), 1)
        self.assertTrue(relay.live)

    async def test_a_view_that_goes_as_asked_logs_no_warning(self):
        relay = self.make_relay(view=0.3)
        with self.assertNoLogs(relay_module._LOGGER, "WARNING"):
            reader, writer = await self.connect(relay)
            await asyncio.wait_for(reader.readexactly(188), 1)
            await self.until(lambda: not relay.live)  # viewing time used up
            relay.arm()
            reader, writer = await self.connect(relay)
            await asyncio.wait_for(reader.readexactly(188), 1)
            writer.close()
            await self.until(lambda: not relay.live)  # viewer left

    # --------------------------------------------- Blink is always told to stop
    async def test_stop_is_sent_when_the_viewer_leaves_during_startup(self):
        camera = FakeCamera(delay=0.2)
        relay = self.make_relay(camera)
        _, writer = await self.connect(relay)
        await asyncio.sleep(0.05)
        writer.close()
        await writer.wait_closed()
        await self.until(lambda: camera.opens == 1 and not relay.live and self.own_stops)
        self.assertEqual(self.own_stops, [(camera, camera.stream)])
        self.assertEqual(camera.stop_requests_by_blinkpy, 0)
        self.assertFalse(self.guard.locked())

    async def test_stop_is_sent_when_given_up_while_still_connecting(self):
        camera = FakeCamera(connect_seconds=5.0)
        relay = self.make_relay(camera, start=0.2)
        with self.assertLogs(relay_module._LOGGER, "WARNING"):
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        self.assertEqual(camera.stop_requests_by_blinkpy, 0)  # BlinkPy never got that far
        self.assertEqual(self.own_stops, [(camera, camera.stream)])
        self.assertEqual(relay.last_ended, relay_module.ENDED_FAILED)

    async def test_stop_is_sent_when_the_media_connection_fails(self):
        camera = FakeCamera(feed_error=OSError("secret-test-token"))
        relay = self.make_relay(camera)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        self.assertNotIn("secret-test-token", " ".join(logs.output))
        self.assertEqual(len(self.own_stops), 1)
        self.assertEqual(relay.last_ended, relay_module.ENDED_FAILED)
        self.assertFalse(self.guard.locked())

    async def test_camera_is_released_only_after_blinkpy_sent_its_stop(self):
        camera = FakeCamera(stop_request_seconds=0.3)
        relay = self.make_relay(camera, view=5)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        writer.close()
        await writer.wait_closed()
        await self.until(lambda: not relay.live)
        self.assertEqual(camera.stop_requests_by_blinkpy, 1)
        self.assertFalse(self.guard.locked())

    async def test_unload_during_a_full_length_live_view_is_prompt(self):
        # The shipped limits, not shortened ones: unloading must not wait for them.
        relay = self.make_relay(start=20.0, view=30.0)
        url = urlsplit(await relay.url())
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        loop = asyncio.get_running_loop()
        began = loop.time()
        await relay.close()
        self.assertLess(loop.time() - began, 2.0)
        self.assertEqual(self.camera.stop_requests_by_blinkpy, 1)
        self.assertFalse(self.guard.locked())
        self.assertEqual((await self.drain(reader))[1], True)
        with self.assertRaises(OSError):
            await asyncio.open_connection(url.hostname, url.port)

    async def test_unload_waits_for_blinkpys_stop_request(self):
        camera = FakeCamera(stop_request_seconds=0.3)
        relay = self.make_relay(camera, start=20.0, view=30.0)
        reader, _ = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        await relay.close()
        self.assertEqual(camera.stop_requests_by_blinkpy, 1)

    async def test_unload_during_cleanup_does_not_abort_the_stop_request(self):
        camera = FakeCamera(stop_request_seconds=0.3)
        relay = self.make_relay(camera, view=5)
        reader, writer = await self.connect(relay)
        await asyncio.wait_for(reader.readexactly(188), 1)
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.1)  # the session is now waiting for BlinkPy's stop request
        self.assertEqual(camera.stop_requests_by_blinkpy, 0)
        await relay.close()
        self.assertEqual(camera.stop_requests_by_blinkpy, 1)

    async def test_error_does_not_log_sensitive_message(self):
        camera = FakeCamera(answers=[ValueError("secret-test-token")])
        relay = self.make_relay(camera)
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            await self.connect(relay)
            await self.until(lambda: camera.opens == 1 and not relay.live)
        self.assertNotIn("secret-test-token", " ".join(logs.output))
        self.assertFalse(self.guard.locked())


if __name__ == "__main__":
    unittest.main()
