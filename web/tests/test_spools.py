import tempfile
import unittest
from pathlib import Path

from makerslice_web.spools import SpoolStore, needs_from_header


class SpoolTests(unittest.TestCase):
    def test_count_down_once_per_print_and_warn(self):
        with tempfile.TemporaryDirectory() as d:
            st = SpoolStore(Path(d) / "spools.json")
            self.assertEqual(st.get("p"), [None] * 4)
            st.set("p", 0, 1000)
            st.set("p", 3, 10)
            taken = st.take("p", "a.gcode|300|complete", [77.15, 0.0, 0.0, 4.5], 1.0)
            self.assertEqual(taken, [(0, 77.2, 922.8), (3, 4.5, 5.5)])
            self.assertEqual(st.take("p", "a.gcode|300|complete", [77.15, 0, 0, 4.5], 1.0), [], "same print only once")
            st.take("p", "b.gcode|10|cancelled", [100.0, 0, 0, 0], 0.25)
            self.assertEqual(st.get("p")[0]["grams"], 897.8, "cancelled: up to its progress")
            again = SpoolStore(Path(d) / "spools.json")
            self.assertEqual(again.get("p")[0]["grams"], 897.8, "kept on disk")
            w = st.warnings("p", [50.0, 0.0, 0.0, 6.0], ["PETG-BASIC", None, "PETG-BASIC", "PLA-GLOW"])
            self.assertEqual(len(w), 1)
            self.assertTrue(w[0].startswith("Kopf 4: braucht ≈ 6 g, auf der Rolle sind noch ≈ 6 g"), w[0])
            st.set("p", 3, 2)
            w = st.warnings("p", [900.0, 0, 0, 4.5], ["PETG-BASIC", None, "PETG-BASIC", "PLA-GLOW"])
            self.assertIn("Kopf 3 hat dasselbe Material", w[0])
            self.assertEqual(st.warnings("p", [5.0, 0, 0, 0]), [], "enough")
            # one spool (Kobra S1 with Rinkhals): no head to switch to
            self.assertEqual(st.warnings("p", [29.67], ["PETG-"], single=True), [])
            self.assertEqual(st.warnings("p", [850.0], ["PETG-"], single=True),
                             ["Braucht ≈ 850 g, auf der Rolle sind noch ≈ 898 g – vor dem Start eine neue Rolle einlegen."])
            st.set("p", 3, None)
            self.assertIsNone(st.get("p")[3])
            st.set("p", 1, 230)
            self.assertEqual(st.get("p")[1]["size"], 250.0, "next usual roll size")
            st.set("p", 1, 1050, 1100)
            self.assertEqual(st.get("p")[1]["size"], 1100.0)

    def test_running_print_counts_per_head_and_follows_a_spool_switch(self):
        """U1 test plate 2026-12-13: T0 (PETG) printed on head 3 until its spool ran out, then on head 1."""
        with tempfile.TemporaryDirectory() as d:
            st = SpoolStore(Path(d) / "spools.json")
            st.set("p", 0, 600)
            st.set("p", 2, 100)
            st.set("p", 3, 700)
            grams = [300.0, 0.0, 0.0, 20.0]
            st.track("p", "plate.gcode", grams, 0.0, [2, 1, 2, 3], [0, 1, 2, 3])
            st.track("p", "plate.gcode", grams, 0.25, [2, 1, 2, 3], [0, 1, 2, 3])
            self.assertEqual(st.live("p"), {"used": [0.0, 0.0, 75.0, 5.0], "empty": []})
            # head 3 ran out, head 1 took over
            st.track("p", "plate.gcode", grams, 0.5, [0, 1, 0, 3], [0, 1, 0, 3])
            self.assertEqual(st.live("p"), {"used": [75.0, 0.0, 75.0, 10.0], "empty": [2]})
            again = SpoolStore(Path(d) / "spools.json")
            self.assertEqual(again.live("p")["empty"], [2], "kept across a restart")
            used, empty = st.finish("p", "plate.gcode", True)
            self.assertEqual([round(x, 1) for x in used], [225.0, 0.0, 75.0, 20.0], "rest after the last poll on the heads printing")
            taken = st.take("p", "plate.gcode|600|complete", used, 1.0, empty)
            self.assertEqual(taken, [(0, 225.0, 375.0), (2, 100.0, 0.0), (3, 20.0, 680.0)], "run-out head: all it had")
            self.assertIsNone(st.live("p"))
            self.assertIsNone(st.finish("p", "plate.gcode", True))

    def test_first_seen_mid_print_gives_a_run_out_head_what_it_had(self):
        with tempfile.TemporaryDirectory() as d:
            st = SpoolStore(Path(d) / "spools.json")
            st.set("p", 0, 600)
            st.set("p", 2, 100)
            st.track("p", "plate.gcode", [300.0, 0, 0, 0], 0.6, [0, 1, 0, 3], [0, 1, 0, 3])
            self.assertEqual(st.live("p"), {"used": [80.0, 0.0, 100.0, 0.0], "empty": [2]})
            # another file (or the same one started again) starts a new count
            st.track("p", "plate.gcode", [300.0, 0, 0, 0], 0.01, [0, 1, 2, 3], [0, 1, 2, 3])
            self.assertEqual(st.live("p")["used"], [3.0, 0.0, 0.0, 0.0])
            self.assertIsNone(st.finish("p", "other.gcode", False), "not the tracked print")

    def test_needs_from_orca_header(self):
        with tempfile.TemporaryDirectory() as d:
            g = Path(d) / "x.gcode"
            g.write_text("; HEADER\n; filament used [mm] = 1,2\n; filament used [g] = 76.82, 0.00, 0.00, 4.81\nG1 X1\n" + "G1 X2\n" * 30000)
            self.assertEqual(needs_from_header(g), [76.82, 0.0, 0.0, 4.81])
            g.write_text("G1 X1\n" * 30000 + "; total filament used [g] = 12.5\n")
            self.assertEqual(needs_from_header(g), [12.5])
            g.write_text("G1\n")
            self.assertIsNone(needs_from_header(g))


