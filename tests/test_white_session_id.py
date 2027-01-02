"""Exercise opaque Blink session IDs on a synthetic, in-memory connection."""

import asyncio
from unittest import IsolatedAsyncioTestCase, skipIf

import test_white_rtc as base


def synthetic(length):
    """Printable JSON-sensitive test text with a marked prefix and suffix."""
    return ('lab-secret-"' + '\\+/=x' * length)[:length - 12] + "-private-end"


@skipIf(base.rtc is None, "Home Assistant is not installed")
class WhiteSessionIdTests(IsolatedAsyncioTestCase):
    asyncSetUp = base.WhiteSessionTests.asyncSetUp
    start = base.WhiteSessionTests.start
    settled = base.WhiteSessionTests.settled

    async def begin(self):
        task = self.start()
        await base.WhiteSessionTests.sent(self, "live_view")
        return task

    def reply(self, method, sid, **fields):
        self.ws.reply(method, dialog=self.ws.sent[0]["dialog_id"],
                      doorbot_id=base.DEVICE, session_id=sid, **fields)

    async def expect_wire(self, method, sid):
        packet = await asyncio.wait_for(self.ws.outgoing.get(), 2)
        self.assertEqual(packet["method"], method)
        self.assertEqual(packet["dialog_id"], self.ws.sent[0]["dialog_id"])
        self.assertEqual(packet["body"]["doorbot_id"], base.DEVICE)
        actual = packet["body"]["session_id"]
        self.assertIs(type(actual), type(sid))
        self.assertTrue(actual == sid, "session ID must survive JSON unchanged")

    def private(self):
        report = str(self.changes) + str(self.direct.attributes())
        report += str([ev for ev in self.events if isinstance(ev, base.WebRTCError)])
        for value in ('lab-secret', 'private-end', 'private-method', 'private-reason',
                      self.ws.sent[0]['dialog_id'], self.ws.sent[0]['riid']):
            self.assertNotIn(value, report)

    def fresh_call(self):
        return base.rtc._Call(base.KEY, base.sdp.Offer(base.OFFER), self.events.append)

    def test_length_boundary_and_printable_json_characters(self):
        for length in (255, 256, 257, 1024, 16384):
            with self.subTest(length=length):
                sid = synthetic(length)
                self.assertEqual(len(sid), length)
                call = self.fresh_call()
                self.assertTrue(call.belongs({"method": "session_created", "body": {"session_id": sid}}))
                self.assertTrue(call.session == sid)
                self.assertNotIn("lab-secret", call.diagnostic())

    def test_bad_ids_cannot_bind(self):
        for value in ("", "0", "  ", "\x00", "a\rb", "a\nb", "a\tb", "a\x7fb",
                      "a\u00e9b", synthetic(16385), -1, 0, 2**64, 1.0, True, False, [], {}):
            with self.subTest(kind=type(value).__name__, size=len(str(value))):
                call = self.fresh_call()
                self.assertFalse(call.belongs({"method": "session_created", "body": {"session_id": value}}))
                self.assertIsNone(call.session)
                self.assertNotIn("lab-secret", call.diagnostic())

    def test_numeric_identifiers_keep_type_and_range(self):
        for value in (1, 2**64 - 1):
            with self.subTest(value=value):
                call = self.fresh_call()
                self.assertTrue(call.belongs({"method": "session_started", "body": {"session_id": value}}))
                self.assertIs(type(call.session), int)
                self.assertEqual(call.session, value)
                self.assertFalse(call.belongs({"method": "close", "body": {"session_id": str(value)}}))

    async def test_eight_message_shape_with_a_hypothetical_long_id(self):
        # Only the method counts are known. Order, ID and answer are synthetic.
        sid = synthetic(2048)
        task = await self.begin()
        self.reply("session_created", sid)
        self.reply("session_started", sid)
        for i in range(4):
            self.reply(f"private-method-{i}", sid)
        self.reply("sdp", sid, type="answer", sdp=base.ANSWER)
        await self.expect_wire("activate_session", sid)
        self.reply("close", sid, reason={"code": 15, "text": "private-reason"})
        await self.settled(task, base.rtc.ENDED_UPSTREAM)
        self.assertEqual(sum(isinstance(e, base.WebRTCAnswer) for e in self.events), 1)
        self.assertEqual([m["method"] for m in self.ws.sent], ["live_view", "activate_session"])
        for label in ("received 8", "other 4", "session assigned", "activation sent"):
            self.assertIn(label, self.direct.diagnostic)
        self.private()

    async def test_maximum_id_round_trips_for_activation_ice_ping_and_close(self):
        sid = synthetic(16384)
        task = await self.begin()
        self.reply("session_created", sid)
        self.reply("sdp", sid, binary=True, sdp=base.ANSWER)
        await self.expect_wire("activate_session", sid)
        self.direct.candidate(base.KEY, base.ice(base.LATE))
        await self.expect_wire("ice", sid)
        self.reply("ping", sid)
        await self.expect_wire("pong", sid)
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        await self.expect_wire("close", sid)
        self.assertIn("acknowledged", self.direct.diagnostic)
        self.assertTrue(self.ws.outgoing.empty())
        self.private()

    async def test_stale_suffix_cannot_hijack_a_long_session(self):
        sid = synthetic(2048)
        stale = sid[:-1] + 'D'
        task = await self.begin()
        self.reply("session_created", sid)
        self.reply("sdp", stale, sdp="bad")
        self.reply("ice", stale, ice=base.REMOTE)
        self.reply("close", stale, reason={"code": 41})
        self.reply("sdp", sid, sdp=base.ANSWER)
        await self.expect_wire("activate_session", sid)
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        await self.expect_wire("close", sid)
        self.assertEqual([type(e) for e in self.events], [base.WebRTCAnswer])
        self.assertLess(self.direct.until - base.rtc.monotonic(), 60)
        self.assertIn("session 3", self.direct.diagnostic)
        self.private()

    async def test_oversize_and_unknown_method_cannot_capture_the_next_session(self):
        task = await self.begin()
        sid = synthetic(257)
        self.reply("session_created", synthetic(16385))
        self.reply("private-method", synthetic(16384))
        self.ws.reply("session_created", dialog="foreign", session_id=synthetic(1024))
        self.ws.reply("session_created", doorbot_id=base.DEVICE + 1, session_id=synthetic(512))
        self.reply("session_created", sid)
        self.reply("sdp", sid, sdp=base.ANSWER)
        await self.expect_wire("activate_session", sid)
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        await self.expect_wire("close", sid)
        self.assertIn("dialog 1, device 1, session 1", self.direct.diagnostic)
        self.private()
