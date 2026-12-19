"""Drivers against the virtual printers in tools/virtualprinters (non-default ports, see support.SIM_PORTS) and the
fake Moonraker. Never against a real printer."""
from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import time
import unittest
import unittest.mock
import urllib.request

import support
from fake_moonraker import FakeMoonraker

from makerslice_web import threemf
from makerslice_web.drivers import bambu
from makerslice_web.drivers.anycubic import AnycubicDriver
from makerslice_web.drivers.base import close_http
from makerslice_web.drivers.bambu import BambuDriver
from makerslice_web.drivers.moonraker import MoonrakerDriver
from makerslice_web.errors import PrinterError
from makerslice_web.models import PrinterConnection, new_id

P = support.SIM_PORTS


def sim_state(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/sim/state", timeout=5) as r:
        return json.loads(r.read())


async def wait_for(pred, timeout: float = 15.0, step: float = 0.2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = await pred()
        if v:
            return v
        await asyncio.sleep(step)
    raise AssertionError("Bedingung nicht erreicht")


def noop(*_a) -> None:
    pass


class U1SimTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = support.start_sim("u1")

    @classmethod
    def tearDownClass(cls):
        support.stop_sim(cls.sim)

    async def asyncSetUp(self):
        self.d = MoonrakerDriver(PrinterConnection(id=new_id(), name="U1", host=f"127.0.0.1:{P['u1']['moonraker']}"))

    async def asyncTearDown(self):
        await close_http()

    async def test_status_with_multiace(self):
        s = (await self.d.status()).to_json()
        self.assertEqual(s["state"], "standby")
        self.assertEqual(s["firmware"], "2.1.0-sim")
        self.assertEqual(len(s["tools"]), 4)
        ace = s["ace"]
        self.assertTrue(ace["isMultiMode"])
        self.assertEqual(ace["units"][0]["model"], "ACE 2 Pro")
        self.assertEqual([x["material"] for x in ace["units"][0]["slots"]], [None, "PETG", "PLA", "PETG"])
        self.assertEqual(ace["units"][0]["slots"][1]["color"], "#A9754F")
        self.assertEqual(ace["headSlots"], [None, None, None, None])
        self.assertEqual(s["filamentBox"]["humidity"], 22.0)

    async def test_commands_send_the_app_gcode(self):
        await self.d.set_bed_temperature(60)
        await self.d.set_tool_temperature(1, 215)
        await self.d.set_light(True)
        await self.d.set_speed_percent(50)
        await self.d.set_speed_mode(3)
        scripts = sim_state(P["u1"]["moonraker"])["scripts"]
        for expected in ("M140 S60", "M104 T1 S215", "SET_LED LED=cavity_led WHITE=1", "M220 S50", "M220 S125"):
            self.assertIn(expected, scripts)


class FakeMoonrakerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = support.TMP / f"fake-{support.free_port()}"
        self.dir.mkdir(parents=True)
        self.fake = FakeMoonraker(self.dir)
        port = await self.fake.serve()
        self.d = MoonrakerDriver(PrinterConnection(id=new_id(), name="U1", host=f"127.0.0.1:{port}", apiKey="k1"))

    async def asyncTearDown(self):
        await close_http()
        await self.fake.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def test_streamed_upload_with_progress_and_start(self):
        g = support.write_gcode(self.dir / "src" / "Teil.gcode", "Snapmaker U1", layers=300)
        seen, started = [], []
        await self.d.upload(g, "Teil.gcode", True, lambda a, b: seen.append((a, b)), lambda: started.append(1))
        up = self.fake.uploads["Teil.gcode"]
        self.assertEqual(up["size"], g.stat().st_size)
        self.assertEqual(up["fields"], {"root": "gcodes", "print": "true"})
        self.assertEqual(seen[-1], (g.stat().st_size, g.stat().st_size))
        self.assertGreater(len(seen), 1)
        self.assertEqual(started, [1])
        self.assertEqual(self.fake.state, "printing")
        files = await self.d.files()
        self.assertEqual(files[0]["path"], "Teil.gcode")

    async def test_camera_wakes_over_websocket(self):
        async def first():
            async with contextlib.aclosing(self.d.camera_frames()) as frames:
                async for f in frames:
                    return f
        frame = await asyncio.wait_for(first(), 10)
        self.assertEqual(frame[:2], b"\xff\xd8")
        self.assertGreaterEqual(self.fake.wake_calls, 1)

    async def test_error_message(self):
        with self.assertRaises(PrinterError) as e:
            await self.d.start_file("fehlt.gcode")
        self.assertEqual(str(e.exception), "Drucker meldet Fehler 404: File fehlt.gcode does not exist")


class FakeKobraS1Test(unittest.IsolatedAsyncioTestCase):
    """Kobra S1 with Rinkhals (GoKlipper) on kind moonraker: no U1 parts read from GoKlipper's empty objects."""

    async def asyncSetUp(self):
        self.dir = support.TMP / f"fake-s1-{support.free_port()}"
        self.dir.mkdir(parents=True)
        self.fake = FakeMoonraker(self.dir, flavor="s1")
        port = await self.fake.serve()
        self.d = MoonrakerDriver(PrinterConnection(id=new_id(), name="S1", host=f"127.0.0.1:{port}", model="kobraS1",
                                                   kind="moonraker"))

    async def asyncTearDown(self):
        await close_http()
        await self.fake.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def test_status_has_one_head_and_no_u1_parts(self):
        s = await self.d.status()
        j = s.to_json()
        self.assertEqual(len(j["tools"]), 1, "empty extruder1-3 are no heads")
        self.assertEqual(j["activeTool"], 0)
        for key in ("ace", "purifier", "filamentBox", "defect", "replenish"):
            self.assertIsNone(j[key], key)
        self.assertEqual(j["filaments"], [])
        self.assertEqual(j["klippyState"], "ready")
        self.assertIs(j["lightOn"], True, "the chamber_light power device")
        caps = self.d.capabilities(s)
        self.assertTrue(caps["light"])
        self.assertEqual(caps["filament"], {"extrude": True, "aceLoad": False, "aceDry": False})
        self.assertFalse(caps["autoCalibrate"])
        self.assertEqual(caps["calibrationSteps"], [], "the steps are U1 macros")

    async def test_light_is_the_chamber_light_power_device(self):
        await self.d.status()
        await self.d.set_light(False)
        self.assertEqual(self.fake.light, "off")
        self.assertIs((await self.d.status()).lightOn, False)
        await self.d.set_light(True)
        self.assertEqual(self.fake.calls[-1], "light:on")
        self.assertFalse(any("SET_LED" in x for x in self.fake.scripts), "no U1 LED")
        self.fake.light = "off"                # set at the touch screen: not polled, the last set state stays
        self.assertIs((await self.d.status()).lightOn, True)

    async def test_finished_print_booked_as_cancelled_is_completed(self):
        self.fake.history = [{"filename": "Platte.gcode", "status": "cancelled", "start_time": 1.0, "end_time": 2.0},
                             {"filename": "Turm.gcode", "status": "cancelled", "start_time": 0.5, "end_time": 0.8}]
        self.fake.state, self.fake.filename = "complete", "Platte.gcode"
        await self.d.status()
        jobs = await self.d.history()
        self.assertEqual([j["status"] for j in jobs], ["completed", "cancelled"], "only the newest follows print_stats")
        self.fake.state = "cancelled"
        await self.d.status()
        self.assertEqual((await self.d.history())[0]["status"], "cancelled")

    async def test_relative_snapshot_url_goes_to_the_web_port(self):
        from makerslice_web.drivers import moonraker
        self.assertEqual(await self.d._camera_url(), ("http://127.0.0.1/webcam/?action=snapshot", False))
        self.d._snapshot_url = None
        with unittest.mock.patch.object(moonraker, "WEB_PORT", self.fake.web_port):
            async def first():
                async with contextlib.aclosing(self.d.camera_frames()) as frames:
                    async for f in frames:
                        return f
            frame = await asyncio.wait_for(first(), 10)
        self.assertEqual(frame[:2], b"\xff\xd8")
        self.assertGreaterEqual(self.fake.snapshots, 1)
        self.assertEqual(self.fake.wake_calls, 0, "no U1 wake-up, no monitor.jpg")

    async def test_grams_from_the_total_weight(self):
        g = support.write_gcode(self.dir / "src" / "Teil.gcode", "Anycubic Kobra S1", layers=50)
        await self.d.upload(g, "Teil.gcode", False, noop, noop)
        self.assertEqual(await self.d.file_grams("Teil.gcode"), [29.67])
        self.assertEqual(await self.d.file_types("Teil.gcode"), ["PETG"])
        self.assertEqual(await self.d.file_estimate("Teil.gcode"), 1980.0)
        self.fake.uploads["Teil.gcode"]["meta"] = {"filament_weight": [12.5, 0.0, 3.25], "filament_weight_total": 15.75}
        self.assertEqual(await self.d.file_grams("Teil.gcode"), [12.5, 0.0, 3.25], "per extruder wins (U1)")
        self.fake.uploads["Teil.gcode"]["meta"] = {}
        self.assertIsNone(await self.d.file_grams("Teil.gcode"))


class BambuSimTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.p1s = support.start_sim("p1s")
        cls.a1 = support.start_sim("a1")
        bambu.TEST_PORTS[P["p1s"]["mqtt"]] = {"ftps": P["p1s"]["ftps"], "camera": P["p1s"]["camera"]}
        bambu.TEST_PORTS[P["a1"]["mqtt"]] = {"ftps": P["a1"]["ftps"]}

    @classmethod
    def tearDownClass(cls):
        support.stop_sim(cls.p1s)
        support.stop_sim(cls.a1)
        bambu.TEST_PORTS.clear()

    def driver(self, model: str, serial: str, port: int, code: str = "12345678") -> BambuDriver:
        return BambuDriver(PrinterConnection(id=new_id(), name=model, host=f"127.0.0.1:{port}", model=model,
                                             kind="bambuLAN", apiKey=code, serial=serial))

    async def asyncSetUp(self):
        self.dir = support.TMP / f"bambu-{support.free_port()}"
        self.dir.mkdir(parents=True)

    async def asyncTearDown(self):
        await close_http()
        shutil.rmtree(self.dir, ignore_errors=True)

    def package(self, model_name: str, target: str) -> tuple:
        g = support.write_gcode(self.dir / "t.gcode", model_name)
        pkg = self.dir / "Teil.gcode.3mf"
        threemf.make_bambu_package(g, pkg, "Teil", target)
        return pkg

    async def test_p1s_status_upload_and_control(self):
        d = self.driver("bambuP1S", "01P00A000000001", P["p1s"]["mqtt"])
        try:
            s = await d.status()
            j = s.to_json()
            self.assertEqual(j["state"], "standby")
            self.assertEqual([f["present"] for f in j["filaments"]], [True, True, False, True])
            self.assertTrue(d.capabilities(s)["light"])
            self.assertEqual(d.capabilities(s)["camera"], "snapshot")
            self.assertEqual(j["chamber"]["temperature"], 31.0)
            await wait_for(lambda: self._fw(d))

            pkg = self.package("Bambu Lab P1S", "bambuP1S")
            seen, started = [], []
            await d.upload(pkg, "Teil.gcode.3mf", True, lambda a, b: seen.append(a), lambda: started.append(1))
            sim = sim_state(P["p1s"]["http"])
            self.assertTrue(sim["uploads"]["Teil.gcode.3mf"]["valid"], sim["uploads"])
            self.assertEqual(sim["state"], "RUNNING")
            self.assertEqual(seen[-1], pkg.stat().st_size)
            self.assertEqual(started, [1])
            await wait_for(lambda: self._state(d, "printing"))

            await d.pause()
            await wait_for(lambda: self._state(d, "paused"))
            await d.resume()
            await d.set_speed_mode(3)
            await d.set_bed_temperature(55)
            await d.set_light(False)
            self.assertFalse((await d.status()).lightOn)
            await d.cancel()
            await wait_for(lambda: self._state(d, "cancelled"))
            received = sim_state(P["p1s"]["http"])["received"]
            cmds = [m["print"]["command"] for m in received if "print" in m]
            for c in ("project_file", "pause", "resume", "print_speed", "gcode_line", "stop"):
                self.assertIn(c, cmds)
            pf = next(m["print"] for m in received if m.get("print", {}).get("command") == "project_file")
            self.assertEqual((pf["url"], pf["use_ams"], pf["ams_mapping"]), ("file:///sdcard/Teil.gcode.3mf", True, [0, 1]))
        finally:
            await d.close()

    async def test_p1s_camera(self):
        d = self.driver("bambuP1S", "01P00A000000001", P["p1s"]["mqtt"])

        async def first():
            async with contextlib.aclosing(d.camera_frames()) as frames:
                async for f in frames:
                    return f
        frame = await asyncio.wait_for(first(), 10)
        self.assertEqual(frame[:2], b"\xff\xd8")

    async def test_wrong_access_code(self):
        d = self.driver("bambuP1S", "01P00A000000001", P["p1s"]["mqtt"], code="87654321")
        with self.assertRaises(PrinterError) as e:
            await d.status()
        self.assertEqual(str(e.exception), "Zugangscode falsch.")
        await d.close()

    async def test_a1_has_no_light_and_checks_model(self):
        d = self.driver("bambuA1", "03900A000000001", P["a1"]["mqtt"])
        try:
            s = await d.status()
            self.assertFalse(d.capabilities(s)["light"])
            self.assertIsNone(s.chamber)
            # A P1S package is refused by the printer itself (the web pipeline never sends it).
            with self.assertRaises(PrinterError) as e:
                await d.upload(self.package("Bambu Lab P1S", "bambuP1S"), "Falsch.gcode.3mf", True, noop, noop)
            self.assertIn("C12", str(e.exception))
            await d.upload(self.package("Bambu Lab A1", "bambuA1"), "Teil.gcode.3mf", False, noop, noop)
            self.assertTrue(sim_state(P["a1"]["http"])["uploads"]["Teil.gcode.3mf"]["valid"])
        finally:
            await d.close()

    @staticmethod
    async def _state(d, state):
        return (await d.status()).state == state

    @staticmethod
    async def _fw(d):
        return (await d.status()).firmware == "01.08.02.00"


class KobraSimTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        if any(support.port_in_use(p) for p in (18910, 9883, 18088)):
            raise unittest.SkipTest("Kobra-Simulator-Ports 18910/9883/18088 belegt – Kobra-Test übersprungen")
        cls.sim = support.start_sim("kobra", "--speed", "1", "--duration", "120")

    @classmethod
    def tearDownClass(cls):
        support.stop_sim(cls.sim)

    async def asyncSetUp(self):
        self.dir = support.TMP / f"kobra-{support.free_port()}"
        self.dir.mkdir(parents=True)
        self.d = AnycubicDriver(PrinterConnection(id=new_id(), name="Kobra", host="127.0.0.1", model="kobraS1",
                                                  kind="anycubicLAN"))

    async def asyncTearDown(self):
        await self.d.close()
        await close_http()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def test_handshake_status_upload_and_control(self):
        s = await self.d.status()
        j = s.to_json()
        self.assertEqual((j["state"], j["firmware"], j["isIdle"]), ("standby", "2.5.8.3-sim", True))
        await wait_for(self._box)
        self.assertEqual(self.d.capabilities(s)["camera"], "flv")
        await self.d.set_light(False)
        self.assertFalse(sim_state(18910)["light"])

        g = support.write_gcode(self.dir / "Kobra Teil.gcode", "Anycubic Kobra S1", start="G9111 bedTemp=60 extruderTemp=215")
        started = []
        await self.d.upload(g, "Kobra Teil.gcode", True, noop, lambda: started.append(1))
        self.assertEqual(started, [1])
        st = sim_state(18910)
        self.assertIn("Kobra Teil.gcode", st["files"])
        self.assertEqual(st["state"], "printing")
        await self.d.set_tool_temperature(0, 220)
        await self.d.set_speed_mode(3)
        await self.d.pause()
        await wait_for(lambda: self._state("paused"))
        await self.d.resume()
        await wait_for(lambda: self._state("printing"))

        async def first():
            async with contextlib.aclosing(self.d.flv_stream()) as stream:
                async for chunk in stream:
                    return chunk
        chunk = await asyncio.wait_for(first(), 20)
        self.assertTrue(chunk.startswith(b"FLV"))
        await self.d.cancel()
        self.assertEqual(sim_state(18910)["state"], "free")

    async def _box(self):
        s = await self.d.status()
        return [f.present for f in s.filaments] == [True, True, True, False]

    async def _state(self, state):
        return (await self.d.status()).state == state


if __name__ == "__main__":
    unittest.main()
