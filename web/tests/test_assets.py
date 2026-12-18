"""Static files: gzip, addresses the browser may keep for good, and what stays locked out (assets.py, API.md 1)."""
from __future__ import annotations

import os
import re
import shutil
import unittest

import support  # noqa: F401  (sets the import path)
from aiohttp.test_utils import TestClient, TestServer

from makerslice_web import assets as assets_mod
from makerslice_web.app import create_app
from makerslice_web.assets import KEEP, Assets, etag_matches

LOGIN = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}
PLAIN = {"Accept-Encoding": "identity"}
VERSIONED = re.compile(r'"/static/v/([0-9a-f]{12})/js/app\.js"')


class SiteTest(unittest.IsolatedAsyncioTestCase):
    files: dict[str, bytes] | None = None      # None: the real web/static and web/live

    async def asyncSetUp(self) -> None:
        self.port = support.free_port()
        self.base = support.TMP / f"assets-{self.port}"
        extra = {}
        if self.files is not None:
            for rel, data in self.files.items():
                path = self.base / "site" / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            extra = {"static_dir": self.base / "site" / "static", "live_dir": self.base / "site" / "live"}
        self.cfg = support.make_config(f"assets-{self.port}", self.port, **extra)
        self.client = TestClient(TestServer(create_app(self.cfg), host="127.0.0.1", port=self.port))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.base, ignore_errors=True)

    async def get(self, path: str, **headers):
        return await self.client.get(path, headers={"Host": f"127.0.0.1:{self.port}", **LOGIN, **headers})

    async def version(self) -> str:
        r = await self.get("/")
        return VERSIONED.search(await r.text()).group(1)


