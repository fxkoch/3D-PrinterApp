"""Gastzugang mit PIN (guest/): the rules agreed with netzpi on 2026-12-05."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import support  # noqa: F401 – import path

from aiohttp.test_utils import TestClient, TestServer

from makerslice_web.alerts import spool as spool_mod
from makerslice_web.guest import server
from makerslice_web.guest.store import DISABLE_AFTER, LOCK_AFTER, GuestStore

HOST = "netzpi.taild99820.ts.net:10000"
ORIGIN = "https://netzpi.taild99820.ts.net:10000"


class FakeSpool:
    available = True

    def __init__(self):
        self.sent = []

    def deliver(self, **kw):
        self.sent.append(kw)
        return "x"


class FakeHub:
    def __init__(self):
        status = SimpleNamespace(state="printing", isIdle=False, progress=0.5, printDuration=600, remaining_seconds=900,
                                 currentLayer=10, totalLayers=100, z=2.0, tools=[SimpleNamespace(temperature=245.0, target=245.0)],
                                 activeTool=0, bed=SimpleNamespace(temperature=70.0, target=70.0), fileName="gcodes/Teil.gcode")
        driver = SimpleNamespace(capabilities=lambda s: {"camera": "snapshot"})
        self.rt = SimpleNamespace(conn=SimpleNamespace(id="p1", name="Snapmaker U1", host="192.168.68.57"), online=True,
                                  status=status, driver=driver)
        self.runtimes = {"p1": self.rt}
        self.commands = []

    async def command(self, pid, body):
        self.commands.append((pid, body))

    def watch_camera(self, pid):
        return SimpleNamespace(picture=lambda: ("frame", b"\xff\xd8\xff\xe0jpeg"))


class GuestServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = GuestStore(Path(self.tmp.name))
        self.hub = FakeHub()
        self.spool = FakeSpool()
        self.log = []
        eventlog = SimpleNamespace(add=lambda *a, **k: self.log.append(a))
        self.guests = server.Guests(self.store, self.hub, eventlog, self.spool, ORIGIN)
        app = server.create_guest_app(self.guests, support.WEB / "guest",
                                      frozenset({HOST, "netzpi.taild99820.ts.net", "127.0.0.1:8097"}))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.g, self.token, self.pin = self.store.create("Lena", 30, "control")

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def req(self, method, path, *, ip="203.0.113.7", host=HOST, origin=ORIGIN, cookie=None, data=None, json_body=None,
                  extra=None):
        headers = {"Host": host, "X-Forwarded-For": ip, "Tailscale-Funnel-Request": "?1"}
        if origin:
            headers["Origin"] = origin
        if cookie:
            headers["Cookie"] = f"{server.COOKIE}={cookie}"
        headers.update(extra or {})
        r = await self.client.request(method, path, headers=headers, data=data, json=json_body, allow_redirects=False)
        return r, await r.read()

    async def login(self, pin=None, ip="203.0.113.7"):
        r, _ = await self.req("POST", f"/z/{self.token}/login", ip=ip, data={"pin": pin or self.pin})
        return r

    def assert_private(self, h):
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        self.assertEqual(h["Cache-Control"], "no-store")
        self.assertIn("noindex", h["X-Robots-Tag"])
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])

    async def test_closed_paths_are_bare_404(self):
        for method, path, host in [("GET", "/", HOST), ("GET", f"/z/{'A' * 43}/", HOST), ("GET", "/api/printers", HOST),
                                   ("GET", f"/z/{self.token}/../../api/session", HOST), ("GET", f"/z/{self.token}/", "evil.example"),
                                   ("GET", f"/z/{self.token}/state.json", HOST), ("PUT", f"/z/{self.token}/", HOST)]:
            r, body = await self.req(method, path, host=host)
            self.assertEqual((r.status, body), (404, b""), path)
            self.assert_private(r.headers)
        r, body = await self.req("GET", f"/z/{self.token}/")
        self.assertEqual(r.status, 200)
        self.assertIn(b'name="pin"', body)
        self.assertNotIn(b"192.168", body)
        self.assert_private(r.headers)

    async def test_login_session_state_and_logout(self):
        r = await self.login()
        self.assertEqual(r.status, 303)
        cookie = r.cookies[server.COOKIE]
        self.assertTrue(cookie["httponly"] and cookie["secure"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(cookie["path"], f"/z/{self.token}/")
        sid = cookie.value
        r, body = await self.req("GET", f"/z/{self.token}/state.json", cookie=sid)
        self.assertEqual(r.status, 200)
        st = json.loads(body)
        self.assertEqual(st["printers"][0]["name"], "Snapmaker U1")
        self.assertEqual(st["printers"][0]["file"], "Teil.gcode")
        self.assertNotIn("192.168", body.decode())
        r, body = await self.req("GET", f"/z/{self.token}/cam/0.jpg", cookie=sid)
        self.assertEqual((r.status, body[:2]), (200, b"\xff\xd8"))
        self.assertEqual(self.spool.sent[0]["quelle"], "makerslice-zugang")
        self.assertEqual(self.spool.sent[0]["stufe"], "info")
        self.assertNotIn("203.0.113.7", json.dumps(self.spool.sent))
        r, _ = await self.req("POST", f"/z/{self.token}/logout", cookie=sid)
        self.assertEqual(r.status, 303)
        r, _ = await self.req("GET", f"/z/{self.token}/state.json", cookie=sid)
        self.assertEqual(r.status, 404)

    async def test_pin_lock_per_ip_and_auto_disable(self):
        for i in range(LOCK_AFTER):
            r = await self.login("000000" if self.pin != "000000" else "111111")
        body = await r.read()
        self.assertIn("Zu viele".encode(), body)
        self.assertEqual(self.spool.sent[-1]["stufe"], "warnung")
        r = await self.login()   # right PIN, but this IP is locked
        self.assertIn("Zu viele".encode(), await r.read())
        self.assertEqual(r.status, 200)
        wrong = "000000" if self.pin != "000000" else "111111"
        for i in range(DISABLE_AFTER - LOCK_AFTER):
            await self.login(wrong, ip=f"198.51.100.{i}")
        g = self.store.get(self.g["id"])
        self.assertFalse(g["active"])
        self.assertEqual(self.spool.sent[-1]["stufe"], "alarm")
        r, body = await self.req("GET", f"/z/{self.token}/")
        self.assertEqual((r.status, body), (404, b""))

    async def test_rights_and_csrf(self):
        sid = (await self.login()).cookies[server.COOKIE].value
        path = f"/z/{self.token}/cmd"
        hdr = {"X-MakerSlice": "1"}
        r, _ = await self.req("POST", path, cookie=sid, json_body={"printer": 0, "command": "pause", "confirm": True})
        self.assertEqual(r.status, 404, "without X-MakerSlice")
        r, _ = await self.req("POST", path, cookie=sid, origin="https://evil.example", extra=hdr,
                              json_body={"printer": 0, "command": "pause", "confirm": True})
        self.assertEqual(r.status, 404, "foreign Origin")
        for cmd in ("setTemperature", "startFile", "heatersOff", "preheat"):
            r, _ = await self.req("POST", path, cookie=sid, extra=hdr, json_body={"printer": 0, "command": cmd, "confirm": True})
            self.assertEqual(r.status, 400, cmd)
        r, _ = await self.req("POST", path, cookie=sid, extra=hdr, json_body={"printer": 0, "command": "cancel", "confirm": True})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.hub.commands, [("p1", {"command": "cancel", "confirm": True})])
        self.assertEqual(self.spool.sent[-1]["stufe"], "warnung")
        self.store.update(self.g["id"], rights="view")   # ends the sessions
        r, _ = await self.req("GET", f"/z/{self.token}/state.json", cookie=sid)
        self.assertEqual(r.status, 404)
        sid = (await self.login()).cookies[server.COOKIE].value
        r, _ = await self.req("POST", path, cookie=sid, extra=hdr, json_body={"printer": 0, "command": "pause", "confirm": True})
        self.assertEqual(r.status, 403)

    async def test_deactivate_and_expiry_end_everything(self):
        sid = (await self.login()).cookies[server.COOKIE].value
        self.store.update(self.g["id"], active=False)
        r, _ = await self.req("GET", f"/z/{self.token}/state.json", cookie=sid)
        self.assertEqual(r.status, 404)
        self.store.update(self.g["id"], active=True)
        self.assertIsNotNone(self.store.by_token(self.token))
        self.store.get(self.g["id"])["expiresAt"] = time.time() - 1
        self.assertIsNone(self.store.by_token(self.token))
        self.assertFalse(self.store.any_usable())


class GuestStoreTests(unittest.TestCase):
    def test_secrets_are_never_stored_readable(self):
        with tempfile.TemporaryDirectory() as d:
            s = GuestStore(Path(d))
            g, token, pin = s.create("Lena", 90, "view")
            raw = (Path(d) / "guests.json").read_text()
            self.assertNotIn(token, raw)
            self.assertNotIn(f'"{pin}"', raw)
            self.assertEqual((Path(d) / "guests.json").stat().st_mode & 0o777, 0o600)
            for bad in (0, 91, True, "30"):
                with self.assertRaises(ValueError):
                    s.create("X", bad, "view")
            with self.assertRaises(ValueError):
                s.create("X", 30, "admin")

    def test_forwarded_for_only_trusted_from_localhost(self):
        mk = lambda peer: SimpleNamespace(remote=peer, headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.9"})
        self.assertEqual(server.client_ip(mk("127.0.0.1")), "203.0.113.9")
        self.assertEqual(server.client_ip(mk("100.64.0.5")), "100.64.0.5")

    def test_spool_accepts_only_known_sources(self):
        with self.assertRaises(spool_mod.InvalidMessage):
            spool_mod.build_message(stufe="info", art="x", drucker=None, titel="t", text="", zeit=1, bild=None,
                                    name="makerslice-1-ab", quelle="fremd")
        data = json.loads(spool_mod.build_message(stufe="info", art="x", drucker=None, titel="t", text="", zeit=1,
                                                  bild=None, name="makerslice-1-ab", quelle="makerslice-zugang"))
        self.assertEqual(data["quelle"], "makerslice-zugang")


if __name__ == "__main__":
    unittest.main()
