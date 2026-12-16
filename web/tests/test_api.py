"""The whole service through aiohttp's test client: printers, commands, files, camera, log, SSE and the upload pipeline
(gzip → checks → 3MF plates → forwarding with progress), against the fake Moonraker and the virtual Bambu P1S."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import shutil
import time
import unittest
import zlib
from urllib.parse import urlencode

import support
from aiohttp.test_utils import TestClient, TestServer
from fake_moonraker import FakeMoonraker

from makerslice_web.app import create_app
from makerslice_web.drivers import bambu
from makerslice_web.uploads import UPLOADS

PUBLIC = "https://netzpi.taild99820.ts.net"
LOGIN = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}


class ApiCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.port = support.free_port()
        self.base = support.TMP / f"api-{self.port}"
        self.cfg = support.make_config(f"api-{self.port}", self.port)
        self.app = create_app(self.cfg)
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()
        self.h = {"Host": f"127.0.0.1:{self.port}", **LOGIN}
        self.w = {**self.h, "Origin": PUBLIC, "X-MakerSlice": "1"}

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.base, ignore_errors=True)

    async def call(self, method: str, path: str, body=None) -> tuple[int, dict | None]:
        headers = self.h if method == "GET" else self.w
        r = await self.client.request(method, path, json=body, headers=headers)
        data = await r.json() if r.content_type == "application/json" else None
        return r.status, data

    async def upload(self, params: dict, body: bytes) -> tuple[int, dict]:
        r = await self.client.post("/api/uploads?" + urlencode(params), data=body,
                                   headers={**self.w, "Content-Type": "application/octet-stream"})
        return r.status, await r.json()

    async def wait_job(self, jid: str, timeout: float = 30) -> dict:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            _, data = await self.call("GET", f"/api/uploads/{jid}")
            if data["job"]["state"] in ("done", "failed", "cancelled"):
                return data["job"]
            await asyncio.sleep(0.1)
        raise AssertionError("Upload wurde nicht fertig")

    def cache_files(self) -> list:
        return [p for p in self.cfg.upload_dir.rglob("*") if p.is_file()]


class MoonrakerApiTest(ApiCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake_dir = self.base / "fake"
        self.fake_dir.mkdir(parents=True)
        self.fake = FakeMoonraker(self.fake_dir)
        self.fake_port = await self.fake.serve()
        status, data = await self.call("POST", "/api/printers", {"name": "U1", "host": f"127.0.0.1:{self.fake_port}",
                                                                  "model": "snapmakerU1", "kind": "moonraker", "apiKey": "geheim"})
        self.assertEqual(status, 201, data)
        self.pid = data["printer"]["id"]
        await self.refresh()

    async def asyncTearDown(self) -> None:
        await super().asyncTearDown()
        await self.fake.close()

    async def refresh(self) -> dict:
        status, data = await self.call("POST", f"/api/printers/{self.pid}/refresh")
        self.assertEqual(status, 200, data)
        return data["state"]

    async def command(self, **body) -> tuple[int, dict]:
        return await self.call("POST", f"/api/printers/{self.pid}/command", body)

    # --- printers --------------------------------------------------------------------------------------------------
    async def test_printers_secret_never_leaves_and_backups(self):
        r = await self.client.get("/api/printers", headers=self.h)
        text = await r.text()
        self.assertNotIn("geheim", text)
        data = json.loads(text)
        self.assertEqual(data["printers"][0]["hasSecret"], True)
        state = data["states"][self.pid]
        self.assertTrue(state["online"])
        caps = state["capabilities"]
        self.assertEqual({k: caps[k] for k in ("temperatures", "light", "speed", "files", "uploadOnly", "camera")},
                         {"temperatures": True, "light": True, "speed": "percent", "files": True,
                          "uploadOnly": True, "camera": "snapshot"})
        self.assertTrue(caps["filament"]["extrude"])
        self.assertEqual(state["status"]["purifier"]["mode"], "Umluft (Filter)")
        status, data = await self.call("PUT", f"/api/printers/{self.pid}",
                                       {"name": "U1 Werkstatt", "host": f"127.0.0.1:{self.fake_port}", "model": "snapmakerU1"})
        self.assertEqual((status, data["printer"]["name"], data["printer"]["hasSecret"]), (200, "U1 Werkstatt", True))
        stored = json.loads((self.cfg.state_dir / "printers.json").read_text())
        self.assertEqual(stored[0]["apiKey"], "geheim")
        self.assertEqual(len(list((self.cfg.state_dir / "backups").glob("printers-*.json"))), 1)
        status, data = await self.call("POST", "/api/printers/test", {"id": self.pid, "host": f"127.0.0.1:{self.fake_port}",
                                                                       "model": "snapmakerU1"})
        self.assertEqual(data, {"ok": True, "state": "standby", "stateText": "Bereit", "firmware": "1.2.0-fake",
                                "message": "Verbunden – Status: Bereit, Firmware 1.2.0-fake"})
        status, data = await self.call("POST", "/api/printers/test", {"host": f"127.0.0.1:{support.free_port()}"})
        self.assertFalse(data["ok"])
        self.assertTrue(data["message"].startswith("Drucker nicht erreichbar"), data)
        status, data = await self.call("POST", "/api/printers", {"host": "8.8.8.8", "model": "snapmakerU1"})
        self.assertEqual((status, data["error"]["field"]), (400, "host"))
        status, _ = await self.call("GET", "/api/printers/6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87")
        self.assertEqual(status, 404)
        status, _ = await self.call("GET", "/api/printers/..%2f..%2fetc")
        self.assertEqual(status, 404)
        status, _ = await self.call("DELETE", f"/api/printers/{self.pid}")
        self.assertEqual(status, 204)
        _, data = await self.call("GET", "/api/printers")
        self.assertEqual(data["printers"], [])

    # --- commands --------------------------------------------------------------------------------------------------
    async def test_commands_and_limits(self):
        status, data = await self.command(command="setTemperature", heater="tool", tool=1, target=215)
        self.assertEqual(status, 200, data)
        self.assertEqual(self.fake.tool_targets[1], 215)
        status, data = await self.command(command="setTemperature", heater="bed", target=120)
        self.assertEqual((status, data["error"]["code"], data["error"]["message"], data["error"]["field"]),
                         (422, "out_of_range", "Erlaubt: 0–110 °C.", "target"))
        status, data = await self.command(command="heatersOff")
        self.assertEqual((status, data["error"]["code"]), (400, "confirm_required"))
        status, data = await self.command(command="heatersOff", confirm=True)
        self.assertEqual(status, 200)
        self.assertIn("M140 S0", self.fake.scripts)
        status, data = await self.command(command="speedPercent", percent=80)
        self.assertEqual((status, data["error"]["code"]), (409, "not_allowed_now"))
        status, data = await self.command(command="light", on=False)
        self.assertEqual(status, 200)
        self.assertIn("SET_LED LED=cavity_led WHITE=0", self.fake.scripts)
        status, data = await self.command(command="preheat", material="PETG")
        self.assertEqual(status, 200)
        self.assertIn("M104 T0 S240", self.fake.scripts)
        status, data = await self.command(command="nope")
        self.assertEqual(status, 400)
        _, log = await self.call("GET", f"/api/log?printer={self.pid}")
        messages = [e["message"] for e in log["entries"]]
        for m in ("Düse T2 auf 215 °C", "Heizungen aus", "Licht aus", "Vorheizen PETG"):
            self.assertIn(m, messages)

    # --- print costs (API.md 5.6) ----------------------------------------------------------------------------------
    async def test_print_costs_planned_settings_logged_and_in_history(self):
        from makerslice_web.hub import HUB
        from makerslice_web.users import _owner_only
        hub = self.app[HUB]
        # planned: 74.5 g PETG at 20 €/kg + 7 h × 150 W (U1 Richtwert) × 0.35 €/kWh, three objects on the plate
        g = self.fake_dir / "plate.gcode"
        g.write_text("".join(f"EXCLUDE_OBJECT_DEFINE NAME=part_{k} CENTER={20 + 40 * k},50 POLYGON=[[{10 + 40 * k},40],"
                             f"[{30 + 40 * k},40],[{30 + 40 * k},60],[{10 + 40 * k},60]]\n" for k in range(3)) + ";LAYER_CHANGE\nG1 X1\n")
        self.fake.uploads["plate.gcode"] = {"name": "plate.gcode", "size": g.stat().st_size, "modified": time.time(), "path": str(g),
                                            "meta": {"estimated_time": 7 * 3600, "filament_weight": [74.5, 0, 0, 0]}}
        status, _ = await self.command(command="spool", head=0, price=20)
        self.assertEqual(status, 200)
        status, data = await self.call("GET", f"/api/printers/{self.pid}/files/check?path=plate.gcode")
        self.assertEqual(status, 200, data)
        # + the calculation (Richtwerte): machine 7 h × 0.2798 €; 10 % failed prints; (10 + 3 × 0.5) min × 20 €/h; 30 %
        self.assertEqual(data["printCost"], {"total": 1.86, "material": 1.49, "electricity": 0.37, "kWh": 1.05, "watts": 150,
                                             "kwhPrice": 0.35, "hours": 7.0, "parts": 3, "perPart": 0.62,
                                             "machine": 1.96, "machineRate": 0.2798, "scrap": 0.38, "scrapPercent": 10.0,
                                             "labour": 3.83, "labourMinutes": 11.5, "labourPerHour": 20.0, "selbstkosten": 8.03,
                                             "markup": 2.41, "markupPercent": 30.0, "preis": 10.44, "selbstkostenPerPart": 2.68,
                                             "preisPerPart": 3.48})
        # settings: defaults, validation, owner only
        status, data = await self.call("GET", "/api/costs")
        mine = data["printers"][self.pid]
        self.assertEqual((status, data["kwhPrice"], data["kwhPriceDefault"], data["markupPercent"], data["setupMinutes"]),
                         (200, 0.35, True, 30.0, 10.0))
        self.assertEqual({k: mine[k] for k in ("watts", "wattsDefault", "wattsTypical", "purchasePrice", "purchasePriceTypical",
                                               "lifetimeHours", "wearPerHour", "machineRate", "amortisation")},
                         {"watts": 150, "wattsDefault": True, "wattsTypical": 150, "purchasePrice": 899, "purchasePriceTypical": 899,
                          "lifetimeHours": 5000, "wearPerHour": 0.1, "machineRate": 0.2798,
                          "amortisation": {"hours": 0.0, "amount": 0.0, "price": 899, "percent": 0.0}})
        self.assertNotIn("kwhPrice", mine)
        self.assertEqual(set(data["summary"]), {"month", "previous"})
        for body, field in (({"kwhPrice": 5}, "kwhPrice"), ({"kwhPrice": True}, "kwhPrice"), ({"kwhPrice": "0,3"}, "kwhPrice"),
                            ({"kwhPrice": 0}, "kwhPrice"), ({"printerId": self.pid, "watts": 5}, "watts"),
                            ({"printerId": self.pid, "watts": 2001}, "watts"), ({"printerId": self.pid, "watts": "100"}, "watts"),
                            ({"kwhPrice": 0.3, "printerId": self.pid, "watts": 9}, "watts"), ({}, None),
                            ({"printerId": self.pid, "purchasePrice": 20001}, "purchasePrice"),
                            ({"printerId": self.pid, "lifetimeHours": 0}, "lifetimeHours"),
                            ({"printerId": self.pid, "wearPerHour": "0,1"}, "wearPerHour"), ({"scrapPercent": -1}, "scrapPercent"),
                            ({"labourPerHour": 201}, "labourPerHour"), ({"setupMinutes": None, "partMinutes": 61}, "partMinutes"),
                            ({"markupPercent": False}, "markupPercent"), ({"kwhPrice": 0.3, "markupPercent": 999}, "markupPercent")):
            status, data = await self.call("PUT", "/api/costs", body)
            self.assertEqual((status, data["error"]["code"], data["error"]["field"]), (400, "invalid", field), body)
        self.assertEqual((hub.costs.kwh_price, hub.costs.hub_values), (None, {}), "nothing saved when one field is wrong")
        status, _ = await self.call("PUT", "/api/costs", {"printerId": "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", "watts": 100})
        self.assertEqual(status, 404)
        status, _ = await self.call("PUT", "/api/costs", {"printerId": 7, "watts": 100})
        self.assertEqual(status, 404)
        self.assertTrue(_owner_only("PUT", "/api/costs"))
        self.assertFalse(_owner_only("GET", "/api/costs"))
        status, data = await self.call("PUT", "/api/costs", {"kwhPrice": 0.4, "printerId": self.pid, "watts": 1200})
        self.assertEqual((status, data["kwhPrice"], data["kwhPriceDefault"], data["printers"][self.pid]["watts"]),
                         (200, 0.4, False, 1200))
        state = await self.refresh()
        self.assertEqual({k: state["costs"][k] for k in ("watts", "wattsDefault", "wattsTypical", "kwhPrice", "kwhPriceDefault",
                                                         "kwhPriceTypical", "purchasePrice", "markupPercent")},
                         {"watts": 1200, "wattsDefault": False, "wattsTypical": 150, "kwhPrice": 0.4, "kwhPriceDefault": False,
                          "kwhPriceTypical": 0.35, "purchasePrice": 899, "markupPercent": 30})
        stored = json.loads((self.cfg.state_dir / "costs.json").read_text())
        self.assertEqual((stored["kwhPrice"], stored["watts"]), (0.4, {self.pid: 1200}))
        self.assertEqual((self.cfg.state_dir / "costs.json").stat().st_mode & 0o777, 0o600)
        # a print ends (cancelled): logged with the time the printer was busy (total_duration: heat-up and pauses
        # included) – 750 s × 1200 W = 0.25 kWh × 0.40 €
        self.fake.state, self.fake.filename, self.fake.progress = "printing", "cube.gcode", 0.5
        await self.refresh()
        self.fake.state = "cancelled"
        await self.refresh()
        for _ in range(100):
            if hub.costs.entries:
                break
            await asyncio.sleep(0.05)
        e = hub.costs.entries[-1]
        # + the machine: 750 s × 0.2798 €/h = 0.058 → 0.06 €
        self.assertEqual({k: e[k] for k in ("printerId", "file", "status", "seconds", "grams", "material", "kWh", "electricity",
                                            "machine", "total")},
                         {"printerId": self.pid, "file": "cube.gcode", "status": "cancelled", "seconds": 750, "grams": None,
                          "material": None, "kWh": 0.25, "electricity": 0.1, "machine": 0.06, "total": 0.16})
        self.assertEqual(e["end"] - e["start"], 750)
        _, log = await self.call("GET", f"/api/log?printer={self.pid}")
        self.assertIn("Kosten des Drucks ≈ 0,16 € (Strom 0,10 € + Maschine 0,06 €)", [x["message"] for x in log["entries"]])
        # its print hours count towards the amortisation: 750 s / 5000 h of 899 € = 0.037 → 0.04 €
        state = await self.refresh()
        self.assertEqual(state["costs"]["amortisation"], {"hours": 0.2, "amount": 0.04, "price": 899, "percent": 0.0})
        # history rows get their cost (same file, end within 15 min), the month its sum
        end = e["end"]
        row = {"status": "cancelled", "print_duration": 600, "total_duration": 680, "filament_used": 0, "exists": True, "metadata": {}}
        self.fake.history = [{**row, "filename": "cube.gcode", "start_time": end - 690, "end_time": end - 10},
                             {**row, "filename": "cube.gcode", "start_time": end - 90000, "end_time": end - 89320},
                             {**row, "filename": "other.gcode", "start_time": end - 700, "end_time": end - 20}]
        status, data = await self.call("GET", f"/api/printers/{self.pid}/history")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["jobs"][0]["cost"], {"total": 0.16, "material": None, "electricity": 0.1, "machine": 0.06, "kWh": 0.25,
                                                   "grams": None, "seconds": 750, "status": "cancelled"})
        self.assertEqual([j["cost"] for j in data["jobs"][1:]], [None, None], "older print of the same file, other file")
        self.assertEqual({k: data["summary"]["month"][k] for k in ("count", "total", "material", "electricity", "machine")},
                         {"count": 1, "total": 0.16, "material": 0.0, "electricity": 0.1, "machine": 0.06})
        status, data = await self.call("GET", f"/api/costs?printerId={self.pid}")
        self.assertEqual((status, data["summary"]["month"]["count"]), (200, 1))
        status, _ = await self.call("GET", "/api/costs?printerId=6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87")
        self.assertEqual(status, 404)
        # the machine and the calculation: own values in, the next check calculates with them
        status, data = await self.call("PUT", "/api/costs", {"printerId": self.pid, "purchasePrice": 1000, "lifetimeHours": 4000,
                                                             "wearPerHour": 0.25, "markupPercent": 50, "setupMinutes": 0,
                                                             "partMinutes": 0, "scrapPercent": 0, "labourPerHour": 0})
        self.assertEqual((status, data["printers"][self.pid]["machineRate"], data["markupPercent"], data["markupPercentDefault"]),
                         (200, 0.5, 50, False))
        stored = json.loads((self.cfg.state_dir / "costs.json").read_text())
        self.assertEqual((stored["purchasePrice"], stored["markupPercent"], stored["busySeconds"]), ({self.pid: 1000}, 50, {self.pid: 750}))
        status, data = await self.call("GET", f"/api/printers/{self.pid}/files/check?path=plate.gcode")
        c = data["printCost"]
        # 1.49 € + 7 h × 1200 W × 0.40 € (3.36 €) + 7 h × 0.50 € (3.50 €) = 8.35 €, no failed prints, no labour; + 50 % = 4.175 €
        # → 4.18 (half a cent up, although the float is 4.1749…)
        self.assertEqual((c["total"], c["machine"], c["selbstkosten"], c["markup"], c["preis"], c["parts"], c["preisPerPart"]),
                         (4.85, 3.5, 8.35, 4.18, 12.53, 3, 4.18))
        # back to the Richtwerte
        status, data = await self.call("PUT", "/api/costs", {"kwhPrice": None, "printerId": self.pid, "watts": None,
                                                             "purchasePrice": None, "lifetimeHours": None, "wearPerHour": None,
                                                             "markupPercent": None, "setupMinutes": None, "partMinutes": None,
                                                             "scrapPercent": None, "labourPerHour": None})
        self.assertEqual((status, data["kwhPrice"], data["kwhPriceDefault"], data["printers"][self.pid]["wattsDefault"],
                          data["printers"][self.pid]["machineRate"], data["markupPercentDefault"]), (200, 0.35, True, True, 0.2798, True))

    # --- uploads ---------------------------------------------------------------------------------------------------
    async def test_gzip_upload_print_and_control_while_printing(self):
        raw = support.gcode_text("Snapmaker U1", layers=400).encode()
        status, data = await self.call("POST", "/api/uploads/check", {"printerId": self.pid, "name": "Halter.gcode",
                                                                       "type": "gcode", "mode": "print", "size": len(raw),
                                                                       "printerModel": "Snapmaker U1"})
        self.assertEqual(data, {"ok": True, "canPrint": True, "printerFileName": "Halter.gcode"})
        status, data = await self.upload({"printer": self.pid, "name": "Halter.gcode", "type": "gcode", "encoding": "gzip",
                                          "mode": "print", "confirm": "1", "size": len(raw)}, gzip.compress(raw))
        self.assertEqual(status, 201, data)
        job = await self.wait_job(data["job"]["id"])
        self.assertEqual((job["state"], job["text"], job["progress"]), ("done", "Druck gestartet: Halter.gcode", 1.0))
        up = self.fake.uploads["Halter.gcode"]
        self.assertEqual(up["md5"], hashlib.md5(raw).hexdigest())
        self.assertEqual(up["fields"]["print"], "true")
        self.assertEqual(self.cache_files(), [])

        state = await self.refresh()
        self.assertEqual(state["status"]["state"], "printing")
        status, data = await self.call("POST", "/api/uploads/check", {"printerId": self.pid, "name": "B.gcode",
                                                                       "type": "gcode", "mode": "print"})
        self.assertEqual((status, data["error"]["code"]), (409, "printer_busy"))
        status, data = await self.call("POST", "/api/uploads/check", {"printerId": self.pid, "name": "B.gcode",
                                                                       "type": "gcode", "mode": "upload"})
        self.assertEqual((status, data["canPrint"]), (200, False))
        status, data = await self.command(command="setTemperature", heater="tool", target=100)
        self.assertEqual(data["error"]["message"], "Erlaubt: 150–300 °C.")
        status, data = await self.command(command="speedPercent", percent=50)
        self.assertEqual(status, 200)
        self.assertIn("M220 S50", self.fake.scripts)
        status, data = await self.command(command="pause")
        self.assertEqual((status, data["state"]["status"]["state"]), (200, "paused"))
        status, data = await self.command(command="cancel")
        self.assertEqual(status, 400)
        status, data = await self.command(command="cancel", confirm=True)
        self.assertEqual((status, data["state"]["status"]["state"]), (200, "cancelled"))
        _, log = await self.call("GET", "/api/log")
        messages = [e["message"] for e in log["entries"]]
        self.assertIn("Druck gestartet: Halter.gcode", messages)
        self.assertEqual(messages.count("Druck pausiert"), 1)  # command entry; no second one from the status change

    async def test_upload_rejections_leave_nothing_behind(self):
        params = {"printer": self.pid, "type": "gcode", "encoding": "gzip", "mode": "upload"}
        wrong = gzip.compress(support.gcode_text("Bambu Lab A1").encode())
        status, data = await self.upload({**params, "name": "A1.gcode"}, wrong)
        self.assertEqual((status, data["error"]["code"]), (422, "wrong_printer_model"))
        self.assertIn("„Bambu Lab A1“", data["error"]["message"])
        status, data = await self.call("POST", "/api/uploads/check", {"printerId": self.pid, "name": "A1.gcode",
                                                                       "type": "gcode", "mode": "upload",
                                                                       "printerModel": "Bambu Lab A1"})
        self.assertEqual(status, 422)
        z = support.write_3mf(self.base / "p.3mf", {1: "Snapmaker U1"}).read_bytes()
        status, data = await self.upload({**params, "name": "p.gcode", "encoding": "identity"}, z)
        self.assertEqual((status, data["error"]["code"]), (415, "not_gcode"))
        status, data = await self.upload({**params, "name": "x.stl", "encoding": "identity"}, b"solid")
        self.assertEqual(status, 415)
        cut = gzip.compress(support.gcode_text("Snapmaker U1").encode())[:-50]
        status, data = await self.upload({**params, "name": "cut.gcode"}, cut)
        self.assertEqual((status, data["error"]["message"]), (400, "Die Datei kam unvollständig an. Bitte erneut senden."))
        status, data = await self.upload({**params, "name": "p.gcode", "mode": "print"}, gzip.compress(b"G28\n"))
        self.assertEqual((status, data["error"]["code"]), (400, "confirm_required"))
        self.app[UPLOADS].max_bytes = 1024 * 1024
        bomb = zlib.compressobj(9, zlib.DEFLATED, 31)
        body = bomb.compress(b"G1 X1\n" * 400_000) + bomb.flush()
        self.assertLess(len(body), 100_000)
        status, data = await self.upload({**params, "name": "bomb.gcode"}, body)
        self.assertEqual((status, data["error"]["code"]), (413, "too_large"))
        status, data = await self.upload({**params, "name": "big.gcode", "encoding": "identity"}, b"G1\n" * 400_000)
        self.assertEqual((status, data["error"]["message"]), (413, "„big.gcode“ ist mit 1,1 MB zu groß (höchstens 1 MB)."))
        self.assertEqual(self.cache_files(), [])
        self.assertEqual(self.fake.uploads, {})

    async def test_3mf_plate_choice(self):
        proj = support.write_3mf(self.base / "Projekt.3mf", {1: "Snapmaker U1", 2: "Snapmaker U1", 3: None, 4: "Bambu Lab P1S"},
                                 printer_model="Snapmaker U1")
        params = {"printer": self.pid, "name": "Projekt.3mf", "type": "3mf", "encoding": "identity", "mode": "upload"}
        status, data = await self.upload(params, proj.read_bytes())
        self.assertEqual((status, data["error"]["code"]), (409, "plate_required"), data)
        self.assertEqual(data["error"]["message"], "Das Projekt hat 3 Platten. Bitte eine wählen.")
        details = data["error"]["details"]
        jid = details["jobId"]
        plates = {p["index"]: p for p in details["plates"]}
        self.assertEqual(sorted(plates), [1, 2, 3, 4])
        self.assertFalse(plates[3]["hasGcode"])
        self.assertEqual(plates[2]["thumbnail"], f"/api/uploads/{jid}/plates/2.png")
        r = await self.client.get(plates[2]["thumbnail"], headers=self.h)
        self.assertEqual((r.status, r.content_type), (200, "image/png"))
        _, listed = await self.call("GET", "/api/uploads")
        self.assertEqual(listed["jobs"][0]["state"], "needsPlate")
        status, data = await self.call("POST", f"/api/uploads/{jid}/plate", {"plate": 4, "mode": "upload"})
        self.assertEqual((status, data["error"]["code"]), (422, "wrong_printer_model"))
        status, data = await self.call("POST", f"/api/uploads/{jid}/plate", {"plate": 2, "mode": "print"})
        self.assertEqual((status, data["error"]["code"]), (400, "confirm_required"))
        status, data = await self.call("POST", f"/api/uploads/{jid}/plate", {"plate": 2, "mode": "upload"})
        self.assertEqual(status, 200, data)
        job = await self.wait_job(jid)
        self.assertEqual((job["state"], job["printerFileName"], job["plate"], job["text"]),
                         ("done", "Projekt_plate2.gcode", 2, "Hochgeladen: Projekt_plate2.gcode"))
        sent = (self.fake_dir / "Projekt_plate2.gcode").read_text()
        self.assertEqual(sent, support.gcode_text("Snapmaker U1", layers=12))
        self.assertEqual(self.fake.uploads["Projekt_plate2.gcode"]["fields"]["print"], "false")
        self.assertEqual(self.cache_files(), [])
        status, data = await self.upload(params, proj.read_bytes())
        held = data["error"]["details"]["jobId"]
        status, data = await self.call("DELETE", f"/api/uploads/{held}")
        self.assertEqual((status, data["job"]["state"], data["job"]["text"]), (200, "cancelled", "Senden abgebrochen."))
        r = await self.client.get(f"/api/uploads/{held}/plates/1.png", headers=self.h)
        self.assertEqual(r.status, 404)
        self.assertEqual(self.cache_files(), [])

        async def chunked():
            raw = gzip.compress(support.gcode_text("Snapmaker U1").encode())
            for i in range(0, len(raw), 1000):
                yield raw[i:i + 1000]
        r = await self.client.post("/api/uploads?" + urlencode({"printer": self.pid, "name": "Chunk.gcode", "type": "gcode",
                                                                "encoding": "gzip", "mode": "upload"}),
                                   data=chunked(), headers={**self.w, "Content-Type": "application/octet-stream"})
        self.assertEqual(r.status, 201, await r.text())
        self.assertEqual((await self.wait_job((await r.json())["job"]["id"]))["state"], "done")
        empty = support.write_3mf(self.base / "leer.3mf", {1: None})
        status, data = await self.upload({**params, "name": "leer.3mf"}, empty.read_bytes())
        self.assertEqual((status, data["error"]["code"]), (422, "no_gcode_in_3mf"))

    async def test_plate_extracted_in_browser(self):
        g = support.gcode_text("Snapmaker U1", layers=11).encode()
        status, data = await self.upload({"printer": self.pid, "name": "Projekt.3mf", "type": "gcode", "encoding": "gzip",
                                          "mode": "upload", "plate": "1", "source": "3mf"}, gzip.compress(g))
        self.assertEqual(status, 201, data)
        job = await self.wait_job(data["job"]["id"])
        self.assertEqual(job["printerFileName"], "Projekt_plate1.gcode")
        _, files = await self.call("GET", f"/api/printers/{self.pid}/files")
        self.assertEqual((files["total"], files["files"][0]["name"]), (1, "Projekt_plate1.gcode"))
        status, data = await self.command(command="startFile", path="Projekt_plate1.gcode")
        self.assertEqual(status, 400)
        status, data = await self.command(command="startFile", path="../x.gcode", confirm=True)
        self.assertEqual((status, data["error"]["field"]), (400, "path"))
        status, data = await self.command(command="startFile", path="Projekt_plate1.gcode", confirm=True)
        self.assertEqual((status, data["state"]["status"]["state"]), (200, "printing"))
        status, data = await self.command(command="startFile", path="Projekt_plate1.gcode", confirm=True)
        self.assertEqual((status, data["error"]["code"]), (409, "not_allowed_now"))

    # --- camera, SSE, log --------------------------------------------------------------------------------------------
    async def test_camera_snapshot(self):
        url = f"/api/printers/{self.pid}/camera.jpg"
        first = await self.client.get(url, headers=self.h)
        self.assertIn(first.status, (200, 204))
        end = time.monotonic() + 10
        r = first
        while r.status != 200 and time.monotonic() < end:
            await asyncio.sleep(0.3)
            r = await self.client.get(url, headers=self.h)
        self.assertEqual((r.status, r.content_type), (200, "image/jpeg"))
        etag = r.headers["ETag"]
        self.assertGreaterEqual(self.fake.wake_calls, 1)
        again = await self.client.get(url, headers={**self.h, "If-None-Match": etag})
        self.assertEqual(again.status, 304)

    async def test_events_stream(self):
        r = await self.client.get("/api/events", headers=self.h)
        self.assertEqual(r.headers["Content-Type"], "text/event-stream; charset=utf-8")

        async def next_event() -> tuple[str, dict]:
            event = None
            while True:
                line = (await asyncio.wait_for(r.content.readline(), 10)).decode().rstrip("\n")
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: ") and event:
                    return event, json.loads(line[6:])
        event, hello = await next_event()
        self.assertEqual(event, "hello")
        self.assertEqual(hello["printers"][0]["id"], self.pid)
        self.assertIn(self.pid, hello["states"])
        self.fake.state = "printing"
        await self.refresh()
        seen = {}
        while "state" not in seen:
            event, data = await next_event()
            seen[event] = data
        self.assertEqual(seen["state"]["status"]["state"], "printing")
        r.close()

    async def test_log_text_and_clear(self):
        await self.command(command="light", on=True)
        r = await self.client.get("/api/log.txt", headers=self.h)
        text = await r.text()
        self.assertEqual(r.headers["Content-Disposition"], 'attachment; filename="makerslice-protokoll.txt"')
        self.assertRegex(text, r"\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d  Info  MakerSlice  MakerSlice Web gestartet")
        self.assertIn("Info  U1  Licht an", text)
        status, _ = await self.call("DELETE", "/api/log")
        self.assertEqual(status, 204)
        _, data = await self.call("GET", "/api/log")
        self.assertEqual(data["entries"], [])


class BambuApiTest(ApiCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = support.start_sim("p1s")
        bambu.TEST_PORTS[support.SIM_PORTS["p1s"]["mqtt"]] = {"ftps": support.SIM_PORTS["p1s"]["ftps"],
                                                              "camera": support.SIM_PORTS["p1s"]["camera"]}

    @classmethod
    def tearDownClass(cls):
        support.stop_sim(cls.sim)
        bambu.TEST_PORTS.clear()

    async def test_gcode_and_3mf_to_p1s(self):
        status, data = await self.call("POST", "/api/printers", {
            "host": f"127.0.0.1:{support.SIM_PORTS['p1s']['mqtt']}", "model": "bambuP1S", "kind": "bambuLAN",
            "serial": "01P00A000000001", "apiKey": "12345678"})
        self.assertEqual(status, 201, data)
        pid = data["printer"]["id"]
        _, data = await self.call("POST", f"/api/printers/{pid}/refresh")
        self.assertTrue(data["state"]["online"], data)
        self.assertEqual(data["state"]["capabilities"]["speed"], "modes")
        a1 = support.write_3mf(self.base / "A1.3mf", {1: "Bambu Lab A1"}, model_id="N2S")
        status, data = await self.upload({"printer": pid, "name": "A1.3mf", "type": "3mf", "encoding": "identity",
                                          "mode": "upload"}, a1.read_bytes())
        self.assertEqual((status, data["error"]["code"]), (422, "wrong_printer_model"))
        self.assertIn("„Bambu Lab A1“", data["error"]["message"])
        raw = support.gcode_text("Bambu Lab P1S").encode()
        status, data = await self.upload({"printer": pid, "name": "Teil.gcode", "type": "gcode", "encoding": "gzip",
                                          "mode": "print", "confirm": "1"}, gzip.compress(raw))
        self.assertEqual(status, 201, data)
        self.assertEqual(data["job"]["printerFileName"], "Teil.gcode.3mf")
        job = await self.wait_job(data["job"]["id"])
        self.assertEqual((job["state"], job["text"]), ("done", "Druck gestartet: Teil.gcode.3mf"), job)
        sim = sim_state()
        self.assertTrue(sim["uploads"]["Teil.gcode.3mf"]["valid"], sim["uploads"])
        self.assertEqual(sim["state"], "RUNNING")
        status, data = await self.call("POST", f"/api/printers/{pid}/command", {"command": "speedMode", "mode": 1})
        self.assertEqual(status, 200, data)
        status, data = await self.call("POST", f"/api/printers/{pid}/command", {"command": "speedPercent", "percent": 50})
        self.assertEqual((status, data["error"]["code"]), (409, "unsupported"))


def sim_state() -> dict:
    import urllib.request
    with urllib.request.urlopen(f"http://127.0.0.1:{support.SIM_PORTS['p1s']['http']}/sim/state", timeout=5) as r:
        return json.loads(r.read())


if __name__ == "__main__":
    unittest.main()
