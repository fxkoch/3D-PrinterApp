"""Nutzer (Tailscale-Teilen): owner / member / no access, as agreed with netzpi on 2026-12-05."""
from __future__ import annotations

import shutil
import unittest

import support

from aiohttp.test_utils import TestClient, TestServer

from makerslice_web import users as users_mod
from makerslice_web.app import create_app

OWNER = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}
LENA = {"Tailscale-User-Login": "lena@example", "Tailscale-User-Name": "Lena", "User-Agent": "iPhone Safari"}
STRANGER = {"Tailscale-User-Login": "fremd@example"}


class UsersCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.port = support.free_port()
        self.base = support.TMP / f"users-{self.port}"
        self.cfg = support.make_config(f"users-{self.port}", self.port, members=("lena@example",),
                                       guest_port=support.free_port(), viewer_port=support.free_port())
        self.app = create_app(self.cfg)
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()
        self.notes = []
        orig = users_mod._notify

        async def capture(app, stufe, titel, text=""):
            self.notes.append((stufe, titel))
            await orig(app, stufe, titel, text)
        users_mod._notify = capture
        self.addCleanup(setattr, users_mod, "_notify", orig)

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.base, ignore_errors=True)

    async def call(self, who: dict, method: str, path: str, body=None):
        h = {"Host": f"127.0.0.1:{self.port}", **who}
        if method != "GET":
            h.update({"Origin": support.PUBLIC if hasattr(support, "PUBLIC") else self.cfg.public_origin, "X-MakerSlice": "1"})
        r = await self.client.request(method, path, json=body, headers=h)
        data = await r.json() if r.content_type == "application/json" else None
        return r.status, data

    async def test_unknown_login_has_no_access_at_all(self):
        for method, path in [("GET", "/api/session"), ("GET", "/api/printers"), ("GET", "/api/library"), ("GET", "/")]:
            status, _ = await self.call(STRANGER, method, path)
            self.assertEqual(status, 403, path)
        status, data = await self.call(OWNER, "GET", "/api/users")
        self.assertEqual(status, 200)
        self.assertIn("fremd@example", data["denied"])

    async def test_member_prints_but_does_not_manage(self):
        status, data = await self.call(LENA, "GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["role"], "member")
        self.assertEqual(self.notes[0][0], "info", "first request from a new device")
        for method, path in [("GET", "/api/printers"), ("GET", "/api/library"), ("GET", "/api/cloud")]:
            status, _ = await self.call(LENA, method, path)
            self.assertEqual(status, 200, path)
        for method, path, body in [
                ("POST", "/api/printers", {"name": "X", "kind": "moonraker", "host": "127.0.0.1", "model": "snapmakerU1"}),
                ("PUT", "/api/printers/abc", {}), ("DELETE", "/api/printers/abc", None),
                ("PUT", "/api/cloud", {"repository": "evil/repo"}), ("PUT", "/api/alerts", {"groups": {}}),
                ("GET", "/api/guests", None), ("POST", "/api/guests", {}), ("GET", "/api/users", None),
                ("POST", "/api/users", {"login": "x@y"}), ("DELETE", "/api/makerworld/account", None),
                ("POST", "/api/makerworld/login", {}), ("POST", "/api/printers/abc/share", {})]:
            status, data = await self.call(LENA, method, path, body)
            self.assertEqual(status, 403, f"{method} {path}")
            self.assertEqual(data["error"]["code"], "owner_only")

    async def test_owner_manages_members(self):
        status, data = await self.call(OWNER, "PATCH", "/api/users/lena%40example", {"active": False})
        self.assertEqual(status, 200)
        status, _ = await self.call(LENA, "GET", "/api/printers")
        self.assertEqual(status, 403, "deactivated member has no access")
        status, _ = await self.call(OWNER, "POST", "/api/users", {"login": "lena@example"})
        self.assertEqual(status, 400, "already listed")
        status, data = await self.call(OWNER, "DELETE", "/api/users/lena%40example")
        self.assertEqual((status, data["members"]), (200, []))

    async def test_open_live_stream_ends_when_the_member_is_deactivated(self):
        """Review 2026-12-06: the stream kept delivering printer states and log entries after the owner revoked."""
        import asyncio
        from makerslice_web.app import EVENTS
        r = await self.client.get("/api/events", headers={"Host": f"127.0.0.1:{self.port}", **LENA})
        self.assertEqual(r.status, 200)
        head = await r.content.readuntil(b"\n\n")
        head += await r.content.readuntil(b"\n\n")
        self.assertIn(b"event: hello", head)
        status, _ = await self.call(OWNER, "PATCH", "/api/users/lena%40example", {"active": False})
        self.assertEqual(status, 200)
        self.app[EVENTS].broadcast("state", {"x": 1})

        async def rest():
            data = b""
            while chunk := await r.content.read(4096):
                data += chunk
            return data
        tail = await asyncio.wait_for(rest(), 5)
        self.assertNotIn(b'"x":1', tail, "nothing more after the revocation")
        r.close()

    async def test_print_start_by_member_is_reported(self):
        req = SimpleRequest("POST", "/api/printers/p1/command", {"command": "startFile", "path": "a.gcode", "confirm": True})
        self.assertEqual(await users_mod._print_start(req), "p1")
        req = SimpleRequest("POST", "/api/printers/p1/command", {"command": "pause"})
        self.assertIsNone(await users_mod._print_start(req))
        req = SimpleRequest("POST", "/api/library/l0123456789abcdef/send", {"printerId": "p2", "mode": "print"})
        self.assertEqual(await users_mod._print_start(req), "p2")
        req = SimpleRequest("POST", "/api/uploads", None, query={"mode": "print", "printer": "p3"})
        self.assertEqual(await users_mod._print_start(req), "p3")


class SimpleRequest:
    def __init__(self, method, path, body, query=None):
        import json
        self.method, self.path = method, path
        self._body = json.dumps(body).encode() if body is not None else b""
        self.query = query or {}
        self.content_length = len(self._body)

    async def read(self):
        return self._body


if __name__ == "__main__":
    unittest.main()


class GuestMemberTests(UsersCase):
    async def test_forwarded_full_guest_is_a_member_only_with_the_secret(self):
        from makerslice_web.guest import ACCESS
        from makerslice_web.users import INTERNAL
        store = self.app[ACCESS].store
        g, _, _ = store.create("Lena", 30, "full")
        who = {"Tailscale-User-Login": f"zugang:{g['id']}", "Tailscale-User-Name": "Lena",
               "X-MakerSlice-Internal": self.app[INTERNAL]}
        status, data = await self.call(who, "GET", "/api/session")
        self.assertEqual((status, data["user"]["role"]), (200, "member"))
        status, _ = await self.call(who, "GET", "/api/library")
        self.assertEqual(status, 200)
        status, data = await self.call(who, "POST", "/api/printers", {"name": "X"})
        self.assertEqual((status, data["error"]["code"]), (403, "owner_only"))
        status, _ = await self.call({**who, "X-MakerSlice-Internal": "falsch"}, "GET", "/api/library")
        self.assertEqual(status, 403, "a forged guest login without the secret has no access")
        store.update(g["id"], rights="control")
        status, _ = await self.call(who, "GET", "/api/library")
        self.assertEqual(status, 403, "only rights 'full' open the website")
        status, data = await self.call(OWNER, "GET", "/api/users")
        self.assertFalse(any(x.startswith("zugang:") for x in data["denied"]), "guest logins are not listed as denied")
        store.update(g["id"], rights="owner")      # the owner's own phone on the road
        status, data = await self.call(who, "GET", "/api/session")
        self.assertEqual((status, data["user"]["role"]), (200, "owner"))
        status, _ = await self.call(who, "GET", "/api/users")
        self.assertEqual(status, 200, "owner rights: settings and users too")
        status, _ = await self.call({**who, "X-MakerSlice-Internal": "falsch"}, "GET", "/api/users")
        self.assertEqual(status, 403, "still only through the guest listener")


class OwnerOnlyExtraTests(UsersCase):
    async def test_member_cannot_clear_log_or_calibrate(self):
        status, data = await self.call(LENA, "DELETE", "/api/log")
        self.assertEqual((status, data["error"]["code"]), (403, "owner_only"))
        status, data = await self.call(LENA, "POST", "/api/printers/p1/command", {"command": "calibrate", "steps": ["mesh"]})
        self.assertEqual((status, data["error"]["code"]), (403, "owner_only"))
