"""Filament calibration plans (calibration/plans.py) – same steps as the app's CalibrationFactory."""
from __future__ import annotations

import struct
import unittest

import support  # noqa: F401 – import path

from makerslice_web.calibration import plans


class PlanTests(unittest.TestCase):
    def test_temperature_tower_like_the_app(self):
        p = plans.plan("temperature", "PETG")
        self.assertEqual([s["value"] for s in p["steps"]], [260, 255, 250, 245, 240, 235, 230])
        self.assertEqual(p["filament"]["nozzle_temperature"], "260")
        self.assertEqual(p["layerGCode"][0], (7.8, ["M104 S255"]))
        self.assertEqual(p["footer"], ["M104 S0"])

    def test_flow_pa_maxflow_values(self):
        f = plans.plan("flow", "PLA", flow_ratio=0.98)
        self.assertEqual(f["steps"][0]["value"], 0.902)
        self.assertEqual(f["layerGCode"][0], (0.0, ["M221 S92"]))
        pa = plans.plan("pressureAdvance", "PLA")
        self.assertEqual((len(pa["steps"]), pa["steps"][-1]["value"]), (13, 0.06))
        mf = plans.plan("maxFlow", "PLA")
        self.assertEqual((mf["steps"][0]["value"], mf["layerGCode"][-1]), (5.1, (31.0, ["M220 S433"])))
        self.assertEqual(mf["process"]["spiral_mode"], "1")
        self.assertEqual(plans.plan("flow", "ASA")["process"]["brim_width"], "10", "warp-prone: wide brim")

    def test_stl_is_valid(self):
        data = plans.plan("pressureAdvance", "PLA")["mesh"]
        n = struct.unpack_from("<I", data, 80)[0]
        self.assertEqual(len(data), 84 + 50 * n)
        self.assertEqual(n, 48)

    def test_insert_layer_gcode(self):
        g = "G28\n;LAYER_CHANGE\n;Z:0.2\nG1 X1\n;LAYER_CHANGE\n;Z:7.8\nG1 X2\n;Z:8\nG1 X3\n; MACHINE_END_GCODE_START\nM84\n"
        out = plans.insert_layer_gcode(g, [(0.0, ["A"]), (7.8, ["B"]), (15.8, ["C"])], ["F"])
        lines = out.splitlines()
        self.assertEqual(lines[lines.index(";Z:0.2") + 2], "A")
        self.assertEqual(lines[lines.index(";Z:7.8") + 2], "B")
        self.assertNotIn("C", lines, "higher than the print: not inserted")
        self.assertLess(lines.index("F"), lines.index("; MACHINE_END_GCODE_START"))
        bambu = plans.insert_layer_gcode("; CHANGE_LAYER\n; Z_HEIGHT: 0.2\nG1\n", [(0.0, ["A"])], [])
        self.assertIn("A", bambu.splitlines())
        with self.assertRaises(ValueError):
            plans.insert_layer_gcode("G28\nG1 X1\n", [(0, ["A"])], [])

    def test_material_keys(self):
        self.assertEqual(plans.material_key("PETG HF"), "PETG")
        self.assertEqual(plans.material_key("PLA Silk"), "PLA")
        self.assertEqual(plans.material_key(""), "PLA")
        self.assertTrue(plans.is_warp_prone("ASA"))


if __name__ == "__main__":
    unittest.main()


class StoreTests(unittest.TestCase):
    def test_saved_values_become_orca_overrides(self):
        import tempfile
        from pathlib import Path
        from pathlib import Path
        from makerslice_web.calibration.store import CalibrationStore
        with tempfile.TemporaryDirectory() as d:
            s = CalibrationStore(Path(d))
            s.put("snapmakerU1", "PETG HF", "temperature", 250)
            s.put("snapmakerU1", "PETG", "flow", 0.96)
            s.put("snapmakerU1", "PETG", "pressureAdvance", 0.035)
            again = CalibrationStore(Path(d))
            again.load()
            self.assertEqual(again.overrides("snapmakerU1", "PETG"),
                             {"nozzle_temperature": "250",
                              "filament_flow_ratio": "0.96", "pressure_advance": "0.035", "enable_pressure_advance": "1"})
            self.assertEqual(again.overrides("kobraS1", "PETG"), {})
            again.remove("snapmakerU1", "PETG", "flow")
            self.assertNotIn("flow", again.get("snapmakerU1", "PETG"))
            with self.assertRaises(ValueError):
                s.put("snapmakerU1", "PLA", "fire", 1)


