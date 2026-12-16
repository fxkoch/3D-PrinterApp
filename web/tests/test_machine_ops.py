"""Filament handling and automatic calibration (machine_ops.py): G-code, limits, refusals – no real printer."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace as NS

import support  # noqa: F401 – import path

from makerslice_web import machine_ops
from makerslice_web.errors import ApiError
from makerslice_web.status import AceSlot, MultiACE


class FakeDriver:
    def __init__(self):
        self.sent = []

    async def run_gcode(self, script, timeout=10):
        self.sent.append((script, timeout))


def runtime(state="idle", temp=25.0, ace=True, model="snapmakerU1", kind="moonraker", swap=False):
    heads = [AceSlot(0, True, "PLA"), None, AceSlot(2, True, "PETG"), None]
    status = NS(state=state, is_active=state in ("printing", "paused"), activeTool=0,
                tools=[NS(temperature=temp, target=0)] * 4,
                ace=MultiACE("multi", [], heads, swap) if ace else None)
    rt = NS(conn=NS(kind=kind, model=model), status=status, driver=FakeDriver(), busy=None, emitted=0)
    rt.emit = lambda: setattr(rt, "emitted", rt.emitted + 1)
    return rt


def run(rt, body):
    title, text, action = machine_ops.plan(rt, body)
    asyncio.run(action(rt.driver))
    return [g for g, _ in rt.driver.sent]


class MachineOpsTests(unittest.TestCase):
    def test_extrude_needs_a_hot_nozzle_and_known_lengths(self):
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(temp=120), {"command": "extrude", "millimetres": 10})
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(temp=220), {"command": "extrude", "millimetres": 500})
        self.assertEqual(run(runtime(temp=220), {"command": "extrude", "millimetres": -50}), ["M83\nG1 E-50.0 F300"])

    def test_nothing_moves_during_a_print_or_a_swap(self):
        for rt in (runtime(state="printing", temp=220), runtime(state="paused", temp=220), runtime(swap=True)):
            with self.assertRaises(ApiError) as e:
                machine_ops.plan(rt, {"command": "loadHead", "head": 0})
            self.assertEqual(e.exception.status, 409)

    def test_ace_commands(self):
        self.assertEqual(run(runtime(), {"command": "loadHead", "head": 2}), ["ACE_LOAD_HEAD HEAD=2"])
        self.assertEqual(run(runtime(), {"command": "unloadHead", "head": 0}), ["ACE_UNLOAD_HEAD HEAD=0"])
        self.assertEqual(run(runtime(), {"command": "aceDry", "unit": 1, "on": True, "temperature": 50, "minutes": 240}),
                         ["ACE_DRY ACE=1 TEMP=50 DURATION=240"])
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(), {"command": "aceDry", "unit": 0, "on": True, "temperature": 70})
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(ace=False), {"command": "loadHead", "head": 0})
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(), {"command": "loadHead", "head": 4})

    def test_calibration_sequence_and_heaters_off(self):
        rt = runtime()
        with self.assertRaises(ApiError):
            machine_ops.plan(rt, {"command": "calibrate", "steps": ["offsets", "mesh"], "bedTemperature": 70, "confirm": True})
        off = run(runtime(), {"command": "calibrate", "steps": ["offsets"], "bedTemperature": 55, "confirm": True})
        self.assertEqual(off[:3], ["G28", "DETECT_BED_PLATE PRESENCE=0", "_EXTRUDER_OFFSET_ACTION_PREHEAT"])
        self.assertIn("_EXTRUDER_OFFSET_ACTION_AUTO_CLEAN_T3", off[6])
        self.assertEqual(off[7:9], ["XYZ_OFFSET_CALIBRATE_ALL", "_EXTRUDER_OFFSET_ACTION_EXIT"])
        sent = run(rt, {"command": "calibrate", "steps": ["pa", "mesh"], "bedTemperature": 70, "confirm": True})
        self.assertEqual(sent, ["G28", "DETECT_BED_PLATE", "AUTO_BED_MESH_CALIBRATE TEMP=70",
                                "BED_MESH_PROFILE SAVE=default", "ACE_PA_CALIBRATE HEAD=0 FORCE=1",
                                "ACE_PA_CALIBRATE HEAD=2 FORCE=1", "SAVE_CONFIG RESTART=0",
                                "M140 S0\nM104 T0 S0\nM104 T1 S0\nM104 T2 S0\nM104 T3 S0"])
        self.assertGreater(rt.emitted, 5, "progress shown step by step")

    def test_calibration_refusals_and_heaters_off_after_a_failure(self):
        for body in ({"command": "calibrate", "steps": ["mesh"], "bedTemperature": 70},           # not confirmed
                     {"command": "calibrate", "steps": [], "bedTemperature": 70, "confirm": True},
                     {"command": "calibrate", "steps": ["mesh"], "bedTemperature": 110, "confirm": True},
                     {"command": "calibrate", "steps": ["fire"], "bedTemperature": 55, "confirm": True}):
            with self.assertRaises(ApiError):
                machine_ops.plan(runtime(), body)
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(model="kobraS1"), {"command": "calibrate", "steps": ["mesh"], "bedTemperature": 55, "confirm": True})
        rt = runtime()

        async def boom(script, timeout=10):
            rt.driver.sent.append((script, timeout))
            if script.startswith("AUTO_BED"):
                raise RuntimeError("probe failed")
        rt.driver.run_gcode = boom
        _, _, action = machine_ops.plan(rt, {"command": "calibrate", "steps": ["mesh"], "bedTemperature": 55, "confirm": True})
        with self.assertRaises(RuntimeError):
            asyncio.run(action(rt.driver))
        self.assertTrue(rt.driver.sent[-1][0].startswith("M140 S0"), "heaters off even after a failure")

    def test_capabilities(self):
        caps = machine_ops.capabilities(runtime().conn, runtime().status)
        self.assertTrue(caps["autoCalibrate"] and caps["filament"]["aceLoad"])
        self.assertIsNone(machine_ops.capabilities(NS(kind="bambuLAN", model="x"), None)["filament"])
        no_ace = machine_ops.capabilities(NS(kind="moonraker", model="snapmakerU1"), runtime(ace=False).status)
        self.assertNotIn("pa", [x["id"] for x in no_ace["calibrationSteps"]])


if __name__ == "__main__":
    unittest.main()


class DryDuringPrintTests(unittest.TestCase):
    def test_the_ace_dries_during_a_print_but_nothing_else_moves(self):
        # user OK 16.12.2026: „ACE darf auch während drucken trocknen“
        self.assertTrue(run(runtime(state="printing"), {"command": "aceDry", "unit": 0, "on": True, "temperature": 45,
                                                         "minutes": 240})[0].startswith("ACE_DRY ACE=0 TEMP=45"))
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(state="printing"), {"command": "loadHead", "head": 0})


class ChamberTests(unittest.TestCase):
    def test_chamber_preheat_and_off(self):
        self.assertEqual(run(runtime(), {"command": "chamber", "on": True}),
                         ["M140 S100\nSET_PURIFIER_MODE MODE=2 DESIRE_TEMP=50 FAN_SPEED=0.6"])
        self.assertEqual(run(runtime(), {"command": "chamber", "on": False}), ["SET_PURIFIER_MODE MODE=0\nM140 S0"])
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(state="printing"), {"command": "chamber", "on": True})
        with self.assertRaises(ApiError):
            machine_ops.plan(runtime(model="kobraS1"), {"command": "chamber", "on": True})


class QuietModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_quiet_mode_is_kept_during_prints(self):
        import tempfile
        from pathlib import Path
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                             allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            sent = []

            async def setp(p):
                sent.append(p)
            rt = NS(conn=NS(id="p1", name="U1"), command_lock=asyncio.Lock(),
                    driver=NS(capabilities=lambda s: {"speed": "percent"}, set_speed_percent=setp),
                    status=NS(state="printing", speedPercent=100.0, speedMode=None))
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [], "off by default")
            hub.set_quiet("p1", "full")
            rt.status.currentLayer = 0
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [], "not during the start sequence (queue blocked by bed mesh / calibration)")
            rt.status.currentLayer = 1
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [50])
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [50], "not again within 20 s")
            hood = []

            async def gcode(script, timeout=10):
                hood.append(script)
            rt.driver.run_gcode = gcode
            rt.status.purifier = NS(modeId=1, exhaustBase=0.6, innerBase=0.0, desiredTemp=45.0, criticalTemp=51.0)
            hub._quiet_applied.clear()
            rt.status.speedPercent = 50.0
            await hub.enforce_quiet(rt)
            self.assertEqual(hood, ["SET_PURIFIER_MODE MODE=1 DESIRE_TEMP=45 ALARM_TEMP=51 FAN_SPEED=0.3 DYNAMIC_FAN_CONTROL=1"])
            rt.status.purifier.exhaustBase = 0.3   # the cover may speed up itself – never pushed down again
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(len(hood), 1)
            again = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                               allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            self.assertEqual(again.quiet.get("p1"), "full", "kept across restarts")
            again.set_quiet("p1", "hood")
            sent.clear(); again._quiet_applied.clear(); rt.status.speedPercent = 100.0
            rt.status.purifier.exhaustBase = 0.6
            await again.enforce_quiet(rt)
            self.assertEqual(sent, [], "hood mode keeps the speed")

    async def test_night_window_and_tested_sections(self):
        import tempfile
        from datetime import datetime
        from pathlib import Path
        from makerslice_web.hub import PrinterHub, in_night
        night = {"from": "23:00", "to": "06:30"}
        self.assertEqual([in_night(night, datetime(2026, 12, 16, h, m)) for h, m in ((22, 59), (23, 0), (3, 0), (6, 29), (6, 30))],
                         [False, True, True, True, False])
        self.assertTrue(in_night({"from": "13:00", "to": "15:00"}, datetime(2026, 12, 16, 14, 0)))
        with tempfile.TemporaryDirectory() as d:
            mk = lambda: PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),  # noqa: E731
                                    allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            hub = mk()
            sent, hood = [], []

            async def setp(p):
                sent.append(p)

            async def gcode(script, timeout=10):
                hood.append(script)
            rt = NS(conn=NS(id="p1", name="U1"), command_lock=asyncio.Lock(),
                    driver=NS(capabilities=lambda s: {"speed": "percent"}, set_speed_percent=setp, run_gcode=gcode),
                    status=NS(state="printing", speedPercent=100.0, speedMode=None, currentLayer=5,
                              purifier=NS(modeId=1, exhaustBase=0.3, innerBase=0.0, desiredTemp=45.0, criticalTemp=51.0)))
            clock = [datetime(2026, 12, 16, 19, 30)]
            hub.now = lambda: clock[0]
            hub.set_night("p1", night)
            hub.night_tick("p1", "U1", clock[0])
            self.assertIsNone(hub.quiet.get("p1"), "evening: normal")
            clock[0] = datetime(2026, 12, 16, 23, 0)
            hub.night_tick("p1", "U1")
            self.assertEqual(hub.quiet.get("p1"), "full")
            self.assertEqual(mk().night["p1"]["auto"], True, "kept across restarts")
            # a protected section (first layer / top surface / ironing at 101 %) is never slowed down
            rt.status.speedPercent = 101.0
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [])
            rt.status.speedPercent = 100.0          # the section restored the tempo from before
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [50])
            # morning inside a protected section: the section restores 50 % – the tempo goes back right after it
            rt.status.speedPercent = 101.0
            clock[0] = datetime(2026, 12, 17, 6, 30)
            hub.night_tick("p1", "U1")
            self.assertIsNone(hub.quiet.get("p1"))
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [50])
            rt.status.speedPercent = 50.0
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, [50, 100])
            self.assertEqual(hood, [], "the cover fan stays at its quiet base speed (16.12.2026: only loud when needed)")
            # quiet chosen by hand at night stays in the morning
            clock[0] = datetime(2026, 12, 17, 23, 5)
            hub.night_tick("p1", "U1")
            hub.night["p1"]["auto"] = False      # what the quiet command does
            clock[0] = datetime(2026, 12, 18, 7, 0)
            hub.night_tick("p1", "U1")
            self.assertEqual(hub.quiet.get("p1"), "full")

    async def test_quiet_is_a_tempo_limit_on_klipper_printers(self):
        # user 16.12.2026: „Tempolimit finde ich gut. Haubenlüfter nur laut wenn unbedingt nötig bzw sinnvoll“
        import tempfile
        from pathlib import Path
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            mk = lambda: PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),  # noqa: E731
                                    allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            hub = mk()
            sent, percent = [], []

            async def gcode(script, timeout=10):
                sent.append(script)

            async def setp(p):
                percent.append(p)
            rt = NS(conn=NS(id="p1", name="U1"), command_lock=asyncio.Lock(),
                    driver=NS(capabilities=lambda s: {"speed": "percent"}, set_speed_percent=setp, run_gcode=gcode),
                    status=NS(state="printing", speedPercent=100.0, speedMode=None, currentLayer=5, maxVelocity=500.0,
                              klippyState="ready",
                              purifier=NS(modeId=1, exhaustBase=0.6, innerBase=0.0, desiredTemp=42.0, criticalTemp=48.0)))
            # no quiet mode: only the cover fan goes to its quiet base speed (cooling mode keeps its own control)
            await hub.enforce_quiet(rt)
            self.assertEqual(sent, ["SET_PURIFIER_MODE MODE=1 DESIRE_TEMP=42 ALARM_TEMP=48 FAN_SPEED=0.3 DYNAMIC_FAN_CONTROL=1"])
            rt.status.purifier.exhaustBase = 0.3
            # filter modes (ASA/ABS) keep the printer's speed unless a quiet mode is on
            rt.status.purifier = NS(modeId=2, exhaustBase=0.0, innerBase=0.6, desiredTemp=50.0, criticalTemp=None)
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(len(sent), 1)
            rt.status.purifier = NS(modeId=1, exhaustBase=0.3, innerBase=0.0, desiredTemp=42.0, criticalTemp=48.0)
            # "Leise": the tempo limit, the speed factor is not touched
            hub.set_quiet("p1", "full")
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(sent[-1], "SET_VELOCITY_LIMIT VELOCITY=120")
            self.assertEqual(percent, [])
            self.assertEqual(mk()._limited, {"p1": 500.0}, "what to go back to survives a restart")
            rt.status.maxVelocity = 120.0
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(len(sent), 2, "limit is set: nothing again")
            # a print still at half speed from before (deploy during a night print) goes back to 100 %
            rt.status.speedPercent = 50.0
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(percent, [100])
            rt.status.speedPercent = 101.0           # inside a section of an older wrapped file: hands off
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(percent, [100])
            rt.status.speedPercent = 100.0
            # quiet off: the limit is lifted – also when the print is over by then
            hub.set_quiet("p1", None)
            rt.status.state = "complete"
            hub._quiet_applied.clear()
            await hub.enforce_quiet(rt)
            self.assertEqual(sent[-1], "SET_VELOCITY_LIMIT VELOCITY=500")
            rt.status.maxVelocity = 500.0
            await hub.enforce_quiet(rt)
            self.assertEqual(hub._limited, {})
            self.assertEqual(len(sent), 3)


class ReplenishTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_colour_refill_is_kept_on(self):
        import tempfile
        from pathlib import Path
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                             allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            sent = []

            async def gcode(script, timeout=10):
                sent.append(script)
            rt = NS(conn=NS(id="p1", name="U1"), command_lock=asyncio.Lock(), driver=NS(run_gcode=gcode),
                    status=NS(state="printing", replenishIgnoresColor=True))
            await hub.enforce_replenish(rt)
            self.assertEqual(sent, [], "only when switched on")
            hub.set_start_prefs("p1", {"sameColor": True})
            await hub.enforce_replenish(rt)
            self.assertEqual(sent, ["SET_PRINT_PREFERENCES AUTO_REPLENISH_FILAMENT=1 REPLENISH_IGNORE_COLOR=0"])
            await hub.enforce_replenish(rt)
            self.assertEqual(len(sent), 1, "not again within 2 minutes")
            hub._replenish_set.clear()
            rt.status.replenishIgnoresColor = False
            await hub.enforce_replenish(rt)
            self.assertEqual(len(sent), 1, "already right")

    async def test_print_start_sets_same_colour(self):
        from makerslice_web.drivers.moonraker import MoonrakerDriver
        drv = MoonrakerDriver.__new__(MoonrakerDriver)
        drv.conn = NS(model="snapmakerU1")
        drv.start_prefs = lambda: {"sameColor": True}
        sent = []

        async def gcode(script, timeout=10):
            sent.append(script)
        drv.run_gcode = gcode
        await drv._before_print()
        prefs = next(x for x in sent if x.startswith("SET_PRINT_PREFERENCES"))
        self.assertIn("REPLENISH_IGNORE_COLOR=0", prefs)
        self.assertIn("BED_LEVEL=1", prefs)
        self.assertIn("SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=0 MAP_EXTRUDER=0", sent[0], "identity when nothing chosen")

    async def test_head_map_before_start(self):
        from makerslice_web.drivers.moonraker import MoonrakerDriver
        from makerslice_web.spools import check_head_map
        drv = MoonrakerDriver.__new__(MoonrakerDriver)
        drv.conn = NS(model="snapmakerU1")
        drv.start_prefs = lambda: {}
        drv.head_map = lambda: [2, 1, 0, 3]
        sent = []

        async def gcode(script, timeout=10):
            sent.append(script)
        drv.run_gcode = gcode
        await drv._before_print()
        self.assertIn("CONFIG_EXTRUDER=0 MAP_EXTRUDER=2", sent[0])
        self.assertIn("CONFIG_EXTRUDER=2 MAP_EXTRUDER=0", sent[0])
        self.assertEqual(check_head_map([2], {0}), [2, 1, 2, 3], "PETG of file head 1 from spool 3")
        self.assertIsNone(check_head_map([0, 1, 2, 3]))
        with self.assertRaises(ValueError):
            check_head_map([2, 2], {0, 1})


class OffsetWarningTests(unittest.TestCase):
    def test_new_nozzle_warns_only_for_multi_head_prints(self):
        import tempfile
        from pathlib import Path
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                             allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            hub.set_start_prefs("p1", {"uncalibrated": [3]})
            self.assertEqual(hub.offset_warnings("p1", {3}), [], "one head: nothing shifts")
            self.assertEqual(hub.offset_warnings("p1", {0, 2}), [], "the swapped head is not used")
            self.assertTrue(hub.offset_warnings("p1", {0, 3})[0].startswith("Kopf 4: neue Düse"))
            hub.offsets_measured("p1")
            self.assertEqual(hub.offset_warnings("p1", {0, 3}), [])
            again = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                               allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            self.assertEqual(again.start_prefs["p1"]["uncalibrated"], [], "kept on disk")


class DryWarningTests(unittest.TestCase):
    def test_humid_ace_warns_for_petg_not_for_pla(self):
        import tempfile
        from pathlib import Path
        from makerslice_web.hub import PrinterHub
        with tempfile.TemporaryDirectory() as d:
            hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                             allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
            fil = [NS(present=True, type="PETG"), NS(present=True, type="ASA"), NS(present=True, type="PETG"), NS(present=True, type="PLA")]
            hub.runtimes["p1"] = NS(status=NS(ace=NS(units=[NS(connected=True, humidity=46.0)]), filaments=fil))
            w = hub.dry_warnings("p1", {0, 3})
            self.assertEqual(len(w), 1)
            self.assertTrue(w[0].startswith("Kopf 1 (PETG): 46 % Feuchte"))
            self.assertEqual(hub.dry_warnings("p1", {3}), [], "PLA tolerates 46 %")


class EtaTests(unittest.TestCase):
    def test_remaining_time_ignores_start_up_and_follows_the_pace(self):
        from makerslice_web.hub import Runtime
        rt = NS(est_total=8 * 3600.0, start_offset=900.0, hub=NS(pace_factor=lambda pid: 1.0), conn=NS(id="p"))
        # 5 % done after 15 min start-up + 20 min printing: the old formula said 35 min / 0.05 → 11 h 05 min left
        early = Runtime.eta(rt, NS(progress=0.05, printDuration=900 + 1200))
        self.assertAlmostEqual(early / 3600, 7.5, delta=0.2, msg="≈ the slicer's 7 h 36 min, barely pace-corrected yet")
        # half way, printing 10 % faster than the slicer said: 3 h 36 min of printing for 4 h of slicer time
        mid = Runtime.eta(rt, NS(progress=0.5, printDuration=900 + 0.9 * 4 * 3600))
        self.assertAlmostEqual(mid / 3600, 3.6, delta=0.05)
        self.assertIsNone(Runtime.eta(NS(est_total=None, start_offset=None), NS(progress=0.5, printDuration=100)))
        # this printer is usually 10 % faster than the slicer: right from the start
        fast = NS(est_total=8 * 3600.0, start_offset=900.0, hub=NS(pace_factor=lambda pid: 0.9), conn=NS(id="p"))
        self.assertAlmostEqual(Runtime.eta(fast, NS(progress=0.01, printDuration=960)) / 3600, 7.13, delta=0.05)

    def test_restart_mid_print_keeps_the_real_pace(self):
        """2026-12-13: test plate, slicer 672 min, at 39 % after 6.5 h – 1.5× slower. After a restart the start-up was
        estimated back as 2.2 h and the pace looked like 1.0: 6.8 h left instead of ~10."""
        import tempfile
        from pathlib import Path
        from makerslice_web.hub import PrinterHub, Runtime
        with tempfile.TemporaryDirectory() as d:
            def hub_():
                return PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: None),
                                  allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)

            def runtime(hub):
                rt = Runtime.__new__(Runtime)
                rt.__dict__.update(est_file="plate.gcode", est_total=672 * 60.0, start_offset=None, learnable=False, hub=hub,
                                   conn=NS(id="p"), driver=NS(), status=None)
                return rt
            hub = hub_()
            rt = runtime(hub)
            st = lambda p, t: NS(is_active=True, fileName="plate.gcode", currentLayer=5, progress=p, printDuration=t,
                                 state="printing", reportedRemainingSeconds=None)
            Runtime._track_eta(rt, st(0.01, 650))               # seen from the start: start-up 650 s, learnable
            self.assertEqual((rt.start_offset, rt.learnable), (650, True))
            # MakerSlice restarts (deploy) at 39 %: a new hub and runtime, the kept start comes back
            hub2 = hub_()
            rt2 = runtime(hub2)
            s = st(0.39, 23516)
            Runtime._track_eta(rt2, s)
            self.assertEqual((rt2.start_offset, rt2.learnable), (650, True))
            self.assertAlmostEqual(s.reportedRemainingSeconds / 3600, 9.9, delta=0.3)
            # never seen before (no kept start): the usual start-up, not "whatever makes the pace 1.0"
            rt3 = runtime(hub_())
            rt3.est_file = "other.gcode"
            s3 = NS(**{**vars(s), "fileName": "other.gcode"})
            Runtime._track_eta(rt3, s3)
            self.assertEqual((rt3.start_offset, rt3.learnable), (600, False))
            self.assertGreater(s3.reportedRemainingSeconds / 3600, 9.5)
            # the same file printed again from the start is a new print – the kept start does not apply
            self.assertIsNone(hub2.recall_eta("p", "plate.gcode", 100))


    def test_switch_from_quiet_to_normal_shows_within_the_hour(self):
        """The U1's own quiet mode is invisible to MakerSlice: 44 % at 1.5x, then normal speed (1.0x)."""
        from makerslice_web.hub import Runtime
        rt = Runtime.__new__(Runtime)
        est = 672 * 60.0
        rt.__dict__.update(est_file="plate.gcode", est_total=est, start_offset=600.0, learnable=True,
                           hub=NS(pace_factor=lambda pid: 1.0), conn=NS(id="p"))
        st = lambda p, t: NS(state="printing", progress=p, printDuration=t)
        t, p = 600.0, 0.0
        while p < 0.44 - 1e-9:                        # quiet: every percent takes 1.5x the slicer's time
            p = round(p + 0.01, 2); t += 0.01 * est * 1.5
            Runtime._mark_progress(rt, st(p, t))
        self.assertAlmostEqual(Runtime.eta(rt, st(p, t)) / 3600, 0.56 * 11.2 * 1.5, delta=0.3)
        for _ in range(8):                            # 8 % at normal speed (~54 min)
            p = round(p + 0.01, 2); t += 0.01 * est
            Runtime._mark_progress(rt, st(p, t))
        self.assertAlmostEqual(Runtime.recent_pace(rt, st(p, t)), 1.0, delta=0.05)
        self.assertAlmostEqual(Runtime.eta(rt, st(p, t)) / 3600, 0.48 * 11.2, delta=0.3)
        # finished this way: half quiet, half normal – not learned
        for _ in range(48):
            p = round(p + 0.01, 2); t += 0.01 * est
            Runtime._mark_progress(rt, st(p, t))
        self.assertFalse(Runtime._steady(rt, st(1.0, t)))