class RealSiteTest(SiteTest):
    async def test_index_points_to_versioned_files_and_is_never_kept(self):
        r = await self.get("/")
        page = await r.text()
        self.assertEqual(r.status, 200)
        version = VERSIONED.search(page).group(1)
        self.assertIn(f'href="/static/v/{version}/css/app.css"', page)
        self.assertNotIn('"/static/css/', page)
        self.assertNotIn('"/static/js/', page)
        self.assertIn('href="/static/icons/icon.svg"', page)          # a fixed address stays as it is
        self.assertEqual(r.headers["Cache-Control"], "no-cache")
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        self.assertEqual(r.headers["Vary"], "Accept-Encoding")
        again = await self.get("/", **{"If-None-Match": r.headers["ETag"]})
        self.assertEqual(again.status, 304)
        self.assertEqual(await again.read(), b"")
        plain = await self.get("/", **PLAIN)
        self.assertNotIn("Content-Encoding", plain.headers)
        self.assertNotEqual(plain.headers["ETag"], r.headers["ETag"])   # one validator per encoding
        self.assertEqual(await plain.text(), page)

    async def test_versioned_address_may_be_kept_only_with_the_current_version(self):
        version = await self.version()
        on_disk = (self.cfg.static_dir / "js" / "app.js").read_bytes()
        r = await self.get(f"/static/v/{version}/js/app.js")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Cache-Control"], KEEP)
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        self.assertEqual(r.content_type, "text/javascript")
        self.assertEqual(await r.read(), on_disk)
        old = await self.get("/static/v/000000000000/js/app.js")       # an old tab: served, but asked again next time
        self.assertEqual(old.status, 200)
        self.assertEqual(old.headers["Cache-Control"], "no-cache")
        self.assertEqual(await old.read(), on_disk)
        self.assertEqual((await self.get("/static/v/nope/js/app.js")).status, 404)

    async def test_plain_address_asks_again_every_time(self):
        on_disk = (self.cfg.static_dir / "css" / "app.css").read_bytes()
        r = await self.get("/static/css/app.css")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-cache")
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        self.assertEqual(r.content_type, "text/css")
        self.assertEqual(await r.read(), on_disk)
        self.assertEqual((await self.get("/static/css/app.css", **{"If-None-Match": r.headers["ETag"]})).status, 304)
        self.assertEqual((await self.get("/static/css/app.css", **{"If-None-Match": '"other"'})).status, 200)
        plain = await self.get("/static/css/app.css", **PLAIN)
        self.assertNotIn("Content-Encoding", plain.headers)
        self.assertEqual(await plain.read(), on_disk)
        part = await self.get("/static/css/app.css", Range="bytes=0-9")   # a part of a file is never cut out of gzip
        self.assertEqual(part.status, 206)
        self.assertEqual(await part.read(), on_disk[:10])

    async def test_pictures_are_not_packed(self):
        version = await self.version()
        on_disk = (self.cfg.static_dir / "icons" / "icon-192.png").read_bytes()
        for path, cache in (("/static/icons/icon-192.png", "no-cache"), (f"/static/v/{version}/icons/icon-192.png", KEEP),
                            ("/favicon.ico", "no-cache"), ("/apple-touch-icon.png", "no-cache")):
            r = await self.get(path)
            self.assertEqual(r.status, 200, path)
            self.assertEqual(r.content_type, "image/png", path)
            self.assertNotIn("Content-Encoding", r.headers, path)
            self.assertEqual(r.headers["Cache-Control"], cache, path)
        self.assertEqual(await (await self.get("/favicon.ico")).read(), on_disk)

    async def test_everything_the_page_loads_is_there_under_the_version(self):
        version = await self.version()
        page = await (await self.get("/")).text()
        wanted = set(re.findall(r'"(/static/v/[0-9a-f]{12}/[^"]+)"', page))
        self.assertGreaterEqual(len(wanted), 7)                          # six styles and the script
        wanted |= {f"/static/v/{version}/{p.relative_to(self.cfg.static_dir).as_posix()}"
                   for p in (self.cfg.static_dir / "js").rglob("*.js")}
        wanted |= {f"/static/v/{version}/data/filaments.json", f"/static/v/{version}/data/slicer-options.json",
                   f"/static/v/{version}/live/preview3d.js", f"/static/v/{version}/live/three.module.min.js"}
        for path in sorted(wanted):
            r = await self.get(path)
            self.assertEqual(r.status, 200, path)
            self.assertEqual(r.headers["Cache-Control"], KEEP, path)
            self.assertEqual(r.headers["Content-Encoding"], "gzip", path)
            await r.read()

    async def test_scripts_address_their_files_relative(self):
        """An absolute /static/… address inside a script would leave the versioned tree: asked again on every visit,
        and a module loaded under two addresses exists twice."""
        for path in sorted((self.cfg.static_dir / "js").rglob("*.js")):
            code = re.sub(r"^\s*//.*$", "", path.read_text(), flags=re.M)
            self.assertNotRegex(code, r"""['"`]/static/""", path.name)

    async def test_shared_renderer_and_manifest(self):
        for path in ("/static/live/preview3d.js", "/static/live/three.module.min.js"):
            r = await self.get(path)
            self.assertEqual((r.status, r.content_type, r.headers["Cache-Control"]), (200, "text/javascript", "no-cache"), path)
        r = await self.get("/manifest.webmanifest")
        self.assertEqual((r.status, r.content_type), (200, "application/manifest+json"))
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        # nothing else of web/live is reachable through the hub (API.md 19.6)
        for path in ("/static/live/live.js", "/static/live/index.html", "/static/live/vendor/three.module.min.js"):
            self.assertEqual((await self.get(path)).status, 404, path)

    async def test_locked_out(self):
        version = await self.version()
        for prefix in ("/static/", f"/static/v/{version}/"):
            for rest in ("", "js", "js/", "%2e%2e/server/run.py", "..%2fserver/run.py", "js/%2e%2e/%2e%2e/server/run.py",
                         "js//app.js", "%2egitignore", "js%5capp.js", "nothing.js", "js/app.js/x"):
                r = await self.get(prefix + rest)
                self.assertIn(r.status, (403, 404), prefix + rest)
        self.assertEqual((await self.client.get("/static/js/app.js", headers={"Host": f"127.0.0.1:{self.port}"})).status, 401)

    async def test_larger_json_answers_travel_packed(self):
        r = await self.get("/api/session")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        self.assertEqual(r.headers["Vary"], "Accept-Encoding")
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual((await r.json())["user"]["login"], "felix@example")
        plain = await self.get("/api/session", **PLAIN)
        self.assertNotIn("Content-Encoding", plain.headers)
        self.assertEqual((await plain.json())["user"]["login"], "felix@example")
        small = await self.get("/healthz")                                # a few bytes: not worth it
        self.assertNotIn("Content-Encoding", small.headers)
        missing = await self.get("/api/nope")                             # errors stay as they are
        self.assertEqual(missing.status, 404)
        self.assertNotIn("Content-Encoding", missing.headers)


