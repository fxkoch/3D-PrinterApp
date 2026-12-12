"""Focused tests for the riskiest parts of 0.2 (API.md 20): alert detector and netzpi spool format, the public viewer's
isolation and limits, the G-code preview parser (arcs, time, memory), library names and size cap, image-proxy hosts.
No network, no simulators; the big-G-code test runs only when the sample file exists."""
from __future__ import annotations

import asyncio
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import support  # noqa: F401 – import path

from aiohttp.test_utils import TestClient, TestServer

from makerslice_web.alerts import detector, spool
from makerslice_web.discover.images import rewrite
from makerslice_web.library.store import Library, safe_file_name
from makerslice_web.errors import ApiError
from makerslice_web.outbound import Outbound, is_public
from makerslice_web.preview import parser
from makerslice_web.share import viewer
from makerslice_web.share.limits import client_ip

SAMPLE_GCODE = Path(os.environ.get("MAKERSLICE_SAMPLE_GCODE", "/private/tmp/claude-501/-Users-Felix/"
                                   "1013002d-a58a-45c3-a817-a7f7aa554e15/scratchpad/slice-k4/k4/plate_1.gcode"))


def st(state="printing", progress=0.4, layer=10, **kw):
    base = dict(state=state, isIdle=False, progress=progress, currentLayer=layer, totalLayers=200,
                fileName="jobs/Halter.gcode", stateMessage="", klippyState="ready", klippyMessage=None,
                reportedRemainingSeconds=3600, printDuration=3900.0, ace=None, activeTool=0,
                tools=[SimpleNamespace(temperature=215.0, target=215.0)],
                bed=SimpleNamespace(temperature=60.0, target=60.0))
    base.update(kw)
    return SimpleNamespace(**base)


class DetectorTests(unittest.TestCase):
    def test_first_status_is_only_the_starting_point(self):
        w = detector.PrinterWatch("p1", "U1")
        self.assertEqual(w.status(st("error", stateMessage="boom"), 0), [])

    def test_transitions(self):
        cases = [
            (st("cancelled"), "cancelled", "alarm", "U1: Druck abgebrochen"),
            (st("error", stateMessage="Heater extruder not heating"), "error", "alarm", "U1: Druckfehler"),
            (st("error", stateMessage="Filament runout detected"), "filament", "warnung", "U1: Filamentproblem"),
            (st("complete", progress=1.0), "finished", "info", "U1: Druck fertig"),
            (st("paused"), "paused", "warnung", "U1: Druck pausiert"),
            (st("error", klippyState="shutdown", klippyMessage="Emergency stop (M112)"), "emergencyStop", "alarm",
             "U1: Not-Aus"),
        ]
        for after, art, stufe, titel in cases:
            with self.subTest(art=art):
                w = detector.PrinterWatch("p1", "U1")
                w.status(st(), 0)
                alerts = w.status(after, 10)
                self.assertEqual([a.art for a in alerts], [art])
                a = alerts[0]
                self.assertEqual((a.stufe, a.titel), (stufe, titel))
                pct = "100 %" if art == "finished" else "40 %"
                self.assertIn(f"Halter.gcode · {pct} · Schicht 10 von 200", a.text)
                self.assertNotIn("jobs/", a.text)

    def test_first_layer_picture(self):
        w = detector.PrinterWatch("p1", "U1")
        w.status(st(currentLayer=1), 0)
        self.assertEqual(w.status(st(currentLayer=1), 30), [])
        alerts = w.status(st(currentLayer=2), 60)
        self.assertEqual([(a.art, a.stufe, a.titel) for a in alerts], [("firstLayer", "info", "U1: Erste Schicht fertig")])
        self.assertEqual(w.status(st(currentLayer=3), 90), [], "once")

    def test_own_pause_is_quiet(self):
        w = detector.PrinterWatch("p1", "U1")
        w.status(st(), 0)
        self.assertEqual(w.status(st("paused"), 100, last_command=("pause", 90)), [])

    def test_stall_after_15_minutes_once(self):
        w = detector.PrinterWatch("p1", "U1")
        w.status(st(), 0)
        self.assertEqual(w.status(st(), 60), [])
        self.assertEqual(w.status(st(), 60 + 14 * 60), [])
        self.assertEqual([a.art for a in w.status(st(), 60 + 15 * 60 + 1)], ["stall"])
        self.assertEqual(w.status(st(), 60 + 20 * 60), [])
        self.assertEqual(w.status(st(progress=0.41), 60 + 21 * 60), [])  # progress again: rearmed, no alert

    def test_temperature_needs_band_first_and_180_s(self):
        w = detector.PrinterWatch("p1", "U1")
        heating = dict(tools=[SimpleNamespace(temperature=120.0, target=215.0)])
        w.status(st(**heating), 0)
        for t in range(0, 600, 30):  # heating up never counts
            self.assertEqual(w.status(st(progress=t / 1000, **heating), t), [])
        w.status(st(progress=0.7), 600)  # in the band once
        cold = dict(tools=[SimpleNamespace(temperature=198.0, target=215.0)])
        got = []
        for t in range(630, 1000, 30):
            got += w.status(st(progress=t / 10000, **cold), t)
        self.assertEqual([a.art for a in got], ["temperature"])
        self.assertIn("Düse: 198 °C statt 215 °C", got[0].text)

    def test_debounce_per_kind(self):
        w = detector.PrinterWatch("p1", "U1")
        self.assertTrue(w.debounced("cancelled", 0))
        self.assertFalse(w.debounced("cancelled", 599))
        self.assertTrue(w.debounced("error", 1))
        self.assertTrue(w.debounced("cancelled", 601))

    def test_offline_only_while_printing(self):
        w = detector.PrinterWatch("p1", "U1")
        w.status(st("standby"), 0)
        self.assertEqual(w.failed(0, 500), [])
        w.status(st(), 1)
        self.assertEqual(w.failed(10, 100), [])
        self.assertEqual([a.art for a in w.failed(10, 200)], ["offline"])
        self.assertEqual(w.failed(10, 300), [])


class SpoolTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="spool", dir=support.TMP.parent if support.TMP.parent.exists() else None))
        self.spool = spool.Spool(self.dir)

    def test_message_and_picture(self):
        jpeg = b"\xff\xd8\xff\xe0" + b"x" * 1000
        name = self.spool.deliver(stufe="alarm", art="error", drucker="Snapmaker U1\x07", titel="U1: Druckfehler\nzwei",
                                  text="Zeile 1\nZeile\x1b 2", picture=jpeg, now=1764500000)
        self.assertRegex(name, r"^makerslice-1764500000-[0-9a-f]{8}$")
        self.assertEqual(sorted(os.listdir(self.dir)), [f"{name}.jpg", f"{name}.json"])  # no .tmp left
        msg = json.loads((self.dir / f"{name}.json").read_text("utf-8"))
        self.assertEqual(msg, {"v": 1, "quelle": "makerslice", "stufe": "alarm", "art": "error",
                               "titel": "U1: Druckfehler zwei", "text": "Zeile 1\nZeile 2", "zeit": 1764500000,
                               "drucker": "Snapmaker U1", "bild": f"{name}.jpg"})
        self.assertEqual((self.dir / f"{name}.jpg").read_bytes(), jpeg)

    def test_limits_and_rejects(self):
        name = self.spool.deliver(stufe="info", art="test", drucker="D" * 100, titel="T" * 300, text="ä" * 20000,
                                  picture=b"\x89PNG not a jpeg")
        data = (self.dir / f"{name}.json").read_bytes()
        msg = json.loads(data)
        self.assertLessEqual(len(data), 16 * 1024)
        self.assertEqual((len(msg["titel"]), len(msg["drucker"])), (120, 60))
        self.assertLessEqual(len(msg["text"]), 1500)
        self.assertNotIn("bild", msg)
        self.assertEqual(len(os.listdir(self.dir)), 1)
        for bad in (dict(stufe="kritisch", titel="x"), dict(stufe="info", titel=" \x00 ")):
            with self.assertRaises(spool.InvalidMessage):
                spool.build_message(art="x", drucker=None, text="", zeit=0, bild=None, name="makerslice-1-aa", **bad)
        with self.assertRaises(spool.InvalidMessage):
            spool.build_message(stufe="info", art="x", drucker=None, titel="t", text="", zeit=0,
                                bild="other.jpg", name="makerslice-1-aa")


