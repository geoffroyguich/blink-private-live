"""Tests for live.py: the live stream this integration uses instead of BlinkPy 0.25.9's.

They need BlinkPy (any of 0.25.9, 0.26.x, 0.27.x), which every Home Assistant with
the Blink integration has: no Home Assistant, no Blink account, no network. A
local server stands in for Blink's video server.

* LiveTests speak Blink's framing over plain TCP, with the certificate check off.
* IdentityTests use real TLS, with certificates made on the spot, to test what is
  sent to a server depending on who it can prove to be. They also need the
  ``cryptography`` package (part of every Home Assistant) and are skipped without.
"""

import asyncio
import datetime
import functools
import hashlib
import importlib
import ipaddress
import logging
import socket
import ssl
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

try:
    from blinkpy import api as blink_api
except ImportError:  # pragma: no cover - only without BlinkPy installed
    blink_api = None

x509 = None
if blink_api is not None:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except Exception:  # pragma: no cover - only without a working cryptography package
        x509 = None

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components/blink_private_live"

if blink_api is not None:
    # relay.py and live.py without the package's __init__.py, which needs Home Assistant.
    _package = types.ModuleType("private_live_under_test")
    _package.__path__ = [str(COMPONENT)]
    sys.modules["private_live_under_test"] = _package
    relay_module = importlib.import_module("private_live_under_test.relay")
    live = importlib.import_module("private_live_under_test.live")

TOKEN = "lv-Tok3n_0123456789abc"  # 22 characters, like Blink's
SERIAL = "G8T1LAB000000042"
PACKET = b"\x47" + bytes(187)  # one MPEG-TS packet
REAL_OPEN = asyncio.open_connection
# Things a server could put into a message, and that must never be repeated.
PRIVATE = ("tok-SECRET-9f8e7d6c", "ACCT-4455667788", "198.51.100.23", "media-7.relay.example.net")
SERVER_TEXT = (
    f"Live view failed for account {PRIVATE[1]} with token {PRIVATE[0]} "
    f"at {PRIVATE[2]} via {PRIVATE[3]}"
)


def frame(payload: bytes, kind: int = 0, sequence: int = 0) -> bytes:
    return bytes([kind]) + sequence.to_bytes(4, "big") + len(payload).to_bytes(4, "big") + payload


def expected_sign_in(token: str, connection: str, client_id: int = 208) -> bytes:
    """The 122-byte packet as BlinkPy's protocol notes (API.md, 0.26+) describe it."""
    def field(text: str, size: int) -> bytes:
        return size.to_bytes(4, "big") + text.encode()[:size].ljust(size, b"\x00")

    return (
        b"\x00\x00\x00\x28" + field(SERIAL, 16) + client_id.to_bytes(4, "big") + b"\x01\x08"
        + field(token, 64) + field(connection, 16) + b"\x00\x00\x00\x01"
    )


class VideoServer:
    """Blink's video server, as far as a client can tell."""

    def __init__(self, tls=None):
        self.tls = tls  # an ssl.SSLContext for a TLS server; None for plain TCP
        self.sign_in = None
        self.per_connection = []  # everything received, one bytearray per connection
        self.behaviour = "play"
        self.received = bytearray()  # what the client sent after signing in
        self.closed_by_client = asyncio.Event()
        self.told_to_stop = asyncio.Event()  # the "done" request arrived: video stops
        self.server = None
        self.port = 0

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=self.tls)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.server.close()

    async def _serve(self, reader, writer):
        box = bytearray()
        self.per_connection.append(box)
        try:
            try:
                box += await reader.readexactly(122)
            except asyncio.IncompleteReadError as short:
                box += short.partial
                return
            self.sign_in = bytes(box)
            if self.behaviour == "reset":
                await asyncio.sleep(0.05)
                writer.get_extra_info("socket").setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
                writer.transport.abort()
                return
            if self.behaviour == "close":
                return
            replies = {
                "rtsp": b"RTSP/1.0 400 Bad Request\r\nCSeq: 1\r\nServer: " + PRIVATE[3].encode() + b"\r\n\r\n",
                "http": b"HTTP/1.1 403 Forbidden\r\nX-Account: " + PRIVATE[1].encode() + b"\r\n\r\n",
                "text": b"go away, " + PRIVATE[0].encode() + b" is not welcome here\n",
                "short": b"nope",
                "binary": bytes([0xFF]) * 9 + PRIVATE[0].encode(),
                "cut": b"\x00" + bytes(4) + (188).to_bytes(4, "big") + PACKET[:50],
            }
            if self.behaviour in replies:
                writer.write(replies[self.behaviour])
                await writer.drain()
                return
            if self.behaviour == "accept":
                writer.write(frame(b"", 0x06))  # "sign-in accepted"
                await writer.drain()
            if self.behaviour == "kinds":
                for kind in range(0x20, 0x2F):  # fifteen message types nobody has a name for
                    writer.write(frame(b"", kind))
                await writer.drain()
            if self.behaviour == "silent":
                await reader.read()
                return
            if self.behaviour == "oversized":
                writer.write(b"\x00" + bytes(4) + (64 << 20).to_bytes(4, "big") + PACKET)
                await writer.drain()
                await reader.read()
                return
            if self.behaviour == "mixed":
                writer.write(frame(b"", 0x0A))  # empty frame
                writer.write(frame(b"\x01\x02\x03", 0x12))  # not video
                writer.write(frame(b"\x00" * 188))  # video type, but not MPEG-TS
                await writer.drain()
            sequence = 0
            while not self.told_to_stop.is_set():
                data = frame(PACKET, sequence=sequence)
                if self.behaviour == "split" and sequence % 3 == 1:
                    # the 9-byte header and 114 bytes now, the other 74 a moment later
                    writer.write(data[: 9 + 114])
                    await writer.drain()
                    await asyncio.sleep(0.02)
                    writer.write(data[9 + 114 :])
                else:
                    writer.write(data)
                await writer.drain()
                sequence += 1
                if self.behaviour == "drop" and sequence == 20:
                    return
                try:
                    more = await asyncio.wait_for(reader.read(4096), 0.005)
                except asyncio.TimeoutError:
                    continue
                if not more:
                    return
                self.received += more
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            self.closed_by_client.set()
            if not writer.is_closing():
                writer.close()


class FakeHttpAnswer:
    def __init__(self, status):
        self.status = status
        self.released = False

    def release(self):
        self.released = True


class LiveCase(unittest.IsolatedAsyncioTestCase):
    """A stand-in for Blink's API and video server, and helpers to open a live view."""

    tls = None  # set by subclasses that want a TLS video server
    check = "off"  # the certificate check used by start() unless a test says otherwise

    async def asyncSetUp(self):
        self.video = VideoServer(self.tls)
        await self.video.start()
        self.done_calls = []
        self.done_status = 404  # what Blink answers once the live view is over
        self.done_answers = []  # or: one answer per closing request, in turn (None = no reply, "hang")
        self.status_calls = 0
        self.status_answers = []  # successive answers ("hang" = none ever); then "running" for ever
        self.liveview_calls = 0
        self.events = []  # the requests to Blink's API, in the order they were made
        self.answer = {
            "command_id": 990011, "polling_interval": 15, "duration": 300, "type": "lv",
            "server": f"immis://127.0.0.1:{self.video.port}/conn4711__IMDS_lab?client_id=208",
            "liveview_token": TOKEN,
        }
        # The account's own sign-in tokens are within reach of the code and must not be used.
        auth = SimpleNamespace(token="ACCOUNT-ACCESS-TOKEN", refresh_token="ACCOUNT-REFRESH-TOKEN")
        blink = SimpleNamespace(urls=SimpleNamespace(base_url="https://rest.invalid"), auth=auth)
        self.camera = SimpleNamespace(
            name="Garden", serial=SERIAL, camera_id="77", network_id="4242", camera_type="",
            product_type="catalina", sync=SimpleNamespace(blink=blink, network_id="4242"),
        )

        async def request_camera_liveview(blink, network, camera_id, camera_type="", **kwargs):
            self.liveview_calls += 1
            self.events.append("liveview")
            return self.answer

        async def request_command_status(blink, network, command_id):
            self.status_calls += 1
            self.events.append("status")
            if self.status_answers:
                answer = self.status_answers.pop(0)
                if isinstance(answer, BaseException):
                    raise answer
                if answer == "hang":
                    await asyncio.sleep(60)  # Blink never answers
                return answer
            return {"status_code": 908, "commands": [{"id": command_id, "state_condition": "running"}]}

        async def http_post(blink, url, is_retry=False, data=None, json=True, timeout=10, **kwargs):
            await asyncio.sleep(0.01)
            self.done_calls.append((url, json))
            self.events.append("done")
            status = self.done_answers.pop(0) if self.done_answers else self.done_status
            if status == "hang":
                await asyncio.sleep(60)  # Blink never answers
            if status is None:
                return None  # BlinkPy returns nothing after a connection error
            # A server that honours the request stops the video. A stop request that
            # is sent too early therefore shows as a view that ends.
            self.video.told_to_stop.set()
            return FakeHttpAnswer(status)

        patches = [
            mock.patch.object(blink_api, "request_camera_liveview", request_camera_liveview),
            mock.patch.object(blink_api, "request_command_status", request_command_status),
            mock.patch.object(blink_api, "http_post", http_post),
            mock.patch.object(live, "DONE_RETRY_PAUSE", 0.02),  # the pause before the second closing request
        ]
        if self.tls is None:
            async def plain_open(host=None, port=None, **kwargs):
                kwargs.pop("ssl", None)  # this stand-in server speaks plain TCP
                kwargs.pop("ssl_handshake_timeout", None)
                return await REAL_OPEN(host, port, **kwargs)

            patches.append(mock.patch.object(asyncio, "open_connection", plain_open))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        self.consumers = []
        self.local = await asyncio.start_server(self._consumer_arrived, "127.0.0.1", 0)
        self.tasks = []
        self.writers = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for writer in self.writers:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
        self.local.close()
        await self.video.stop()

    async def connect(self, port):
        reader, writer = await REAL_OPEN("127.0.0.1", port)
        self.writers.append(writer)
        return reader, writer

    def _consumer_arrived(self, reader, writer):
        self.consumers.append((reader, writer))

    async def consumer(self, stream):
        """Attach one local consumer to the stream, as the relay does. Returns its reading end."""
        reader, writer = await self.connect(self.local.sockets[0].getsockname()[1])
        while not self.consumers:
            await asyncio.sleep(0.005)
        server_reader, server_writer = self.consumers.pop()
        self.writers.append(server_writer)
        self.tasks.append(asyncio.create_task(stream.join(server_reader, server_writer)))
        await asyncio.sleep(0)
        return reader, writer

    async def open(self, **kwargs):
        kwargs.setdefault("check", self.check)
        return await live.open_live_stream(self.camera, **kwargs)

    async def start(self, poll_seconds=None, **kwargs):
        stream = await self.open(**kwargs)
        if poll_seconds is not None:
            stream._poll_seconds = lambda: poll_seconds
        reader, writer = await self.consumer(stream)
        feed = asyncio.create_task(stream.feed())
        self.tasks.append(feed)
        return stream, feed, reader, writer

    def relay_for(self, **limits):
        guard = asyncio.Lock()
        relay = relay_module.LocalLiveRelay(
            lambda: self.camera, guard, start_seconds=limits.get("start", 3.0),
            view_seconds=limits.get("view", 3.0), cooldown_seconds=0.05, rearm_quiet_seconds=30.0,
            name="Garden", open_stream=functools.partial(live.open_live_stream, check=self.check),
            send_stop=live.tell_blink_done, describe=live.describe, diagnose=live.diagnose,
        )
        self.addAsyncCleanup(relay.close)
        return relay, guard

    def token_field(self, answer, **kwargs):
        """What a stream built from this answer would put into the token field of the sign-in."""
        stream = live.PrivateLiveStream(self.camera, answer, check="off", **kwargs)
        return bytes(stream.get_auth_header()[34:98]).rstrip(b"\x00").decode(), stream