class ChangingSiteTest(SiteTest):
    files = {
        "static/index.html": b'<link rel="stylesheet" href="/static/css/a.css">\n<script type="module" src="/static/js/app.js"></script>\n',
        "static/css/a.css": b"body { color: black; }\n" * 80,
        "static/js/app.js": b"export const a = 1;\n" * 80,
        "static/.secret": b"geheim",
        "static/js/.hidden.js": b"geheim",
        "live/preview3d.js": b"import './three.module.min.js';\n" * 40,
        "live/vendor/three.module.min.js": b"export const three = 3;\n" * 40,
        "live/live.js": b"export const viewer = 1;\n",
        "outside.js": b"export const outside = 1;\n" * 60,
        "guest/guest.js": b"", "guest/guest.css": b"",        # the guest listener reads these two at start
    }

    async def asyncSetUp(self) -> None:
        self.ttl, assets_mod.VERSION_TTL = assets_mod.VERSION_TTL, 0.0   # look at the files on every request
        await super().asyncSetUp()

    async def asyncTearDown(self) -> None:
        assets_mod.VERSION_TTL = self.ttl
        await super().asyncTearDown()

    def write(self, rel: str, data: bytes, at: float) -> None:
        path = self.base / "site" / rel
        path.write_bytes(data)
        os.utime(path, (at, at))

    async def test_version_follows_every_change(self):
        first = await self.version()
        self.assertEqual(first, await self.version())                     # nothing changed: the same address
        self.write("static/js/app.js", b"export const a = 2;\n" * 80, 1_900_000_000)
        second = await self.version()
        self.assertNotEqual(second, first)
        old = await self.get(f"/static/v/{first}/js/app.js")              # the old address: new content, never kept
        self.assertEqual(old.headers["Cache-Control"], "no-cache")
        self.assertEqual(await old.read(), b"export const a = 2;\n" * 80)
        new = await self.get(f"/static/v/{second}/js/app.js")
        self.assertEqual(new.headers["Cache-Control"], KEEP)
        self.assertEqual(await new.read(), b"export const a = 2;\n" * 80)
        self.write("static/js/extra.js", b"export const b = 1;\n", 1_900_000_001)      # a new file
        third = await self.version()
        self.assertNotEqual(third, second)
        (self.base / "site" / "static" / "js" / "extra.js").unlink()                   # … and gone again
        self.assertEqual(await self.version(), second)
        self.write("live/vendor/three.module.min.js", b"export const three = 4;\n" * 40, 1_900_000_002)
        self.assertNotIn(await self.version(), (first, second, third))    # the shared renderer counts too
        self.write("live/live.js", b"export const viewer = 2;\n", 1_900_000_003)
        fourth = await self.version()
        self.write("live/live.js", b"export const viewer = 3;\n", 1_900_000_004)
        self.assertEqual(await self.version(), fourth)                    # the viewer's own files do not

    async def test_same_size_change_is_served_fresh(self):
        version = await self.version()
        r = await self.get(f"/static/v/{version}/css/a.css")
        self.assertEqual(await r.read(), b"body { color: black; }\n" * 80)
        self.write("static/css/a.css", b"body { color: white; }\n" * 80, 1_900_000_010)   # same size, other time
        self.assertEqual(await (await self.get("/static/css/a.css")).read(), b"body { color: white; }\n" * 80)
        changed = await self.get("/static/css/a.css", **{"If-None-Match": r.headers["ETag"]})
        self.assertEqual(changed.status, 200)                             # the old validator no longer fits

    async def test_hidden_files_and_links_out_of_the_folder(self):
        for path in ("/static/.secret", "/static/js/.hidden.js", "/static/%2esecret"):
            self.assertEqual((await self.get(path)).status, 404, path)
        site = self.base / "site"
        os.symlink(site / "outside.js", site / "static" / "js" / "link.js")
        os.symlink(site, site / "static" / "up")
        for path in ("/static/js/link.js", "/static/up/outside.js", "/static/up/live/live.js"):
            self.assertEqual((await self.get(path)).status, 404, path)
        # what counts is where the address really ends: a link that leads back into the folder serves a file of it
        os.symlink(site / "static" / "js" / "app.js", site / "static" / "js" / "alias.js")
        for path in ("/static/js/alias.js", "/static/up/static/js/app.js"):
            self.assertEqual((await self.get(path)).status, 200, path)


class HelpersTest(unittest.TestCase):
    def test_etag_matches(self):
        self.assertFalse(etag_matches(None, '"a"'))
        self.assertFalse(etag_matches("", '"a"'))
        self.assertFalse(etag_matches('"b"', '"a"'))
        self.assertTrue(etag_matches('"a"', '"a"'))
        self.assertTrue(etag_matches('"b", W/"a"', '"a"'))
        self.assertTrue(etag_matches(" * ", '"a"'))

    def test_locate_rejects_odd_addresses(self):
        assets = Assets(support.WEB / "static", support.WEB / "live")
        for rel in ("", "/", "/etc/passwd", "js\\app.js", "js//app.js", "js/", "../server/run.py", "js/../../server/run.py",
                    "js/app.js\x00.png", ".", "..", "js", "v/000000000000/js/app.js"):
            self.assertIsNone(assets.locate(rel), repr(rel))
        self.assertEqual(assets.locate("js/app.js"), (support.WEB / "static" / "js" / "app.js").resolve())
        self.assertEqual(assets.locate("live/preview3d.js"), (support.WEB / "live" / "preview3d.js").resolve())


if __name__ == "__main__":
    unittest.main()
