"""Vorab-Check (preflight.py, API.md 21): the rules learned on real prints, read from synthetic OrcaSlicer G-code; the
fingerprint and its difference to a print marked „Gut geworden“; the library keeping the check; and the whole way
through the API – mark a finished print good, slice again with the night plate's bed, see the difference."""
from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from test_api import ApiCase
from fake_moonraker import FakeMoonraker

from makerslice_web import preflight
from makerslice_web.cloud.jobs import count_tool_changes
from makerslice_web.library.store import Library


def gcode(*, bed_first=80, bed_after=70, glow_retract="0.4", zhop="0.25", jumps=30, absolute=False, tops=True,
          glow_top=False, layers=12, slots=2, unretract=False, marker=";LAYER_CHANGE", est: str | None = None) -> str:
    """A small two-material plate like the giveaways: PETG body (T0) on the smooth PEI plate, glow PLA (T1) only in the
    first layer with `jumps` islands, PETG tops + ironing in the last layers. slots=1: PETG only, slots=4: the U1's four
    filament slots (PETG ×3, glow last); process values are always one per head (4), as OrcaSlicer writes them for the
    U1. unretract: the new head's `G1 E` comes before its ;TYPE: (OrcaSlicer without prime tower)."""
    mats = {1: ["PETG"], 2: ["PETG", "GLOW"], 4: ["PETG", "PETG", "PETG", "GLOW"]}[slots]
    glow = len(mats) - 1 if "GLOW" in mats else None

    def per(petg: str, pla: str) -> str:
        return ",".join(pla if m == "GLOW" else petg for m in mats)
    cfg = {"filament_type": ";".join("PLA" if m == "GLOW" else m for m in mats),
           "filament_settings_id": ";".join('"Snapmaker PLA Glow @U1 0.4 nozzle"' if m == "GLOW" else '"Snapmaker PETG @U1"'
                                            for m in mats),
           "filament_map": ",".join(str(4 if m == "GLOW" else 1) for m in mats) if slots == 4 else
                           ",".join(str(i + 1) for i in range(len(mats))),
           "curr_bed_type": "High Temp Plate", "printer_model": "Snapmaker U1",
           "filament_retraction_length": per("0.6", glow_retract), "retraction_length": "1.5,1.5,1.5,1.5",
           "filament_z_hop": per(zhop, zhop), "z_hop": "0.4,0.4,0.4,0.4", "nozzle_temperature": per("240", "220"),
           "initial_layer_speed": "30,30,30,30", "top_surface_speed": "80,80,80,80", "top_solid_infill_flow_ratio": "1,1,1,1",
           "layer_height": "0.2", "top_shell_layers": "5", "sparse_infill_density": "15%", "ironing_type": "top"}
    glow_t = f"T{glow}" if glow is not None else "T1"
    e = 0.0

    def ext(n: float) -> str:
        nonlocal e
        e += n
        return f"{e:.4f}" if absolute else f"{n:.4f}"
    out = ["; HEADER_BLOCK_START", f"; total layer number: {layers}",
           *([f"; estimated printing time (normal mode) = {est}"] if est else []), "; HEADER_BLOCK_END",
           f"M140 S{bed_first}", f"M190 S{bed_first}", "M82" if absolute else "M83", "G92 E0", "T0"]
    for layer in range(1, layers + 1):
        out += [marker, f";Z:{0.2 * layer:.1f}", ";HEIGHT:0.2"]
        if layer == 2:
            out.append(f"M140 S{bed_after} ; set bed temperature")
        out += ["T0", ";TYPE:Outer wall", f"G1 X10 Y10 E{ext(0.5)}", "G1 X50 Y50 F12000"]
        if layer == 1 and glow is not None:
            out += [glow_t, ";TYPE:Outer wall"]
            r = float(glow_retract)
            for _ in range(jumps):
                out += [f"G1 X11 Y11 E{ext(0.2)}", f"G1 E{ext(-r)} F2100", "G1 X20 Y20 F12000", f"G1 E{ext(r)} F2100"]
            out.append("T0")
        if tops and layer >= layers - 1:
            out += [";TYPE:Top surface", f"G1 X12 Y12 E{ext(0.3)}", ";TYPE:Ironing", f"G1 X13 Y13 E{ext(0.01)}"]
            if unretract and glow is not None:      # the glow head takes over right after the PETG ironing
                out += [glow_t, f"G1 E{ext(5)} F1800", ";TYPE:Outer wall", f"G1 X15 Y15 E{ext(0.2)}", "T0"]
        if glow_top and layer == layers:
            out += [glow_t, ";TYPE:Top surface", f"G1 X14 Y14 E{ext(0.3)}", "T0"]
    out += ["M140 S0", "; EXECUTABLE_BLOCK_END", "", "; CONFIG_BLOCK_START"]
    out += [f"; {k} = {v}" for k, v in cfg.items()] + ["; CONFIG_BLOCK_END", ""]
    return "\n".join(out)


class PreflightRuleTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def check(self, **kw) -> dict:
        p = self.dir / "plate.gcode"
        p.write_text(gcode(**kw))
        return preflight.scan(p)

    def test_night_plate_bed_under_petg_tops_is_flagged_good_temperatures_are_not(self):
        bad = self.check(bed_after=80, glow_retract="0.8")
        self.assertEqual(len(bad["hints"]), 1, bad["hints"])
        self.assertIn("Bett 80 °C unter den Oberseiten aus PETG", bad["hints"][0])
        self.assertEqual(bad["bed"], {"first": 80.0, "after": 80.0})
        for t in (75, 70):                       # P1 (75 °C) and D (70 °C) were good
            ok = self.check(bed_after=t, glow_retract="0.8")
            self.assertEqual(ok["hints"], [], t)
            self.assertEqual(ok["bed"], {"first": 80.0, "after": float(t)})

    def test_glow_inlay_under_petg_is_not_judged_by_the_pla_limit_glow_tops_are(self):
        # 70 °C is above PLA's limit (65), but the glow only lies in the face, covered by PETG
        self.assertEqual(self.check(bed_after=70, glow_retract="0.8")["hints"], [])
        hints = self.check(bed_after=70, glow_retract="0.8", glow_top=True)["hints"]
        self.assertEqual(len(hints), 1)
        self.assertIn("Oberseiten aus PLA", hints[0])

    def test_glow_retraction_with_many_islands(self):
        hints = self.check(glow_retract="0.4", jumps=30)["hints"]
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("Glow-PLA: 30 Sprünge in der ersten Schicht bei nur 0,4 mm Rückzug", hints[0])
        self.assertEqual(self.check(glow_retract="0.8", jumps=30)["hints"], [])
        self.assertEqual(self.check(glow_retract="0.4", jumps=10)["hints"], [], "few islands: no threads to fear")

    def test_no_lift_on_travels(self):
        hints = self.check(zhop="0", glow_retract="0.8")["hints"]
        self.assertEqual(len(hints), 1, hints)
        self.assertIn("Die Düse hebt bei Fahrten nicht an (Glow-PLA, PETG)", hints[0])
        self.assertEqual(self.check(zhop="0", glow_retract="0.8", layers=5)["hints"], [], "flat plates")

    def test_petg_lifted_above_0_3_mm_strings(self):
        hints = self.check(zhop="0.4", glow_retract="0.8")["hints"]
        self.assertEqual(hints, ["PETG hebt die Düse 0,4 mm an – über 0,3 mm zieht PETG mehr Fäden. "
                                 "Besser: 0,25 mm, schräg anheben („Slope Lift“)."])
        self.assertEqual(self.check(zhop="0.3", glow_retract="0.8")["hints"], [], "0.3 mm is fine")

    def test_absolute_extrusion_reads_the_same(self):
        rel, ab = self.check(bed_after=80), self.check(bed_after=80, absolute=True)
        self.assertEqual(rel["hints"], ab["hints"])
        self.assertEqual(rel["bed"], ab["bed"])
        self.assertEqual(len(ab["hints"]), 2)

    def test_tool_changes_match_the_slicer_job_count(self):
        p = self.dir / "plate.gcode"
        p.write_text(gcode())
        self.assertEqual(preflight.scan(p)["toolChanges"], count_tool_changes(p))
        self.assertEqual(count_tool_changes(p), 2)

    def test_fingerprint_per_used_filament_and_key(self):
        c = self.check()
        self.assertEqual(c["key"], "Snapmaker U1|High Temp Plate|Glow-PLA+PETG")
        self.assertEqual(c["label"], "Glow-PLA + PETG · Glatte PEI-Platte")
        fp = c["fp"]
        self.assertEqual((fp["bed_first"], fp["bed_after"]), ("80", "70"))
        self.assertEqual(fp["nozzle_temperature"], "PETG 240 · Glow-PLA 220")
        self.assertEqual(fp["retraction"], "PETG 0,6 · Glow-PLA 0,4")
        self.assertEqual(fp["z_hop"], "0,25")
        self.assertEqual(fp["sparse_infill_density"], "15%")
        self.assertEqual(fp["filament_settings_id"], "PETG Snapmaker PETG @U1 · Glow-PLA Snapmaker PLA Glow @U1 0.4 nozzle")

    def test_difference_to_the_good_print(self):
        good, night = self.check(bed_after=70)["fp"], self.check(bed_after=80, glow_retract="0.8")["fp"]
        self.assertEqual(preflight.diff(night, good), ["Bett ab Schicht 2: 80 °C statt 70 °C",
                                                       "Rückzug: PETG 0,6 · Glow-PLA 0,8 mm statt PETG 0,6 · Glow-PLA 0,4 mm"])
        self.assertEqual(preflight.diff(good, good), [])
        many = {k: "1" for k, _, _ in preflight.FIELDS}
        lines = preflight.diff(many, {k: "2" for k in many})
        self.assertEqual(len(lines), preflight.MAX_DIFF + 1)
        self.assertTrue(lines[-1].startswith("… und "))

    def test_per_head_values_compare_alike_whatever_the_number_of_filaments(self):
        # the U1 writes speeds once per head (4 values) also for a one-filament plate (aus16.gcode)
        one, four = self.check(slots=1)["fp"], self.check(slots=4, jumps=0)["fp"]
        self.assertEqual((one["initial_layer_speed"], four["initial_layer_speed"]), ("30", "30"))
        self.assertEqual(preflight.diff(one, four), [])
        st = preflight.Settings({"filament_type": "PETG;PETG;PETG;PLA", "filament_map": "1,1,1,4",
                                 "top_surface_speed": "80,90,100,40", "nozzle_temperature": "240,241,242,220"})
        self.assertEqual([st.value("top_surface_speed", i) for i in range(4)], ["80", "80", "80", "40"], "per head")
        self.assertEqual([st.value("nozzle_temperature", i) for i in range(4)], ["240", "241", "242", "220"], "per filament")

    def test_head_change_after_ironing_is_no_top_surface_of_the_next_head(self):
        c = self.check(bed_after=70, glow_retract="0.8", unretract=True)
        self.assertEqual(c["hints"], [], "glow takes over after the PETG ironing: its unretract is no top surface")

    def test_bambu_layer_marks_and_files_without_layers(self):
        c = self.check(bed_after=80, glow_retract="0.8", marker="; CHANGE_LAYER")
        self.assertEqual(c["bed"], {"first": 80.0, "after": 80.0})
        self.assertEqual(len(c["hints"]), 1)
        self.assertIsNone(self.check(marker="; nothing"), "no layer marks: not judged")

    def test_gcode_without_settings_is_not_judged(self):
        p = self.dir / "plain.gcode"
        p.write_text("G28\nM140 S90\n;LAYER_CHANGE\n;Z:0.2\nG1 X1 Y1 E1\n")
        self.assertIsNone(preflight.scan(p))
        self.assertIsNone(preflight.public({"v": preflight.VERSION}, None))


class GoodPrintTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        p = self.dir / "a.gcode"
        p.write_text(gcode(bed_after=70))
        self.good_check = preflight.scan(p)
        p.write_text(gcode(bed_after=80))
        self.night_check = preflight.scan(p)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_mark_compare_names_and_take_back(self):
        store = preflight.GoodPrints(self.dir / "good-prints.json")
        self.assertIsNone(store.compare(self.night_check))
        store.mark(self.good_check, file="Tag_16-12 Platte.gcode", item_id="l1", printer="P", job_end=1000.5,
                   now=1_765_900_000)
        # this very job: printer, end time and the printer's name of the file (folder, extension, case)
        self.assertTrue(store.is_good_job("P", "gcodes/tag_16-12 platte.GCODE", 1000.5))
        self.assertFalse(store.is_good_job("P", "Tag_16-12 Platte.gcode", 2000.0), "an earlier/later print of it")
        self.assertFalse(store.is_good_job("Q", "Tag_16-12 Platte.gcode", 1000.5), "another printer")
        self.assertTrue(store.is_good_item("l1"))
        self.assertFalse(store.is_good_item("l2"))
        self.assertTrue(preflight.same_file("x/Tag_16-12 Platte.gcode", "Tag_16-12 Platte.gcode"))
        self.assertFalse(preflight.same_file("Tag_16-12_Platte.gcode", "Tag_16-12_Platte2.gcode"))
        self.assertFalse(preflight.same_file("TagPlatte.gcode", "Tag_Platte.gcode"))
        self.assertFalse(preflight.same_file("____PLA_0.20mm.gcode", "___PLA_0.20mm.gcode"), "two non-Latin titles")
        self.assertFalse(preflight.same_file("___.gcode", "___.gcode"), "cleaned down to nothing")
        cmp = store.compare(self.night_check, "l2")
        self.assertEqual(cmp["lines"], ["Bett ab Schicht 2: 80 °C statt 70 °C"])
        self.assertEqual((cmp["file"], cmp["time"], cmp["same"]), ("Tag_16-12 Platte.gcode", 1_765_900_000, False))
        self.assertTrue(store.compare(self.good_check, "l3")["same"], "a new slice with the same settings")
        self.assertIsNone(store.compare(self.good_check, "l1"), "the good print's own G-code")
        other = {**self.night_check, "key": "Snapmaker U1|High Temp Plate|PLA"}
        self.assertIsNone(store.compare(other))
        pub = preflight.public(self.night_check, store, "l2")
        self.assertEqual(set(pub), {"label", "hints", "good", "isGood"})
        self.assertNotIn("fp", pub)
        self.assertTrue(preflight.public(self.good_check, store, "l1")["isGood"])
        # kept across restarts, taken back for that job
        again = preflight.GoodPrints(self.dir / "good-prints.json")
        self.assertTrue(again.is_good_job("P", "Tag_16-12 Platte.gcode", 1000.5))
        self.assertFalse(again.unmark("P", "Tag_16-12 Platte.gcode", 999.0))
        self.assertTrue(again.unmark("P", "Tag_16-12 Platte.gcode", 1000.5))
        self.assertFalse(preflight.GoodPrints(self.dir / "good-prints.json").is_good_item("l1"))

    def test_broken_file_starts_empty(self):
        (self.dir / "good-prints.json").write_text('{"refs": {"k": {"fp": 3}, "j": "x"}}')
        self.assertEqual(preflight.GoodPrints(self.dir / "good-prints.json").refs, {})
        (self.dir / "good-prints.json").write_text("nicht json")
        self.assertEqual(preflight.GoodPrints(self.dir / "good-prints.json").refs, {})


class LibraryCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_gcode_gets_its_check_on_arrival_and_later(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Library(Path(d), max_bytes=10_000_000, max_file_bytes=5_000_000,
                          eventlog=SimpleNamespace(add=lambda *a, **k: None), broadcast=lambda *a: None)
            lib.load()
            lib.good = preflight.GoodPrints(Path(d) / "good.json")
            tmp = lib.incoming()
            tmp.write_text(gcode(bed_after=80, glow_retract="0.8"))
            it = await lib.add_file(tmp, name="Nacht", file_name="Nacht_Platte.gcode", source="upload")
            self.assertEqual(it["check"]["key"], "Snapmaker U1|High Temp Plate|Glow-PLA+PETG")
            pub = lib.item_json(it)["check"]
            self.assertEqual(len(pub["hints"]), 1)
            self.assertIsNone(pub["good"])
            self.assertIs(lib.find_gcode("gcodes/Nacht_Platte.gcode"), it)
            self.assertIsNone(lib.find_gcode("Andere.gcode"))
            # an item from before the check: checked when needed, then kept
            del it["check"]
            self.assertEqual((await lib.ensure_check(it))["hints"], pub["hints"])
            self.assertIn("check", it)
            # G-code without slicer settings: no hints, not tried again
            tmp = lib.incoming()
            tmp.write_text("G28\nG1 X1 Y1 E1\n")
            plain = await lib.add_file(tmp, name="Plain", file_name="plain.gcode", source="upload")
            self.assertEqual(plain["check"], {"v": preflight.VERSION})
            self.assertIsNone(lib.item_json(plain)["check"])


class GoodPrintApiTest(ApiCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake_dir = self.base / "fake"
        self.fake_dir.mkdir(parents=True)
        self.fake = FakeMoonraker(self.fake_dir)
        port = await self.fake.serve()
        status, data = await self.call("POST", "/api/printers", {"name": "U1", "host": f"127.0.0.1:{port}",
                                                                  "model": "snapmakerU1", "kind": "moonraker", "apiKey": "geheim"})
        self.assertEqual(status, 201, data)
        self.pid = data["printer"]["id"]
        status, data = await self.call("POST", f"/api/printers/{self.pid}/refresh")
        self.assertEqual(status, 200, data)

    async def asyncTearDown(self) -> None:
        await super().asyncTearDown()
        await self.fake.close()

    async def lib_upload(self, name: str, text: str) -> dict:
        r = await self.client.post("/api/library/upload?" + urlencode({"name": name}), data=text.encode(),
                                   headers={**self.w, "Content-Type": "application/octet-stream"})
        data = await r.json()
        self.assertEqual(r.status, 201, data)
        return data["item"]

    @staticmethod
    def row(name: str, status: str, end: float, est: int) -> dict:
        return {"filename": name, "status": status, "start_time": end - 700, "end_time": end, "print_duration": 600,
                "total_duration": 680, "filament_used": 0, "exists": True, "metadata": {"estimated_time": est}}

    async def good(self, body: dict) -> tuple[int, dict]:
        return await self.call("POST", f"/api/printers/{self.pid}/history/good", body)

    async def test_mark_good_then_a_new_slice_under_the_same_name_shows_its_difference(self):
        first = await self.lib_upload("Tag_Platte.gcode", gcode(bed_after=70, glow_retract="0.8", est="10m 0s"))
        self.assertEqual((first["check"]["hints"], first["check"]["good"]), ([], None))
        end = round(time.time() - 60, 3)
        self.fake.history = [self.row("Tag_Platte.gcode", "completed", end, 600),
                             self.row("fremd.gcode", "completed", end - 1000, 600),
                             self.row("Tag_Platte.gcode", "cancelled", end - 2000, 600)]
        status, data = await self.call("GET", f"/api/printers/{self.pid}/history")
        self.assertEqual(status, 200, data)
        self.assertEqual([(j["canMarkGood"], j["good"]) for j in data["jobs"]], [(True, False), (False, False), (False, False)])
        # „Gut geworden“ on the finished job
        status, data = await self.good({"file": "Tag_Platte.gcode", "end": end, "good": True})
        self.assertEqual((status, data), (200, {"good": True, "label": "Glow-PLA + PETG · Glatte PEI-Platte"}))
        status, data = await self.call("GET", f"/api/printers/{self.pid}/history")
        self.assertEqual([j["good"] for j in data["jobs"]], [True, False, False], "not the cancelled print of that file")
        status, data = await self.call("GET", f"/api/library/{first['id']}")
        self.assertTrue(data["item"]["check"]["isGood"])
        # sliced again under the same name with the night's bed: another G-code – hint + difference
        again = await self.lib_upload("Tag_Platte.gcode", gcode(bed_after=80, glow_retract="0.8", est="11m 0s"))
        self.assertFalse(again["check"]["isGood"])
        self.assertEqual(len(again["check"]["hints"]), 1)
        self.assertEqual(again["check"]["good"]["lines"], ["Bett ab Schicht 2: 80 °C statt 70 °C"])
        self.assertEqual(again["check"]["good"]["file"], "Tag_Platte.gcode")
        status, data = await self.call("GET", f"/api/printers/{self.pid}/history")
        self.assertEqual([(j["canMarkGood"], j["good"]) for j in data["jobs"]][0], (True, True), "the printed version")
        # right before printing it: the library's check and the printer file's (newest version of that name)
        status, data = await self.call("POST", f"/api/library/{again['id']}/check", {"printerId": self.pid, "mode": "print"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["preflightWarnings"], again["check"]["hints"])
        status, data = await self.call("GET", f"/api/printers/{self.pid}/files/check?path=Tag_Platte.gcode")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["preflightWarnings"], again["check"]["hints"])
        # what cannot be marked
        status, data = await self.good({"file": "Tag_Platte.gcode", "end": end - 2000, "good": True})
        self.assertEqual((status, data["error"]["code"]), (409, "not_finished"))
        status, data = await self.good({"file": "fremd.gcode", "end": end - 1000, "good": True})
        self.assertEqual((status, data["error"]["code"]), (404, "no_settings"))
        for body in ({"file": 3, "end": end}, {"file": "Tag_Platte.gcode", "end": "1"}, {"file": "Tag_Platte.gcode"}):
            status, _ = await self.good({**body, "good": True})
            self.assertEqual(status, 400, body)
        # take back
        status, data = await self.good({"file": "Tag_Platte.gcode", "end": end, "good": False})
        self.assertEqual((status, data), (200, {"good": False}))
        status, data = await self.call("GET", f"/api/library/{again['id']}")
        self.assertIsNone(data["item"]["check"]["good"])