class DefectTests(unittest.TestCase):
    def test_camera_ai_texts_and_status(self):
        from makerslice_web.hub import defect_text
        from makerslice_web.status import PrinterStatus
        self.assertTrue(defect_text("detected noodle").startswith("Kamera-KI: Spaghetti"))
        self.assertEqual(defect_text("Heater off"), "Heater off")
        s = PrinterStatus()
        s.apply_moonraker({"defect_detection": {"main_enable": True, "noodle": {"enable": True, "sensitivity": "low"},
                                                "clean_bed": {"enable": False, "sensitivity": "high"}}})
        self.assertEqual(s.defect, {"main": True, "noodle": {"enable": True, "sensitivity": "low"},
                                    "clean_bed": {"enable": False, "sensitivity": "high"}})


class StopAndBusyTests(unittest.IsolatedAsyncioTestCase):
    """Review 2026-12-06: long commands could not be stopped, commands queued behind a running macro, a print upload
    could start behind a calibration."""

    def hub(self, d):
        from pathlib import Path
        from makerslice_web.hub import PrinterHub
        log = []
        hub = PrinterHub(NS(path=Path(d) / "printers.json", printers=[]), NS(add=lambda *a, **k: log.append(a)),
                         allow_loopback=False, broadcast=lambda *a: None, watchers=lambda: 0)
        return hub, log

    def rt(self, **status):
        calls = []

        async def estop():
            calls.append("estop")

        async def restart():
            calls.append("restart")
        st = NS(**{"is_active": False, "state": "standby", "klipperBusy": False, **status})
        rt = NS(conn=NS(id="p1", name="U1"), status=st, command_lock=asyncio.Lock(), long_task=None, busy=None,
                driver=NS(emergency_stop=estop, firmware_restart=restart), wake=asyncio.Event(), calls=calls)
        rt.emit = lambda: None
        return rt

    async def test_stop_cancels_the_long_command_and_emergency_stops(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            hub, log = self.hub(d)
            rt = self.rt()
            with self.assertRaises(ApiError) as e:
                await hub.stop(rt, {"command": "stop"})
            self.assertEqual(e.exception.status, 400)
            with self.assertRaises(ApiError) as e:
                await hub.stop(rt, {"command": "stop", "confirm": True})
            self.assertEqual(e.exception.code, "nothing_running")
            rt.long_task = asyncio.create_task(asyncio.sleep(3600))
            rt.busy = "Kalibrieren"
            await hub.stop(rt, {"command": "stop", "confirm": True})
            self.assertTrue(rt.long_task.cancelled())
            self.assertEqual(rt.calls, ["estop", "restart"])
            self.assertIn("Gestoppt: Kalibrieren", log[-1][1])
            rt.status.is_active, rt.status.state = True, "printing"
            with self.assertRaises(ApiError) as e:
                await hub.stop(rt, {"command": "stop", "confirm": True})
            self.assertEqual(e.exception.code, "printing", "a print is ended with Abbrechen")

    async def test_busy_printer_refuses_heat_and_move_but_not_heaters_off(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            hub, _ = self.hub(d)
            rt = self.rt(klipperBusy=True)
            for cmd in ("preheat", "extrude", "calibrate", "startFile"):
                with self.assertRaises(ApiError) as e:
                    hub._guard_busy(rt, cmd)
                self.assertEqual(e.exception.code, "printer_working", cmd)
            hub._guard_busy(rt, "heatersOff")
            hub._guard_busy(rt, "light")
            rt.status.klipperBusy = False
            hub.print_upload_pending = lambda pid: pid == "p1"
            with self.assertRaises(ApiError) as e:
                hub._guard_busy(rt, "calibrate")
            self.assertEqual(e.exception.code, "upload_running")
            hub._guard_busy(rt, "preheat")

    async def test_print_upload_waits_for_a_running_command(self):
        from makerslice_web.uploads import UploadManager
        rt = self.rt()
        rt.online = True
        UploadManager._require_printable(rt, "print")
        await rt.command_lock.acquire()
        rt.busy = "Düsenversatz messen"
        with self.assertRaises(ApiError) as e:
            UploadManager._require_printable(rt, "print")
        self.assertIn("Düsenversatz messen", str(e.exception))
        UploadManager._require_printable(rt, "upload")
        rt.command_lock.release()
        rt.busy = None
        rt.status.klipperBusy = True
        with self.assertRaises(ApiError):
            UploadManager._require_printable(rt, "print")

    def test_idle_timeout_marks_a_running_macro(self):
        from makerslice_web.status import PrinterStatus
        s = PrinterStatus().apply_moonraker({"idle_timeout": {"state": "Printing", "printing_time": 12.0}})
        self.assertTrue(s.klipperBusy)
        self.assertTrue(s.to_json()["klipperBusy"])
        s = PrinterStatus().apply_moonraker({"idle_timeout": {"state": "Printing", "printing_time": 0.4}})
        self.assertFalse(s.klipperBusy, "a short command is no busy printer")
        s = PrinterStatus().apply_moonraker({"idle_timeout": {"state": "Ready", "printing_time": 0.0}})
        self.assertFalse(s.klipperBusy)


class EditDuringCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_printer_cannot_be_edited_or_removed_while_a_long_command_runs(self):
        from makerslice_web.hub import PrinterHub
        rt = NS(command_lock=asyncio.Lock(), busy="Kalibrieren")
        PrinterHub._refuse_while_running(rt, "Bearbeiten")
        await rt.command_lock.acquire()
        with self.assertRaises(ApiError) as e:
            PrinterHub._refuse_while_running(rt, "Bearbeiten")
        self.assertIn("Kalibrieren", str(e.exception))


class QuietEtaTests(unittest.TestCase):
    def test_quiet_mode_counts_before_the_real_pace_is_known(self):
        from makerslice_web.hub import Runtime
        rt = Runtime.__new__(Runtime)
        rt.conn = NS(id="p1"); rt.hub = NS(quiet={"p1": "full"}, pace_factor=lambda pid: 1.0, start_up_seconds=lambda pid: 600)
        rt.est_total, rt.start_offset = 222 * 60, None
        s = NS(progress=0.0, printDuration=60.0, speedPercent=100.0)
        self.assertAlmostEqual(rt.eta(s), 222 * 60 * 1.78 + 540, delta=1, msg="quiet on, not yet applied: 1.78×")
        rt.hub.quiet = {}
        self.assertAlmostEqual(rt.eta(s), 222 * 60 + 540, delta=1)
        s.speedPercent = 50.0
        self.assertAlmostEqual(rt.eta(s), 222 * 60 * 1.78 + 540, delta=1, msg="speed set on the display")
