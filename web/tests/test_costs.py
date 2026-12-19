"""Print costs (costs.py, API.md 5.6): the math with its rounding and Richtwerte, the calculation (machine, failed
prints, labour, markup, per part), costs.json (0600, cap, bad values, a file from before the calculation), the monthly
sums with the machine, the amortisation, matching to the printer history, the hub's print end and the settings."""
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
from makerslice_web.costs import (CostStore, breakdown, calculation, default_purchase_price, default_watts, describe,
                                  number_text, price_text, setting_text, typical)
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
        # the machine: what the printer cost (Richtwert per model), 5000 print hours, 0.10 € wear per hour
        self.assertEqual([default_purchase_price(m) for m in ("snapmakerU1", "kobraS1", "bambuP1S", "bambuA1", "elegoo", None)],
                         [899, 400, 700, 700, 600, 600])
        self.assertEqual([typical(f) for f in ("lifetimeHours", "wearPerHour", "kwhPrice", "scrapPercent", "labourPerHour",
                                               "setupMinutes", "partMinutes", "markupPercent")],
                         [5000, 0.10, 0.35, 10, 20, 10, 0.5, 30])
        self.assertEqual([number_text(v) for v in (0.5, 10.0, 899.0, 1299.5, 0.125, 1000.0, 12000.0)],
                         ["0,5", "10", "899", "1.299,5", "0,125", "1.000", "12.000"])
        self.assertEqual(setting_text("purchasePrice", 899.0, True), "Anschaffungspreis: 899 € (Richtwert)")
        self.assertEqual([setting_text(f, v, False) for f, v in (("lifetimeHours", 8000.0), ("wearPerHour", 0.1),
                                                                 ("scrapPercent", 5.0), ("labourPerHour", 25.0),
                                                                 ("setupMinutes", 12.5), ("partMinutes", 0.5),
                                                                 ("markupPercent", 30.0), ("watts", 140.0),
                                                                 ("wearPerHour", 0.125), ("purchasePrice", 1299.0),
                                                                 ("lifetimeHours", 100000.0))],
                         ["Lebensdauer: 8.000 Druckstunden", "Verschleiß: 0,10 € je Druckstunde", "Fehldrucke: +5 %",
                          "Arbeitslohn: 25 € pro Stunde", "Rüsten: 12,5 min je Druck", "Handgriffe: 0,5 min je Teil",
                          "Aufschlag: 30 %", "Strom beim Drucken: 140 W",
                          "Verschleiß: 0,125 € je Druckstunde",      # all 3 stored digits, as the panel shows it
                          "Anschaffungspreis: 1.299 €", "Lebensdauer: 100.000 Druckstunden"])
        self.assertEqual((costs.ERRORS["purchasePrice"], costs.ERRORS["lifetimeHours"]),
                         ("Bitte 0 bis 20.000 €.", "Bitte 100 bis 100.000 Druckstunden."))

    def test_money_rounds_half_a_cent_up(self):
        # as on a bill: 4.175 → 4.18 (round() gives 4.17, the float is 4.17499…), also when computed (8.35 × 50 %)
        self.assertEqual([costs.cents(v) for v in (4.175, 8.35 * 50 / 100, 0.125, 2.675, 1.005, 0.004, 1.9586, 0.0)],
                         [4.18, 4.18, 0.13, 2.68, 1.01, 0.0, 1.96, 0.0])
        c = calculation(1.49, 3.36, 7 * 3600, 0.5, {"scrapPercent": 0.0, "labourPerHour": 0.0, "setupMinutes": 0.0,
                                                    "partMinutes": 0.0, "markupPercent": 50.0}, parts=3)
        self.assertEqual((c["selbstkosten"], c["markup"], c["preis"], c["preisPerPart"]), (8.35, 4.18, 12.53, 4.18))

    def test_huge_json_integers_are_rejected_not_crashing(self):
        # 1 and 400 zeros parses as an int beyond float range: out of range, never an OverflowError
        huge = json.loads("1" + "0" * 400)
        self.assertFalse(costs.check_number(huge, 0, 500))
        self.assertFalse(costs.check_field("markupPercent", huge))
        self.assertTrue(costs.check_field("markupPercent", 500))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "costs.json"
            big = "1" + "0" * 400
            path.write_text('{"markupPercent": %s, "purchasePrice": {"p1": %s}, "busySeconds": {"p1": %s}, '
                            '"entries": [{"file": "a", "end": 500000, "total": %s}]}' % (big, big, big, big))
            st = CostStore(path)                    # a hand-edited file never stops the hub
            self.assertEqual((st.hub_values, st.printer_values["purchasePrice"], st.busy, st.entries), ({}, {}, {}, []))

    CALC = {"scrapPercent": 10.0, "labourPerHour": 20.0, "setupMinutes": 10.0, "partMinutes": 0.5, "markupPercent": 30.0}
    U1_RATE = 899 / 5000 + 0.10        # 0.2798 € per print hour

    def test_calculation_u1_example_parts_add_up_and_per_part(self):
        # 7 h on the U1: machine 7 × 0.2798 = 1.9586 → 1.96; (1.49 + 0.37 + 1.96) = 3.82 × 10 % = 0.382 → 0.38;
        # labour (10 + 23 × 0.5) min = 21.5 min × 20 €/h = 7.1667 → 7.17; 3.82 + 0.38 + 7.17 = 11.37; × 30 % = 3.411 → 3.41
        c = calculation(1.49, 0.37, 7 * 3600, self.U1_RATE, self.CALC, parts=23)
        self.assertEqual(c, {"machine": 1.96, "machineRate": 0.2798, "scrap": 0.38, "scrapPercent": 10.0, "labour": 7.17,
                             "labourMinutes": 21.5, "labourPerHour": 20.0, "selbstkosten": 11.37, "markup": 3.41,
                             "markupPercent": 30.0, "preis": 14.78, "selbstkostenPerPart": 0.49, "preisPerPart": 0.64})
        self.assertEqual(c["selbstkosten"], round(1.49 + 0.37 + c["machine"] + c["scrap"] + c["labour"], 2))
        self.assertEqual(c["preis"], round(c["selbstkosten"] + c["markup"], 2))
        # one part: 10.5 min of work, no per-part prices
        one = calculation(1.49, 0.37, 7 * 3600, self.U1_RATE, self.CALC, parts=1)
        self.assertEqual((one["labourMinutes"], one["labour"], one["selbstkosten"], one["preis"]), (10.5, 3.5, 7.7, 10.01))
        self.assertNotIn("selbstkostenPerPart", one)
        self.assertNotIn("preisPerPart", calculation(1.49, 0.37, 7 * 3600, self.U1_RATE, self.CALC, parts=None))

    def test_calculation_sums_the_rounded_parts(self):
        # machine 0.004 → 0.00 and labour 0.004 → 0.00: the unrounded sum 1.008 would be 1.01, the page adds 1.00
        c = calculation(1.0, 0.0, 3600, 0.004, {"scrapPercent": 0.0, "labourPerHour": 0.24, "setupMinutes": 1.0,
                                                "partMinutes": 0.0, "markupPercent": 0.4})
        self.assertEqual((c["machine"], c["labour"], c["selbstkosten"], c["markup"], c["preis"]), (0.0, 0.0, 1.0, 0.0, 1.0))
        # per part is the rounded share of the rounded sums: 3.82 + 0.38 + 3.33 (10 min) = 7.53 / 3 → 2.51, 9.79 / 3 → 3.26
        c = calculation(1.49, 0.37, 7 * 3600, self.U1_RATE, {**self.CALC, "setupMinutes": 10.0, "partMinutes": 0.0}, parts=3)
        self.assertEqual((c["selbstkosten"], c["selbstkostenPerPart"], c["preis"], c["preisPerPart"]), (7.53, 2.51, 9.79, 3.26))
        # nothing but material and electricity: Selbstkosten = material + electricity, Preisvorschlag the same
        zero = {"scrapPercent": 0.0, "labourPerHour": 0.0, "setupMinutes": 0.0, "partMinutes": 0.0, "markupPercent": 0.0}
        self.assertEqual(calculation(1.49, 0.37, 7 * 3600, 0.0, zero)["preis"], 1.86)

    def test_calculation_needs_material_and_time(self):
        no_material = calculation(None, 0.37, 7 * 3600, self.U1_RATE, self.CALC)
        self.assertEqual((no_material["machine"], no_material["selbstkosten"], no_material["preis"], no_material["scrap"],
                          no_material["labour"]), (1.96, None, None, None, None))
        no_time = calculation(1.49, None, None, self.U1_RATE, self.CALC, parts=4)
        self.assertEqual((no_time["machine"], no_time["selbstkosten"], no_time["labourMinutes"]), (None, None, 12.0))
        self.assertNotIn("preisPerPart", no_time)
        # breakdown with the calculation: total, material, electricity and perPart stay as they were
        plain = breakdown(1.49, 7 * 3600, 150, 0.35, parts=23)
        full = breakdown(1.49, 7 * 3600, 150, 0.35, parts=23, machine_rate=self.U1_RATE, calc=self.CALC)
        self.assertEqual({k: full[k] for k in plain}, plain)
        self.assertEqual((full["selbstkosten"], full["preis"], full["preisPerPart"]), (11.37, 14.78, 0.64))
        self.assertEqual(describe(full), "1,86 € (Material 1,49 € + Strom 0,37 €)", "planned: total without the machine")
        self.assertEqual(describe({"total": 3.82, "material": 1.49, "electricity": 0.37, "machine": 1.96}),
                         "3,82 € (Material 1,49 € + Strom 0,37 € + Maschine 1,96 €)")
        self.assertIsNone(breakdown(None, None, 150, 0.35, machine_rate=self.U1_RATE, calc=self.CALC))


