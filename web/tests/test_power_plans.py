"""Spot prices (power.py) and planned actions (plans.py, hub.run_plans): fake prices, a fake clock, a fake printer –
no network, no real printer."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import support  # noqa: F401 – import path

from makerslice_web import power
from makerslice_web.errors import PrinterError
from makerslice_web.hub import PrinterHub, Runtime
from makerslice_web.models import PrinterConnection
from makerslice_web.plans import box_materials, dry_settings, family
from makerslice_web.power import PowerPrices
from makerslice_web.status import AceSlot, AceUnit, LoadedFilament, MultiACE, PrinterStatus

T0 = datetime(2026, 12, 16, 14, 0).timestamp()          # Wednesday 14:00 local, the next day is published
PID = "0123ABCD-0000-4000-8000-000000000001"


def at(day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute).timestamp()


def api_answer(start: float, end: float, price_of, step: int = 900) -> dict:
    """An Energy-Charts answer: unix_seconds[] and price[] in EUR/MWh."""
    ts = list(range(int(start), int(end), step))
    return {"unix_seconds": ts, "price": [price_of(t) for t in ts], "unit": "EUR / MWh"}


def evening_cheap_night(t: float) -> float:
    """25 ct until 23:00, 11.5 ct from 23:00 to 8:00, 28 ct after it (EUR/MWh)."""
    if t < at(16, 23):
        return 250.0
    if t < at(17, 8):
        return 115.0
    return 280.0


class FakeDriver:
    """The U1 as the hub sees it: status() reports a copy of `st` (tests change `st`), G-code is recorded. `fails`
    upcoming G-codes raise a PrinterError, `gate` holds them until set, `offline` makes every poll fail."""
    kind = "moonraker"

    def __init__(self, st: PrinterStatus):
        self.st = st
        self.sent, self.tried = [], []
        self.fails = 0
        self.gate: asyncio.Event | None = None
        self.offline = False
        self.polls = 0

    def capabilities(self, s):
        return {"temperatures": True, "light": True, "speed": "percent", "files": True, "camera": "snapshot"}

    async def status(self):
        self.polls += 1
        if self.offline:
            raise PrinterError("Drucker nicht erreichbar: aus")
        return self.st.clone()

    async def run_gcode(self, script, timeout=10):
        self.tried.append(script)
        if self.gate is not None:
            await self.gate.wait()
        if self.fails:
            self.fails -= 1
            raise PrinterError("ACE meldet: Fach leer")
        self.sent.append(script)

    async def set_speed_percent(self, v):
        self.sent.append(f"M220 S{v}")

    async def recent_events(self):
        return []

    async def close(self):
        pass


def u1_status(state="standby", present=(True, True, False, False), materials=("PETG", "PLA", None, None),
              drying=False, kind="v2", heads=None) -> PrinterStatus:
    s = PrinterStatus(state=state, klippyState="ready")
    unit = AceUnit(0, "ACE 2 Pro", kind, True, drying=drying,
                   slots=[AceSlot(i, p, m) for i, (p, m) in enumerate(zip(present, materials))])
    s.ace = MultiACE("multi", [unit], heads or [None] * 4, False, [None] * 4)
    s.filaments = [LoadedFilament(False)] * 4
    s.tools = []
    return s


class Rig:
    """A hub with one fake U1 on a fake clock – a real Runtime: every tick is a real poll (rt.poll: _received,
    enforce_quiet, run_plans, …) of what the fake printer reports."""

    def __init__(self, d: str, now: float = T0):
        self.d, self.log, self.clock = d, [], [now]
        self.st = u1_status()
        self.driver = FakeDriver(self.st)
        self.hub = self.make_hub()
        self.rt = self.runtime()

    def make_hub(self) -> PrinterHub:
        hub = PrinterHub(NS(path=Path(self.d) / "printers.json", printers=[]),
                         NS(add=lambda *a, **k: self.log.append(a), entries=[]),
                         allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
        hub.now = lambda: datetime.fromtimestamp(self.clock[0])
        hub.mono = lambda: self.clock[0]
        # the hub read power_prices.json while its clock was still the real one: read again on the fake clock, else a
        # restart drops the fake days' prices as soon as they are more than 50 h before today
        hub.power.__init__(hub.power.path, clock=hub.clock)
        return hub

    def runtime(self) -> Runtime:
        rt = Runtime(self.hub, PrinterConnection(id=PID, name="U1", host="192.168.1.60", model="snapmakerU1",
                                                 kind="moonraker"))
        rt.driver = self.driver
        self.hub.runtimes[PID] = rt
        return rt

    def restart(self) -> None:
        """MakerSlice restarts: a new hub and runtime on the same state dir, the printer as it is."""
        self.hub = self.make_hub()
        self.rt = self.runtime()

    @property
    def unit(self) -> AceUnit:
        return self.st.ace.units[0]

    def slot(self, i: int, present: bool, material: str | None = None) -> None:
        self.unit.slots[i] = AceSlot(i, present, material)

    def prices(self, price_of=evening_cheap_night, until: float | None = None) -> None:
        self.hub.power.prices.update(power.parse(api_answer(T0 - 3600, until or T0 + 34 * 3600, price_of), self.clock[0]))
        self.hub.power.version += 1

    async def tick(self, seconds: float = 0, **status) -> None:
        """`seconds` later, the printer reports `status`: one poll, then the commands it started run to their end."""
        self.clock[0] += seconds
        for k, v in status.items():
            setattr(self.st, k, v)
        await self.rt.poll()
        await self.settle()

    async def settle(self) -> None:
        while self.hub._long_tasks:                     # a started command runs detached – let it finish
            await asyncio.gather(*list(self.hub._long_tasks))

    def plans(self) -> list[dict]:
        return self.hub.plans.of(PID)

    def messages(self) -> list[str]:
        return [a[1] for a in self.log]


async def settled_empty(r: Rig) -> None:
    """Slots 3 and 4 read empty on two observable polls 30 s apart: a spool in them now is a new spool."""
    await r.tick()
    await r.tick(30)
    await r.tick(5)


class PowerPricesTests(unittest.IsolatedAsyncioTestCase):
    async def test_cheapest_window_with_15_min_data_and_gaps(self):
        with tempfile.TemporaryDirectory() as d:
            now = [T0]
            p = PowerPrices(Path(d) / "power_prices.json", clock=lambda: now[0])
            self.assertIsNone(p.cheapest_window(60, T0, T0 + 86400), "no data")
            self.assertIsNone(p.price_now())
            self.assertIsNone(p.summary())

            def price_of(t):
                if at(16, 20) <= t < at(16, 21):
                    return None if t == at(16, 20, 30) else 10.0       # the cheapest hour has a hole …
                if at(16, 22) <= t < at(16, 23):
                    return 50.0                                       # … so this one wins
                return 300.0
            data = api_answer(T0 - 7200, T0 + 12 * 3600, price_of)
            data["unix_seconds"].append(None)                         # junk is ignored
            data["price"].append(5.0)
            p.prices.update(power.parse(data, T0))
            p.version += 1                                            # what refresh() does
            self.assertIn(int(T0 - 7200), p.prices, "past prices are kept (a finished print is priced, API.md 25)")
            old = api_answer(T0 - 52 * 3600, T0 - 49 * 3600, lambda t: 100.0)
            self.assertEqual(sorted(power.parse(old, T0)), list(range(int(T0 - 50 * 3600), int(T0 - 49 * 3600), 900)),
                             "kept from now − 50 h on")
            self.assertEqual(p.price_now(), 30.0, "EUR/MWh → ct/kWh")
            self.assertEqual(p.cheapest_window(60, T0, T0 + 86400), (int(at(16, 22)), 5.0))
            self.assertEqual(p.cheapest_window(15, T0, T0 + 86400), (int(at(16, 20)), 1.0), "15 min fit before the hole")
            # 20 min: one full slot and a third of the next
            w = p.cheapest_window(20, at(16, 21, 45), T0 + 86400)
            self.assertEqual(w, (int(at(16, 22)), 5.0))
            w = p.cheapest_window(20, at(16, 22, 45), T0 + 86400)
            self.assertEqual(w[0], int(at(16, 22, 45)))
            self.assertAlmostEqual(w[1], (5.0 + 30.0 / 3) / (1 + 1 / 3), places=2)
            self.assertEqual(p.cheapest_window(60, T0 + 1, T0 + 86400)[0], int(at(16, 22)), "starts on the 15-min grid")
            self.assertIsNone(p.cheapest_window(60, T0, T0 + 2700), "must end by `latest`")
            self.assertIsNone(p.cheapest_window(13 * 60, T0, T0 + 86400), "longer than the data")
            s = p.summary()
            self.assertEqual(s["now"], 30.0)
            self.assertEqual((s["cheapest"]["from"], s["cheapest"]["to"]), ("20:45", "00:45"), "no block over the hole")

    async def test_hourly_answers_fill_their_quarters_and_errors_keep_the_old_prices(self):
        with tempfile.TemporaryDirectory() as d:
            now = [T0]
            path = Path(d) / "power_prices.json"
            p = PowerPrices(path, clock=lambda: now[0])
            urls = []

            async def hourly(url):
                urls.append(url)
                return api_answer(T0 - 3600, T0 + 36 * 3600, lambda t: 100.0 if t < at(17, 0) else 80.0, step=3600)
            self.assertTrue(p.due(), "never fetched")
            self.assertTrue(await p.refresh(hourly))
            self.assertIn("bzn=DE-LU", urls[0])
            self.assertTrue(urls[0].startswith("https://api.energy-charts.info/price?"))
            self.assertEqual(set(urls[0].split("?")[1].split("&")), {"bzn=DE-LU", "start=2026-12-16", "end=2026-12-18"},
                             "only the zone and the days – no user data")
            self.assertEqual(p.prices[int(T0) + 2700], 10.0, "an hourly value fills all four quarters")
            self.assertTrue(p.has_next_day(T0))
            self.assertFalse(p.due())
            self.assertEqual(PowerPrices(path, clock=lambda: now[0]).prices, p.prices, "kept on disk")

            async def broken(url):
                raise OSError("keine Verbindung")

            async def garbage(url):
                return {"unix_seconds": [], "price": []}
            now[0] = T0 + 3 * 3600
            self.assertTrue(p.due(), "every 3 h")
            with self.assertLogs("makerslice.power", "WARNING") as cm:
                self.assertFalse(await p.refresh(broken))
                self.assertFalse(await p.refresh(garbage))
                self.assertFalse(await p.refresh(broken))
            self.assertEqual(len(cm.output), 1, "logged once")
            self.assertEqual(p.price_now(), 10.0, "old prices kept")
            self.assertFalse(p.due())
            now[0] += 1800
            self.assertTrue(p.due(), "after a failure again in 30 min")

    async def test_next_day_is_fetched_soon_after_13_15(self):
        with tempfile.TemporaryDirectory() as d:
            now = [at(16, 11)]
            p = PowerPrices(Path(d) / "power_prices.json", clock=lambda: now[0])

            async def today_only(url):
                return api_answer(at(16, 0), at(17, 0), lambda t: 200.0)
            await p.refresh(today_only)
            now[0] = at(16, 13, 10)
            self.assertFalse(p.due(), "not yet published")
            now[0] = at(16, 13, 20)
            self.assertTrue(p.due(), "published: fetch now, not at 13:00 + 3 h")
            await p.refresh(today_only)                     # still not there
            now[0] = at(16, 13, 30)
            self.assertFalse(p.due())
            now[0] = at(16, 13, 35)
            self.assertTrue(p.due(), "every 15 min until it is")


class DryRuleTests(unittest.TestCase):
    def test_families_and_settings(self):
        self.assertEqual([family(x) for x in ("PETG-CF", "PLA Silk", "pa6-cf", "PCTG", "PC", "TPU 95A", "", None, "PVA")],
                         ["PETG", "PLA", "PA", "PETG", "PC", "TPU", None, None, None])
        self.assertEqual(dry_settings(["PETG"], 65), (65, 360))
        self.assertEqual(dry_settings(["PETG", "PLA"], 65), (45, 540), "PLA caps it, PETG then 50 % longer")
        self.assertEqual(dry_settings(["PA"], 55), (55, 720), "box limit, at most 12 h")
        self.assertEqual(dry_settings([None], 65), (45, 240), "unknown: safe for PLA")
        self.assertEqual(dry_settings(["TPU", "ABS"], 65), (50, 360))

    def test_materials_of_a_box_from_slots_and_heads(self):
        from test_units import ACE
        s = PrinterStatus().apply_moonraker({"ace": ACE, "print_task_config": {
            "filament_exist": [1, 1, 1, 1], "filament_type": ["PETG", "PLA", "PLA", "TPU"]}})
        self.assertEqual(s.ace.headUnits[0], 0, "head_source.ace_index")
        unit = s.ace.units[0]
        # slot 1 (PETG) feeds head 1 by head_source; slot 0 is empty – the heads' own PLA/TPU are not in this box
        self.assertEqual(box_materials(s, unit), ["PETG"])
        # no head_source at all: slot i feeds head i (U1 multi mode)
        s.ace.headSlots = [None] * 4
        unit.slots.append(AceSlot(3, True, None))
        self.assertEqual(sorted(box_materials(s, unit)), ["PETG", "PLA", "TPU"], "slot 2 → head 2 (PLA) too: lower is safe")


class NewSpoolTests(unittest.IsolatedAsyncioTestCase):
    """API.md 23.3: only a slot seen empty on two observable polls 20 s apart, then holding a spool, is a new spool."""

    async def test_new_spool_gets_one_dry_plan_capped_by_pla(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            await r.tick()
            self.assertEqual(r.plans(), [], "first look only records")
            self.assertEqual(r.hub.plans.presence[PID]["0"]["2"], {"state": "empty", "since": T0, "mono": T0})
            r.slot(2, True)                                                 # a spool right after one empty look
            await r.tick(30)
            self.assertEqual(r.plans(), [], "one empty poll is no proof")
            r.slot(2, False)
            await r.tick(5)
            await r.tick(10)
            r.slot(2, True)
            await r.tick(5)
            self.assertEqual(r.plans(), [], "empty twice, but only 10 s apart")
            r.slot(2, False)
            await r.tick(5)
            await r.tick(20)
            self.assertEqual(r.hub.plans.presence[PID]["0"]["2"]["state"], "settled")
            r.slot(2, True)                                                 # a new spool, material unknown yet
            await r.tick(5)
            plans = r.plans()
            self.assertEqual(len(plans), 1)
            p = plans[0]
            self.assertEqual((p["kind"], p["unit"], p["temp"], p["minutes"]), ("dry", 0, 45, 540),
                             "PLA in the same box caps it at 45 °C; PETG then 9 h")
            self.assertEqual((p["at"], p["avg"]), (int(at(16, 23)), 11.5), "the cheap night")
            text = r.hub.plans_json(r.rt)[0]["text"]
            self.assertEqual(text, "Trocknen 45 °C · 9 h ab 23:00 (günstigster Strom, Ø 11,5 ct/kWh)")
            self.assertTrue(any(m.startswith("Neue Spule in ACE 1, Fach 3") for m in r.messages()))
            # another spool in the same box: still one plan
            r.slot(3, True, "PETG")
            await r.tick(5)
            self.assertEqual(len(r.plans()), 1)
            self.assertEqual(r.driver.sent, [], "nothing heats before its time")
            state = r.hub.power.summary()
            self.assertEqual(state["now"], 25.0)
            self.assertEqual((state["cheapest"]["from"], state["cheapest"]["to"], state["cheapest"]["avg"]),
                             ("23:00", "03:00", 11.5))

    async def test_first_look_after_a_restart_only_records(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            await settled_empty(r)
            r.restart()
            self.assertEqual(r.hub.plans.presence[PID]["0"]["2"]["state"], "settled", "the record is on disk …")
            r.slot(2, True, "PLA")                                          # … and meanwhile a spool went in
            await r.tick(30)
            self.assertEqual(r.plans(), [], "… but a new run does not trust it: the first look only records")
            self.assertEqual(r.hub.plans.presence[PID]["0"]["2"], {"state": "present"})

    async def test_a_box_not_observable_on_a_poll_is_forgotten(self):
        def unit(r):
            return r.unit
        cases = {
            "offline": (lambda r: setattr(r.driver, "offline", True), lambda r: setattr(r.driver, "offline", False)),
            "Klipper startet": (lambda r: setattr(r.st, "klippyState", "startup"),
                                lambda r: setattr(r.st, "klippyState", "ready")),
            "kein ACE": (lambda r: setattr(r, "saved", r.st.ace) or setattr(r.st, "ace", None),
                         lambda r: setattr(r.st, "ace", r.saved)),
            "Box getrennt": (lambda r: setattr(unit(r), "connected", False), lambda r: setattr(unit(r), "connected", True)),
            "keine Fächer": (lambda r: setattr(r, "saved", unit(r).slots) or setattr(unit(r), "slots", []),
                             lambda r: setattr(unit(r), "slots", r.saved)),
            "Wechsel": (lambda r: setattr(r.st.ace, "swapInProgress", True),
                        lambda r: setattr(r.st.ace, "swapInProgress", False)),
        }
        for name, (off, on) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                r = Rig(d)
                await settled_empty(r)
                off(r)
                await r.tick(30)
                self.assertNotIn("0", r.hub.plans.presence.get(PID, {}), "the box is forgotten")
                on(r)
                r.slot(2, True)
                await r.tick(30)
                self.assertEqual(r.plans(), [], "after a gap the first look only records")
                # and the box is watched again: empty twice 20 s apart, then a spool
                r.slot(2, False)
                await r.tick(30)
                await r.tick(30)
                r.slot(2, True)
                await r.tick(5)
                self.assertEqual(len(r.plans()), 1)

    async def test_polls_during_commands_and_macros_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            await settled_empty(r)
            # a touchscreen macro (idle_timeout "Printing"): slot 1 reads empty for a moment – nothing recorded
            r.slot(0, False)
            await r.tick(5, klipperBusy=True)
            await r.tick(30)
            r.slot(0, True, "PETG")
            await r.tick(5)
            await r.tick(5, klipperBusy=False)
            self.assertEqual(r.plans(), [], "a blip during a macro is no new spool")
            self.assertEqual(r.hub.plans.presence[PID]["0"]["0"], {"state": "present"})
            # a real insertion during a long command (lock held, long task) is only noticed after it
            await r.rt.command_lock.acquire()
            r.rt.long_task = asyncio.current_task()
            r.slot(2, True)
            await r.tick(5)
            self.assertEqual(r.plans(), [])
            self.assertEqual(r.hub.plans.presence[PID]["0"]["2"]["state"], "settled", "nothing recorded under the lock")
            r.rt.long_task = None
            r.rt.command_lock.release()
            await r.tick(5)
            self.assertEqual(len(r.plans()), 1, "noticed after the command")

    async def test_new_spool_in_a_box_that_dries_too_hot_lowers_the_heat(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.st.ace.units[0] = AceUnit(0, "ACE 2 Pro", "v2", True, drying=True, dryingTarget=65.0,
                                        dryingRemainingMinutes=130.4,
                                        slots=[AceSlot(0, True, "PETG")] + [AceSlot(i, False, None) for i in (1, 2, 3)])
            await settled_empty(r)
            self.assertEqual(r.driver.sent, [])
            r.slot(1, True, "PLA")
            await r.tick(5)
            self.assertEqual(r.driver.sent, ["ACE_DRY ACE=0 TEMP=45 DURATION=130"], "the rest of it, cooler")
            self.assertEqual(r.plans(), [], "no plan: the box dries already")
            logged = [(a[0], a[1]) for a in r.log]
            self.assertIn(("warning", "Neue Spule in ACE 1, Fach 2 (PLA) – die Box trocknet mit 65 °C, die Spulen darin "
                                      "vertragen 45 °C: Trocknen wird gesenkt"), logged)
            self.assertIn(("warning", "ACE 1: Trocknen auf 45 °C gesenkt, noch 2 h 10 min (neue Spule)"), logged)
            r.unit.dryingTarget = 45.0                                          # the printer took it
            await r.tick(30)
            self.assertEqual(len(r.driver.sent), 1)
            # hotter again (by hand) with only a few minutes left; an unknown spool goes in: at least 30 min
            r.unit.dryingTarget, r.unit.dryingRemainingMinutes = 55.0, 10.0
            await r.tick(30)
            await r.tick(30)
            r.slot(2, True)
            await r.tick(5)
            self.assertEqual(r.driver.sent[-1], "ACE_DRY ACE=0 TEMP=45 DURATION=30")
            # a box that dries cool enough: only noted
            r.unit.dryingTarget = 45.0
            await r.tick(30)
            await r.tick(30)
            r.slot(3, True, "PLA")
            await r.tick(5)
            self.assertEqual(len(r.driver.sent), 2)
            self.assertIn("Neue Spule in ACE 1, Fach 4 (PLA) – die Box trocknet schon", r.messages())


class PlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_dry_plan_runs_when_due_skips_a_drying_box_and_waits_for_the_print(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            await settled_empty(r)
            r.slot(2, True)
            await r.tick()                                                  # no prices: in 10 minutes
            p = r.plans()[0]
            self.assertEqual((p["at"], p["avg"]), (int(T0 + 35 + 600), None))
            self.assertIn("(ohne Strompreise)", r.hub.plans_json(r.rt)[0]["text"])
            await r.tick(300)
            self.assertEqual(r.driver.sent, [])
            # due, but a print upload is on its way to this printer: waits (the dry button itself does not)
            r.hub.print_upload_pending = lambda pid: True
            await r.tick(300)
            self.assertEqual(r.driver.sent, [])
            r.hub.print_upload_pending = lambda pid: False
            # Klipper not ready: waits
            await r.tick(5, klippyState="startup")
            self.assertEqual(r.driver.sent, [])
            await r.tick(5, klippyState="ready")
            self.assertEqual(r.driver.sent, ["ACE_DRY ACE=0 TEMP=45 DURATION=540"])
            self.assertEqual(r.plans(), [], "done: the plan goes")
            self.assertFalse(r.rt.command_lock.locked(), "the lock is given back")
            self.assertTrue(any(m.startswith("Geplantes Trocknen (ACE 1) startet: 45 °C · 9 h") for m in r.messages()))
            # dropped at once while the box dries
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240, "at": r.clock[0] + 3600, "avg": None})
            r.unit.drying = True
            await r.tick()
            self.assertEqual(r.plans(), [])
            self.assertEqual(len(r.driver.sent), 1)
            self.assertTrue(any("entfällt: die Box trocknet schon" in m for m in r.messages()))
            # due during a print: the ACE dries while it feeds (user OK 16.12.2026 „ACE darf auch während drucken trocknen“)
            r.unit.drying = False
            r.prices()
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 65, "minutes": 240, "at": r.clock[0], "avg": None})
            await r.tick(state="printing")
            self.assertEqual(len(r.driver.sent), 2)
            self.assertEqual(r.driver.sent[-1], "ACE_DRY ACE=0 TEMP=45 DURATION=540")
            self.assertEqual(r.plans(), [])
            # never next to a running command; held up for long, then the cheapest start from then on
            del r.driver.sent[-1]
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 65, "minutes": 240, "at": r.clock[0], "avg": None})
            await r.rt.command_lock.acquire()
            await r.tick(state="complete")
            self.assertEqual(len(r.driver.sent), 1, "never next to a running command")
            r.rt.command_lock.release()
            await r.tick(3600)                                              # the print held it up: 15:11 now
            p = r.plans()[0]
            self.assertEqual(p["at"], int(at(16, 23)), "moved to the cheap night instead of the evening peak")
            self.assertTrue(any("verschoben" in m for m in r.messages()))
            r.clock[0] = at(16, 23)
            await r.tick()
            self.assertEqual(r.driver.sent[-1], "ACE_DRY ACE=0 TEMP=45 DURATION=540",
                             "planned 65 °C, but PLA is in the box: 45 °C and PETG 50 % longer – never hotter than a spool takes")

    async def test_dry_plan_drops_when_the_box_does_not_report_for_a_day(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.unit.connected = False
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240, "at": T0, "avg": None})
            await r.tick(23 * 3600)
            self.assertEqual(len(r.plans()), 1)
            await r.tick(3600 + 1)
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplantes Trocknen (ACE 1) entfällt: die Box meldet sich seit 24 h nicht", r.messages())

    async def test_load_head_starts_only_after_a_seen_complete_end_and_after_the_night(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d, now=at(16, 22))
            await r.tick(state="printing")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            plans = r.hub.plans_json(r.rt)
            self.assertEqual(len(plans), 1, "the same load twice is one plan")
            self.assertEqual((plans[0]["kind"], plans[0]["afterPrint"], plans[0]["at"]), ("loadHead", True, None))
            self.assertEqual(plans[0]["text"], "Kopf 1 aus dem ACE laden – nach dem Druck")
            self.assertIn("Geplant: Kopf 1 aus dem ACE laden – nach dem Druck", r.messages())
            await r.tick()
            self.assertEqual(r.driver.sent, [])
            r.hub.night[PID] = {"from": "23:00", "to": "06:30"}
            r.clock[0] = at(16, 23, 30)
            await r.tick(state="complete")
            self.assertEqual(r.driver.sent, [], "not in the quiet night")
            self.assertEqual({k: v for k, v in r.plans()[0]["ended"].items() if k != "file"}, {"state": "complete", "at": at(16, 23, 30)}, "the end as seen")
            self.assertEqual(r.hub.plans_json(r.rt)[0]["text"], "Kopf 1 aus dem ACE laden – nach der Nachtruhe (06:30)")
            r.restart()                                                     # the seen end survives a restart
            r.clock[0] = at(17, 6, 30)
            await r.tick()
            self.assertEqual(r.driver.sent, ["ACE_LOAD_HEAD HEAD=0"])
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplantes Laden von Kopf 1: startet jetzt (Druck fertig)", r.messages())
            # idle printer: right away (the command polls once)
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 1})
            await r.settle()
            self.assertEqual(r.driver.sent[-1], "ACE_LOAD_HEAD HEAD=1")
            # planCancel
            await r.tick(state="printing")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 3})
            pid = r.plans()[0]["id"]
            await r.hub.command(PID, {"command": "planCancel", "id": pid})
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplante Aktion abgebrochen: Kopf 4 aus dem ACE laden – nach dem Druck", r.messages())
            from makerslice_web.errors import ApiError
            with self.assertRaises(ApiError) as e:
                await r.hub.command(PID, {"command": "planCancel", "id": pid})
            self.assertEqual(e.exception.status, 404)
            with self.assertRaises(ApiError):
                await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 4})
            with self.assertRaises(ApiError):
                await r.hub.command(PID, {"command": "plan", "kind": "print"})

    async def test_load_head_is_dropped_when_the_print_did_not_end_as_complete(self):
        ends = {"cancelled": "der Druck wurde abgebrochen", "error": "der Druck endete mit einem Fehler",
                "standby": "der Druck endete nicht mit „Fertig“ (Status: Bereit)",
                "unknown": "der Druck endete nicht mit „Fertig“ (Status: Unbekannt)"}
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            for state, reason in ends.items():
                await r.tick(5, state="printing")
                await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 2})
                await r.tick(5, state=state)
                self.assertEqual(r.plans(), [], state)
                self.assertEqual(r.messages()[-1], f"Geplantes Laden von Kopf 3 entfällt: {reason}")
            # the end happened while MakerSlice was down: never seen
            await r.tick(5, state="printing")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 3})
            r.restart()
            await r.tick(600, state="complete")
            self.assertEqual(r.plans(), [])
            self.assertEqual(r.messages()[-1], "Geplantes Laden von Kopf 4 entfällt: Druckende nicht gesehen")
            self.assertEqual(r.driver.sent, [], "nothing loaded in any of these")

    async def test_load_head_expires(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            # seen „Fertig“, but Klipper not ready for a day (a load waits): dropped 24 h after the end
            await r.tick(state="printing")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            await r.tick(60, state="complete", klippyState="shutdown")
            await r.tick(23 * 3600)
            self.assertEqual(len(r.plans()), 1, "waits while Klipper is not ready")
            await r.tick(3600 + 1)
            self.assertEqual(r.plans(), [])
            self.assertEqual(r.messages()[-1], "Geplantes Laden von Kopf 1 entfällt: 24 h nach dem Druckende nicht geladen")
            # a print that stands paused for two days: no end seen in 48 h
            await r.tick(5, state="paused", klippyState="ready")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 1})
            await r.tick(47 * 3600)
            self.assertEqual(len(r.plans()), 1)
            await r.tick(3600 + 1)
            self.assertEqual(r.plans(), [])
            self.assertEqual(r.messages()[-1], "Geplantes Laden von Kopf 2 entfällt: seit 48 h geplant, kein Druckende gesehen")
            self.assertEqual(r.driver.sent, [])

    async def test_a_plan_stays_until_its_command_worked_and_failures_are_tried_three_times(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            await r.tick()
            # running: stays in the list as „läuft“, cannot be cancelled there (Stopp can)
            r.driver.gate = asyncio.Event()
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            await asyncio.sleep(0)
            self.assertEqual(r.hub.plans_json(r.rt)[0]["text"], "Kopf 1 aus dem ACE laden – läuft")
            from makerslice_web.errors import ApiError
            with self.assertRaises(ApiError) as e:
                await r.hub.command(PID, {"command": "planCancel", "id": r.plans()[0]["id"]})
            self.assertEqual(e.exception.code, "command_running")
            r.driver.gate.set()
            r.driver.gate = None
            await r.settle()
            self.assertEqual(r.plans(), [], "done: gone")
            # failing: kept, tried again 5 min later, dropped after the third failure
            r.driver.fails = 5
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 1})
            await r.settle()
            p = r.plans()[0]
            self.assertEqual((p["fails"], "running" in p), (1, False))
            self.assertIn("Geplantes Laden von Kopf 2: Versuch 1 von 3 fehlgeschlagen (ACE meldet: Fach leer) – nächster "
                          "Versuch in 5 min", r.messages())
            await r.tick(60)
            self.assertEqual(len(r.driver.tried), 2, "not again right away")
            await r.tick(240)
            self.assertEqual((len(r.driver.tried), r.plans()[0]["fails"]), (3, 2))
            await r.tick(300)
            self.assertEqual(len(r.driver.tried), 4)
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplantes Laden von Kopf 2 entfällt nach 3 Fehlversuchen: ACE meldet: Fach leer", r.messages())
            # a dry plan the same way
            r.driver.fails = 3
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240, "at": r.clock[0], "avg": None})
            await r.tick()
            await r.tick(300)
            self.assertEqual(r.plans()[0]["fails"], 2)
            await r.tick(300)
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplantes Trocknen (ACE 1) entfällt nach 3 Fehlversuchen: ACE meldet: Fach leer", r.messages())
            self.assertEqual(r.driver.sent, ["ACE_LOAD_HEAD HEAD=0"])
            # started, then MakerSlice restarted: unknown – not again by itself
            r.driver.gate = asyncio.Event()
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 2})
            await asyncio.sleep(0)
            old = r.hub
            r.restart()
            await r.tick(5)
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplantes Laden von Kopf 3 entfällt: unterbrochen, Ergebnis unbekannt (MakerSlice wurde neu "
                          "gestartet)", r.messages())
            r.driver.gate.set()
            while old._long_tasks:
                await asyncio.gather(*list(old._long_tasks))

    async def test_stop_drops_loads_and_due_drying(self):
        with tempfile.TemporaryDirectory() as d:
            # a planned load runs and „Stopp“ is pressed: dropped as stopped, not retried
            r = Rig(d)
            await r.tick()
            r.driver.gate = asyncio.Event()
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 1})
            await asyncio.sleep(0)
            self.assertIsNotNone(r.rt.long_task)
            await r.hub.stop(r.rt, {"command": "stop", "confirm": True})
            await r.settle()
            self.assertEqual(r.plans(), [])
            self.assertIn("Geplantes Laden von Kopf 2 entfällt: „Stopp“ wurde gedrückt", r.messages())
            self.assertFalse(any("unterbrochen" in m or "Fehlversuch" in m for m in r.messages()))
            r.driver.gate = None
        with tempfile.TemporaryDirectory() as d:
            # a macro from the touchscreen runs at night: a load waits for the morning, one dry plan is due, one later
            r = Rig(d, now=at(16, 23, 30))
            r.hub.night[PID] = {"from": "23:00", "to": "06:30"}
            await r.tick()
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            await r.tick(5, klipperBusy=True)
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240, "at": r.clock[0] - 60, "avg": None})
            later = r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240,
                                          "at": r.clock[0] + 3 * 3600, "avg": None})
            await r.tick(5)
            self.assertEqual(len(r.plans()), 3, "the due one waits for the macro")
            await r.hub.stop(r.rt, {"command": "stop", "confirm": True})
            self.assertEqual(r.plans(), [later], "a dry plan for later stays")
            self.assertIn("Geplantes Laden von Kopf 1 entfällt: „Stopp“ wurde gedrückt", r.messages())
            self.assertIn("Geplantes Trocknen (ACE 1) entfällt: „Stopp“ wurde gedrückt", r.messages())
            self.assertEqual(r.driver.sent, [])

    async def test_a_real_runtime_poll_runs_a_due_plan_and_reports_plans_and_power(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            self.assertIsInstance(r.rt, Runtime)
            await r.rt.poll()
            st = r.rt.state_json()
            self.assertEqual((st["plans"], st["power"]), ([], None), "no plans, no prices")
            p = r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240, "at": int(T0 + 600), "avg": None})
            st = json.loads(json.dumps(r.rt.state_json()))
            self.assertEqual([(x["id"], x["kind"], x["at"]) for x in st["plans"]], [(p["id"], "dry", int(T0 + 600))])
            self.assertIsNone(st["power"])
            r.prices()
            self.assertEqual(r.rt.state_json()["power"]["now"], 25.0)
            r.clock[0] = T0 + 600
            await r.rt.poll()
            await r.settle()
            self.assertEqual(r.driver.sent, ["ACE_DRY ACE=0 TEMP=45 DURATION=240"])
            self.assertEqual(r.rt.state_json()["plans"], [])

    async def test_plan_cancel_works_offline(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            await r.tick(state="printing")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            r.driver.offline = True
            await r.tick(5)
            self.assertFalse(r.rt.online)
            polls = r.driver.polls
            await r.hub.command(PID, {"command": "planCancel", "id": r.plans()[0]["id"]})
            self.assertEqual(r.plans(), [])
            self.assertEqual(r.driver.polls, polls, "no poll that would wait for the printer")

    async def test_plans_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            await r.tick(state="printing")
            await r.hub.command(PID, {"command": "plan", "kind": "loadHead", "head": 0})
            r.hub.plans.add(PID, {"kind": "dry", "unit": 0, "temp": 45, "minutes": 240, "at": int(T0 + 7200), "avg": 9.5})
            before = r.plans()
            again = r.make_hub()
            self.assertEqual(again.plans.of(PID), before)
            self.assertEqual(json.loads((Path(d) / "plans.json").read_text())["plans"][PID], before)
            texts = [p["text"] for p in again.plans_json(r.rt)]
            self.assertEqual(texts, ["Kopf 1 aus dem ACE laden – nach dem Druck",
                                     "Trocknen 45 °C · 4 h ab 16:00 (günstigster Strom, Ø 9,5 ct/kWh)"])
            again.plans.forget(PID)
            self.assertEqual(r.make_hub().plans.of(PID), [], "a removed printer takes its plans along")


class ConfigTests(unittest.TestCase):
    def test_power_prices_never_on_dev_and_test_servers(self):
        from makerslice_web.config import Config, load
        with tempfile.TemporaryDirectory() as d:
            base = ["--state-dir", d, "--cache-dir", d]
            self.assertTrue(load(base, env={}).power_prices, "on in operation")
            self.assertFalse(load(base, env={"MAKERSLICE_POWER_PRICES": "0"}).power_prices)
            self.assertFalse(load([*base, "--dev-user", "e2e@local"], env={}).power_prices, "dev server: off")
            self.assertFalse(load([*base, "--dev-user", "e2e@local", "--power-prices", "1"],
                                  env={"MAKERSLICE_POWER_PRICES": "1"}).power_prices, "even when asked for")
            self.assertFalse(load([*base, "--dev-user", "e2e@local", "--test-endpoints", '{"github": "http://127.0.0.1:1"}'],
                                  env={}).power_prices)
            self.assertFalse(Config(state_dir=Path(d), cache_dir=Path(d), power_prices=True,
                                    test_endpoints={"github": "http://127.0.0.1:1"}).power_prices)
            self.assertTrue(Config(state_dir=Path(d), cache_dir=Path(d), power_prices=True).power_prices)


if __name__ == "__main__":
    unittest.main()
