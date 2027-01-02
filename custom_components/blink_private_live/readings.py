"""Normalized dashboard metadata from the official integration's BlinkPy cache."""

from __future__ import annotations

from datetime import datetime, timezone
import re
import time
from urllib.parse import parse_qs, urlsplit


def _label(value: object) -> str:
    return value.strip().lower() if type(value) is str and len(value) <= 24 else ""


def _number(value: object, low: int, high: int) -> float | None:
    """Accept finite telemetry, excluding booleans and out-of-range sentinels."""
    if type(value) is str and len(value) <= 16:
        value = value.strip()
        if re.fullmatch(r"-?[0-9]{1,3}(?:\.[0-9]+)?", value):
            value = float(value)
    if type(value) in (int, float) and low <= value <= high:
        return float(value)
    return None


def thumbnail_epoch(thumbnail: object) -> int | None:
    """Parse a single Blink timestamp. Callers must reject future values."""
    # urlsplit silently strips embedded tabs and newlines, which could turn a
    # malformed stamp into a plausible camera time.
    if (type(thumbnail) is not str or len(thumbnail) > 8192
            or any(char in thumbnail for char in "\t\r\n")):
        return None
    try:
        query = urlsplit(thumbnail).query
        stamps = parse_qs(query, keep_blank_values=True, max_num_fields=32).get("ts", [])
        if len(stamps) != 1 or not re.fullmatch(r"[1-9][0-9]{9}", stamps[0]):
            return None
        return int(stamps[0])
    except ValueError:
        return None


def _snapshot_time(thumbnail: object) -> str | None:
    """Blink's thumbnail timestamp only. Never expose the URL or claim delivery."""
    seconds = thumbnail_epoch(thumbnail)
    if seconds is None or seconds > time.time():
        return None
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def _blink_id(value: object) -> int | None:
    if type(value) is str and re.fullmatch(r"[1-9][0-9]{0,19}", value):
        value = int(value)
    return value if type(value) is int and 0 < value < 2**64 else None


def _cached_record(camera: object | None) -> dict:
    """Read only a unique, matching flat camera record in BlinkPy's v3 cache."""
    sync = getattr(camera, "sync", None)
    blink = getattr(sync, "blink", None)
    home = getattr(blink, "homescreen", None)
    if type(home) is not dict or type(home.get("cameras")) is not list:
        return {}
    network = _blink_id(getattr(camera, "network_id", None))
    cid = _blink_id(getattr(camera, "camera_id", None))
    serial = getattr(camera, "serial", None)
    if (not cid or not network or network != _blink_id(getattr(sync, "network_id", None))
            or type(serial) is not str or not serial.strip()):
        return {}
    account = _blink_id(getattr(blink, "account_id", None))
    found = None
    for row in home["cameras"]:
        if type(row) is not dict or _blink_id(row.get("id")) != cid:
            continue
        if _blink_id(row.get("network_id")) != network:
            continue
        if (found is not None or "device" in row or row.get("serial") != serial
                or row.get("serial_number", serial) != serial):
            return {}
        found = row
    if found is None:
        return {}
    for record, key in ((home, "account_id"), (home.get("account"), "id"), (found, "account_id")):
        if type(record) is dict and key in record and (not account or _blink_id(record[key]) != account):
            return {}
    return found


def _signal(value: object) -> int | None:
    """Raw Blink level only. There is no documented conversion to dBm or app bars."""
    level = _number(value, 0, 5)
    return int(level) if level is not None and level.is_integer() else None


def readings(camera: object | None, *, celsius: bool = True) -> dict[str, str | float | int | None]:
    """Read local fields only. No camera queries, URL output or state changes."""
    # Match HA's Blink temperature sensor, then use the camera's raw °F value
    # when calibration is unavailable. Never treat zero as missing.
    temp = _number(getattr(camera, "temperature_calibrated", None), -100, 200)
    if temp is None:
        temp = _number(getattr(camera, "temperature", None), -100, 200)
    if temp is not None:
        temp = round((temp - 32) * 5 / 9 if celsius else temp, 1)

    # Either cache can be stale. Only an explicit offline report overrides the
    # camera's own status. A failed view or an old thumbnail proves nothing.
    record = _cached_record(camera)
    status = _label(getattr(camera, "status", None))
    if _label(record.get("status")) == "offline":
        status = "offline"
    signal = _signal(getattr(camera, "sync_signal_strength", None))
    if signal is None and type(record.get("signals")) is dict:
        signal = _signal(record["signals"].get("lfr"))
    battery = _label(getattr(camera, "battery_state", None))
    return {
        "blink_battery": {"ok": "OK", "low": "Low"}.get(battery),
        "blink_wifi_dbm": _number(getattr(camera, "wifi_strength", None), -127, -1),
        "blink_sync_signal": signal,
        "blink_temperature": temp,
        "blink_temperature_unit": "°C" if celsius else "°F",
        "blink_connectivity": {"done": "Online", "online": "Online", "offline": "Offline"}.get(
            status, "Unknown"
        ),
        "snapshot_time": _snapshot_time(getattr(camera, "thumbnail", None)),
    }
