#!/usr/bin/env python3
"""Screenshots of every screen of the frontend in headless Chrome against tests/mock_api.py (light and dark).

Drives Chrome over the DevTools protocol (aiohttp websocket client, same venv as the server tests), emulates an
iPhone 16 Pro viewport (402 x 874, 3x, safe areas 62/34), clicks through dialogs and the send flow, and reports console
errors and CSP violations. Needs a running mock:

    python3 -I web/tests/mock_api.py --port 28095 --upload-kbps 300 &
    venv/bin/python web/tests/ui_shots.py --base http://127.0.0.1:28095 --out <dir> --fixtures <dir>

The fixtures dir must hold Halter-U1.gcode, Falsch-A1.gcode and Zwei-Platten.3mf (any small sliced files will do).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
U1, P1S, KOBRA = "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", "A1B2C3D4-0000-4000-8000-00000000B001", "A1B2C3D4-0000-4000-8000-00000000C001"


class CDP:
    def __init__(self, ws):
        self.ws, self.n, self.waiting = ws, 0, {}
        self.listeners = []
        self.task = asyncio.create_task(self.reader())

    async def reader(self):
        async for msg in self.ws:
            try:
                data = json.loads(msg.data)
                if "id" in data and data["id"] in self.waiting:
                    self.waiting.pop(data["id"]).set_result(data)
                elif "method" in data:
                    for fn in list(self.listeners):
                        fn(data)
            except Exception as err:  # keep reading – a dead reader would stall every later call
                print("cdp reader:", repr(err), str(msg.data)[:200], flush=True)

    async def send(self, method, params=None):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.waiting[self.n] = fut
        await self.ws.send_json({"id": self.n, "method": method, "params": params or {}})
        res = await asyncio.wait_for(fut, 30)
        if "error" in res:
            raise RuntimeError(f"{method}: {res['error']}")
        return res.get("result", {})

    async def js(self, expr):
        res = await self.send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True, "userGesture": True})
        if res.get("exceptionDetails"):
            raise RuntimeError(f"JS failed: {expr[:80]}: {res['exceptionDetails'].get('exception', {}).get('description')}")
        return res.get("result", {}).get("value")


CLICK = """(async (sel, text) => {
  for (let i = 0; i < 40; i++) {
    const els = [...document.querySelectorAll(sel)].filter(e => !text || e.textContent.trim().includes(text));
    const el = els[els.length - 1];
    if (el && !el.disabled) { el.click(); return true; }
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error('not found: ' + sel + ' ' + text);
})"""


async def run(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fixtures = Path(args.fixtures)
    prof = tempfile.mkdtemp(prefix="chrome-", dir=args.out)
    port = args.cdp_port
    proc = subprocess.Popen([CHROME, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={prof}", "--no-first-run",
                             "--no-default-browser-check", "--hide-scrollbars", "--window-size=500,1000", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    problems = []
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(50):
                try:
                    async with s.get(f"http://127.0.0.1:{port}/json/list") as r:
                        targets = await r.json()
                        page = next(t for t in targets if t["type"] == "page")
                        break
                except Exception:
                    await asyncio.sleep(0.2)
            ws = await s.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0)
            cdp = CDP(ws)

            def watch(ev):
                m = ev["method"]
                if m == "Runtime.exceptionThrown":
                    problems.append(("exception", ev["params"]["exceptionDetails"].get("exception", {}).get("description", "")[:300]))
                elif m == "Runtime.consoleAPICalled" and ev["params"]["type"] in ("error", "warning"):
                    problems.append(("console", " ".join(str(a.get("value", a.get("description", ""))) for a in ev["params"]["args"])[:300]))
                elif m == "Log.entryAdded" and ev["params"]["entry"]["level"] in ("error", "warning"):
                    text = ev["params"]["entry"]["text"]
                    # The wrong-model step provokes this 422 on purpose (pre-check refuses the file).
                    if not (text.startswith("Failed to load resource") and "status of 422" in text):
                        problems.append(("log", text[:300]))
            cdp.listeners.append(watch)
            for dom in ("Page", "Runtime", "Log"):
                await cdp.send(f"{dom}.enable")
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 402, "height": 874, "deviceScaleFactor": args.scale, "mobile": True})
            try:
                await cdp.send("Emulation.setSafeAreaInsetsOverride", {"insets": {"top": 62, "bottom": 34, "left": 0, "right": 0}})
            except RuntimeError:
                print("safe-area emulation not supported by this Chrome")
            await cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
            await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True})

            async def scenario(name):
                async with s.get(f"{args.base}/__mock/scenario?name={name}") as r:
                    assert r.status == 200

            async def goto(hash_, expert=False):
                await cdp.send("Page.navigate", {"url": f"{args.base}/?r={asyncio.get_running_loop().time()}#{hash_}"})
                await asyncio.sleep(0.4)
                await cdp.js(f"localStorage.setItem('expertMode', '{str(expert).lower()}'); localStorage.removeItem('logSeenUntil'); true")
                await cdp.send("Page.reload", {})
                await asyncio.sleep(1.4)

            async def shot(name, full=False):
                await asyncio.sleep(0.5)
                params = {"format": "png"}
                if full:
                    h = await cdp.js("Math.ceil(document.documentElement.scrollHeight)")
                    await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 402, "height": max(874, h), "deviceScaleFactor": args.scale, "mobile": True})
                    await asyncio.sleep(0.4)
                data = await cdp.send("Page.captureScreenshot", params)
                if full:
                    await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 402, "height": 874, "deviceScaleFactor": args.scale, "mobile": True})
                path = out / f"{name}-{theme}.png"
                path.write_bytes(base64.b64decode(data["data"]))
                print("shot", path.name, flush=True)

            async def click(sel, text=""):
                await cdp.js(f"{CLICK}({json.dumps(sel)}, {json.dumps(text)})")
                await asyncio.sleep(0.5)

            async def choose_file(path):
                fut = asyncio.get_running_loop().create_future()

                def on(ev):
                    if ev["method"] == "Page.fileChooserOpened" and not fut.done():
                        fut.set_result(ev["params"])
                cdp.listeners.append(on)
                await click("button", "Datei senden")
                params = await asyncio.wait_for(fut, 10)
                cdp.listeners.remove(on)
                await cdp.send("DOM.setFileInputFiles", {"files": [str(path)], "backendNodeId": params["backendNodeId"]})
                await asyncio.sleep(1.2)

            for theme in args.themes.split(","):
                await cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": theme}]})
                await scenario("many")
                await goto("/")
                await shot("01-list")
                await goto(f"/drucker/{U1}")
                await shot("02-detail-u1", full=True)
                await goto(f"/drucker/{U1}", expert=True)
                await shot("03-detail-u1-expert", full=True)
                await goto(f"/drucker/{P1S}")
                await shot("04-detail-p1s", full=True)
                await goto(f"/drucker/{KOBRA}")
                await shot("05-detail-kobra-offline")
                await goto(f"/drucker/{U1}/live")
                await asyncio.sleep(2.5)
                await shot("06-live-u1")
                await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 402, "height": 1700, "deviceScaleFactor": args.scale, "mobile": True})
                await shot("06b-live-u1-tall")
                await cdp.send("Emulation.setDeviceMetricsOverride", {"width": 402, "height": 874, "deviceScaleFactor": args.scale, "mobile": True})
                await goto(f"/drucker/{U1}/bearbeiten")
                await shot("07-edit-u1")
                await goto("/neu")
                await cdp.js("(() => { const s = document.querySelector('select[name=model]'); s.value = 'bambuP1S'; s.dispatchEvent(new Event('change')); return true; })()")
                await asyncio.sleep(0.3)
                await cdp.js("(() => { const i = document.querySelector('input[name=serial]'); i.value = '03919A0B1234567'; i.dispatchEvent(new Event('input')); const h = document.querySelector('input[name=host]'); h.value = '192.168.68.70'; h.dispatchEvent(new Event('input')); return true; })()")
                await click("button.row", "Verbindung testen")
                await asyncio.sleep(0.6)
                await shot("08-new-bambu")
                await goto("/protokoll")
                await shot("09-log")
                await goto("/einstellungen")
                await shot("10-settings")
                # dialogs on the detail page
                await goto(f"/drucker/{U1}")
                await click(".panel .btn-row button", "Abbrechen")
                await shot("11-cancel-sheet")
                await goto(f"/drucker/{U1}")
                await click("button", "Temperatur ändern")
                await shot("12-heater-sheet")
                await click(".action-sheet button", "Düse T1")
                await cdp.js("(() => { const i = document.querySelector('.alert input'); i.value = '230'; i.dispatchEvent(new Event('input')); return true; })()")
                await shot("13-temperature-dialog")
                # send flow
                await goto(f"/drucker/{U1}")
                await choose_file(fixtures / "Falsch-A1.gcode")
                await shot("14-send-wrong-model")
                await goto(f"/drucker/{U1}")
                await choose_file(fixtures / "Zwei-Platten.3mf")
                await shot("15-send-plates")
                await click(".plate-row", "Platte 2")
                await shot("16-send-confirm")
                await goto(f"/drucker/{U1}")
                await cdp.js("document.querySelector('.panel:has(.send-card), .panel:nth-last-of-type(1)')?.scrollIntoView(); true")
                await choose_file(fixtures / "Halter-U1.gcode")
                await click(".alert button", "Nur hochladen")
                await asyncio.sleep(1.0)
                await cdp.js("document.querySelector('.send-card')?.scrollIntoView({block: 'center'}); true")
                await shot("17-send-progress")
                for _ in range(60):
                    done = await cdp.js("!!document.querySelector('.send-card .result')")
                    if done:
                        break
                    await asyncio.sleep(0.5)
                await cdp.js("document.querySelector('.send-card')?.scrollIntoView({block: 'center'}); true")
                await shot("18-send-done")
                # other fixtures
                await scenario("none")
                await goto("/")
                await shot("19-empty")
                await scenario("paused")
                await goto("/")
                await shot("20-one-paused-recovery", full=True)
                await scenario("many")
            await ws.close()
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(prof, ignore_errors=True)
    seen = set()
    for kind, text in problems:
        if (kind, text) in seen:
            continue
        seen.add((kind, text))
        print(f"PROBLEM {kind}: {text}")
    print(f"{len(seen)} distinct console/CSP problems")
    return 1 if seen else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:28095")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fixtures", required=True)
    ap.add_argument("--themes", default="light,dark")
    ap.add_argument("--scale", type=float, default=2)
    ap.add_argument("--cdp-port", type=int, default=29222)
    sys.exit(asyncio.run(run(ap.parse_args())))


if __name__ == "__main__":
    main()
