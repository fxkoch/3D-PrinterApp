"""Kamera-Wächter (API.md 18.4): the image math on small made-up grey pictures (no Pillow), the stand-still and failure
rules of CamWatch on a fake clock, the plate check before a start, and the whole way on the fake U1 – a real Runtime
poll, the alerts path into a temporary spool folder, the pause through hub.command. No camera, no network, no netzpi."""
from __future__ import annotations

import asyncio
import json
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import support  # noqa: F401 – import path

from makerslice_web.alerts import Alerts, camcheck
from makerslice_web.alerts.camcheck import H, W, bed_top, changed, diff, edge, from_bytes, mean, measures, to_bytes
from makerslice_web.alerts.camwatch import (FAIL_SAMPLES, PLATE_TEXT, SAMPLE_EVERY, STILL_AFTER, CamWatch, PlateRefs,
                                            Shot, plate_warning)
from makerslice_web.alerts.detector import GROUPS, LEVELS
from makerslice_web.alerts.spool import Spool
from test_power_plans import PID, FakeDriver, Rig


def shot(rows) -> Shot:
    m = measures(rows)
    return Shot(rows, m["mean"], m["edge"], m["edgeBed"])


def picture(head: int = 0, light: int = 0, spaghetti: float = 0.0, part: bool = True, seed: int = 1) -> Shot:
    """A 96×72 chamber: smooth background, the part on the bed, the tool head (top third) at position `head`, and
    – for a failed print – random strands over a share of the bed region."""
    rnd = random.Random(seed)
    rows = []
    for y in range(H):
        row = []
        for x in range(W):
            v = 60 + x // 4 + y // 4
            if part and 40 <= x < 56 and 40 <= y < 60:
                v = 160
            if head * 8 <= x < head * 8 + 10 and 10 <= y < 20:
                v = 220
            if spaghetti and y >= H // 3 and rnd.random() < spaghetti:
                v = rnd.choice((20, 240))
            row.append(max(0, min(255, v + light)))
        rows.append(row)
    return shot(rows)


def printing(layer: int = 5) -> NS:
    return NS(state="printing", isIdle=False, currentLayer=layer, totalLayers=100, printDuration=1800.0,
              fileName="Platte 1/Halter.gcode", progress=0.3)


class MathTests(unittest.TestCase):
    def test_helpers_on_a_plain_grey_image(self):
        flat = [[10] * 4 for _ in range(3)]
        self.assertEqual((mean(flat), edge(flat)), (10.0, 0.0))
        stripes = [[0, 100, 0, 100] for _ in range(3)]
        self.assertEqual(edge(stripes), 100.0, "|dx| 100 everywhere, |dy| 0")
        self.assertEqual(bed_top(stripes), 1)
        brighter = [[v + 20 for v in r] for r in flat]
        self.assertEqual(diff(flat, brighter), 20.0)
        self.assertEqual(changed(flat, brighter), 1.0)
        self.assertEqual(changed(brighter, flat, offset=20.0), 0.0, "an exposure shift taken out")
        one = [r[:] for r in flat]
        one[2][3] = 200
        self.assertAlmostEqual(changed(flat, one), 1 / 12)
        self.assertEqual(changed(flat, one, top=2), 0.25, "the bed region only")
        rows = picture().rows
        self.assertEqual(from_bytes(to_bytes(rows)), rows)
        m = measures(rows)
        self.assertEqual(set(m), {"mean", "edge", "edgeBed"})
        self.assertGreater(picture(spaghetti=0.3).edge_bed, 5 * m["edgeBed"])

    def test_child_without_pillow_and_shot_json(self):
        s = picture(head=3)
        again = Shot.from_json(json.loads(json.dumps(s.to_json())))
        self.assertEqual((again.rows, again.mean, again.edge_bed), (s.rows, s.mean, s.edge_bed))
        self.assertIsNone(Shot.from_json({"px": "AAAA", "mean": 1, "edge": 1, "edgeBed": 1}), "wrong size")
        self.assertIsNone(Shot.from_json({"px": 5}))
        with mock.patch.dict("sys.modules", {"PIL": None}):
            self.assertEqual(camcheck.main(["x.jpg"]), 3)


