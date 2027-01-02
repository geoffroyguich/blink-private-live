"""White-specific acceptance tests. Synthetic credentials and local TLS only."""
import asyncio
import json
from unittest import mock, TestCase
from urllib.parse import urlsplit

import test_live as f
import test_white_rtsp as wire

live = f.live
white = live.white_relay
Failed = f.relay_module.StreamFailed
HOST = f.OUTSIDE_NAME
SERIAL = "LAB000204"
TOKEN = "S" * 37
CONN = "LABC012345678901"
URL = f"immis://{HOST}:8560/{CONN}__IMDS_{SERIAL}"
APPROVED = white.host_digest(HOST)


class WhiteAddresses(TestCase):
    def test_valid(self):
        self.assertEqual(white.white_name(URL, SERIAL, TOKEN, {"white_host_hash": APPROVED}), HOST)
        self.assertEqual(white.host_digest(HOST.upper()), APPROVED)
        self.assertEqual(white.white_name(URL.replace(HOST, f.NAME), SERIAL, TOKEN, {}), f.NAME)

    def test_bad_addresses(self):
        for value in ("x.local", "192.168.1.1", "127.1", ".test.invalid", "bad\nname.example.net",
                      "*.example.org", "user@a.example.org", "x.example.net:8560", "[::1]", "a..b.example",
                      "foo.bar.home.arpa", "x..invalid", "a.t.localhost", "one.a.internal", "a.b.xn--n3h"):
            with self.subTest(value=value):
                self.assertFalse(white.normalize_host(value))

    def test_unapproved(self):
        for host in (HOST+".example.com", "other."+HOST, "other.example.net"):
            memory = {"white_host_hash": APPROVED}
            with self.assertRaises(Failed):
                white.white_name(URL.replace(HOST,host), SERIAL, TOKEN, memory)
            self.assertEqual(memory["pending_white_host"],host)
            self.assertEqual(memory["white_host_hash"],APPROVED)

    def test_bad_session(self):
        for url in (URL+"?client_id=1", URL.replace("8560","3860"), URL+"#extra", URL+"/",
                    URL.replace(HOST,"user@"+HOST), URL.replace(SERIAL,"wrong"), URL.replace(CONN,"short"),
                    URL.replace(CONN,"\\bad"), URL.replace("immis","rtsp"), URL+"\r\n"):
            memory = {"white_host_hash": APPROVED}
            with self.assertRaises(Failed):
                white.white_name(url, SERIAL, TOKEN, memory)
            self.assertNotIn("pending_white_host", memory)
        for token in ("", None, "x"*65, "x\n"):
            with self.assertRaises(Failed):
                white.white_name(URL, SERIAL, token, {"white_host_hash": APPROVED})

    def test_rtsp_must_be_explicit(self):
        url = f"rtsps://{f.NAME}:332/c?blinkRTSP=true"
        self.assertEqual(white.rtsp_address(url), urlsplit(url))
        for bad in (URL, url.replace("rtsps","rtsp"), url.replace("true","0"), url.replace("332","8560"),
                    url+"&blinkRTSP=true", url.replace("/c","/../c"), url+"\n"):
            with self.assertRaises(Failed):
                white.rtsp_address(bad)


