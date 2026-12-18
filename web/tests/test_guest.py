"""Gastzugang (guest/): link + password, owner approves each new device, rights view / control / full."""
from __future__ import annotations

import gzip
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import support  # noqa: F401 – import path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from makerslice_web.alerts import spool as spool_mod
from makerslice_web.guest import server
from makerslice_web.guest.store import DISABLE_AFTER, LOCK_AFTER, GuestStore

HOST = "netzpi.taild99820.ts.net:10000"
ORIGIN = "https://netzpi.taild99820.ts.net:10000"
HUB_HOST = "netzpi.taild99820.ts.net"
HUB_ORIGIN = "https://netzpi.taild99820.ts.net"


SCRIPT = b"export const a = 1;\n" * 50
PACKED = gzip.compress(SCRIPT, 6, mtime=0)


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
        eventlog = SimpleNamespace(add=lambda *a, **k: None)
        # A stand-in for the hub listener that records what the guest listener forwards.
        self.seen = []

        async def upstream(request: web.Request):
            body = await request.read()
            self.seen.append((request.method, request.path_qs, dict(request.headers), body))
            if request.path.startswith("/static/v/"):      # as the hub serves a versioned file (assets.py)
                return web.Response(body=PACKED, content_type="text/javascript", headers={
                    "Content-Encoding": "gzip", "Cache-Control": "private, max-age=31536000, immutable",
                    "ETag": '"1-2-gz"', "Vary": "Accept-Encoding"})
            return web.json_response({"ok": True, "path": request.path})
        up = web.Application()
        up.router.add_route("*", "/{tail:.*}", upstream)
        self.up = TestServer(up)
        await self.up.start_server()
        self.guests = server.Guests(self.store, self.hub, eventlog, self.spool, ORIGIN,
                                    upstream=str(self.up.make_url("")).rstrip("/"), hub_host=HUB_HOST,
                                    hub_origin=HUB_ORIGIN, secret="internal-secret")
        app = server.create_guest_app(self.guests, support.WEB / "guest",
                                      frozenset({HOST, "netzpi.taild99820.ts.net", "127.0.0.1:8097"}))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.g, self.token, self.pw = self.store.create("Lena", 30, "control")

    async def asyncTearDown(self):
        await self.client.close()
        await self.up.close()
        self.tmp.cleanup()

    async def req(self, method, path, *, ip="203.0.113.7", host=HOST, origin=ORIGIN, cookies=None, data=None,
                  json_body=None, extra=None):
        headers = {"Host": host, "X-Forwarded-For": ip, "Tailscale-Funnel-Request": "?1", "User-Agent": "iPhone Safari"}
        if origin:
            headers["Origin"] = origin
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        headers.update(extra or {})
        r = await self.client.request(method, path, headers=headers, data=data, json=json_body, allow_redirects=False)
        return r, await r.read()

    async def signed_in(self, ip="203.0.113.7") -> dict:
        """Password -> new device -> owner approves -> session cookie."""
        r, _ = await self.req("POST", f"/z/{self.token}/login", ip=ip, data={"password": self.pw})
        self.assertEqual(r.status, 303)
        device = r.cookies[server.DEVICE_COOKIE].value
        r, body = await self.req("GET", f"/z/{self.token}/", cookies={server.DEVICE_COOKIE: device})
        self.assertIn("Freigabe".encode(), body, "waits for the owner")
        self.assertEqual(self.spool.sent[-1]["stufe"], "warnung")
        did = self.store.get(self.g["id"])["devices"][-1]["id"]
        self.store.approve_device(self.g["id"], did)
        r, _ = await self.req("GET", f"/z/{self.token}/", cookies={server.DEVICE_COOKIE: device})
        self.assertEqual(r.status, 303)
        c = r.cookies[server.COOKIE]
        self.assertTrue(c["httponly"] and c["secure"])
        self.assertEqual((c["samesite"], c["path"]), ("Strict", "/"))
        return {server.COOKIE: c.value, server.DEVICE_COOKIE: device}

    def assert_private(self, h):
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        self.assertIn("noindex", h["X-Robots-Tag"])
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])

    async def test_closed_paths_are_bare_404(self):
        for method, path, host in [("GET", "/", HOST), ("GET", "/api/printers", HOST), ("GET", f"/z/{'A' * 43}/", HOST),
                                   ("GET", f"/z/{self.token}/../../api/session", HOST), ("GET", f"/z/{self.token}/", "evil.example"),
                                   ("GET", f"/z/{self.token}/state.json", HOST), ("PUT", f"/z/{self.token}/", HOST),
                                   ("GET", "/etc/passwd", HOST)]:
            r, body = await self.req(method, path, host=host)
            self.assertEqual((r.status, body), (404, b""), path)
            self.assert_private(r.headers)
        r, body = await self.req("GET", f"/z/{self.token}/")
        self.assertEqual(r.status, 200)
        self.assertIn(b'name="password"', body)
        self.assertNotIn(b"192.168", body)
        self.assertEqual(self.seen, [], "nothing reached the hub")

    async def test_device_approval_session_and_logout(self):
        cookies = await self.signed_in()
        r, body = await self.req("GET", f"/z/{self.token}/state.json", cookies=cookies)
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(body)["printers"][0]["file"], "Teil.gcode")
        r, body = await self.req("GET", f"/z/{self.token}/cam/0.jpg", cookies=cookies)
        self.assertEqual((r.status, body[:2]), (200, b"\xff\xd8"))
        self.assertTrue(all(m["quelle"] == "makerslice-zugang" for m in self.spool.sent))
        self.assertNotIn("203.0.113.7", json.dumps(self.spool.sent))
        r, _ = await self.req("POST", f"/z/{self.token}/logout", cookies=cookies)
        self.assertEqual(r.status, 303)
        r, _ = await self.req("GET", f"/z/{self.token}/state.json", cookies=cookies)
        self.assertEqual(r.status, 404)
        # After logout the approved device needs the password again – and gets in without a new approval.
        r, body = await self.req("GET", f"/z/{self.token}/", cookies={server.DEVICE_COOKIE: cookies[server.DEVICE_COOKIE]})
        self.assertIn(b'name="password"', body)
        r, _ = await self.req("POST", f"/z/{self.token}/login", data={"password": self.pw},
                              cookies={server.DEVICE_COOKIE: cookies[server.DEVICE_COOKIE]})
        self.assertIn(server.COOKIE, r.cookies)
        # Removing the device ends its sessions.
        sid = r.cookies[server.COOKIE].value
        self.store.remove_device(self.g["id"], self.store.get(self.g["id"])["devices"][0]["id"])
        r, _ = await self.req("GET", f"/z/{self.token}/state.json", cookies={server.COOKIE: sid})
        self.assertEqual(r.status, 404)

    async def test_approval_after_90_days_is_shown_as_expired_and_reported(self):
        """Review 2026-12-06: the device showed "Freigegeben" but could not get in, and nobody was told."""
        from makerslice_web.guest import GuestAccess
        cookies = await self.signed_in()
        await self.req("POST", f"/z/{self.token}/logout", cookies=cookies)
        g = self.store.get(self.g["id"])
        g["devices"][0]["approvedAt"] = time.time() - 91 * 86400
        r, _ = await self.req("POST", f"/z/{self.token}/login", data={"password": self.pw},
                              cookies={server.DEVICE_COOKIE: cookies[server.DEVICE_COOKIE]})
        self.assertNotIn(server.COOKIE, r.cookies, "no session without a new approval")
        self.assertIn("Freigabe abgelaufen", self.spool.sent[-1]["titel"])
        fake = SimpleNamespace(store=self.store, funnel=SimpleNamespace(public=True), guests=SimpleNamespace(count=lambda gid: 0))
        pj = GuestAccess.public_json(fake, g)
        self.assertEqual((pj["devices"][0]["approved"], pj["devices"][0]["expired"], pj["waiting"]), (False, True, 1))
        self.store.approve_device(g["id"], g["devices"][0]["id"])
        pj = GuestAccess.public_json(fake, g)
        self.assertEqual((pj["devices"][0]["approved"], pj["devices"][0]["expired"], pj["waiting"]), (True, False, 0))

    async def test_safari_form_post_with_origin_null(self):
        r, body = await self.req("POST", f"/z/{self.token}/login", origin="null", data={"password": self.pw},
                                 extra={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status, 303, "Safari sends Origin: null for form posts under no-referrer")
        r, body = await self.req("POST", f"/z/{self.token}/login", origin="null", data={"password": self.pw},
                                 extra={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual((r.status, body), (404, b""))
        self.assertTrue(r.headers["Content-Type"].startswith("text/plain"), "no download prompt in Safari")

    async def test_wrong_password_lock_and_auto_disable(self):
        for _ in range(LOCK_AFTER):
            r, body = await self.req("POST", f"/z/{self.token}/login", data={"password": "falsch-falsch"})
        self.assertIn("Zu viele".encode(), body)
        self.assertEqual(self.spool.sent[-1]["stufe"], "warnung")
        r, body = await self.req("POST", f"/z/{self.token}/login", data={"password": self.pw})
        self.assertIn("Zu viele".encode(), body, "this IP is locked, also with the right password")
        for i in range(DISABLE_AFTER - LOCK_AFTER):
            await self.req("POST", f"/z/{self.token}/login", ip=f"198.51.100.{i}", data={"password": "falsch-falsch"})
        self.assertFalse(self.store.get(self.g["id"])["active"])
        self.assertEqual(self.spool.sent[-1]["stufe"], "alarm")
        r, body = await self.req("GET", f"/z/{self.token}/")
        self.assertEqual((r.status, body), (404, b""))

    async def test_control_rights_and_csrf(self):
        cookies = await self.signed_in()
        path, hdr = f"/z/{self.token}/cmd", {"X-MakerSlice": "1"}
        r, _ = await self.req("POST", path, cookies=cookies, json_body={"printer": 0, "command": "pause", "confirm": True})
        self.assertEqual(r.status, 404, "without X-MakerSlice")
        r, _ = await self.req("POST", path, cookies=cookies, origin="https://evil.example", extra=hdr,
                              json_body={"printer": 0, "command": "pause", "confirm": True})
        self.assertEqual(r.status, 404, "foreign Origin")
        for cmd in ("setTemperature", "startFile", "heatersOff"):
            r, _ = await self.req("POST", path, cookies=cookies, extra=hdr, json_body={"printer": 0, "command": cmd, "confirm": True})
            self.assertEqual(r.status, 400, cmd)
        r, _ = await self.req("POST", path, cookies=cookies, extra=hdr, json_body={"printer": 0, "command": "cancel", "confirm": True})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.hub.commands, [("p1", {"command": "cancel", "confirm": True})])
        r, _ = await self.req("GET", "/", cookies=cookies)
        self.assertEqual(r.status, 404, "rights 'control' do not open the full website")

    async def test_full_rights_forward_to_the_hub_as_member(self):
        self.store.update(self.g["id"], rights="full")
        cookies = await self.signed_in()
        r, body = await self.req("GET", "/api/library?x=1", cookies=cookies)
        self.assertEqual(r.status, 200)
        method, path, headers, _ = self.seen[-1]
        self.assertEqual((method, path), ("GET", "/api/library?x=1"))
        self.assertEqual(headers["Host"], HUB_HOST)
        self.assertEqual(headers["Tailscale-User-Login"], f"zugang:{self.g['id']}")
        self.assertEqual(headers["X-MakerSlice-Internal"], "internal-secret")
        self.assertNotIn("Cookie", headers, "the guest's cookies never reach the hub")
        r, _ = await self.req("POST", "/api/printers/p1/command", cookies=cookies, extra={"X-MakerSlice": "1"},
                              json_body={"command": "startFile", "path": "a.gcode", "confirm": True})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.seen[-1][2]["Origin"], HUB_ORIGIN, "Origin rewritten for the hub")
        self.assertEqual(json.loads(self.seen[-1][3])["command"], "startFile")
        n = len(self.seen)
        r, _ = await self.req("POST", "/api/printers/p1/command", cookies=cookies, origin="https://evil.example",
                              extra={"X-MakerSlice": "1"}, json_body={"command": "startFile"})
        self.assertEqual((r.status, len(self.seen)), (404, n), "foreign Origin never forwarded")
        self.store.update(self.g["id"], active=False)
        r, _ = await self.req("GET", "/api/library", cookies=cookies)
        self.assertEqual((r.status, len(self.seen)), (404, n), "deactivated: nothing forwarded")

    async def test_full_rights_pass_packed_versioned_files_through_untouched(self):
        """The website's files travel as gzip under an address the browser may keep (assets.py): the guest listener
        hands on what the browser accepts and returns the hub's answer byte for byte, with the hub's caching."""
        self.store.update(self.g["id"], rights="full")
        cookies = await self.signed_in()
        path = "/static/v/0123456789ab/js/views/slice.js"
        r, body = await self.req("GET", path, cookies=cookies, extra={"Accept-Encoding": "gzip", "If-None-Match": '"old"'})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.seen[-1][1], path)
        self.assertEqual(self.seen[-1][2]["Accept-Encoding"], "gzip")
        self.assertEqual(self.seen[-1][2]["If-None-Match"], '"old"')
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        self.assertEqual(r.headers["Content-Length"], str(len(PACKED)), "not unpacked and packed again on the way")
        self.assertEqual(r.headers["Cache-Control"], "private, max-age=31536000, immutable")
        self.assertEqual(r.headers["ETag"], '"1-2-gz"')
        self.assertEqual(body, SCRIPT)                # the test client unpacks what arrived