class ManifestTests(unittest.TestCase):
    def test_saved_and_test_overrides_reach_the_job(self):
        import json
        from makerslice_web.cloud import orcajob
        s = {**orcajob.DEFAULTS, "printerModel": "snapmakerU1", "wallLoops": 2, "infillDensity": 15}
        p = plans.plan("temperature", "PETG")
        job = json.loads(orcajob.manifest(s, name="T", model="model.stl", plate=1, arrange=True,
                                          filaments=[{"type": "PETG", "color": "#ff0000"}],
                                          process_extra=p["process"], filament_extra=[p["filament"]]))
        self.assertEqual(job["filaments"][0]["overrides"]["nozzle_temperature"], "260")
        self.assertEqual(job["filaments"][0]["overrides"]["filament_colour"], "#FF0000")
        self.assertEqual(job["process"]["enable_prime_tower"], "0")


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_pick_step_saves_value(self):
        import shutil
        from aiohttp.test_utils import TestClient, TestServer
        from makerslice_web.app import create_app
        from makerslice_web.calibration import STORE
        port = support.free_port()
        cfg = support.make_config(f"cal-{port}", port, guest_port=support.free_port(), viewer_port=support.free_port())
        app = create_app(cfg)
        client = TestClient(TestServer(app, host="127.0.0.1", port=port))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.addCleanup(shutil.rmtree, support.TMP / f"cal-{port}", True)
        st = app[STORE]
        p = plans.plan("flow", "PETG", flow_ratio=1.0)
        st.add_pending({"id": "c0123456789ab", "kind": "flow", "material": "PETG", "printerModel": "snapmakerU1", "head": 2,
                        "steps": p["steps"], "note": "", "name": "x", "jobId": "j", "at": 0})
        h = {"Host": f"127.0.0.1:{port}", "Tailscale-User-Login": "felix@example", "Origin": cfg.public_origin, "X-MakerSlice": "1"}
        r = await client.post("/api/calibration/result", json={"testId": "c0123456789ab", "step": 3}, headers=h)
        self.assertEqual(r.status, 200)
        data = await r.json()
        self.assertEqual(data["saved"]["value"], 0.98)
        self.assertEqual(data["pending"], [])
        self.assertEqual(st.overrides("snapmakerU1", "PETG"), {"filament_flow_ratio": "0.98"})
        st.add_pending({"id": "cabcdefabcdef", "kind": "flow", "material": "PLA", "printerModel": "snapmakerU1", "head": 0,
                        "steps": p["steps"], "note": "", "name": "y", "jobId": "j", "at": 0})
        r = await client.delete("/api/calibration/tests/cabcdefabcdef", headers=h)
        self.assertEqual((r.status, st.pending), (200, []))
        r = await client.delete("/api/calibration/snapmakerU1/PETG/flow", headers=h)
        self.assertEqual((r.status, st.get("snapmakerU1", "PETG")), (200, {}))