class WhiteTLS(f.IdentityTests):
    """Use the shared TLS fixture, collecting only the new tests below."""
    def server(name):
        def annotate(test):
            test.server = name
            return test
        return annotate
    check = "require"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.camera.serial = SERIAL
        self.camera.product_type = "white"
        self.camera.sync.blink.account_id = 1234
        self.answer.update(server=URL, liveview_token=TOKEN)
        self.requests = []
        original = live.api.http_post
        async def post(blink, url, **kw):
            if url.endswith("/liveview"):
                self.requests.append((url, json.loads(kw["data"])))
                return self.answer
            return await original(blink, url, **kw)
        self.enterContext(mock.patch.object(live.api,"http_post",post))
        self.connections = []
        connect = live._connect
        async def local(addresses,port,context,name):
            self.connections.append((tuple(addresses),port,name))
            self.assertEqual(addresses,["127.0.0.1"])
            return await connect(addresses,self.video.port,context,name)
        self.enterContext(mock.patch.object(live,"_connect",local))

    @server("public, for a name outside")
    async def test_block_before_dns(self):
        memory={}
        stream,task,_,_=await self.start(memory=memory)
        with self.assertRaisesRegex(Failed,"independent hostname"):
            await task
        self.assertEqual(memory["pending_white_host"],HOST)
        self.assertEqual(self.lookups,[])
        self.assertEqual(self.connections,[])
        self.assertEqual(len(self.done_calls),1)
        self.assertNotIn(HOST, live.describe(stream)+live.diagnose(stream))

    @server("public, for a name outside")
    async def test_approved(self):
        stream,task,reader,_=await self.start(memory={"white_host_hash":APPROVED})
        self.assertEqual(await asyncio.wait_for(reader.readexactly(188),5),f.PACKET)
        self.assertEqual(self.connections,[(("127.0.0.1",),8560,HOST)])
        self.assertEqual(self.asked_for,[HOST])
        self.assertEqual(self.requests,[("https://rest.invalid/api/v6/accounts/1234/networks/4242/cameras/77/liveview",{"intent":"liveview"})])
        login=self.video.sign_in
        self.assertEqual(len(login),122)
        self.assertEqual(login[8:24],SERIAL.encode().ljust(16,b"\0"))
        self.assertEqual(login[24:28],bytes(4))
        self.assertEqual(login[34:98],TOKEN.encode().ljust(64,b"\0"))
        self.assertEqual(login[102:118],CONN.encode())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(self.done_calls),1)
        for value in (HOST,SERIAL,CONN,TOKEN,APPROVED):
            self.assertNotIn(value,live.describe(stream)+live.diagnose(stream))

    @server("public, for another name")
    async def test_wrong_name(self):
        _,task,_,_=await self.start(memory={"white_host_hash":APPROVED})
        with self.assertRaisesRegex(Failed,"verification failed"):
            await task
        self.assertIsNone(self.video.sign_in)
        self.assertEqual(len(self.connections),1)
        self.assertEqual(len(self.done_calls),1)

    @server("public, for a name outside")
    async def test_mixed_dns(self):
        self.names[HOST].append("192.168.4.23")
        _,task,_,_=await self.start(memory={"white_host_hash":APPROVED})
        with self.assertRaisesRegex(Failed,"public internet"):
            await task
        self.assertEqual(self.connections,[])

    @server("public, for a name outside")
    async def test_other_model(self):
        self.camera.product_type="sedona"
        _,task,_,_=await self.start(memory={"white_host_hash":APPROVED})
        with self.assertRaisesRegex(Failed,"port 8560"):
            await task
        self.assertEqual(self.connections,[])
        self.assertEqual(self.requests,[])

    @server("public, for a name outside")
    async def test_mode(self):
        for mode in ("auto","off"):
            _,task,_,_=await self.start(memory={"white_host_hash":APPROVED},check=mode)
            with self.assertRaisesRegex(Failed,"requires strict"):
                await task
        self.assertEqual(self.connections,[])

    @server("public, for a name outside")
    async def test_early_refusal_retry(self):
        self.answer["server"]="rtsp://invalid.example/never"
        self.done_answers=[None,404]
        with self.assertRaises(f.relay_module.StreamUnsupported):
            await self.open()
        self.assertEqual(len(self.done_calls),2)
        self.assertEqual(self.connections,[])

    @server("public, for its name")
    async def test_explicit_rtsps_over_real_tls(self):
        self.video.server.close()
        await self.video.server.wait_closed()
        received=[]
        async def serve(reader,writer):
            try:
                for response in (wire.reply(),wire.reply(wire.SDP),wire.reply(),wire.reply()+wire.frame()):
                    received.append(await reader.readuntil(b"\r\n\r\n"))
                    writer.write(response)
                    await writer.drain()
            finally:
                writer.close()
        self.video.server=await asyncio.start_server(serve,"127.0.0.1",0,ssl=self.tls)
        self.video.port=self.video.server.sockets[0].getsockname()[1]
        self.answer["server"]=f"rtsps://{f.NAME}:332/{CONN}__IMDS_{SERIAL}?blinkRTSP=true"
        stream,task,reader,_=await self.start()
        await asyncio.wait_for(task,6)
        self.assertEqual(await asyncio.wait_for(reader.readexactly(188),2),wire.TS)
        self.assertEqual([m.split(b" ")[0] for m in received],[b"OPTIONS",b"DESCRIBE",b"SETUP",b"PLAY"])
        self.assertNotIn(TOKEN.encode(),b"".join(received))
        self.assertIn("RTSP PLAY 200",live.diagnose(stream))
        self.assertNotIn(CONN,live.diagnose(stream))
        self.assertEqual(len(self.done_calls),1)


def load_tests(loader, tests, pattern):
    """The general TLS cases run in test_live, before White is selected."""
    from unittest import TestSuite
    suite = TestSuite([loader.loadTestsFromTestCase(WhiteAddresses)])
    suite.addTests(WhiteTLS(name) for name in sorted(vars(WhiteTLS)) if name.startswith("test_"))
    return suite
