"""Regression checks for the field report, with synthetic replies only."""

import asyncio
from unittest import IsolatedAsyncioTestCase, skipIf

import test_white_rtc as base


@skipIf(base.rtc is None, "Home Assistant is not installed")
class SessionReportTests(IsolatedAsyncioTestCase):
    asyncSetUp = base.WhiteSessionTests.asyncSetUp
    start = base.WhiteSessionTests.start
    sent = base.WhiteSessionTests.sent
    settled = base.WhiteSessionTests.settled

    async def test_formats_are_counts_only(self):
        cases = [
            ("control characters", "hidden\nline"), ("unsupported type", {"hidden": 3}),
            ("non-ASCII", "hiddené"), ("empty or zero", " "), ("number out of range", -1),
            ("too long", "hidden" * 3000),
        ]
        call = base.rtc._Call(base.KEY, base.sdp.Offer(base.OFFER), self.events.append)
        for why, sid in cases:
            self.assertFalse(call.belongs({"method":"session_created", "body":{"session_id":sid}}))
            self.assertIn(why + " 1", call.diagnostic())
        self.assertIn("ID format none", call.diagnostic())
        self.assertNotIn("hidden", call.diagnostic())
        self.assertIsNone(call.session)

    async def test_answer_reports_candidates_without_addresses(self):
        task = self.start()
        await self.sent("live_view")
        self.ws.reply("session_created", session_id=base.SESSION)
        self.ws.reply("sdp", type="answer", sdp=base.ANSWER.replace(
            "a=end-of-candidates", "a=" + base.REMOTE + "\r\na=end-of-candidates"))
        await self.sent("activate_session")
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        self.assertIn("Blink ICE 0 separate, 1 in answer", self.direct.diagnostic)
        self.assertIn("ID format text up to 256", self.direct.diagnostic)

    async def test_early_viewer_exit_preserves_rejection(self):
        task = self.start()
        await self.sent("live_view")
        for method in ("session_created", "session_started", "sdp", "other1", "other2",
                       "other3", "other4", "close"):
            self.ws.reply(method, session_id={"hidden": 1})
        async with asyncio.timeout(3):
            while self.direct.call.frames < 8:
                await asyncio.sleep(0.01)
        self.direct.stop(base.KEY)
        await self.settled(task, base.rtc.ENDED_VIEWER)
        self.assertIn("No session accepted", self.direct.detail)
        self.assertIn("unsupported type 8", self.direct.diagnostic)
        self.assertNotIn("hidden", str(self.direct.attributes()))
        self.assertFalse(self.events)
        self.assertEqual(len(self.ws.sent), 1)