if __name__ == "__main__":
    unittest.main()


class CostTests(unittest.TestCase):
    def test_cost_from_grams_and_prices(self):
        with tempfile.TemporaryDirectory() as d:
            st = SpoolStore(Path(d) / "spools.json")
            mats = ["PETG", None, None, "PLA-Glow"]
            self.assertEqual(st.cost("p", [100.0, 0, 0, 10.0], mats), 2.35, "100 g PETG à 20 € + 10 g Glow à 35 €")
            st.set_price("p", 0, 30.0)
            self.assertEqual(st.cost("p", [100.0, 0, 0, 10.0], mats), 3.35)
            self.assertEqual(st.get("p")[0], {"price": 30.0, "grams": None}, "price without counted fill level")
            self.assertEqual(st.warnings("p", [5000.0, 0, 0, 0]), [], "no fill level → no warning")
            self.assertIsNone(st.cost("p", [0, 0, 0, 0], mats))


class MaintenanceTests(unittest.TestCase):
    def test_wear_and_reminders(self):
        from makerslice_web.maintenance import Maintenance
        with tempfile.TemporaryDirectory() as d:
            m = Maintenance(Path(d) / "m.json")
            self.assertEqual(m.items("p"), [])
            for _ in range(8):
                m.add_print("p", [100.0, 0, 0, 40.0], ["PETG-Basic", None, None, "PLA-Glow"])
            items = {x["id"]: x for x in m.items("p", hardened=[])}
            self.assertTrue(items["nozzle3"]["due"], "320 g glow through a normal nozzle")
            self.assertFalse(items["nozzle0"]["due"])
            self.assertTrue(items["clean"]["due"], "8 prints since cleaning")
            self.assertFalse({x["id"]: x for x in m.items("p", hardened=[3])}["nozzle3"]["due"], "hardened lasts")
            m.done("p", "clean")
            m.done("p", "nozzle", 3)
            items = {x["id"]: x for x in Maintenance(Path(d) / "m.json").items("p")}
            self.assertFalse(items["clean"]["due"])
            self.assertNotIn("nozzle3", items, "counter reset")
