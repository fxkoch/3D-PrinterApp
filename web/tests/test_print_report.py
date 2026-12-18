"""Strompreis mit Abgaben, Herkunft des Stroms, CO₂ und Bericht nach dem Druck (API.md 25): the end price, the
integration over 15-min slots, the split of the house load, the battery's sun/grid mix, CO₂, the report text and that
every print end is reported exactly once – also across restarts. Fake clock, fake prices, fake CO₂, fake EcoFlow
values, a fake printer and a temporary spool folder: no network, no real printer, no netzpi."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import support  # noqa: F401 – import path

from makerslice_web import gcodecheck, power
from makerslice_web.alerts import Alerts
from makerslice_web.alerts.spool import Spool
from makerslice_web.costs import CostStore, check_field, end_price
from makerslice_web.power import CO2_FALLBACK, PowerPrices, parse_co2
from makerslice_web.printreport import (BATTERY_GAP, MAX_GAP, EnergyBook, build, charging, display_name, mass, material_co2,
                                        material_factor, pieces, settle, sources)
from makerslice_web.status import LoadedFilament
from test_power_plans import PID, FakeDriver, Rig, at

FILE = "Platte 1/Nacht.gcode"
NIGHT_GRID = {"solarW": 0.0, "socPercent": 31.0, "gridW": 356.0, "loadW": 356.0}    # the real STREAM at night
SUNNY = {"solarW": 2000.0, "socPercent": 90.0, "gridW": -1500.0, "loadW": 500.0}
ON_BATTERY = {"solarW": 0.0, "socPercent": 60.0, "gridW": 0.0, "loadW": 400.0}


def fixed(ct: float):
    """price_of / co2_of: the same value in every slot (measured / from the spot price)."""
    return lambda slot: (ct, True)


def step_at(t: float, before: float, after: float):
    return lambda slot: (before if slot < t else after, True)


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


def objects(n: int, tower: bool = True) -> list[dict]:
    """Klipper's exclude_object list: n parts side by side (+ a wipe tower)."""
    out = [{"name": f"teil_id_{i}_copy_0", "polygon": [[10 + 40 * i, 10], [40 + 40 * i, 10], [40 + 40 * i, 40],
                                                         [10 + 40 * i, 40]], "center": [25 + 40 * i, 25]} for i in range(n)]
    if tower:
        out.append({"name": "wipe_tower", "polygon": [[200, 200], [230, 200], [230, 230]], "center": [215, 215]})
    return out


# --- 25.1 the end price --------------------------------------------------------------------------------------------

