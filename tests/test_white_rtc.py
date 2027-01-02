"""Direct White signalling with real HA message types and a scripted in-memory peer."""

import asyncio
from contextlib import asynccontextmanager
import importlib
import json
from types import SimpleNamespace as Obj
from unittest import IsolatedAsyncioTestCase, TestCase, mock, skipIf

from aiohttp import WSMsgType
import test_live as fixture  # registers the isolated integration package

sdp = importlib.import_module("private_live_under_test.white_sdp")
try:
    from homeassistant.components.camera import WebRTCAnswer, WebRTCCandidate, WebRTCError
    from webrtc_models import RTCIceCandidateInit
except ImportError:
    rtc = None
else:
    rtc = importlib.import_module("private_live_under_test.white_rtc")

REMOTE = "candidate:91 1 udp 200 203.0.113.24 6400 typ host"
EARLY = "candidate:17 1 udp 300 192.0.2.17 8100 typ host"
LATE = "candidate:18 1 udp 400 192.0.2.18 8200 typ srflx raddr 0.0.0.0 rport 0"
SESSION = "session-secret-local-lab"
KEY = "private-browser-identifier"
DEVICE = 8712345
OFFER = (
    "v=0\r\no=- 8271923746 3 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
    "a=group:BUNDLE mic vid\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:mic\r\na=sendrecv\r\na=rtpmap:111 opus/48000/2\r\n"
    "m=video 9 UDP/TLS/RTP/SAVPF 93\r\na=mid:vid\r\na=recvonly\r\na=rtpmap:93 H264/90000\r\n"
    "a=ice-pwd:test-private-ice-password\r\na=end-of-candidates\r\n"
)
ANSWER = OFFER.replace("a=recvonly", "a=sendonly")


def ice(line=EARLY, idx=None, mid="vid"):
    return Obj(candidate=line, sdp_mid=mid, sdp_m_line_index=idx)


class WhiteDescriptionTests(TestCase):
    def test_early_ice_by_mid_deduplicated_and_before_end_marker(self):
        offer = sdp.Offer(OFFER.replace("\r\n", "\n"))
        self.assertIsNone(offer.candidate(ice(), True))
        self.assertIsNone(offer.candidate(ice(idx=1), False))
        text = offer.text()
        self.assertEqual(text.count(EARLY), 1)
        self.assertIn("a=" + EARLY + "\r\na=end-of-candidates", text)
        self.assertNotIn(EARLY, text.split("m=video")[0])
        self.assertIn("a=recvonly", text.split("m=video")[0])
        self.assertNotIn("a=sendrecv", text)
        self.assertTrue(offer.audio)

    def test_already_embedded_and_different_media(self):
        text = OFFER.replace("a=end-of-candidates", "a=" + EARLY)
        offer = sdp.Offer(text)
        self.assertIsNone(offer.candidate(ice(), False))
        self.assertEqual(offer.candidate(ice(mid="mic"), False), {"ice": EARLY, "mlineindex": 0})
        self.assertEqual(offer.candidate(ice("a=" + LATE), False), {"ice": LATE, "mlineindex": 1})

    def test_candidate_boundaries_and_cap(self):
        offer = sdp.Offer(OFFER)
        for value in (ice(mid="missing"), ice(idx=-1), ice(idx=2), ice(idx=True), ice(""),
                      ice("ice:"), ice(LATE + "\r\na=bogus"), ice(LATE + "x" * 2048)):
            self.assertIsNone(offer.candidate(value, False))
        self.assertFalse(offer.known)
        for n in range(80):
            offer.candidate(ice(EARLY.replace(":17 ", f":{n} ")), False)
        self.assertEqual(len(offer.known), 64)

    def test_reject_malformed_or_non_h264(self):
        for value in (None, "", "v=0\r\n", OFFER + "\x00", OFFER + "x" * 8200,
                      OFFER.replace("H264", "VP8"), OFFER.replace("m=video 9", "m=video 0"),
                      OFFER.replace("a=recvonly", "a=inactive"), OFFER + "m=audio 9\r\n" * 12):
            with self.subTest(length=len(value or "")), self.assertRaises(sdp.SignalError):
                sdp.Offer(value)
        with self.assertRaises(sdp.SignalError):
            sdp.Offer(OFFER).answer(ANSWER.replace("H264", "VP9"))

    def test_no_talkback_and_answer_direction(self):
        offer = sdp.Offer(OFFER.replace("a=sendrecv", "a=sendonly"))
        self.assertFalse(offer.audio)
        self.assertNotIn("a=sendonly", offer.text())
        answer = sdp.Offer(OFFER).answer(ANSWER)
        self.assertNotIn("a=sendrecv", answer)
        self.assertIn("a=sendonly", answer)

    def test_zero_port_only_with_correct_bundle_group(self):
        bundled = OFFER.replace("m=video 9", "m=video 0").replace(
            "a=mid:vid", "a=mid:vid\r\na=bundle-only")
        self.assertIn("a=bundle-only", sdp.Offer(bundled).text())
        with self.assertRaises(sdp.SignalError):
            sdp.Offer(bundled.replace("BUNDLE mic vid", "BUNDLE mic"))


class FakeSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def send_json(self, packet, *, dumps=json.dumps):
        packet = json.loads(dumps(packet))
        self.sent.append(packet)
        self.outgoing.put_nowait(packet)
        if packet["method"] == "close":
            self.reply("close", session_id=packet["body"]["session_id"])

    async def receive(self):
        return await self.incoming.get()

    def reply(self, method, *, dialog=None, binary=False, **fields):
        item = {"method": method, "body": fields}
        if dialog is not None:
            item["dialog_id"] = dialog
        data = json.dumps(item)
        self.incoming.put_nowait(Obj(type=WSMsgType.BINARY if binary else WSMsgType.TEXT,
                                    data=data.encode() if binary else data))


@skipIf(rtc is None, "Home Assistant is not installed")
class WhiteSessionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ws = FakeSocket()
        self.hass = Obj(async_create_background_task=lambda coro, *a, **kw: asyncio.create_task(coro))
        self.cam = object()
        self.changes = []
        self.events = []
        self.connects = []
        self.lock = asyncio.Lock()
        self.preload = mock.AsyncMock(return_value=False)
        self.direct = rtc.Direct(self.lock, lambda: self.cam,
                                 lambda: self.changes.append(self.direct.attributes()))

        @asynccontextmanager
        async def connect(camera):
            self.connects.append(camera)
            try:
                yield self.ws, DEVICE
            finally:
                self.ws.closed = True

        self.enterContext(mock.patch.object(rtc.white_cloud, "connect", connect))
        self.enterContext(mock.patch.object(rtc, "GATHER", 0.0))
        self.enterContext(mock.patch.object(rtc, "CLOSE_WAIT", 0.1))
        self.addAsyncCleanup(self.direct.close)

    def start(self, key=KEY):
        self.direct.offer(self.hass, key, OFFER, self.events.append, self.preload)
        return self.direct.call.task

    async def sent(self, method):
        packet = await asyncio.wait_for(self.ws.outgoing.get(), 5)
        self.assertEqual(packet["method"], method)
        self.assertEqual(packet["body"]["doorbot_id"], DEVICE)
        self.assertEqual(packet["dialog_id"], self.ws.sent[0]["dialog_id"])
        self.assertEqual(packet["riid"], self.ws.sent[0]["riid"])
        if method == "live_view":
            self.assertNotIn("session_id", packet["body"])
        else:
            self.assertEqual(packet["body"]["session_id"], SESSION)
        return packet["body"]

    async def joined(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("session_created", session_id=SESSION)
        self.ws.reply("sdp", sdp=ANSWER)
        await self.sent("activate_session")
        return task

    async def settled(self, task, result):
        await asyncio.wait_for(asyncio.shield(task), 5)
        self.assertIsNone(self.direct.call)
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.direct.result, result)
        if self.connects:
            self.assertTrue(self.ws.closed)
        report = str(self.changes) + str(self.direct.attributes())
        report += str([ev for ev in self.events if isinstance(ev, WebRTCError)])
        for private in (*fixture.PRIVATE, KEY, SESSION, str(DEVICE), "test-private-ice-password",
                        "192.0.2.17", "203.0.113.24", "8271923746"):
            self.assertNotIn(private, report)

    async def test_early_late_and_reverse_trickle_ice(self):
        task = self.start()
        self.direct.candidate(KEY, RTCIceCandidateInit(EARLY, sdp_mid="vid"))
        body = await self.sent("live_view")
        self.assertEqual(body["sdp"].count(EARLY), 1)
        self.assertEqual(body["stream_options"], {"audio_enabled": True, "video_enabled": True})
        self.direct.candidate(KEY, RTCIceCandidateInit(LATE, sdp_m_line_index=1))
        self.direct.candidate(KEY, RTCIceCandidateInit(LATE, sdp_m_line_index=1))
        self.ws.reply("session_created", session_id=SESSION)
        sent = await self.sent("ice")
        self.assertEqual((sent["ice"], sent["mlineindex"]), (LATE, 1))
        self.ws.reply("ice", ice=REMOTE, mlineindex="1", binary=True)
        self.ws.reply("sdp", type="answer", sdp=ANSWER)
        await self.sent("activate_session")
        self.assertEqual([type(e) for e in self.events], [WebRTCAnswer, WebRTCCandidate])
        self.assertEqual(self.events[1].candidate.candidate, REMOTE)
        self.assertEqual(self.events[1].candidate.sdp_m_line_index, 1)
        self.ws.reply("ice", ice="a=" + REMOTE, mlineindex=0)
        self.ws.reply("ping")
        await self.sent("pong")
        self.assertEqual(self.events[-1].candidate.sdp_m_line_index, 0)
        self.direct.stop(KEY)
        await self.settled(task, rtc.ENDED_VIEWER)
        await self.sent("close")
        self.assertIn("acknowledged", self.direct.diagnostic)
        self.assertEqual(self.direct.attributes()["last_live_protocol"], "WebRTC")
        self.assertEqual(self.direct.attributes()["last_live_evidence"], "SDP answer received")
        self.assertEqual(len(self.connects), 1)
        self.assertEqual(len(self.direct.history), 1)

    async def test_stale_messages_and_wrong_keys_are_ignored(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("error", dialog="wrong", reason={"code": 41})
        self.ws.reply("session_created", session_id="wrong", doorbot_id=111)
        self.ws.reply("session_created", session_id=SESSION)
        self.ws.reply("sdp", session_id="old", sdp="invalid")
        self.ws.reply("ice", session_id="old", ice=REMOTE)
        self.ws.reply("close", session_id="old")
        self.ws.reply("sdp", session_id=SESSION, sdp=ANSWER)
        self.ws.reply("sdp", session_id=SESSION, sdp=ANSWER)
        await self.sent("activate_session")
        self.direct.stop("other-session")
        self.direct.candidate("old-browser", RTCIceCandidateInit(LATE))
        self.ws.reply("ping")
        await self.sent("pong")
        self.assertEqual([type(e) for e in self.events], [WebRTCAnswer])
        self.direct.stop(KEY)
        await self.settled(task, rtc.ENDED_VIEWER)
        await self.sent("close")
        self.assertTrue(self.ws.outgoing.empty())

    async def test_busy_no_retry_no_sensitive_payload(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("error", reason={"code": "41", "text": fixture.SERVER_TEXT})
        await self.settled(task, rtc.ENDED_FAILED)
        self.assertIn("41", self.direct.detail)
        self.assertGreater(self.direct.until - rtc.monotonic(), 290)
        self.direct.offer(self.hass, "next", OFFER, self.events.append, self.preload)
        self.assertIsInstance(self.events[-1], WebRTCError)
        self.assertIn("resting", self.events[-1].message)
        self.assertEqual(len(self.connects), 1)
        self.assertEqual(len(self.ws.sent), 1)

    async def test_invalid_signalling_message_sanitized(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("session_created", session_id=SESSION)
        self.ws.incoming.put_nowait(Obj(type=WSMsgType.TEXT, data=fixture.SERVER_TEXT))
        await self.settled(task, rtc.ENDED_FAILED)
        self.assertIn("Invalid", self.direct.detail)
        self.assertIsInstance(self.events[-1], WebRTCError)
        await self.sent("close")

    async def test_existing_view_and_concurrent_viewer(self):
        task = await self.joined()
        second = []
        self.direct.offer(self.hass, "other", OFFER, second.append, self.preload)
        self.assertIsInstance(second[0], WebRTCError)
        self.assertEqual(self.direct.call.key, KEY)
        self.assertTrue(self.lock.locked())
        self.direct.stop(KEY)
        self.direct.stop(KEY)
        await self.settled(task, rtc.ENDED_VIEWER)
        self.assertEqual([p["method"] for p in self.ws.sent].count("close"), 1)
        self.direct.offer(self.hass, "again", OFFER, second.append, self.preload)
        self.assertIn("resting", second[-1].message)
        self.assertEqual(len(self.connects), 1)

    async def test_other_model_holds_global_lock(self):
        async with self.lock:
            self.direct.offer(self.hass, KEY, OFFER, self.events.append, self.preload)
            self.assertIsNone(self.direct.call)
            self.assertEqual(len(self.connects), 0)
            self.assertTrue(self.lock.locked())
            self.assertIn("Another", self.events[-1].message)

    async def test_viewer_leaves_before_first_await(self):
        task = self.start()
        self.direct.stop(KEY)
        await self.settled(task, rtc.ENDED_VIEWER)
        self.assertEqual(self.connects, [])
        self.assertFalse(self.direct.history)

    async def test_close_after_request_before_session(self):
        task = self.start()
        await self.sent("live_view")
        self.direct.stop(KEY)
        self.ws.reply("session_created", session_id=SESSION)
        await self.settled(task, rtc.ENDED_VIEWER)
        await self.sent("close")
        self.assertIn("acknowledged", self.direct.diagnostic)

    async def test_shutdown_releases_lock_no_restart(self):
        task = await self.joined()
        await asyncio.wait_for(self.direct.close(), 5)
        await self.settled(task, rtc.ENDED_STOPPED)
        await self.sent("close")
        self.direct.until = 0
        self.direct.offer(self.hass, "other", OFFER, self.events.append, self.preload)
        self.assertIsNone(self.direct.call)
        self.assertEqual(len(self.connects), 1)

    async def test_reject_preload_before_cloud(self):
        self.preload.return_value = True
        await self.settled(self.start(), rtc.ENDED_FAILED)
        self.assertIn("preload", self.direct.detail)
        self.assertFalse(self.connects)
        self.assertFalse(self.direct.history)

    async def test_invalid_description_refused_before_cloud(self):
        self.direct.offer(self.hass, KEY, fixture.SERVER_TEXT, self.events.append, self.preload)
        self.assertIsNone(self.direct.call)
        self.assertNotIn(fixture.PRIVATE[0], str(self.direct.attributes()))
        self.assertIsInstance(self.events[0], WebRTCError)
        self.assertFalse(self.connects)

    async def test_server_malformed_answer_sanitized_and_closed(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("session_created", session_id=SESSION)
        self.ws.reply("sdp", sdp=fixture.SERVER_TEXT)
        await self.settled(task, rtc.ENDED_FAILED)
        self.assertIsInstance(self.events[-1], WebRTCError)
        await self.sent("close")
        self.assertGreater(self.direct.until - rtc.monotonic(), 10)

    async def test_peer_shutdown_sanitizes_reason(self):
        task = await self.joined()
        self.ws.reply("session_ended", reason={"code": "15", "text": fixture.SERVER_TEXT})
        await self.settled(task, rtc.ENDED_UPSTREAM)
        self.assertIn("15", self.direct.detail)
        self.assertTrue(self.ws.outgoing.empty())

    async def test_transport_error_does_not_leak(self):
        self.preload.side_effect = RuntimeError(fixture.SERVER_TEXT)
        await self.settled(self.start(), rtc.ENDED_FAILED)
        self.assertIsInstance(self.events[0], WebRTCError)
        self.assertFalse(self.connects)

    async def test_timeout_before_answer_still_closes(self):
        self.enterContext(mock.patch.object(rtc, "START_SECONDS", 0.5))
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("session_created", session_id=SESSION)
        await self.settled(task, rtc.ENDED_FAILED)
        self.assertIn("Timed out", self.direct.detail)
        self.assertIsNone(self.direct.attributes()["last_live_protocol"])
        self.assertEqual(self.direct.attributes()["last_live_evidence"], "No SDP answer")
        await self.sent("close")

    async def test_timeout_after_activation_stops_once(self):
        self.enterContext(mock.patch.object(rtc, "VIEW_SECONDS", 0.2))
        task = await self.joined()
        await self.settled(task, rtc.ENDED_LIMIT)
        await self.sent("close")
        self.assertTrue(self.ws.outgoing.empty())

    async def test_viewing_limit_is_announced_and_the_players_restart_is_refused(self):
        # New in 0.1.9. Home Assistant's player starts a stream again by itself
        # when it is sent an error, once and a second later, and also when its
        # connection dies, which it notices only much later. Until 0.1.8 the
        # viewing limit sent it nothing, so its restart came after the rest and
        # was accepted: one view left open became one view after another.
        self.enterContext(mock.patch.object(rtc, "VIEW_SECONDS", 0.2))
        task = await self.joined()
        await self.settled(task, rtc.ENDED_LIMIT)
        told = [ev.message for ev in self.events if isinstance(ev, WebRTCError)]
        self.assertEqual(told, ["The live view reached its time limit. Open the camera again to continue"])
        # The player's restart, a second later: refused, and nobody is asked.
        self.direct.offer(self.hass, "restart", OFFER, self.events.append, self.preload)
        self.assertIsNone(self.direct.call)
        self.assertIn("resting", self.events[-1].message)
        self.assertEqual(len(self.connects), 1)
        self.assertEqual(len(self.direct.history), 1)
        self.assertEqual(len([packet for packet in self.ws.sent if packet["method"] == "live_view"]), 1)

    async def test_a_viewer_who_closed_the_view_is_sent_no_error(self):
        # The other side of the same line: whoever ended the view themselves has
        # nothing to be told, and must not be made to start again.
        task = await self.joined()
        self.direct.stop(KEY)
        await self.settled(task, rtc.ENDED_VIEWER)
        self.assertEqual([ev for ev in self.events if isinstance(ev, WebRTCError)], [])

    async def test_a_view_ended_by_shutdown_is_sent_no_error(self):
        task = await self.joined()
        await asyncio.wait_for(self.direct.close(), 5)
        await self.settled(task, rtc.ENDED_STOPPED)
        self.assertEqual([ev for ev in self.events if isinstance(ev, WebRTCError)], [])

    async def test_a_view_blink_ended_is_still_reported_in_blinks_terms(self):
        # Unchanged by 0.1.9: an end that has a reason keeps its own text.
        task = await self.joined()
        self.ws.reply("close", session_id=SESSION, reason={"code": 10})
        await self.settled(task, rtc.ENDED_UPSTREAM)
        told = [ev.message for ev in self.events if isinstance(ev, WebRTCError)]
        self.assertEqual(len(told), 1)
        self.assertNotIn("time limit", told[0])

    async def test_daily_cap_and_history_expiry(self):
        now = rtc.monotonic()
        self.direct.history.extend([(now - rtc.DAY_SECONDS - 3, 100), (now, 10)])
        self.assertEqual(self.direct.seconds(), 10)
        self.enterContext(mock.patch.object(rtc, "DAILY_LIVE_SECONDS", 10.5))
        self.direct.offer(self.hass, KEY, OFFER, self.events.append, self.preload)
        self.assertIsNone(self.direct.call)
        self.assertIn("Daily", self.events[-1].message)
        self.assertFalse(self.connects)
        self.direct.history.clear()
        task = await self.joined()
        self.direct.stop(KEY)
        await self.settled(task, rtc.ENDED_VIEWER)
