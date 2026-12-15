"""Print costs (costs.py, API.md 5.6): the math with its rounding and Richtwerte, costs.json (0600, cap, bad values),
the monthly sums, matching to the printer history and the hub's print end."""
import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import support  # noqa: F401 – import path

from makerslice_web import costs
from makerslice_web.costs import CostStore, breakdown, default_watts, describe, price_text
from makerslice_web.gcodecheck import scan_file


class MathTests(unittest.TestCase):
    def test_breakdown_rounding_and_per_part(self):
        # 74.5 g at 20 €/kg = 1.49 € + 7 h × 150 W = 1.05 kWh × 0.35 € = 0.3675 → 0.37 €; 23 parts → 0.08 € each
        c = breakdown(1.49, 7 * 3600, 150, 0.35, parts=23)
        self.assertEqual(c, {"total": 1.86, "material": 1.49, "electricity": 0.37, "kWh": 1.05, "watts": 150,
                             "kwhPrice": 0.35, "hours": 7.0, "parts": 23, "perPart": 0.08})
        self.assertEqual(describe(c), "1,86 € (Material 1,49 € + Strom 0,37 €)")
        # the total is the sum of the rounded parts (the page adds up): 0.004 + 0.004 would round to 0.01
        c = breakdown(0.004, 3600 * 0.004 / 0.35 / 0.15, 150, 0.35)
        self.assertEqual((c["material"], c["electricity"], c["total"]), (0.0, 0.0, 0.0))
        self.assertNotIn("perPart", breakdown(1.0, 60, 150, 0.35, parts=1), "one object: no per-part cost")
        self.assertNotIn("perPart", breakdown(1.0, 60, 150, 0.35, parts=None))

    def test_unknown_parts(self):
        only_power = breakdown(None, 2 * 3600, 120, 0.40)
        self.assertEqual((only_power["material"], only_power["kWh"], only_power["electricity"], only_power["total"]),
                         (None, 0.24, 0.1, 0.1))
        self.assertEqual(describe(only_power), "0,10 € (Strom 0,10 €)")
        only_material = breakdown(2.346, None, 120, 0.40)
        self.assertEqual((only_material["electricity"], only_material["kWh"], only_material["hours"], only_material["total"]),
                         (None, None, None, 2.35))
        self.assertEqual(breakdown(1.0, 0, 120, 0.4)["electricity"], None, "no time → no electricity")
        self.assertIsNone(breakdown(None, None, 120, 0.4))
        self.assertIsNone(breakdown(None, 0, 120, 0.4))

    def test_richtwerte(self):
        self.assertEqual([default_watts(m) for m in ("snapmakerU1", "kobraS1", "bambuP1S", "bambuA1", "elegoo", None)],
                         [150, 120, 110, 110, 120, 120])
        self.assertEqual(costs.KWH_PRICE, 0.35)
        self.assertEqual([price_text(p) for p in (0.35, 0.3215, 1.0, 0.301)], ["0,35", "0,3215", "1,00", "0,301"])


