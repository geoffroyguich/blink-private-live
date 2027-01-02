"""Synthetic pre-session failures and safe WebRTC telemetry on the White route."""

import asyncio
from unittest import IsolatedAsyncioTestCase, mock, skipIf

import test_white_rtc as base


@skipIf(base.rtc is None, "Home Assistant is not installed")
class WhiteTraceTests(IsolatedAsyncioTestCase):
    # Share the stand-in and lifecycle/privacy assertions without collecting
    # the original test methods a second time.
    asyncSetUp = base.WhiteSessionTests.asyncSetUp
    start = base.WhiteSessionTests.start
    sent = base.WhiteSessionTests.sent
    joined = base.WhiteSessionTests.joined
    settled = base.WhiteSessionTests.settled

    def trace(self, *phrases):
        text = self.direct.attributes()["last_live_view_diagnostics"]
        for phrase in phrases:
            self.assertIn(phrase, text)
        for item in ("192.0.2.18", "foreign-session-secret", "unknown-message-secret",
                     "foreign-dialog-secret", str(base.DEVICE + 1), base.REMOTE, base.LATE):
            self.assertNotIn(item, text)
        if self.ws.sent:
            for field in ("dialog_id", "riid"):
                self.assertNotIn(self.ws.sent[0][field], text)

    def short_start(self):
        self.enterContext(mock.patch.object(base.rtc, "START_SECONDS", 0.5))
        return self.start()

    async def test_silent_peer_after_four_embedded_candidates(self):
        task = self.short_start()
        for n in range(4):
            self.direct.candidate(base.KEY, base.ice(base.EARLY.replace(":17 ", f":{n} ")))
        packet = await self.sent("live_view")
        self.assertEqual(packet["sdp"].count("a=candidate:"), 4)
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.trace("live request sent", "received 0", "embedded 4", "sent late 0")
        self.assertEqual(len(self.ws.sent), 1)
        self.assertIsInstance(self.events[-1], base.WebRTCError)

    async def test_eight_local_candidates_do_not_prove_transmission(self):
        task = self.short_start()
        packet = await self.sent("live_view")
        self.assertNotIn("a=candidate:", packet["sdp"])
        for n in range(8):
            self.direct.candidate(base.KEY, base.ice(base.LATE.replace(":18 ", f":{n} ")))
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.trace("received 0", "embedded 0", "queued 8", "sent late 0")
        self.assertEqual([m["method"] for m in self.ws.sent], ["live_view"])

    async def test_nonmatching_messages_cannot_start_a_view(self):
        task = self.short_start()
        await self.sent("live_view")
        self.ws.reply("session_created", dialog="foreign-dialog-secret", session_id=base.SESSION)
        self.ws.reply("session_created", doorbot_id=base.DEVICE + 1, session_id=base.SESSION)
        self.ws.reply("unknown-message-secret", arbitrary=base.fixture.SERVER_TEXT)
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.trace("received 3", "dialog 1", "device 1", "other 1")
        self.assertEqual([m["method"] for m in self.ws.sent], ["live_view"])
        self.assertFalse(any(isinstance(ev, base.WebRTCAnswer) for ev in self.events))

    async def test_unknown_method_and_secret_text_stay_private(self):
        task = self.short_start()
        await self.sent("live_view")
        self.ws.reply("unknown-message-secret", reason={"code": 41, "text": base.fixture.SERVER_TEXT})
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.trace("received 1", "other 1")
        self.assertNotIn("unknown-message-secret", self.direct.detail)
        self.assertLess(self.direct.until - base.rtc.monotonic(), 60)

    async def test_no_matching_dialog_means_no_placeholder_device(self):
        task = self.short_start()
        await self.sent("live_view")
        self.ws.reply("session_created", doorbot_id=None, session_id=base.SESSION)
        self.ws.reply("session_created", doorbot_id=0, session_id=base.SESSION)
        self.ws.reply("session_created", doorbot_id=0, session_id=base.SESSION,
                      dialog="foreign-dialog-secret")
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.trace("received 3", "device 2", "dialog 1")
        self.assertEqual(len(self.ws.sent), 1)

    async def accept_placeholder(self, marker):
        task = self.start()
        await self.sent("live_view")
        dialog = self.ws.sent[0]["dialog_id"]
        self.ws.reply("session_created", dialog=dialog, doorbot_id=marker, session_id=base.SESSION)
        self.ws.reply("sdp", dialog=dialog, doorbot_id=base.DEVICE, session_id=base.SESSION,
                      sdp=base.ANSWER)
        await self.sent("activate_session")
        self.assertEqual(sum(isinstance(e, base.WebRTCAnswer) for e in self.events), 1)
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        await self.sent("close")
        self.trace("activation sent")

    async def test_null_device_for_exact_dialog(self):
        await self.accept_placeholder(None)

    async def test_zero_device_for_exact_dialog(self):
        await self.accept_placeholder(0)

    async def test_matching_dialog_must_not_override_real_device_mismatch(self):
        task = self.short_start()
        await self.sent("live_view")
        self.ws.reply("session_created", dialog=self.ws.sent[0]["dialog_id"],
                      doorbot_id=base.DEVICE + 1, session_id=base.SESSION)
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.trace("received 1", "device 1")
        self.assertEqual(len(self.ws.sent), 1)

    async def test_empty_session_error_before_assignment_preserves_busy_code_only(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("close", session_id="", dialog=self.ws.sent[0]["dialog_id"],
                      reason={"code": "41", "text": base.fixture.SERVER_TEXT})
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.assertIn("41", self.direct.detail)
        self.assertGreater(self.direct.until - base.rtc.monotonic(), 290)
        self.trace("received 1")
        self.assertEqual(len(self.ws.sent), 1)

    async def test_stale_error_is_counted_without_changing_active_session(self):
        task = await self.joined()
        self.ws.reply("close", session_id="foreign-session-secret", reason={"code":41})
        self.ws.reply("ping", session_id=base.SESSION)
        await self.sent("pong")
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        await self.sent("close")
        self.assertLess(self.direct.until - base.rtc.monotonic(), 60)
        self.trace("session 1")

    async def test_pending_send_timeout_is_not_reported_as_delivered(self):
        entered = asyncio.Event()

        async def blocked(packet, **kwargs):
            self.assertEqual(packet["method"], "live_view")
            entered.set()
            await asyncio.Event().wait()

        self.ws.send_json = blocked
        task = self.short_start()
        await asyncio.wait_for(entered.wait(), 4)
        self.trace("live request pending")
        await self.settled(task, base.rtc.ENDED_FAILED)
        self.assertNotIn("live request sent", self.direct.diagnostic)
        self.trace("received 0")
        self.assertFalse(self.ws.sent)

    async def test_late_candidates_queued_until_session_then_sent_once(self):
        task = self.start()
        await self.sent("live_view")
        for _ in range(2):
            self.direct.candidate(base.KEY, base.ice(base.LATE))
        self.trace("embedded 0", "queued 1", "sent late 0")
        self.ws.reply("session_created", session_id=base.SESSION)
        await self.sent("ice")
        self.ws.reply("sdp", sdp=base.ANSWER)
        await self.sent("activate_session")
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        await self.sent("close")
        self.assertEqual(sum(m["method"] == "ice" for m in self.ws.sent), 1)
        self.trace("embedded 0", "sent late 1")
