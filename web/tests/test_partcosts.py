"""Kosten je Teileart (API.md 25.6): what the slicing machine writes to the end of a G-code (tools/cloudslice/
gcode_parts.py), how the hub reads it and shares a print's real cost out over the kinds of pieces (partcosts.py), the
line in the report, and the whole way through a print end. No printer, no network."""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import support  # noqa: F401 – import path

sys.path.insert(0, str(support.REPO / "tools" / "cloudslice"))
import gcode_parts  # noqa: E402

from makerslice_web import partcosts  # noqa: E402
from makerslice_web.printreport import build  # noqa: E402
from test_print_report import COST, FILE, ReportRig, SPLIT, at  # noqa: E402
from test_power_plans import PID  # noqa: E402

AREA = math.pi * (1.75 / 2) ** 2          # mm² of filament

PLATE = """M83
G1 X0 Y0 F6000
T0
EXCLUDE_OBJECT_START NAME=Gyro_1_id_0_copy_0
G1 X10 Y0 F6000
G1 X110 Y0 E500 F1200
G1 E-0.8 F1800
;WIPE_START
G1 X110 Y50 F6000
G1 E0.8 F1800
G1 X10 Y50 E500 F1200
EXCLUDE_OBJECT_END NAME=Gyro_1_id_0_copy_0
T3
EXCLUDE_OBJECT_START NAME=Gyro_1_id_0_copy_0
G1 X20 Y60 F6000
G1 X40 Y60 E200 F1200
EXCLUDE_OBJECT_END NAME=Gyro_1_id_0_copy_0
G1 X200 Y200 F6000
G4 P2000
T0
G1 X210 Y200 E100 F600 ; prime tower
; filament_density = 1.27,1.27,1.27,1.24
; filament_diameter = 1.75,1.75,1.75,1.75
"""


def write(d: str, text: str, name: str = "plate.gcode") -> Path:
    p = Path(d) / name
    p.write_text(text)
    return p


