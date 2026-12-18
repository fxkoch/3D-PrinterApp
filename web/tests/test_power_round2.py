"""Stromgünstig starten, Trocknen bei Bedarf, EcoFlow (API.md 24): the start-plan optimiser and its execution, the
humidity rule, EcoFlow signing / quota parsing / solar profile and the effective price – fake clock, fake prices, a fake
EcoFlow answer, a fake printer. No network, no real printer, no real keys."""
from __future__ import annotations

import asyncio
import json
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import support

from aiohttp.test_utils import TestClient, TestServer

from makerslice_web import ecoflow, startplan
from makerslice_web.ecoflow import SolarProfile, parse_quota, sign, sign_string, signed_headers
from makerslice_web.errors import ApiError
from test_power_plans import PID, T0, FakeDriver, Rig, at, settled_empty

FILE = "Platte 1/box.gcode"
HOUR = 3600
# Obviously made-up credentials for the tests (never real ones)
FAKE_CRED = {"accessKey": "TESTACCESSKEY0001", "secretKey": "TESTSECRETKEY0001", "serial": "TESTSERIAL0001"}


class StartDriver(FakeDriver):
    """The fake U1 with a print file: the slicer's estimate and the start are recorded. `delay`: the estimate takes
    that long (lets two requests interleave)."""

    def __init__(self, st, estimate: float | None = 4 * HOUR):
        super().__init__(st)
        self.estimate = estimate
        self.started: list[str] = []
        self.delay = 0.0

    async def file_estimate(self, name):
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.estimate

    async def start_file(self, path):
        self.started.append(path)


class StartRig(Rig):
    def __init__(self, d: str, now: float = T0, estimate: float | None = 4 * HOUR):
        super().__init__(d, now)
        self.driver = StartDriver(self.st, estimate)
        self.rt.driver = self.driver

    async def plan_start(self, finish_by="07:30", **extra):
        """As the page does: the preview the dialog shows, then the command with that start as expectAt (unless the
        test sets expectAt itself)."""
        if "expectAt" not in extra:
            prev = await self.hub.start_preview(self.rt, FILE, finish_by)
            extra["expectAt"] = prev["at"] if prev["mode"] == "plan" else None
        await self.hub.command(PID, {"command": "plan", "kind": "start", "path": FILE, "finishBy": finish_by,
                                     "confirm": True, **extra})
        await self.settle()

    def start_plans(self) -> list[dict]:
        return [p for p in self.plans() if p["kind"] == "start"]


async def observe(r: Rig, seconds: float, step: float = 300, **status) -> None:
    """`seconds` of observable polls `step` apart (the humidity hour counts only observed time, API.md 24.2)."""
    left = seconds
    while left > 0:
        dt = min(step, left)
        await r.tick(dt, **status)
        left -= dt


def prices_of(table):
    """table: [(from epoch, to epoch, ct/kWh)] → price_of(slot) (None outside)."""
    def price_of(slot):
        return next((p for a, b, p in table if a <= slot < b), None)
    return price_of


def sub(d: str, name: str) -> str:
    """A second state dir inside the test's temporary directory."""
    path = Path(d) / name
    path.mkdir()
    return str(path)


def set_credentials(hub) -> None:
    hub.solar.vault.write_json("ecoflow.json", dict(FAKE_CRED))


def quota_answer(data: dict, code="0") -> dict:
    return {"code": code, "message": "Success" if code == "0" else "Signatur falsch", "data": data,
            "eagleEyeTraceId": "", "tid": ""}


# --- 24.1 the optimiser ------------------------------------------------------------------------------------------------

class OptimiserTests(unittest.TestCase):
    NIGHT = {"from": "22:00", "to": "06:30"}

    def test_cheapest_start_with_the_finish_and_its_buffer_respected(self):
        now = at(16, 18)
        price = prices_of([(at(16, 0), at(16, 23), 25.0), (at(16, 23), at(17, 8), 11.5), (at(17, 8), at(18, 0), 28.0)])
        r = startplan.optimise(now, at(17, 7, 30), 4 * HOUR, 600, 150, price)
        self.assertEqual((r["mode"], r["at"]), ("plan", int(at(16, 23))), "the first cheap slot")
        self.assertEqual(r["end"], at(17, 3, 10), "start-up 10 min + 4 h")
        self.assertAlmostEqual(r["costNowCt"], 0.15 * (4 + 1 / 6) * 25, delta=0.01)
        self.assertAlmostEqual(r["savingCt"], 0.15 * (4 + 1 / 6) * (25 - 11.5), delta=0.01)
        # finish by 3:20: the end + 20 min must fit – the start moves forward into the dearer evening
        r = startplan.optimise(now, at(17, 3, 20), 4 * HOUR, 600, 150, price)
        self.assertEqual(r["mode"], "plan")
        self.assertEqual(r["at"], int(at(16, 22, 45)), "15-min steps, latest that fits")
        self.assertLessEqual(r["end"] + startplan.BUFFER, at(17, 3, 20))
        self.assertLessEqual(r["latest"], at(16, 22, 50))
        self.assertGreater(r["latest"], at(16, 22, 49))
        # not reachable at all: start now
        r = startplan.optimise(now, at(16, 22), 4 * HOUR, 600, 150, price)
        self.assertEqual((r["mode"], r["reason"], r["at"]), ("now", "late", None))

    def test_never_starts_inside_the_night_window_and_the_quiet_factor_counts(self):
        now = at(16, 18)
        price = prices_of([(at(16, 0), at(16, 22), 40.0), (at(16, 22), at(17, 6, 30), 5.0), (at(17, 6, 30), at(18, 0), 40.0)])
        r = startplan.optimise(now, at(17, 9), 4 * HOUR, 600, 150, price, self.NIGHT)
        self.assertEqual(r["mode"], "plan")
        self.assertEqual(r["at"], int(at(16, 21, 45)), "the last start before the night window, never inside it")
        nights = startplan.night_intervals(self.NIGHT, now, now + 2 * 86400)
        self.assertFalse(startplan.inside(r["at"], nights))
        # 10 min start-up, 5 min printing before 22:00, the remaining 3 h 55 min 1.35× slower in the window
        self.assertAlmostEqual(r["end"], at(16, 22) + (4 * HOUR - 300) * startplan.QUIET_FACTOR, places=3)
        # the same print without a night window ends after 4 h 10 min
        plain = startplan.optimise(now, at(17, 9), 4 * HOUR, 600, 150, price)
        self.assertEqual(plain["end"] - plain["at"], 4 * HOUR + 600)

    def test_the_start_up_never_reaches_into_the_night_and_no_allowed_start_says_so(self):
        now = at(16, 18)
        price = prices_of([(at(16, 0), at(16, 22), 40.0), (at(16, 22), at(17, 6, 30), 5.0), (at(17, 6, 30), at(18, 0), 40.0)])
        # 20 min start-up: a start at 21:45 would heat and probe until 22:05 – the last allowed start is 21:30
        r = startplan.optimise(now, at(17, 9), 4 * HOUR, 1200, 150, price, self.NIGHT)
        self.assertEqual((r["mode"], r["at"]), ("plan", int(at(16, 21, 30))))
        nights = startplan.night_intervals(self.NIGHT, now, now + 2 * 86400)
        self.assertTrue(startplan.night_blocked(at(16, 21, 45), 1200, nights))
        self.assertFalse(startplan.night_blocked(at(16, 21, 40), 1200, nights), "ends right at 22:00")
        self.assertTrue(startplan.night_blocked(at(16, 23), 0, nights), "inside it")
        self.assertFalse(startplan.night_blocked(at(17, 6, 30), 1200, nights), "the window is over")
        # already night, and every start up to the latest one lies in it: start now, with its own reason
        r = startplan.optimise(at(16, 22, 30), at(17, 6), 2 * HOUR, 600, 150, price, self.NIGHT)
        self.assertEqual((r["mode"], r["reason"], r["at"]), ("now", "night", None))
        # without a night window the same request plans (nothing is blocked)
        r = startplan.optimise(at(16, 22, 30), at(17, 6), 2 * HOUR, 600, 150, price)
        self.assertNotEqual(r["reason"], "night")

    def test_quiet_window_duration_factor(self):
        nights = startplan.night_intervals(self.NIGHT, at(16, 20), at(17, 12))
        self.assertIn((at(16, 22), at(17, 6, 30)), nights)
        q = startplan.QUIET_FACTOR
        # 1 h before the window at full pace, the second hour of work takes q hours inside it
        self.assertAlmostEqual(startplan.finish_time(at(16, 21), 2 * HOUR, 0, nights), at(16, 22) + q * HOUR)
        # longer than the window: out of it at 6:30, the rest at full pace again
        work = 1 * HOUR + 8.5 * HOUR / q + 0.5 * HOUR
        self.assertAlmostEqual(startplan.finish_time(at(16, 21), work, 0, nights), at(17, 7))
        # quiet mode „Ganz leise“ by hand: the whole print is slower
        self.assertAlmostEqual(startplan.finish_time(at(16, 10), 2 * HOUR, 600, [], slow_all=True),
                               at(16, 10) + 600 + 2 * HOUR * q)
        # the measured value of the tempo limit (night of 16./17.12.2026), the same the remaining time uses
        from makerslice_web.hub import PrinterHub
        self.assertEqual((q, PrinterHub.QUIET_LIMIT_FACTOR), (1.05, 1.05))

    def test_less_than_5_ct_or_no_prices_starts_now(self):
        now = at(16, 18)
        # 25 ct now, 22 ct at night: 0.625 kWh × 3 ct < 5 ct
        small = prices_of([(at(16, 0), at(16, 23), 25.0), (at(16, 23), at(18, 0), 22.0)])
        r = startplan.optimise(now, at(17, 7, 30), 4 * HOUR, 600, 150, small)
        self.assertEqual((r["mode"], r["reason"]), ("now", "small"))
        # a long print with a cheap night: well above 5 ct
        r = startplan.optimise(now, at(17, 20), 8 * HOUR, 600, 150, small)
        self.assertEqual(r["mode"], "now", "8 h × 0.15 kW × 3 ct = 3.6 ct: still below 5 ct")
        # no prices (or not for the whole print): now
        r = startplan.optimise(now, at(17, 7, 30), 4 * HOUR, 600, 150, lambda s: None)
        self.assertEqual((r["mode"], r["reason"]), ("now", "prices"))
        r = startplan.optimise(now, at(17, 7, 30), 4 * HOUR, 600, 150, prices_of([(at(16, 0), at(16, 20), 25.0)]))
        self.assertEqual(r["mode"], "now", "prices end before the print would")
        # now is already the cheapest
        r = startplan.optimise(now, at(17, 7, 30), 4 * HOUR, 600, 150, prices_of([(at(16, 0), at(16, 23), 10.0),
                                                                                (at(16, 23), at(18, 0), 30.0)]))
        self.assertEqual((r["mode"], r["reason"]), ("now", "cheapest"))

    def test_finish_by_parsing_and_default(self):
        now = at(16, 14)
        self.assertEqual(startplan.parse_finish_by("07:30", now), at(17, 7, 30))
        self.assertEqual(startplan.parse_finish_by("7:30", now), at(17, 7, 30))
        self.assertEqual(startplan.parse_finish_by("15:00", now), at(16, 15), "later today")
        self.assertEqual(startplan.parse_finish_by(at(17, 9), now), at(17, 9))
        for bad in ("25:00", "abc", "", True, None, at(16, 13), at(19, 0)):
            self.assertIsNone(startplan.parse_finish_by(bad, now), bad)
        # the next 7:30 when the print fits before it, else now + duration + 1 h (5-min steps)
        self.assertEqual(startplan.default_finish_by(now, at(16, 18, 10)), at(17, 7, 30))
        self.assertEqual(startplan.default_finish_by(at(16, 22), at(17, 7, 20)), at(17, 8, 20))
        self.assertEqual(startplan.default_finish_by(at(17, 6), at(17, 7, 12)), at(17, 8, 15), "7:12 + 20 min > 7:30")
        self.assertEqual(startplan.default_finish_by(at(17, 6), at(17, 7, 10)), at(17, 7, 30), "just fits")