class FakeSource:
    def __init__(self, token):
        self.token = token
        self.revoked = False

    def share(self, token):
        return {"id": "s1", "title": "<Halter>"} if token == self.token and not self.revoked else None

    def status(self, share, viewers):
        return {"title": share["title"], "viewers": viewers}

    def picture(self, share):
        return b"\xff\xd8\xff\xe0jpeg"

    def preview_file(self, share):
        return None


class ViewerTests(unittest.IsolatedAsyncioTestCase):
    TOKEN = "Abcdefghijklmnopqrstuvwxyz012_-9"
    HOST = "netzpi.taild99820.ts.net:8443"

    async def asyncSetUp(self):
        self.source = FakeSource(self.TOKEN)
        app = viewer.create_viewer(self.source, support.WEB / "live", frozenset({self.HOST, "netzpi.taild99820.ts.net"}))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def get(self, path, ip="203.0.113.5", host=None, method="GET"):
        r = await self.client.request(method, path, headers={"Host": host or self.HOST, "X-Forwarded-For": ip,
                                                             "Tailscale-Funnel-Request": "?1"},
                                      allow_redirects=False)
        return r.status, await r.read(), r.headers

    def assert_private_headers(self, h):
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        self.assertEqual(h["Cache-Control"], "no-store")
        self.assertIn("noindex", h["X-Robots-Tag"])
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])

    async def test_bare_404_everywhere_else(self):
        t = self.TOKEN
        for path in ("/", "/api/printers", "/api/session", "/static/js/app.js", "/healthz", f"/live/{t}",
                     f"/live/{'x' * 32}/", f"/live/{t}/../../api/session", f"/live/{t}/%2e%2e/x", f"/live/{t}/vendor/",
                     f"/live/{t}/index.html", f"/live/{t}/status.json/x", f"/live/{t[:-1]}/"):
            with self.subTest(path=path):
                status, body, h = await self.get(path)
                self.assertEqual((status, body), (404, b""))
                self.assert_private_headers(h)
        for host, method in (("evil.example.com", "GET"), (None, "POST"), (None, "DELETE")):
            status, body, _ = await self.get(f"/live/{t}/", host=host, method=method)
            self.assertEqual((status, body), (404, b""))
        self.source.revoked = True
        status, body, _ = await self.get(f"/live/{t}/")
        self.assertEqual((status, body), (404, b""))

    async def test_page_files_and_title_escaped(self):
        status, body, h = await self.get(f"/live/{self.TOKEN}/")
        self.assertEqual(status, 200)
        self.assert_private_headers(h)
        self.assertIn(b"&lt;Halter&gt;", body)
        self.assertNotIn(b"<Halter>", body)
        for name in ("live.js", "live.css", "preview3d.js", "three.module.min.js"):
            status, body, h = await self.get(f"/live/{self.TOKEN}/{name}")
            self.assertEqual(status, 200, name)
            self.assertGreater(len(body), 1000, name)
        status, body, _ = await self.get(f"/live/{self.TOKEN}/preview.bin")
        self.assertEqual(status, 204)

    async def test_three_viewers_at_most(self):
        codes = []
        for i in range(5):
            status, _, _ = await self.get(f"/live/{self.TOKEN}/status.json", ip=f"198.51.100.{i}")
            codes.append(status)
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        status, body, _ = await self.get(f"/live/{self.TOKEN}/status.json", ip="198.51.100.1")  # a watcher stays in
        self.assertEqual(json.loads(body)["viewers"], 3)

    async def test_per_ip_limit_uses_last_forwarded_address(self):
        codes = [(await self.get(f"/live/{'y' * 32}/", ip="192.0.2.9"))[0] for _ in range(40)]
        self.assertEqual(codes[:30], [404] * 30)
        self.assertIn(429, codes[30:])
        status, _, _ = await self.get("/", ip="10.1.2.3, 192.0.2.9")  # prepended by the client: no way around
        self.assertEqual(status, 429)
        status, _, _ = await self.get("/", ip="192.0.2.10")  # another address is not affected
        self.assertEqual(status, 404)

    def test_client_ip(self):
        self.assertEqual(client_ip({"X-Forwarded-For": "1.2.3.4, 203.0.113.9"}, "127.0.0.1"), "203.0.113.9")
        self.assertEqual(client_ip({}, "127.0.0.1"), "127.0.0.1")
        self.assertEqual(client_ip({"X-Forwarded-For": "garbage"}, "127.0.0.1"), "127.0.0.1")