class ScanTests(unittest.TestCase):
    def test_filament_per_head_net_of_retractions_time_and_box(self):
        with tempfile.TemporaryDirectory() as d:
            st = gcode_parts.scan(str(write(d, PLATE)))
        self.assertEqual([o["n"] for o in st["objects"]], ["Gyro_1_id_0_copy_0"], "one object, entered twice")
        gyro = st["objects"][0]
        self.assertEqual({k: round(v, 6) for k, v in gyro["mm"].items()}, {0: 1000.0, 3: 200.0}, "retraction and return cancel")
        self.assertEqual(gyro["b"], [10.0, 0.0, 110.0, 60.0])
        # travel 10 mm, 100 mm at 20 mm/s, 0.8 mm at 30 mm/s twice, travel 50 mm, 100 mm, then travel to (20, 60) and 20 mm
        want = 10 / 100 + 100 / 20 + 0.8 / 30 + 50 / 100 + 0.8 / 30 + 100 / 20 + math.dist((10, 50), (20, 60)) / 100 + 20 / 20
        self.assertAlmostEqual(gyro["s"], want, places=6)
        other = st["other"]
        self.assertEqual({k: round(v, 6) for k, v in other["mm"].items()}, {0: 100.0})
        self.assertAlmostEqual(other["s"], math.dist((40, 60), (200, 200)) / 100 + 2.0 + 10 / 10, places=6)
        self.assertEqual((st["density"], st["diameter"]), ([1.27, 1.27, 1.27, 1.24], [1.75] * 4))
        self.assertEqual(gcode_parts.grams(gyro["mm"], st["density"], st["diameter"]),
                         [round(1000 * AREA * 1.27 / 1000, 2), 0.0, 0.0, round(200 * AREA * 1.24 / 1000, 2)])

    def test_absolute_extrusion(self):
        text = ("M82\nG92 E0\nEXCLUDE_OBJECT_START NAME=A\nG1 X10 E1 F600\nG1 X20 E2.5\nG92 E0\nG1 X30 E0.5\n"
                "EXCLUDE_OBJECT_END NAME=A\n")
        with tempfile.TemporaryDirectory() as d:
            st = gcode_parts.scan(str(write(d, text)))
        self.assertAlmostEqual(st["objects"][0]["mm"][0], 3.0)
        self.assertEqual(gcode_parts.grams({0: 3.0}, [], []), [round(3 * AREA * 1.24 / 1000, 2)], "no settings: PLA-like")

    def test_appended_once_and_read_back_by_the_hub(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, PLATE.rstrip("\n"))                     # no newline at the end: the lines still start on their own
            self.assertFalse(gcode_parts.has(str(p)))
            self.assertEqual(gcode_parts.add(str(p)), 1)
            body = p.read_text()
            self.assertTrue(body.startswith(PLATE.rstrip("\n") + "\n; MakerSlice parts 1: objects=1 other_s="))
            self.assertTrue(body.endswith("\n"))
            self.assertEqual(gcode_parts.add(str(p)), 0, "a second run adds nothing")
            self.assertEqual(p.read_text(), body)
            stats = partcosts.read(p)
        self.assertEqual(len(stats["objects"]), 1)
        o = stats["objects"][0]
        self.assertEqual((o["name"], o["grams"], o["box"]), ("Gyro_1_id_0_copy_0", [3.05, 0.0, 0.0, 0.6], (10.0, 0.0, 110.0, 60.0)))
        self.assertEqual(stats["other"]["grams"], [0.31, 0.0, 0.0, 0.0])
        self.assertAlmostEqual(stats["other"]["seconds"], 5.1, places=1)        # way to the tower, 2 s pause, 10 mm at 10 mm/s

    def test_written_in_front_of_the_slicers_settings_block(self):
        """The estimate and the settings stay at the very end, where the printer and the hub read them."""
        end = ("; EXECUTABLE_BLOCK_END\n\n; CONFIG_BLOCK_START\n; printer_model = Snapmaker U1\n" + "; key = value\n" * 2000
               + "; CONFIG_BLOCK_END\n\n; filament used [g] = 3.05, 0.00, 0.00, 0.60\n; estimated printing time (normal mode) = 1h 2m 3s\n")
        with tempfile.TemporaryDirectory() as d:
            p = write(d, PLATE + end)
            self.assertEqual(gcode_parts.add(str(p)), 1)
            body = p.read_text()
            self.assertTrue(body.endswith(end[end.index("; CONFIG_BLOCK_START"):]), "the block and what follows it are untouched")
            head, _, rest = body.partition("; MakerSlice parts 1:")
            self.assertEqual(head, PLATE + "; EXECUTABLE_BLOCK_END\n\n")
            self.assertIn('"n":"Gyro_1_id_0_copy_0"', rest.split("; CONFIG_BLOCK_START")[0])
            self.assertEqual(len(body), len(PLATE + end) + len(rest.split("; CONFIG_BLOCK_START")[0]) + len("; MakerSlice parts 1:"))
            self.assertEqual(gcode_parts.add(str(p)), 0)
            self.assertEqual(partcosts.read(p)["objects"][0]["grams"], [3.05, 0.0, 0.0, 0.6])

    def test_a_plate_without_objects_gets_no_lines(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, "G1 X10 E1 F600\nG1 X20 E1\n")
            self.assertEqual(gcode_parts.add(str(p)), 0)
            self.assertEqual(p.read_text(), "G1 X10 E1 F600\nG1 X20 E1\n")
            self.assertIsNone(partcosts.read(p))


class ReadTests(unittest.TestCase):
    HEAD = "; MakerSlice parts 1: objects=2 other_s=10.0 other_g=1,0\n"
    A = '; MakerSlice part: {"n":"A_id_0_copy_0","s":100.0,"g":[5.0,0.0],"b":[0,0,10,10]}\n'
    B = '; MakerSlice part: {"n":"B_id_1_copy_0","s":50.5,"g":[1.0,2.0]}\n'

    def read(self, text: str):
        with tempfile.TemporaryDirectory() as d:
            return partcosts.read(write(d, "G1 X1 E1\n" + text))

    def test_reads_only_what_fits_together(self):
        ok = self.read(self.HEAD + self.A + self.B)
        self.assertEqual([(o["name"], o["seconds"], o["grams"], o["box"]) for o in ok["objects"]],
                         [("A_id_0_copy_0", 100.0, [5.0, 0.0], (0.0, 0.0, 10.0, 10.0)), ("B_id_1_copy_0", 50.5, [1.0, 2.0], None)])
        self.assertEqual(ok["other"], {"seconds": 10.0, "grams": [1.0, 0.0]})
        for bad in (self.HEAD + self.A,                                              # one row missing
                    self.HEAD.replace("parts 1:", "parts 2:") + self.A + self.B,     # a version this hub does not know
                    self.HEAD + self.A + '; MakerSlice part: {"n":"B","s":"lang","g":[1]}\n',
                    self.HEAD + self.A + "; MakerSlice part: {kaputt\n",
                    self.A + self.B, ""):
            self.assertIsNone(self.read(bad), bad[:60])
        self.assertIsNone(partcosts.read(Path("/nicht/da.gcode")))

    def test_the_last_block_counts_and_lines_after_it_do_not_disturb(self):
        old = "; MakerSlice parts 1: objects=1 other_s=1.0 other_g=9\n" + '; MakerSlice part: {"n":"Alt","s":1.0,"g":[9.0]}\n'
        got = self.read(old + "G1 X2 E1\n" + self.HEAD + self.A + self.B + "; etwas danach\n")
        self.assertEqual([o["name"] for o in got["objects"]], ["A_id_0_copy_0", "B_id_1_copy_0"])