@unittest.skipIf(blink_api is None, "BlinkPy is not installed")
class LiveTests(LiveCase):
    # ------------------------------------------------------------- sign-in
    async def test_sign_in_packet_carries_the_token(self):
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        self.assertEqual(self.video.sign_in, expected_sign_in(TOKEN, "conn4711"))
        self.assertIn("signed in with the live-view token", live.describe(stream))

    async def test_without_a_token_from_blink_the_field_stays_empty(self):
        del self.answer["liveview_token"]
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        self.assertEqual(self.video.sign_in, expected_sign_in("", "conn4711"))
        self.assertIn("without a token (Blink sent none)", live.describe(stream))

    async def test_the_token_can_be_switched_off(self):
        stream, feed, reader, _ = await self.start(send_token=False)
        await asyncio.wait_for(reader.readexactly(188), 2)
        self.assertEqual(self.video.sign_in, expected_sign_in("", "conn4711"))
        self.assertIn("SEND_LIVEVIEW_TOKEN is off", live.describe(stream))

    async def test_an_overlong_token_is_cut_to_the_field(self):
        self.answer["liveview_token"] = "x" * 80
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        self.assertEqual(self.video.sign_in, expected_sign_in("x" * 64, "conn4711"))

    async def test_the_token_is_found_under_each_name_blinkpy_knows(self):
        base = {k: v for k, v in self.answer.items() if k != "liveview_token"}
        for name, value in (("liveview_token", "tok-A-111"), ("liveViewToken", "tok-B-222"), ("token", "tok-C-333")):
            with self.subTest(field=name):
                sent, stream = self.token_field({**base, name: value})
                self.assertEqual(sent, value)
                self.assertEqual(stream.liveview_token, value)  # BlinkPy 0.26+ reads it from here

    async def test_blinkpys_order_decides_between_several_token_fields(self):
        base = {k: v for k, v in self.answer.items() if k != "liveview_token"}
        both = {**base, "token": "tok-C-333", "liveViewToken": "tok-B-222", "liveview_token": "tok-A-111"}
        self.assertEqual(self.token_field(both)[0], "tok-A-111")
        self.assertEqual(self.token_field({**base, "token": "tok-C-333", "liveViewToken": "tok-B-222"})[0], "tok-B-222")
        self.assertEqual(self.token_field({**base, "liveview_token": None, "token": "tok-C-333"})[0], "tok-C-333")

    async def test_no_account_token_is_ever_put_into_the_sign_in(self):
        answer = {k: v for k, v in self.answer.items() if k != "liveview_token"}
        answer.update(access_token="ACCOUNT-ACCESS-TOKEN", refresh_token="ACCOUNT-REFRESH-TOKEN",
                      auth_token="ACCOUNT-AUTH-TOKEN", accessToken="ACCOUNT-ACCESS-TOKEN")
        sent, stream = self.token_field(answer)
        self.assertEqual(sent, "")
        self.assertNotIn(b"ACCOUNT", bytes(stream.get_auth_header()))

    async def test_a_token_that_is_not_usable_text_is_left_out(self):
        base = {k: v for k, v in self.answer.items() if k != "liveview_token"}
        for value in (12345, 3.5, True, {"value": "x"}, ["x"], b"bytes", "", "   "):
            with self.subTest(value=value):
                sent, stream = self.token_field({**base, "liveview_token": value})
                self.assertEqual(sent, "")
                self.assertIsNone(stream.liveview_token)
                stream._pl.signed_in = "empty"
                stream._pl.opened = 0.0
                self.assertIn("was not usable text", live.describe(stream))

    # --------------------------------------------- Blink's answer, as given
    async def test_a_missing_polling_interval_gets_a_default(self):
        del self.answer["polling_interval"]  # BlinkPy 0.25.9 fails on this with a KeyError
        stream = await self.open()
        self.assertEqual(stream._poll_seconds(), 15.0)
        self.assertEqual(self.done_calls, [])

    async def test_an_unusable_polling_interval_gets_a_default(self):
        for value in (0, -3, "soon", None, True):
            with self.subTest(value=value):
                self.answer["polling_interval"] = value
                self.assertEqual((await self.open())._poll_seconds(), 15.0)

    async def test_the_other_spellings_of_blinks_answer_are_understood(self):
        del self.answer["polling_interval"], self.answer["command_id"]
        self.answer.update(pollingIntervalInSeconds=7, commandId=551177)
        stream = await self.open()
        self.assertEqual(stream._poll_seconds(), 7.0)
        self.assertEqual(stream.command_id, 551177)

    async def test_an_answer_that_cannot_be_used_does_not_leave_the_camera_running(self):
        class Unusable:
            def __init__(self, *args, **kwargs):
                raise KeyError(PRIVATE[0])

        with mock.patch.object(live, "PrivateLiveStream", Unusable):
            with self.assertRaises(relay_module.StreamFailed) as raised:
                await self.open()
        self.assertEqual(str(raised.exception), "Blink's answer could not be used (KeyError)")
        self.assertEqual(len(self.done_calls), 1)
        self.assertIn("/command/990011/done/", self.done_calls[0][0])

    # ---------------------------------------------------------------- video
    async def test_video_split_in_transit_is_put_together_again(self):
        self.video.behaviour = "split"
        stream, feed, reader, _ = await self.start()
        data = await asyncio.wait_for(reader.readexactly(188 * 30), 3)
        self.assertEqual(data, PACKET * 30)
        self.assertFalse(feed.done())  # BlinkPy 0.25.9 gave up at the first short read

    async def test_only_mpeg_ts_video_is_passed_on(self):
        self.video.behaviour = "mixed"
        stream, feed, reader, _ = await self.start()
        data = await asyncio.wait_for(reader.readexactly(188 * 5), 3)
        self.assertEqual(data, PACKET * 5)

    async def test_keep_alive_is_sent_to_blink(self):
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        await asyncio.sleep(0.1)
        self.assertEqual(self.video.received[:9], b"\x0a\x00\x00\x00\x01\x00\x00\x00\x00")  # BlinkPy's keep-alive

    async def test_a_frame_of_absurd_size_ends_the_stream(self):
        self.video.behaviour = "oversized"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 3)
        self.assertIn("does not understand", live.describe(stream))

    # ------------------------------------------------- when Blink hangs up
    async def test_a_reset_after_sign_in_ends_the_stream_at_once(self):
        self.video.behaviour = "reset"
        loop = asyncio.get_running_loop()
        began = loop.time()
        stream, feed, reader, _ = await self.start()
        with self.assertNoLogs(logging.getLogger("blinkpy"), "WARNING"):
            await asyncio.wait_for(feed, 5)  # BlinkPy 0.25.9: up to 15 s, and a traceback
        self.assertLess(loop.time() - began, 2.5)
        text = live.describe(stream)
        self.assertRegex(text, r"Blink's video server reset the connection \d\.\d s after sign-in, before any video")
        self.assertEqual(len(self.done_calls), 1)

    async def test_when_blink_ends_the_video_blink_is_told_without_delay(self):
        # BlinkPy's keep-alive loop notices a closed connection at its next turn, up to a
        # second later. The closing request must not wait for that.
        self.video.behaviour = "drop"
        loop = asyncio.get_running_loop()
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(self.video.closed_by_client.wait(), 3)  # the server has dropped the view
        dropped = loop.time()
        await asyncio.wait_for(feed, 3)
        self.assertLess(loop.time() - dropped, 0.4)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_fault_in_the_video_loop_is_not_swallowed(self):
        stream = await self.open()

        async def broken():
            stream.target_writer.close()  # as the real loop does on its way out
            raise RuntimeError(PRIVATE[0])

        stream.recv = broken
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(stream.feed(), 5)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_close_after_sign_in_is_reported_as_such(self):
        self.video.behaviour = "close"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        self.assertIn("closed the connection", live.describe(stream))
        self.assertIn("before any video", live.describe(stream))

    async def test_a_drop_during_video_says_how_far_it_got(self):
        self.video.behaviour = "drop"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        text = live.describe(stream)
        self.assertIn("first video", text)
        self.assertIn("then Blink's video server closed the connection", text)

    async def test_stopping_here_is_not_blamed_on_blink(self):
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        text = live.describe(stream)
        self.assertNotIn("Blink's video server closed", text)
        self.assertNotIn("reset", text)
        await asyncio.wait_for(self.video.closed_by_client.wait(), 2)

    # ---------------------------------------------- telling Blink it is over
    async def test_the_404_blink_gives_is_recorded_and_is_not_an_error(self):
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        with self.assertNoLogs(live._LOGGER, "WARNING"):
            stream.stop()
            await asyncio.wait_for(feed, 5)
        self.assertEqual(len(self.done_calls), 1)
        url, as_json = self.done_calls[0]
        self.assertEqual(url, "https://rest.invalid/network/4242/command/990011/done/")
        self.assertFalse(as_json)  # the raw answer, so that a 404 is not turned into an error
        self.assertIn("closing request answered HTTP 404", live.describe(stream))

    async def test_any_other_answer_is_worth_a_warning(self):
        self.done_status = 500
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        with self.assertLogs(live._LOGGER, "WARNING") as logs:
            stream.stop()
            await asyncio.wait_for(feed, 5)
        self.assertIn("500", " ".join(logs.output))
        self.assertIn("closing request answered HTTP 500", live.describe(stream))

    async def test_blink_is_told_once_however_often_it_is_asked(self):
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        await asyncio.gather(*(live.tell_blink_done(self.camera, stream) for _ in range(3)))
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_closing_request_without_reply_is_made_once_more_by_the_teardown_itself(self):
        self.done_status = None  # no reply at all
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        stream.stop()
        await asyncio.wait_for(feed, 5)  # nobody else calls anything: the teardown owns the retry
        self.assertEqual(len(self.done_calls), live.MAX_DONE_ATTEMPTS)
        self.assertEqual(live.MAX_DONE_ATTEMPTS, 2)
        self.assertIn("closing request got no reply (asked twice)", live.describe(stream))
        self.assertNotIn("closing request answered", live.describe(stream))
        for _ in range(5):  # and however often anything else asks, that was all
            await live.tell_blink_done(self.camera, stream)
        self.assertEqual(len(self.done_calls), 2)

    async def test_a_reply_to_the_second_closing_request_settles_it(self):
        self.done_answers = [None, 200]
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        await live.tell_blink_done(self.camera, stream)
        self.assertEqual(len(self.done_calls), 2)
        self.assertIn("closing request answered HTTP 200", live.describe(stream))

    async def test_a_closing_request_that_is_answered_is_never_repeated(self):
        for status in (200, 204, 404, 500, 503):
            with self.subTest(status=status):
                self.done_calls.clear()
                self.video.told_to_stop.clear()
                self.done_status = status
                stream, feed, reader, _ = await self.start()
                await asyncio.wait_for(reader.readexactly(188), 2)
                stream.stop()
                with self.assertLogs(live._LOGGER, "DEBUG"):
                    await asyncio.wait_for(feed, 5)
                await live.tell_blink_done(self.camera, stream)
                self.assertEqual(len(self.done_calls), 1)

    async def test_a_closing_request_that_hangs_is_given_up_and_made_once_more(self):
        self.done_status = "hang"
        loop = asyncio.get_running_loop()
        with mock.patch.object(live, "DONE_SECONDS", 0.2):
            stream, feed, reader, _ = await self.start()
            await asyncio.wait_for(reader.readexactly(188), 2)
            began = loop.time()
            stream.stop()
            await asyncio.wait_for(feed, 5)
        self.assertEqual(len(self.done_calls), 2)
        self.assertLess(loop.time() - began, 1.5)  # two attempts of 0.2 s, not two of 60 s
        self.assertIn("closing request got no reply (asked twice)", live.describe(stream))

    async def test_the_closing_requests_fit_into_the_time_the_relay_allows_for_a_clean_up(self):
        worst = live.MAX_DONE_ATTEMPTS * live.DONE_SECONDS + 0.5  # the shipped pause is 0.5 s
        self.assertLess(worst, relay_module.STOP_GRACE_SECONDS)

    async def test_a_viewer_who_leaves_costs_one_closing_request_when_blink_answers(self):
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        reader, writer = await self.connect(port)
        await asyncio.wait_for(reader.readexactly(188), 3)
        writer.close()
        for _ in range(300):
            if not relay.busy:
                break
            await asyncio.sleep(0.01)
        await relay.close()
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_viewer_who_leaves_costs_two_closing_requests_when_blink_does_not_answer(self):
        # The reviewer's measurement: a normal close, no HTTP reply, relay shut down afterwards.
        self.done_status = None
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        reader, writer = await self.connect(port)
        await asyncio.wait_for(reader.readexactly(188), 3)
        writer.close()
        for _ in range(300):
            if not relay.busy:
                break
            await asyncio.sleep(0.01)
        await relay.close()
        self.assertEqual(len(self.done_calls), 2)  # one bounded retry, and no third
        self.assertIn("closing request got no reply (asked twice)", relay.last_detail)
        self.assertFalse(guard.locked())

    # ------------------------------------------- an answer without a command
    async def test_without_a_command_number_nothing_is_started_and_no_stop_is_claimed(self):
        del self.answer["command_id"]
        with self.assertRaises(relay_module.StreamFailed) as raised:
            await self.open()
        self.assertEqual(
            str(raised.exception),
            "Blink's answer named no usable command number, so the live view could not have been "
            "ended on request; it was not started here, and no closing request could be made",
        )
        await asyncio.sleep(0.05)
        self.assertEqual(self.video.per_connection, [])  # the video server was never contacted
        self.assertEqual(self.done_calls, [])

    async def test_a_command_number_that_is_not_a_plain_number_is_not_used(self):
        for value in ("12/../../account", "12?x=1", "12 ", "", "abc", "١٢", -1, 1.5, True, None, ["1"], {"id": 1},
                      "1" * 21):
            with self.subTest(value=value):
                self.answer["command_id"] = value
                with self.assertRaises(relay_module.StreamFailed):
                    await self.open()
        self.assertEqual(self.done_calls, [])  # nothing was put into the address of a request
        self.answer["command_id"] = "990011"  # a number written as text is a number
        stream = await self.open()
        self.assertEqual(stream.command_id, 990011)

    async def test_the_relay_does_not_play_a_live_view_it_could_not_end(self):
        # The reviewer's measurement: before, 188 bytes of video and no way to send a stop.
        del self.answer["command_id"]
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, _ = await self.connect(port)
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b"")
            for _ in range(300):
                if not relay.busy:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(len(logs.records), 2)  # how it went, and what Blink's answer looked like
        self.assertIn("(could not start): Blink's answer named no usable command number", logs.output[0])
        self.assertIn("answer: server, liveview_token of 22 characters, polling_interval 15, duration 300, type lv; ",
                      logs.output[1])
        self.assertIn("video server: not contacted", relay.last_diagnostics)
        # No closing request is claimed, since none could be made.
        self.assertNotIn("closing request answered", relay.last_detail)
        self.assertNotIn("closing request got no reply", relay.last_detail)
        self.assertEqual(self.liveview_calls, 1)  # not asked again either
        self.assertEqual(self.video.per_connection, [])
        self.assertEqual(self.done_calls, [])
        self.assertFalse(guard.locked())

    async def test_cancelled_before_its_loops_ever_ran_it_still_tells_blink(self):
        stream = await self.open()
        real_auth = stream.auth

        async def auth_then_cancel():
            await real_auth()
            asyncio.current_task().cancel()  # lands before recv/send/poll take their first step

        stream.auth = auth_then_cancel
        feed = asyncio.create_task(stream.feed())
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(feed, 5)
        self.assertEqual(self.status_calls, 0)
        self.assertEqual(len(self.done_calls), 1)

    async def test_cancelled_while_still_connecting_it_tells_blink_once(self):
        stream = await self.open()
        connecting = asyncio.Event()

        async def slow_auth():
            connecting.set()
            await asyncio.sleep(30)

        stream.auth = slow_auth
        feed = asyncio.create_task(stream.feed())
        await connecting.wait()
        feed.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(feed, 5)
        self.assertEqual(len(self.done_calls), 1)

    async def test_cancelling_a_running_stream_tells_blink_once(self):
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(reader.readexactly(188), 2)
        feed.cancel()
        await asyncio.gather(feed, return_exceptions=True)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_server_that_cannot_be_reached_raises_and_tells_blink(self):
        await self.video.stop()
        self.video.server.close()
        await self.video.server.wait_closed()
        stream = await self.open()
        with self.assertRaises(OSError):
            await asyncio.wait_for(stream.feed(), 5)
        self.assertEqual(len(self.done_calls), 1)
        self.assertIn("was not reached", live.describe(stream))

    # ------------------------------ the stop request belongs to the teardown
    async def test_a_passing_status_error_does_not_tell_blink_the_view_is_over(self):
        stream, feed, reader, _ = await self.start(poll_seconds=0.05)
        await asyncio.wait_for(reader.readexactly(188 * 3), 2)
        self.status_answers = [{"status_code": 523, "status_msg": "Live view failed"}]
        await asyncio.sleep(0.3)
        # BlinkPy (every version) has sent "done" by now, and a server that honours it
        # (this one does) has stopped the video.
        self.assertEqual(self.done_calls, [])
        self.assertFalse(feed.done())
        await asyncio.wait_for(reader.readexactly(188 * 3), 2)  # still playing
        self.assertGreaterEqual(self.status_calls, 4)  # and still asking
        self.assertNotIn("Blink reported", live.describe(stream))  # the next answer was fine again
        stream.stop()  # the viewer closes
        await asyncio.wait_for(feed, 5)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_status_question_that_times_out_or_fails_changes_nothing(self):
        stream, feed, reader, _ = await self.start(poll_seconds=0.05)
        await asyncio.wait_for(reader.readexactly(188 * 3), 2)
        self.status_answers = [TimeoutError(), None, RuntimeError(PRIVATE[0]), None]
        with self.assertNoLogs(live._LOGGER, "WARNING"):
            await asyncio.sleep(0.4)
            self.assertEqual(self.done_calls, [])
            self.assertFalse(feed.done())
            await asyncio.wait_for(reader.readexactly(188 * 3), 2)
            self.assertGreaterEqual(self.status_calls, 6)
            stream.stop()
            await asyncio.wait_for(feed, 5)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_lasting_failure_report_stays_in_the_report_but_ends_nothing(self):
        self.video.behaviour = "silent"
        self.status_answers = [{"status_code": 523, "status_msg": SERVER_TEXT, "commands": []}] * 50
        stream, feed, reader, _ = await self.start(poll_seconds=0.05)
        await asyncio.sleep(0.3)
        self.assertFalse(feed.done())  # the relay's own limits decide when to give up
        self.assertEqual(self.done_calls, [])
        stream.stop()
        await asyncio.wait_for(feed, 5)
        text = live.describe(stream)
        self.assertTrue(text.startswith("Blink reported code 523; "), text)
        self.assertIn("kept the connection open but had sent no video", text)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_command_blink_reports_finished_is_not_asked_about_again(self):
        stream, feed, reader, _ = await self.start(poll_seconds=0.05)
        await asyncio.wait_for(reader.readexactly(188 * 3), 2)
        asked = self.status_calls
        self.status_answers = [{"status_code": 908, "commands": [{"id": 990011, "state_condition": "done"}]}]
        await asyncio.sleep(0.3)
        self.assertEqual(self.status_calls, asked + 1)
        self.assertEqual(self.done_calls, [])  # the video connection ends in its own time
        self.assertFalse(feed.done())
        await asyncio.wait_for(reader.readexactly(188), 2)

    # --------------------------------------------------------------- status
    async def test_status_polling_stops_with_the_video_connection(self):
        self.video.behaviour = "drop"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)  # not the 15 s of the polling interval
        self.assertEqual(self.status_calls, 1)

    async def test_an_unanswered_status_question_is_asked_again(self):
        self.status_answers = [None, None]
        stream, feed, reader, _ = await self.start(poll_seconds=0.05)
        await asyncio.wait_for(reader.readexactly(188 * 3), 2)
        await asyncio.sleep(0.3)
        self.assertGreaterEqual(self.status_calls, 3)
        self.assertFalse(feed.done())

    # ------------------------------------------------- what Blink can answer
    async def test_an_older_transport_is_refused_and_the_camera_called_off(self):
        self.answer["server"] = "rtsps://198.51.100.7:443/secret-path?client_id=208&blinkRTSP=true"
        with self.assertRaises(relay_module.StreamUnsupported) as raised:
            await self.open()
        self.assertEqual(str(raised.exception), "rtsps")
        self.assertEqual(len(self.done_calls), 1)  # BlinkPy 0.25.9 leaves that camera running
        self.assertIn("/command/990011/done/", self.done_calls[0][0])

    async def test_a_transport_with_an_unknown_name_is_not_named(self):
        self.answer["server"] = f"{PRIVATE[0].lower()}://198.51.100.7:443/x"
        with self.assertRaises(relay_module.StreamUnsupported) as raised:
            await self.open()
        self.assertEqual(str(raised.exception), "another transport")

    async def test_a_busy_answer_is_refused_with_blinks_code_and_none_of_its_words(self):
        self.answer = {"message": SERVER_TEXT, "code": 307}
        with self.assertRaises(relay_module.StreamRefused) as raised:
            await self.open()
        self.assertEqual(str(raised.exception), "code 307")
        self.assertEqual(self.done_calls, [])

    async def test_a_code_that_is_not_a_small_number_is_not_repeated(self):
        for code in (PRIVATE[1], "4455667788", 4455667788, -1, 12.5, True, None, {"n": 1}):
            with self.subTest(code=code):
                self.answer = {"message": "x", "code": code}
                with self.assertRaises(relay_module.StreamRefused) as raised:
                    await self.open()
                self.assertEqual(str(raised.exception), "no code given")

    async def test_a_refusal_that_names_a_command_calls_it_off(self):
        self.answer = {"message": "x", "code": 307, "command_id": 990011}
        with self.assertRaises(relay_module.StreamRefused):
            await self.open()
        self.assertEqual(len(self.done_calls), 1)

    async def test_no_answer_at_all_is_refused(self):
        self.answer = None
        with self.assertRaises(relay_module.StreamRefused):
            await self.open()

    # ------------------------------------------------------------ reporting
    async def test_the_report_holds_no_token_address_serial_or_id(self):
        self.video.behaviour = "drop"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        text = live.describe(stream)
        for secret in (TOKEN, SERIAL, "127.0.0.1", str(self.video.port), "conn4711", "990011", "4242"):
            self.assertNotIn(secret, text)
        self.assertIn("camera model catalina", text)
        self.assertEqual(live.describe(object()), "")

    async def test_a_view_turned_away_at_sign_in_reports_sizes_not_values(self):
        self.video.behaviour = "reset"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        text = live.describe(stream)
        self.assertIn("sign-in sizes: serial 16, connection id 8, client id yes, token 22 characters", text)
        for secret in (TOKEN, SERIAL, "127.0.0.1", str(self.video.port), "conn4711", "990011", "4242"):
            self.assertNotIn(secret, text)

    async def test_a_model_name_that_is_not_a_known_one_is_not_repeated(self):
        self.assertEqual(live.model_name(self.camera), "catalina")
        for name, shown in (("white", "white"), ("XT2", "xt2"), (PRIVATE[0], "unlisted"), ("", None), (None, None), (7, None)):
            with self.subTest(name=name):
                self.camera.product_type = name
                self.assertEqual(live.model_name(self.camera), shown)

    async def test_the_certificate_that_ships_is_recognised_and_a_changed_one_is_not(self):
        # With the values as shipped (nothing replaced for the test). A real server also
        # has to prove in the TLS handshake that it holds the key; that part is in IdentityTests.
        shipped = live.BLINK_CERTIFICATE_DER
        self.assertEqual(len(shipped), 1037)
        presented = SimpleNamespace(getpeercert=lambda binary_form: shipped)
        self.assertEqual(live._judge(presented), ("Blink's own certificate", None))
        changed = shipped[:-1] + bytes([shipped[-1] ^ 1])
        proved, why_not = live._judge(SimpleNamespace(getpeercert=lambda binary_form: changed))
        self.assertIsNone(proved)
        self.assertRegex(why_not, r"^it did not present one of the certificates listed for Blink's app, "
                                  r"but one whose SHA-256 begins [0-9a-f]{16}$")

    async def test_blinks_certificate_counts_only_while_it_is_in_date(self):
        presented = SimpleNamespace(getpeercert=lambda binary_form: live.BLINK_CERTIFICATE_DER)
        out_of_date = (None, "it presented a certificate of Blink's that is out of date by this machine's clock")
        for moment, expected in (
            (live.BLINK_CERTIFICATE_NOT_BEFORE - 1, out_of_date),
            (live.BLINK_CERTIFICATE_NOT_BEFORE, ("Blink's own certificate", None)),
            (live.BLINK_CERTIFICATE_NOT_AFTER, ("Blink's own certificate", None)),
            (live.BLINK_CERTIFICATE_NOT_AFTER + 1, out_of_date),
            (0, out_of_date),  # a machine whose clock was never set
        ):
            with self.subTest(moment=moment), mock.patch.object(live.time, "time", lambda: moment):
                self.assertEqual(live._judge(presented), expected)

    async def test_the_nine_other_listed_certificates_are_named_but_not_accepted(self):
        stand_ins = [b"certificate %d" % n for n in range(2, 11)]
        digests = tuple(hashlib.sha256(body).hexdigest() for body in stand_ins)
        with mock.patch.object(live, "LISTED_CERTIFICATE_SHA256", digests):
            for number, body in enumerate(stand_ins, start=2):
                presented = SimpleNamespace(getpeercert=lambda binary_form, body=body: body)
                with self.subTest(number=number):
                    self.assertEqual(live._judge(presented), (None, (
                        f"it presented number {number} of the ten certificates that another project lists for "
                        "Blink's app, of which only the first is accepted (TRUST_ALL_LISTED_CERTIFICATES is off)"
                    )))
                    self.assertEqual(
                        live._judge(presented, True),
                        (f"number {number} of the ten certificates listed for Blink's app", None),
                    )
                    with mock.patch.object(live.time, "time", lambda: live.BLINK_CERTIFICATE_NOT_AFTER + 1):
                        self.assertIsNone(live._judge(presented, True)[0])
        # As shipped: nine more fingerprints, all different, none the trusted one.
        listed = live.LISTED_CERTIFICATE_SHA256
        self.assertEqual(len(listed), 9)
        self.assertEqual(len(set(listed) | {live.BLINK_CERTIFICATE_SHA256}), 10)
        for value in listed:
            self.assertRegex(value, r"^[0-9a-f]{64}$")

    # ---------------------------------------------------------- diagnostics
    async def test_the_diagnostics_line_of_a_view_that_plays(self):
        stream, feed, reader, writer = await self.start()
        await asyncio.wait_for(reader.readexactly(188 * 5), 3)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        text = live.diagnose(stream)
        self.assertTrue(text.startswith("BlinkPy "), text)
        self.assertIn(
            "; answer: server, command_id, liveview_token of 22 characters, polling_interval 15, "
            "duration 300, type lv; ",
            text,
        )
        self.assertIn(
            f"; address: immis, a numeric address that is not on the public internet, port {self.video.port}, "
            "path of 1 part(s), connection id of 8 characters, __IMDS_ marker followed by 3 characters "
            "(not the camera's serial), query: client_id of 3 digits; connection: identity not checked; ",
            text,
        )
        self.assertIn(
            "; sign-in: 122 bytes with the token (serial 16, connection id 8, client id yes, token 22 characters); ",
            text,
        )
        self.assertRegex(
            text,
            r"; video server: sent no message that takes the sign-in \(type 6\), first video 0\.\d s after "
            r"sign-in, in all: type 0 \(video\) x\d+; status: 1 question\(s\), 1 answered, 0\.\d s after "
            r"sign-in \(completeness not given, code 908, command running at stage not given\)$",
        )
        self.assertEqual(self.events, ["liveview", "status", "done"])  # a view that played is not asked about again
        for secret in (TOKEN, SERIAL, "127.0.0.1", "conn4711", "990011", "4242", "208"):
            self.assertNotIn(secret, text)
        self.assertEqual(live.diagnose(object()), "")

    async def test_a_server_that_takes_the_sign_in_is_reported_as_such(self):
        self.video.behaviour = "accept"
        stream, feed, reader, writer = await self.start()
        await asyncio.wait_for(reader.readexactly(188 * 5), 3)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        self.assertRegex(
            live.diagnose(stream),
            r"; video server: took the sign-in 0\.\d s after it was sent, before the first video 1 message\(s\) "
            r"in 9 bytes: type 6 \(sign-in accepted\) x1, first video 0\.\d s after sign-in, in all: "
            r"type 0 \(video\) x\d+, type 6 \(sign-in accepted\) x1; status: ",
        )

    async def test_what_came_before_the_first_video_is_counted_by_type(self):
        self.video.behaviour = "mixed"
        stream, feed, reader, writer = await self.start()
        await asyncio.wait_for(reader.readexactly(188 * 5), 3)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        self.assertIn(
            "before the first video 3 message(s) in 218 bytes: type 0 (video channel, not a video packet) x1, "
            "type 10 (keep-alive) x1, type 18 (latency figures) x1, first video ",
            live.diagnose(stream),
        )

    async def test_message_types_beyond_a_dozen_are_counted_together(self):
        self.video.behaviour = "kinds"
        stream, feed, reader, writer = await self.start()
        await asyncio.wait_for(reader.readexactly(188 * 5), 3)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        text = live.diagnose(stream)
        self.assertIn("before the first video 15 message(s) in 135 bytes: type 32 x1, type 33 x1, ", text)
        self.assertIn("type 43 x1, further types x3, first video", text)
        self.assertNotIn("type 44", text)

    async def test_a_view_that_showed_nothing_is_asked_about_once_more_before_blink_is_told(self):
        self.video.behaviour = "close"
        running = {"id": 990011, "state_condition": "running", "state_stage": "sm", "sm_ack": 1,
                   "server": f"immis://{PRIVATE[3]}/x", "transaction": PRIVATE[0]}
        over = {"id": 990011, "state_condition": "done", "state_stage": "vs", "lfr_ack": 0, "attempts": 2,
                "sm_ack": 4455667788}
        self.status_answers = [
            {"complete": False, "status_code": 908, "status_msg": SERVER_TEXT, "commands": [running]},
            {"complete": True, "status": 0, "status_code": 908, "status_msg": SERVER_TEXT, "commands": [over]},
        ]
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        self.assertEqual(self.events, ["liveview", "status", "status", "done"])
        text = live.diagnose(stream)
        self.assertRegex(
            text,
            r"; video server: sent no message that takes the sign-in \(type 6\), sent no whole message at all, "
            r"it closed the connection 0\.\d s after sign-in; status: 1 question\(s\), 1 answered, 0\.\d s after "
            r"sign-in \(not complete, code 908, command running at stage sm, sm_ack 1\), asked once more after "
            r"the connection ended \(complete, code 908, command done at stage vs, lfr_ack 0, attempts 2\)$",
        )
        for private in PRIVATE:
            self.assertNotIn(private, text)
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_view_blink_dropped_after_video_is_not_asked_about_again(self):
        self.video.behaviour = "drop"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        self.assertEqual(self.events, ["liveview", "status", "done"])
        self.assertNotIn("asked once more", live.diagnose(stream))

    async def test_the_question_after_a_failed_start_has_a_time_limit_and_blink_is_still_told(self):
        self.video.behaviour = "close"
        self.status_answers = [{"status_code": 908}, "hang"]
        began = asyncio.get_running_loop().time()
        with mock.patch.object(live, "LAST_LOOK_SECONDS", 0.2):
            stream, feed, reader, _ = await self.start()
            await asyncio.wait_for(feed, 5)
        self.assertLess(asyncio.get_running_loop().time() - began, 2.0)
        self.assertIn("asked once more after the connection ended (no answer)", live.diagnose(stream))
        self.assertEqual(len(self.done_calls), 1)

    async def test_a_failed_question_after_a_failed_start_changes_nothing(self):
        self.video.behaviour = "close"
        self.status_answers = [{"status_code": 908}, RuntimeError(SERVER_TEXT)]
        with self.assertLogs(live._LOGGER, "DEBUG") as logs:
            stream, feed, reader, _ = await self.start()
            await asyncio.wait_for(feed, 5)
        self.assertIn("asked once more after the connection ended (no answer)", live.diagnose(stream))
        self.assertEqual(len(self.done_calls), 1)
        for private in PRIVATE:
            self.assertNotIn(private, " ".join(logs.output))

    async def test_cancelled_during_the_question_after_a_failed_start_blink_is_still_told(self):
        self.video.behaviour = "close"
        self.status_answers = [{"status_code": 908}, "hang"]
        stream, feed, reader, _ = await self.start()
        for _ in range(300):
            if self.status_calls == 2:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.status_calls, 2)
        self.assertEqual(self.done_calls, [])
        feed.cancel()
        await asyncio.gather(feed, return_exceptions=True)
        self.assertEqual(len(self.done_calls), 1)

    async def test_the_whole_teardown_fits_into_the_time_the_relay_allows(self):
        worst = live.LAST_LOOK_SECONDS + live.MAX_DONE_ATTEMPTS * live.DONE_SECONDS + live.DONE_RETRY_PAUSE
        self.assertLess(worst, relay_module.STOP_GRACE_SECONDS)

    async def test_a_reply_in_another_protocol_is_named_by_kind_and_status_only(self):
        for behaviour, expected in (
            ("rtsp", "what it sent was a reply in RTSP with status 400"),
            ("http", "what it sent was a reply in HTTP with status 403"),
            ("text", "what it sent was text that is not an HTTP or RTSP reply"),
            ("short", "what it sent was text that is not an HTTP or RTSP reply, a message was cut off after 4 bytes"),
            ("binary", "what it sent was bytes that are neither text nor one of its messages"),
        ):
            with self.subTest(behaviour=behaviour):
                self.video.behaviour = behaviour
                self.events.clear()
                stream, feed, reader, _ = await self.start()
                await asyncio.wait_for(feed, 5)
                text = live.diagnose(stream) + live.describe(stream)
                self.assertIn(expected, text)
                self.assertIn("sent no whole message at all", text)
                for private in PRIVATE + ("Bad Request", "Forbidden", "go away"):
                    self.assertNotIn(private, text)
                self.assertEqual(self.events[-1], "done")

    async def test_a_message_that_was_cut_off_is_reported_with_its_type_and_size(self):
        self.video.behaviour = "cut"
        stream, feed, reader, _ = await self.start()
        await asyncio.wait_for(feed, 5)
        self.assertIn("sent no whole message at all, a message of type 0 was cut off after 59 bytes, "
                      "it closed the connection", live.diagnose(stream))

    async def test_only_the_first_two_status_answers_and_the_latest_are_kept(self):
        self.video.behaviour = "silent"
        stage = iter(("rest", "cs_db", "cs_sent", "sm", "dev", "lv", "vs"))
        self.status_answers = [
            {"complete": False, "status_code": 908, "commands": [{"id": 990011, "state_condition": "running",
                                                                 "state_stage": name}]}
            for name in stage
        ]
        stream, feed, reader, _ = await self.start(poll_seconds=0.03)
        for _ in range(300):
            if self.status_calls >= 5:
                break
            await asyncio.sleep(0.01)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        text = live.diagnose(stream)
        asked = self.status_calls
        self.assertGreaterEqual(asked, 5)
        latest = ("rest", "cs_db", "cs_sent", "sm", "dev", "lv", "vs")[min(asked, 7) - 1]
        self.assertRegex(
            text,
            rf"status: {asked} question\(s\), {asked} answered, 0\.\d s after sign-in \(not complete, code 908, "
            r"command running at stage rest\), 0\.\d s after sign-in \(not complete, code 908, command running "
            rf"at stage cs_db\), the latest 0\.\d s after sign-in \(not complete, code 908, command running at "
            rf"stage {latest}\)$",
        )

    async def test_the_form_of_blinks_answer_is_given_in_listed_words_only(self):
        answer = {
            "server": f"immis://{PRIVATE[3]}/x", "command_id": 5, "parent_command_id": None,
            "liveview_token": "t" * 37, "polling_interval": 15, "duration": None, "continue_interval": 30,
            "extended_duration": "5400", "type": "elv", "is_mclv": False, "first_joiner": True,
            "join_available": "maybe", "options": {"poor_connection": False, PRIVATE[0]: 1}, "media_id": 77,
            PRIVATE[1]: PRIVATE[2], "zz_" + PRIVATE[0]: {"deep": SERVER_TEXT},
        }
        self.assertEqual(
            live._answer_shape(answer),
            "server, command_id, parent_command_id (empty), media_id, liveview_token of 37 characters, "
            "polling_interval 15, duration (empty), continue_interval 30, extended_duration (not a plain number), "
            "is_mclv no, first_joiner yes, join_available (neither yes nor no), type elv, "
            "options with 2 entries (poor_connection no), 2 other field(s)",
        )
        self.assertEqual(live._answer_shape({"type": PRIVATE[0], "options": PRIVATE[1], "token": 7}),
                         "token (not text), type unlisted, options (not a set of entries)")
        self.assertEqual(live._answer_shape({PRIVATE[0]: 1}), "1 other field(s)")
        self.assertEqual(live._answer_shape({}), "none of the known fields")
        self.assertEqual(live._answer_shape({"duration": 4455667788, "continue_warning": True, "type": None}),
                         "duration (not a plain number), continue_warning (not a plain number), type not given")

    async def test_the_form_of_the_video_address_is_counted_and_compared_never_repeated(self):
        cases = {
            f"immis://relay-7.eu.immedia-semi.com:443/a/b/CONN0123456789AB__IMDS_{SERIAL}?client_id=1234567&x={PRIVATE[0]}":
                "immis, a host name of 4 parts under Blink's domain, port 443, path of 3 part(s), connection id of "
                "16 characters, __IMDS_ marker followed by 16 characters (the camera's serial), "
                "query: client_id of 7 digits, 1 other entry",
            f"rtsps://{PRIVATE[3]}:443/x__y?blinkRTSP=true":
                "rtsps, a host name of 4 parts outside Blink's domain, port 443, path of 1 part(s), connection id "
                "of 1 characters, a __ marker that is not __IMDS_, followed by 1 characters, query: blinkRTSP true",
            "immis://35.163.152.226/c":
                "immis, a numeric address, no port given, path of 1 part(s), connection id of 1 characters, "
                "no __ marker, no query",
            "immis://10.0.0.5:8443/c__IMDS_other?client_id=abc&blinkRTSP=maybe&a=1&b=2#frag":
                "immis, a numeric address that is not on the public internet, port 8443, path of 1 part(s), "
                "connection id of 1 characters, __IMDS_ marker followed by 5 characters (not the camera's serial), "
                "query: client_id that is not a number, blinkRTSP with another value, 2 other entries, with a fragment",
            "immis://ec2-1-2-3-4.eu-west-1.compute.amazonaws.com:443/":
                "immis, a host name of 5 parts outside Blink's domain (under amazonaws.com), port 443, "
                "path of 0 part(s), connection id of 0 characters, no __ marker, no query",
            f"immis://user:{PRIVATE[0]}@35.163.152.226:443/c":
                "immis, a numeric address, port 443, with a login part, path of 1 part(s), connection id of "
                "1 characters, no __ marker, no query",
            "immis://35.163.152.226:99999/c":
                "immis, a numeric address, port unreadable, path of 1 part(s), connection id of 1 characters, "
                "no __ marker, no query",
            f"{PRIVATE[0].lower()}://immedia-semi.com.{PRIVATE[3]}:443/c":
                "another transport, a host name of 6 parts outside Blink's domain, port 443, path of 1 part(s), "
                "connection id of 1 characters, no __ marker, no query",
        }
        for server, expected in cases.items():
            with self.subTest(server=server):
                self.assertEqual(live._address_shape(server, SERIAL), expected)
        for server in (None, 7, "", "no address here", {"x": 1}):
            self.assertEqual(live._address_shape(server, SERIAL), "none in the answer")
        self.assertEqual(live._address_shape("immis://[half/c", SERIAL), "one that cannot be read")

    async def test_what_blink_says_about_a_command_is_given_in_listed_words_only(self):
        command = {"id": 5, "state_condition": "running", "state_stage": "dev", "sm_ack": 1, "attempts": 100,
                   "lfr_ack": True, "transaction": PRIVATE[0], "server": PRIVATE[3]}
        shape = live._status_shape
        self.assertEqual(shape({"complete": False, "status_code": 908, "commands": [command]}, 5),
                         "not complete, code 908, command running at stage dev, sm_ack 1")
        self.assertEqual(shape({"complete": True, "code": 523, "commands": [dict(command, id=6)]}, 5),
                         "complete, code 523, command not listed")
        odd = dict(command, state_condition=PRIVATE[0], state_stage=7)
        self.assertEqual(shape({"complete": "yes", "status_msg": SERVER_TEXT, "commands": [odd]}, 5),
                         "completeness not given, no code given, command unlisted at stage unlisted, sm_ack 1")
        for commands in (None, 5, "text", {"id": 5}, [5, None, "x"]):
            self.assertEqual(shape({"commands": commands}, 5), "completeness not given, no code given, command not listed")
        for answer in (None, "text", 5, [command]):
            self.assertEqual(shape(answer, 5), "no answer")

    async def test_a_status_answer_with_an_odd_list_of_commands_does_not_stop_the_questions(self):
        self.video.behaviour = "silent"
        self.status_answers = [{"status_code": 908, "commands": 5}, {"status_code": 908, "commands": "text"}]
        stream, feed, reader, _ = await self.start(poll_seconds=0.03)
        for _ in range(300):
            if self.status_calls >= 4:
                break
            await asyncio.sleep(0.01)
        self.assertGreaterEqual(self.status_calls, 4)
        self.assertFalse(feed.done())

    async def test_errors_about_blinks_answer_carry_its_form(self):
        self.answer["server"] = f"rtsps://{PRIVATE[3]}:443/secret-path__IMDS_{SERIAL}?blinkRTSP=true"
        with self.assertRaises(relay_module.StreamUnsupported) as raised:
            await self.open()
        self.assertRegex(
            raised.exception.diagnostics,
            r"^BlinkPy [^;]+; answer: server, command_id, liveview_token of 22 characters, polling_interval 15, "
            r"duration 300, type lv; address: rtsps, a host name of 4 parts outside Blink's domain, port 443, "
            r"path of 1 part\(s\), connection id of 11 characters, __IMDS_ marker followed by 16 characters "
            r"\(the camera's serial\), query: blinkRTSP true; video server: not contacted$",
        )
        self.answer = {"message": SERVER_TEXT, "code": 307, PRIVATE[1]: PRIVATE[0]}
        with self.assertRaises(relay_module.StreamRefused) as raised:
            await self.open()
        self.assertRegex(raised.exception.diagnostics,
                         r"; answer: message, code, 1 other field\(s\); address: none in the answer; video server: not contacted$")
        self.answer = {"server": f"immis://127.0.0.1:{self.video.port}/c", "command_id": PRIVATE[1]}
        with self.assertRaises(relay_module.StreamFailed) as raised:
            await self.open()
        self.assertIn("; answer: server, command_id; address: immis, ", raised.exception.diagnostics)
        for private in PRIVATE + (SERIAL, "secret-path"):
            self.assertNotIn(private, raised.exception.diagnostics)

    async def test_the_relay_keeps_the_diagnostics_of_every_view_and_logs_them_for_a_failed_start(self):
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        with self.assertLogs(relay_module._LOGGER, "DEBUG") as logs:
            reader, writer = await self.connect(port)
            await asyncio.wait_for(reader.readexactly(188 * 5), 3)
            writer.close()
            for _ in range(300):
                if not relay.busy:
                    break
                await asyncio.sleep(0.01)
        self.assertIn("; video server: sent no message that takes the sign-in (type 6), first video", relay.last_diagnostics)
        self.assertEqual(relay.last_protocol, "IMMIS")
        self.assertEqual(relay.last_evidence, "Video data received")
        shown = [record for record in logs.records if "looked like" in record.getMessage()]
        self.assertEqual([record.levelno for record in shown], [logging.DEBUG])  # it played: for comparing only
        self.video.behaviour = "close"
        self.video.told_to_stop.clear()
        await asyncio.sleep(0.1)
        relay.arm()
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, writer = await self.connect(port)
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b"")
            for _ in range(300):
                if not relay.busy:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(len(logs.records), 2)
        self.assertIn("before any video", logs.output[0])
        self.assertIn("Garden: what Blink's answer and its video server looked like: BlinkPy ", logs.output[1])
        self.assertIn("sent no whole message at all, it closed the connection", relay.last_diagnostics)
        self.assertEqual(relay.last_protocol, "IMMIS")
        self.assertEqual(relay.last_evidence, "No video received")
        self.assertIn("asked once more after the connection ended", relay.last_diagnostics)
        said = " ".join(logs.output) + relay.last_diagnostics + relay.last_detail
        for secret in (TOKEN, SERIAL, "127.0.0.1", "conn4711", "990011", "4242"):
            self.assertNotIn(secret, said)

    async def test_a_view_refused_for_its_transport_leaves_its_form_with_the_relay(self):
        self.answer["server"] = f"rtsps://{PRIVATE[3]}:443/secret-path?blinkRTSP=true"
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, writer = await self.connect(port)
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b"")
            for _ in range(300):
                if not relay.busy:
                    break
                await asyncio.sleep(0.01)
        self.assertTrue(relay.unsupported)
        self.assertIn("address: rtsps, a host name of 4 parts outside Blink's domain, port 443, ", relay.last_diagnostics)
        self.assertIn("query: blinkRTSP true; video server: not contacted", relay.last_diagnostics)
        self.assertEqual(relay.last_protocol, "RTSPS")
        self.assertEqual(relay.last_evidence, "Unsupported offer")
        self.assertEqual(len(logs.records), 2)
        for private in PRIVATE + ("secret-path",):
            self.assertNotIn(private, " ".join(logs.output) + relay.last_diagnostics)

    # ------------------------------------------ with the relay, end to end
    async def test_relay_plays_a_camera_whose_server_wants_the_token(self):
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        with self.assertLogs(relay_module._LOGGER, "INFO") as logs:
            reader, writer = await self.connect(port)
            data = await asyncio.wait_for(reader.readexactly(188 * 10), 3)
            writer.close()
            for _ in range(300):
                if not relay.live and not guard.locked():
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(data, PACKET * 10)
        self.assertEqual(self.video.sign_in[34:98].rstrip(b"\x00"), TOKEN.encode())
        self.assertEqual(relay.last_ended, relay_module.ENDED_VIEWER)
        self.assertIn("signed in with the live-view token", relay.last_detail)
        self.assertIn("signed in with the live-view token", logs.output[-1])
        self.assertEqual(len(self.done_calls), 1)
        self.assertNotIn(TOKEN, " ".join(logs.output))

    async def test_relay_ends_a_view_blink_dropped_without_waking_the_camera_again(self):
        self.video.behaviour = "reset"
        relay, guard = self.relay_for(start=20.0, view=30.0)
        port = int((await relay.url()).rsplit(":", 1)[1])
        loop = asyncio.get_running_loop()
        began = loop.time()
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, writer = await self.connect(port)
            for _ in range(500):
                if self.liveview_calls and not relay.live:
                    break
                await asyncio.sleep(0.01)
        self.assertLess(loop.time() - began, 3.0)  # v0.1.1 on BlinkPy 0.25.9: 16 s
        self.assertFalse(guard.locked())
        self.assertEqual(relay.last_ended, relay_module.ENDED_UPSTREAM)
        self.assertIn("reset the connection", logs.output[-1])
        self.assertIn("before any video", relay.last_detail)
        self.assertTrue(relay.start_failed)
        # the consumer, still waiting for its first bytes, is told that nothing is coming
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        # and a player that tries again at once, as the dashboard does, does not wake the camera
        relay.arm()
        again, again_writer = await self.connect(port)
        self.assertEqual(await asyncio.wait_for(again.read(), 1), b"")
        self.assertEqual(self.liveview_calls, 1)

    async def test_nothing_a_server_says_reaches_the_log_or_the_entity(self):
        # Blink's API refuses three times, with private details in its message.
        self.answer = {"message": SERVER_TEXT, "code": 307}
        relay, guard = self.relay_for(start=20.0)
        port = int((await relay.url()).rsplit(":", 1)[1])
        with self.assertLogs(logging.getLogger("private_live_under_test"), "DEBUG") as logs:
            await self.connect(port)
            for _ in range(900):
                if self.liveview_calls >= relay_module.START_ATTEMPTS and not relay.live:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(relay.last_ended, relay_module.ENDED_FAILED)
        self.assertIn("Blink did not start the live view (code 307)", relay.last_detail)
        self.assertIsNone(relay.last_protocol)
        self.assertEqual(relay.last_evidence, "No protocol observed")
        self.assertIn("answer: message, code; address: none in the answer", relay.last_diagnostics)
        said = " ".join(logs.output) + relay.last_detail + relay.last_ended + relay.last_diagnostics
        for private in PRIVATE + ("ACCOUNT-ACCESS-TOKEN", "ACCOUNT-REFRESH-TOKEN", TOKEN, SERIAL):
            self.assertNotIn(private, said)

    async def test_nothing_a_status_answer_says_reaches_the_log_or_the_entity(self):
        self.video.behaviour = "silent"
        self.status_answers = [{"status_code": 523, "status_msg": SERVER_TEXT, "message": SERVER_TEXT}] * 50
        relay, guard = self.relay_for(start=0.5)
        port = int((await relay.url()).rsplit(":", 1)[1])
        # This integration's own loggers. (BlinkPy's debug log does print serial numbers.)
        with self.assertLogs(logging.getLogger("private_live_under_test"), "DEBUG") as logs:
            await self.connect(port)
            for _ in range(500):
                if self.liveview_calls and not relay.live:
                    break
                await asyncio.sleep(0.01)
        self.assertIn("Blink reported code 523", relay.last_detail)
        self.assertIn("completeness not given, code 523, command not listed", relay.last_diagnostics)
        said = " ".join(logs.output) + relay.last_detail + relay.last_diagnostics
        for private in PRIVATE + ("ACCOUNT-ACCESS-TOKEN", "ACCOUNT-REFRESH-TOKEN", TOKEN, SERIAL):
            self.assertNotIn(private, said)