class EndPriceTests(unittest.IsolatedAsyncioTestCase):
    def test_formula_fits_what_the_owner_paid(self):
        # 16.12.2026: spot 12.3 ct → 30.0 ct paid, spot 11.0 ct → 28.4 ct paid
        self.assertAlmostEqual(end_price(12.3), 12.3 * 1.19 + 15.3)
        self.assertEqual(round(end_price(12.3), 1), 29.9)
        self.assertLess(abs(end_price(12.3) - 30.0), 0.1)
        self.assertEqual(round(end_price(11.0), 1), 28.4)
        self.assertAlmostEqual(end_price(10.0, 7, 14.0), 24.7)
        with tempfile.TemporaryDirectory() as d:
            st = CostStore(Path(d) / "costs.json")
            self.assertIsNone(st.end_price(None))
            self.assertAlmostEqual(st.end_price(12.3), end_price(12.3))
            st.update({"surchargeCt": 14.0, "vatPercent": 7})
            again = CostStore(Path(d) / "costs.json")
            self.assertAlmostEqual(again.end_price(10.0), 24.7, msg="kept with the other cost settings")
            self.assertEqual((again.vat_factor(), again.hub_settings()["surchargeCtDefault"]), (1.07, False))
        self.assertFalse(check_field("surchargeCt", 150))
        self.assertFalse(check_field("vatPercent", -1))
        self.assertTrue(check_field("surchargeCt", None), "null = back to 15.3 ct")

    async def test_price_line_end_price_first_and_owner_settings(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()                                   # 25 ct until 23:00, 11.5 ct until 8:00
            p = r.hub.power_json()
            self.assertEqual((p["now"], p["nowTotal"]), (25.0, round(25 * 1.19 + 15.3, 2)))
            self.assertEqual(p["cheapest"]["avg"], 11.5)
            self.assertAlmostEqual(p["cheapest"]["avgTotal"], 11.5 * 1.19 + 15.3, places=2)
            self.assertNotIn("nowTotal", r.hub.power.summary(), "the cached summary stays as it is")
            out = r.hub.set_costs({"surchargeCt": 10, "vatPercent": 19})
            self.assertEqual((out["surchargeCt"], out["surchargeCtDefault"]), (10.0, False))
            self.assertIn("Abgaben und Netzentgelte: 10 ct/kWh", r.messages())
            self.assertEqual(r.hub.power_json()["nowTotal"], 39.75)
            # the optimiser ranks by spot; the start dialog tells the saving in real money (× 1.19)
            self.assertEqual(r.hub.slot_price(int(at(16, 22))), (25 * 1.19 + 10, True))
            r.hub.power.prices.clear()
            self.assertEqual(r.hub.slot_price(int(at(16, 22))), (35.0, False), "no spot price: the fixed 0.35 €")


# --- 25.2 where the electricity comes from -------------------------------------------------------------------------

class SplitTests(unittest.TestCase):
    def test_sources_of_the_house_load(self):
        self.assertEqual(sources(400, 1200, -800), (1.0, 0.0, 0.0), "solar day: the sun covers it all")
        self.assertEqual(sources(400, 100, 300), (0.25, 0.0, 0.75))
        self.assertEqual(sources(400, 0, 0), (0.0, 1.0, 0.0), "night on the battery")
        self.assertEqual(sources(400, 0, 100), (0.0, 0.75, 0.25))
        self.assertEqual(sources(400, 100, 100), (0.25, 0.5, 0.25), "B = L − G − S")
        self.assertEqual(sources(356, 0, 356), (0.0, 0.0, 1.0), "the real STREAM at night: all grid")
        self.assertEqual(sources(300, 500, 1000), (1.0, 0.0, 0.0), "grid charging the battery while the sun covers the load")
        self.assertEqual(sources(400, 100, None), (0.25, 0.0, 0.75), "no grid value: the rest counts as grid")
        self.assertIsNone(sources(None, None, None), "no EcoFlow: all grid")
        self.assertIsNone(sources(0, 300, 0))
        for args in ((400, 100, 100), (523, 77, 12), (90, 0, -30)):
            self.assertAlmostEqual(sum(sources(*args)), 1.0)

    def test_pieces_cut_at_the_slots(self):
        self.assertEqual(pieces(at(16, 22, 58), at(16, 23, 2)), [(int(at(16, 22, 45)), 120.0), (int(at(16, 23)), 120.0)])
        self.assertEqual(pieces(at(16, 23), at(16, 23)), [])

    def test_slot_integration_across_a_price_change(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(at(16, 22, 50))
            book = EnergyBook(Path(d) / "print_energy.json", clock)
            for minute in range(0, 21, 4):           # 22:50 … 23:10 every 4 min, one sample over 23:00
                clock.t = at(16, 22, 50) + minute * 60
                book.sample(PID, FILE, at(16, 22, 50), clock.t, 600.0, None)
            rec = book.running(PID)[1]
            self.assertAlmostEqual(sum(sum(c) for c in rec["slots"].values()), 0.2, msg="600 W × 20 min, all grid without EcoFlow")
            self.assertEqual(rec["eco"], 0.0)
            # 40 ct until 23:00, 20 ct after: 0.1 kWh × 40 + 0.1 kWh × 20 = 6 ct, Ø 30 ct
            s = settle(rec, 0.2, at(16, 22, 50), at(16, 23, 10), step_at(at(16, 23), 40.0, 20.0), fixed(400.0))
            self.assertAlmostEqual(s["costCt"], 6.0)
            self.assertAlmostEqual(s["avgCt"], 30.0)
            self.assertEqual((s["sun"], s["battery"], s["eco"]), (0.0, 0.0, False))
            self.assertAlmostEqual(s["grid"], s["kWh"])
            # the cost book's kWh (print time × watts) counts: sampled 20 min of a 40-min print → everything doubled
            s2 = settle(rec, 0.4, at(16, 22, 30), at(16, 23, 10), step_at(at(16, 23), 40.0, 20.0), fixed(400.0))
            self.assertAlmostEqual(s2["costCt"], 12.0)
            self.assertAlmostEqual(s2["avgCt"], 30.0)
            self.assertAlmostEqual(s2["co2G"], 160.0)
            # a gap over 5 min is not filled in (MakerSlice was off, the printer out of reach)
            clock.t += MAX_GAP + 60
            book.sample(PID, FILE, at(16, 22, 50), clock.t, 600.0, None)
            self.assertAlmostEqual(sum(sum(c) for c in book.running(PID)[1]["slots"].values()), 0.2)
            # no samples at all: the cost book's kWh over the print's slots, as grid
            s3 = settle(None, 0.3, at(16, 22, 30), at(16, 23, 30), step_at(at(16, 23), 40.0, 20.0), fixed(400.0))
            self.assertAlmostEqual(s3["grid"], 0.3)
            self.assertAlmostEqual(s3["costCt"], 0.15 * 40 + 0.15 * 20)
            self.assertIsNone(settle(None, None, at(16, 22), at(16, 23), fixed(30.0), fixed(400.0)), "nothing known")

    def test_split_of_a_print_on_sun_battery_and_grid(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(at(16, 12))
            book = EnergyBook(Path(d) / "print_energy.json", clock)
            book.battery = {"sun": 0.8, "grid": 0.2, "at": None}       # the battery holds 80 % sun
            start = at(16, 12)
            for live in (SUNNY, ON_BATTERY, NIGHT_GRID):
                for _ in range(4):                                     # 20 min each, 5-min samples
                    book.sample(PID, FILE, start, clock.t, 300.0, {**live, "at": clock.t})
                    clock.t += 300
            book.sample(PID, FILE, start, clock.t, 300.0, NIGHT_GRID)
            rec = book.running(PID)[1]
            s = settle(rec, None, start, clock.t, fixed(30.0), fixed(400.0))
            third = 0.3 * 20 / 60                                      # 300 W × 20 min = 0.1 kWh per phase
            self.assertAlmostEqual(s["kWh"], 0.3)
            self.assertAlmostEqual(s["sun"], third - 0.025, msg="the first interval had no sample before it")
            self.assertAlmostEqual(s["battery"], third)
            self.assertAlmostEqual(s["grid"], third + 0.025)
            self.assertAlmostEqual(s["batterySun"], third * 0.8)
            self.assertAlmostEqual(s["batteryShare"], 0.8)
            self.assertTrue(s["eco"])
            # cost and CO₂: the sun 0, the battery's sun part 0, its grid part at the print's average grid price
            self.assertAlmostEqual(s["costCt"], (s["grid"] + third * 0.2) * 30.0)
            self.assertAlmostEqual(s["co2G"], (s["grid"] + third * 0.2) * 400.0)
            # what the sun's kWh (direct and through the battery) would have cost from the grid
            self.assertAlmostEqual(s["sunSavedCt"], (s["sun"] + third * 0.8) * 30.0)


# --- 25.2 the battery's sun/grid mix -------------------------------------------------------------------------------

class BatteryMixTests(unittest.TestCase):
    def test_charging_flows(self):
        self.assertEqual(charging(400, 1400, 0), (1000.0, 0.0, 0.0), "the sun's surplus charges")
        self.assertEqual(charging(400, 2000, -600), (1000.0, 0.0, 0.0), "what is fed in does not")
        self.assertEqual(charging(356, 0, 1356), (0.0, 1000.0, 0.0), "grid beyond the load: cheap-hour charging")
        self.assertEqual(charging(300, 500, 100), (200.0, 100.0, 0.0), "both at once")
        self.assertEqual(charging(500, 0, 0), (0.0, 0.0, 500.0), "the battery covers the house")
        self.assertIsNone(charging(None, 300, 0))
        self.assertIsNone(charging(400, 300, None), "without a grid value nothing is known")

    def test_mix_from_solar_and_grid_charging_and_proportional_discharge(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "print_energy.json"
            t = at(16, 10)
            book = EnergyBook(path, Clock(t))
            self.assertIsNone(book.battery_share(), "nothing seen: origin unknown")

            def hour(solar, grid, load):
                nonlocal t
                for _ in range(60):
                    t += 60
                    book.battery_sample(t, solar, grid, load)
            book.battery_sample(t, 1400, 0, 400)                       # the first value only starts the clock
            hour(1400, 0, 400)                                         # 1 kWh from the sun
            self.assertAlmostEqual(book.battery["sun"], 1.0)
            self.assertEqual(book.battery_share(), 1.0)
            hour(0, 1356, 356)                                         # 1 kWh from the grid (cheap hours)
            self.assertAlmostEqual(book.battery["grid"], 1.0)
            self.assertAlmostEqual(book.battery_share(), 0.5)
            hour(0, 0, 500)                                            # 0.5 kWh out: both lose a quarter
            self.assertAlmostEqual(book.battery["sun"], 0.75, places=3)
            self.assertAlmostEqual(book.battery["grid"], 0.75, places=3)
            self.assertAlmostEqual(book.battery_share(), 0.5)
            hour(1000, 0, 400)                                         # 0.6 kWh sun on top
            self.assertAlmostEqual(book.battery_share(), 1.35 / 2.1, places=3)
            # a gap of over 15 min between two values changes nothing (EcoFlow is asked every 5 min: one may be missing)
            before = dict(book.battery)
            t += BATTERY_GAP + 1
            book.battery_sample(t, 0, 0, 5000)
            self.assertEqual((book.battery["sun"], book.battery["grid"]), (before["sun"], before["grid"]))
            book.flush()
            self.assertAlmostEqual(EnergyBook(path, Clock(t)).battery_share(), 1.35 / 2.1, places=3, msg="kept on disk")
            hour(0, 0, 5000)                                           # 5 kWh out of 2.1: used up
            self.assertIsNone(book.battery_share(), "what is left is of unknown origin")

    def test_battery_of_unknown_origin_counts_like_grid(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(at(16, 20))
            book = EnergyBook(Path(d) / "print_energy.json", clock)
            for _ in range(5):
                book.sample(PID, FILE, at(16, 20), clock.t, 600.0, ON_BATTERY)
                clock.t += 300
            s = settle(book.running(PID)[1], None, at(16, 20), clock.t, fixed(30.0), fixed(500.0))
            self.assertAlmostEqual(s["battery"], 0.2)
            self.assertAlmostEqual(s["batteryUnknown"], 0.2)
            self.assertIsNone(s["batteryShare"], "„Akku“ without a share")
            self.assertAlmostEqual(s["costCt"], 0.2 * 30.0, msg="no grid: the print's average price")
            self.assertAlmostEqual(s["co2G"], 0.2 * 500.0)


# --- 25.3 CO₂ ------------------------------------------------------------------------------------------------------

class Co2Tests(unittest.IsolatedAsyncioTestCase):
    def test_parse_actual_else_forecast_and_hourly_values(self):
        t = int(at(16, 12))
        data = {"unix_seconds": [t, t + 900, t + 1800, t + 2700, "x"],
                "co2eq": [410.0, None, None, -5.0, 1.0], "co2eq_forecast": [999.0, 380.5, None, 300.0]}
        self.assertEqual(parse_co2(data, t), {t: 410.0, t + 900: 380.5, t + 2700: 300.0},
                         "actual first, else the forecast; a slot with neither is left out")
        hourly = parse_co2({"unix_seconds": [t, t + 3600], "co2eq": [400.0, 420.0]}, t)
        self.assertEqual(hourly[t + 2700], 400.0, "an hourly value fills its quarters")
        with self.assertRaises(ValueError):
            parse_co2({"unix_seconds": [t], "price": [1.0]}, t)

    async def test_fetched_with_the_prices_kept_and_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            now = [at(16, 14)]
            path = Path(d) / "power_prices.json"
            p = PowerPrices(path, clock=lambda: now[0])
            urls = []
            t0 = int(at(16, 0))

            async def fetch(url):
                urls.append(url)
                ts = list(range(t0, t0 + 2 * 86400, 900))
                if "/co2eq?" in url:
                    return {"unix_seconds": ts, "co2eq": [450.0] * 60, "co2eq_forecast": [500.0] * len(ts)}
                return {"unix_seconds": ts, "price": [120.0] * len(ts)}
            self.assertTrue(await p.refresh(fetch))
            self.assertEqual(len(urls), 2)
            self.assertTrue(urls[1].startswith("https://api.energy-charts.info/co2eq?"))
            self.assertEqual(set(urls[1].split("?")[1].split("&")), {"country=de", "start=2026-12-16", "end=2026-12-18"},
                             "only the country and the days – no user data")
            self.assertEqual(p.co2_of(t0), (450.0, True), "the actual value")
            self.assertEqual(p.co2_of(t0 + 70 * 900 + 100), (500.0, True), "the forecast where no actual value is")
            self.assertEqual(p.co2_of(int(at(20, 0))), (CO2_FALLBACK, False), "nothing known: the documented 380 g")
            self.assertEqual(PowerPrices(path, clock=lambda: now[0]).co2, p.co2, "kept on disk with the prices")

            async def no_co2(url):
                if "/co2eq?" in url:
                    raise OSError("keine Verbindung")
                return await fetch(url)
            now[0] += 3 * 3600
            with self.assertLogs("makerslice.power", "WARNING") as cm:
                self.assertTrue(await p.refresh(no_co2), "the prices still come")
                await p.refresh(no_co2)
            self.assertEqual(len(cm.output), 1, "logged once")
            self.assertEqual(p.co2_of(t0)[0], 450.0, "old values kept")
            # kept 50 h like the prices, then dropped
            now[0] = t0 + 2 * 86400 + 60 * 3600
            p._prune(now[0])
            self.assertEqual(p.co2_of(t0), (CO2_FALLBACK, False))
            self.assertEqual(power.KEEP_BEFORE, 50 * 3600)

    def test_material_factors_and_mass_text(self):
        self.assertEqual(material_factor("PETG", "Basic"), 3.4)
        self.assertEqual(material_factor("PLA", None), 2.0)
        self.assertEqual(material_factor("PLA", "Glow"), 2.5)
        self.assertEqual(material_factor("PLA-GLOW"), 2.5)
        self.assertEqual(material_factor("ASA"), 3.0)
        self.assertEqual(material_factor(None), 3.0)
        mats = [("PETG", "Basic"), None, None, ("PLA", "Glow")]
        self.assertAlmostEqual(material_co2([40.0, 0.0, 0.0, 10.0], mats), 40 * 3.4 + 10 * 2.5)
        self.assertAlmostEqual(material_co2([0.0, 5.0], mats), 15.0, msg="a head without a known material: 3.0")
        self.assertIsNone(material_co2(None, mats))
        self.assertIsNone(material_co2([0.0, 0.0], mats))
        self.assertEqual((mass(912.4), mass(999.4), mass(999.6), mass(1449.0), mass(12.0)),
                         ("912 g", "999 g", "1,0 kg", "1,4 kg", "12 g"))


# --- 25.4 the report -----------------------------------------------------------------------------------------------

SPLIT = {"kWh": 1.6, "sun": 0.0, "battery": 0.2, "batterySun": 0.16, "batteryGrid": 0.04, "batteryUnknown": 0.0,
         "grid": 1.4, "batteryShare": 0.8, "eco": True, "costCt": 41.0, "avgCt": 29.1, "spot": True, "co2G": 700.0,
         "avgCo2": 480.0, "co2Measured": True}
COST = {"total": 4.02, "material": 0.65, "electricity": 0.41, "machine": 2.96}


class ReportTextTests(unittest.TestCase):
    def report(self, state="complete", **kw):
        args = dict(printer="U1", printer_id=PID, file="Platte 1/Nacht_17-12_8Paare_2Linse.gcode", state=state,
                    start=at(16, 19, 14), end=at(17, 5, 48), seconds=at(17, 5, 48) - at(16, 19, 14),
                    slicer=7 * 3600 + 49 * 60, split=SPLIT, cost=COST, parts=17, material_g=200.0, hints=[])
        args.update(kw)
        return build(**args)

    def test_complete_report_as_wished(self):
        r = self.report()
        self.assertEqual(r["lines"], [
            "✅ Fertig: Nacht_17-12_8Paare_2Linse",
            "19:14–5:48 · 10 h 34 min (Slicer 7 h 49 min)",
            "Strom 1,6 kWh: Netz 1,4 · Akku 0,2 (~80 % Sonne) · Sonne direkt 0,0 kWh",
            "Kosten 4,02 €: Material 0,65 € · Strom 0,41 € (Ø 29,1 ct/kWh) · Maschine 2,96 € · je Teil 0,24 € (17 Teile)",
            "CO₂ ≈ 900 g: Strom 700 g (Netz Ø 480 g/kWh) · Material 200 g",
            "Hinweise: keine"])
        self.assertEqual(r["text"], "\n".join(r["lines"]))
        self.assertEqual((r["title"], r["state"], r["start"], r["end"]),
                         (r["lines"][0], "complete", round(at(16, 19, 14)), round(at(17, 5, 48))))
        json.dumps(r)

    def test_cancelled_and_error_titles_and_lines_without_data_left_out(self):
        r = self.report("cancelled", split=None, cost=None, material_g=None, hints=None, slicer=None)
        self.assertEqual(r["lines"], ["⛔ Abgebrochen: Nacht_17-12_8Paare_2Linse", "19:14–5:48 · 10 h 34 min"])
        r = self.report("error", seconds=0, hints=["Bett ab Schicht 2: 80 °C statt 70 °C", "Rückzug kurz"],
                        split={**SPLIT, "eco": False, "kWh": 0.42, "co2Measured": False, "co2G": 1300.0},
                        cost={**COST, "material": None}, parts=1)
        self.assertEqual(r["lines"], [
            "⚠️ Fehler: Nacht_17-12_8Paare_2Linse",
            "Ende 5:48 (Slicer 7 h 49 min)",
            "Strom 0,42 kWh: Netz 0,42 kWh (ohne EcoFlow-Werte)",
            "Kosten 4,02 €: Strom 0,41 € (Ø 29,1 ct/kWh) · Maschine 2,96 €",
            "CO₂ ≈ 1,5 kg: Strom 1,3 kg (Netz Ø 480 g/kWh, Richtwert) · Material 200 g",
            "Hinweise: Bett ab Schicht 2: 80 °C statt 70 °C · Rückzug kurz"])
        r = self.report(split={**SPLIT, "batteryShare": None, "battery": 0.0})
        self.assertIn("Strom 1,6 kWh: Netz 1,4 · Akku 0,0 · Sonne direkt 0,0 kWh", r["lines"], "unknown mix: no share")
        r = self.report(split={**SPLIT, "spot": False, "avgCt": 35.0})
        self.assertIn("Strom 0,41 € (Ø 35,0 ct/kWh, fester Preis)", r["lines"][3], "no spot prices: the fixed price")
        for state in ("complete", "cancelled", "error"):
            for kw in ({}, {"split": None}, {"cost": None, "hints": None}, {"hints": ["a\nb", " "]}):
                r = self.report(state, **kw)
                self.assertTrue(all(ln.strip() for ln in r["lines"]), (state, kw))
                self.assertNotIn("\n\n", r["text"])
                self.assertEqual(len(r["text"].split("\n")), len(r["lines"]), "one line each")

    def test_display_name(self):
        self.assertEqual(display_name("Platte 1/box.GCODE"), "box")
        self.assertEqual(display_name("box"), "box")


class PartsTests(unittest.TestCase):
    def test_parts_from_the_status_without_towers_and_stopped_objects(self):
        self.assertEqual(gcodecheck.status_parts(objects(3)), 3, "the wipe tower is not a part")
        self.assertEqual(gcodecheck.status_parts(objects(3), ["teil_id_1_copy_0"]), 2, "a stopped object never comes off")
        self.assertIsNone(gcodecheck.status_parts([]))
        self.assertEqual(gcodecheck.status_parts([{"name": "a", "polygon": [], "center": None},
                                                  {"name": "b", "polygon": [], "center": None}]), 2)
        for name in ("wipe_tower", "Prime Tower", "purge_block", "WIPE"):
            self.assertTrue(gcodecheck.is_helper(name), name)
        for name in ("Teil_1", "primel", "Wiper_Halter.stl"):
            self.assertFalse(gcodecheck.is_helper(name), name)
        objs = gcodecheck.objects(["EXCLUDE_OBJECT_DEFINE NAME=box_id_0_copy_0 CENTER=20,20 POLYGON=[[10,10],[30,10],[30,30]]",
                                   "EXCLUDE_OBJECT_DEFINE NAME=wipe_tower CENTER=200,200 POLYGON=[[190,190],[210,210]]"])
        self.assertEqual(gcodecheck.parts(objs), 1, "also for the cost per part before the print")


# --- the whole way: a print on the fake U1, the report, exactly once ---------------------------------------------

class ReportDriver(FakeDriver):
    async def file_grams(self, name):
        return [40.0, 0.0, 0.0, 10.0]

    async def file_estimate(self, name):
        return 50 * 60


class ReportRig(Rig):
    """The fake U1 with a print file; time.time follows the fake clock (the cost book's end); the owner's netzpi
    folder is a temporary directory; EcoFlow values are set by the test."""

    def __init__(self, d: str, now: float):
        super().__init__(d, now)
        self.driver = ReportDriver(self.st)
        self.rt.driver = self.driver
        self.st.filaments = [LoadedFilament(True, None, "PETG", "Basic"), LoadedFilament(False), LoadedFilament(False),
                             LoadedFilament(True, None, "PLA", "Glow")]
        self.st.objects = objects(3)
        self.spool_dir = Path(d) / "spool"
        self.spool_dir.mkdir()
        self.reports: list[dict] = []
        self.start = now
        self.live: dict | None = dict(NIGHT_GRID)
        self.wire()

    def wire(self) -> None:
        self.alerts = Alerts(Path(self.d), Path(self.d) / "alerts-work", Spool(self.spool_dir), NS(),
                             NS(add=lambda *a, **k: self.log.append(a)))
        self.hub.add_reporter(self.reports.append)
        self.hub.add_reporter(self.alerts.report)
        self.hub.power.co2.update({int(at(16, 0)) + 900 * i: 480.0 for i in range(4 * 48)})

    def prices(self, *args, **kw) -> None:
        """As a fetch does: in memory and in power_prices.json (a restart reads them back)."""
        super().prices(*args, **kw)
        self.hub.power._save()

    def restart(self) -> None:
        super().restart()
        self.rt.driver = self.driver
        self.wire()

    async def tick(self, seconds: float = 0, **status) -> None:
        self.clock[0] += seconds
        if self.live is not None:
            self.hub.solar.live = {**self.live, "at": self.clock[0]}
        if self.st.state == "printing" and status.get("state", "printing") in ("printing", "complete", "cancelled", "error"):
            status.setdefault("totalDuration", self.clock[0] - self.start)
            status.setdefault("printDuration", max(0.0, self.clock[0] - self.start - 300))
        await super().tick(0, **status)
        await self.delivered()

    async def delivered(self) -> None:
        while self.alerts.tasks:
            await asyncio.gather(*list(self.alerts.tasks))

    async def print_until(self, end: float, step: float = 300, total: float = 3600) -> None:
        """Polls every `step` until `end`; the progress of a print of `total` seconds."""
        while self.clock[0] + step <= end:
            await self.tick(step, progress=min(0.99, (self.clock[0] + step - self.start) / total))

    def spooled(self) -> list[dict]:
        return [json.loads(p.read_text()) for p in sorted(self.spool_dir.glob("*.json"))]


class PrintEndTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = ReportRig(self.tmp.name, at(16, 22, 30))
        self.r.prices()                                              # spot 25 ct until 23:00, 11.5 ct after
        self.clock_patch = mock.patch("time.time", lambda: self.r.clock[0])
        self.clock_patch.start()

    async def asyncTearDown(self):
        self.clock_patch.stop()
        self.tmp.cleanup()

    async def start_print(self) -> None:
        await self.r.tick(state="printing", fileName=FILE, progress=0.0, totalDuration=0.0, printDuration=0.0)

    EXPECTED = [
        "✅ Fertig: Nacht",
        "22:30–23:30 · 1 h (Slicer 50 min)",
        "Strom 0,15 kWh: Netz 0,15 · Akku 0,00 · Sonne direkt 0,00 kWh",
        # 0.075 kWh at 25 × 1.19 + 15.3 = 45.05 ct, 0.075 kWh at 11.5 × 1.19 + 15.3 = 28.985 ct → 5.55 ct, Ø 37.0 ct;
        # material 40 g PETG + 10 g PLA at 20 €/kg; machine 1 h × 0.2798 €
        "Kosten 1,34 €: Material 1,00 € · Strom 0,06 € (Ø 37,0 ct/kWh) · Maschine 0,28 € · je Teil 0,45 € (3 Teile)",
        # 0.15 kWh × 480 g + 40 g × 3.4 + 10 g × 2.5
        "CO₂ ≈ 233 g: Strom 72 g (Netz Ø 480 g/kWh) · Material 161 g",
    ]

    async def test_complete_print_is_reported_once_through_every_channel(self):
        r = self.r
        await self.start_print()
        await r.print_until(at(16, 23, 30))
        self.assertEqual(r.reports, [], "no report while it prints")
        await r.tick(at(16, 23, 30) - r.clock[0], state="complete", progress=1.0)
        self.assertEqual(len(r.reports), 1)
        rep = r.reports[0]
        self.assertEqual(rep["lines"], self.EXPECTED)
        # (b) the event log, (a) netzpi through the alerts path – once, without a picture, in the group „Druck fertig“
        self.assertIn("\n".join(self.EXPECTED), r.messages())
        spooled = r.spooled()
        self.assertEqual(len(spooled), 1)
        self.assertEqual((spooled[0]["titel"], spooled[0]["stufe"], spooled[0]["art"], spooled[0].get("bild")),
                         ("U1: ✅ Fertig: Nacht", "info", "report", None))
        self.assertEqual(spooled[0]["text"], "\n".join(self.EXPECTED[1:]))
        self.assertIn("Meldung an netzpi: ✅ Fertig: Nacht", r.messages())
        # the cost book has the same electricity as the report (spot price with the tariff, not the fixed 0.35 €)
        e = r.hub.costs.entries[-1]
        self.assertEqual((e["electricity"], e["total"], e["kWh"]), (0.06, 1.34, 0.15))
        # (c) the history row
        jobs = [{"file": FILE, "end": at(16, 23, 30) + 20, "status": "completed"}, {"file": FILE, "end": at(16, 20)}]
        r.hub.energy.attach(PID, jobs)
        self.assertEqual(jobs[0]["report"], {"title": "✅ Fertig: Nacht", "lines": self.EXPECTED})
        self.assertIsNone(jobs[1]["report"])
        # the same end seen again (state flapping), later polls, a restart: never a second report
        await r.tick(30)
        await r.tick(10, state="printing")
        await r.tick(10, state="complete")
        r.restart()
        await r.tick(60)
        await r.tick(60)
        self.assertEqual((len(r.reports), len(r.spooled()), len(r.hub.energy.reports)), (1, 1, 1))
        self.assertEqual(r.hub.energy.prints, {}, "nothing left waiting")

    async def test_cancelled_and_error_reports_follow_their_alert_switch(self):
        r = self.r
        r.alerts.groups["finished"] = False                       # „Druck fertig“ off: not the failures
        await self.start_print()
        await r.print_until(at(16, 22, 50))
        await r.tick(at(16, 22, 50) - r.clock[0], state="cancelled", progress=0.4)
        rep = r.reports[-1]
        self.assertEqual(rep["lines"][:2], ["⛔ Abgebrochen: Nacht", "22:30–22:50 · 20 min (Slicer 50 min)"])
        # material up to the progress (1/3 of 1,00 €), 0.05 kWh at 45.05 ct, 20 min machine
        self.assertEqual(rep["lines"][3], "Kosten 0,44 €: Material 0,33 € · Strom 0,02 € (Ø 45,0 ct/kWh) · Maschine 0,09 € · "
                                          "je Teil 0,15 € (3 Teile)")
        self.assertEqual([m["art"] for m in r.spooled()], ["reportFailed"])
        # a new print of the same file that ends with an error
        r.start = r.clock[0] + 600
        r.clock[0] += 600
        await self.start_print()
        await r.print_until(r.start + 1800)
        await r.tick(300, state="error", progress=0.5)
        self.assertEqual([x["lines"][0] for x in r.reports], ["⛔ Abgebrochen: Nacht", "⚠️ Fehler: Nacht"])
        self.assertEqual(len(r.spooled()), 2)
        # a finished print with „Druck fertig“ off: report in the log and the history, no message
        r.start = r.clock[0] + 600
        r.clock[0] += 600
        await self.start_print()
        await r.print_until(r.start + 1200)
        await r.tick(300, state="complete", progress=1.0)
        self.assertEqual(len(r.reports), 3)
        self.assertEqual(len(r.spooled()), 2)
        self.assertEqual(len(r.hub.energy.reports), 3)

    async def test_accumulation_survives_a_restart_during_the_print(self):
        r = self.r
        r.live = dict(SUNNY)
        await self.start_print()
        await r.print_until(at(16, 23, 10))                       # 40 min in the sun
        on_disk = json.loads((Path(self.tmp.name) / "print_energy.json").read_text())
        self.assertEqual([k.split("|")[0] for k in on_disk["prints"]], [PID], "kept under printer|start")
        r.restart()                                               # MakerSlice restarts, the print goes on
        r.live = dict(NIGHT_GRID)
        await r.tick(300)
        await r.print_until(at(16, 23, 30))                       # 20 min from the grid
        await r.tick(at(16, 23, 30) - r.clock[0], state="complete", progress=1.0)
        self.assertEqual(len(r.reports), 1)
        self.assertEqual(r.reports[0]["lines"][2], "Strom 0,15 kWh: Netz 0,05 · Akku 0,00 · Sonne direkt 0,10 kWh · durch Sonne gespart 0,04 €")
        # only the grid part costs: 0.05 kWh × 28.985 ct = 1.4 ct
        self.assertTrue(r.reports[0]["lines"][3].startswith("Kosten 1,29 €: Material 1,00 € · Strom 0,01 € (Ø 29,0 ct/kWh)"),
                        r.reports[0]["lines"][3])

    async def test_an_end_whose_report_a_restart_cut_off_is_reported_on_the_next_start(self):
        r = self.r
        r.live = dict(ON_BATTERY)
        r.hub.energy.battery = {"sun": 3.0, "grid": 1.0, "at": None}
        await self.start_print()
        await r.print_until(at(16, 23, 30))

        async def died(*args, **kw):                              # the process ended right after seeing the end
            return None
        with mock.patch.object(r.hub, "take_spools", died):
            await r.tick(at(16, 23, 30) - r.clock[0], state="complete", progress=1.0)
        self.assertEqual(r.reports, [])
        self.assertEqual([p["ended"]["state"] for p in r.hub.energy.prints.values()], ["complete"])
        r.restart()
        await r.tick(60)
        self.assertEqual(len(r.reports), 1, "reported on the first status after the start")
        self.assertEqual(r.reports[0]["lines"][1], "22:30–23:30 · 1 h (Slicer 50 min)")
        self.assertEqual(r.reports[0]["lines"][2], "Strom 0,15 kWh: Netz 0,00 · Akku 0,15 (~75 % Sonne) · Sonne direkt 0,00 kWh · durch Sonne gespart 0,04 €")
        self.assertEqual(len(r.hub.costs.entries), 1, "booked once")
        self.assertEqual(len(r.spooled()), 1)
        r.restart()
        await r.tick(60)
        self.assertEqual((len(r.reports), len(r.spooled()), len(r.hub.costs.entries)), (1, 1, 1), "nothing new")

    async def test_a_print_that_ended_while_makerslice_was_off(self):
        r = self.r
        await self.start_print()
        await r.print_until(at(16, 23, 15))
        r.hub.energy.flush()                                      # MakerSlice stops at 23:15 …
        r.restart()
        r.clock[0] = at(16, 23, 40)                               # … the print ends at 23:30, back at 23:40
        await r.tick(0, state="complete", progress=1.0, totalDuration=3600.0, printDuration=3300.0)
        self.assertEqual(len(r.reports), 1)
        self.assertEqual(r.reports[0]["lines"][1], "22:30–23:30 · 1 h (Slicer 50 min)", "the end from Klipper's busy time")
        self.assertEqual(r.reports[0]["lines"][2], self.EXPECTED[2], "the sampled 45 min scaled to the print time")
        await r.tick(60)
        self.assertEqual(len(r.reports), 1)

    async def test_a_print_without_an_end_to_book_leaves_no_report(self):
        r = self.r
        await self.start_print()
        await r.print_until(at(16, 23))
        await r.tick(300, state="standby")                        # the printer restarted: nothing to book
        self.assertEqual((r.reports, r.hub.energy.prints), ([], {}))

    async def test_reports_made_before_alerts_start_wait_for_them(self):
        r = self.r
        r.hub.reporters.clear()
        await self.start_print()
        await r.print_until(at(16, 23))
        await r.tick(300, state="complete", progress=1.0)
        self.assertEqual(len(r.hub._report_queue), 1)
        got = []
        r.hub.add_reporter(got.append)
        self.assertEqual([x["lines"][0] for x in got], ["✅ Fertig: Nacht"])
        self.assertEqual(r.hub._report_queue, [])


if __name__ == "__main__":
    unittest.main()
