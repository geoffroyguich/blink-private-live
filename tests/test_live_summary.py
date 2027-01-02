"""Model and last-request diagnostics plus the visible manual refresh results."""

from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template


class ReportTests(unittest.IsolatedAsyncioTestCase):
    cam = "camera.garden"

    @classmethod
    def setUpClass(cls):
        pkg = ModuleType("private_summary")
        pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/blink_private_live")]
        with patch.dict(sys.modules, {pkg.__name__: pkg}):
            cls.models = import_module(pkg.__name__ + ".models")
            cls.ui = import_module(pkg.__name__ + ".dashboard")
            cls.live = import_module(pkg.__name__ + ".live")
            cls.relay = import_module(pkg.__name__ + ".relay")
            cls.camera = import_module(pkg.__name__ + ".camera")

    async def asyncSetUp(self):
        self.hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        self.addCleanup(self.hass.import_executor.shutdown)
        self.set_state = self.hass.states.async_set
        self.photo = self.ui._photo_note(self.cam)
        self.status = self.ui._status_card(self.cam, "Garden")["cards"][-1]["content"]

    def render(self, text):
        return Template(text, self.hass).async_render(parse_result=False).strip()

    def test_family_inference(self):
        for code, expected in (
            ("Catalina", "Indoor / Outdoor (3rd gen)"), ("sedona", "Outdoor 4"),
            ("white", "Indoor (1st gen)"), ("XT", "XT"), ("XT2", "XT2"),
            ("orchid", "Video Doorbell"), ("lotus", "Video Doorbell"),
            ("owl", "Mini"), ("hawk", "Mini 2"), ("superior", "Wired Floodlight"),
        ):
            with self.subTest(code=code):
                cam = NS(product_type=code)
                self.assertEqual(self.models.model_name(cam), code.lower())
                self.assertEqual(self.models.family(cam), expected)

    def test_routing_category_is_only_a_fallback(self):
        for kind, expected in (("doorbell", "Video Doorbell"), ("mini", "Mini / wired camera"),
                               ("", "Unknown"), ("private-value", "Unknown")):
            cam = NS(product_type="secret", camera_type=kind)
            self.assertEqual(self.models.family(cam), expected)
            self.assertEqual(self.models.model_name(cam), "unlisted")
        self.assertEqual(self.models.family(NS(product_type="superior", camera_type="mini")),
                         "Wired Floodlight")

    def test_offers_have_no_address_or_arbitrary_scheme(self):
        for server, expected in ((None, None), ([], None), ("immis", None),
                                 ("immis://private", "IMMIS"), ("RTSPS://private", "RTSPS"),
                                 ("rtsp://private", "RTSP"), ("secret://private", "Other")):
            self.assertEqual(self.live._offer({"server": server}), expected)

    def test_diagnostics_cannot_break_cleanup_or_report_untrusted_protocol(self):
        class Broken:
            @property
            def _pl(self):
                raise ValueError("sensitive")
        read = self.relay._observation
        self.assertEqual(read(Broken(), None, "end"), (None, "Unavailable"))
        self.assertEqual(read(None, "sensitive", "end"), (None, "No protocol observed"))
        facts = NS(offered_protocol="IMMIS", first_video=1.0, video_bytes=0)
        self.assertEqual(read(NS(_pl=facts), None, "end"), ("IMMIS", "No video received"))

    async def test_model_does_not_start_a_request_or_predict_the_protocol(self):
        ctx = NS(server_memories=[], relays=[], session_lock=NS(limit=3))
        for cls, code, expected_path in (
            (self.camera.PrivateLiveCamera, "orchid", "Blink relay"),
            (self.camera.PrivateLiveCamera, "white", "Blink relay"),
            (self.camera.DirectWhiteCamera, "white", "Direct WebRTC"),
            (self.camera.PrivateLiveCamera, "private-value", "Blink relay"),
        ):
            cam = NS(product_type=code, name="Fixture", serial="fixture-serial")
            entity = cls("fake", cam, ctx, NS(options={}))
            entity.hass = self.hass
            with patch.object(entity, "_current_camera", return_value=cam):
                attrs = entity.extra_state_attributes
            self.assertEqual(attrs["live_view_path"], expected_path)
            self.assertIsNone(attrs["last_live_protocol"])
            self.assertEqual(attrs["last_live_evidence"], "No attempt yet")
            self.assertEqual(attrs["live_seconds_last_24h"], 0)
            self.assertNotIn("private-value", str(attrs))
            self.assertNotIn("fixture-serial", str(attrs))
            self.set_state(self.cam, "idle", attrs)
            note = self.render(self.status)
            self.assertIn(expected_path, note)
            self.assertIn("No live request yet", note)
            self.assertNotIn("IMMIS", note)
            if code == "orchid":
                self.assertIn("Video Doorbell", note)
                self.assertIn("orchid", note)
            await entity._relay.close()
            entity.retry_gate.close()

    def test_offer_is_not_playback(self):
        for protocol, result in (("WebRTC", "SDP answer received"),
                                 ("RTSPS", "Unsupported offer"), ("IMMIS", "No video received"),
                                 ("IMMIS", "Video data received")):
            self.set_state(self.cam, "idle", {
                "blink_model_code": "catalina", "blink_model_family": "Indoor / Outdoor (3rd gen)",
                "last_live_protocol": protocol, "last_live_evidence": result,
                "last_live_view_diagnostics": "sensitive",
            })
            note = self.render(self.status)
            self.assertIn(protocol, note)
            self.assertIn(result, note)
            self.assertNotIn("sensitive", note)
            self.assertNotIn("playing", note.lower())

    def test_unavailable_ignores_cached_metadata(self):
        self.set_state(self.cam, "unavailable", {
            "last_live_protocol": "IMMIS", "last_live_evidence": "Video data received",
            "snapshot_freshness": "newer_photo", "snapshot_refresh": "Image changed",
        })
        self.assertNotIn("IMMIS", self.render(self.status))
        caption = self.render(self.photo)
        self.assertIn("**Unknown**", caption)
        self.assertIn(">Unavailable</ha-alert>", caption)
        self.assertNotIn("New photo", caption)
        self.assertEqual(self.render(self.ui._progress([self.cam])), "")

    def test_refresh_statuses_are_exclusive(self):
        cases = [
            ("Waiting for photo", "time_only", "warning", "<b>Time updated</b><br>Image unconfirmed"),
            ("Image changed", "image_only", "warning", "<b>Image changed</b><br>Time pending"),
            ("Image changed", "newer_photo", "success", "<b>New photo</b>"),
            ("Update unconfirmed", "unconfirmed", "warning", "No update confirmed"),
            ("Queued", None, "info", "Queued"),
            ("Requesting photo", None, "info", "Waiting for photo"),
            ("Skipped live view", None, "info", "Skipped · live"),
            ("Skipped unavailable", None, "info", "Skipped · unavailable"),
            ("Request failed", None, "error", "Request failed"),
            ("", None, None, ""),
        ]
        ids = []
        for i, (status, result, color, expected) in enumerate(cases):
            entity = f"camera.example_{i}"
            ids.append(entity)
            self.set_state(entity, "idle", {"snapshot_refresh": status, "snapshot_freshness": result})
            rendered = self.render(self.ui._photo_note(entity))
            self.assertIn("Snapshot age · **Unknown**", rendered)
            self.assertEqual(rendered.count("<ha-alert"), int(bool(expected)))
            if expected:
                self.assertIn(f'<ha-alert alert-type="{color}">{expected}</ha-alert>', rendered)
        self.assertEqual(self.render(self.ui._progress(ids)),
                         "**Recent refreshes** · 1 new photo · 1 image changed (time pending) · "
                         "1 timestamp only · 2 pending · 2 skipped · 1 failed · 1 unconfirmed")

    def test_legacy_byte_change_alone_is_never_newer(self):
        self.set_state(self.cam, "idle", {"snapshot_refresh": "Image changed"})
        self.assertIn("Time pending", self.render(self.photo))
        summary = self.render(self.ui._progress([self.cam]))
        self.assertNotIn("new photo", summary)
        self.assertIn("1 image changed", summary)

    def test_late_evidence_and_expiry(self):
        stamp = (datetime.now(timezone.utc) - timedelta(minutes=17)).isoformat()
        for result, status, text in [
            ("unconfirmed", "Update unconfirmed", "1 unconfirmed"),
            ("time_only", "Update unconfirmed", "1 timestamp only"),
            ("newer_photo", "Image changed", "1 new photo"), (None, "", ""),
        ]:
            self.set_state(self.cam, "idle", {"snapshot_freshness": result, "snapshot_refresh": status,
                                             "snapshot_time": stamp})
            note = self.render(self.ui._progress([self.cam]))
            self.assertTrue(note.endswith(text))
            caption = self.render(self.photo)
            self.assertIn("**17 min ago**", caption)
            if not text:
                self.assertEqual(note, "")
                self.assertNotIn("ha-alert", caption)

    def test_two_refreshes_can_resolve_in_different_orders(self):
        other = "camera.porch"
        now = datetime.now(timezone.utc)
        summary = self.ui._progress([self.cam, other])
        def change(entity, freshness, minutes):
            self.set_state(entity, "idle", {
                "snapshot_refresh": "Image changed", "snapshot_freshness": freshness,
                "snapshot_time": (now - timedelta(minutes=minutes)).isoformat(),
            })
        change(self.cam, "newer_photo", 1)
        change(other, "image_only", 180)
        self.assertEqual(self.render(summary),
                         "**Recent refreshes** · 1 new photo · 1 image changed (time pending)")
        for phone in (True, False):
            first, second = [self.render(self.ui._photo_note(e, phone=phone)) for e in (self.cam, other)]
            self.assertIn("**1 min ago**", first)
            self.assertIn("New photo", first)
            self.assertNotIn("Time pending", first)
            self.assertIn("**3 h 0 min ago**", second)
            self.assertIn("Image changed", second)
            self.assertIn("Time pending", second)
            self.assertNotIn("New photo", second)
        change(other, "newer_photo", 2)
        self.assertEqual(self.render(summary), "**Recent refreshes** · 2 new photos")
        updated = self.render(self.ui._photo_note(other))
        self.assertIn("**2 min ago**", updated)
        self.assertIn("New photo", updated)
        self.assertNotIn("Time pending", updated)

    def test_snapshot_age_matches_status_without_a_request(self):
        status = self.ui._status_card(self.cam, "Garden")["cards"][0]["cards"][0]["cards"][1]["content"]
        now = datetime.now(timezone.utc)
        for delta, expected in [(None, "Unknown"), (30, "Unknown"), (-10, "Just now"),
                                (-90, "1 min ago"), (-3665, "1 h 1 min ago"),
                                (-90000, "1 d 1 h ago")]:
            stamp = None if delta is None else (now + timedelta(seconds=delta)).isoformat()
            self.set_state(self.cam, "idle", {"snapshot_time": stamp, "blink_connectivity": "Online"})
            self.assertIn(f"**{expected}**", self.render(status))
            for phone in (True, False):
                caption = self.render(self.ui._photo_note(self.cam, phone=phone))
                self.assertIn(f"**{expected}**", caption)
                self.assertNotIn("ha-alert", caption)
                self.assertIn("mdi:clock-outline", caption)

    def test_photo_notes_do_not_echo_arbitrary_state_text(self):
        self.set_state(self.cam, "idle", {"snapshot_time": "secret-invalid",
                                         "snapshot_refresh": "secret-refresh",
                                         "snapshot_freshness": "secret-freshness"})
        text = self.render(self.photo) + self.render(self.ui._progress([self.cam]))
        self.assertIn("**Unknown**", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("ha-alert", text)

    def test_short_future_stamp_is_not_just_now(self):
        status = self.ui._status_card(self.cam, "Garden")["cards"][0]["cards"][0]["cards"][1]["content"]
        now = datetime.now(timezone.utc)
        for delta, expected in ((30, "Unknown"), (-20, "Just now"), (-600, "10 min ago")):
            self.set_state(self.cam, "idle", {
                "snapshot_time": (now + timedelta(seconds=delta)).isoformat(), "blink_connectivity": "Online"
            })
            self.assertIn(f"**{expected}**", self.render(status))
