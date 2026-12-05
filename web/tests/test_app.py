"""Access guard, error format, headers and static files (API.md 1)."""
from __future__ import annotations

import shutil
import unittest

import support  # noqa: F401  (sets the import path)
from aiohttp.test_utils import TestClient, TestServer

from makerslice_web.app import create_app

LOGIN = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}


class AppTest(unittest.IsolatedAsyncioTestCase):
    dev_user: str | None = None

    async def asyncSetUp(self) -> None:
        self.port = support.free_port()
        self.cfg = support.make_config(f"app-{self.port}", self.port, dev_user=self.dev_user)
        self.server = TestServer(create_app(self.cfg), host="127.0.0.1", port=self.port)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self.host = {"Host": f"127.0.0.1:{self.port}"}

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.cfg.state_dir.parent, ignore_errors=True)

    async def get(self, path, **headers):
        return await self.client.get(path, headers={**self.host, **headers})


class GuardTest(AppTest):
    async def test_healthz_without_login(self):
        r = await self.get("/healthz")
        self.assertEqual(r.status, 200)
        self.assertEqual(await r.json(), {"ok": True})

    async def test_api_needs_tailscale_login(self):
        r = await self.get("/api/session")
        self.assertEqual(r.status, 401)
        body = await r.json()
        self.assertEqual(body["error"]["code"], "unauthorized")
        self.assertEqual(body["error"]["message"], "Nur über Tailscale erreichbar.")

    async def test_page_needs_tailscale_login(self):
        r = await self.get("/")
        self.assertEqual(r.status, 401)
        self.assertEqual(await r.text(), "Nur über Tailscale erreichbar.")

    async def test_session(self):
        r = await self.get("/api/session", **LOGIN)
        self.assertEqual(r.status, 200)
        s = await r.json()
        self.assertEqual(s["user"], {"login": "felix@example", "name": "Felix", "role": "owner"})
        self.assertEqual(s["limits"]["temperature"]["tool"]["minWhilePrinting"], 150)
        self.assertEqual([m["id"] for m in s["models"]], ["snapmakerU1", "kobraS1", "bambuP1S", "bambuA1"])
        self.assertEqual(r.headers["Cache-Control"], "no-store")

    async def test_foreign_host_rejected(self):
        r = await self.client.get("/api/session", headers={"Host": "evil.example", **LOGIN})
        self.assertEqual(r.status, 421)
        self.assertEqual((await r.json())["error"]["code"], "bad_host")

    async def test_public_host_allowed(self):
        r = await self.client.get("/api/session", headers={"Host": "netzpi.taild99820.ts.net", **LOGIN})
        self.assertEqual(r.status, 200)

    async def test_write_needs_origin_and_header(self):
        origin = {"Origin": "https://netzpi.taild99820.ts.net"}
        cases = [({}, 403), (origin, 403), ({"Origin": "https://evil.example", "X-MakerSlice": "1"}, 403),
                 ({**origin, "X-MakerSlice": "1"}, 404)]  # passes the guard; route does not exist yet
        for extra, status in cases:
            r = await self.client.post("/api/nothing", json={}, headers={**self.host, **LOGIN, **extra})
            self.assertEqual(r.status, status, extra)
            if status == 403:
                self.assertEqual((await r.json())["error"]["code"], "forbidden_origin")

    async def test_security_headers_and_static(self):
        r = await self.get("/", **LOGIN)
        self.assertEqual(r.status, 200)
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("<title>MakerSlice</title>", await r.text())
        r = await self.get("/manifest.webmanifest", **LOGIN)
        self.assertEqual(r.content_type, "application/manifest+json")
        r = await self.get("/static/css/app.css", **LOGIN)
        self.assertEqual(r.status, 200)

    async def test_no_traversal(self):
        for path in ("/static/../server/run.py", "/static/%2e%2e/server/run.py", "/static/..%2fserver/run.py"):
            r = await self.get(path, **LOGIN)
            self.assertIn(r.status, (403, 404), path)

    async def test_unknown_api_is_json_404(self):
        r = await self.get("/api/nope", **LOGIN)
        self.assertEqual(r.status, 404)
        self.assertEqual((await r.json())["error"]["code"], "not_found")


class DevUserTest(AppTest):
    dev_user = "dev@local"

    async def test_dev_user_stands_in(self):
        r = await self.get("/api/session")
        self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["user"]["login"], "dev@local")

    async def test_dev_origin(self):
        r = await self.client.post("/api/nothing", json={}, headers={
            **self.host, "Origin": f"http://127.0.0.1:{self.port}", "X-MakerSlice": "1"})
        self.assertEqual(r.status, 404)


class ConfigTest(unittest.TestCase):
    def test_only_loopback(self):
        with self.assertRaises(ValueError):
            support.make_config("cfg", 8095, host="0.0.0.0")

    def test_load_from_env(self):
        from makerslice_web import config
        cfg = config.load([], env={"STATE_DIRECTORY": "/var/lib/makerslice-web",
                                   "CACHE_DIRECTORY": "/var/cache/makerslice-web",
                                   "MAKERSLICE_SEED": "snapmakerU1:moonraker:192.168.68.57"})
        self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 8095))
        self.assertEqual(cfg.upload_dir.as_posix(), "/var/cache/makerslice-web/uploads")
        self.assertEqual(cfg.allowed_origins, frozenset({"https://netzpi.taild99820.ts.net"}))
        self.assertFalse(cfg.dev)


if __name__ == "__main__":
    unittest.main()
