"""Offline parsing and privacy checks for the Multiview camera attributes."""

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


_PATH = Path(__file__).resolve().parents[1] / "custom_components/blink_private_live/readings.py"
_SPEC = spec_from_file_location("private_cached_readings", _PATH)
_MODULE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
readings = _MODULE.readings


class ReadingTests(unittest.TestCase):
    def test_cached_fields_only(self):
        class Cached:
            status = "done"
            sync = None
            sync_signal_strength = 4
            temperature = 60
            temperature_calibrated = 68
            wifi_strength = -51
            battery_state = "ok"
            thumbnail = "https://example.invalid/private/photo.jpg?ts=1700000000&token=secret"

            def __getattr__(self, key):
                raise AssertionError(f"Unexpected camera access: {key}")

        self.assertEqual(readings(Cached()), {
            "blink_battery": "OK",
            "blink_wifi_dbm": -51,
            "blink_sync_signal": 4,
            "blink_temperature": 20,
            "blink_temperature_unit": "°C",
            "blink_connectivity": "Online",
            "snapshot_time": "2023-11-14T22:13:20+00:00",
        })

    def test_missing_camera_and_missing_fields(self):
        self.assertEqual(readings(None), readings(SimpleNamespace()))
        self.assertEqual(readings(None, celsius=False), {
            "blink_battery": None,
            "blink_wifi_dbm": None,
            "blink_sync_signal": None,
            "blink_temperature": None,
            "blink_temperature_unit": "°F",
            "blink_connectivity": "Unknown",
            "snapshot_time": None,
        })

    def test_battery_status_and_rssi_are_distinct_from_bars(self):
        cam = SimpleNamespace(battery_state="LOW", battery_level=3, wifi_strength="-38")
        self.assertEqual(readings(cam)["blink_battery"], "Low")
        self.assertEqual(readings(cam)["blink_wifi_dbm"], -38)
        cam.battery_state = None
        cam.wifi_strength = 4
        self.assertIsNone(readings(cam)["blink_battery"])
        self.assertIsNone(readings(cam)["blink_wifi_dbm"])

    def test_connectivity_requires_recognized_status(self):
        for raw, label in (("offline", "Offline"), ("Online", "Online"), ("done", "Online"),
                           (None, "Unknown"), ("busy", "Unknown"), (False, "Unknown")):
            with self.subTest(status=raw):
                cam = SimpleNamespace(status=raw, online=False)
                self.assertEqual(readings(cam)["blink_connectivity"], label)

    def _fixture(self):
        row = {"serial": "SENSITIVE", "id": 123, "network_id": "9", "account_id": "7",
               "signals": {"lfr": 5}, "status": "offline"}
        home = {"account": {"id": 7}, "cameras": [row]}
        sync = SimpleNamespace(network_id=9, blink=SimpleNamespace(account_id="7", homescreen=home))
        cam = SimpleNamespace(sync=sync, network_id="9", camera_id="123", serial="SENSITIVE",
                              status="done")
        return cam, home, row

    def test_either_explicit_offline_wins_even_with_high_signal(self):
        cam, home, row = self._fixture()
        home["cameras"].insert(0, {"id": 123, "network_id": 8, "status": "online"})
        self.assertEqual(readings(cam)["blink_connectivity"], "Offline")
        self.assertEqual(readings(cam)["blink_sync_signal"], 5)
        self.assertNotIn("SENSITIVE", json.dumps(readings(cam)))
        row["status"] = "online"
        cam.status = "offline"
        self.assertEqual(readings(cam)["blink_connectivity"], "Offline")
        cam.status = None
        self.assertEqual(readings(cam)["blink_connectivity"], "Unknown")

    def test_direct_signal_preferred_with_zero_preserved(self):
        cam, _, row = self._fixture()
        for raw, expected in [(0, 0), ("3", 3), (2.0, 2), (None, 5)]:
            cam.sync_signal_strength = raw
            level = readings(cam)["blink_sync_signal"]
            self.assertIs(type(level), int)
            self.assertEqual(level, expected)
        row["signals"] = {"lfr": "2.1"}
        self.assertIsNone(readings(cam)["blink_sync_signal"])

    def test_signal_invalid_sentinels_private_text_and_unrelated_telemetry(self):
        for value in [-52, 6, 255, None, True, {}, [3], "token", "2.4", float("nan"), float("inf")]:
            cam = SimpleNamespace(sync_signal_strength=value, wifi_strength=-41, status="done")
            self.assertIsNone(readings(cam)["blink_sync_signal"])
            self.assertEqual(readings(cam)["blink_connectivity"], "Online")

    def test_untrusted_or_ambiguous_records_ignored(self):
        cam, home, row = self._fixture()
        expected = readings(SimpleNamespace(status="done"))
        for change in ({"id": True}, {"id": 124}, {"id": "0" * 10000}, {"network_id": 10},
                       {"account_id": 8}, {"serial": None}, {"serial_number": "different"},
                       {"device": {"network_id": 3}}):
            with patch.dict(row, change):
                self.assertEqual(readings(cam), expected)
        for change in ({"cameras": [row, row]}, {"cameras": [row, dict(row, serial="OTHER")]},
                       {"account": {"id": 8}}, {"account_id": 8}, {"cameras": [None, []]},
                       {"cameras": None}):
            with patch.dict(home, change):
                self.assertEqual(readings(cam), expected)
        cam.sync.network_id = "8"
        self.assertEqual(readings(cam), expected)

    def test_no_source_or_partial_identity_is_not_a_match(self):
        cam, _, _ = self._fixture()
        expected = readings(SimpleNamespace(status="done"))
        for key in ("serial", "camera_id", "network_id", "sync"):
            with patch.object(cam, key, None):
                self.assertEqual(readings(cam), expected)
        cam.sync.blink.homescreen = None
        self.assertEqual(readings(cam), expected)

    def test_zero_and_uncalibrated_temperature(self):
        cam = SimpleNamespace(temperature_calibrated=0, temperature=76)
        self.assertEqual(readings(cam, celsius=False)["blink_temperature"], 0)
        self.assertEqual(readings(cam)["blink_temperature"], -17.8)
        cam.temperature_calibrated = None
        cam.temperature = "32"
        self.assertEqual(readings(cam)["blink_temperature"], 0)

    def test_reject_bad_values_and_do_not_echo_them(self):
        for value in ("private", "1e2", "2.7 °F", True, False, {}, ["private"], 999, -999,
                      10**400, float("nan"), float("inf"), float("-inf"), "9" * 5000):
            cam = SimpleNamespace(
                temperature_calibrated=value, temperature=value, wifi_strength=value,
                status=value, battery_state=value, thumbnail=value, sync_signal_strength=value,
            )
            self.assertEqual(readings(cam), readings(None))
            json.dumps(readings(cam), allow_nan=False)

    def test_no_age_from_invalid_ambiguous_or_future_metadata(self):
        with patch.object(_MODULE.time, "time", return_value=1700000000):
            for query in ("", "ts=1700000001", "ts=-1700000000", "ts=0000000000",
                          "ts=1700000000000", "ts=1700000000.1", "ts=1700000000&ts=",
                          "ts=1700000000&ts=1700000000", "token=1700000000",
                          "ts=17000\n00000", "ts=17000\t00000", "ts=17000\r00000",
                          "ts=1700000000&%74s=1699999999",
                          "ts=1700000000" + "&a=b" * 33, "ts=1700000000" + "0" * 9000):
                cam = SimpleNamespace(thumbnail="https://example.invalid/thumb?" + query,
                                      last_record="2022-01-01T00:00:00Z")
                self.assertIsNone(readings(cam)["snapshot_time"])
            cam.thumbnail = "https://[bad]/thumb?ts=1700000000"
            self.assertIsNone(readings(cam)["snapshot_time"])

    def test_single_integer_stamp_matches_the_utc_age_without_query_text(self):
        # Blink can supply a relative path. The numeric value is the same one
        # used to compare a request with a subsequent cache update.
        cam = SimpleNamespace(thumbnail="/private/photo?token=secret&ts=1700000000")
        self.assertEqual(_MODULE.thumbnail_epoch(cam.thumbnail), 1700000000)
        with patch.object(_MODULE.time, "time", return_value=1700000000):
            data = readings(cam)
        self.assertEqual(data["snapshot_time"], "2023-11-14T22:13:20+00:00")
        self.assertNotIn("secret", str(data))
        self.assertNotIn("/private", str(data))
