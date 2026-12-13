"""Brand filaments and the loaded filament per head (filaments.py): catalog, sync with the printer, U1 command."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import support  # noqa: F401 – import path

from makerslice_web.errors import ApiError
from makerslice_web.filaments import CATALOG, LoadedStore, expected_report, u1_filament_gcode
from makerslice_web.status import AceSlot, LoadedFilament, MultiACE


def status(fils, ace_slots=None):
    ace = MultiACE("multi", [], ace_slots, False) if ace_slots is not None else None
    return NS(filaments=fils, ace=ace, is_active=False, state="standby")


class CatalogTests(unittest.TestCase):
    def test_catalog_has_brands_for_the_u1_and_values_for_the_slicer(self):
        items = CATALOG.items()
        self.assertGreater(len(items), 250)
        self.assertGreater(len({x["vendor"] for x in items}), 20)
        e = CATALOG.match("snapmakerU1", "Snapmaker", "PLA", "Glow")
        self.assertEqual((e["vendor"], e["material"], e["subType"]), ("Snapmaker", "PLA-Glow", "Glow"))
        self.assertIsNone(CATALOG.match("snapmakerU1", "Generic", "PETG", "Basic"), "no brand: generic values")
        o = CATALOG.overrides(e)
        self.assertEqual(o["nozzle_temperature"], str(e["nozzle"]))
        self.assertIn("filament_max_volumetric_speed", o)
        self.assertNotIn("pressure_advance", o, "PA stays with the printer / calibration")
        self.assertIsNone(CATALOG.get(e["id"], "bambuP1S"), "only for the printers it is made for")

    def test_u1_command_quotes_names_with_spaces(self):
        e = next(x for x in CATALOG.items() if " " in x["vendor"] and "snapmakerU1" in x["printers"])
        store = LoadedStore(Path(tempfile.mkdtemp()) / "l.json", CATALOG)
        entry = store.entry_for("snapmakerU1", e, material=None, color="#1A2B3C", source="web")
        cmd = u1_filament_gcode(2, entry)
        self.assertIn(f'VENDOR="{e["vendor"]}"', cmd)
        self.assertTrue(cmd.startswith("SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=2 "))
        self.assertTrue(cmd.endswith("FILAMENT_COLOR_RGBA=1A2B3CFF"))


class SyncTests(unittest.TestCase):
    def test_touchscreen_change_runout_and_own_choice(self):
        with tempfile.TemporaryDirectory() as d:
            store = LoadedStore(Path(d) / "loaded.json", CATALOG)
            fils = [LoadedFilament(True, "Generic", "PETG", "Basic", "#000000"),
                    LoadedFilament(True, "Snapmaker", "ASA", "Basic", "#FFFFFF"),
                    LoadedFilament(True, "Generic", "PETG", "Basic", "#000000"),
                    LoadedFilament(True, "Snapmaker", "PLA", "Glow", "#F8F81C")]
            slots = [AceSlot(0, True), AceSlot(1, True), AceSlot(2, True), AceSlot(3, True)]
            self.assertTrue(store.sync("p", "snapmakerU1", status(fils, slots)))
            got = store.get("p")
            self.assertEqual((got[0]["vendor"], got[0]["material"], got[0]["id"]), ("Generic", "PETG", None))
            self.assertEqual((got[3]["vendor"], got[3]["material"]), ("Snapmaker", "PLA-Glow"))
            self.assertFalse(store.sync("p", "snapmakerU1", status(fils, slots)), "nothing changed")
            # head 3 ran out: multiACE has no filament in it, the printer still names PETG
            slots[2] = None
            store.sync("p", "snapmakerU1", status(fils, slots))
            self.assertTrue(store.get("p")[2]["empty"])
            self.assertEqual(store.get("p")[2]["material"], "PETG", "what it was stays visible")
            # chosen on the website and written to the printer: the next report is that choice, nothing flips back
            e = CATALOG.match("snapmakerU1", "Snapmaker", "PLA", "Matte")
            entry = store.entry_for("snapmakerU1", e, material=None, color="#336699", source="web")
            store.choose("p", 1, entry, expected_report(entry, True))
            fils[1] = LoadedFilament(True, "Snapmaker", e["printerType"], e["subType"], "#336699")
            self.assertFalse(store.sync("p", "snapmakerU1", status(fils, slots)))
            self.assertEqual(store.get("p")[1]["id"], e["id"])
            # then changed on the touchscreen
            fils[1] = LoadedFilament(True, "Bambu", "PETG", "HF", "#FF0000")
            self.assertTrue(store.sync("p", "snapmakerU1", status(fils, slots)))
            b = store.get("p")[1]
            self.assertEqual((b["vendor"], b["material"], b["color"], b["source"]), ("Bambu", "PETG", "#FF0000", "printer"))
            again = LoadedStore(Path(d) / "loaded.json", CATALOG)
            self.assertEqual(again.get("p")[1]["vendor"], "Bambu", "kept on disk")


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_filament_command_writes_the_u1_and_stores_the_choice(self):
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                             allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            sent = []

            async def gcode(script, timeout=10):
                sent.append(script)
            st = status([LoadedFilament(True, "Generic", "PLA", "Basic", "#FFFFFF")] * 4)
            rt = NS(conn=NS(id="p1", model="snapmakerU1"), status=st, driver=NS(run_gcode=gcode))
            e = CATALOG.match("snapmakerU1", "Snapmaker", "PETG", "HF") or next(
                x for x in CATALOG.items() if x["material"] == "PETG" and "snapmakerU1" in x["printers"])
            title, text, action = hub._plan_filament(rt, {"command": "filament", "head": 1, "id": e["id"],
                                                          "color": "#112233", "grams": 1000, "size": 1000})
            await action(rt.driver)
            self.assertTrue(sent[0].startswith("SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=1 "))
            self.assertEqual(hub.loaded.get("p1")[1]["id"], e["id"])
            self.assertEqual(hub.spools.get("p1")[1]["grams"], 1000.0, "new roll counted")
            with self.assertRaises(ApiError):
                hub._plan_filament(rt, {"head": 1, "id": "gibt-es-nicht", "color": "#112233"})
            st.is_active, st.state = True, "printing"
            with self.assertRaises(ApiError) as err:
                hub._plan_filament(rt, {"head": 1, "material": "PLA", "color": "#112233"})
            self.assertEqual(err.exception.status, 409)

            async def refuse(script, timeout=10):
                from makerslice_web.errors import PrinterError
                raise PrinterError("[print_task_config] filament_config, official filament, not configurable!")
            st.is_active, st.state = False, "standby"
            rt.driver = NS(run_gcode=refuse)
            _, _, action = hub._plan_filament(rt, {"head": 0, "material": "PLA", "color": "#112233"})
            with self.assertRaises(ApiError) as err:
                await action(rt.driver)
            self.assertEqual(err.exception.code, "rfid_spool")


if __name__ == "__main__":
    unittest.main()
