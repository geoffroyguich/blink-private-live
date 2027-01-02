"""Cold-start a temporary Home Assistant with five synthetic Blink cameras.

Run in a dedicated process, from the repository root, after installing the
test dependencies and Core's matching frontend. No real HA config, account,
camera, browser or player is used. This is a setup and reload test only.
Two unused optional voice processors are stubbed to avoid native extensions.

In the test virtual environment with the matching Core build and BlinkPy 0.25.9:

    python -B tests/setup_probe.py --requirements > /tmp/blink-probe-requirements.txt
    python -m pip install -r /tmp/blink-probe-requirements.txt
    python -m pip check
    python -B tests/setup_probe.py
"""

import asyncio
import ipaddress
import json
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
import importlib.util
from pathlib import Path
import shutil
import socket
import sys
import tempfile
from types import MappingProxyType, ModuleType
from uuid import uuid4

import aiohttp
from blinkpy.camera import BlinkCamera
from blinkpy.sync_module import BlinkSyncModule
import homeassistant
from homeassistant import bootstrap
from homeassistant.components import blink, frontend
from homeassistant.components.camera import DATA_COMPONENT
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import __version__
from homeassistant.helpers import aiohttp_client, entity_registry
from homeassistant.runner import RuntimeConfig
import ifaddr
from requests.structures import CaseInsensitiveDict

DOMAIN = "blink_private_live"
PANEL = "blink-multiview"
OPTIONS = {"show_dashboard": True, "max_live_cameras": 5, "white_webrtc": True}
MODELS = ("sedona", "catalina", "catalina", "white", "catalina")
CONFIG = """
homeassistant:
  name: Setup fixture
  latitude: 0
  longitude: 0
  elevation: 0
  unit_system: metric
  time_zone: UTC
http:
  server_host: 127.0.0.1
  server_port: {port}
stream:
frontend:
lovelace:
  dashboards:
    existing-fixture:
      mode: yaml
      title: Existing fixture
      show_in_sidebar: true
      filename: existing.yaml
"""
EXISTING = "title: Existing fixture\nviews: []\n"


def local_only(event, args):
    """Restrict Python network activity in this disposable process."""
    if event in ("socket.connect", "socket.bind", "socket.sendto"):
        if args[0].family not in (socket.AF_INET, socket.AF_INET6):
            return
        address = args[1][0]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        address = args[0]
    else:
        return
    if address in (None, "localhost", "ip6-localhost"):
        return
    try:
        if ipaddress.ip_address(address).is_loopback:
            return
    except ValueError:
        pass
    raise OSError("The setup probe only permits loopback connections")


class NoDNS(aiohttp.abc.AbstractResolver):
    async def resolve(self, *args, **kwargs):
        raise OSError("DNS disabled in the setup probe")

    async def close(self):
        pass

    real_close = close


class FixtureAccount:
    """Replace only the account boundary. The HA Blink integration runs normally."""

    def __init__(self, session=None, **kwargs):
        self.account_id = 1
        self.auth = None
        self.available = True
        self.refresh_rate = 30
        self.motion_interval = 30
        self.sync = {}
        self.networks = {}
        self.cameras = CaseInsensitiveDict()

    async def start(self):
        for i, code in enumerate(MODELS):
            # The first two cameras share a sync module.
            network = str(max(1, i))
            group = "System " + network
            if group not in self.sync:
                sync = BlinkSyncModule(self, group, network, [])
                sync.serial = "LABSYNC" + network
                sync.sync_id = network
                sync.status = "online"
                sync.available = True
                sync._version = "1"
                sync.network_info = {"network": {"armed": False, "sync_module_error": False}}
                self.networks[network] = {"name": group}
                self.sync[group] = sync
            sync = self.sync[group]
            cam = BlinkCamera(sync)
            cam.name = f"Fixture {i + 1}"
            cam.camera_id = str(i + 1)
            cam.network_id = network
            cam.product_type = code
            cam.serial = f"LABCAMERA{i + 1}"
            cam._version = "1"
            cam.motion_enabled = True
            cam.motion_detected = False
            cam.status = "offline" if i == 2 else "online"
            cam.sync_signal_strength = 3
            cam.wifi_strength = -54
            cam.battery_state = "ok"
            cam.temperature_calibrated = cam.temperature = 68
            self.cameras[cam.name] = sync.cameras[cam.name] = cam
        return True

    async def refresh(self, force=False, force_cache=False):
        return True


