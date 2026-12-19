"""Pure logic: status parsers, phase/recovery, model check, file names, 3MF, Bambu package, printer input, store."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import unittest
from unittest import mock
import zipfile

import support

from makerslice_web import constants, filecheck, memguard, threemf
from makerslice_web.errors import ApiError
from makerslice_web.models import PrinterConnection, address_problem, explicit_port, host_only, parse_input
from makerslice_web.status import PrinterStatus, bambu_error_text, hex_color
from makerslice_web.store import PrinterStore

# The `ace` object as the U1 simulator (multiACE v1.27b on software 2.1.0) reports it.
ACE = {
    "mode": "multi", "status": "ready", "swap_in_progress": False,
    "head_source": {"0": {"ace_index": 0, "slot": 1, "type": "PETG", "subtype": "", "color": "A9754F", "brand": ""},
                    "1": None, "2": None, "3": None},
    "aces": [{"idx": 0, "connected": True, "protocol": "v2", "model": "ACE 2 Pro", "temp": 51, "humidity": 22,
              "humidity_effective": 22.0, "dryer_status": {"status": "drying", "target_temp": 55, "remain_time": 3600},
              "gate_status": [0, 1, 1, 1],
              "slots": [{"index": 0, "status": "unknown", "material": "", "color": [0, 0, 0]},
                        {"index": 1, "status": "ready", "material": "PETG", "color": [169, 117, 79]}]}],
}


class StatusTest(unittest.TestCase):
    def test_moonraker_with_multiace_and_purifier(self):
        s = PrinterStatus().apply_moonraker({
            "print_stats": {"state": "printing", "filename": "Halter.gcode", "message": "", "print_duration": 3712.0,
                            "info": {"current_layer": 12, "total_layer": 200}},
            "display_status": {"progress": 0.42}, "heater_bed": {"temperature": 59.8, "target": 60},
            "extruder": {"temperature": 214.6, "target": 215}, "extruder1": {"temperature": 24, "target": 0},
            "toolhead": {"extruder": "extruder1"}, "gcode_move": {"speed_factor": 0.5},
            "purifier": {"power_detected": True, "mode": 3, "exhaust_fan": {"speed": 0}, "inner_fan": {"speed": 0.6},
                         "inner_fan_work_time": 404640},
            "led cavity_led": {"color_data": [[0, 0, 0, 1]]},
            "ace": ACE,
        })
        j = s.to_json()
        self.assertEqual((j["state"], j["stateText"], j["isActive"]), ("printing", "Druckt", True))
        self.assertEqual(j["activeTool"], 1)
        self.assertEqual(j["speedPercent"], 50.0)
        self.assertEqual(j["remainingSeconds"], round(3712 / 0.42 - 3712))
        self.assertTrue(j["lightOn"])
        self.assertEqual(j["purifier"], {"mode": "Umluft (Filter)", "exhaustPercent": 0.0, "innerPercent": 60.0,
                                         "filterHours": 112.4})
        ace = j["ace"]
        self.assertTrue(ace["isMultiMode"])
        unit = ace["units"][0]
        self.assertEqual((unit["model"], unit["kind"], unit["drying"], unit["dryingRemainingMinutes"]),
                         ("ACE 2 Pro", "v2", True, 60.0))
        self.assertEqual(unit["slots"][0], {"index": 0, "present": False, "material": None, "color": None})
        self.assertEqual(unit["slots"][1]["color"], "#A9754F")
        self.assertEqual(ace["headSlots"][0], {"index": 1, "present": True, "material": "PETG", "color": "#A9754F"})
        self.assertIsNone(ace["headSlots"][1])
        self.assertEqual(j["filaments"][0]["displayName"], "PETG")
        self.assertEqual(j["filamentBox"]["humidity"], 22.0)
        self.assertEqual(j["phase"], {"step": "printing", "stepIndex": 2, "title": "Druckt Schicht 12 von 200",
                                      "detail": "42 %"})
        self.assertIsNone(j["recovery"])

    def test_moonraker_empty_objects_are_absent(self):
        # GoKlipper (Kobra S1 with Rinkhals) answers objects it does not have with {}
        s = PrinterStatus().apply_moonraker({
            "print_stats": {"state": "standby"}, "extruder": {"temperature": 26.1, "target": 0},
            "extruder1": {}, "extruder2": {}, "extruder3": {}, "toolhead": {"extruder": "extruder"},
            "ace": {}, "purifier": {}, "led cavity_led": {}, "print_task_config": {}, "defect_detection": {},
            "exclude_object": {}, "webhooks": {}})
        j = s.to_json()
        self.assertEqual(len(j["tools"]), 1)
        for key in ("ace", "purifier", "filamentBox", "defect", "lightOn", "replenish", "klippyState"):
            self.assertIsNone(j[key], key)
        self.assertEqual((j["filaments"], j["objects"]), ([], []))
        # the U1's LED off is still a light (all channels 0), not "no light"
        off = PrinterStatus().apply_moonraker({"led cavity_led": {"color_data": [[0, 0, 0, 0]]}})
        self.assertIs(off.lightOn, False)

    def test_anycubic(self):
        s = PrinterStatus()
        s.apply_anycubic("info", {"state": "busy", "version": "2.5.8", "print_speed_mode": 2,
                                  "temp": {"curr_nozzle_temp": 210, "target_nozzle_temp": 215, "curr_hotbed_temp": 60,
                                           "target_hotbed_temp": 60},
                                  "project": {"taskid": 123, "filename": "a.gcode", "progress": 30, "curr_layer": 3,
                                              "total_layers": 10, "remain_time": 20, "print_time": 5, "state": "printing",
                                              "pause": 0}})
        s.apply_anycubic("multiColorBox", {"multi_color_box": [{"temp": 31, "humidity": 46, "loaded_slot": 1,
                                                                 "slots": [{"index": 0, "type": "PLA", "sku": "HPLW",
                                                                            "color": [245, 245, 240]},
                                                                           {"index": 1, "type": "", "color": [0, 0, 0]}]}]})
        s.apply_anycubic("light", {"lights": [{"type": 2, "status": 1}]})
        j = s.to_json()
        self.assertEqual((j["state"], j["progress"], j["remainingSeconds"], j["speedMode"]), ("printing", 0.3, 1200, 2))
        self.assertEqual(s.taskId, "123")
        self.assertEqual(j["filaments"][0]["displayName"], "Anycubic PLA")
        self.assertEqual(j["filaments"][0]["color"], "#F5F5F0")
        self.assertFalse(j["filaments"][1]["present"])
        self.assertEqual(j["filamentBox"]["activeSlot"], 1)
        self.assertTrue(j["lightOn"])
        s.apply_anycubic("info", {"state": "free", "last_project": {"state": "finished", "filename": "a.gcode"}})
        self.assertEqual((s.state, s.isIdle), ("complete", True))
        self.assertIsNone(s.to_json()["recovery"])

    def test_bambu(self):
        s = PrinterStatus().apply_bambu({
            "gcode_state": "PAUSE", "mc_percent": 50, "mc_remaining_time": 30, "layer_num": 5, "total_layer_num": 10,
            "nozzle_temper": 219.7, "nozzle_target_temper": 220, "bed_temper": 59, "bed_target_temper": 60,
            "cooling_fan_speed": "15", "spd_lvl": 2, "print_error": 0, "fun": "3EC1AFFF9CFF",
            "lights_report": [{"node": "chamber_light", "mode": "off"}],
            "ams": {"ams": [{"humidity": "4", "humidity_raw": "31",
                             "tray": [{"tray_type": "PLA", "tray_color": "F5F5F0FF", "tray_uuid": "A1" * 16,
                                       "tray_sub_brands": "PLA Basic"}, {"tray_type": "", "tray_uuid": "0" * 32}]}],
                    "tray_now": "255"}})
        j = s.to_json()
        self.assertEqual((j["state"], j["fanPercent"], j["lightOn"], j["needsAuthorization"]), ("paused", 100.0, False, True))
        self.assertEqual(j["filaments"][0]["displayName"], "Bambu Lab PLA PLA Basic")
        self.assertEqual(j["filamentBox"]["humidity"], 31.0)
        self.assertIsNone(j["filamentBox"]["activeSlot"])
        self.assertEqual(j["recovery"]["verdict"], "resume")
        s.apply_bambu({"gcode_state": "FAILED", "print_error": 50348044})
        self.assertEqual((s.state, s.stateMessage), ("cancelled", "Druck wurde abgebrochen."))
        self.assertEqual(bambu_error_text(0x03004012), "Bewegungsfehler 0300-4012: Achsen, Riemen und Druckkopf prüfen.")

    def test_phase_heating_and_recovery_heater(self):
        s = PrinterStatus(state="printing")
        s.apply_moonraker({"heater_bed": {"temperature": 30, "target": 60}, "extruder": {"temperature": 25, "target": 215}})
        self.assertEqual(s.to_json()["phase"]["detail"], "Bett 30/60 °C · Düse 25/215 °C")
        s = PrinterStatus(state="paused", progress=0.5, stateMessage="Heater extruder not heating at expected rate")
        r = s.to_json()["recovery"]
        self.assertEqual((r["verdict"], r["title"]), ("discard", "Abbrechen und Heizung prüfen"))

    def test_hex_color(self):
        self.assertEqual(hex_color("ff6a13ff"), "#FF6A13")
        self.assertEqual(hex_color([1, 2, 300]), "#0102FF")
        self.assertIsNone(hex_color("zz"))


class FileCheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = support.TMP / "units"
        self.dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_matches(self):
        m = filecheck.matches
        self.assertTrue(m("Snapmaker U1", "snapmakerU1"))
        self.assertFalse(m("Snapmaker U1X", "snapmakerU1"))
        self.assertTrue(m("Bambu Lab A1", "bambuA1"))
        self.assertFalse(m("Bambu Lab A1 mini", "bambuA1"))
        self.assertTrue(m("Bambu Lab P1S", "bambuP1S"))
        self.assertTrue(m("Anycubic Kobra S1", "kobraS1"))

    def test_info_reads_tail_of_large_file(self):
        path = support.write_gcode(self.dir / "big.gcode", "Bambu Lab A1", layers=400)
        self.assertGreater(path.stat().st_size, filecheck.HEAD_BYTES)
        info = filecheck.gcode_info(path)
        self.assertEqual(info.printer_model, "Bambu Lab A1")
        self.assertEqual(info.seconds, 4805)
        self.assertEqual(info.types, ["PLA", "PETG"])
        with self.assertRaises(ApiError) as e:
            filecheck.check_model(info.printer_model, "snapmakerU1")
        self.assertEqual(e.exception.code, "wrong_printer_model")
        self.assertEqual(e.exception.message, "Die Datei wurde für „Bambu Lab A1“ gesliced, nicht für den Snapmaker U1. "
                                              "Bitte für diesen Drucker neu slicen – sonst stimmen Startablauf und "
                                              "Bauraum nicht.")
        filecheck.check_model("", "snapmakerU1")  # empty: not checked

    def test_model_id(self):
        self.assertIn("„Bambu Lab A1“", filecheck.model_id_problem("N2S", "bambuP1S"))
        self.assertIn("„Modell-ID N1“", filecheck.model_id_problem("N1", "bambuP1S"))
        self.assertIsNone(filecheck.model_id_problem("C12", "bambuP1S"))
        self.assertIsNone(filecheck.model_id_problem("N2S", "snapmakerU1"))

    def test_printer_file_name(self):
        f = filecheck.printer_file_name
        self.assertEqual(f("Halter.3mf", 2, False), "Halter_plate2.gcode")
        self.assertEqual(f("Mein Teil (v2)!.gcode", None, True), "Mein Teil (v2)_.gcode.3mf")
        self.assertEqual(f("../../etc/passwd.gcode", None, False), "passwd.gcode")
        self.assertEqual(len(f("x" * 200 + ".gcode", None, False)), 86)
        self.assertEqual(filecheck.fmt_mb(536870912), "512 MB")
        self.assertEqual(filecheck.fmt_mb(12_900_000), "12,3 MB")

    def test_3mf_plates_extract_and_png(self):
        p = support.write_3mf(self.dir / "proj.3mf", {1: "Snapmaker U1", 2: "Snapmaker U1", 3: None},
                              printer_model="Snapmaker U1")
        plates = threemf.read_plates(p)
        self.assertEqual([(x["index"], x["hasGcode"], x["seconds"]) for x in plates],
                         [(1, True, 1000), (2, True, 2000), (3, False, None)])
        self.assertEqual(plates[0]["printerModel"], "Snapmaker U1")
        out = self.dir / "plate2.gcode"
        n = threemf.extract_plate(p, 2, out, 10 * 1024 * 1024)
        self.assertEqual(out.read_text(), support.gcode_text("Snapmaker U1", layers=12))
        self.assertEqual(n, out.stat().st_size)
        with self.assertRaises(threemf.ThreeMFError):
            threemf.extract_plate(p, 2, out, 100)
        self.assertTrue(threemf.plate_png(p, 1).startswith(b"\x89PNG"))

    def test_bambu_package(self):
        g = support.write_gcode(self.dir / "a.gcode", "Bambu Lab P1S")
        md5, filaments = threemf.make_bambu_package(g, self.dir / "a.gcode.3mf", "Teil", "bambuA1")
        self.assertEqual(md5, hashlib.md5(g.read_bytes()).hexdigest().upper())
        self.assertEqual(filaments, 2)
        with zipfile.ZipFile(self.dir / "a.gcode.3mf") as z:
            self.assertEqual(z.read("Metadata/plate_1.gcode"), g.read_bytes())
            self.assertEqual(z.read("Metadata/plate_1.gcode.md5").decode(), md5)
            cfg = z.read("Metadata/slice_info.config").decode()
            self.assertIn('key="printer_model_id" value="C12"', cfg)  # from the G-code header
            self.assertIn('<filament id="2" tray_info_idx="" type="PETG" color="#000000"', cfg)
            self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist()))
        g2 = support.write_gcode(self.dir / "b.gcode", None)
        threemf.make_bambu_package(g2, self.dir / "b.gcode.3mf", "Teil", "bambuA1")
        with zipfile.ZipFile(self.dir / "b.gcode.3mf") as z:
            self.assertIn('value="N2S"', z.read("Metadata/slice_info.config").decode())  # from the target


class ModelsTest(unittest.TestCase):
    def test_host_parsing(self):
        self.assertEqual(host_only("192.168.68.57:7125"), "192.168.68.57")
        self.assertEqual(explicit_port("192.168.68.57:7125"), 7125)
        self.assertEqual(host_only("[fd7a::1]:80"), "[fd7a::1]")
        self.assertIsNone(explicit_port("u1.local"))

    def test_address_rules(self):
        import ipaddress as ip
        own = {"192.168.68.76", "100.72.25.3"}
        self.assertIsNone(address_problem(ip.ip_address("192.168.68.57"), own, False))
        self.assertIsNone(address_problem(ip.ip_address("100.101.1.2"), own, False))
        for bad in ("127.0.0.1", "192.168.68.76", "100.72.25.3", "169.254.1.1", "224.0.0.1", "0.0.0.0", "8.8.8.8", "fe80::1"):
            self.assertIsNotNone(address_problem(ip.ip_address(bad), own, False), bad)
        self.assertIsNone(address_problem(ip.ip_address("127.0.0.1"), own, True))

    def test_parse_input(self):
        p = parse_input({"name": "", "host": "192.168.68.57", "model": "snapmakerU1", "kind": "moonraker", "apiKey": "abc"})
        self.assertEqual((p.name, p.kind, p.apiKey), ("Snapmaker U1", "moonraker", "abc"))
        self.assertTrue(p.to_api()["hasSecret"])
        self.assertNotIn("abc", json.dumps(p.to_api()))
        kept = parse_input({"name": "U1", "host": "192.168.68.57", "model": "snapmakerU1"}, p)
        self.assertEqual(kept.apiKey, "abc")
        cleared = parse_input({"name": "U1", "host": "192.168.68.57", "model": "snapmakerU1", "apiKey": None}, p)
        self.assertIsNone(cleared.apiKey)
        for body, field in [({"host": "x", "model": "snapmakerU1", "kind": "bambuLAN"}, "kind"),
                            ({"host": "1.2.3.4", "model": "bambuP1S"}, "serial"),
                            ({"host": "1.2.3.4", "model": "bambuP1S", "serial": "01p00a000000001"}, "apiKey"),
                            ({"host": "", "model": "snapmakerU1"}, "host"),
                            ({"host": "1.2.3.4", "model": "nope"}, "model"),
                            ({"host": "1.2.3.4", "name": "x" * 61}, "name")]:
            with self.assertRaises(ApiError) as e:
                parse_input(body)
            self.assertEqual((e.exception.code, e.exception.field), ("invalid", field), body)
        b = parse_input({"host": "1.2.3.4", "model": "bambuP1S", "serial": "01p00a000000001", "apiKey": "12345678"})
        self.assertEqual(b.serial, "01P00A000000001")


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = support.TMP / "store"
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_seed_backups_and_modes(self):
        s = PrinterStore(self.dir, "snapmakerU1:moonraker:192.168.68.57")
        self.assertEqual([(p.name, p.host, p.model) for p in s.printers], [("Snapmaker U1", "192.168.68.57", "snapmakerU1")])
        self.assertEqual(stat.S_IMODE(os.stat(s.path).st_mode), 0o600)
        for i in range(12):
            s.update(s.printers[0].copy(name=f"U1 {i}", apiKey="geheim"))
        backups = sorted((self.dir / "backups").glob("printers-*.json"))
        self.assertEqual(len(backups), constants.BACKUPS_KEPT)
        self.assertTrue(all(stat.S_IMODE(os.stat(b).st_mode) == 0o600 for b in backups))
        self.assertEqual(len(list((self.dir / "backups" / "daily").glob("printers-*.json"))), 1)
        again = PrinterStore(self.dir, "kobraS1:anycubicLAN:1.2.3.4")  # seed only on the very first start
        self.assertEqual(again.printers[0].name, "U1 11")
        self.assertEqual(again.printers[0].apiKey, "geheim")
        raw = json.loads(s.path.read_text())
        self.assertEqual(set(raw[0]), {"id", "name", "host", "apiKey", "model", "kind"})  # same JSON as the app

    def test_app_json_with_remote_host_kept(self):
        (self.dir / "printers.json").write_text(json.dumps([{"id": "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", "name": "U1",
                                                              "host": "192.168.68.57", "model": "snapmakerU1",
                                                              "kind": "moonraker", "remoteHost": "100.1.2.3"}]))
        s = PrinterStore(self.dir, None)
        s.update(s.printers[0].copy(name="U1 neu"))
        self.assertEqual(json.loads(s.path.read_text())[0]["remoteHost"], "100.1.2.3")

    def test_unreadable_file_is_kept(self):
        (self.dir / "printers.json").write_text("{kaputt")
        s = PrinterStore(self.dir, "snapmakerU1:moonraker:192.168.68.57")
        self.assertEqual(s.printers, [])
        s.add(PrinterConnection(id="6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", name="U1", host="1.2.3.4"))
        self.assertEqual(len(list(self.dir.glob("printers.unreadable-*.json"))), 1)


class MemGuardTest(unittest.TestCase):
    """MemoryMax= is ignored on netzpi: the service ends itself above the RSS limit (systemd restarts it)."""

    def run_watch(self, rss_mb: int) -> list[int]:
        exits: list[int] = []

        def fake_exit(code: int) -> None:
            exits.append(code)
            raise asyncio.CancelledError  # stands in for the process ending

        async def go() -> None:
            with mock.patch.object(memguard, "rss_bytes", return_value=rss_mb * 1024 * 1024), \
                    mock.patch.object(memguard.os, "_exit", side_effect=fake_exit):
                try:
                    await asyncio.wait_for(memguard.watch(150, interval=0.01), 0.2)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass
        asyncio.run(go())
        return exits

    def test_exits_above_limit(self):
        self.assertEqual(self.run_watch(151), [memguard.EXIT_CODE])

    def test_keeps_running_below_limit(self):
        self.assertEqual(self.run_watch(120), [])

    def test_reads_proc_statm_on_linux(self):
        statm = mock.mock_open(read_data=b"5000 2560 300 1 0 900 0\n")
        with mock.patch("builtins.open", statm):
            self.assertEqual(memguard.rss_bytes(), 2560 * memguard._PAGE)


class ConsoleFilterTest(unittest.TestCase):
    def test_temperature_reports_left_out(self):
        from makerslice_web.drivers.moonraker import TEMPERATURE_REPORT as report
        self.assertTrue(report.match("B:70.1 /70.0 C:37.2 /0.0 T0:23.2 /0.0 T3:250.8 /250.0"))
        self.assertTrue(report.match("ok B:20.0 /0.0 T0:21.0 /0.0"))
        for real in ("Klipper state: Ready", "Filament runout T1", "Must home axis first: 0.000 0.000 0.200"):
            self.assertIsNone(report.match(real))


class ReadBodyTest(unittest.IsolatedAsyncioTestCase):
    """A picture that arrives in several pieces must come out whole (a single StreamReader.read(n) returned only the
    first piece – the real U1 then showed a grey, cut-off camera picture)."""

    async def test_whole_body_from_pieces_and_limit(self):
        from aiohttp import web

        from makerslice_web.drivers.base import close_http, http, read_body
        from makerslice_web.drivers.moonraker import complete_jpeg
        jpeg = b"\xff\xd8" + os.urandom(300_000) + b"\xff\xd9"

        async def slow(request):
            resp = web.StreamResponse()
            await resp.prepare(request)
            try:
                for i in range(0, len(jpeg), 7000):
                    await resp.write(jpeg[i:i + 7000])
                    await asyncio.sleep(0.002)
            except ConnectionError:  # the limit test hangs up early
                pass
            return resp
        app = web.Application()
        app.router.add_get("/m.jpg", slow)
        runner = web.AppRunner(app)
        await runner.setup()
        port = support.free_port()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        try:
            async with http().get(f"http://127.0.0.1:{port}/m.jpg") as r:
                data = await read_body(r.content, 2 * 1024 * 1024)
            self.assertEqual(data, jpeg)
            self.assertTrue(complete_jpeg(data))
            self.assertFalse(complete_jpeg(jpeg[:1161]))
            async with http().get(f"http://127.0.0.1:{port}/m.jpg") as r:
                self.assertEqual(len(await read_body(r.content, 100_000)), 100_001)
        finally:
            await close_http()
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()


class WarpBrimTests(__import__("unittest").TestCase):
    """ASA/ABS/PC/PA without a chosen brim get OrcaSlicer's auto brim in cloud jobs (2026-12 ASA towers peeled off)."""

    def test_auto_brim_only_for_warping_materials(self):
        import json
        from makerslice_web.cloud import orcajob as o
        s = dict(printerModel="snapmakerU1", quality="standard", infillPattern="grid", wallLoops=2,
                 infillDensity=15, support="off", brim=False, plateType="Textured PEI Plate")
        job = lambda t: json.loads(o.manifest(s, name="t", model="m.3mf", plate=1, arrange=True,
                                               filaments=[{"type": t, "color": "#ffffff"}]))["process"]
        self.assertEqual(job("ASA")["brim_type"], "auto_brim")
        self.assertNotIn("brim_width", job("ASA"))
        self.assertEqual(job("PETG")["brim_type"], "no_brim")
        self.assertEqual(job("PCTG")["brim_type"], "no_brim")
        self.assertEqual(json.loads(o.manifest(dict(s, brim=True), name="t", model="m.3mf", plate=1, arrange=True,
                                               filaments=[{"type": "ASA", "color": "#fff"}]))["process"]["brim_type"],
                         "outer_only", "a chosen brim stays as chosen")