class RetractionTests(unittest.TestCase):
    def test_retract_moves_rewritten_per_height(self):
        p = plans.plan("retraction", "PETG")
        self.assertEqual(p["filament"]["filament_retraction_length"], "0.8")
        self.assertEqual([v for _, v in p["retract"]][:3], [0.2, 0.4, 0.6])
        g = ";Z:0.2\nG1 E-.8 F2100\nG1 X1 Y1 F9000\nG1 E.8 F2100\nG1 X2 E.05\n;Z:8.2\nG1 E-.8 F2100\nG1 E-.5\n"
        out, n = plans.rewrite_retractions(g, p["retract"])
        lines = out.splitlines()
        self.assertEqual(n, 3)
        self.assertEqual(lines[1:4], ["G1 E-0.20 F2100", "G1 X1 Y1 F9000", "G1 E0.20 F2100"])
        self.assertEqual(lines[6:8], ["G1 E-0.40 F2100", "G1 E-.5"], "other lengths untouched")
        tpu = plans.plan("retraction", "TPU")
        out, _ = plans.rewrite_retractions(";Z:0.2\nG1 E-.8 F2100\n", tpu["retract"])
        self.assertIn("kein Rückzug", out)


class MaterialTipTests(unittest.TestCase):
    def test_tips_per_material(self):
        from makerslice_web.cloud import orcajob
        fils = [{"type": "PETG", "color": "#000000"}, {"type": "ASA", "color": "#FFFFFF"}, {"type": "TPU", "color": "#FF0000"}]
        process, per, applied, hints = orcajob.material_tips({"brim": False}, fils, [0, 1, 2])
        self.assertEqual(per[0]["nozzle_temperature"], "240")
        self.assertEqual(per[1]["fan_max_speed"], "20")
        self.assertEqual(per[2]["filament_retraction_length"], "0.8")
        self.assertEqual(process["outer_wall_speed"], "100", "warp rule (ASA) wins over the PETG limit")
        self.assertNotIn("elefant_foot_compensation", process)
        self.assertNotIn("filament_z_hop", per[0], "PETG keeps the printer's z-hop (thin walls were knocked over)")
        self.assertEqual(len(applied), 5, "three material tips + the bed temperature + smooth surfaces")
        self.assertTrue(any("trocken" in x for x in hints))
        self.assertEqual((process["initial_layer_speed"], process["initial_layer_infill_speed"]), ("20", "20"),
                         "the slowest first layer of the used materials (TPU) wins")
        self.assertEqual(per[0]["textured_plate_temp_initial_layer"], "100", "PETG + ASA + TPU on the bed: ASA needs the heat")
        _, per4, _, _ = orcajob.material_tips({}, [{"type": "PETG", "color": "#000000"}, {"type": "PLA-Glow", "color": "#39FF14"}], [0, 1])
        self.assertEqual({per4[0]["hot_plate_temp"], per4[1]["hot_plate_temp_initial_layer"]}, {"70"}, "PLA + PETG on the bed → 70 °C")
        _, per5, _, _ = orcajob.material_tips({}, [{"type": "PETG", "color": "#000000"}, {"type": "PLA", "color": "#FFFFFF"}], [0, 1], [0])
        self.assertEqual(per5[1]["textured_plate_temp"], "75", "only PETG touches the plate → PETG's ideal")
        p2, per2, a2, _ = orcajob.material_tips({"brim": True}, [{"type": "PLA", "color": "#FFFFFF"}], [0])
        self.assertEqual(p2["initial_layer_infill_speed"], "60", "every material: first-layer solid areas at most 60 mm/s (U1 profile: ~95)")
        self.assertEqual((p2["seam_slope_type"], p2["top_surface_speed"], p2["ironing_flow"]), ("external", "150", "10%"),
                         "smooth surfaces tuned to PLA")
        self.assertEqual(per2[0]["hot_plate_temp"], "60", "PLA alone: its ideal bed")
        self.assertEqual(len(a2), 2)

    def test_print_goals_per_filament(self):
        from makerslice_web.cloud import orcajob
        pla, petg, tpu = {"type": "PLA", "color": "#FFFFFF"}, {"type": "PETG", "color": "#000000"}, {"type": "TPU", "color": "#000000"}
        p, _, _, _ = orcajob.material_tips({"purpose": "fine"}, [pla], [0])
        self.assertEqual((p["outer_wall_speed"], p["outer_wall_acceleration"], p["top_surface_speed"]), ("100", "2500", "105"))
        p, per, _, _ = orcajob.material_tips({"purpose": "robust"}, [petg], [0])
        self.assertEqual((per[0]["fan_max_speed"], p["top_surface_speed"], p["ironing_speed"]), ("30", "100", "20"),
                         "PETG: bonding fan, slower tops, gentler ironing")
        p, _, _, _ = orcajob.material_tips({"purpose": "fast"}, [pla], [0])
        self.assertNotIn("seam_slope_type", p, "fast: no extra surface work")
        p, _, _, _ = orcajob.material_tips({"purpose": "saving"}, [pla], [0])
        self.assertEqual(p["prime_volume"], "30")
        p, _, _, _ = orcajob.material_tips({}, [tpu], [0])
        self.assertEqual((p["ironing_type"], p["sparse_infill_pattern"]), ("no ironing", "gyroid"))
        s = {"quality": "fine", "purpose": "strong", "printerModel": "snapmakerU1", "wallLoops": 5, "infillDensity": 30,
             "infillPattern": "gyroid", "support": "off", "brim": False, "plateType": "Textured PEI Plate"}
        o = orcajob.process_overrides(s)
        self.assertEqual((o["top_shell_layers"], o["bottom_shell_layers"]), ("10", "9"), "shells from the goal's mm at 0.12 mm")
        p3, *_ = orcajob.material_tips({}, [{"type": "PETG", "color": "#000000"}], [0])
        self.assertEqual((p3["initial_layer_speed"], p3["initial_layer_infill_speed"]), ("30", "40"))