class Errors(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.names = set()

    def emit(self, record):
        if record.levelno >= logging.ERROR:
            self.names.add(record.name)
            print(record.name, record.getMessage().splitlines()[0], flush=True)


def check(value, message):
    if not value:
        raise AssertionError(message)
    print("PASS", message, flush=True)


def camera_labels(dashboard):
    """Read the visible labels from both photo layouts and the two sections tabs."""
    views = {v["path"]: v for v in dashboard["views"]}
    for path in ("home", "live"):
        phone, desktop = views[path]["cards"][0]["cards"][-2:]
        yield [tile["cards"][0]["heading"] for tile in phone["card"]["cards"]]
        yield [tile["cards"][0]["name"] for tile in desktop["card"]["cards"]]
    yield [card["title"] for card in views["status"]["sections"][0]["cards"][1:]]
    yield [card["cards"][0]["heading"] for card in views["security"]["sections"][1]["cards"][1:]]


async def exercise(hass):
    manager = hass.config_entries
    dashboards = hass.data[LOVELACE_DATA].dashboards
    original = dashboards.copy()
    official = ConfigEntry(
        data={"username": "fixture@example.invalid", "hardware_id": str(uuid4()).upper()},
        domain="blink", title="Blink fixture", version=5, minor_version=1, source="user",
        unique_id="fixture@example.invalid", options={"scan_interval": 300},
        discovery_keys=MappingProxyType({}), subentries_data=None,
    )
    await manager.async_add(official)
    await hass.async_block_till_done()
    check(official.state is ConfigEntryState.LOADED, "official Blink integration loaded")
    flow = await manager.flow.async_init(DOMAIN, context={"source": "user"})
    result = await manager.flow.async_configure(
        flow["flow_id"], {"show_dashboard": True, "max_live_cameras": 5}
    )
    await hass.async_block_till_done()
    check(result["type"].value == "create_entry", "Private Live setup flow completed")
    entry = manager.async_entries(DOMAIN)[0]
    flow = await manager.options.async_init(entry.entry_id)
    result = await manager.options.async_configure(flow["flow_id"], OPTIONS)
    await hass.async_block_till_done()
    check(
        result["type"].value == "create_entry" and entry.state is ConfigEntryState.LOADED
        and dict(entry.options) == OPTIONS and not entry.data,
        "White WebRTC, sidebar and camera limit saved without new credentials",
    )
    registry = entity_registry.async_get(hass)

    def entities():
        return sorted(e.entity_id for e in registry.entities.values() if e.platform == DOMAIN)

    def native_count():
        return sum(
            hass.data[DATA_COMPONENT].get_entity(e)._supports_native_async_webrtc
            for e in entities()
        )

    ids = entities()
    check(len(ids) == 5 and all(hass.states.get(e).state == "idle" for e in ids), "five idle cameras")
    check(PANEL in dashboards and frontend.async_panel_exists(hass, PANEL), "generated panel present")
    check(native_count() == 1, "one camera has native White WebRTC enabled")
    attrs = [hass.states.get(e).attributes for e in ids]
    check(
        Counter(a.get("blink_model_code") for a in attrs) == Counter(MODELS)
        and all(a.get("blink_model_family") not in {None, "Unknown"} for a in attrs),
        "model codes and inferred families on all entities",
    )
    check(
        Counter(a.get("live_view_path") for a in attrs) == {"Direct WebRTC": 1, "Blink relay": 4},
        "configured paths match the synthetic cameras",
    )
    check(
        all(a.get("last_live_protocol", "missing") is None and
            a.get("last_live_evidence") == "No attempt yet" for a in attrs),
        "no protocol claim before an attempt",
    )
    check(
        all(a.get("snapshot_freshness", "missing") is None and
            a.get("snapshot_refresh") == "" for a in attrs),
        "no false photo update on setup",
    )
    data = await dashboards[PANEL].async_load(False)
    tabs = {v["path"]: v for v in data["views"] if not v.get("subview")}
    check(
        list(tabs) == ["home", "live", "status", "security"]
        and all(e in json.dumps(tabs["home"]) for e in ids),
        "four main tabs and all cameras in Snapshots",
    )
    check(
        "access_token" not in json.dumps(data) and "LABCAMERA" not in json.dumps(data),
        "dashboard configuration excludes tokens and serials",
    )
    flow = await manager.options.async_init(entry.entry_id)
    fid = flow["flow_id"]
    await manager.options.async_configure(fid, {**OPTIONS, "manage_groups": True})
    await manager.options.async_configure(fid, {"group": "new"})
    pair = [registry.async_get(e).id for e in ids[1:3]]
    final = await manager.options.async_configure(
        fid, {"name": "Fixture pair", "members": pair, "preferred": True}
    )
    await hass.async_block_till_done()
    check(
        final["type"].value == "create_entry"
        and list(entry.options["camera_groups"][0]["members"]) == pair
        and entry.options["preferred_group"] == entry.options["camera_groups"][0]["id"],
        "ordered preferred pair saved through the options flow",
    )
    await manager.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    check(
        entities() == ids and entry.state is ConfigEntryState.LOADED and native_count() == 1,
        "entity IDs and direct White setting survive reload",
    )
    data = await dashboards[PANEL].async_load(False)
    live = next(v for v in data["views"] if v["path"] == "live")
    check("Fixture pair" in json.dumps(live), "pair in regenerated Live View tab")

    async def set_layout(order, favourites):
        flow = await manager.options.async_init(entry.entry_id)
        fid = flow["flow_id"]
        form = await manager.options.async_configure(fid, {**OPTIONS, "manage_layout": True})
        if form.get("step_id") != "layout":
            raise AssertionError("Camera layout form unavailable")
        result = await manager.options.async_configure(
            fid, {"camera_order": order, "favourites": favourites}
        )
        await hass.async_block_till_done()
        return result["type"].value == "create_entry"

    original_options = dict(entry.options)
    original_labels = list(camera_labels(data))
    panel = dashboards[PANEL]
    keys = [registry.async_get(e).id for e in ids]
    # Rank only three cameras. Select the favourites in the opposite order.
    order = [ids[0], ids[4], ids[2]]
    favourites = [keys[2], keys[4]]
    expected = ["★ Fixture 5", "★ Fixture 3", "Fixture 1", "Fixture 4", "Fixture 2"]
    check(
        await set_layout(order, favourites)
        and list(entry.options["camera_order"]) == [registry.async_get(e).id for e in order]
        and set(entry.options["favourites"]) == set(favourites),
        "custom order and favourites saved by registry ID through the options flow",
    )
    check(
        dashboards[PANEL] is panel and all(hass.states.get(e).state == "idle" for e in ids),
        "layout applied without reloading the panel or starting a camera",
    )
    data = await panel.async_load(False)
    check(
        all(labels == expected for labels in camera_labels(data)),
        "starred cameras first in custom order on all four tabs, phone and desktop",
    )
    await manager.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    data = await dashboards[PANEL].async_load(False)
    check(
        all(labels == expected for labels in camera_labels(data)) and entities() == ids,
        "camera order, favourites and entity IDs survive integration reload",
    )
    check(
        all(entry.options[k] == value for k, value in original_options.items())
        and list(entry.options["camera_groups"][0]["members"]) == pair and native_count() == 1,
        "preferred pair order and existing integration settings preserved",
    )
    check(
        await set_layout([], []) and dict(entry.options) == original_options,
        "clearing order and favourites removes only the layout preferences",
    )
    data = await dashboards[PANEL].async_load(False)
    check(
        list(camera_labels(data)) == original_labels,
        "clearing preferences restores the original labels and order on all four tabs",
    )
    check(
        "existing-fixture" in original
        and all(dashboards.get(k) is value for k, value in original.items()),
        "existing dashboard registrations preserved",
    )
    check(all(hass.states.get(e).state == "idle" for e in ids), "all five cameras remain idle")


async def run(config):
    errors = Errors()
    logging.getLogger().addHandler(errors)
    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(config), skip_pip=True))
    if hass is None:
        raise RuntimeError("Home Assistant failed to boot")
    try:
        await hass.async_start()
        await hass.async_block_till_done()
        await exercise(hass)
    finally:
        await hass.async_stop(force=True)
    check(not errors.names, "no error logs during setup or shutdown")