class GuestStoreTests(unittest.TestCase):
    def test_secrets_are_never_stored_readable(self):
        with tempfile.TemporaryDirectory() as d:
            s = GuestStore(Path(d))
            g, token, pw = s.create("Lena", 90, "full")
            self.assertGreaterEqual(len(pw), 10)
            raw = (Path(d) / "guests.json").read_text()
            self.assertNotIn(token, raw)
            self.assertNotIn(pw, raw)
            self.assertEqual((Path(d) / "guests.json").stat().st_mode & 0o777, 0o600)
            for bad in (0, 91, True, "30"):
                with self.assertRaises(ValueError):
                    s.create("X", bad, "view")
            with self.assertRaises(ValueError):
                s.create("X", 30, "admin")
            with self.assertRaises(ValueError):
                s.create("X", 30, "full", password="kurz")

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


class ZugangStatusTests(unittest.TestCase):
    def test_status_file_for_netzpi(self):
        import os
        from makerslice_web.guest import GuestAccess
        with tempfile.TemporaryDirectory() as d:
            store = GuestStore(Path(d))
            path = Path(d) / "status.json"
            access = GuestAccess(store, None, None, ORIGIN, path)
            access.write_status()
            data = json.loads(path.read_text())
            self.assertEqual((data["v"], data["aktive_zugaenge"]), (1, 0))
            self.assertLess(abs(data["zeit"] - time.time()), 5)
            g, token, pw = store.create("Lena", 30, "full")
            store.create("Alt", 1, "view")
            store.guests[-1]["expiresAt"] = time.time() - 1
            access.write_status()
            raw = path.read_text()
            self.assertEqual(json.loads(raw)["aktive_zugaenge"], 1, "expired accesses do not count")
            for secret in ("Lena", token, pw, g["id"]):
                self.assertNotIn(secret, raw)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o644)
            self.assertEqual(sorted(os.listdir(d)), ["guests.json", "status.json"], "no tmp file left")