class CamWatchTests(unittest.TestCase):
    def feed(self, cw: CamWatch, shots, t0: float = 1000.0, s=None, **kw) -> list[tuple[float, str, bool]]:
        out = []
        for i, sh in enumerate(shots):
            now = t0 + i * SAMPLE_EVERY
            out += [(now - t0, art, pause) for art, pause in cw.sample(sh, now, s or printing(), ("f", 1), **kw)]
        return out

    def test_still_stand_after_ten_minutes_once_and_motion_resets(self):
        cw = CamWatch(PID, "U1")
        moving = [picture(head=i % 10) for i in range(5)]
        self.assertEqual(self.feed(cw, moving), [])
        cw = CamWatch(PID, "U1")
        out = self.feed(cw, [picture(head=2) for _ in range(14)])
        self.assertEqual(out, [(STILL_AFTER, "camStill", False)], "10 min after the first still sample, once")
        a = cw.alert("camStill", printing())
        self.assertEqual((a.titel, a.group, a.stufe), ("U1: Kamerabild steht still", "watch", "warnung"))
        self.assertIn("Halter.gcode · 30 % · Schicht 5 von 100", a.text)
        # it moves again, then stands again: a new stand-still counts from the start
        out = self.feed(cw, [picture(head=5)] + [picture(head=6) for _ in range(12)], t0=1000.0 + 14 * SAMPLE_EVERY)
        self.assertEqual([x[1] for x in out], ["camStill"])

    def test_nothing_during_warm_up_pause_or_after_a_light_switch(self):
        cw = CamWatch(PID, "U1")
        self.assertEqual(self.feed(cw, [picture(head=2) for _ in range(14)], s=printing(layer=1)), [], "heating, levelling, layer 1")
        cw = CamWatch(PID, "U1")
        paused = NS(**{**vars(printing()), "state": "paused"})
        self.assertEqual(self.feed(cw, [picture(head=2) for _ in range(14)], s=paused), [])
        # the light goes on and off every 4 minutes: stand still never reaches 10 minutes, no failure either
        cw = CamWatch(PID, "U1")
        shots = [picture(head=2, light=0 if (i // 4) % 2 == 0 else 40) for i in range(20)]
        self.assertEqual(self.feed(cw, shots), [])

    def test_light_switched_on_is_no_failure(self):
        cw = CamWatch(PID, "U1")
        shots = [picture(head=i % 10) for i in range(5)] + [picture(head=i % 10, light=45) for i in range(5)]
        self.assertEqual(self.feed(cw, shots), [])

    def test_failure_needs_three_samples_in_a_row_and_pauses_once_per_print(self):
        cw = CamWatch(PID, "U1")
        normal = [picture(head=i % 10) for i in range(5)]
        strands = [picture(head=i % 10, spaghetti=0.3, seed=i) for i in range(6)]
        # two odd samples (a hand in front of the camera) and back to normal: nothing
        self.assertEqual(self.feed(cw, normal + strands[:2] + normal), [])
        out = self.feed(cw, strands[:FAIL_SAMPLES], t0=10_000.0)
        self.assertEqual(out, [(2 * SAMPLE_EVERY, "camFailure", True)], "on the third sample, confident → pause")
        self.assertEqual(self.feed(cw, strands[3:], t0=10_200.0), [], "the same failure: reported once")
        # back to normal, a second failure in the same print: alert again, but never a second pause
        out = self.feed(cw, normal + strands[:3], t0=20_000.0)
        self.assertEqual([x[1:] for x in out], [("camFailure", False)])
        a = cw.alert("camFailure", printing(), paused=True)
        self.assertEqual((a.titel, a.group, a.stufe), ("U1: Verdacht auf Fehldruck – pausiert", "failures", "alarm"))
        self.assertIn("Automatisch pausiert", a.text)
        self.assertIn("Der Druck läuft weiter.", cw.alert("camFailure", printing()).text)
        # the next print may pause again
        self.assertEqual(cw.sample(normal[0], 30_000.0, printing(), ("g", 2)), [])
        out = []
        for i, sh in enumerate(normal[1:] + strands[:3]):
            out += cw.sample(sh, 30_000.0 + (i + 1) * SAMPLE_EVERY, printing(), ("g", 2))
        self.assertEqual(out, [("camFailure", True)])

    def test_unsure_failure_or_switched_off_warns_without_pause(self):
        normal = [picture(head=i % 10) for i in range(5)]
        cw = CamWatch(PID, "U1")
        some = [picture(head=i % 10, spaghetti=0.15, seed=i) for i in range(3)]
        self.assertEqual([x[1:] for x in self.feed(cw, normal + some)], [("camFailure", False)], "changed < 25 %")
        cw = CamWatch(PID, "U1")
        strands = [picture(head=i % 10, spaghetti=0.3, seed=i) for i in range(3)]
        self.assertEqual([x[1:] for x in self.feed(cw, normal + strands, auto_pause=False)], [("camFailure", False)])
        self.assertEqual((GROUPS["camFailure"], LEVELS["camStill"]), ("failures", "warnung"))


class PlateTests(unittest.TestCase):
    def test_plate_decision(self):
        after = picture(head=0)
        self.assertEqual(plate_warning(picture(head=0), after), PLATE_TEXT, "nothing changed since the print ended")
        self.assertIsNone(plate_warning(picture(head=0, part=False), after), "the part was taken off")
        self.assertIsNone(plate_warning(picture(head=0, light=-40), after), "other light: no judgement")
        self.assertIsNone(plate_warning(None, after))
        self.assertIsNone(plate_warning(picture(head=0), None), "no picture after the last print")
        empty = picture(head=0, part=False)
        self.assertEqual(plate_warning(picture(head=0), after, empty), PLATE_TEXT, "the part was visible and still is")
        tiny = picture(head=0)
        tiny.rows[50][50] += 60                              # a part of one pixel: the camera cannot tell
        self.assertIsNone(plate_warning(picture(head=0), shot(tiny.rows), picture(head=0)))

    def test_refs_persist(self):
        with tempfile.TemporaryDirectory() as d:
            refs = PlateRefs(Path(d) / "camref.json")
            refs.put(PID, "after", picture(head=1))
            again = PlateRefs(Path(d) / "camref.json")
            self.assertEqual(again.get(PID, "after").rows, picture(head=1).rows)
            self.assertIsNone(again.get(PID, "empty"))
            again.drop(PID)
            self.assertIsNone(PlateRefs(Path(d) / "camref.json").get(PID, "after"))


# --- the whole way on the fake U1 ------------------------------------------------------------------------------------

class PausingDriver(FakeDriver):
    def __init__(self, st):
        super().__init__(st)
        self.pauses = 0
        self.lights: list[bool] = []

    async def pause(self):
        self.pauses += 1
        self.st.state = "paused"

    async def set_light(self, on):
        self.lights.append(on)
        self.st.lightOn = on


class CamRig(Rig):
    def __init__(self, d: str):
        super().__init__(d)
        self.driver = PausingDriver(self.st)
        self.rt.driver = self.driver
        self.spool_dir = Path(d) / "spool"
        self.spool_dir.mkdir()
        self.alerts = Alerts(Path(d), Path(d) / "alerts-work", Spool(self.spool_dir), self.hub,
                             NS(add=lambda *a, **k: self.log.append(a)))
        self.alerts.cam_off = False                          # the dev venv has no Pillow: the analysis is faked
        self.shots: list[Shot] = []
        self.captures = 0

        async def analyze(jpeg):
            return self.shots.pop(0) if jpeg and self.shots else None

        async def capture(pid, timeout=12.0):
            self.captures += 1
            return b"\xff\xd8camera"
        self.alerts._analyze = analyze
        self.hub.capture_picture = capture
        self.hub.observers.append(self.alerts.observe)

    async def tick(self, seconds: float = 0, **status) -> None:
        await super().tick(seconds, **status)
        while self.alerts.tasks:
            await asyncio.gather(*list(self.alerts.tasks))
        await self.settle()

    def spooled(self) -> list[dict]:
        return [json.loads(p.read_text()) for p in sorted(self.spool_dir.glob("*.json"))]


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = CamRig(self.tmp.name)
        self.clock = mock.patch("time.time", lambda: self.r.clock[0])
        self.clock.start()

    async def asyncTearDown(self):
        self.clock.stop()
        await self.r.alerts.close()
        self.tmp.cleanup()

    async def test_failed_print_pauses_once_with_picture_and_plate_check_after_the_print(self):
        r = self.r
        await r.tick()                                                         # idle: no samples
        self.assertEqual(r.captures, 0)
        normal = [picture(head=i % 10) for i in range(5)]
        strands = [picture(head=i % 10, spaghetti=0.3, seed=i) for i in range(3)]
        r.shots = normal + strands
        await r.tick(30, state="printing", fileName="Halter.gcode", progress=0.2, currentLayer=5, totalLayers=100,
                     printDuration=1200.0)
        for _ in range(len(normal) + len(strands) - 1):
            await r.tick(30)                                                    # polls every 30 s, samples every 60 s
            await r.tick(30)
        self.assertEqual(r.driver.pauses, 1)
        self.assertIn("Automatisch pausiert: Kamera-Verdacht auf Fehldruck", r.messages())
        spooled = r.spooled()
        self.assertEqual([(m["art"], m["stufe"]) for m in spooled], [("camFailure", "alarm")], "no „unexpected pause“")
        self.assertTrue(spooled[0]["titel"].endswith("– pausiert"))
        self.assertTrue(spooled[0].get("bild"), "with the very picture")
        captures = r.captures
        await r.tick(120)
        self.assertEqual(r.captures, captures, "paused: no samples")
        # resumed by hand, the print completes: the picture of the plate 15 s after the end
        await r.tick(30, state="printing")
        r.shots = [picture(head=0) for _ in range(3)]
        await r.tick(30, state="complete", progress=1.0)
        await r.tick(30, state="standby")
        self.assertIsNotNone(r.alerts.plate_refs.get(PID, "after"))
        r.shots = [picture(head=0)]
        self.assertEqual(await r.alerts.plate_check(PID), {"warnings": [PLATE_TEXT]})
        r.shots = [picture(head=0, part=False)]
        self.assertEqual(await r.alerts.plate_check(PID), {"warnings": []})
        # that last picture showed the empty plate: the print started now and completed makes it the "empty" reference
        await r.tick(30, state="printing", progress=0.0, currentLayer=0)
        await r.tick(30, state="complete", progress=1.0)
        self.assertIsNotNone(r.alerts.plate_refs.get(PID, "empty"))

    async def test_dark_chamber_switches_the_light_on_for_the_print_and_off_after(self):
        r = self.r
        dark = shot([[8 + (x + y) % 3 for x in range(W)] for y in range(H)])    # mean ≈ 9 like the Kobra S1 unlit
        r.shots = [dark, picture(head=1)] + [picture(head=i % 10) for i in range(2, 5)]
        with mock.patch("makerslice_web.alerts.camwatch.LIGHT_SETTLE", 0):
            await r.tick(30, state="printing", fileName="Halter.gcode", progress=0.2, currentLayer=5, totalLayers=100,
                         printDuration=1200.0)
            await r.tick(30)
            self.assertEqual(r.driver.lights, [True], "dark: light on, a new picture")
            self.assertIn("Kamerabild zu dunkel – Licht eingeschaltet", [a[1] for a in r.log if len(a) > 1])
            r.shots = [dark, dark]
            await r.tick(60)
            await r.tick(60)
            self.assertEqual(r.driver.lights, [True], "once a print: a light that does not help is left alone")
            r.shots = [picture(head=0)]
            await r.tick(30, state="complete", progress=1.0)
            await r.tick(30, state="standby")
        self.assertEqual(r.driver.lights, [True, False], "after the picture following the print: off again")
        self.assertIsNotNone(r.alerts.plate_refs.get(PID, "after"))

    async def test_switched_off_auto_pause_and_settings(self):
        r = self.r
        r.alerts.update({"camAutoPause": False})
        self.assertEqual(r.alerts.settings_json()["camAutoPause"], False)
        again = Alerts(Path(self.tmp.name), Path(self.tmp.name) / "w", Spool(r.spool_dir), r.hub, NS(add=lambda *a, **k: None))
        self.assertFalse(again.cam_pause)
        r.shots = [picture(head=i % 10) for i in range(5)] + [picture(head=i % 10, spaghetti=0.3, seed=i) for i in range(3)]
        await r.tick(30, state="printing", fileName="Halter.gcode", progress=0.2, currentLayer=5, totalLayers=100)
        for _ in range(7):
            await r.tick(60)
        self.assertEqual(r.driver.pauses, 0)
        self.assertEqual([m["art"] for m in r.spooled()], ["camFailure"])
        with self.assertRaises(Exception):
            r.alerts.update({"camAutoPause": "ja"})


if __name__ == "__main__":
    unittest.main()