class UnusedVoiceProcessor:
    def __init__(self, *args, **kwargs):
        raise RuntimeError("This offline test cannot process audio")


def requirements(*components):
    root = Path(homeassistant.__file__).parent / "components"
    for name in components:
        manifest = json.loads((root / name / "manifest.json").read_text())
        yield from manifest["requirements"]


def main():
    sys.addaudithook(local_only)
    extras = [
        *requirements("frontend", "ffmpeg", "infrared", "radio_frequency",
                      "conversation", "tts", "hassio"),
        "unicode-rbnf==2.5.2", "async-timeout==5.0.1",
    ]
    if sys.argv[1:] == ["--requirements"]:
        print(*extras, sep="\n")
        return
    if sys.argv[1:]:
        raise SystemExit("Expected no argument or --requirements")
    for pin in [*requirements("blink", "camera", "stream"), *extras]:
        name, expected = pin.split("==")
        if metadata.version(name) != expected:
            raise ValueError(f"Install {pin} for this Core version")
    # HA imports these unrelated optional audio processors at startup.
    # Never run audio analysis or install native microphone extensions.
    for name, attr in (("pymicro_vad", "MicroVad"), ("pyspeex_noise", "AudioProcessor")):
        if importlib.util.find_spec(name) is None:
            module = sys.modules[name] = ModuleType(name)
            setattr(module, attr, UnusedVoiceProcessor)
    ifaddr.get_adapters = lambda *a, **kw: [
        ifaddr.Adapter("lo", "lo", [ifaddr.IP("127.0.0.1", 8, "lo")], 1)
    ]
    aiohttp_client._async_make_resolver = lambda hass: NoDNS()
    blink.Blink = FixtureAccount
    print("Core", __version__, "BlinkPy", metadata.version("blinkpy"), "frontend",
          metadata.version("home-assistant-frontend"), flush=True)
    tmp = tempfile.TemporaryDirectory(prefix="blink-synthetic-")
    try:
        config = Path(tmp.name)
        component = Path("custom_components") / DOMAIN
        shutil.copytree(component, config / component)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        (config / "configuration.yaml").write_text(CONFIG.format(port=port))
        existing = config / "existing.yaml"
        existing.write_text(EXISTING)
        asyncio.run(run(config))
        with ThreadPoolExecutor(max_workers=1) as pool:
            check(pool.submit(existing.read_text).result() == EXISTING, "existing dashboard file untouched")
    finally:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(tmp.cleanup).result()


if __name__ == "__main__":
    try:
        main()
    finally:
        sys.excepthook = sys.__excepthook__