class GcodeThumbnailTests(unittest.TestCase):
    def test_largest_embedded_png_becomes_the_cover(self):
        import base64, struct, tempfile, zlib
        from pathlib import Path
        from makerslice_web.library.store import gcode_thumbnail

        def png(w):
            raw = b"".join(b"\x00" + b"\x80" * w for _ in range(w))
            ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
            return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, w, 8, 0, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")
        small, big = png(8), png(30)
        block = ""
        for w, data in ((8, small), (30, big)):
            b64 = base64.b64encode(data).decode()
            block += f"; thumbnail begin {w}x{w} {len(b64)}\n" + "".join(f"; {b64[i:i + 78]}\n" for i in range(0, len(b64), 78)) + "; thumbnail end\n"
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.gcode"
            f.write_text("; HEADER_BLOCK_START\n; HEADER_BLOCK_END\n; THUMBNAIL_BLOCK_START\n" + block + "; THUMBNAIL_BLOCK_END\nG28\n")
            self.assertEqual(gcode_thumbnail(f), big)
            f.write_text("G28\nG1 X1 Y1 E1\n")
            self.assertIsNone(gcode_thumbnail(f))


class PrintMarkTests(unittest.TestCase):
    def test_same_file_same_slice_is_printed_other_slice_is_an_older_version(self):
        from makerslice_web.library.printmarks import marks
        items = [
            {"id": "g1", "format": "gcode", "fileName": "Platte.gcode", "added": 1000, "estimate": {"seconds": 20931}},
            {"id": "g2", "format": "gcode", "fileName": "Neu.gcode", "added": 5000, "estimate": {"seconds": 3600}},
            {"id": "g3", "format": "gcode", "fileName": "Laeuft.gcode", "added": 100, "estimate": {"seconds": 900}},
            {"id": "g4", "format": "gcode", "fileName": "Ab.gcode", "added": 100, "estimate": None},
            {"id": "m1", "format": "3mf", "fileName": "Platte.3mf", "added": 900},
            {"id": "g5", "format": "gcode", "fileName": "Platte_b.gcode", "added": 950, "parentId": "m1", "estimate": {"seconds": 10}},
        ]
        jobs = [
            {"file": "Platte.gcode", "status": "completed", "start": 2000, "end": 3000, "estimate": 20931, "printer": "U1"},
            {"file": "Platte.gcode", "status": "completed", "start": 4000, "end": 4500, "estimate": 20931, "printer": "U1"},
            {"file": "Neu.gcode", "status": "completed", "start": 2000, "end": 2500, "estimate": 3000, "printer": "U1"},
            {"file": "Laeuft.gcode", "status": "in_progress", "start": 6000, "end": None, "estimate": 900, "printer": "U1"},
            {"file": "Ab.gcode", "status": "cancelled", "start": 300, "end": 400, "estimate": 50, "printer": "U1"},
            {"file": "sub/Platte_b.gcode", "status": "completed", "start": 1000, "end": 1100, "estimate": 10, "printer": "U1"},
        ]
        m = marks(items, jobs)
        self.assertEqual((m["g1"]["state"], m["g1"]["count"], m["g1"]["at"]), ("done", 2, 4500))
        self.assertEqual(m["g2"]["state"], "older")         # same name, another slice (estimate differs)
        self.assertEqual(m["g3"]["state"], "printing")
        self.assertEqual(m["g4"]["state"], "cancelled")     # no estimate: counts when started after it was added
        self.assertEqual((m["m1"]["state"], m["m1"]["at"]), ("child", 1100))