class LimitTests(unittest.TestCase):
    """Review 2026-12-06: 404 noise used up the shared budget; one login POST per address grew memory."""

    def test_valid_links_pass_a_404_flood_and_ipv6_counts_per_64(self):
        from makerslice_web.share.limits import Limits
        lim = Limits()
        for i in range(400):                       # many addresses, junk paths: the total bucket runs dry
            lim.allow_request(f"198.51.100.{i % 250}")
        self.assertFalse(lim.allow_request("203.0.113.9"), "unknown request: refused")
        self.assertTrue(lim.allow_request("203.0.113.9", known=True), "valid link still gets in")
        ok = sum(lim.allow_request(f"2001:db8:1:2::{i:x}", known=True) for i in range(60))
        self.assertLessEqual(ok, 31, "one /64 shares one budget")

    def test_login_bookkeeping_keeps_no_entry_without_failures(self):
        with tempfile.TemporaryDirectory() as d:
            store = GuestStore(Path(d))
            g, _, _ = store.create("Lena", 30, "control")
            for i in range(100):
                store.locked_for(g, f"203.0.113.{i}")
            self.assertEqual(store.fails, {})


class OwnerAccessTests(unittest.TestCase):
    def test_owner_access_renews_while_used_and_still_ends_unused(self):
        with tempfile.TemporaryDirectory() as d:
            store = GuestStore(Path(d))
            g, _, _ = store.create("FelixMobil", 30, "owner")
            dev, _ = store.add_device(g, "iPhone · Chrome", "203.0.113.0/24")
            store.approve_device(g["id"], dev["id"])
            now = time.time() + 60 * 86400                  # 60 days later, still in use
            store.renew_owner(g, dev, now)
            self.assertGreater(g["expiresAt"], now + 89 * 86400, "access pushed 90 days ahead")
            self.assertEqual(dev["approvedAt"], now, "device approval renewed")
            self.assertTrue(store.usable(g, now + 80 * 86400) and store.device_ok(dev, now + 80 * 86400))
            self.assertFalse(store.usable(g, now + 91 * 86400), "unused for 90 days: ends")
            full, _, _ = store.create("Nadja", 30, "full")
            before = full["expiresAt"]
            store.renew_owner(full, None, now)
            self.assertEqual(full["expiresAt"], before, "only the owner's access renews")