# --- 24.1 the start plan in the hub ----------------------------------------------------------------------------------

class StartPlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_and_plan_then_a_start_through_the_normal_path_after_waiting_while_busy(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            prev = await r.hub.start_preview(r.rt, FILE)
            self.assertFalse(prev["available"], "no prices: the dialog shows no option")
            r.prices()
            prev = await r.hub.start_preview(r.rt, FILE)
            self.assertTrue(prev["available"])
            self.assertEqual((prev["finishBy"], prev["finishByText"]), (at(17, 7, 30), "07:30"), "default: the next 7:30")
            self.assertEqual((prev["mode"], prev["at"]), ("plan", int(at(16, 23))))
            # 8.44 ct at the spot price, told in real money with VAT: × 1.19 = 10.04 ct (API.md 25.1)
            self.assertEqual(prev["text"], "Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 10 ct")
            json.dumps(prev)
            with self.assertRaises(ApiError):
                await r.hub.start_preview(r.rt, FILE, "33:00")
            with self.assertRaises(ApiError) as e:
                await r.plan_start("07:30", expectAt=None)               # the dialog said „startet sofort“
            self.assertEqual(e.exception.code, "plan_changed")
            await r.plan_start("07:30", headMap=[1, 0, 2, 3], expectAt=prev["at"])
            plans = r.start_plans()
            self.assertEqual(len(plans), 1)
            p = plans[0]
            self.assertEqual((p["at"], p["end"], p["finishBy"], p["headMap"]),
                             (int(at(16, 23)), at(17, 3, 10), at(17, 7, 30), [1, 0, 2, 3]))
            self.assertEqual(r.driver.started, [], "the user consented to 23:00, not to now")
            text = r.hub.plans_json(r.rt)[0]["text"]
            self.assertEqual(text, "Druck „box.gcode“: Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 10 ct")
            self.assertIn("Geplant: " + text + " (fertig bis morgen 7:30 gewünscht)", r.messages())
            json.dumps(r.rt.state_json())
            with self.assertRaises(ApiError) as e:
                await r.plan_start("07:30")
            self.assertEqual(e.exception.code, "not_allowed_now", "one start plan per printer")
            await r.tick(at(16, 22, 59) - r.clock[0])
            self.assertEqual(r.driver.started, [])
            # due, but a macro from the touchscreen runs: waits (printer_working), then starts
            await r.tick(at(16, 23) - r.clock[0], klipperBusy=True)
            self.assertEqual(r.driver.started, [])
            self.assertTrue(r.hub.plans_json(r.rt)[0]["text"].endswith(" – wartet, bis der Drucker frei ist"))
            await r.tick(300, klipperBusy=False)
            self.assertEqual(r.driver.started, [FILE], "started through startFile")
            self.assertEqual(r.hub.next_map[PID], [1, 0, 2, 3], "with the head map the dialog chose")
            self.assertEqual(r.plans(), [], "done: gone")
            self.assertIn("Geplanter Druck „box.gcode“ startet jetzt (stromgünstig, fertig ca. morgen 3:10)", r.messages())
            self.assertIn("Druck gestartet: box.gcode (Kopf 1 → Spule 2, Kopf 2 → Spule 1)", r.messages())

    async def test_without_a_saving_it_starts_now_as_today(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices(lambda t: 250.0)                                     # flat: nothing to save
            # the dialog showed „Einplanen“ (a start at 23:00), the hub now finds nothing to save: asks again
            with self.assertRaises(ApiError) as e:
                await r.plan_start("07:30", expectAt=int(at(16, 23)))
            self.assertEqual((e.exception.status, e.exception.code), (409, "plan_changed"))
            self.assertEqual((r.driver.started, r.plans()), ([], []), "nothing started the user did not see")
            await r.plan_start("07:30", expectAt=None)
            self.assertEqual(r.driver.started, [FILE])
            self.assertEqual(r.plans(), [])
            self.assertTrue(any(m.startswith("Stromgünstig: Jetzt ist es am günstigsten – startet sofort") for m in r.messages()))
            # no prices at all, no estimate: also now
            r2 = StartRig(sub(d, "b"), estimate=None)
            await r2.tick()
            r2.prices()
            await r2.plan_start("07:30")
            self.assertEqual(r2.driver.started, [FILE])
            # finish by unreachable: now
            r3 = StartRig(sub(d, "c"))
            await r3.tick()
            r3.prices()
            await r3.plan_start("16:00")
            self.assertEqual(r3.driver.started, [FILE])
            self.assertTrue(any("Bis 16:00 nicht zu schaffen" in m for m in r3.messages()))

    async def test_a_plan_only_for_the_start_the_dialog_showed(self):
        """Review 16.12. (consent): prices change between the preview and „Einplanen“, an API call without expectAt."""
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices()
            prev = await r.hub.start_preview(r.rt, FILE)
            self.assertEqual((prev["mode"], prev["at"]), ("plan", int(at(16, 23))), "the dialog shows 23:00")
            # meanwhile new prices: midnight to 8:00 is cheaper now – a plan for 0:00 is not what the user confirmed
            r.prices(lambda t: 250.0 if t < at(17, 0) else 50.0 if t < at(17, 8) else 280.0)
            with self.assertRaises(ApiError) as e:
                await r.plan_start("07:30", expectAt=prev["at"])
            self.assertEqual((e.exception.status, e.exception.code), (409, "plan_changed"))
            self.assertIn("Die Strompreise haben sich geändert: Start morgen 0:00 · fertig ca. morgen 4:10",
                          e.exception.message, "the new text, to confirm again")
            self.assertEqual((r.plans(), r.driver.started), ([], []), "nothing planned, nothing started")
            # an API call without expectAt never plans a start nobody saw
            with self.assertRaises(ApiError) as e:
                await r.hub.command(PID, {"command": "plan", "kind": "start", "path": FILE, "finishBy": "07:30",
                                          "confirm": True})
            self.assertEqual(e.exception.code, "plan_changed")
            self.assertTrue(e.exception.message.startswith("Ohne bestätigte Startzeit wird nichts eingeplant: Start "
                                                           "morgen 0:00"))
            for bad in ("23:00", True, float("nan")):
                with self.assertRaises(ApiError) as e:
                    await r.plan_start("07:30", expectAt=bad)
                self.assertEqual((e.exception.status, e.exception.field), (400, "expectAt"))
            self.assertEqual((r.plans(), r.driver.started), ([], []))
            # the new start confirmed: planned at exactly that time (within a minute counts as the same start)
            prev = await r.hub.start_preview(r.rt, FILE)
            with self.assertRaises(ApiError):
                await r.plan_start("07:30", expectAt=prev["at"] + 60)
            await r.plan_start("07:30", expectAt=prev["at"] + 59)
            self.assertEqual([p["at"] for p in r.start_plans()], [int(at(17, 0))])
            self.assertEqual(r.driver.started, [])

    async def test_two_confirmations_at_once_make_one_start_plan(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices()
            r.driver.delay = 0.02                       # the preview waits for the printer: both requests interleave
            body = {"command": "plan", "kind": "start", "path": FILE, "finishBy": "07:30", "confirm": True,
                    "expectAt": int(at(16, 23))}
            results = await asyncio.gather(r.hub.command(PID, dict(body)), r.hub.command(PID, dict(body)),
                                           return_exceptions=True)
            errors = [x for x in results if isinstance(x, ApiError)]
            self.assertEqual(len(r.start_plans()), 1, "one start plan per printer")
            self.assertEqual([(x.status, x.code) for x in errors], [(409, "not_allowed_now")])
            self.assertEqual(r.driver.started, [])

    async def test_the_start_up_waits_for_the_night_to_be_far_enough_away(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d, now=at(16, 18))
            r.hub.night[PID] = {"from": "22:00", "to": "06:30"}
            r.hub.start_up_seconds = lambda pid: 1200.0               # learned: 20 min heating and probing
            await r.tick()
            r.prices(lambda t: 400.0 if t < at(16, 22) or t >= at(17, 6, 30) else 50.0)
            await r.plan_start("09:00")
            p = r.start_plans()[0]
            self.assertEqual((p["at"], p["startUp"]), (int(at(16, 21, 30)), 1200.0),
                             "21:45 would probe until 22:05: 21:30, and the start-up is kept in the plan")
            # busy at 21:30, free at 21:45: 21:45 + 20 min reaches into the night – it waits (then misses `latest`)
            await r.tick(at(16, 21, 30) - r.clock[0], klipperBusy=True)
            await r.tick(at(16, 21, 45) - r.clock[0], klipperBusy=False)
            self.assertEqual(r.driver.started, [], "the loud start-up would end in the quiet night")
            self.assertEqual(len(r.start_plans()), 1, "waits")
            await r.tick(at(17, 6, 31) - r.clock[0])
            self.assertEqual((r.driver.started, r.plans()), ([], []), "past the latest start: dropped")
            # free at 21:39: 21:39 + 20 min ends before 22:00 – it starts
            r2 = StartRig(sub(d, "b"), now=at(16, 18))
            r2.hub.night[PID] = {"from": "22:00", "to": "06:30"}
            r2.hub.start_up_seconds = lambda pid: 1200.0
            await r2.tick()
            r2.prices(lambda t: 400.0 if t < at(16, 22) or t >= at(17, 6, 30) else 50.0)
            await r2.plan_start("09:00")
            await r2.tick(at(16, 21, 30) - r2.clock[0], klipperBusy=True)
            await r2.tick(at(16, 21, 39) - r2.clock[0], klipperBusy=False)
            self.assertEqual(r2.driver.started, [FILE])

    async def test_no_allowed_start_before_the_finish_because_of_the_night(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d, now=at(16, 22, 30))
            r.hub.night[PID] = {"from": "22:00", "to": "06:30"}
            await r.tick()
            r.prices()
            prev = await r.hub.start_preview(r.rt, FILE, "06:00")
            self.assertEqual((prev["mode"], prev["reason"]), ("now", "night"))
            self.assertTrue(prev["text"].startswith("Kein erlaubter Start vor morgen 6:00 (Nachtruhe) – startet sofort, "
                                                    "fertig ca. "), prev["text"])

    async def test_waits_while_busy_but_never_past_the_latest_start(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices()
            await r.plan_start("07:30")
            latest = r.start_plans()[0]["latest"]
            self.assertAlmostEqual(latest, at(17, 3), delta=30, msg="end 7:10 + 20 min buffer = 7:30")
            await r.tick(at(16, 23) - r.clock[0], klipperBusy=True)
            await r.tick(at(17, 2, 59) - r.clock[0])
            self.assertEqual(len(r.start_plans()), 1)
            await r.tick(at(17, 3, 1) - r.clock[0])
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplanter Druck „box.gcode“ entfällt: der Drucker war bis 3:00 nicht frei – fertig bis 7:30 "
                          "ist nicht mehr zu schaffen", r.messages())
            await r.tick(60, klipperBusy=False)
            self.assertEqual(r.driver.started, [])

    async def test_never_starts_inside_the_night_window(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d, now=at(16, 18))
            r.hub.night[PID] = {"from": "22:00", "to": "06:30"}
            await r.tick()
            r.prices(lambda t: 400.0 if t < at(16, 22) or t >= at(17, 6, 30) else 50.0)
            await r.plan_start("09:00")
            p = r.start_plans()[0]
            self.assertEqual(p["at"], int(at(16, 21, 45)), "the last start before the window")
            # busy until the window began: it waits for 6:30 – past the latest start, so it goes
            await r.tick(at(16, 21, 45) - r.clock[0], klipperBusy=True)
            await r.tick(at(16, 22, 5) - r.clock[0], klipperBusy=False)
            self.assertEqual(r.driver.started, [], "start sequence and probing are loud: not in the night")
            await r.tick(at(17, 6, 31) - r.clock[0])
            self.assertEqual(r.driver.started, [])
            self.assertEqual(r.plans(), [])

    async def test_dropped_by_stopp_a_print_in_between_and_after_a_late_restart(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices()
            await r.plan_start()
            await r.tick(60, klipperBusy=True)                             # a macro runs: „Stopp“
            await r.hub.stop(r.rt, {"command": "stop", "confirm": True})
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplanter Druck „box.gcode“ entfällt: „Stopp“ wurde gedrückt", r.messages())
            # a print started by hand in between, then cancelled
            await r.tick(60, klipperBusy=False)
            await r.plan_start()
            await r.tick(60, state="printing", fileName="other.gcode")
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplanter Druck „box.gcode“ entfällt: inzwischen läuft ein anderer Druck – die Platte ist "
                          "nicht frei", r.messages())
            # a print that ran and was cancelled while nobody looked (seen only as its end state)
            await r.tick(60, state="standby", fileName=None)
            await r.plan_start()
            await r.tick(60, state="cancelled", fileName="other.gcode")
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplanter Druck „box.gcode“ entfällt: ein Druck wurde inzwischen abgebrochen – die Platte "
                          "ist vielleicht nicht frei", r.messages())
            await r.tick(at(16, 23, 30) - r.clock[0])
            self.assertEqual(r.driver.started, [])
        # MakerSlice restarts: up to 15 min after `at` it still starts, later never
        for late, starts in ((10, True), (20, False)):
            with self.subTest(late=late), tempfile.TemporaryDirectory() as d:
                r = StartRig(d)
                await r.tick()
                r.prices()
                await r.plan_start()
                r.restart()
                await r.tick(at(16, 23, late) - r.clock[0])
                self.assertEqual(r.driver.started, [FILE] if starts else [])
                self.assertEqual(r.plans(), [])
                if not starts:
                    self.assertIn("Geplanter Druck „box.gcode“ entfällt: MakerSlice lief um 23:00 nicht – ohne dich "
                                  "startet ein Druck nur pünktlich", r.messages())

    async def test_a_failed_start_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices()
            await r.plan_start()

            async def broken(path):
                from makerslice_web.errors import PrinterError
                raise PrinterError("Datei nicht gefunden")
            r.driver.start_file = broken
            await r.tick(at(16, 23) - r.clock[0])
            self.assertEqual(r.plans(), [])
            self.assertTrue(any("entfällt: Start fehlgeschlagen (Datei nicht gefunden)" in m for m in r.messages()))
            await r.tick(600)
            self.assertEqual(r.plans(), [])


# --- 24.2 drying on demand ---------------------------------------------------------------------------------------------

class HumidityTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_hour_above_the_limit_of_the_most_sensitive_spool_makes_one_plan(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            r.unit.humidity = 48.0                                      # PETG + PLA in the box: PETG's 40 % counts
            await r.tick()
            await observe(r, 1800)
            self.assertEqual(r.plans(), [])
            r.unit.humidity = 38.0                                      # dips below: the hour starts again
            await r.tick(60)
            r.unit.humidity = 48.0
            await r.tick(60)
            await observe(r, 3540)
            self.assertEqual(r.plans(), [], "59 min")
            await r.tick(60)
            plans = r.plans()
            self.assertEqual(len(plans), 1)
            p = plans[0]
            self.assertEqual((p["kind"], p["unit"], p["temp"], p["minutes"], p["reason"]), ("dry", 0, 45, 540, "humid"),
                             "same rules as a new spool: PLA caps the heat, PETG 50 % longer")
            self.assertEqual((p["at"], p["avg"]), (int(at(16, 23)), 11.5), "the cheap night")
            self.assertTrue(any(m.startswith("ACE 1: Feuchte 48 % seit über 1 h über 40 % (PETG, PLA) – geplant: "
                                             "Trocknen 45 °C · 9 h ab 23:00") for m in r.messages()))
            await r.tick(600)
            self.assertEqual(len(r.plans()), 1, "one plan per box")
            self.assertEqual(r.driver.sent, [])
            # a gap (offline) starts the hour again
            r2 = Rig(sub(d, "b"))
            r2.unit.humidity = 60.0
            r2.st.ace.units[0].slots = [r2.unit.slots[1]]               # only PLA: 55 %
            await r2.tick()
            await observe(r2, 1800)
            r2.driver.offline = True
            await r2.tick(60)
            r2.driver.offline = False
            await r2.tick(60)
            await observe(r2, 1800)
            self.assertEqual(r2.plans(), [])
            await observe(r2, 1800)
            self.assertEqual(len(r2.plans()), 1)

    async def test_only_observed_time_counts_a_print_or_a_long_gap_starts_the_hour_again(self):
        """Review 16.12.: the hour is 60 min of observed time – not 40 min, a print and 20 min."""
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            r.unit.humidity = 48.0
            await r.tick()
            await observe(r, 40 * 60)                                   # 40 min too humid …
            # … then a 2 h print between the readings: its polls are skipped – they neither count nor keep the hour
            await observe(r, 2 * HOUR, state="printing", klipperBusy=True)
            await r.tick(300, state="complete", klipperBusy=False)      # the first look after the print: 0 min
            await observe(r, 55 * 60)
            self.assertEqual(r.plans(), [], "40 min before and 55 min after the print are not one observed hour")
            await r.tick(300)
            self.assertEqual(len(r.plans()), 1, "60 min observed after the print")
            # a gap of more than 10 min between two observable polls starts it again; 10 min still count
            r2 = Rig(sub(d, "b"))
            r2.prices()
            r2.unit.humidity = 48.0
            await r2.tick()
            await observe(r2, 50 * 60)
            await r2.tick(11 * 60)                                      # no poll for 11 min (the hub was stopped)
            await observe(r2, 55 * 60)
            self.assertEqual(r2.plans(), [])
            await r2.tick(300)
            self.assertEqual(len(r2.plans()), 1)
            r3 = Rig(sub(d, "c"))
            r3.prices()
            r3.unit.humidity = 48.0
            await r3.tick()
            await observe(r3, HOUR, step=600)
            self.assertEqual(len(r3.plans()), 1, "polls 10 min apart still count")

    async def test_not_within_24_h_after_drying_or_a_cancelled_plan(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.unit.humidity = 48.0
            r.unit.drying = True
            await r.tick()
            self.assertEqual(r.hub.plans.dried[PID]["0"], T0, "drying seen")
            r.unit.drying = False
            await r.tick(60)
            await observe(r, 2 * HOUR)
            self.assertEqual(r.plans(), [], "dried less than 24 h ago")
            r.restart()                                                   # the rest survives a restart
            await r.tick(60)
            await r.tick(20 * HOUR)
            await observe(r, HOUR)
            self.assertEqual(r.plans(), [], "an hour too humid, but 23 h after the drying")
            await observe(r, HOUR)
            self.assertEqual(len(r.plans()), 1)
            # cancelled by hand: not again for 24 h
            await r.hub.command(PID, {"command": "planCancel", "id": r.plans()[0]["id"]})
            await observe(r, 2 * HOUR)
            self.assertEqual(r.plans(), [])
            await r.tick(20 * HOUR)
            await observe(r, HOUR)
            self.assertEqual(r.plans(), [], "23 h after the cancel")
            await observe(r, HOUR)
            self.assertEqual(len(r.plans()), 1)

    async def test_any_dry_plan_of_the_box_cancelled_or_dropped_rests_the_humidity_rule(self):
        """Review 16.12.: a new-spool plan cancelled in a humid box must not come back as a humidity plan at once."""
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            r.unit.humidity = 48.0                                      # too humid for the PETG in the box
            await settled_empty(r)                                      # slots 3 and 4 read empty
            r.slot(2, True, "PLA")
            await r.tick(5)
            plans = r.plans()
            self.assertEqual(len(plans), 1)
            self.assertNotIn("reason", plans[0], "the new-spool plan")
            await observe(r, 65 * 60)                                   # an hour too humid meanwhile: still one plan
            self.assertEqual(len(r.plans()), 1)
            await r.hub.command(PID, {"command": "planCancel", "id": plans[0]["id"]})
            self.assertEqual(r.hub.plans.dried[PID]["0"], r.clock[0], "the 24 h rest starts at the cancel")
            self.assertNotIn((PID, 0), r.hub._humid, "and the humidity hour starts again")
            for _ in range(3):
                await r.tick(60)
                self.assertEqual(r.plans(), [], "no humidity plan on the next polls")
            await observe(r, 2 * HOUR)
            self.assertEqual(r.plans(), [])
            # „Stopp“ drops a due dry plan of the box: the same rest
            r2 = Rig(sub(d, "b"))
            r2.unit.humidity = 48.0                                     # no prices: the plan dries in 10 min
            await settled_empty(r2)
            r2.slot(2, True, "PLA")
            await r2.tick(5)
            self.assertEqual(len(r2.plans()), 1)
            await observe(r2, 600, klipperBusy=True)                    # due, but a macro runs: waits
            await r2.hub.stop(r2.rt, {"command": "stop", "confirm": True})
            self.assertEqual(r2.plans(), [])
            self.assertIn("Geplantes Trocknen (ACE 1) entfällt: „Stopp“ wurde gedrückt", r2.messages())
            await observe(r2, 2 * HOUR, klipperBusy=False)
            self.assertEqual(r2.plans(), [], "no humidity plan right after „Stopp“")
            self.assertEqual(r2.driver.sent, [])

    async def test_solar_surplus_dries_right_away(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            set_credentials(r.hub)
            answer = quota_answer({"powGetPvSum": 420, "cmsBattSoc": 85, "powGetSysGrid": -200, "powGetSysLoad": 150})

            async def fetch(url, headers):
                return answer
            r.unit.humidity = 48.0
            await r.tick()
            await observe(r, HOUR - 60)
            self.assertTrue(await r.hub.solar.refresh(fetch))
            await r.tick(60)
            p = r.plans()[0]
            self.assertEqual((p["at"], p.get("solar"), p["avg"]), (int(r.clock[0] + 600), True, None),
                             "420 W − 150 W house load cover the 120 W dryer: in 10 min, not at 23:00")
            self.assertIn("(Sonnenstrom)", r.hub.plans_json(r.rt)[0]["text"])
            self.assertEqual(r.rt.state_json()["power"]["solar"], {"watts": 420, "soc": 85})
            await r.tick(600)
            self.assertEqual(r.driver.sent, ["ACE_DRY ACE=0 TEMP=45 DURATION=540"])
            self.assertTrue(any(m.startswith("Geplantes Trocknen (ACE 1) startet: 45 °C · 9 h (Sonnenstrom)")
                                for m in r.messages()))
            # not enough sun: the cheap window
            r2 = Rig(sub(d, "b"))
            r2.prices()
            set_credentials(r2.hub)
            answer["data"]["powGetSysLoad"] = 350
            r2.unit.humidity = 48.0
            await r2.tick()
            await observe(r2, HOUR - 60)
            await r2.hub.solar.refresh(fetch)
            await r2.tick(60)
            self.assertEqual(r2.plans()[0]["at"], int(at(16, 23)))


# --- 24.3 EcoFlow ------------------------------------------------------------------------------------------------------

class EcoFlowTests(unittest.IsolatedAsyncioTestCase):
    def test_signing_is_deterministic_and_matches_the_documented_example(self):
        # the worked example of the EcoFlow IoT developer documentation (its sample keys, not real ones)
        doc = sign({"sn": "123456789", "params": {"cmdSet": 11, "id": 24, "eps": 0}}, "Fp4SvIprYSDPXtYJidEtUAd1o",
                   "WIbFEKre0s6sLnh4ei7SPUeYnptHG6V", "345164", "1671171709428")
        self.assertEqual(doc, "07c13b65e037faf3b153d51613638fa80003c4c38d2407379a7f52851af1473e")
        self.assertEqual(sign_string({"sn": "S1", "params": {"b": 2, "a": [1, True]}}, "AK", "123456", "1700000000000"),
                         "params.a[0]=1&params.a[1]=true&params.b=2&sn=S1&accessKey=AK&nonce=123456&timestamp=1700000000000")
        self.assertEqual(sign_string(None, "AK", "1", "2"), "accessKey=AK&nonce=1&timestamp=2")
        h1 = signed_headers({"sn": "S1"}, "AK", "SK", nonce="111111", timestamp="1700000000000")
        h2 = signed_headers({"sn": "S1"}, "AK", "SK", nonce="111111", timestamp="1700000000000")
        self.assertEqual(h1, h2)
        self.assertEqual(set(h1), {"accessKey", "nonce", "timestamp", "sign"})
        self.assertNotIn("SK", json.dumps(h1).replace('"sign"', ""), "the secret itself is never sent")
        self.assertNotEqual(h1["sign"], signed_headers({"sn": "S2"}, "AK", "SK", "111111", "1700000000000")["sign"])
        fresh = signed_headers({"sn": "S1"}, "AK", "SK")
        self.assertRegex(fresh["nonce"], r"^\d{6}$")
        self.assertRegex(fresh["timestamp"], r"^\d{13}$", "milliseconds")

    def test_quota_parsing_with_candidate_keys(self):
        v = parse_quota({"powGetPvSum": 420.5, "cmsBattSoc": 85, "powGetSysGrid": -120, "other": "x"})
        self.assertEqual((v["solarW"], v["socPercent"], v["gridW"], v["loadW"]), (420.5, 85.0, -120.0, None))
        # single inputs summed, numbers as text, nested and prefixed keys
        v = parse_quota({"powGetPv": 100, "powGetPv2": "150.5", "bms": {"soc": 70}, "20_1.gridPower": 30})
        self.assertEqual((v["solarW"], v["socPercent"], v["gridW"]), (250.5, 70.0, 30.0))
        self.assertEqual(v["keys"], ["20_1.gridPower", "bms.soc", "powGetPv", "powGetPv2"])
        # the first candidate wins, nonsense is dropped
        v = parse_quota({"pvPower": 10, "powGetPvSum": 20, "cmsBattSoc": 140, "bmsBattSoc": True, "soc": None})
        self.assertEqual((v["solarW"], v["socPercent"]), (20.0, None))
        v = parse_quota({"powGetPvSum": -5, "cmsBattSoc": "abc"})
        self.assertEqual((v["solarW"], v["socPercent"]), (0.0, None))
        self.assertEqual(parse_quota(None)["solarW"], None)
        self.assertEqual(parse_quota([1, 2])["keys"], [])

    async def test_refresh_signs_logs_key_names_once_and_keeps_values_on_errors(self):
        with tempfile.TemporaryDirectory() as d:
            now = [T0]
            from makerslice_web.vault import Vault
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: now[0])
            calls = []

            async def fetch(url, headers):
                calls.append((url, headers))
                return quota_answer({"powGetPvSum": 420.5, "cmsBattSoc": 85})
            self.assertFalse(await ef.refresh(fetch), "not configured: nothing is asked")
            self.assertEqual(calls, [])
            self.assertEqual(ef.expected_solar(T0), 0.0)
            ef.store(dict(FAKE_CRED))
            with self.assertLogs("makerslice.ecoflow", "DEBUG") as cm:
                self.assertTrue(await ef.refresh(fetch))
                self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(len(cm.output), 1, "the key names once")
            self.assertEqual(cm.records[0].levelname, "INFO", "INFO: it reaches the journal")
            self.assertIn("cmsBattSoc, powGetPvSum", cm.output[0])
            self.assertNotIn("420", cm.output[0])
            self.assertEqual(calls[0][0], "https://api-e.ecoflow.com/iot-open/sign/device/list", "the account's devices first")
            url, headers = calls[1]
            self.assertEqual(url, "https://api-e.ecoflow.com/iot-open/sign/device/quota/all?sn=TESTSERIAL0001")
            self.assertEqual(headers["accessKey"], FAKE_CRED["accessKey"])
            self.assertNotIn(FAKE_CRED["secretKey"], url + json.dumps(headers))
            self.assertEqual(headers["sign"], sign({"sn": "TESTSERIAL0001"}, FAKE_CRED["accessKey"], FAKE_CRED["secretKey"],
                                                   headers["nonce"], headers["timestamp"]))
            self.assertEqual((ef.live["solarW"], ef.live["socPercent"]), (420.5, 85.0))
            self.assertEqual(ef.expected_solar(T0), 420.5, "the live value for the current slot")
            pub = ef.public()
            self.assertEqual((pub["accessKey"], pub["secretKey"], pub["serial"]), ("hinterlegt", "hinterlegt", "TEST…01"))
            self.assertNotIn(FAKE_CRED["secretKey"], json.dumps(pub))
            self.assertNotIn(FAKE_CRED["accessKey"], json.dumps(pub))

            async def broken(url, headers):
                raise OSError("keine Verbindung")

            async def refused(url, headers):
                return quota_answer({}, code="8521")
            now[0] += 60
            with self.assertLogs("makerslice.ecoflow", "WARNING") as cm:
                self.assertFalse(await ef.refresh(broken))
                self.assertFalse(await ef.refresh(refused))
                self.assertFalse(await ef.refresh(broken))
            self.assertEqual(len(cm.output), 1, "logged once")
            self.assertEqual(ef.live["solarW"], 420.5, "the last values stay")
            self.assertEqual(ef.summary(), {"watts": 420, "soc": 85})
            now[0] += ecoflow.SHOWN
            self.assertIsNone(ef.summary(), "too old for the page (20 min)")
            # the poll loop never ends on errors
            ef2 = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: now[0])
            ef2.start(broken)
            await asyncio.sleep(0.05)
            self.assertFalse(ef2._task.done())
            await ef2.stop()
            ef.clear()
            self.assertFalse(ef.configured())
            self.assertIsNone(ef.live)

    def test_solar_profile_learns_14_days_of_15_min_averages(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "solar_profile.json"
            now = [at(16, 12)]
            prof = SolarProfile(path, lambda: now[0])
            for day in range(1, 17):                                    # 1.–16.12.: day d brings 10·d W at noon
                prof.add(at(day, 12, 0), 10 * day)
                prof.add(at(day, 12, 5), 10 * day + 10)                 # same slot: that day's average 10·d + 5
                prof.add(at(day, 12, 20), 0)                            # the next slot – the noon slot is complete
            self.assertEqual(prof.day_count(), 14, "only the last 14 days")
            self.assertAlmostEqual(prof.expected(at(17, 12, 7)), sum(10 * d + 5 for d in range(3, 17)) / 14)
            self.assertEqual(prof.expected(at(17, 12, 20)), 0.0)
            self.assertEqual(prof.expected(at(17, 3)), 0.0, "night: never sun (ecoflow.sun_up)")
            again = SolarProfile(path, lambda: now[0])
            self.assertAlmostEqual(again.expected(at(17, 12, 7)), prof.expected(at(17, 12, 7)), "kept on disk")
            path.write_text("{kaputt")
            self.assertEqual(SolarProfile(path, lambda: now[0]).day_count(), 0)

    def test_old_days_count_for_nothing_even_without_new_samples(self):
        """Review 16.12.: no sample for days (EcoFlow down) – the profile must not keep planning with stale days."""
        with tempfile.TemporaryDirectory() as d:
            now = [at(16, 12)]
            prof = SolarProfile(Path(d) / "solar_profile.json", lambda: now[0])
            prof.add(at(10, 12, 0), 100)
            prof.add(at(16, 12, 0), 300)
            self.assertEqual(prof.day_count(), 2)
            self.assertAlmostEqual(prof.expected(at(16, 12, 5)), 200)
            now[0] = at(24, 12)                     # 10.12. is today − 14 now; no sample since, so nothing was pruned
            self.assertIn("2026-12-10", prof.days)
            self.assertEqual(prof.day_count(), 1)
            self.assertAlmostEqual(prof.expected(at(24, 12, 5)), 300, msg="only 16.12. counts")
            now[0] = at(30, 12)                     # 16.12. = today − 14
            self.assertEqual(prof.day_count(), 0)
            self.assertIsNone(prof.expected(at(30, 12, 5)))

    async def test_an_answer_without_known_values_names_its_keys_for_the_owner(self):
        """Review 16.12.: the key names reach the journal (INFO, once, names only) and the owner's page."""
        with tempfile.TemporaryDirectory() as d:
            from makerslice_web.vault import Vault
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: T0)
            ef.store(dict(FAKE_CRED))

            async def odd(url, headers):
                return quota_answer({"pd": {"wattsInSum": 321, "TESTSERIAL0001.mystery": 7},
                                     "bmsMaster": {"f32Soc": 55.5}})
            with self.assertLogs("makerslice.ecoflow", "INFO") as cm:
                self.assertFalse(await ef.refresh(odd))
                self.assertFalse(await ef.refresh(odd))
            infos = [x.getMessage() for x in cm.records if x.levelname == "INFO"]
            self.assertEqual(infos, ["EcoFlow-Schlüssel in der Antwort: bmsMaster.f32Soc, pd.TEST…01.mystery, "
                                     "pd.wattsInSum"], "once, before the check for known values; the serial masked")
            self.assertEqual([x.levelname for x in cm.records], ["INFO", "WARNING"], "and the outage once")
            for value in ("321", "55.5", "TESTSERIAL0001"):
                self.assertNotIn(value, "\n".join(cm.output))
            self.assertEqual(ef.public()["error"], "keine bekannten Werte in der Antwort", "members: the error only")
            self.assertEqual(ef.public(owner=True)["error"], "keine bekannten Werte in der Antwort – erhaltene "
                                                             "Schlüssel: bmsMaster.f32Soc, pd.TEST…01.mystery, pd.wattsInSum")

            async def broken(url, headers):
                raise OSError("keine Verbindung")
            await ef.refresh(broken)
            self.assertEqual(ef.public(owner=True)["error"], "keine Verbindung", "the names belong to that answer only")

    async def test_a_failing_ecoflow_backs_off_and_stays_quiet_in_the_journal(self):
        """Review 16.12.: one journal line per outage – not a line from outbound.py every minute."""
        from makerslice_web.outbound import Outbound, OutboundError
        from makerslice_web.vault import Vault
        with tempfile.TemporaryDirectory() as d:
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: T0)
            ef.store(dict(FAKE_CRED))
            self.assertEqual(ef.poll_delay(), 300)

            async def broken(url, headers):
                raise OSError("keine Verbindung")
            delays = []
            with self.assertLogs("makerslice.ecoflow", "INFO") as cm:
                for _ in range(7):
                    await ef.refresh(broken)
                    delays.append(ef.poll_delay())
            self.assertEqual(delays, [300, 600, 1200, 1800, 1800, 1800, 1800], "5 min, doubling, at most 30 min")
            self.assertEqual(len(cm.output), 1, "one line for the outage")

            async def good(url, headers):
                return quota_answer({"powGetPvSum": 10})
            self.assertTrue(await ef.refresh(good))
            self.assertEqual(ef.poll_delay(), 300, "back to every 5 min")
            for _ in range(3):
                await ef.refresh(broken)
            ef.store({"serial": "NEUESERIE42"})
            self.assertEqual(ef.poll_delay(), 300, "new credentials: every 5 min again")
        # the fetch asks outbound.py to stay quiet …
        calls = []

        class FakeOutbound:
            async def request(self, method, url, **kw):
                calls.append(kw)
                raise OutboundError("keine Verbindung")
        with self.assertRaises(OutboundError):
            await ecoflow.outbound_fetch(FakeOutbound())("https://api-e.ecoflow.com/x", {})
        self.assertIs(calls[0].get("quiet"), True)
        # … and quiet means debug only (a refused local port, nothing leaves the machine)
        port = support.free_port()
        ob = Outbound({"fake": f"http://127.0.0.1:{port}"})
        try:
            with self.assertNoLogs("makerslice.outbound", "INFO"):
                with self.assertRaises(OutboundError):
                    await ob.request("GET", f"http://127.0.0.1:{port}/q", quiet=True)
            with self.assertLogs("makerslice.outbound", "INFO") as cm:
                with self.assertRaises(OutboundError):
                    await ob.request("GET", f"http://127.0.0.1:{port}/q")
            self.assertIn("fehlgeschlagen", cm.output[0])
        finally:
            await ob.close()


class EffectivePriceTests(unittest.IsolatedAsyncioTestCase):
    async def test_spot_minus_expected_solar(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            slot = int(T0) // 900 * 900
            self.assertEqual(r.hub.effective_price(slot, 150), 25.0, "without EcoFlow: the spot price")
            set_credentials(r.hub)
            self.assertEqual(r.hub.effective_price(slot, 150), 25.0, "configured, no data yet")

            async def fetch(url, headers):
                return quota_answer({"powGetPvSum": 75, "cmsBattSoc": 40})
            await r.hub.solar.refresh(fetch)
            self.assertAlmostEqual(r.hub.effective_price(slot, 150), 12.5, msg="25 × (1 − 75/150)")
            self.assertEqual(r.hub.effective_price(slot, 50), 0.0, "the sun covers it all: free")
            self.assertEqual(r.hub.effective_price(slot + 900, 150), 25.0, "next slot: no learned profile yet")
            # „learned“ at night (the STREAM calls its batteries' discharge PV, 17.12.2026): never counts as sun
            r.hub.solar.profile.add(at(15, 23, 5), 30)
            self.assertAlmostEqual(r.hub.effective_price(int(at(16, 23)), 150), 11.5)
            self.assertIsNone(r.hub.effective_price(int(at(19, 0)), 150), "no spot price: none")
            # a 4 h print at 150 W planned on effective prices: the sunny slot counts less
            self.assertEqual(r.rt.state_json()["power"]["solar"], {"watts": 75, "soc": 40})
            r.hub.solar.clear()
            self.assertEqual(r.hub.effective_price(int(at(16, 23)), 150), 11.5, "keys gone: spot again")
            self.assertNotIn("solar", r.rt.state_json()["power"])


# --- 24.3 /api/energy ----------------------------------------------------------------------------------------------

OWNER = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}
MEMBER = {"Tailscale-User-Login": "lena@example", "Tailscale-User-Name": "Lena", "User-Agent": "iPhone Safari"}


class EnergyRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from makerslice_web import users as users_mod
        from makerslice_web.app import create_app
        self.port = support.free_port()
        self.base = support.TMP / f"energy-{self.port}"
        self.cfg = support.make_config(f"energy-{self.port}", self.port, members=("lena@example",),
                                       guest_port=support.free_port(), viewer_port=support.free_port())
        self.app = create_app(self.cfg)
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()
        orig = users_mod._notify

        async def quiet(app, stufe, titel, text=""):
            pass
        users_mod._notify = quiet
        self.addCleanup(setattr, users_mod, "_notify", orig)

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.base, ignore_errors=True)

    async def call(self, who: dict, method: str, path: str, body=None):
        h = {"Host": f"127.0.0.1:{self.port}", **who}
        if method != "GET":
            h.update({"Origin": self.cfg.public_origin, "X-MakerSlice": "1"})
        r = await self.client.request(method, path, json=body, headers=h)
        text = await r.text()
        return r.status, (json.loads(text) if text and r.content_type == "application/json" else None), text

    async def test_the_key_names_of_an_unknown_answer_are_for_the_owner_only(self):
        from makerslice_web.hub import HUB
        solar = self.app[HUB].solar
        solar.store(dict(FAKE_CRED))

        async def odd(url, headers):
            return quota_answer({"pd": {"wattsInSum": 321}})
        self.assertFalse(await solar.refresh(odd))
        status, data, _ = await self.call(OWNER, "GET", "/api/energy")
        self.assertEqual((status, data["ecoflow"]["error"]),
                         (200, "keine bekannten Werte in der Antwort – erhaltene Schlüssel: pd.wattsInSum"))
        status, data, text = await self.call(MEMBER, "GET", "/api/energy")
        self.assertEqual((status, data["ecoflow"]["error"]), (200, "keine bekannten Werte in der Antwort"))
        self.assertNotIn("wattsInSum", text)

    async def test_keys_are_stored_like_secrets_and_never_returned(self):
        status, data, _ = await self.call(OWNER, "GET", "/api/energy")
        self.assertEqual((status, data["ecoflow"]["configured"], data["ecoflow"]["accessKey"]), (200, False, None))
        status, _, _ = await self.call(MEMBER, "PUT", "/api/energy", FAKE_CRED)
        self.assertEqual(status, 403, "owner only")
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy", {"accessKey": "zu kurz"})
        self.assertEqual((status, data["error"]["field"]), (400, "accessKey"))
        status, data, text = await self.call(OWNER, "PUT", "/api/energy", FAKE_CRED)
        self.assertEqual(status, 200)
        e = data["ecoflow"]
        self.assertEqual((e["configured"], e["accessKey"], e["secretKey"], e["serial"]),
                         (True, "hinterlegt", "hinterlegt", "TEST…01"))
        for secret in FAKE_CRED.values():
            self.assertNotIn(secret, text)
        f = self.cfg.state_dir / "secrets" / "ecoflow.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(json.loads(f.read_text()), FAKE_CRED)
        # only the serial changes, the keys stay
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy", {"serial": "neueserie42", "accessKey": ""})
        self.assertEqual((status, json.loads(f.read_text())["accessKey"]), (200, FAKE_CRED["accessKey"]))
        self.assertEqual(json.loads(f.read_text())["serial"], "NEUESERIE42")
        for who in (OWNER, MEMBER):
            status, data, text = await self.call(who, "GET", "/api/energy")
            self.assertEqual(status, 200)
            for secret in (FAKE_CRED["accessKey"], FAKE_CRED["secretKey"]):
                self.assertNotIn(secret, text)
        _, _, log_text = await self.call(OWNER, "GET", "/api/log?limit=50")
        for secret in FAKE_CRED.values():
            self.assertNotIn(secret, log_text)
        self.assertIn("EcoFlow: Seriennummer hinterlegt", log_text)
        # the pause switch (17.12.2026): owner only, kept in the state dir, in the event log
        status, _, _ = await self.call(MEMBER, "PUT", "/api/energy/pause", {"paused": True})
        self.assertEqual(status, 403, "owner only")
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy/pause", {"paused": "ja"})
        self.assertEqual((status, data["error"]["field"]), (400, "paused"))
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy/pause", {"paused": True})
        self.assertEqual((status, data["ecoflow"]["paused"], data["ecoflow"]["configured"]), (200, True, True))
        self.assertTrue((self.cfg.state_dir / "ecoflow_pause.json").exists())
        status, data, _ = await self.call(MEMBER, "GET", "/api/energy")
        self.assertTrue(data["ecoflow"]["paused"], "everyone sees it")
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy/pause", {"paused": False})
        self.assertEqual((status, data["ecoflow"]["paused"]), (200, False))
        self.assertFalse((self.cfg.state_dir / "ecoflow_pause.json").exists())
        _, log_data, _ = await self.call(OWNER, "GET", "/api/log?limit=50")
        messages = [e["message"] for e in log_data["entries"]]
        self.assertIn("EcoFlow: Abfrage pausiert", messages)
        self.assertIn("EcoFlow: Abfrage läuft wieder", messages)
        status, _, _ = await self.call(MEMBER, "DELETE", "/api/energy")
        self.assertEqual(status, 403)
        status, _, _ = await self.call(OWNER, "DELETE", "/api/energy")
        self.assertEqual(status, 204)
        self.assertFalse(f.exists())
        from makerslice_web.outbound import API_HOSTS
        self.assertIn("api-e.ecoflow.com", API_HOSTS)


# --- 24.1 the page: static/js/cheapstart.js (run in node; skipped where node is missing) ------------------------------

NODE = shutil.which("node")
CHEAPSTART = Path(__file__).resolve().parent.parent / "static" / "js" / "cheapstart.js"


@unittest.skipUnless(NODE, "node fehlt")
class CheapStartJsTests(unittest.TestCase):
    def run_js(self, body: str) -> dict:
        """`body` runs as an ES module next to a copy of cheapstart.js (imported as c) and prints one JSON object."""
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(CHEAPSTART, Path(d) / "cheapstart.mjs")
            (Path(d) / "t.mjs").write_text("import * as c from './cheapstart.mjs';\n" + body)
            out = subprocess.run([NODE, "t.mjs"], cwd=d, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_switched_off_while_a_preview_is_on_its_way_frees_the_print_button(self):
        """Review 16.12.: „Drucken“ stayed disabled when the switch went off during „Wird berechnet …“."""
        r = self.run_js("""
            const ui = { busy: null, line: null, shown: 'unset' };
            const view = { busy: (on) => { ui.busy = on; }, line: (t) => { ui.line = t; }, shown: (p) => { ui.shown = p; } };
            let release;
            const cp = c.cheapPreview({ time: '07:30', ask: () => new Promise((r) => { release = r; }), view });
            const asking = cp.setOn(true);
            const during = { ...ui };
            await cp.setOn(false);
            release({ mode: 'plan', at: 1797458400, text: 'Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 8 ct' });
            await asking;
            const off = { ...ui, plan: cp.state.plan };
            // on again: the answer counts, the button is free once it is there
            const again = cp.setOn(true);
            release({ mode: 'plan', at: 1797458400, text: 'Start 23:00' });
            await again;
            console.log(JSON.stringify({ during, off, on: { ...ui, plan: cp.state.plan } }));
        """)
        self.assertEqual((r["during"]["busy"], r["during"]["line"]), (True, "Wird berechnet …"))
        self.assertEqual(r["off"], {"busy": False, "line": "", "shown": None, "plan": None},
                         "off: free, nothing shown, the late answer ignored")
        self.assertEqual((r["on"]["busy"], r["on"]["line"], r["on"]["plan"]["at"]), (False, "Start 23:00", 1797458400))

    def test_after_an_upload_only_the_previewed_start_is_planned_and_nothing_starts_now(self):
        """Review 16.12.: „Hochladen und einplanen“ – the plan with expectAt of the preview, never a start right away."""
        r = self.run_js("""
            const sent = [], waits = [];
            const run = (answers, extra = {}) => {
              let i = 0;
              return c.planAfterUpload({ path: 'box.gcode', finishBy: '07:30', headMap: [1, 0, 2, 3],
                ask: async (path, fb) => answers[Math.min(i++, answers.length - 1)],
                send: async (body) => { sent.push(body); return true; }, wait: async (ms) => { waits.push(ms); }, ...extra });
            };
            const estimate = { mode: 'now', reason: 'estimate', text: 'Druckzeit der Datei unbekannt – startet sofort' };
            const plan = { mode: 'plan', at: 1797458400, text: 'Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 8 ct' };
            const out = {};
            out.planned = await run([estimate, estimate, plan]);           // Moonraker needs a moment for the metadata
            out.waits = waits.length;
            out.sentAfterPlan = sent.length;
            out.now = await run([{ mode: 'now', reason: 'cheapest', text: 'Jetzt ist es am günstigsten – startet sofort, fertig ca. 18:10' }]);
            out.late = await run([{ mode: 'now', reason: 'late', text: 'Bis 7:30 nicht zu schaffen (fertig frühestens 9:10) – startet sofort' }]);
            out.unknown = await run([estimate]);
            out.sent = sent;
            try { await run([plan], { send: async () => { throw new Error('Die Strompreise haben sich geändert'); } }); out.thrown = null; }
            catch (err) { out.thrown = err.message; }
            out.bodyNow = c.planBody({ path: 'a.gcode', finishBy: '07:30', plan: { mode: 'now', at: null }, headMap: null });
            console.log(JSON.stringify(out));
        """)
        self.assertTrue(r["planned"]["planned"])
        self.assertEqual((r["waits"], r["sentAfterPlan"]), (2, 1))
        self.assertEqual(r["sent"], [{"command": "plan", "kind": "start", "path": "box.gcode", "finishBy": "07:30",
                                      "confirm": True, "expectAt": 1797458400, "headMap": [1, 0, 2, 3]}],
                         "one plan command, for exactly the previewed start – no startFile, nothing for „now“")
        self.assertEqual(r["now"], {"planned": False, "text": "Nicht eingeplant: Jetzt ist es am günstigsten. Die Datei "
                                    "liegt auf dem Drucker – zum Drucken unter „Druckdateien“ auf „Drucken“ tippen."})
        self.assertTrue(r["late"]["text"].startswith("Nicht eingeplant: Bis 7:30 nicht zu schaffen (fertig frühestens "
                                                     "9:10). Die Datei liegt auf dem Drucker"))
        self.assertTrue(r["unknown"]["text"].startswith("Nicht eingeplant: Druckzeit der Datei unbekannt. "))
        self.assertEqual(r["thrown"], "Die Strompreise haben sich geändert", "the caller shows it")
        self.assertEqual(r["bodyNow"], {"command": "plan", "kind": "start", "path": "a.gcode", "finishBy": "07:30",
                                        "confirm": True, "expectAt": None})



class StreamSystemTests(unittest.IsolatedAsyncioTestCase):
    def test_a_stream_system_takes_battery_grid_and_load_from_the_device_that_reports_them(self):
        # 16.12.2026 on the real STREAM: only the AC unit „Bad links“ reported SoC 31 %, grid and load 334 W
        parts = [ecoflow.parse_quota({"cmsBattSoc": 0.0, "powGetPvSum": 0.0, "powGetSysGrid": 0.0, "powGetSysLoad": 0.0}),
                 ecoflow.parse_quota({"cmsBattSoc": 31.0, "powGetPvSum": 0.0, "powGetSysGrid": 334.0, "powGetSysLoad": 334.0})]
        v = ecoflow.combine(parts)
        self.assertEqual((v["socPercent"], v["gridW"], v["loadW"], v["solarW"]), (31.0, 334.0, 334.0, 0.0))

    async def test_all_online_devices_of_the_account_are_asked(self):
        with tempfile.TemporaryDirectory() as d:
            from makerslice_web.vault import Vault
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: T0)
            ef.store(dict(FAKE_CRED))
            asked = []

            async def fetch(url, headers):
                asked.append(url)
                if url.endswith("/device/list"):
                    return {"code": "0", "data": [{"sn": "TESTSERIAL0001", "online": 1}, {"sn": "OTHERSERIAL02", "online": 1},
                                                  {"sn": "OFFLINESER03", "online": 0}]}
                soc = 31.0 if "OTHERSERIAL02" in url else 0.0
                return quota_answer({"cmsBattSoc": soc, "powGetPvSum": 0.0})
            self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(ef.live["socPercent"], 31.0)
            self.assertFalse(any("OFFLINESER03" in u for u in asked))

    async def test_after_the_sweep_only_the_main_unit_is_asked_once_per_poll(self):
        """17.12.2026: EcoFlow lost its smart meter while MakerSlice asked four devices every minute – „Anscheinend
        mag er es nicht wenn beim Ecoflow mehrere Programme gleichzeitig auf den api zugreifen.“"""
        with tempfile.TemporaryDirectory() as d:
            from makerslice_web.vault import Vault
            now = [T0]
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: now[0])
            ef.store(dict(FAKE_CRED))
            asked, main_reports = [], [True]

            async def fetch(url, headers):
                asked.append(url.rsplit("/", 1)[-1])
                if url.endswith("/device/list"):
                    return {"code": "0", "data": [{"sn": "TESTSERIAL0001", "online": 1}, {"sn": "OTHERSERIAL02", "online": 1},
                                                  {"sn": "THIRDSERIAL03", "online": 1}]}
                main = "OTHERSERIAL02" in url and main_reports[0]
                return quota_answer({"cmsBattSoc": 31.0 if main else 0.0, "powGetPvSum": 0.0, "powGetSysLoad": 0.0})
            self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(len(asked), 4, "the sweep: the list and three devices")
            self.assertEqual(ef.stored().get("main"), "OTHERSERIAL02", "remembered next to the credentials")
            self.assertNotIn("OTHERSERIAL02", json.dumps(ef.public(owner=True)), "never shown")
            del asked[:]
            for _ in range(5):
                now[0] += ecoflow.POLL
                self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(asked, ["all?sn=OTHERSERIAL02"] * 5, "one call per poll, to the main unit")
            self.assertEqual(ef.live["socPercent"], 31.0)
            self.assertEqual(ecoflow.POLL, 300, "every 5 min: 12 calls an hour instead of about 240")
            self.assertGreaterEqual(ecoflow.FRESH, 2 * ecoflow.POLL, "a value stays „now“ over a missed poll")
            # a restart keeps the main unit: no new sweep
            again = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: now[0])
            del asked[:]
            self.assertTrue(await again.refresh(fetch))
            self.assertEqual(asked, ["all?sn=OTHERSERIAL02"])
            # the main unit stops reporting (the system chose another one): after three such answers it is forgotten,
            # and the next sweep comes at most 30 min after the last one
            main_reports[0] = False
            del asked[:]
            for _ in range(ecoflow.MAIN_MISSES):
                now[0] += ecoflow.POLL
                await ef.refresh(fetch)
            self.assertEqual(asked, ["all?sn=OTHERSERIAL02"] * 3)
            self.assertIsNone(ef.stored().get("main"))
            self.assertEqual(ef.stored().get("accessKey"), FAKE_CRED["accessKey"], "the credentials stay")
            main_reports[0] = True
            del asked[:]
            now[0] += ecoflow.POLL
            await ef.refresh(fetch)
            self.assertEqual(len(asked), 4, "30 min after the first sweep: all devices again")
            self.assertEqual(ef.stored().get("main"), "OTHERSERIAL02")
            # a sweep that finds no main unit is not repeated before 30 min: only the entered serial is asked
            ef._set_main(None)
            main_reports[0] = False
            del asked[:]
            now[0] += ecoflow.POLL
            await ef.refresh(fetch)
            self.assertEqual(asked, ["all?sn=TESTSERIAL0001"])
            # new credentials: the main unit is looked for again right away
            ef.store({"serial": "TESTSERIAL0001"})
            del asked[:]
            await ef.refresh(fetch)
            self.assertEqual(len(asked), 4, "they may belong to another account: the list too")

    async def test_a_paused_ecoflow_is_not_asked_at_all(self):
        with tempfile.TemporaryDirectory() as d:
            from makerslice_web.vault import Vault
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: T0)
            ef.store(dict(FAKE_CRED))
            asked = []

            async def fetch(url, headers):
                asked.append(url)
                return quota_answer({"cmsBattSoc": 50.0})

            async def turns(n=5):
                for _ in range(n):
                    await asyncio.sleep(0)
            self.assertFalse(ef.public()["paused"])
            ef.set_paused(True)
            self.assertTrue(ef.public()["paused"])
            ef.start(fetch)
            await turns()
            self.assertEqual(asked, [], "paused: not a single call")
            self.assertTrue(ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: T0).paused, "a restart keeps the pause")
            ef.set_paused(False)
            await turns()
            self.assertTrue(asked, "resumed: asked right away")
            self.assertEqual(ef.live["socPercent"], 50.0)
            await ef.stop()
            ef.set_paused(True)
            ef.store({"serial": "NEUESERIE42"})
            self.assertFalse(ef.paused, "new credentials end the pause")
            self.assertFalse(ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: T0).paused)


