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
        self.assertEqual(plans.plan("flow", "ASA")["process"]["brim_width"], "8", "warp-prone: wide brim")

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
        from makerslice_web.calibration.store import CalibrationStore
        with tempfile.TemporaryDirectory() as d:
            s = CalibrationStore(Path(d))
            s.put("snapmakerU1", "PETG HF", "temperature", 250)
            s.put("snapmakerU1", "PETG", "flow", 0.96)
            s.put("snapmakerU1", "PETG", "pressureAdvance", 0.035)
            again = CalibrationStore(Path(d))
            again.load()
            self.assertEqual(again.overrides("snapmakerU1", "PETG"),
                             {"nozzle_temperature": "250", "nozzle_temperature_initial_layer": "250",
                              "filament_flow_ratio": "0.96", "pressure_advance": "0.035", "enable_pressure_advance": "1"})
            self.assertEqual(again.overrides("kobraS1", "PETG"), {})
            again.remove("snapmakerU1", "PETG", "flow")
            self.assertNotIn("flow", again.get("snapmakerU1", "PETG"))
            with self.assertRaises(ValueError):
                s.put("snapmakerU1", "PLA", "fire", 1)
