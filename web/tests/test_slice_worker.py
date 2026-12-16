"""Local slice worker (API.md 16.7): the owner's Mac takes slice jobs while it is online; GitHub is the fallback."""
from __future__ import annotations

import asyncio
import json
import shutil
import struct
import time
import unittest

import support

from aiohttp.test_utils import TestClient, TestServer

from makerslice_web.app import create_app
from makerslice_web.cloud import SLICES
from makerslice_web.cloud import worker as worker_mod

OWNER = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}
LENA = {"Tailscale-User-Login": "lena@example", "Tailscale-User-Name": "Lena"}
FILAMENTS = [{"type": "PLA", "color": "#FFFFFF"}] * 4


def cube_stl(size: float = 20.0) -> bytes:
    v = [(x, y, z) for x in (0, size) for y in (0, size) for z in (0, size)]
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4),
             (1, 5, 7), (1, 7, 3)]
    out = bytearray(b"cube".ljust(80, b" ") + struct.pack("<I", len(faces)))
    for a, b, c in faces:
        out += struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *v[i]) for i in (a, b, c)) + b"\0\0"
    return bytes(out)


class SliceWorkerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.port = support.free_port()
        self.base = support.TMP / f"worker-{self.port}"
        self.cfg = support.make_config(f"worker-{self.port}", self.port, members=("lena@example",),
                                       guest_port=support.free_port(), viewer_port=support.free_port())
        self.app = create_app(self.cfg)
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.base, ignore_errors=True)

    def h(self, who=OWNER, write=False) -> dict:
        h = {"Host": f"127.0.0.1:{self.port}", **who}
        if write:
            h.update({"Origin": self.cfg.public_origin, "X-MakerSlice": "1"})
        return h

    async def call(self, method: str, path: str, body=None, who=OWNER):
        r = await self.client.request(method, path, json=body, headers=self.h(who, method != "GET"))
        data = await r.json() if r.content_type == "application/json" else None
        return r.status, data

    async def upload_model(self) -> str:
        r = await self.client.post("/api/library/upload?name=cube.stl", data=cube_stl(),
                                   headers={**self.h(write=True), "Content-Type": "application/octet-stream"})
        self.assertIn(r.status, (200, 201), await r.text())
        return (await r.json())["item"]["id"]

    async def job_until(self, jid: str, states=("done", "failed", "cancelled"), timeout=15.0) -> dict:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            _, data = await self.call("GET", f"/api/slice/jobs/{jid}")
            if data["job"]["state"] in states:
                return data["job"]
            await asyncio.sleep(0.1)
        self.fail(f"job stuck in {data['job']['state']}")

    async def test_mac_slices_and_the_result_lands_in_the_library(self):
        iid = await self.upload_model()
        poll = asyncio.create_task(self.call("GET", "/api/slice/worker/next?wait=10&name=Mac&orca=2.5.3"))
        await asyncio.sleep(0.2)
        _, status = await self.call("GET", "/api/slice/worker")
        self.assertTrue(status["worker"]["online"])
        st, data = await self.call("POST", "/api/slice", {"itemId": iid, "printerModel": "snapmakerU1", "filaments": FILAMENTS})
        self.assertEqual(st, 201, data)
        self.assertEqual(data["job"]["where"], "mac")
        st, got = await poll
        self.assertEqual(st, 200)
        jid, files = got["job"]["id"], got["job"]["files"]
        self.assertEqual(jid, data["job"]["id"])
        self.assertIn("job.json", files)
        model = next(f for f in files if f.startswith("model."))
        r = await self.client.get(f"/api/slice/worker/{jid}/files/job.json", headers=self.h())
        manifest = json.loads(await r.read())
        self.assertEqual(manifest["model"], model)
        r = await self.client.get(f"/api/slice/worker/{jid}/files/{model}", headers=self.h())
        self.assertEqual(await r.read(), cube_stl())
        r = await self.client.get(f"/api/slice/worker/{jid}/files/..%2Fsecret", headers=self.h())
        self.assertEqual(r.status, 404)
        self.assertEqual((await self.call("POST", f"/api/slice/worker/{jid}/beat", {}))[0], 200)
        gcode = support.gcode_text("Snapmaker U1").encode()
        r = await self.client.put(f"/api/slice/worker/{jid}/result.gcode", data=gcode, headers=self.h(write=True))
        self.assertEqual(r.status, 200)
        st, _ = await self.call("POST", f"/api/slice/worker/{jid}/done",
                                {"ok": True, "seconds": 4805, "filament_g": "10.10, 2.24", "layers": 50, "warnings": []})
        self.assertEqual(st, 200)
        job = await self.job_until(jid)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["where"], "mac")
        _, item = await self.call("GET", f"/api/library/{job['result']['itemId']}")
        self.assertEqual(item["item"]["source"], "cloud")
        # the G-code arrives unchanged: quiet is a tempo limit now, nothing is wrapped (speedlock.ENABLED, API.md 22.3)
        self.assertEqual(item["item"]["size"], len(gcode))
        # the job is over: the worker's next call for it gets 404 (it stops a still running OrcaSlicer)
        self.assertEqual((await self.call("POST", f"/api/slice/worker/{jid}/beat", {}))[0], 404)

    async def test_mac_that_does_not_answer_falls_back_and_says_why(self):
        iid = await self.upload_model()
        old = worker_mod.CLAIM_TIMEOUT
        worker_mod.CLAIM_TIMEOUT = 0.5
        self.addCleanup(setattr, worker_mod, "CLAIM_TIMEOUT", old)
        self.app[SLICES].worker.last_seen = time.time()          # seen a moment ago, then gone (Mac asleep)
        st, data = await self.call("POST", "/api/slice", {"itemId": iid, "printerModel": "snapmakerU1", "filaments": FILAMENTS})
        self.assertEqual(st, 201, data)
        job = await self.job_until(data["job"]["id"])
        self.assertEqual(job["state"], "failed")
        self.assertIn("nicht abgeholt", job["error"]["message"])
        self.assertIn("GitHub-Slicing ist nicht eingerichtet", job["error"]["message"])

    async def test_failed_slice_on_the_mac_is_reported(self):
        iid = await self.upload_model()
        poll = asyncio.create_task(self.call("GET", "/api/slice/worker/next?wait=10"))
        await asyncio.sleep(0.2)
        _, data = await self.call("POST", "/api/slice", {"itemId": iid, "printerModel": "snapmakerU1", "filaments": FILAMENTS})
        _, got = await poll
        await self.call("POST", f"/api/slice/worker/{got['job']['id']}/done", {"ok": False, "error": "Orca: leere Platte"})
        job = await self.job_until(data["job"]["id"])
        self.assertEqual(job["state"], "failed")
        self.assertIn("leere Platte", job["error"]["message"])

    async def test_crash_on_the_mac_falls_back(self):
        iid = await self.upload_model()
        poll = asyncio.create_task(self.call("GET", "/api/slice/worker/next?wait=10"))
        await asyncio.sleep(0.2)
        _, data = await self.call("POST", "/api/slice", {"itemId": iid, "printerModel": "snapmakerU1", "filaments": FILAMENTS})
        _, got = await poll
        await self.call("POST", f"/api/slice/worker/{got['job']['id']}/done",
                        {"ok": False, "retry": True, "error": "OrcaSlicer hat keinen G-Code erzeugt (Code -6)."})
        job = await self.job_until(data["job"]["id"])
        self.assertEqual(job["state"], "failed")      # no GitHub configured here – otherwise GitHub would take over
        self.assertIn("Der Mac konnte nicht slicen", job["error"]["message"])
        self.assertIn("GitHub-Slicing ist nicht eingerichtet", job["error"]["message"])

    async def test_without_mac_and_github_slicing_is_refused(self):
        iid = await self.upload_model()
        st, data = await self.call("POST", "/api/slice", {"itemId": iid, "printerModel": "snapmakerU1", "filaments": FILAMENTS})
        self.assertEqual(st, 409)
        self.assertIn("Mac-Slicer", data["error"]["message"])

    async def test_names_plate_is_built_on_the_mac_and_sliced(self):
        tpl = {"id": "anh", "title": "Anhänger mit Namen", "capacity": 3, "maxLen": 20, "hint": "x"}
        st, _ = await self.call("POST", "/api/slice/worker/hello", {"name": "Mac", "orca": "2.5.3", "templates": [tpl]})
        self.assertEqual(st, 200)
        _, cfg = await self.call("GET", "/api/cloud")
        self.assertEqual(cfg["worker"]["templates"][0]["id"], "anh")
        for bad, why in ([["A", "B", "C", "D"], "passen 3"], [['Ro"bert'], "höchstens"], [["Ein wirklich sehr langer Name"], "höchstens"], [[], "mindestens"]):
            st, data = await self.call("POST", "/api/names-plate", {"template": "anh", "names": bad})
            self.assertEqual(st, 400, bad)
            self.assertIn(why, data["error"]["message"])
        st, data = await self.call("POST", "/api/names-plate", {"template": "anh", "names": ["Lena", "Dr. Anna|Schmidt", " "]})
        self.assertEqual(st, 202, data)
        nid = data["job"]["id"]
        self.assertEqual(data["job"]["count"], 2)
        st, got = await self.call("GET", "/api/slice/worker/next?wait=5")
        self.assertEqual((got["job"]["id"], got["job"]["kind"], got["job"]["files"]), (nid, "names", ["names.json"]))
        r = await self.client.get(f"/api/slice/worker/{nid}/files/names.json", headers=self.h())
        self.assertEqual(json.loads(await r.read()), {"template": "anh", "names": ["Lena", "Dr. Anna|Schmidt"]})
        # the Mac builds the plate, puts it into the library and starts the slice job – while the names job still runs
        iid = await self.upload_model()
        st, sj = await self.call("POST", "/api/slice", {"itemId": iid, "printerModel": "snapmakerU1", "filaments": FILAMENTS})
        self.assertEqual(st, 201)
        self.assertEqual(sj["job"]["where"], "mac")
        await self.call("POST", f"/api/slice/worker/{nid}/done", {"ok": True, "itemId": iid, "sliceJobId": sj["job"]["id"]})
        for _ in range(50):
            _, n = await self.call("GET", f"/api/names-plate/{nid}")
            if n["job"]["state"] != "running":
                break
            await asyncio.sleep(0.1)
        self.assertEqual((n["job"]["state"], n["job"]["itemId"], n["job"]["sliceJobId"]), ("done", iid, sj["job"]["id"]))
        self.assertIn("wird geslict", n["job"]["text"])
        # and the slice job is still offered to the Mac
        st, got = await self.call("GET", "/api/slice/worker/next?wait=5")
        self.assertEqual((got["job"]["id"], got["job"]["kind"]), (sj["job"]["id"], "slice"))
        await self.call("DELETE", f"/api/slice/jobs/{sj['job']['id']}")

    async def test_names_plate_needs_the_mac(self):
        st, data = await self.call("POST", "/api/names-plate", {"template": "anh", "names": ["Lena"]})
        self.assertEqual(st, 409)
        self.assertIn("Mac", data["error"]["message"])

    async def test_only_the_owner_may_act_as_worker(self):
        for method, path in [("GET", "/api/slice/worker"), ("GET", "/api/slice/worker/next?wait=0")]:
            st, _ = await self.call(method, path, who=LENA)
            self.assertEqual(st, 403, path)


if __name__ == "__main__":
    unittest.main()