class PreviewParserTests(unittest.TestCase):
    def test_arc_points_stay_on_the_circle(self):
        for cw in (True, False):
            pts = parser.arc_points(10, 0, 0, 10, -10, 0, clockwise=cw)  # centre (0,0), r 10
            self.assertEqual(pts[-1], (0, 10))
            for x, y in pts:
                self.assertAlmostEqual(math.hypot(x, y), 10, places=6)
            sweep = 3 * math.pi / 2 if cw else math.pi / 2  # clockwise from (10,0) to (0,10) is the long way
            self.assertGreaterEqual(len(pts), 2)
            self.assertLess(abs(len(pts) - len(parser.arc_points(10, 0, 0, 10, -10, 0, cw))), 1)
            if not cw:
                self.assertTrue(all(x >= -1e-9 and y >= -1e-9 for x, y in pts), "ccw quarter stays in quadrant 1")
            else:
                self.assertTrue(any(x < -1 for x, _ in pts), f"cw arc sweeps {sweep:.2f} rad through the left side")
        full = parser.arc_points(5, 0, 5, 0, -5, 0, clockwise=False)  # start == end: full circle
        self.assertGreater(len(full), 8)

    def test_small_file_with_arcs(self):
        gcode = "\n".join([
            "; printer_model = Snapmaker U1", ";LAYER_CHANGE", ";Z:0.2", "G1 Z0.2", "G90", "M83",
            ";TYPE:Outer wall", "G1 X10 Y0 F3000", "G1 X20 Y0 E1", "G2 X20 Y20 I0 J10 E2", "G3 X10 Y10 R7 E1",
            "G1 X10 Y0 E1", ";LAYER_CHANGE", ";Z:0.4", "G1 Z0.4", ";TYPE:Outer wall", "G1 X20 Y0 E1",
            "G2 X20 Y20 I0 J10 E2", "; estimated printing time (normal mode) = 1h 2m 3s", ""])
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d, "a.gcode"), Path(d, "a.bin")
            src.write_text(gcode)
            summary = parser.build(str(src), str(out), "snapmakerU1")
            self.assertEqual(summary["layers"], 2)
            self.assertGreater(summary["segments"], 10)  # the arcs became several chords
            self.assertEqual(out.read_bytes()[:4], b"MSPV")

    @unittest.skipUnless(SAMPLE_GCODE.exists(), "sample G-code missing")
    def test_big_gcode_time_and_memory(self):
        code = ("import json, resource, sys, time\n"
                "from makerslice_web.preview import parser\n"
                "t = time.monotonic()\n"
                "s = parser.build(sys.argv[1], sys.argv[2], 'snapmakerU1')\n"
                "rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
                "rss = rss / 1048576 if sys.platform == 'darwin' else rss / 1024\n"
                "print(json.dumps({'s': s, 'sec': time.monotonic() - t, 'rss': rss}))\n")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "p.bin")
            r = subprocess.run([sys.executable, "-B", "-c", code, str(SAMPLE_GCODE), str(out)], capture_output=True,
                               text=True, cwd=support.WEB / "server", timeout=300, check=True)
            got = json.loads(r.stdout)
        print(f"\n  preview of {SAMPLE_GCODE.name}: {got['s']} in {got['sec']:.1f} s, max RSS {got['rss']:.0f} MB")
        self.assertEqual(got["s"]["layers"], 200)
        self.assertGreater(got["s"]["segments"], 1000)
        self.assertLessEqual(got["s"]["segments"], parser.MAX_SEGMENTS)
        self.assertLess(got["rss"], 90, "parser child must stay small (Pi 3)")
        self.assertLess(got["sec"], 60)