def obj(name, seconds, grams, box=None):
    return {"name": name, "seconds": seconds, "grams": grams, "box": box}


class KindsTests(unittest.TestCase):
    def test_names(self):
        for raw, want in (("Kugel-Gyro_Linse_3_id_9_copy_0", "Kugel-Gyro Linse"), ("ITM_Ligand_19_id_18_copy_0", "ITM Ligand"),
                          ("T07_id_6_copy_0", "T07"), ("Halter_id_0_copy_2", "Halter"), ("Teil_2_3_id_1_copy_0", "Teil"),
                          ("42_id_0_copy_0", "42"), ("Würfel", "Würfel")):
            self.assertEqual(partcosts.kind_name(raw), want, raw)

    def test_copies_numbered_objects_inlays_and_helpers(self):
        stats = {"other": {"seconds": 60.0, "grams": [1.0, 0.0, 0.0, 0.5]}, "objects": [
            obj("Gyro_1_id_0_copy_0", 1000.0, [15.0, 0, 0, 4.0], (0, 0, 60, 60)),
            obj("Gyro_2_id_1_copy_0", 1100.0, [15.0, 0, 0, 4.0], (70, 0, 130, 60)),
            obj("Anhaenger_id_2_copy_0", 300.0, [6.0], (0, 100, 40, 130)),
            obj("Schrift_id_3_copy_0", 50.0, [0, 0, 0, 1.5], (5, 105, 35, 125)),      # lies on the pendant: part of it
            obj("Anhaenger_id_2_copy_1", 300.0, [6.0], (50, 100, 90, 130)),           # a copy without lettering
            obj("Windschutz_vorn_id_4_copy_0", 80.0, [2.0], (-3, 97, 93, 133)),       # around the pendants: no piece
            obj("Leer_id_5_copy_0", 0.0, [0.0], None),
        ]}
        found, over = partcosts.kinds(stats)
        self.assertEqual([(k["name"], k["count"], k["seconds"], k["grams"]) for k in found],
                         [("Gyro", 2, 2100.0, [30.0, 0, 0, 8.0]), ("Anhaenger", 2, 650.0, [12.0, 0.0, 0.0, 1.5])])
        self.assertEqual(over, {"seconds": 140.0, "grams": [3.0, 0.0, 0.0, 0.5]})

    def test_an_inlay_on_an_inlay_ends_on_the_body(self):
        stats = {"other": {"seconds": 0.0, "grams": []}, "objects": [
            obj("Koerper_id_0_copy_0", 100.0, [10.0], (0, 0, 50, 50)),
            obj("Feld_id_1_copy_0", 10.0, [0, 1.0], (10, 10, 40, 40)),
            obj("Punkt_id_2_copy_0", 1.0, [0, 0, 0.1], (20, 20, 30, 30)),
        ]}
        found, _ = partcosts.kinds(stats)
        self.assertEqual([(k["name"], k["count"], k["seconds"], k["grams"]) for k in found], [("Koerper", 1, 111.0, [10.0, 1.0, 0.1])])


