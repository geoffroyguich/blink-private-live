"""Blink White discovery and signalling tests. Generated certificates and loopback only."""

import asyncio
import importlib
import socket
import ssl
import tempfile
from types import SimpleNamespace as Obj
from unittest import IsolatedAsyncioTestCase, TestCase, mock, skipUnless
from uuid import UUID

import aiohttp
from aiohttp import web
import test_live as f

cloud = importlib.import_module("private_live_under_test.white_cloud")
API = "rest-u006.immedia-semi.com"
SIGNAL = "api.prod.signalling.blink.amazon.dev"
HOME = "/api/v4/accounts/4123/homescreen"
CAMERA = dict(id=11, network_id=20, type="white", serial="LAB123456", ring_device_id=9876)


def camera():
    auth = Obj(region_id="u006", account_id=4123, token=f.PRIVATE[0], refresh_token=f.PRIVATE[1])
    blink = Obj(auth=auth, account_id="4123", urls=Obj(base_url=f"https://{API}"), homescreen={})
    return Obj(sync=Obj(blink=blink, network_id=20), serial=CAMERA["serial"],
               camera_id="11", network_id="20", product_type="white")


class WhiteMappingTests(TestCase):
    def setUp(self):
        self.cam = camera()
        self.target = cloud._target(self.cam)

    def test_mixed_nested_and_flat(self):
        for row in (CAMERA, {"device": CAMERA},
                    {"network_id": 20, "id": "11", "device": {"ring_device_id": "9876"}},
                    {"device": {"id": "11", "network_id": "20"}, "ring_device_id": "9876"}):
            with self.subTest(row=row):
                self.assertEqual(cloud._device_id({"cameras": [row]}, self.target), 9876)

    def test_stronger_cache_identity(self):
        entry = {"cameras": [dict(CAMERA, serial=None)]}
        with self.assertRaises(cloud.CloudError):
            cloud._device_id(entry, self.target, cached=True)
        self.assertEqual(cloud._device_id(entry, self.target), 9876)

    def test_no_name_match_or_mismatched_identity(self):
        for update in ({"network_id": 21}, {"id": 12}, {"id": None}, {"type": "sedona"},
                       {"device": {"serial": "different"}}, {"account_id": "333"},
                       {"serial": "elsewhere"}, {"device": {"id": 88}},
                       {"device": {"network_id": 21}}, {"device": {"ring_device_id": 321}}):
            with self.subTest(update=update), self.assertRaises(cloud.CloudError):
                cloud._device_id({"cameras": [dict(CAMERA, name="Fixture camera", **update)]}, self.target)

    def test_no_fallback_when_ambiguous(self):
        for home in (None, {}, {"owls": [CAMERA]}, {"cameras": [CAMERA, CAMERA]},
                     {"account_id": 2, "cameras": [CAMERA]},
                     {"account": {"id": 8}, "cameras": [CAMERA]}):
            with self.subTest(home=home), self.assertRaises(cloud.CloudError):
                cloud._device_id(home, self.target)

    def test_same_id_on_another_network(self):
        other = dict(CAMERA, network_id=999, ring_device_id=456)
        self.assertEqual(cloud._device_id({"cameras": [other, CAMERA]}, self.target), 9876)

    def test_device_number_must_be_positive_and_numeric(self):
        for bad in (None, False, True, -1, 0, 0.56, " 4", "-4", "٣", "5\r\n", [], 2**64):
            with self.subTest(bad=bad), self.assertRaises(cloud.CloudError):
                cloud._device_id({"cameras": [dict(CAMERA, ring_device_id=bad)]}, self.target)

    def test_no_untrusted_endpoint_or_header(self):
        blink = self.cam.sync.blink
        for src, key, value in (
            (self.cam, "product_type", "sedona"), (self.cam, "camera_id", ""),
            (self.cam.sync, "network_id", "99"), (blink.auth, "account_id", "1234"),
            (blink.urls, "base_url", "https://" + API + ".invalid"),
            (blink.urls, "base_url", "http://" + API),
            (blink.urls, "base_url", "https://" + API + ":8560"),
            (blink.auth, "region_id", "u006.example.invalid/a"),
            (blink.auth, "token", ""), (blink.auth, "token", "a\r\nInjected: yes"),
        ):
            with mock.patch.object(src, key, value), self.assertRaises(cloud.CloudError):
                cloud._target(self.cam)
        self.assertNotIn(blink.auth.token, repr(self.target))


class ResolveTests(IsolatedAsyncioTestCase):
    async def test_dns_mixed_or_local_is_refused(self):
        for record in ("127.0.0.1", "192.168.4.1", "169.254.169.254", "::1",
                       "64:ff9b::7f00:1", "fe80::1", "::ffff:127.0.0.1"):
            mixed = [{"host": "1.1.1.1"}, {"host": record}]
            with mock.patch.object(aiohttp.ThreadedResolver, "resolve", return_value=mixed), \
                    self.assertRaises(cloud.CloudError):
                await cloud._PublicResolver().resolve(SIGNAL, 443)