if __name__ == "__main__":
    unittest.main()


class NightGuardTests(unittest.TestCase):
    def test_what_the_stream_calls_pv_at_night_is_not_sun(self):
        from datetime import datetime
        winter_dark = datetime(2026, 12, 17, 6, 18).timestamp()       # the real case: 1590 W „PV“ before sunrise
        winter_noon = datetime(2026, 12, 17, 12, 30).timestamp()
        summer_evening = datetime(2026, 6, 21, 20, 30).timestamp()
        summer_night = datetime(2026, 6, 21, 23, 30).timestamp()
        self.assertEqual([ecoflow.sun_up(x) for x in (winter_dark, winter_noon, summer_evening, summer_night)],
                         [False, True, True, False])


class KeysOnlyTests(unittest.IsolatedAsyncioTestCase):
    """18.12.2026: the owner stored Access Key and Secret Key without a serial; the keys are enough."""

    async def test_the_device_list_finds_the_main_unit_without_a_serial(self):
        with tempfile.TemporaryDirectory() as d:
            from makerslice_web.vault import Vault
            now = [T0]
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: now[0])
            ef.store({"accessKey": FAKE_CRED["accessKey"]})
            self.assertFalse(ef.configured(), "one key alone is not enough")
            ef.store({"secretKey": FAKE_CRED["secretKey"]})
            self.assertTrue(ef.configured())
            self.assertIsNone(ef.public(owner=True)["serial"])
            asked, main_reports = [], [True]

            async def fetch(url, headers):
                asked.append(url.rsplit("/", 1)[-1])
                if url.endswith("/device/list"):
                    return {"code": "0", "data": [{"sn": "FIRSTSERIAL01", "online": 1}, {"sn": "OTHERSERIAL02", "online": 1}]}
                main = "OTHERSERIAL02" in url and main_reports[0]
                return quota_answer({"cmsBattSoc": 64.0 if main else 0.0, "powGetPvSum": 0.0, "powGetSysLoad": 0.0})
            self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(asked, ["list", "all?sn=FIRSTSERIAL01", "all?sn=OTHERSERIAL02"])
            self.assertEqual((ef.live["socPercent"], ef.stored().get("main")), (64.0, "OTHERSERIAL02"))
            del asked[:]
            now[0] += ecoflow.POLL
            self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(asked, ["all?sn=OTHERSERIAL02"], "afterwards one call per poll")
            # no unit reports the system: between two sweeps the first device of the list is asked, nobody else
            ef._set_main(None)
            main_reports[0] = False
            ef._sweep_at = now[0]
            del asked[:]
            now[0] += ecoflow.POLL
            await ef.refresh(fetch)
            self.assertEqual(asked, ["all?sn=FIRSTSERIAL01"])

    async def test_without_a_serial_and_without_a_list_the_page_asks_for_the_serial(self):
        with tempfile.TemporaryDirectory() as d:
            from makerslice_web.vault import Vault
            now = [T0]
            ef = ecoflow.EcoFlow(Path(d), Vault(Path(d)), clock=lambda: now[0])
            ef.store({"accessKey": FAKE_CRED["accessKey"], "secretKey": FAKE_CRED["secretKey"]})
            asked = []

            async def fetch(url, headers):
                asked.append(url.rsplit("/", 1)[-1])
                return {"code": "0", "data": []} if url.endswith("/device/list") else quota_answer({"cmsBattSoc": 50.0})
            with self.assertLogs("makerslice.ecoflow", level="WARNING"):
                self.assertFalse(await ef.refresh(fetch))
            self.assertEqual(asked, ["list"], "nobody to ask")
            self.assertEqual(ef.public(owner=True)["error"], ecoflow.NO_DEVICE)
            self.assertIn("Seriennummer", ecoflow.NO_DEVICE)
            # the serial arrives: asked right away, the keys stay
            ef.store({"serial": "TESTSERIAL0001"})
            del asked[:]
            self.assertTrue(await ef.refresh(fetch))
            self.assertEqual(asked, ["list", "all?sn=TESTSERIAL0001"])
            self.assertEqual(ef.stored()["accessKey"], FAKE_CRED["accessKey"])