# ------------------------------------------------------------------ real TLS
def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def make_authority(name="Lab test authority", key_usage=True):
    """A self-signed certificate that can issue others. Returns (key, certificate).

    Without key usage it is laid out like the certificate Blink's app trusts: an
    authority in name, presented by the server itself.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(name)).issuer_name(_name(name))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )
    if key_usage:
        builder = builder.add_extension(x509.KeyUsage(
            digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            encipher_only=False, decipher_only=False), critical=True)
    return key, builder.sign(key, hashes.SHA256())


def server_context(folder, key, certificate):
    """A TLS server that presents this certificate."""
    stem = Path(folder) / f"server-{certificate.serial_number:x}"
    stem.with_suffix(".pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    stem.with_suffix(".key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(stem.with_suffix(".pem"), stem.with_suffix(".key"))
    return context


def make_leaf(authority=None, *, names=(), addresses=(), expired=False):
    """A server certificate for these names, from this authority (or self-signed). Returns (key, certificate)."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    start, end = (now - datetime.timedelta(days=30), now - datetime.timedelta(days=1)) if expired else (
        now - datetime.timedelta(days=1), now + datetime.timedelta(days=30))
    issuer_key, issuer = authority if authority else (key, None)
    alternative = [x509.DNSName(n) for n in names] + [x509.IPAddress(ipaddress.ip_address(a)) for a in addresses]
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name("video server")).issuer_name(issuer.subject if issuer else _name("video server"))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(start).not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    if alternative:
        builder = builder.add_extension(x509.SubjectAlternativeName(alternative), critical=False)
    if issuer is not None:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False
        )
    return key, builder.sign(issuer_key, hashes.SHA256())