class StoreTests(unittest.TestCase):
    def test_settings_defaults_persist_and_bad_file_values(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "costs.json"
            st = CostStore(path)
            self.assertEqual(st.settings("p1", "snapmakerU1"), {
                "watts": 150.0, "wattsDefault": True, "wattsTypical": 150,
                "purchasePrice": 899.0, "purchasePriceDefault": True, "purchasePriceTypical": 899,
                "lifetimeHours": 5000.0, "lifetimeHoursDefault": True, "lifetimeHoursTypical": 5000,
                "wearPerHour": 0.1, "wearPerHourDefault": True, "wearPerHourTypical": 0.1,
                "machineRate": 0.2798, "amortisation": {"hours": 0.0, "amount": 0.0, "price": 899.0, "percent": 0.0},
                "kwhPrice": 0.35, "kwhPriceDefault": True, "kwhPriceTypical": 0.35,
                "scrapPercent": 10.0, "scrapPercentDefault": True, "scrapPercentTypical": 10,
                "labourPerHour": 20.0, "labourPerHourDefault": True, "labourPerHourTypical": 20,
                "setupMinutes": 10.0, "setupMinutesDefault": True, "setupMinutesTypical": 10,
                "partMinutes": 0.5, "partMinutesDefault": True, "partMinutesTypical": 0.5,
                "markupPercent": 30.0, "markupPercentDefault": True, "markupPercentTypical": 30,
                "surchargeCt": 15.3, "surchargeCtDefault": True, "surchargeCtTypical": 15.3,       # tariff (API.md 25.1)
                "vatPercent": 19.0, "vatPercentDefault": True, "vatPercentTypical": 19})
            st.set_watts("p1", 182.25)
            st.set_kwh_price(0.32154)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            again = CostStore(path)
            self.assertEqual(again.settings("p1", "snapmakerU1")["watts"], 182.2)
            self.assertEqual(again.settings("p2", "bambuA1")["watts"], 110.0, "other printer: its Richtwert")
            self.assertEqual((again.price(), again.settings("p1", None)["kwhPriceDefault"]), (0.3215, False))
            again.set_watts("p1", None)
            again.set_kwh_price(None)
            back = CostStore(path).settings("p1", "kobraS1")
            self.assertEqual({k: back[k] for k in ("watts", "wattsDefault", "wattsTypical", "kwhPrice", "kwhPriceDefault",
                                                   "kwhPriceTypical", "purchasePrice", "machineRate")},
                             {"watts": 120.0, "wattsDefault": True, "wattsTypical": 120, "kwhPrice": 0.35,
                              "kwhPriceDefault": True, "kwhPriceTypical": 0.35, "purchasePrice": 400.0, "machineRate": 0.18})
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
            # + the machine: 1 h × (899 € / 5000 h + 0.10 €) = 0.2798 → 0.28 €
            self.assertEqual({k: e[k] for k in ("file", "status", "start", "end", "seconds", "grams", "material", "kWh", "electricity",
                                                "machine", "machineRate", "total")},
                             {"file": "a.gcode", "status": "completed", "start": 996_400, "end": 1_000_000, "seconds": 3600,
                              "grams": [80.0, 0.0, 0.0, 0.0], "material": 1.6, "kWh": 0.2, "electricity": 0.07, "machine": 0.28,
                              "machineRate": 0.2798, "total": 1.95})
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
            # the print hours for the depreciation are not capped with the entries: 3600 + 3610 + 7 × 3600 s
            self.assertEqual((st.busy["p1"], CostStore(path).busy["p1"]), (32_410, 32_410))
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
                                          "material": 1.49, "electricity": 0.87, "machine": 0.0, "kWh": 2.49})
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
            # the row shows material + electricity + machine (1 h × 0.2798 € = 0.28 €)
            self.assertEqual(jobs[1]["cost"], {"total": 2.33, "material": 2.0, "electricity": 0.05, "machine": 0.28,
                                               "kWh": 0.15, "grams": None, "seconds": 3600, "status": "completed"})

    def test_calc_settings_persist_validate_and_back_to_richtwert(self):
        from makerslice_web.costs import check_field
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "costs.json"
            st = CostStore(path)
            st.update({"purchasePrice": 1299.555, "lifetimeHours": 8000.4, "wearPerHour": 0.1254}, "p1")
            st.update({"scrapPercent": 5, "labourPerHour": 25.5, "setupMinutes": 12.5, "partMinutes": 1.25, "markupPercent": 50})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            again = CostStore(path)
            s = again.settings("p1", "snapmakerU1")
            self.assertEqual({k: s[k] for k in ("purchasePrice", "purchasePriceDefault", "purchasePriceTypical", "lifetimeHours",
                                                "wearPerHour", "machineRate", "scrapPercent", "scrapPercentDefault",
                                                "labourPerHour", "setupMinutes", "partMinutes", "markupPercent")},
                             {"purchasePrice": 1299.56, "purchasePriceDefault": False, "purchasePriceTypical": 899,
                              "lifetimeHours": 8000.0, "wearPerHour": 0.125, "machineRate": 0.2874,
                              "scrapPercent": 5.0, "scrapPercentDefault": False, "labourPerHour": 25.5,
                              "setupMinutes": 12.5, "partMinutes": 1.25, "markupPercent": 50.0})
            self.assertEqual(again.settings("p2", "kobraS1")["purchasePrice"], 400.0, "other printer: its Richtwert")
            # the estimate uses them: 2 h × 150 W × 0.35 € = 0.105 → 0.11 (half a cent up); 2 h × 0.2874 = 0.57;
            # (1 + 0.11 + 0.57) × 5 % = 0.084 → 0.08; (12.5 + 2 × 1.25) min × 25.5 €/h = 6.375 → 6.38; 8.14 + 50 % = 12.21;
            # per part 6.105 → 6.11
            c = again.estimate("p1", "snapmakerU1", 1.0, 7200, 2)
            self.assertEqual((c["electricity"], c["machine"], c["scrap"], c["labour"], c["selbstkosten"], c["markup"], c["preis"],
                              c["preisPerPart"]), (0.11, 0.57, 0.08, 6.38, 8.14, 4.07, 12.21, 6.11))
            again.update({"purchasePrice": None, "lifetimeHours": None, "wearPerHour": None}, "p1")
            again.update({f: None for f in ("scrapPercent", "labourPerHour", "setupMinutes", "partMinutes", "markupPercent")})
            back = CostStore(path).settings("p1", "snapmakerU1")
            self.assertTrue(all(back[f + "Default"] for f in ("purchasePrice", "lifetimeHours", "wearPerHour", "scrapPercent",
                                                              "labourPerHour", "setupMinutes", "partMinutes", "markupPercent")))
            self.assertEqual((back["machineRate"], back["markupPercent"]), (0.2798, 30.0))
            # limits (also what PUT /api/costs checks): a free printer (0 €) and no labour are fine
            good = {"purchasePrice": (0, 20000), "lifetimeHours": (100, 100000), "wearPerHour": (0, 5), "scrapPercent": (0, 100),
                    "labourPerHour": (0, 200), "setupMinutes": (0, 240), "partMinutes": (0, 60), "markupPercent": (0, 500)}
            for f, (lo, hi) in good.items():
                self.assertTrue(check_field(f, lo) and check_field(f, hi) and check_field(f, None), f)
                for bad in (lo - 0.01, hi + 0.01, True, "5", float("nan"), float("inf"), [1]):
                    self.assertFalse(check_field(f, bad), (f, bad))
            # a hand-edited file never brings in values outside the limits
            path.write_text(json.dumps({"purchasePrice": {"p1": -5, "p2": 25000, "p3": 1000, "p4": True}, "lifetimeHours": {"p1": 50},
                                        "wearPerHour": [0.1], "markupPercent": 600, "scrapPercent": True, "labourPerHour": 25,
                                        "busySeconds": {"p1": -1, "p2": "x", "p3": 3600}}))
            bad = CostStore(path)
            self.assertEqual((bad.printer_values["purchasePrice"], bad.printer_values["lifetimeHours"],
                              bad.printer_values["wearPerHour"], bad.hub_values, bad.busy),
                             ({"p3": 1000.0}, {}, {}, {"labourPerHour": 25.0}, {"p3": 3600.0}))

    def test_old_costs_file_loads_and_old_entries_get_their_machine_part(self):
        # costs.json as written before the calculation (version 1): settings and entries without "machine"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "costs.json"
            old = {"printerId": "p1", "file": "night.gcode", "start": 1_765_800_000, "end": 1_765_828_800, "status": "completed",
                   "seconds": 28_800, "grams": [120.0, 0, 0, 0], "material": 2.4, "kWh": 1.2, "electricity": 0.42,
                   "total": 2.82, "key": "night.gcode|470|complete"}
            gone = {**old, "printerId": "p9", "file": "old.gcode", "seconds": 3600, "key": "o"}
            path.write_text(json.dumps({"version": 1, "kwhPrice": 0.35, "watts": {"p1": 140.0}, "entries": [old, gone]}))
            st = CostStore(path)
            self.assertEqual((st.kwh_price, st.watts, len(st.entries), st.busy), (0.35, {"p1": 140.0}, 2, {"p1": 28_800, "p9": 3600}))
            self.assertTrue(st.settings("p1", "snapmakerU1")["purchasePriceDefault"])
            # once: 8 h × 0.2798 € (rate in use now) = 2.2384 → 2.24; total 2.82 + 2.24; a printer that is gone: none
            self.assertEqual(st.backfill({"p1": "snapmakerU1"}), 2)
            self.assertEqual({k: st.entries[0][k] for k in ("machine", "machineRate", "total")},
                             {"machine": 2.24, "machineRate": 0.2798, "total": 5.06})
            self.assertEqual((st.entries[1]["machine"], st.entries[1]["total"]), (None, 2.82))
            saved = json.loads(path.read_text())
            self.assertEqual((saved["version"], saved["busySeconds"], saved["entries"][0]["machine"], saved["watts"]),
                             (2, {"p1": 28_800, "p9": 3600}, 2.24, {"p1": 140.0}))
            again = CostStore(path)
            self.assertEqual(again.backfill({"p1": "snapmakerU1", "p9": "kobraS1"}), 0, "only once, frozen")
            self.assertEqual(again.entries[0]["total"], 5.06)
            s = again.summary("p1", now=1_765_900_000)
            self.assertEqual((s["month"]["count"], s["month"]["total"], s["month"]["material"], s["month"]["electricity"],
                              s["month"]["machine"]), (1, 5.06, 2.4, 0.42, 2.24))

    def test_amortisation_from_the_print_hours(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(costs, "MAX_ENTRIES", 2):
            path = Path(d) / "costs.json"
            st = CostStore(path)
            for k in range(5):                         # 5 × 25 h = 125 print hours, more than the log keeps
                st.record("p1", "snapmakerU1", f"{k}.gcode", "complete", 25 * 3600, None, 3.0, key=str(k), now=1_000_000 + k * 100_000)
            st.record("p2", "kobraS1", "x.gcode", "complete", 3600, None, 1.0, key="x", now=2_000_000)
            self.assertEqual(len(st.entries), 2)
            # 125 h / 5000 h = 2.5 % of 899 € = 22.475 → 22.48 € (the device only, without the wear)
            self.assertEqual(st.amortisation("p1", "snapmakerU1"), {"hours": 125.0, "amount": 22.48, "price": 899.0, "percent": 2.5})
            self.assertEqual(CostStore(path).settings("p1", "snapmakerU1")["amortisation"]["hours"], 125.0, "kept on disk")
            self.assertEqual(st.amortisation("p3", "bambuA1"), {"hours": 0.0, "amount": 0.0, "price": 700.0, "percent": 0.0})
            st.update({"lifetimeHours": 100}, "p1")
            self.assertEqual(st.amortisation("p1", "snapmakerU1"), {"hours": 125.0, "amount": 899.0, "price": 899.0, "percent": 100.0},
                             "paid off: at most the purchase price")
            st.update({"purchasePrice": 0}, "p1")
            self.assertEqual(st.amortisation("p1", "snapmakerU1")["amount"], 0.0)
            self.assertEqual(st.settings("p1", "snapmakerU1")["machineRate"], 0.1, "free printer: only the wear")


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
            # + the machine: 2 h × 0.2798 € (U1 Richtwerte) = 0.5596 → 0.56 €
            self.assertEqual({k: e[k] for k in ("status", "grams", "material", "kWh", "electricity", "machine", "total", "seconds")},
                             {"status": "cancelled", "grams": [50.0, 0.0, 0.0, 10.0], "material": 1.3, "kWh": 0.3,
                              "electricity": 0.12, "machine": 0.56, "total": 1.98, "seconds": 7200})
            # the report after the print (API.md 25.4) follows the cost line
            self.assertIn("Kosten des Drucks ≈ 1,98 € (Material 1,30 € + Strom 0,12 € + Maschine 0,56 €)", [x[1] for x in log])
            await hub.take_spools(rt, "plate.gcode", 0.5, "plate.gcode|120|cancelled", "cancelled", 7200.0)
            self.assertEqual(len(hub.costs.entries), 1, "same print only once")
            # a printer without grams per file (Bambu): electricity only
            other = self.rt()
            await hub.take_spools(other, "b.3mf", 1.0, "b.3mf|60|complete", "complete", 3600.0)
            self.assertEqual((hub.costs.entries[-1]["material"], hub.costs.entries[-1]["electricity"],
                              hub.costs.entries[-1]["machine"], hub.costs.entries[-1]["total"]), (None, 0.06, 0.28, 0.34))
            # without a state (older callers) nothing is logged
            await hub.take_spools(rt, "c.gcode", 1.0, "c.gcode|1|complete")
            self.assertEqual(len(hub.costs.entries), 2)

    async def test_single_tool_print_end_kobra_s1(self):
        # Kobra S1 with Rinkhals: the file has only filament_weight_total (→ [g]), Klipper reports no filament – the
        # PETG chosen on the page prices it; the one spool and nozzle 1 take it off
        with tempfile.TemporaryDirectory() as d:
            hub, log = self.hub(d)

            async def file_grams(name):
                return [29.67]
            rt = NS(conn=NS(id="s1", name="S1", model="kobraS1", kind="moonraker"), status=NS(filaments=[]),
                    driver=NS(file_grams=file_grams))
            rt.emit = lambda: None
            hub.loaded.choose("s1", 0, hub.loaded.entry_for("kobraS1", None, material="PETG", color="#FFFFFF",
                                                            source="web"), None)
            hub.spools.set("s1", 0, 1000.0)
            await hub.take_spools(rt, "teil.gcode", 1.0, "teil.gcode|33|complete", "complete", 1980.0)
            self.assertEqual(hub.spools.get("s1")[0]["grams"], 970.3)
            self.assertEqual(hub.spools.get("s1")[0]["used"], 29.7)
            self.assertIn("Filament verbraucht: Kopf 1 30 g (noch ≈ 970 g)", [x[1] for x in log])
            self.assertEqual(hub.maintenance.data["s1"]["heads"]["0"]["grams"], 29.7)
            e = hub.costs.entries[-1]
            self.assertEqual((e["grams"], e["material"]), ([29.7], 0.59), "29.67 g PETG à 20 €/kg")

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
            # 2 h × 110 W (Bambu Richtwert) = 0.22 kWh × 0.35 € = 0.077 → 0.08 €; machine 2 h × (700 € / 5000 h + 0.10 €) = 0.48 €
            self.assertEqual({k: e[k] for k in ("printerId", "file", "status", "start", "end", "seconds", "material", "kWh",
                                                "machine", "total")},
                             {"printerId": "b1", "file": "box", "status": "completed", "start": 1_000_000, "end": 1_007_200,
                              "seconds": 7200, "material": None, "kWh": 0.22, "machine": 0.48, "total": 0.56})
            self.assertIn("Kosten des Drucks ≈ 0,56 € (Strom 0,08 € + Maschine 0,48 €)", [x[1] for x in log])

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
            with self.assertRaises(ApiError) as e:          # an integer beyond float range: 400, not a crash
                hub.set_costs({"markupPercent": json.loads("1" + "0" * 400)})
            self.assertEqual((e.exception.status, e.exception.field), (400, "markupPercent"))
            out = hub.set_costs({"kwhPrice": 0.3215})
            self.assertEqual((out["kwhPrice"], out["printers"], log[-1][1]), (0.3215, {}, "Strompreis: 0,3215 €/kWh"))
            self.assertEqual(hub.set_costs({"kwhPrice": None})["kwhPriceDefault"], True)
            self.assertEqual(log[-1][1], "Strompreis: 0,35 €/kWh (Richtwert)")

    async def test_set_costs_machine_and_calculation(self):
        from makerslice_web.errors import ApiError
        pid = "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87"
        with tempfile.TemporaryDirectory() as d:
            hub, log = self.hub(d)
            rt = self.runtime(hub, id=pid, name="U1", host="192.168.1.60", model="snapmakerU1")
            hub.runtimes[pid] = rt
            emitted = []
            rt.emit = lambda: emitted.append(1)
            bad = [({"purchasePrice": -1}, "purchasePrice"), ({"purchasePrice": 20000.5}, "purchasePrice"),
                   ({"lifetimeHours": 99}, "lifetimeHours"), ({"lifetimeHours": "5000"}, "lifetimeHours"),
                   ({"wearPerHour": 5.5}, "wearPerHour"), ({"wearPerHour": True}, "wearPerHour"),
                   ({"scrapPercent": 101}, "scrapPercent"), ({"labourPerHour": -0.5}, "labourPerHour"),
                   ({"setupMinutes": 241}, "setupMinutes"), ({"partMinutes": float("inf")}, "partMinutes"),
                   ({"markupPercent": 501}, "markupPercent"), ({"markupPercent": [30]}, "markupPercent")]
            for body, field in bad:
                with self.assertRaises(ApiError) as e:
                    hub.set_costs({"printerId": pid, **body})
                self.assertEqual((e.exception.status, e.exception.field), (400, field), body)
            # one wrong value: nothing saved, also not the good ones next to it
            with self.assertRaises(ApiError):
                hub.set_costs({"markupPercent": 40, "printerId": pid, "purchasePrice": 950, "wearPerHour": 9})
            self.assertEqual((hub.costs.hub_values, hub.costs.printer_values["purchasePrice"]), ({}, {}))
            with self.assertRaises(ApiError) as e:                       # printer fields need a printer
                hub.set_costs({"purchasePrice": 950})
            self.assertEqual(e.exception.status, 404)
            with self.assertRaises(ApiError) as e:
                hub.set_costs({"printerId": pid})
            self.assertEqual((e.exception.status, e.exception.field), (400, None))
            out = hub.set_costs({"printerId": pid, "purchasePrice": 950, "lifetimeHours": 4000, "wearPerHour": 0.15})
            self.assertEqual({k: out["printers"][pid][k] for k in ("purchasePrice", "purchasePriceDefault", "lifetimeHours",
                                                                   "wearPerHour", "machineRate")},
                             {"purchasePrice": 950.0, "purchasePriceDefault": False, "lifetimeHours": 4000.0, "wearPerHour": 0.15,
                              "machineRate": 0.3875})
            self.assertEqual([x[1] for x in log[-3:]], ["Anschaffungspreis: 950 €", "Lebensdauer: 4.000 Druckstunden",
                                                        "Verschleiß: 0,15 € je Druckstunde"])
            self.assertEqual(set(out), {"kwhPrice", "kwhPriceDefault", "kwhPriceTypical", "scrapPercent", "scrapPercentDefault",
                                        "scrapPercentTypical", "labourPerHour", "labourPerHourDefault", "labourPerHourTypical",
                                        "setupMinutes", "setupMinutesDefault", "setupMinutesTypical", "partMinutes",
                                        "partMinutesDefault", "partMinutesTypical", "markupPercent", "markupPercentDefault",
                                        "markupPercentTypical", "surchargeCt", "surchargeCtDefault", "surchargeCtTypical",
                                        "vatPercent", "vatPercentDefault", "vatPercentTypical", "printers", "summary"})
            self.assertEqual(set(out["printers"][pid]) - {k for k in out["printers"][pid] if k.startswith(("watts", "purchasePrice",
                                                                                                            "lifetimeHours", "wearPerHour"))},
                             {"machineRate", "amortisation"})
            out = hub.set_costs({"markupPercent": 45, "partMinutes": 0.75, "labourPerHour": 0})
            self.assertEqual((out["markupPercent"], out["markupPercentDefault"], out["partMinutes"], out["labourPerHour"]),
                             (45.0, False, 0.75, 0.0))
            self.assertEqual([x[1] for x in log[-3:]], ["Arbeitslohn: 0 € pro Stunde", "Handgriffe: 0,75 min je Teil", "Aufschlag: 45 %"])
            self.assertEqual(hub.costs.settings(pid, "snapmakerU1")["markupPercent"], 45.0, "PrinterState.costs: the calculation")
            out = hub.set_costs({"markupPercent": None, "printerId": pid, "purchasePrice": None})
            self.assertEqual((out["markupPercent"], out["markupPercentDefault"], out["printers"][pid]["purchasePrice"]), (30.0, True, 899.0))
            self.assertEqual([x[1] for x in log[-2:]], ["Aufschlag: 30 % (Richtwert)", "Anschaffungspreis: 899 € (Richtwert)"])
            self.assertTrue(emitted)

    async def test_hub_start_books_the_machine_on_old_entries(self):
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            old = {"printerId": "K1", "file": "a.gcode", "start": 1_765_800_000, "end": 1_765_807_200, "status": "completed",
                   "seconds": 7200, "material": 1.0, "kWh": 0.24, "electricity": 0.08, "total": 1.08}
            (Path(d) / "costs.json").write_text(json.dumps({"version": 1, "kwhPrice": None, "watts": {}, "entries": [old]}))
            hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[NS(id="K1", model="kobraS1")]),
                             NS(add=lambda *a, **k: None, entries=[]), allow_loopback=False, broadcast=lambda *a: None,
                             watchers=lambda: 0)
            # Kobra: 2 h × (400 € / 5000 h + 0.10 €) = 0.36 €
            self.assertEqual({k: hub.costs.entries[0][k] for k in ("machine", "machineRate", "total")},
                             {"machine": 0.36, "machineRate": 0.18, "total": 1.44})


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