class StoreTests(unittest.TestCase):
    def test_settings_defaults_persist_and_bad_file_values(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "costs.json"
            st = CostStore(path)
            self.assertEqual(st.settings("p1", "snapmakerU1"), {"watts": 150.0, "wattsDefault": True, "wattsTypical": 150,
                                                                "kwhPrice": 0.35, "kwhPriceDefault": True, "kwhPriceTypical": 0.35})
            st.set_watts("p1", 182.25)
            st.set_kwh_price(0.32154)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            again = CostStore(path)
            self.assertEqual(again.settings("p1", "snapmakerU1")["watts"], 182.2)
            self.assertEqual(again.settings("p2", "bambuA1")["watts"], 110.0, "other printer: its Richtwert")
            self.assertEqual((again.price(), again.settings("p1", None)["kwhPriceDefault"]), (0.3215, False))
            again.set_watts("p1", None)
            again.set_kwh_price(None)
            self.assertEqual(CostStore(path).settings("p1", "kobraS1"), {"watts": 120.0, "wattsDefault": True, "wattsTypical": 120,
                                                                         "kwhPrice": 0.35, "kwhPriceDefault": True, "kwhPriceTypical": 0.35})
            # a hand-edited or broken file never brings in values outside the limits
            path.write_text(json.dumps({"kwhPrice": 9, "watts": {"p1": 5, "p2": 300, "p3": True}, "entries": [{"x": 1}, "y"]}))
            bad = CostStore(path)
            self.assertEqual((bad.kwh_price, bad.watts, bad.entries), (None, {"p2": 300.0}, []))
            path.write_text("{kaputt")
            self.assertEqual(CostStore(path).entries, [])
            # valid JSON with wrong types never stops the server or breaks the history and the sums
            for raw in ({"watts": [1], "entries": 5}, {"watts": "x", "entries": {"a": 1}}, [1, 2]):
                path.write_text(json.dumps(raw))
                self.assertEqual((CostStore(path).watts, CostStore(path).entries), ({}, []), raw)
            path.write_text(json.dumps({"entries": [{"file": "a", "end": float("nan"), "total": 1.0},
                                                    {"file": "b", "end": 500_000, "total": "x"},
                                                    {"file": "c", "end": 500_000, "total": 1.0, "material": None},
                                                    {"file": "d", "end": 500_000, "total": 1.0, "kWh": float("inf")}]}))
            ok = CostStore(path)
            self.assertEqual([e["file"] for e in ok.entries], ["c"])
            self.assertEqual(ok.summary(now=500_000)["month"]["total"], 1.0)

    def test_record_once_capped_and_estimate(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(costs, "MAX_ENTRIES", 5):
            path = Path(d) / "costs.json"
            st = CostStore(path)
            st.set_watts("p1", 200)
            # 1 h × 200 W = 0.2 kWh × 0.35 € = 0.07 €
            e = st.record("p1", "snapmakerU1", "a.gcode", "complete", 3600, [80.0, 0, 0, 0.04], 1.6, key="a|60|complete", now=1_000_000)
            self.assertEqual({k: e[k] for k in ("file", "status", "start", "end", "seconds", "grams", "material", "kWh", "electricity", "total")},
                             {"file": "a.gcode", "status": "completed", "start": 996_400, "end": 1_000_000, "seconds": 3600,
                              "grams": [80.0, 0.0, 0.0, 0.0], "material": 1.6, "kWh": 0.2, "electricity": 0.07, "total": 1.67})
            self.assertIsNone(st.record("p1", "snapmakerU1", "a.gcode", "complete", 3600, None, 1.6, key="a|60|complete",
                                        now=1_000_090), "the same end noticed twice: once")
            # a reprint of the same plate a day later has the same key (same file, minutes, state) – a print of its own
            again = st.record("p1", "snapmakerU1", "a.gcode", "complete", 3610, None, 1.6, key="a|60|complete", now=1_086_400)
            self.assertEqual((again["end"], len(st.entries)), (1_086_400, 2))
            self.assertIsNone(st.record("p1", "snapmakerU1", "x.gcode", "error", 0, None, None, key="x"), "nothing known")
            # cancelled during heat-up: 3 min × 200 W = 0.01 kWh × 0.35 € < 1 ct – no entry, not counted in the month
            self.assertIsNone(st.record("p1", "snapmakerU1", "h.gcode", "cancelled", 180, [0.0, 0, 0, 0], 0.0, key="h"))
            self.assertEqual(len(st.entries), 2)
            for k in range(7):
                st.record("p1", "snapmakerU1", f"{k}.gcode", "cancelled", 3600, None, None, key=f"k{k}")
            self.assertEqual([x["file"] for x in st.entries], ["2.gcode", "3.gcode", "4.gcode", "5.gcode", "6.gcode"], "oldest dropped")
            self.assertEqual(len(CostStore(path).entries), 5, "kept on disk")
            self.assertEqual(st.estimate("p1", "snapmakerU1", 1.0, 3600, 2)["perPart"], 0.54, "1 € + 0.2 kWh × 0.35 € = 1.07 €")
            self.assertEqual(st.estimate(None, "kobraS1", None, 3600)["electricity"], 0.04, "no printer: the model's Richtwert")

    def test_monthly_summary_and_year_change(self):
        with tempfile.TemporaryDirectory() as d:
            st = CostStore(Path(d) / "costs.json")
            ts = lambda *a: datetime(*a).timestamp()   # noqa: E731
            for when, total, mat, elec, pid in ((ts(2026, 12, 1, 0, 30), 1.86, 1.49, 0.37, "p1"), (ts(2026, 12, 15), 0.5, None, 0.5, "p1"),
                                                (ts(2026, 12, 10), 3.0, 2.0, 1.0, "p2"), (ts(2026, 11, 30, 23, 50), 2.0, 1.5, 0.5, "p1"),
                                                (ts(2026, 10, 5), 9.0, 8.0, 1.0, "p1")):
                st.entries.append({"printerId": pid, "file": "f", "start": when - 60, "end": when, "total": total,
                                   "material": mat, "electricity": elec, "kWh": elec / 0.35})
            s = st.summary("p1", now=ts(2026, 12, 16, 12))
            self.assertEqual(s["month"], {"label": "Dezember", "year": 2026, "month": 12, "count": 2, "total": 2.36,
                                          "material": 1.49, "electricity": 0.87, "kWh": 2.49})
            self.assertEqual({k: s["previous"][k] for k in ("label", "count", "total")}, {"label": "November", "count": 1, "total": 2.0})
            self.assertEqual(st.summary(now=ts(2026, 12, 16))["month"]["count"], 3, "all printers")
            jan = st.summary("p1", now=ts(2027, 1, 3))
            self.assertEqual((jan["month"]["label"], jan["month"]["count"], jan["previous"]["label"], jan["previous"]["year"],
                              jan["previous"]["total"]), ("Januar", 0, "Dezember", 2026, 2.36))

    def test_history_rows_get_the_nearest_logged_print(self):
        with tempfile.TemporaryDirectory() as d:
            st = CostStore(Path(d) / "costs.json")
            st.record("p1", "snapmakerU1", "plate.gcode", "complete", 3600, None, 1.0, key="a", now=10_000)
            st.record("p1", "snapmakerU1", "plate.gcode", "complete", 3600, None, 2.0, key="b", now=50_000)
            st.record("p2", "snapmakerU1", "plate.gcode", "complete", 3600, None, 3.0, key="c", now=90_000)
            jobs = [{"file": "plate.gcode", "start": 86_000, "end": 89_990},      # only p2 printed then
                    {"file": "plate.gcode", "start": 46_500, "end": 50_030},
                    {"file": "plate.gcode", "start": 6_300, "end": 10_600},       # 10 min after the logged end
                    {"file": "plate.gcode", "start": 6_400, "end": 10_010},       # the nearer one wins
                    {"file": "plate.gcode", "start": 46_400, "end": None}]        # running: no cost yet
            st.attach("p1", jobs)
            self.assertEqual([j["cost"]["material"] if j["cost"] else None for j in jobs], [None, 2.0, None, 1.0, None])


class HubTests(unittest.IsolatedAsyncioTestCase):
    def hub(self, d):
        from makerslice_web.hub import PrinterHub
        log = []
        hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: log.append(a), entries=[]),
                         allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
        return hub, log

    @staticmethod
    def runtime(hub, **conn):
        """A real Runtime (status changes through _received) whose driver never reaches a printer."""
        from makerslice_web.hub import Runtime
        from makerslice_web.models import PrinterConnection
        rt = Runtime(hub, PrinterConnection(**conn))
        rt.driver = NS()
        return rt

    @staticmethod
    async def settle(hub):
        while hub._long_tasks:
            await asyncio.gather(*list(hub._long_tasks))

    def rt(self, grams=None):
        async def file_grams(name):
            return grams
        fil = [NS(present=True, type="PETG", subType="Basic"), NS(present=False, type=None, subType=None),
               NS(present=False, type=None, subType=None), NS(present=True, type="PLA", subType="Glow")]
        rt = NS(conn=NS(id="p1", name="U1", model="snapmakerU1"), status=NS(filaments=fil),
                driver=NS(file_grams=file_grams) if grams is not None else NS())
        rt.emit = lambda: None
        return rt

    async def test_print_end_logs_used_grams_and_real_duration(self):
        with tempfile.TemporaryDirectory() as d:
            hub, log = self.hub(d)
            hub.costs.set_kwh_price(0.40)
            hub.spools.set_price("p1", 3, 30.0)
            rt = self.rt([100.0, 0, 0, 20.0])
            # cancelled at half: 50 g PETG à 20 € + 10 g glow at the head's own 30 €/kg; 2 h × 150 W × 0.40 €
            await hub.take_spools(rt, "plate.gcode", 0.5, "plate.gcode|120|cancelled", "cancelled", 7200.0)
            e = hub.costs.entries[-1]
            self.assertEqual({k: e[k] for k in ("status", "grams", "material", "kWh", "electricity", "total", "seconds")},
                             {"status": "cancelled", "grams": [50.0, 0.0, 0.0, 10.0], "material": 1.3, "kWh": 0.3,
                              "electricity": 0.12, "total": 1.42, "seconds": 7200})
            self.assertEqual(log[-1][1], "Druckkosten ≈ 1,42 € (Material 1,30 € + Strom 0,12 €)")
            await hub.take_spools(rt, "plate.gcode", 0.5, "plate.gcode|120|cancelled", "cancelled", 7200.0)
            self.assertEqual(len(hub.costs.entries), 1, "same print only once")
            # a printer without grams per file (Bambu): electricity only
            other = self.rt()
            await hub.take_spools(other, "b.3mf", 1.0, "b.3mf|60|complete", "complete", 3600.0)
            self.assertEqual((hub.costs.entries[-1]["material"], hub.costs.entries[-1]["total"]), (None, 0.06))
            # without a state (older callers) nothing is logged
            await hub.take_spools(rt, "c.gcode", 1.0, "c.gcode|1|complete")
            self.assertEqual(len(hub.costs.entries), 2)

    async def test_bambu_print_end_uses_the_hubs_clock(self):
        # Bambu reports no print time: RUNNING → FINISH through the real status path, 2 h by the hub's clock
        from makerslice_web.status import PrinterStatus
        with tempfile.TemporaryDirectory() as d:
            hub, log = self.hub(d)
            rt = self.runtime(hub, id="b1", name="P1S", host="192.168.1.50", model="bambuP1S", kind="bambuLAN",
                              serial="01P00A000000000", apiKey="12345678")
            s = PrinterStatus()
            with mock.patch.object(time, "time", return_value=1_000_000.0):
                rt._received(s.apply_bambu({"gcode_state": "IDLE"}).clone())
                rt._received(s.apply_bambu({"gcode_state": "RUNNING", "mc_percent": 1, "subtask_name": "box"}).clone())
            self.assertEqual(rt.status.printDuration, 0.0, "Bambu: no print time from the printer")
            with mock.patch.object(time, "time", return_value=1_000_000.0 + 2 * 3600):
                rt._received(s.apply_bambu({"gcode_state": "FINISH", "mc_percent": 100}).clone())
                await self.settle(hub)
            e = hub.costs.entries[-1]
            # 2 h × 110 W (Bambu Richtwert) = 0.22 kWh × 0.35 € = 0.077 → 0.08 €
            self.assertEqual({k: e[k] for k in ("printerId", "file", "status", "start", "end", "seconds", "material", "kWh", "total")},
                             {"printerId": "b1", "file": "box", "status": "completed", "start": 1_000_000, "end": 1_007_200,
                              "seconds": 7200, "material": None, "kWh": 0.22, "total": 0.08})
            self.assertEqual(log[-1][1], "Druckkosten ≈ 0,08 € (Strom 0,08 €)")

    async def test_klipper_busy_time_and_end_while_out_of_reach(self):
        # electricity with total_duration (heat-up and pauses); the printer was out of reach when it ended: the end is
        # the last poll that saw it printing plus the busy time it still reports, not when the hub saw it again
        from makerslice_web.status import PrinterStatus

        def ps(state, printed, busy):
            return PrinterStatus().apply_moonraker({"print_stats": {"state": state, "filename": "plate.gcode",
                                                                    "print_duration": printed, "total_duration": busy}})
        with tempfile.TemporaryDirectory() as d:
            hub, _ = self.hub(d)
            rt = self.runtime(hub, id="p1", name="U1", host="192.168.1.60", model="snapmakerU1")
            with mock.patch.object(time, "time", return_value=1_000_000.0):
                rt._received(ps("standby", 0, 0))
                rt._received(ps("printing", 3000, 3600))
            with mock.patch.object(time, "time", return_value=1_000_100.0):
                rt._failed("Nicht erreichbar: WLAN weg")
            with mock.patch.object(time, "time", return_value=1_100_000.0):
                rt._received(ps("complete", 3300, 4000))
                await self.settle(hub)
            e = hub.costs.entries[-1]
            # 4000 s × 150 W = 0.167 kWh × 0.35 € = 0.058 → 0.06 €
            self.assertEqual({k: e[k] for k in ("seconds", "end", "start", "kWh", "electricity")},
                             {"seconds": 4000, "end": 1_000_400, "start": 996_400, "kWh": 0.167, "electricity": 0.06})

    async def test_set_costs_validates_everything_first(self):
        from makerslice_web.errors import ApiError
        with tempfile.TemporaryDirectory() as d:
            hub, log = self.hub(d)
            with self.assertRaises(ApiError) as e:
                hub.set_costs({"kwhPrice": 0.3, "printerId": "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", "watts": 100})
            self.assertEqual(e.exception.status, 404)
            self.assertIsNone(hub.costs.kwh_price, "the valid price is not saved alone")
            with self.assertRaises(ApiError) as e:
                hub.set_costs({"kwhPrice": float("nan")})
            self.assertEqual(e.exception.field, "kwhPrice")
            out = hub.set_costs({"kwhPrice": 0.3215})
            self.assertEqual((out["kwhPrice"], out["printers"], log[-1][1]), (0.3215, {}, "Strompreis: 0,3215 €/kWh"))
            self.assertEqual(hub.set_costs({"kwhPrice": None})["kwhPriceDefault"], True)
            self.assertEqual(log[-1][1], "Strompreis: 0,35 €/kWh (Richtwert)")


class ScanTests(unittest.TestCase):
    def test_object_count_from_the_gcode(self):
        with tempfile.TemporaryDirectory() as d:
            g = Path(d) / "x.gcode"
            g.write_text("".join(f"EXCLUDE_OBJECT_DEFINE NAME=k_id_0_copy_{k} CENTER={20 + 40 * k},50 "
                                 f"POLYGON=[[{10 + 40 * k},40],[{30 + 40 * k},40],[{30 + 40 * k},60]]\n" for k in range(4)) + "G1 X1\n")
            self.assertEqual(scan_file(g), ([], 4))
            g.write_text("G1 X1\n")
            self.assertEqual(scan_file(g), ([], None))
            self.assertEqual(scan_file(Path(d) / "missing.gcode"), ([], None))

    def test_an_inlay_on_its_body_is_one_part(self):
        from makerslice_web.gcodecheck import objects, parts
        box = lambda n, x0, y0, x1, y1: (f"EXCLUDE_OBJECT_DEFINE NAME={n} CENTER={(x0 + x1) / 2},{(y0 + y1) / 2} "   # noqa: E731
                                         f"POLYGON=[[{x0},{y0}],[{x1},{y0}],[{x1},{y1}],[{x0},{y1}]]")
        # two glow key rings: body (PETG) + lettering inlay (Glow) each, a full-face inlay of the same size, a third ring
        lines = [box("Ring_PETG_id_0_copy_0", 0, 0, 40, 20), box("Ring_Glow_id_1_copy_0", 5, 5, 35, 15),
                 box("Ring_PETG_id_0_copy_1", 50, 0, 90, 20), box("Ring_Glow_id_1_copy_1", 55, 5, 85, 15),
                 box("Tag_PETG", 0, 50, 30, 70), box("Tag_Glow", 0, 50, 30, 70), box("Ring_PETG_id_0_copy_2", 100, 0, 140, 20)]
        self.assertEqual(parts(objects(lines)), 4)
        with tempfile.TemporaryDirectory() as d:
            g = Path(d) / "x.gcode"
            g.write_text("\n".join(lines) + "\nG1 X1\n")
            self.assertEqual(scan_file(g), ([], 4), "no warning: an inlay over its own body is normal")


if __name__ == "__main__":
    unittest.main()