def der(certificate):
    return certificate.public_bytes(serialization.Encoding.DER)


def fingerprint(certificate):
    return hashlib.sha256(der(certificate)).hexdigest()


NAME = "relay-1.immedia-semi.com"  # a video server named by host name, under Blink's domain
OTHER_NAME = "relay-2.immedia-semi.com"
OUTSIDE_NAME = "relay-1.example.net"


@unittest.skipIf(blink_api is None, "BlinkPy is not installed")
@unittest.skipIf(x509 is None, "the cryptography package is not installed")
class IdentityTests(LiveCase):
    """What is sent to a video server, depending on where it is and who it can prove to be.

    Real TLS on both sides. A certificate made here stands in for the one
    Blink's app trusts, and a test authority for the public ones; "impostor"
    servers present anything else. The stand-in server is on this machine, on
    a port of its own, so three things are bent for these tests and nothing
    else: 127.0.0.1 counts as a public address, the server's port as the video
    port, and host names are looked up in a table. Tests marked
    strict_address run without the first two.
    """

    check = "require"

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        made = functools.partial(server_context, cls.folder.name)
        # stands in for the certificate Blink's app trusts
        cls.blink = make_authority("*.video.example.test", key_usage=False)
        cls.public = make_authority()  # stands in for the public certificate authorities
        cls.stranger = make_authority()  # an authority nobody trusts
        cls.certificates = {
            "blink's own": cls.blink,
            "issued by blink's own": make_leaf(cls.blink),
            "self-signed": make_leaf(None, addresses=["127.0.0.1"]),
            "another listed one": make_leaf(None, addresses=["127.0.0.1"]),
            "from a stranger": make_leaf(cls.stranger, addresses=["127.0.0.1"], names=[NAME]),
            "public, for its name": make_leaf(cls.public, names=[NAME]),
            "public, for its name, expired": make_leaf(cls.public, names=[NAME], expired=True),
            "public, for another name": make_leaf(cls.public, names=[OTHER_NAME]),
            "public, for a name outside": make_leaf(cls.public, names=[OUTSIDE_NAME]),
            "public, for this address": make_leaf(cls.public, addresses=["127.0.0.1"]),
        }
        cls.servers = {name: made(key, certificate) for name, (key, certificate) in cls.certificates.items()}

    async def asyncSetUp(self):
        test = getattr(self, self._testMethodName)
        self.presented = test.server
        self.tls = self.servers[self.presented]
        self.asked_for = []  # the names clients asked this server for (SNI)
        self.tls.sni_callback = lambda ssl_object, name, context: self.asked_for.append(name)
        await super().asyncSetUp()
        public_pem = self.public[1].public_bytes(serialization.Encoding.PEM).decode()
        build = live._build_public_context

        def trust_the_test_authority():
            context = build()  # the real thing, with one more authority to go by
            context.load_verify_locations(cadata=public_pem)
            return context

        self.names = {NAME: ["127.0.0.1"], OTHER_NAME: ["127.0.0.1"], OUTSIDE_NAME: ["127.0.0.1"]}
        self.lookups = []

        async def look_up(host, port):
            self.lookups.append(host)
            if host not in self.names:
                raise socket.gaierror("unknown name")
            return list(self.names[host])

        patches = [
            mock.patch.object(live, "BLINK_CERTIFICATE_DER", der(self.blink[1])),
            mock.patch.object(live, "BLINK_CERTIFICATE_SHA256", fingerprint(self.blink[1])),
            mock.patch.object(live, "_build_public_context", trust_the_test_authority),
            mock.patch.object(live, "_resolve", look_up),
        ]
        if not getattr(test, "strict_address", False):
            really_public = live._public
            patches.append(mock.patch.object(live, "_public", lambda a: a == "127.0.0.1" or really_public(a)))
            patches.append(mock.patch.object(live, "VIDEO_PORT", self.video.port))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        live._authorities = None
        self.addCleanup(setattr, live, "_authorities", None)
        # The stand-in server would report every handshake a client walks away from.
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: None)

    def server(name, **marks):  # noqa: N805 - a decorator used inside the class body
        def mark(test):
            test.server = name
            for key, value in marks.items():
                setattr(test, key, value)
            return test
        return mark

    def name_the_server(self, name=NAME):
        self.answer["server"] = self.answer["server"].replace("127.0.0.1", name)

    def not_listed(self, name=None):
        digest = fingerprint(self.certificates[name or self.presented][1])
        return ("it did not present one of the certificates listed for Blink's app, "
                f"but one whose SHA-256 begins {digest[:16]}")

    async def assert_nothing_was_sent(self, reason=None, connections=1, **kwargs):
        stream = await self.open(**kwargs)
        with self.assertRaises(relay_module.StreamFailed) as raised:
            await asyncio.wait_for(stream.feed(), 5)
        await asyncio.sleep(0.1)
        self.assertEqual(
            str(raised.exception),
            "nothing was sent to Blink's video server, because it could not prove who it is: "
            + (reason or self.not_listed()),
        )
        self.assertEqual(len(self.video.per_connection), connections)
        self.assertEqual(sum(len(box) for box in self.video.per_connection), 0)  # not one byte
        self.assertIsNone(self.video.sign_in)
        self.assertEqual(len(self.done_calls), 1)  # and the camera is called off
        self.assertNotIn("video server identity", live.describe(stream))
        self.assertIn("video server: nothing was sent to it", live.diagnose(stream))
        return stream

    async def assert_not_connected_to(self, why, **kwargs):
        stream = await self.open(**kwargs)
        with self.assertRaises(relay_module.StreamFailed) as raised:
            await asyncio.wait_for(stream.feed(), 5)
        await asyncio.sleep(0.1)
        self.assertEqual(str(raised.exception), "nothing was sent, because " + why)
        self.assertEqual(self.video.per_connection, [])  # not even a connection
        self.assertEqual(self.asked_for, [])
        self.assertEqual(len(self.done_calls), 1)
        return stream

    async def assert_plays(self, sign_in=None, **kwargs):
        stream, feed, reader, _ = await self.start(**kwargs)
        data = await asyncio.wait_for(reader.readexactly(188 * 5), 3)
        self.assertEqual(data, PACKET * 5)
        self.assertEqual(self.video.sign_in, sign_in or expected_sign_in(TOKEN, "conn4711"))
        return stream, feed

    # --------------------------------------------- a server that proves it
    @server("blink's own")
    async def test_the_holder_of_blinks_certificate_gets_the_sign_in_and_plays(self):
        stream, feed = await self.assert_plays()
        self.assertEqual(len(self.video.per_connection), 1)  # the connection looked at is the one used
        self.assertEqual(self.lookups, [])
        text = live.describe(stream)
        self.assertIn("video server identity verified (Blink's own certificate)", text)
        self.assertIn("signed in with the live-view token", text)
        self.assertRegex(live.diagnose(stream), r"; connection: TLSv1\.[23], identity verified \(Blink's own certificate\); ")

    @server("public, for its name")
    async def test_a_server_named_under_blinks_domain_is_checked_the_ordinary_way(self):
        # The kind of video server one real camera was given in 2026.
        self.name_the_server()
        stream, feed = await self.assert_plays()
        self.assertEqual(len(self.video.per_connection), 1)
        self.assertEqual(self.lookups, [NAME])  # looked up once; the connection went to the checked address
        self.assertEqual(self.asked_for, [NAME])  # and the server was asked for by its name
        self.assertIn(
            "video server identity verified (a public certificate for its name under Blink's domain)",
            live.describe(stream),
        )
        text = live.diagnose(stream)
        self.assertIn(f"; address: immis, a host name of 3 parts under Blink's domain, port {self.video.port}, ", text)
        self.assertRegex(
            text,
            r"; connection: its name led to 1 address\(es\), TLSv1\.[23], identity verified "
            r"\(a public certificate for its name under Blink's domain\); ",
        )
        for secret in (NAME, "127.0.0.1", TOKEN, SERIAL, "conn4711", "990011"):
            self.assertNotIn(secret, text + live.describe(stream))

    @server("blink's own")
    async def test_blinks_certificate_also_proves_a_server_named_under_blinks_domain(self):
        self.name_the_server()
        stream, feed = await self.assert_plays()
        self.assertIn("video server identity verified (Blink's own certificate)", live.describe(stream))
        self.assertEqual(self.lookups, [NAME])  # one look-up for both connections

    @server("public, for its name")
    async def test_a_name_is_tried_at_its_next_address_when_one_does_not_answer(self):
        self.name_the_server()
        real_open = asyncio.open_connection
        tried = []

        async def first_address_is_down(host=None, port=None, **kwargs):
            tried.append(host)
            if len(tried) == 1:
                raise ConnectionRefusedError("down")
            return await real_open(host, port, **kwargs)

        self.names[NAME] = ["127.0.0.1", "127.0.0.1"]
        with mock.patch.object(asyncio, "open_connection", first_address_is_down):
            stream, feed = await self.assert_plays()
        self.assertEqual(tried, ["127.0.0.1", "127.0.0.1"])
        self.assertIn("its name led to 2 address(es)", live.diagnose(stream))

    @server("public, for its name")
    async def test_an_address_that_never_answers_is_given_up_for_the_next_one(self):
        self.name_the_server()
        real_open = asyncio.open_connection
        tried = []

        async def first_address_hangs(host=None, port=None, **kwargs):
            tried.append(host)
            if len(tried) == 1:
                await asyncio.sleep(60)
            return await real_open(host, port, **kwargs)

        self.names[NAME] = ["127.0.0.1", "127.0.0.1"]
        began = asyncio.get_running_loop().time()
        with mock.patch.object(asyncio, "open_connection", first_address_hangs), \
                mock.patch.object(live, "CONNECT_SECONDS", 0.3):
            stream, feed = await self.assert_plays()
        self.assertEqual(len(tried), 2)
        self.assertLess(asyncio.get_running_loop().time() - began, 3.0)

    @server("blink's own")
    async def test_a_server_named_by_number_that_never_answers_fails_in_time(self):
        async def hangs(host=None, port=None, **kwargs):
            await asyncio.sleep(60)

        stream = await self.open()
        began = asyncio.get_running_loop().time()
        with mock.patch.object(asyncio, "open_connection", hangs), mock.patch.object(live, "CONNECT_SECONDS", 0.3):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(stream.feed(), 5)
        self.assertLess(asyncio.get_running_loop().time() - began, 2.0)
        self.assertEqual(len(self.done_calls), 1)  # and Blink is told that nothing came of it
        self.assertIn("Blink's video server was not reached", live.describe(stream))

    # ------------------------------------- require: an impostor gets nothing
    @server("self-signed")
    async def test_a_self_signed_impostor_receives_nothing(self):
        await self.assert_nothing_was_sent()

    @server("from a stranger")
    async def test_an_impostor_with_a_certificate_from_a_stranger_receives_nothing(self):
        await self.assert_nothing_was_sent()

    @server("from a stranger")
    async def test_a_strangers_certificate_for_a_name_under_blinks_domain_receives_nothing(self):
        self.name_the_server()
        await self.assert_nothing_was_sent()

    @server("issued by blink's own")
    async def test_a_certificate_issued_by_blinks_own_is_not_blinks_own(self):
        # v0.1.3 accepted these without looking at the name. No real server is known to use one.
        await self.assert_nothing_was_sent()

    @server("public, for this address")
    async def test_a_public_certificate_is_no_proof_for_a_server_named_by_number(self):
        await self.assert_nothing_was_sent()

    @server("public, for another name")
    async def test_a_public_certificate_for_another_name_receives_nothing(self):
        self.name_the_server()
        # The ordinary check fails inside the TLS handshake. The one connection the server
        # gets to see is the look at its certificate, which is not Blink's either.
        await self.assert_nothing_was_sent()

    @server("public, for its name, expired")
    async def test_an_expired_public_certificate_receives_nothing(self):
        self.name_the_server()
        await self.assert_nothing_was_sent()

    @server("blink's own")
    async def test_a_certificate_text_that_was_altered_proves_nothing(self):
        with mock.patch.object(live, "BLINK_CERTIFICATE_DER", b""):
            await self.assert_nothing_was_sent()

    @server("blink's own")
    async def test_blinks_own_certificate_out_of_date_proves_nothing(self):
        with mock.patch.object(live, "BLINK_CERTIFICATE_NOT_AFTER", 1_000_000_000):
            await self.assert_nothing_was_sent(
                "it presented a certificate of Blink's that is out of date by this machine's clock"
            )

    @server("another listed one")
    async def test_one_of_the_nine_other_listed_certificates_is_named_and_turned_away(self):
        listed = ("0" * 64, fingerprint(self.certificates["another listed one"][1]))
        with mock.patch.object(live, "LISTED_CERTIFICATE_SHA256", listed):
            await self.assert_nothing_was_sent(
                "it presented number 3 of the ten certificates that another project lists for Blink's app, "
                "of which only the first is accepted (TRUST_ALL_LISTED_CERTIFICATES is off)"
            )

    @server("another listed one")
    async def test_the_nine_are_accepted_only_by_someone_who_has_chosen_to(self):
        listed = ("0" * 64, fingerprint(self.certificates["another listed one"][1]))
        with mock.patch.object(live, "LISTED_CERTIFICATE_SHA256", listed):
            stream, feed = await self.assert_plays(accept_listed=True)
        self.assertIn(
            "video server identity verified (number 3 of the ten certificates listed for Blink's app)",
            live.describe(stream),
        )

    @server("self-signed")
    async def test_a_setting_that_is_not_understood_is_read_as_require(self):
        stream = await self.assert_nothing_was_sent(check="Strictest ")
        self.assertIn('VIDEO_SERVER_CHECK has a value that is not known and was read as "require"', live.describe(stream))

    @server("self-signed")
    async def test_the_default_is_require(self):
        stream = await live.open_live_stream(self.camera)
        with self.assertRaises(relay_module.StreamFailed):
            await asyncio.wait_for(stream.feed(), 5)
        self.assertEqual(sum(len(box) for box in self.video.per_connection), 0)

    @server("blink's own")
    async def test_the_setting_is_read_without_regard_to_case_and_spaces(self):
        stream, feed = await self.assert_plays(check=" Require ")
        self.assertNotIn("not known", live.describe(stream))

    @server("self-signed")
    async def test_the_relay_reports_an_impostor(self):
        relay, guard = self.relay_for()
        port = int((await relay.url()).rsplit(":", 1)[1])
        with self.assertLogs(relay_module._LOGGER, "WARNING") as logs:
            reader, _ = await self.connect(port)
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b"")
            for _ in range(300):
                if not relay.busy:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(len(logs.records), 2)  # how it went, and what it looked like
        self.assertIn("(could not start): nothing was sent to Blink's video server, because it could "
                      "not prove who it is: " + self.not_listed(), logs.output[0])
        self.assertIn("identity not verified; video server: nothing was sent to it", logs.output[1])
        self.assertEqual(sum(len(box) for box in self.video.per_connection), 0)
        self.assertEqual(len(self.done_calls), 1)
        self.assertEqual(self.liveview_calls, 1)  # not tried again

    # ------------------------------------------------------- the address
    @server("public, for a name outside")
    async def test_a_name_outside_blinks_domain_is_not_connected_to_whatever_its_certificate(self):
        # v0.1.3 took any name with a public certificate; anyone can get one for a name of their own.
        self.name_the_server(OUTSIDE_NAME)
        await self.assert_not_connected_to(
            "Blink's answer named a video server by a host name outside Blink's domain"
        )
        self.assertEqual(self.lookups, [])  # not even looked up

    @server("public, for its name")
    async def test_a_name_that_leads_into_the_home_network_is_not_connected_to(self):
        self.name_the_server()
        for addresses in (["192.168.1.20"], ["127.0.0.1", "10.0.0.5"], ["::1"], ["35.163.152.226", "169.254.169.254"]):
            with self.subTest(addresses=addresses):
                self.names[NAME] = addresses
                self.done_calls.clear()
                await self.assert_not_connected_to(
                    "the video server's host name leads to an address that is not on the public internet"
                )

    @server("public, for its name")
    async def test_a_name_that_cannot_be_looked_up_is_not_connected_to(self):
        self.name_the_server("relay-9.immedia-semi.com")
        await self.assert_not_connected_to("the video server's host name could not be looked up")
        self.names["relay-9.immedia-semi.com"] = []
        self.done_calls.clear()
        await self.assert_not_connected_to("the video server's host name could not be looked up")

    @server("blink's own", strict_address=True)
    async def test_an_address_that_is_not_on_the_public_internet_is_not_connected_to(self):
        self.answer["server"] = self.answer["server"].replace(f":{self.video.port}/", ":443/")
        await self.assert_not_connected_to(  # the stand-in server is on 127.0.0.1
            "Blink's answer named a video server that is not on the public internet"
        )

    @server("blink's own", strict_address=True)
    async def test_a_port_other_than_blinks_is_not_connected_to(self):
        self.answer["server"] = f"immis://35.163.152.226:{self.video.port}/conn4711__IMDS_lab?client_id=208"
        await self.assert_not_connected_to(
            f"Blink's answer named a video server on port {self.video.port}, and only port 443 is accepted"
        )

    @server("blink's own", strict_address=True)
    async def test_the_address_rules_hold_in_auto_as_well(self):
        self.answer["server"] = self.answer["server"].replace(f":{self.video.port}/", ":443/")
        await self.assert_not_connected_to(
            "Blink's answer named a video server that is not on the public internet", check="auto"
        )

    @server("blink's own", strict_address=True)
    async def test_which_addresses_a_video_server_may_have(self):
        async def admit(server):
            return await live._admit(urlsplit(server))

        async def refused(server):
            with self.assertRaises(relay_module.StreamFailed) as raised:
                await admit(server)
            return str(raised.exception)

        for host in ("35.163.152.226", "3.120.44.7", "52.94.1.1", "[2600:1f18:1234::7]"):
            with self.subTest(host=host):
                self.assertEqual(await admit(f"immis://{host}:443/c"), ([host.strip("[]")], 443, None))
        # no port given: the one port there is
        self.assertEqual(await admit("immis://35.163.152.226/c"), (["35.163.152.226"], 443, None))
        for host in ("127.0.0.1", "10.0.0.5", "192.168.1.20", "172.16.3.4", "169.254.10.10", "100.64.0.9",
                     "0.0.0.0", "224.0.0.251", "255.255.255.255", "[::1]", "[fe80::1]", "[fd00::5]", "[ff02::1]",
                     # an address of the home network, or of this machine, written into an IPv6 one
                     "[::ffff:127.0.0.1]", "[::ffff:10.0.0.5]", "[64:ff9b::7f00:1]", "[64:ff9b::c0a8:101]",
                     "[::127.0.0.1]", "[::10.0.0.5]", "[2002:c0a8:101::1]"):
            with self.subTest(host=host):
                self.assertIn("not on the public internet", await refused(f"immis://{host}:443/c"))
        # (a public IPv4 address written that way is still a public one)
        self.assertEqual(await admit("immis://[64:ff9b::808:808]:443/c"), (["64:ff9b::808:808"], 443, None))
        # A number written in a way that is not the plain one is not taken for a number at all.
        for host in ("8.008.8.8", "8.8.8", "0x8.8.8.8", "8.8.8.8."):
            with self.subTest(host=host):
                self.assertIn("by a host name outside Blink's domain", await refused(f"immis://{host}:443/c"))
        for server in ("immis://:443/c", "immis://35.163.152.226:0/c", "immis://35.163.152.226:70000/c",
                       "immis://user@35.163.152.226:443/c", "immis://user:word@35.163.152.226:443/c",
                       f"immis://user@{NAME}:443/c", "immis:///c"):
            with self.subTest(server=server):
                self.assertIn("named no usable video server address", await refused(server))
        for port in (80, 332, 8443, 554):
            with self.subTest(port=port):
                self.assertIn(f"on port {port}, and only port 443 is accepted",
                              await refused(f"immis://35.163.152.226:{port}/c"))
        self.assertEqual(self.lookups, [])
        # names: under Blink's domain only, and only if every address is a public one
        self.names.update({
            "a.b.immedia-semi.com": ["2600:1f18:1234::7", "35.163.152.226", "2600:1f18:1234::8", "3.120.44.7",
                                     "52.94.1.1", "52.94.1.2"],
            "inside.immedia-semi.com": ["35.163.152.226", "192.168.1.20"],
        })
        self.assertEqual(
            await admit("immis://A.B.Immedia-Semi.com.:443/c"),
            (["35.163.152.226", "3.120.44.7", "52.94.1.1", "52.94.1.2"], 443, "a.b.immedia-semi.com"),
        )
        self.assertIn("leads to an address that is not on the public internet",
                      await refused("immis://inside.immedia-semi.com:443/c"))
        self.assertIn("could not be looked up", await refused("immis://unknown.immedia-semi.com:443/c"))
        before = list(self.lookups)
        for host in ("immedia-semi.com", "example.com", "immedia-semi.com.example.com", "eviimmedia-semi.com",
                     "immedia-semi.com.", "relay.immedia-semi.co", "relay.immedia-semi.com.evil.example",
                     "relay.immedia\u2010semi.com", "xn--relay-immedia-semi-com.example", "localhost"):
            with self.subTest(host=host):
                self.assertIn("by a host name outside Blink's domain", await refused(f"immis://{host}:443/c"))
        self.assertEqual(self.lookups, before)  # a name outside Blink's domain is never looked up

    # ---------------------------------------------------------------- auto
    @server("self-signed")
    async def test_auto_signs_in_to_an_unproved_server_without_the_token_on_every_blinkpy(self):
        # The reviewer's measurement on v0.1.3: BlinkPy 0.26 and 0.27 sent the token here.
        stream, feed = await self.assert_plays(sign_in=expected_sign_in("", "conn4711"), check="auto")
        self.assertEqual(len(self.video.per_connection), 1)  # no second connection either
        self.assertNotIn(TOKEN.encode(), b"".join(bytes(box) for box in self.video.per_connection))
        text = live.describe(stream)
        self.assertIn("video server identity NOT verified (" + self.not_listed() + ")", text)
        self.assertIn("signed in without the live-view token, which is kept from a video server "
                      "that has not proved who it is", text)

    @server("public, for another name")
    async def test_auto_keeps_the_token_from_a_named_server_with_the_wrong_certificate(self):
        self.name_the_server()
        stream, feed = await self.assert_plays(sign_in=expected_sign_in("", "conn4711"), check="auto")
        self.assertIn("NOT verified", live.describe(stream))

    @server("blink's own")
    async def test_auto_gives_the_token_to_a_server_that_has_proved_itself(self):
        memory = {}
        stream, feed = await self.assert_plays(check="auto", memory=memory)
        self.assertEqual(memory, {"proved": True})
        self.assertIn("video server identity verified (Blink's own certificate)", live.describe(stream))

    @server("blink's own")
    async def test_auto_sends_nothing_to_an_impostor_once_the_real_server_has_proved_itself(self):
        memory = {}
        stream, feed = await self.assert_plays(check="auto", memory=memory)
        stream.stop()
        await asyncio.wait_for(feed, 5)
        self.done_calls.clear()
        impostor = VideoServer(self.servers["self-signed"])  # the next live view is answered by someone else
        await impostor.start()
        self.addAsyncCleanup(impostor.stop)
        self.answer["server"] = self.answer["server"].replace(f":{self.video.port}/", f":{impostor.port}/")
        again = await self.open(check="auto", memory=memory)
        with mock.patch.object(live, "VIDEO_PORT", impostor.port):
            with self.assertRaises(relay_module.StreamFailed) as raised:
                await asyncio.wait_for(again.feed(), 5)
        await asyncio.sleep(0.1)
        self.assertEqual(
            str(raised.exception),
            "nothing was sent to Blink's video server, because it could not prove who it is, and this camera's "
            "video server could earlier in this run: " + self.not_listed("self-signed"),
        )
        self.assertEqual(sum(len(box) for box in impostor.per_connection), 0)
        self.assertEqual(len(self.done_calls), 1)

    @server("self-signed")
    async def test_auto_remembers_per_camera(self):
        # another camera's video server has proved itself; this camera's has not
        stream, feed = await self.assert_plays(sign_in=expected_sign_in("", "conn4711"), check="auto", memory={})
        self.assertIn("NOT verified", live.describe(stream))

    @server("self-signed")
    async def test_auto_with_the_token_switched_off_adds_nothing(self):
        stream, feed = await self.assert_plays(sign_in=expected_sign_in("", "conn4711"), check="auto", send_token=False)
        self.assertIn("SEND_LIVEVIEW_TOKEN is off", live.describe(stream))

    # ----------------------------------------------------------------- off
    @server("self-signed")
    async def test_off_signs_in_as_blinkpy_026_does_without_a_look(self):
        stream, feed = await self.assert_plays(check="off")
        self.assertEqual(len(self.video.per_connection), 1)
        self.assertIn("video server identity not checked (VIDEO_SERVER_CHECK is off)", live.describe(stream))
        self.assertRegex(live.diagnose(stream), r"; connection: TLSv1\.[23], identity not checked; ")

    @server("blink's own", strict_address=True)
    async def test_off_does_not_look_at_the_address_either(self):
        stream, feed = await self.assert_plays(check="off")

    # ------------------------------------------------- the shipped certificate
    @server("blink's own")
    async def test_the_certificate_that_ships_is_the_one_its_fingerprint_names(self):
        certificate_module = importlib.import_module("private_live_under_test.blink_certificate")
        shipped = certificate_module.BLINK_CERTIFICATE_DER
        self.assertEqual(hashlib.sha256(shipped).hexdigest(), certificate_module.BLINK_CERTIFICATE_SHA256)
        self.assertEqual(
            certificate_module.BLINK_CERTIFICATE_SHA256,
            "b1bfa71ba445f0de14172a1382db19e8848f93b850eb78bd13fdabc1be7e2481",
        )
        certificate = x509.load_der_x509_certificate(shipped)
        self.assertEqual(certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value, "*.immedia-semi.com")
        certificate.verify_directly_issued_by(certificate)  # self-signed, and the signature holds
        # The dates the module states are within the certificate's own.
        self.assertLessEqual(certificate.not_valid_before_utc.timestamp(), certificate_module.BLINK_CERTIFICATE_NOT_BEFORE)
        self.assertGreaterEqual(certificate.not_valid_after_utc.timestamp(), certificate_module.BLINK_CERTIFICATE_NOT_AFTER)
        self.assertGreater(certificate_module.BLINK_CERTIFICATE_NOT_AFTER, datetime.datetime.now().timestamp())
        self.assertEqual(len(certificate_module.LISTED_CERTIFICATE_SHA256), 9)
        self.assertEqual(len(set(certificate_module.LISTED_CERTIFICATE_SHA256)), 9)
        self.assertNotIn(certificate_module.BLINK_CERTIFICATE_SHA256, certificate_module.LISTED_CERTIFICATE_SHA256)
        with mock.patch.object(certificate_module, "_CERTIFICATE_BASE64",
                               certificate_module._CERTIFICATE_BASE64.replace("A", "B", 1)):
            self.assertEqual(certificate_module._load(), b"")  # altered text is not handed out

    @server("blink's own")
    async def test_a_connection_without_a_certificate_proves_nothing(self):
        self.assertEqual(live._judge(None), (None, "it presented no certificate"))
        self.assertEqual(live._judge(SimpleNamespace(getpeercert=lambda binary_form: None)),
                         (None, "it presented no certificate"))

    @server("blink's own")
    async def test_the_check_of_public_certificates_is_never_a_lax_one(self):
        context = await live._public_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        lax = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        lax.check_hostname = False
        lax.verify_mode = ssl.CERT_NONE
        live._authorities = None
        with mock.patch.object(live, "_build_public_context", lambda: lax):
            with self.assertRaises(relay_module.StreamFailed):
                await live._public_context()

    del server


if __name__ == "__main__":
    unittest.main()