class ExpertOptionTests(unittest.TestCase):
    def test_checked_against_the_catalog(self):
        from makerslice_web.cloud import orcajob
        ok = orcajob.expert_options({"initial_layer_infill_speed": "35", "seam_position": "back",
                                     "elefant_foot_compensation": "0,1", "top_surface_line_width": "105%"}, "snapmakerU1")
        self.assertEqual(ok["elefant_foot_compensation"], "0.1")
        self.assertEqual(orcajob.expert_options(None, "snapmakerU1"), {})
        for bad in ({"wall_loops": "3"}, {"seam_position": "middle"}, {"unknown_key": "1"},
                    {"initial_layer_infill_speed": "fast"}, {"enable_arc_fitting": "yes"}, {"seam_gap": "1\n2"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                orcajob.expert_options(bad, "snapmakerU1")


class SupportMaterialTests(unittest.TestCase):
    def test_support_contact_layer_of_another_head(self):
        from makerslice_web.cloud import orcajob
        base = {**orcajob.DEFAULTS, "printerModel": "snapmakerU1", "support": "buildPlateOnly"}
        o = orcajob.process_overrides({**base, "supportHead": 2})
        self.assertEqual((o["support_interface_filament"], o["support_filament"], o["support_top_z_distance"]), ("3", "0", "0"))
        self.assertEqual(o["support_type"], "tree(auto)")
        self.assertNotIn("support_interface_filament", orcajob.process_overrides({**base, "supportHead": None}))
        self.assertNotIn("support_type", orcajob.process_overrides({**base, "support": "off", "supportHead": 2}))


class PlacementTests(unittest.TestCase):
    def test_several_placed_objects_in_one_3mf(self):
        import re
        import struct
        import tempfile
        from pathlib import Path
        import zipfile
        from pathlib import Path
        from makerslice_web.cloud import mesh3mf
        d = Path(tempfile.mkdtemp())
        v = [(0, 0, 0), (10, 0, 0), (10, 20, 0), (0, 20, 0), (0, 0, 30), (10, 0, 30), (10, 20, 30), (0, 20, 30)]
        f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
        with open(d / "box.stl", "wb") as o:
            o.write(b" " * 80 + struct.pack("<I", len(f)))
            for a, b, c in f:
                o.write(struct.pack("<12fH", 0, 0, 0, *v[a], *v[b], *v[c], 0))
        r = mesh3mf.convert({"output": str(d / "o.3mf"), "objects": [
            {"input": str(d / "box.stl"), "format": "stl", "head": 1, "center": [50, 60], "name": "A", "matrix": [1, 0, 0, 0, 1, 0, 0, 0, 1]},
            {"input": str(d / "box.stl"), "format": "stl", "head": 1, "center": [150, 60], "name": "B", "matrix": [0, -2, 0, 2, 0, 0, 0, 0, 2]}]})
        self.assertEqual(r["objects"], 2)
        model = zipfile.ZipFile(d / "o.3mf").read("3D/3dmodel.model").decode()
        b = model.split('<object id="3"')[1].split("</object>")[0]
        xs = [float(x) for x in re.findall(r' x="([-0-9.]+)"', b)]
        zs = [float(x) for x in re.findall(r' z="([-0-9.]+)"', b)]
        self.assertEqual((min(xs), max(xs), min(zs), max(zs)), (130.0, 170.0, 0.0, 60.0), "turned 90°, twice the size, on the bed")
        cfg = zipfile.ZipFile(d / "o.3mf").read("Metadata/model_settings.config").decode()
        self.assertEqual(cfg.count("<model_instance>"), 2)
        self.assertIn('key="extruder" value="2"', cfg)


class SplitTests(unittest.TestCase):
    def test_oversized_box_becomes_closed_pieces_with_dowels(self):
        import collections
        import re
        import struct
        import tempfile
        from pathlib import Path
        import zipfile
        from pathlib import Path
        from makerslice_web.cloud import meshcut
        d = Path(tempfile.mkdtemp())
        sx, sy, sz = 400, 100, 50
        v = [(0, 0, 0), (sx, 0, 0), (sx, sy, 0), (0, sy, 0), (0, 0, sz), (sx, 0, sz), (sx, sy, sz), (0, sy, sz)]
        f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
        with open(d / "b.stl", "wb") as o:
            o.write(b" " * 80 + struct.pack("<I", len(f)))
            for a, b, c in f:
                o.write(struct.pack("<12fH", 0, 0, 0, *v[a], *v[b], *v[c], 0))
        r = meshcut.run({"input": str(d / "b.stl"), "format": "stl", "bed": [270, 270, 270], "outDir": str(d), "name": "B", "head": 0})
        self.assertEqual((r["pieces"], len(r["plates"])), (2, 1), "400 mm → two pieces, both on one plate")
        self.assertGreaterEqual(r["pins"], 1)
        z = zipfile.ZipFile(r["plates"][0]["file"])
        model, cfg = z.read("3D/3dmodel.model").decode(), z.read("Metadata/model_settings.config").decode()
        self.assertIn('subtype="negative_part"', cfg, "dowel holes are negative parts")
        for om in re.finditer(r'<object id="(\d+)" type="model">\s*<mesh>(.*?)</mesh>', model, re.S):
            e = collections.Counter()
            for a, b, c in re.findall(r'v1="(\d+)" v2="(\d+)" v3="(\d+)"', om.group(2)):
                for x in ((a, b), (b, c), (c, a)):
                    e[tuple(sorted(x))] += 1
            self.assertTrue(all(k == 2 for k in e.values()), f"object {om.group(1)} must be closed")


class ExcludeObjectTests(unittest.TestCase):
    def test_objects_of_the_running_print(self):
        from makerslice_web.status import PrinterStatus
        s = PrinterStatus().apply_moonraker({"exclude_object": {
            "objects": [{"name": "Teil_id_0_copy_0", "center": [50, 60], "polygon": [[40, 50], [60, 50], [60, 70], [40, 70]]},
                        {"name": "Teil_id_1_copy_0", "center": [150, 60], "polygon": [[140, 50], [160, 50], [160, 70]]}],
            "excluded_objects": ["Teil_id_1_copy_0"], "current_object": "Teil_id_0_copy_0"}})
        j = s.to_json()
        self.assertEqual([o["name"] for o in j["objects"]], ["Teil_id_0_copy_0", "Teil_id_1_copy_0"])
        self.assertEqual(j["excludedObjects"], ["Teil_id_1_copy_0"])
        self.assertEqual(j["currentObject"], "Teil_id_0_copy_0")
        self.assertEqual(j["objects"][0]["center"], [50.0, 60.0])


class RemapExtruderTests(unittest.TestCase):
    def test_remap_streams_and_keeps_compression(self):
        import tempfile
        from pathlib import Path
        import zipfile
        from makerslice_web.cloud import jobs
        d = Path(tempfile.mkdtemp())
        src, out = d / "a.3mf", d / "b.3mf"
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("3D/3dmodel.model", "<vertex x=\"0\" y=\"0\" z=\"0\"/>\n" * 20000)
            z.writestr("Metadata/model_settings.config", '<metadata key="extruder" value="2"/>')
        jobs.remap_extruders(src, out, [0, 3])
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.getinfo("3D/3dmodel.model").compress_type, zipfile.ZIP_DEFLATED)
            self.assertIn(b'value="4"', z.read("Metadata/model_settings.config"))


class PartHintTests(unittest.TestCase):
    def test_material_and_colour_from_part_names(self):
        from makerslice_web.library.store import part_hints
        cfg = b'''<config><object id="3"><part id="1" subtype="normal_part"><metadata key="name" value="Schwarz PETG"/>
<metadata key="extruder" value="1"/></part><part id="2" subtype="normal_part"><metadata key="name" value="Glow PLA"/>
<metadata key="extruder" value="3"/></part><part id="4"><metadata key="name" value="Teil 7"/>
<metadata key="extruder" value="2"/></part></object></config>'''
        h = part_hints(cfg)
        self.assertEqual(h[1], {"type": "PETG", "color": "#1A1A1A"})
        self.assertEqual(h[3], {"type": "PLA-Glow", "color": None})
        self.assertNotIn(2, h, "a name without material or colour gives no hint")


class OnBedTests(unittest.TestCase):
    def test_keep_layout_only_when_on_the_bed(self):
        import tempfile
        import zipfile
        from pathlib import Path
        from makerslice_web.cloud.jobs import on_bed
        d = Path(tempfile.mkdtemp())

        def mk(name, pts, extra=None):
            p = d / name
            with zipfile.ZipFile(p, "w") as z:
                z.writestr("3D/3dmodel.model", "".join(f'<vertex x="{x}" y="{y}" z="0"/>\n' for x, y in pts))
                for k, v in (extra or {}).items():
                    z.writestr(k, v)
            return p
        self.assertTrue(on_bed(mk("a.3mf", [(10, 10), (260, 250)]), (270.0, 270.0)))
        self.assertFalse(on_bed(mk("b.3mf", [(-14, -15), (14, 15)]), (270.0, 270.0)), "OpenSCAD: around 0/0")
        self.assertFalse(on_bed(mk("c.3mf", [(10, 10)], {"Metadata/project_settings.config": "{}"}), (270.0, 270.0)),
                         "projects are left to Orca")


class ProjectProcessTests(unittest.TestCase):
    def test_project_settings_offered_only_when_different(self):
        from makerslice_web.library.store import project_process
        pp = project_process({"layer_height": "0.08", "wall_loops": "4", "sparse_infill_density": "25%",
                              "sparse_infill_pattern": "gyroid", "enable_support": "1", "support_on_build_plate_only": "0",
                              "ironing_type": "top", "fuzzy_skin": "none", "seam_position": "aligned", "top_shell_layers": "9"})
        self.assertEqual((pp["layerHeight"], pp["wallLoops"], pp["infillDensity"], pp["infillPattern"], pp["support"]),
                         (0.08, 4, 25, "gyroid", "everywhere"))
        self.assertEqual(pp["options"], {"ironing_type": "top", "top_shell_layers": "9"},
                         "U1 defaults (aligned seam) and off values (no fuzzy skin) are not offered")
        self.assertIsNone(project_process({"filament_type": ["PLA"]}))