@skipUnless(f.x509, "cryptography is needed to generate test certificates")
class WhiteCloudTLSTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cam = camera()
        self.observed = []
        self.resolved = []
        self.home = {"cameras": [{"device": CAMERA}]}
        self.respond = {}
        self.mutate = False
        authority = f.make_authority()
        names = (API,) if self._testMethodName == "test_wrong_signalling_certificate" else (API, SIGNAL)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        server = f.server_context(folder, *f.make_leaf(authority, names=names))
        trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        trust.load_verify_locations(cadata=f.der(authority[1]))
        self.enterContext(mock.patch.object(cloud, "_public_context", return_value=trust))
        app = web.Application()
        app.router.add_get("/{path:.*}", self._on_request)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server)
        await site.start()
        port = runner.addresses[0][1]

        async def resolve(_self, host, port_arg, family=socket.AF_INET):
            self.resolved.append((host, port_arg))
            return [dict(host="127.0.0.1", hostname=host, port=port, family=socket.AF_INET,
                         proto=socket.IPPROTO_TCP, flags=socket.AI_NUMERICHOST)]

        self.enterContext(mock.patch.object(cloud._PublicResolver, "resolve", resolve))

    async def _on_request(self, request):
        self.observed.append((request.host, request.path, request.headers))
        if request.path in self.respond:
            return self.respond[request.path]
        if request.path == HOME:
            if self.mutate:
                self.cam.serial = "new"
            response = web.json_response(self.home)
            response.set_cookie("test", "must-not-carry", domain=".amazon.dev")
            return response
        if request.path == "/ws":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_str("ready")
            await ws.receive()
            await ws.close()
            return ws
        return web.Response(status=404)

    async def assert_failure(self, expected):
        with self.assertRaisesRegex(cloud.CloudError, expected) as result:
            async with cloud.connect(self.cam):
                self.fail("unsafe connection reached caller")
        for private in (*f.PRIVATE, self.cam.serial, "4123", API, SIGNAL):
            self.assertNotIn(private, str(result.exception))

    async def test_verified_https_then_websocket(self):
        async with cloud.connect(self.cam) as (ws, device):
            self.assertEqual(device, 9876)
            self.assertEqual(await ws.receive_str(), "ready")
        self.assertTrue(ws.closed)
        self.assertEqual(self.resolved, [(API, 443), (SIGNAL, 443)])
        self.assertEqual([(h, p) for h, p, _ in self.observed], [(API, HOME), (SIGNAL, "/ws")])
        for _, _, headers in self.observed:
            self.assertEqual(headers["Authorization"], "Bearer " + f.PRIVATE[0])
            self.assertNotIn(f.PRIVATE[1], str(headers))
            self.assertNotIn("Cookie", headers)
        self.assertNotIn("X-Sig-Auth-Type", self.observed[0][2])
        headers = self.observed[1][2]
        self.assertEqual(headers["X-Sig-API-Version"], "4.1")
        self.assertEqual(headers["X-Sig-Auth-Type"], "blink_oauth")
        self.assertRegex(headers["X-Sig-Client-ID"], "^blink_android-[a-f0-9]{64}$")
        self.assertEqual(UUID(headers["X-App-Correlation-ID"]).version, 4)
        self.assertTrue(headers["User-Agent"])

    async def test_valid_cache_skips_account_request(self):
        self.cam.sync.blink.homescreen = self.home
        async with cloud.connect(self.cam) as (_, device):
            self.assertEqual(device, 9876)
        self.assertEqual(self.resolved, [(SIGNAL, 443)])

    async def test_v3_without_device_uses_v4(self):
        self.cam.sync.blink.homescreen = {"cameras": [dict(CAMERA, ring_device_id=None)]}
        async with cloud.connect(self.cam) as (_, device):
            self.assertEqual(device, 9876)
        self.assertEqual(self.resolved, [(API, 443), (SIGNAL, 443)])

    async def test_fail_before_socket_if_identity_changes(self):
        self.mutate = True
        await self.assert_failure("changed")
        self.assertEqual(self.resolved, [(API, 443)])

    async def test_no_signalling_on_missing_id(self):
        self.home = {"cameras": [dict(CAMERA, ring_device_id=None)]}
        await self.assert_failure("device number")
        self.assertEqual(self.resolved, [(API, 443)])

    async def test_oversize_homescreen(self):
        self.enterContext(mock.patch.object(cloud, "_MAX_BODY", 16))
        await self.assert_failure("too large")
        self.assertEqual(self.resolved, [(API, 443)])

    async def test_refuse_homescreen_redirect(self):
        self.respond[HOME] = web.Response(status=302, headers={"Location": "/other"})
        await self.assert_failure("homescreen returned HTTP 302")
        self.assertEqual(len(self.observed), 1)

    async def test_refuse_same_host_ws_redirect(self):
        self.respond["/ws"] = web.Response(status=307, headers={"Location": "/other"})
        await self.assert_failure("redirect refused")
        self.assertEqual(len(self.observed), 2)

    async def test_refuse_cross_host_ws_redirect(self):
        self.respond["/ws"] = web.Response(status=302, headers={"Location": "https://third.example/ws"})
        await self.assert_failure("redirect refused")
        self.assertEqual(self.resolved, [(API, 443), (SIGNAL, 443)])

    async def test_wrong_signalling_certificate(self):
        # asyncio may log the server-side handshake reset that this test expects.
        loop = asyncio.get_running_loop()
        original = loop.get_exception_handler()
        def handler(loop, context):
            if not isinstance(context.get("exception"), ConnectionResetError):
                (original(loop, context) if original else loop.default_exception_handler(context))
        loop.set_exception_handler(handler)
        self.addCleanup(loop.set_exception_handler, original)
        await self.assert_failure("TLS verification failed")
        self.assertEqual(len(self.observed), 1)

    async def test_redacted_failure(self):
        self.respond["/ws"] = web.Response(status=401, reason=f.SERVER_TEXT)
        await self.assert_failure("signalling returned HTTP 401")

    async def test_consumer_exception_is_not_swallowed(self):
        with self.assertRaisesRegex(RuntimeError, "consumer"):
            async with cloud.connect(self.cam) as (ws, _):
                raise RuntimeError("consumer")
        self.assertTrue(ws.closed)