class HeadMapTests(unittest.TestCase):
    def test_u1_head_map_and_replenished(self):
        s = PrinterStatus()
        s.apply_moonraker({"print_task_config": {"extruder_map_table": [0, 1, 0, 3] + [0] * 28,
                                                 "extruders_replenished": [0, 1, 0, 3]}})
        self.assertEqual((s.headMap, s.replenished), ([0, 1, 0, 3], [0, 1, 0, 3]))
        self.assertNotIn("headMap", s.to_json())
        bad = PrinterStatus()
        bad.apply_moonraker({"print_task_config": {"extruder_map_table": [0, 9, 0, 3]}})
        self.assertIsNone(bad.headMap)


class PetgSmoothingTests(unittest.TestCase):
    def test_petg_ironing_on_smooth_plate_gets_the_tested_package(self):
        from makerslice_web.cloud import orcajob
        s = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1", "options": {"ironing_type": "top"}}
        process, per, applied, _ = orcajob.material_tips(s, [{"type": "PETG", "color": "#222222"}], [0])
        self.assertEqual(process["top_surface_speed"], "80")
        self.assertEqual(process["ironing_flow"], "10%")
        self.assertEqual(process["ironing_speed"], "20")
        self.assertEqual(process["initial_layer_speed"], "25")
        self.assertEqual(process["initial_layer_line_width"], "0.5")
        # 80 °C only for the first layer; afterwards the normal PETG bed keeps thin parts firm for ironing (16.12.)
        self.assertEqual(per[0]["hot_plate_temp_initial_layer"], "80")
        self.assertEqual(per[0]["hot_plate_temp"], "75")

    def test_petg_lift_and_wipe_and_sharp_letters_with_inlays(self):
        from makerslice_web.cloud import orcajob
        s = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1"}
        fil = [{"type": "PETG", "color": "#111111"}, {"type": "PLA", "color": "#F8F81C"}]
        process, per, _, _ = orcajob.material_tips(s, fil, [0, 1], touching=[0, 1])
        self.assertEqual((per[0]["filament_z_hop"], per[0]["filament_z_hop_types"]), ("0.25", "Slope Lift"))
        self.assertEqual((per[0]["filament_retract_before_wipe"], per[0]["filament_wipe_distance"]), ("70%", "1"))
        self.assertNotIn("filament_z_hop", per[1], "PLA keeps the printer's 0.4 mm lift")
        self.assertEqual(process["elefant_foot_compensation"], "0.05")
        process, _, _, _ = orcajob.material_tips(s, fil, [0, 1], touching=[0])
        self.assertNotIn("elefant_foot_compensation", process, "one material on the bed: the profile's value")
        _, per, _, _ = orcajob.material_tips({**s, "printerModel": "kobraS1"}, fil[:1], [0])
        self.assertNotIn("filament_z_hop", per[0], "only on the U1")

    def test_ironing_direction_and_fan_only_where_a_test_showed_them(self):
        from unittest import mock
        from makerslice_web.cloud import orcajob
        s = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1", "options": {"ironing_type": "top"}}
        fil = [{"type": "PETG", "color": "#111111"}, {"type": "PLA", "color": "#ffffff"}]
        process, per, _, _ = orcajob.material_tips(s, fil, [0, 1])
        self.assertNotIn("ironing_angle", process)
        self.assertNotIn("ironing_fan_speed", per[0])
        with mock.patch.dict(orcajob.IRONING_MORE, {"PETG": {"angle": 90, "fan": 100}}):
            process, per, _, _ = orcajob.material_tips(s, fil, [0, 1])
            self.assertEqual((process["ironing_angle"], process["ironing_angle_fixed"]), ("90", "0"))
            self.assertEqual(per[0]["ironing_fan_speed"], "100")
            self.assertNotIn("ironing_fan_speed", per[1], "PLA keeps its own fan")
            process, per, _, _ = orcajob.material_tips(s, [fil[1]], [0])
            self.assertNotIn("ironing_angle", process, "a plate without PETG irons as before")

    def test_without_ironing_only_the_bed_side_package(self):
        from makerslice_web.cloud import orcajob
        s = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1"}
        process, per, _, _ = orcajob.material_tips(s, [{"type": "PETG", "color": "#222222"}], [0])
        self.assertNotEqual(process.get("top_surface_speed"), "80")
        self.assertEqual(process["initial_layer_speed"], "25")
        self.assertEqual(process["bottom_surface_pattern"], "monotonic")
        self.assertEqual(per[0]["hot_plate_temp_initial_layer"], "80")
        self.assertEqual(per[0]["hot_plate_temp"], "75")
    def test_glow_on_the_bed_drops_to_the_shared_temperature_after_layer_one(self):
        from makerslice_web.cloud import orcajob
        s = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1", "options": {"ironing_type": "top"}}
        fil = [{"type": "PETG", "color": "#222222"}, {"type": "PLA-Glow", "color": "#ccffaa"}]
        _, per, applied, _ = orcajob.material_tips(s, fil, [0, 1])
        for f in per:
            self.assertEqual(f["hot_plate_temp_initial_layer"], "80")
            self.assertEqual(f["hot_plate_temp"], "70")
            self.assertEqual(f["textured_plate_temp"], "70")
        self.assertTrue(any("ab Schicht 2 70 °C" in a for a in applied))
        # glow strings between the letters (16.12.): 0.8 mm retraction instead of Snapmaker's 0.4 mm, PETG unchanged
        self.assertEqual(per[1]["filament_retraction_length"], "0.8")
        self.assertEqual(per[0]["filament_retraction_length"], "0.6")
    def test_fast_purpose_and_other_plates_keep_their_first_layer(self):
        from makerslice_web.cloud import orcajob
        fast = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1", "purpose": "fast"}
        process, per, _, _ = orcajob.material_tips(fast, [{"type": "PETG", "color": "#222222"}], [0])
        self.assertNotIn("bottom_surface_pattern", process)
        self.assertEqual(per[0]["hot_plate_temp"], "75")
        textured = {"plateType": "Textured PEI Plate", "printerModel": "snapmakerU1"}
        process, _, _, _ = orcajob.material_tips(textured, [{"type": "PETG", "color": "#222222"}], [0])
        self.assertNotIn("bottom_surface_pattern", process)
    def test_glow_hints(self):
        from makerslice_web.cloud import orcajob
        s = {"plateType": "High Temp Plate", "printerModel": "snapmakerU1"}
        _, _, _, hints = orcajob.material_tips(s, [{"type": "PETG", "color": "#222222"},
                                                   {"type": "PLA-Glow", "color": "#39FF14"}], [0, 1])
        self.assertTrue(any("mindestens 1 mm" in h for h in hints))
        self.assertTrue(any("Hinterschnitt" in h for h in hints))