class SplitTests(unittest.TestCase):
    GYRO = {"name": "Gyro", "count": 2, "seconds": 2400.0, "grams": [30.0, 0.0, 0.0, 8.0]}
    PENDANT = {"name": "Anhaenger", "count": 1, "seconds": 600.0, "grams": [8.0, 0.0, 0.0, 1.5]}
    OVER = {"seconds": 100.0, "grams": [2.0, 0.0, 0.0, 0.5]}
    ENTRY = {"total": 1.34, "material": 1.00, "electricity": 0.06, "machine": 0.28}

    def test_material_by_grams_at_each_heads_price_time_for_the_rest(self):
        rows = partcosts.split([self.PENDANT, self.GYRO], self.OVER, self.ENTRY, [20.0, 20.0, 20.0, 20.0])
        # head 1: 40 g = 0.80 €, shared 30 : 8 (its 2 g of waste go with it); head 4: 10 g = 0.20 €, shared 8 : 1.5
        # time 2400 : 600 → electricity 0.048 / 0.012, machine 0.224 / 0.056
        self.assertEqual(rows, [
            {"name": "Gyro", "count": 2, "material": 0.8, "electricity": 0.05, "machine": 0.22, "total": 1.07, "each": 0.54},
            {"name": "Anhaenger", "count": 1, "material": 0.2, "electricity": 0.01, "machine": 0.06, "total": 0.27, "each": 0.27}])
        self.assertAlmostEqual(sum(r["total"] for r in rows), self.ENTRY["total"], places=2)

    def test_a_dearer_head_weighs_more(self):
        rows = partcosts.split([self.GYRO, self.PENDANT], self.OVER, self.ENTRY, [10.0, 0.0, 0.0, 60.0])
        # worth: head 1 40 g × 10 = 0.40, head 4 10 g × 60 = 0.60 → the booked 1.00 € as 0.40 : 0.60
        gyro = 0.40 * 30 / 38 + 0.60 * 8 / 9.5
        self.assertAlmostEqual(rows[0]["material"], round(gyro, 2), places=2)
        self.assertAlmostEqual(rows[0]["material"] + rows[1]["material"], 1.00, places=2)

    def test_a_head_that_only_fed_waste_is_shared_by_time_and_nothing_gets_lost(self):
        gyro = {**self.GYRO, "grams": [30.0]}
        pendant = {**self.PENDANT, "grams": [8.0]}
        rows = partcosts.split([gyro, pendant], {"seconds": 0.0, "grams": [2.0, 0.0, 0.0, 10.0]}, self.ENTRY, [20.0] * 4)
        self.assertAlmostEqual(sum(r["material"] for r in rows), 1.00, places=2)
        self.assertAlmostEqual(sum(r["total"] for r in rows), 1.34, places=1)

    def test_nothing_to_share(self):
        self.assertIsNone(partcosts.split([], self.OVER, self.ENTRY, [20.0]))
        self.assertIsNone(partcosts.split([self.GYRO], self.OVER, {"total": None}, [20.0]))
        self.assertIsNone(partcosts.split([{**self.GYRO, "seconds": 0.0}], self.OVER, self.ENTRY, [20.0]))
        only_time = partcosts.split([self.GYRO, self.PENDANT], self.OVER, {"total": 0.34, "electricity": 0.06, "machine": 0.28}, [])
        self.assertEqual([(r["material"], r["total"]) for r in only_time], [(0.0, 0.27), (0.0, 0.07)])

    def test_line(self):
        rows = partcosts.split([self.PENDANT, self.GYRO], self.OVER, self.ENTRY, [20.0] * 4)
        self.assertEqual(partcosts.line(rows), "Je Stück: Gyro 0,54 € (2×) · Anhaenger 0,27 € (1×)")
        self.assertIsNone(partcosts.line(rows[:1]), "one kind: the report says „je Teil“ as before")
        self.assertIsNone(partcosts.line(None))
        many = [{"name": f"Art {i}", "count": 1, "each": 1.0 + i, "total": 9.0 - i} for i in range(7)]
        self.assertEqual(partcosts.line(many), "Je Stück: Art 0 1,00 € (1×) · Art 1 2,00 € (1×) · Art 2 3,00 € (1×) · "
                                               "Art 3 4,00 € (1×) · und 3 weitere Arten")
        self.assertEqual(partcosts.line(many[:5]).count("€"), 5, "five kinds are shown in full, no „1 weitere“")


class ReportLineTests(unittest.TestCase):
    ARGS = dict(printer="U1", printer_id=PID, file="Nacht.gcode", state="complete", start=at(16, 19), end=at(16, 20),
                seconds=3600.0, split=SPLIT, cost=COST, parts=3, material_g=None, hints=None)

    def test_two_kinds_get_their_own_line_instead_of_je_teil(self):
        rows = partcosts.split([SplitTests.GYRO, SplitTests.PENDANT], SplitTests.OVER, COST, [20.0] * 4)
        r = build(**self.ARGS, kinds=rows)
        cost = next(ln for ln in r["lines"] if ln.startswith("Kosten "))
        self.assertNotIn("je Teil", cost)
        self.assertEqual(r["lines"][r["lines"].index(cost) + 1], partcosts.line(rows))
        self.assertEqual([(k["name"], k["count"], k["each"]) for k in r["kinds"]], [(x["name"], x["count"], x["each"]) for x in rows])

    def test_one_kind_or_none_stays_as_it_was(self):
        one = partcosts.split([SplitTests.GYRO], SplitTests.OVER, COST, [20.0] * 4)
        for kinds in (one, None, []):
            r = build(**self.ARGS, kinds=kinds)
            self.assertIn("je Teil 1,34 € (3 Teile)", "\n".join(r["lines"]))
            self.assertNotIn("Je Stück", r["text"])
            self.assertNotIn("kinds", r)
        self.assertNotIn("Je Stück", build(**{**self.ARGS, "cost": None}, kinds=[{"name": "A", "count": 1, "each": 1.0}] * 2)["text"])