class LibraryTests(unittest.IsolatedAsyncioTestCase):
    def test_safe_file_name(self):
        for raw, want in (("../../etc/passwd.stl", "passwd.stl"), ("..\\..\\boot.ini.GCODE", "boot.ini.gcode"),
                          ("/abs/x.3mf", "x.3mf"), ("...", "Datei"), ("a/../../b.obj", "b.obj"),
                          ("Ständer (v2).stl", "Ständer (v2).stl"), ("x;rm -rf $HOME.stl", "x_rm -rf _HOME.stl")):
            with self.subTest(raw=raw):
                got = safe_file_name(raw)
                self.assertEqual(got, want)
                self.assertNotIn("/", got)
                self.assertNotIn("\\", got)

    async def test_size_cap_evicts_oldest_and_refuses_too_big(self):
        with tempfile.TemporaryDirectory() as d:
            log = SimpleNamespace(add=lambda *a, **k: None)
            lib = Library(Path(d), max_bytes=2500, max_file_bytes=2000, eventlog=log, broadcast=lambda *a: None)
            lib.load()
            ids = []
            for n in range(3):
                tmp = lib.incoming()
                tmp.write_bytes(b"G28\n" + b"G1 X1 Y1 E0.1\n" * 70)  # ~1 KB
                it = await lib.add_file(tmp, name=f"m{n}", file_name=f"../m{n}.gcode", source="upload")
                ids.append(it["id"])
                self.assertEqual(it["fileName"], f"m{n}.gcode")
                self.assertTrue(lib.path_of(it).resolve().is_relative_to(Path(d).resolve()))
            self.assertLessEqual(lib.used_bytes(), 2500)
            self.assertNotIn(ids[0], lib.items)  # oldest made room
            tmp = lib.incoming()
            tmp.write_bytes(b"G28\n" * 600)  # 2400 B > max_file_bytes
            with self.assertRaises(ApiError):
                await lib.add_file(tmp, name="big", file_name="big.gcode", source="upload")
            self.assertFalse(tmp.exists())
            with lib.using(ids[1], "Senden"), lib.using(ids[2], "Senden"):
                with self.assertRaises(ApiError) as cm:
                    lib.make_room(1500)
                self.assertEqual(cm.exception.code, "library_full")


class ImageProxyTests(unittest.TestCase):
    def test_only_portal_image_hosts(self):
        ok = rewrite("https://media.printables.com/media/prints/1/images/2_x/a.png", 400)
        self.assertTrue(ok.startswith("https://media.printables.com/"))
        self.assertTrue(rewrite("https://makerworld.bblmw.com/makerworld/model/x/a.jpg", 200).endswith("w_200"))
        for bad in ("http://media.printables.com/a.png", "https://media.printables.com.evil.com/a.png",
                    "https://user@media.printables.com/a.png", "https://media.printables.com:8443/a.png",
                    "https://127.0.0.1/a.png", "https://evil.example/a.png", "file:///etc/passwd",
                    "https://169.254.169.254/latest/meta-data", "//media.printables.com/a.png", "", None, 42):
            with self.subTest(bad=bad):
                self.assertIsNone(rewrite(bad, 200))

    def test_outbound_never_allows_literal_addresses(self):
        ob = Outbound({})
        for url in ("https://127.0.0.1/x", "https://[::1]/x", "https://10.0.0.1/x", "http://example.com/x",
                    "https://u:p@example.com/x"):
            self.assertFalse(ob.allowed(url, "signed"), url)
        # Names (also odd ones like a decimal "3232235777") go through the resolver, which drops non-public answers.
        for ip in ("127.0.0.1", "192.168.1.1", "100.100.1.1", "169.254.169.254", "::1", "::ffff:10.0.0.1", "fe80::1"):
            self.assertFalse(is_public(ip, set()), ip)
        self.assertTrue(is_public("1.1.1.1", set()))
        self.assertFalse(ob.allowed("https://evil.example/x", "image"))
        self.assertTrue(ob.allowed("https://media.printables.com/x.png", "image"))
        asyncio.run(ob.close())


if __name__ == "__main__":
    unittest.main()