TRAILER = ("; MakerSlice parts 1: objects=3 other_s=100.0 other_g=2,0,0,0.5\n"
           '; MakerSlice part: {"n":"Gyro_1_id_0_copy_0","s":1200.0,"g":[15.0,0.0,0.0,4.0],"b":[0,0,60,60]}\n'
           '; MakerSlice part: {"n":"Gyro_2_id_1_copy_0","s":1200.0,"g":[15.0,0.0,0.0,4.0],"b":[70,0,130,60]}\n'
           '; MakerSlice part: {"n":"Anhaenger_id_2_copy_0","s":600.0,"g":[8.0,0.0,0.0,1.5],"b":[0,100,40,130]}\n')


class PrintEndTests(unittest.IsolatedAsyncioTestCase):
    """The whole way: a print of a library G-code that carries its parts ends → the report says what a piece of each
    kind cost; the cost book and every other line stay as they are."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = ReportRig(self.tmp.name, at(16, 22, 30))
        self.r.prices()
        self.clock_patch = mock.patch("time.time", lambda: self.r.clock[0])
        self.clock_patch.start()
        self.gcode = write(self.tmp.name, "G1 X1 E1 F600\n" + TRAILER, "Nacht.gcode")
        self.asked: list = []

        async def no_check(it):
            return None
        self.library = NS(find_gcode=lambda name, job=None: self.asked.append(name) or {"id": "l1", "format": "gcode"},
                          path_of=lambda it: self.gcode, ensure_check=no_check)

    async def asyncTearDown(self):
        self.clock_patch.stop()
        self.tmp.cleanup()

    async def run_print(self, state: str = "complete") -> dict:
        r = self.r
        await r.tick(state="printing", fileName=FILE, progress=0.0, totalDuration=0.0, printDuration=0.0)
        await r.print_until(at(16, 23, 30))
        await r.tick(at(16, 23, 30) - r.clock[0], state=state, progress=1.0 if state == "complete" else 0.5)
        return r.reports[-1]

    async def test_complete_print_names_the_cost_of_every_kind(self):
        self.r.hub.library = self.library
        rep = await self.run_print()
        self.assertEqual(self.asked[-1], "Nacht.gcode")
        cost = next(ln for ln in rep["lines"] if ln.startswith("Kosten "))
        self.assertEqual(cost, "Kosten 1,34 €: Material 1,00 € · Strom 0,06 € (Ø 37,0 ct/kWh) · Maschine 0,28 €")
        self.assertEqual(rep["lines"][rep["lines"].index(cost) + 1], "Je Stück: Gyro 0,54 € (2×) · Anhaenger 0,27 € (1×)")
        self.assertEqual([(k["name"], k["count"], k["total"]) for k in rep["kinds"]], [("Gyro", 2, 1.07), ("Anhaenger", 1, 0.27)])
        e = self.r.hub.costs.entries[-1]
        self.assertEqual((e["material"], e["electricity"], e["machine"], e["total"]), (1.0, 0.06, 0.28, 1.34), "the cost book is untouched")

    async def test_without_parts_in_the_file_or_without_the_library_as_before(self):
        rep = await self.run_print()                                   # no library at all
        self.assertIn("je Teil 0,45 € (3 Teile)", rep["text"])
        self.assertNotIn("kinds", rep)

    async def test_a_file_without_parts_and_a_broken_library_never_cost_the_report(self):
        self.gcode.write_text("G1 X1 E1 F600\n")
        self.r.hub.library = self.library
        rep = await self.run_print()
        self.assertIn("je Teil 0,45 € (3 Teile)", rep["text"])

        def broken(name, job=None):
            raise RuntimeError("Bibliothek kaputt")
        self.r.restart()
        self.r.hub.library = NS(find_gcode=broken, path_of=lambda it: self.gcode, ensure_check=None)
        self.assertIsNone(await self.r.hub._report_kinds(self.r.rt, FILE, None, at(16, 22, 30), {"total": 1.0}))

    async def test_a_cancelled_print_is_not_shared_out(self):
        self.r.hub.library = self.library
        rep = await self.run_print("cancelled")
        self.assertNotIn("Je Stück", rep["text"])
        self.assertNotIn("kinds", rep)


if __name__ == "__main__":
    unittest.main()
