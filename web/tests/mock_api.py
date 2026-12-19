#!/usr/bin/env python3
"""Mock of the makerslice-web API (web/API.md) for developing and checking the frontend. Standard library only.

Serves web/static/ and fakes three printers (Snapmaker U1 printing with multiACE, Bambu Lab P1S idle, Kobra S1 offline),
live events, commands, file list, uploads (gzip is really unpacked and counted), camera pictures and the event log.
Version 0.2 (API.md 13–19, one function per part below): Entdecken with fixture search results and generated pictures
(never fetched from the internet), library with imports and uploads, MakerWorld account, cloud slicing with live
progress, live-stream shares with the funnel state and the public viewer under /live/<token>/, alert settings and the
3D preview (a synthetic MSPV model, or a real one with --preview-bin). It never talks to a real printer, to GitHub or
to the portals. Listens on 127.0.0.1 only.

    python3 -I web/tests/mock_api.py --port 28095 [--upload-kbps 400] [--preview-bin <file.bin>] [--slice-seconds 12]

Test hooks (not part of the API): GET /__mock/scenario?name=many|one|none|paused|error switches the fixture; optional
&tokenDays=<n> (GitHub token expiry), &signedIn=1 (MakerWorld account), &share=1 (an active share of the U1),
&funnel=missing (no funnel helper), &cloud=0 (cloud slicing not set up), &viewerFull=1 (viewer answers 429).
"""
from __future__ import annotations

import argparse
import colorsys
import hashlib
import html
import importlib.util
import json
import math
import queue
import re
import secrets
import struct
import threading
import time
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

STATIC = Path(__file__).resolve().parent.parent / "static"
LIVE = Path(__file__).resolve().parent.parent / "live"
CSP = ("default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; script-src 'self'; style-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".webmanifest": "application/manifest+json", ".json": "application/json"}
MAX_UPLOAD = 512 * 1024 * 1024
U1, P1S, KOBRA = "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", "A1B2C3D4-0000-4000-8000-00000000B001", "A1B2C3D4-0000-4000-8000-00000000C001"

SESSION = {
    "user": {"login": "felix@github", "name": "Felix"}, "version": "0.2.0-mock",
    "publicOrigin": "https://netzpi.taild99820.ts.net",
    "limits": {
        "maxUploadBytes": MAX_UPLOAD,
        "temperature": {"bed": {"min": 0, "max": 110, "minWhilePrinting": 30}, "tool": {"min": 0, "max": 300, "minWhilePrinting": 150}},
        "speedPercent": {"min": 30, "max": 150, "step": 10, "warnAbove": 150,
                         "presets": [{"name": "Leise", "percent": 50}, {"name": "Normal", "percent": 100}, {"name": "Schnell", "percent": 125}]},
        "speedModes": [None, "Leise", "Standard", "Sport"], "filesShown": 15},
    "preheat": [{"material": "PLA", "tool": 215, "bed": 60}, {"material": "PETG", "tool": 240, "bed": 80}, {"material": "ABS", "tool": 260, "bed": 100}],
    "models": [
        {"id": "snapmakerU1", "name": "Snapmaker U1", "shortName": "U1", "defaultKind": "moonraker", "kinds": ["moonraker"]},
        {"id": "kobraS1", "name": "Anycubic Kobra S1", "shortName": "Kobra S1", "defaultKind": "anycubicLAN", "kinds": ["anycubicLAN", "moonraker"]},
        {"id": "bambuP1S", "name": "Bambu Lab P1S", "shortName": "P1S", "defaultKind": "bambuLAN", "kinds": ["bambuLAN"], "serialPrefix": "01P"},
        {"id": "bambuA1", "name": "Bambu Lab A1", "shortName": "A1", "defaultKind": "bambuLAN", "kinds": ["bambuLAN"], "serialPrefix": "039"}],
    "kinds": [{"id": "moonraker", "name": "Moonraker (Klipper)", "defaultPort": 7125},
              {"id": "anycubicLAN", "name": "Anycubic LAN-Modus"}, {"id": "bambuLAN", "name": "Bambu LAN-Modus"}],
}
MODEL_NAMES = {m["id"]: m["name"] for m in SESSION["models"]}
KIND_NAMES = {k["id"]: k["name"] for k in SESSION["kinds"]}
STATE_TEXT = {"standby": "Bereit", "printing": "Druckt", "paused": "Pausiert", "complete": "Fertig", "cancelled": "Abgebrochen", "error": "Fehler", "unknown": "Unbekannt"}

LOCK = threading.RLock()
CLIENTS: list[queue.Queue] = []
W = {}  # world state, filled by scenario()


def now() -> float:
    return time.time()


# ---------------------------------------------------------------- fixture

def printer(pid, name, host, model, kind, serial=None, has_secret=False):
    return {"id": pid, "name": name, "host": host, "model": model, "modelName": MODEL_NAMES[model], "kind": kind,
            "kindName": KIND_NAMES[kind], "serial": serial, "hasSecret": has_secret}


def sim_u1(state="printing"):
    return {"state": state, "progress": 0.42, "printDuration": 3712.0, "layer": 84, "layers": 200, "file": "Ableton-Move-Staender_PETG.gcode",
            "tools": [[214.6, 215.0], [24.1, 0.0], [140.2, 150.0], [23.8, 0.0]], "bed": [59.8, 60.0], "light": True, "speed": 100.0,
            "message": None, "recovery": None}


def scenario(name: str, opts: dict | None = None) -> None:
    opts = opts or {}
    with LOCK:
        W.clear()
        W["printers"] = []
        W["sim"] = {}
        W["online"] = {}
        W["busy"] = {}
        W["jobs"] = {}
        W["log"] = []
        W["logid"] = 0
        W["frame"] = 0
        if name in ("many", "one", "paused", "error"):
            W["printers"].append(printer(U1, "Snapmaker U1", "192.168.68.57", "snapmakerU1", "moonraker"))
            W["sim"][U1] = sim_u1()
            W["online"][U1] = True
        if name == "paused":
            s = W["sim"][U1]
            s.update(state="paused", message="Filament-Sensor: kein Filament an Kopf 1")
            s["recovery"] = {"verdict": "checkFirst", "title": "Erst prüfen, dann fortsetzen",
                             "reasons": ["Der Druck wurde vom Filament-Sensor angehalten.", "Die Düse ist seit 4 Minuten abgekühlt."],
                             "steps": ["Filament an Kopf 1 nachlegen.", "Prüfen, ob das Teil noch fest auf der Platte sitzt.", "Dann „Fortsetzen“ tippen."]}
        if name == "error":
            W["sim"][U1].update(state="error", message="MCU 'nozzle' shutdown: Timer too close")
            W["sim"][U1]["recovery"] = {"verdict": "discard", "title": "Neu starten ist besser",
                                        "reasons": ["Die Steuerung des Druckkopfs ist ausgefallen."], "steps": ["Druck abbrechen.", "Drucker aus- und wieder einschalten."]}
        if name == "many":
            W["printers"].append(printer(P1S, "Werkstatt P1S", "192.168.68.60", "bambuP1S", "bambuLAN", "01P00A123456789", True))
            W["sim"][P1S] = {"state": "standby", "progress": 0.0, "printDuration": 0, "layer": 0, "layers": 0, "file": None,
                             "tools": [[26.0, 0.0]], "bed": [24.0, 0.0], "light": True, "speedMode": 2, "message": None, "recovery": None,
                             "auth": True}
            W["online"][P1S] = True
            W["printers"].append(printer(KOBRA, "Kobra S1", "192.168.68.61", "kobraS1", "anycubicLAN"))
            W["online"][KOBRA] = False
        log("info", "MakerSlice Web gestartet (Version 0.1.0-mock)", "MakerSlice", None, t=now() - 7200)
        if W["printers"]:
            log("info", "Druck läuft: Ableton-Move-Staender_PETG.gcode", "Snapmaker U1", U1, t=now() - 3700)
            log("warning", "Nicht erreichbar: Zeitüberschreitung", "Kobra S1", KOBRA, t=now() - 3000)
            log("error", "Druckfehler: Heizbett erreicht die Temperatur nicht", "Snapmaker U1 · Konsole", U1, t=now() - 600)
            log("warning", "Meldung an netzpi: Druck pausiert", "Snapmaker U1", U1, t=now() - 2400, alert="paused")
            log("info", "Meldung an netzpi: Druck fertig", "Snapmaker U1", U1, t=now() - 5400, alert="finished")
            log("info", "Licht an", "Snapmaker U1", U1, t=now() - 120)
        W["files"] = [{"path": f"Teil_{i:02d}.gcode", "name": f"Teil_{i:02d}.gcode", "size": 1_200_000 + i * 731_000,
                       "modified": now() - i * 5400} for i in range(1, 19)]
        W["files"][0].update(path="Ableton-Move-Staender_PETG.gcode", name="Ableton-Move-Staender_PETG.gcode", size=23_068_672)
        scenario_v02(name, opts)
    broadcast("hello", hello())


def log(level, message, source, pid, t=None, alert=None):
    with LOCK:
        W["logid"] += 1
        e = {"id": W["logid"], "time": t or now(), "level": level, "message": message, "source": source, "printerId": pid,
             "alert": alert}
        W["log"].insert(0, e)
        del W["log"][500:]
    broadcast("log", e)
    return e


def status_for(pid):
    s = W["sim"].get(pid)
    if not s:
        return None
    st = s["state"]
    active = st in ("printing", "paused")
    u1 = pid == U1
    remaining = (s["printDuration"] / s["progress"] - s["printDuration"]) if active and s["progress"] >= 0.01 else None
    step = {"printing": ("printing", 2, f"Druckt Schicht {s['layer']} von {s['layers']}", f"{int(s['progress'] * 100)} %"),
            "paused": ("printing", 2, "Pausiert", f"{int(s['progress'] * 100)} %"),
            "complete": ("done", 4, "Druck fertig", None), "standby": (None, None, "Bereit", None),
            "cancelled": (None, None, "Abgebrochen", None), "error": (None, None, "Fehler", s.get("message"))}[st]
    status = {
        "state": st, "stateText": STATE_TEXT[st], "isIdle": st in ("standby", "complete", "cancelled") or (st == "error" and not s.get("recovery")),
        "isActive": active, "stateMessage": s.get("message"), "fileName": s.get("file"),
        "progress": s["progress"], "printDuration": s["printDuration"], "remainingSeconds": remaining,
        "currentLayer": s["layer"], "totalLayers": s["layers"],
        "bed": {"temperature": s["bed"][0], "target": s["bed"][1]},
        "tools": [{"temperature": a, "target": b} for a, b in s["tools"]], "activeTool": 0 if active else None,
        "chamber": {"temperature": 31.0, "target": 0.0} if u1 else None,
        "fanPercent": 100.0 if active else 0.0, "auxFanPercent": 40.0 if u1 else None,
        "speedMode": s.get("speedMode"), "speedPercent": s.get("speed"), "lightOn": s.get("light"),
        "filaments": [], "filamentBox": None, "ace": None, "purifier": None,
        "firmware": "1.2.0" if u1 else "01.08.02.00", "needsAuthorization": s.get("auth"),
        "phase": {"step": step[0], "stepIndex": step[1], "title": step[2], "detail": step[3]},
        "recovery": s.get("recovery") if st in ("paused", "error") else None,
        # 0.2 (API.md 4.2)
        "z": round(0.2 * s["layer"], 2) if u1 and s["layer"] else None,
        "klippyState": ("shutdown" if st == "error" else "ready") if u1 else None,
        "klippyMessage": s.get("message") if u1 and st == "error" else None,
    }
    if u1:
        status["filaments"] = [
            {"present": True, "vendor": "Snapmaker", "type": "PETG", "subType": None, "color": "#FF6A13", "displayName": "Snapmaker PETG"},
            {"present": True, "vendor": "Generic", "type": "PLA", "subType": None, "color": "#F5F5F0", "displayName": "PLA weiß"},
            {"present": True, "vendor": None, "type": "PLA", "subType": None, "color": "#1E4FD8", "displayName": "PLA blau"},
            {"present": False, "vendor": None, "type": None, "subType": None, "color": None, "displayName": None}]
        status["ace"] = {"mode": "multi", "isMultiMode": True, "swapInProgress": False, "units": [
            {"index": 0, "model": "ACE Pro 2", "kind": None, "connected": True, "humidity": 31.0, "temperature": 28.0, "drying": False,
             "dryingTarget": None, "dryingRemainingMinutes": None,
             "slots": [{"index": 0, "present": True, "material": "PETG", "color": "#FF6A13"}, {"index": 1, "present": True, "material": "PLA", "color": "#F5F5F0"},
                       {"index": 2, "present": True, "material": None, "color": None}, {"index": 3, "present": False, "material": None, "color": None}]},
            {"index": 1, "model": "ACE Pro 2", "kind": None, "connected": False, "humidity": None, "temperature": None, "drying": False,
             "dryingTarget": None, "dryingRemainingMinutes": None, "slots": []}],
            "headSlots": [{"index": 0, "present": True, "material": "PETG", "color": "#FF6A13"}, {"index": 1, "present": True, "material": "PLA", "color": "#F5F5F0"}, None, None]}
        status["filamentBox"] = {"temperature": 28.0, "humidity": 31.0, "drying": False, "dryingTarget": None, "dryingRemainingMinutes": None, "activeSlot": None}
        status["purifier"] = {"mode": "Umluft (Filter)", "exhaustPercent": 0.0, "innerPercent": 60.0, "filterHours": 112.4}
    else:
        status["filaments"] = [
            {"present": True, "vendor": "Bambu", "type": "PLA", "subType": "Basic", "color": "#000000", "displayName": "Bambu PLA Basic"},
            {"present": True, "vendor": "Bambu", "type": "PETG", "subType": None, "color": "#2E8B57", "displayName": "PETG grün"},
            {"present": True, "vendor": None, "type": "TPU", "subType": None, "color": None, "displayName": "TPU"},
            {"present": False, "vendor": None, "type": None, "subType": None, "color": None, "displayName": None}]
        status["filamentBox"] = {"temperature": 25.0, "humidity": 22.0, "drying": False, "dryingTarget": None, "dryingRemainingMinutes": None, "activeSlot": 1}
    return status


def caps_for(p):
    if p["kind"] == "moonraker":
        return {"temperatures": True, "light": True, "speed": "percent", "files": True, "uploadOnly": True, "camera": "snapshot"}
    if p["kind"] == "anycubicLAN":
        return {"temperatures": True, "light": True, "speed": "modes", "files": False, "uploadOnly": True, "camera": "flv"}
    return {"temperatures": True, "light": True, "speed": "modes", "files": False, "uploadOnly": True, "camera": "snapshot"}


def state_for(pid):
    p = find(pid)
    online = W["online"].get(pid, False)
    return {"id": pid, "connecting": False, "online": online,
            "error": None if online else "Drucker nicht erreichbar: Zeitüberschreitung",
            "updatedAt": now(), "busy": W["busy"].get(pid), "capabilities": caps_for(p) if p else None,
            "status": status_for(pid) if online else None, "plans": plans_for(pid), "power": power_for(pid)}


def find(pid):
    return next((p for p in W["printers"] if p["id"] == pid), None)


def hello():
    with LOCK:
        return {"printers": W["printers"], "states": {p["id"]: state_for(p["id"]) for p in W["printers"]},
                "uploads": list(W["jobs"].values()), "lastLogId": W["log"][0]["id"] if W["log"] else 0, "serverTime": now(),
                "features": {"imports": list(W["imports"].values()), "sliceJobs": list(W["slices"].values()),
                             "shares": [share_json(sh) for sh in W["shares"].values()], "funnel": W["funnel"]}}


def broadcast(event, data):
    msg = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()
    with LOCK:
        for q in list(CLIENTS):
            try:
                q.put_nowait(msg)
            except queue.Full:  # slow client: drop it, the browser reconnects and gets hello again
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(None)


def push_state(pid):
    with LOCK:
        if find(pid):
            broadcast("state", state_for(pid))


def ticker():
    while True:
        time.sleep(1)
        with LOCK:
            W["frame"] += 1
            for pid, s in W["sim"].items():
                if s["state"] == "printing":
                    s["progress"] = min(0.999, s["progress"] + 0.0004)
                    s["printDuration"] += 1
                    s["layer"] = max(1, int(s["progress"] * s["layers"]))
                    s["tools"][0][0] = s["tools"][0][1] + math.sin(time.time() / 3) * 0.6
            pids = [p["id"] for p in W["printers"]]
        for pid in pids:
            push_state(pid)
        try:
            tick_v02()
        except (KeyError, RuntimeError) as err:  # scenario switched under our feet
            print("tick:", repr(err), flush=True)


# ---------------------------------------------------------------- camera picture (PNG, served as the snapshot)

def picture(n: int, w=640, hgt=360) -> bytes:
    rows = []
    x = int((math.sin(n / 3) + 1) / 2 * (w - 120)) + 40
    for y in range(hgt):
        g = 30 + y * 40 // hgt
        base = bytes((g, g + 4, g + 10)) * w
        if 250 <= y < 270:
            base = bytes((90, 90, 96)) * w
        elif 200 <= y < 250:
            part = bytes((255, 106, 19)) * 160
            base = base[:240 * 3] + part + base[400 * 3:]
        if 60 <= y < 100:
            block = bytes((220, 220, 225)) * 60
            base = base[:x * 3] + block + base[(x + 60) * 3:]
        rows.append(base)
    return png(w, hgt, rows)


def png(w: int, hgt: int, rows: list[bytes]) -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, hgt, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


PICTURES: dict[int, bytes] = {}


# ---------------------------------------------------------------- uploads

def file_name(name, plate):
    base = re.sub(r"\.(gcode|gco|g|3mf)$", "", name, flags=re.I)
    base = re.sub(r"[^A-Za-z0-9 ._()+\-äöüÄÖÜß]", "_", base)[:80]
    return f"{base}{f'_plate{plate}' if plate else ''}.gcode"


def model_problem(p, printer_model, model_id):
    pm = (printer_model or "").lower()
    if model_id and p["model"].startswith("bambu"):
        want = {"bambuP1S": "C12", "bambuA1": "N2S"}[p["model"]]
        if model_id != want:
            return f"Die 3MF-Datei ist für „Modell-ID {model_id}“ gesliced, nicht für den {p['modelName']}. Bitte in Bambu Studio für diesen Drucker neu slicen."
    if not pm:
        return None
    ok = {"snapmakerU1": "snapmaker" in pm and re.search(r"\bu1\b", pm), "kobraS1": "kobra s1" in pm,
          "bambuP1S": "bambu" in pm and "p1s" in pm, "bambuA1": "bambu" in pm and re.search(r"\ba1\b", pm) and "a1 mini" not in pm}[p["model"]]
    if ok:
        return None
    return (f"Die Datei wurde für „{printer_model}“ gesliced, nicht für den {p['modelName']}. Bitte für diesen Drucker neu slicen – "
            "sonst stimmen Startablauf und Bauraum nicht.")


def run_job(job_id):
    total = W["jobs"][job_id]["bytesTotal"] or 1
    sent = 0
    set_job(job_id, state="sending", text="An den Drucker senden … 0 %")
    while sent < total:
        time.sleep(0.25)
        job = W["jobs"].get(job_id)
        if not job or job["state"] == "cancelled":
            return
        sent = min(total, sent + max(total // 16, 1))
        pct = int(sent / total * 100)
        set_job(job_id, bytesSent=sent, progress=sent / total, text=f"An den Drucker senden … {pct} %")
    job = W["jobs"][job_id]
    pid = job["printerId"]
    if job["mode"] == "print":
        set_job(job_id, state="starting", text="Druck wird gestartet …")
        time.sleep(1.5)
        with LOCK:
            s = W["sim"].get(pid)
            if s:
                s.update(state="printing", progress=0.0, printDuration=0.0, layer=0, layers=150, file=job["printerFileName"], message=None, recovery=None)
        set_job(job_id, state="done", text=f"Druck gestartet: {job['printerFileName']}", finishedAt=now())
        log("info", f"Druck gestartet: {job['printerFileName']}", find(pid)["name"], pid)
    else:
        set_job(job_id, state="done", text=f"Hochgeladen: {job['printerFileName']}", finishedAt=now())
        log("info", f"Hochgeladen: {job['printerFileName']}", find(pid)["name"], pid)
    with LOCK:
        W["files"].insert(0, {"path": job["printerFileName"], "name": job["printerFileName"], "size": total, "modified": now()})
    push_state(pid)


def set_job(job_id, **kw):
    with LOCK:
        job = W["jobs"][job_id]
        job.update(kw)
        data = dict(job)
    broadcast("upload", data)


class ApiError(Exception):
    def __init__(self, status, code, message, title=None, field=None, details=None):
        super().__init__(message)
        self.status, self.body = status, {"error": {"code": code, "message": message, "title": title, "field": field, "details": details}}


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "mock"
    protocol_version = "HTTP/1.1"
    upload_kbps = 0

    def log_message(self, fmt, *args):
        if not self.path.startswith(("/api/events", "/api/printers/" + U1 + "/camera")):
            super().log_message(fmt, *args)

    def headers_common(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def reply(self, status, body=None, ctype="application/json; charset=utf-8", extra=None):
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode())
        self.send_response(status)
        self.headers_common()
        if status != 204:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if "Cache-Control" not in (extra or {}):
            self.send_header("Cache-Control", "no-store" if self.path.startswith("/api") else "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)

    def json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 64 * 1024:
            raise ApiError(413, "too_large", "Anfrage zu groß.")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ApiError(400, "invalid", "Ungültige Anfrage.")

    def guard(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise ApiError(421, "bad_host", "Unbekannte Adresse.")
        if self.command in ("POST", "PUT", "PATCH", "DELETE"):
            if self.headers.get("Origin") != f"http://{host}" or self.headers.get("X-MakerSlice") != "1":
                raise ApiError(403, "forbidden_origin", "Anfrage von einer fremden Seite abgelehnt.")

    def do_GET(self): self.dispatch()
    def do_POST(self): self.dispatch()
    def do_PUT(self): self.dispatch()
    def do_PATCH(self): self.dispatch()
    def do_DELETE(self): self.dispatch()
    def do_HEAD(self): self.dispatch()

    def version_string(self):
        return "live" if getattr(self, "viewer_mode", False) else super().version_string()

    def dispatch(self):
        self.viewer_mode = self.path.startswith("/live/")
        try:
            if self.viewer_mode:
                return viewer(self)
            self.guard()
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            path = url.path
            if path.startswith("/__mock/scenario"):
                scenario(q.get("name", "many"), q)
                return self.reply(200, {"ok": True})
            if path.startswith("/api/"):
                return self.api(path, q)
            return self.static(path)
        except ApiError as e:
            self.reply(e.status, e.body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def static(self, path):
        if self.command not in ("GET", "HEAD"):
            raise ApiError(404, "not_found", "Nicht gefunden.")
        alias = {"/": "index.html", "/manifest.webmanifest": "manifest.webmanifest", "/apple-touch-icon.png": "icons/apple-touch-icon.png",
                 "/favicon.ico": "icons/icon-192.png"}
        # API.md 19.6: exactly these two files of web/live/ are also served by the hub.
        live = {"/static/live/preview3d.js": LIVE / "preview3d.js", "/static/live/three.module.min.js": LIVE / "vendor" / "three.module.min.js"}
        if path in live:
            return self.reply(200, live[path].read_bytes(), TYPES[".js"])
        rel = alias.get(path) or (unquote(path[len("/static/"):]) if path.startswith("/static/") else None)
        if rel is None:
            raise ApiError(404, "not_found", "Nicht gefunden.")
        target = (STATIC / rel).resolve()
        if not target.is_relative_to(STATIC.resolve()) or not target.is_file():
            raise ApiError(404, "not_found", "Nicht gefunden.")
        self.reply(200, target.read_bytes(), TYPES.get(target.suffix, "application/octet-stream"))

    # ------------------------------------------------------------ API

    def api(self, path, q):
        m, parts = self.command, path.split("/")[2:]
        if path == "/api/session" and m == "GET":
            return self.reply(200, SESSION)
        if path == "/api/events" and m == "GET":
            return self.events()
        if path == "/api/printers" and m == "GET":
            return self.reply(200, hello() | {})
        if path == "/api/printers" and m == "POST":
            return self.save_printer(None, self.json_body())
        if path == "/api/printers/test" and m == "POST":
            body = self.json_body()
            if str(body.get("host", "")).startswith("192.168."):
                return self.reply(200, {"ok": True, "state": "standby", "stateText": "Bereit", "firmware": "1.2.0",
                                        "message": "Verbunden – Status: Bereit, Firmware 1.2.0"})
            time.sleep(0.8)
            return self.reply(200, {"ok": False, "message": "Drucker nicht erreichbar: Zeitüberschreitung"})
        if parts[0] == "printers" and len(parts) >= 2:
            pid = parts[1]
            p = find(pid)
            if not p:
                raise ApiError(404, "not_found", "Drucker nicht gefunden.")
            rest = parts[2:]
            if not rest and m == "GET":
                return self.reply(200, {"printer": p, "state": state_for(pid)})
            if not rest and m == "PUT":
                return self.save_printer(p, self.json_body())
            if not rest and m == "DELETE":
                with LOCK:
                    W["printers"].remove(p)
                broadcast("printers", {"printers": W["printers"]})
                return self.reply(204)
            if rest == ["state"]:
                return self.reply(200, {"state": state_for(pid)})
            if rest == ["refresh"] and m == "POST":
                time.sleep(0.6)
                return self.reply(200, {"state": state_for(pid)})
            if rest == ["command"] and m == "POST":
                return self.command_(p, self.json_body())
            if rest == ["startPlan", "preview"] and m == "POST":
                return self.reply(200, start_preview(self.json_body()))
            if rest == ["files"] and m == "GET":
                if p["kind"] != "moonraker":
                    raise ApiError(409, "unsupported", "Dieser Drucker zeigt seine Dateien nicht an.")
                time.sleep(0.3)
                return self.reply(200, {"files": W["files"], "total": len(W["files"])})
            if rest == ["camera.jpg"]:
                return self.camera(p)
            if rest == ["plateCheck"] and m == "GET":    # Kamera-Wächter (API.md 18.4): the mock's plate is always empty
                return self.reply(200, {"warnings": []})
        if path == "/api/uploads/check" and m == "POST":
            return self.reply(200, self.check(self.json_body()))
        if path == "/api/uploads" and m == "POST":
            return self.upload(q)
        if path == "/api/uploads" and m == "GET":
            return self.reply(200, {"jobs": list(W["jobs"].values())})
        if parts[0] == "uploads" and len(parts) >= 2:
            job = W["jobs"].get(parts[1])
            if not job:
                raise ApiError(404, "not_found", "Upload nicht gefunden.")
            if len(parts) == 2 and m == "GET":
                return self.reply(200, {"job": job})
            if len(parts) == 2 and m == "DELETE":
                if job["state"] in ("queued", "sending", "needsPlate"):
                    set_job(job["id"], state="cancelled", text="Senden abgebrochen.", finishedAt=now())
                return self.reply(200, {"job": W["jobs"][job["id"]]})
            if parts[2:] == ["plate"] and m == "POST":
                body = self.json_body()
                plate = int(body.get("plate") or 0)
                set_job(job["id"], plate=plate, mode=body.get("mode", "upload"), state="queued", text="Wartet …",
                        printerFileName=file_name(job["sourceName"], plate))
                threading.Thread(target=run_job, args=(job["id"],), daemon=True).start()
                return self.reply(200, {"job": W["jobs"][job["id"]]})
            if len(parts) == 4 and parts[2] == "plates" and m == "GET":
                return self.reply(200, picture(int(parts[3].split(".")[0]) * 7, 96, 96), "image/png")
        if path == "/api/log" and m == "GET":
            entries = [e for e in W["log"] if (not q.get("printer") or e["printerId"] == q["printer"])
                       and (q.get("minLevel") != "warning" or e["level"] != "info")][: int(q.get("limit", 500))]
            return self.reply(200, {"entries": entries})
        if path == "/api/log" and m == "DELETE":
            with LOCK:
                W["log"].clear()
            broadcast("logCleared", {})
            return self.reply(204)
        if path == "/api/log.txt" and m == "GET":
            lines = [f"{time.strftime('%d.%m.%Y %H:%M:%S', time.localtime(e['time']))}  {e['level']}  {e['source']}  {e['message']}" for e in W["log"]]
            return self.reply(200, "\n".join(lines).encode(), "text/plain; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="makerslice-protokoll.txt"'})
        for part in (api_discover, api_library, api_account, api_cloud, api_share, api_alerts, api_preview, api_energy):
            if part(self, m, path, parts, q):
                return None
        raise ApiError(404, "not_found", "Nicht gefunden.")

    def events(self):
        q: queue.Queue = queue.Queue(maxsize=64)
        with LOCK:
            CLIENTS.append(q)
            while len(CLIENTS) > 8:
                CLIENTS.pop(0).put_nowait(None)
        self.send_response(200)
        self.headers_common()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.write(f"event: hello\ndata: {json.dumps(hello(), ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    msg = b": ping\n\n"
                if msg is None:
                    break
                self.wfile.write(msg)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with LOCK:
                if q in CLIENTS:
                    CLIENTS.remove(q)
            self.close_connection = True

    def camera(self, p):
        caps = caps_for(p)
        if caps["camera"] != "snapshot":
            raise ApiError(409, "unsupported", "Dieser Drucker liefert keine Einzelbilder.")
        if not W["online"].get(p["id"]):
            raise ApiError(503, "camera_unavailable", "Die Kamera liefert kein Bild. Läuft der Drucker und ist er erreichbar?")
        n = W["frame"] // 2
        etag = f'"{n}"'
        if self.headers.get("If-None-Match") == etag:
            return self.reply(304)
        if n not in PICTURES:
            PICTURES.clear()
            PICTURES[n] = picture(n)
        return self.reply(200, PICTURES[n], "image/png", {"ETag": etag, "X-Frame-Time": str(now())})

    def save_printer(self, existing, b):
        host = str(b.get("host") or "").strip()
        if not host:
            raise ApiError(400, "invalid", "Bitte eine IP-Adresse eintragen.", field="host")
        model, kind = b.get("model"), b.get("kind")
        if model not in MODEL_NAMES:
            raise ApiError(400, "invalid", "Unbekanntes Modell.", field="model")
        serial = (b.get("serial") or "").upper() or None
        if kind == "bambuLAN" and (not serial or not re.fullmatch(r"[0-9A-Z]{15}", serial)):
            raise ApiError(400, "invalid", "Die Seriennummer hat 15 Zeichen (Typenschild).", field="serial")
        has_secret = existing["hasSecret"] if existing else False
        if "apiKey" in b:
            has_secret = b["apiKey"] is not None and b["apiKey"] != ""
        if kind == "bambuLAN" and not has_secret:
            raise ApiError(400, "invalid", "Bitte den Zugangscode vom Drucker-Display eintragen.", field="apiKey")
        name = str(b.get("name") or "").strip() or MODEL_NAMES[model]
        with LOCK:
            if existing:
                existing.update(printer(existing["id"], name, host, model, kind, serial if kind == "bambuLAN" else None, has_secret))
                p = existing
            else:
                p = printer(str(uuid.uuid4()).upper(), name, host, model, kind, serial if kind == "bambuLAN" else None, has_secret)
                W["printers"].append(p)
                W["online"][p["id"]] = host.startswith("192.168.")
                if W["online"][p["id"]]:
                    W["sim"][p["id"]] = sim_u1("standby") | {"progress": 0.0, "file": None, "layers": 0, "layer": 0}
        broadcast("printers", {"printers": W["printers"]})
        push_state(p["id"])
        return self.reply(200 if existing else 201, {"printer": p, "state": state_for(p["id"])})

    def command_(self, p, b):
        pid = p["id"]
        if b.get("command") in ("plan", "planCancel"):
            return self.reply(200, plan_command(p, b))
        if W["busy"].get(pid):
            raise ApiError(409, "command_running", "Es läuft schon ein Befehl für diesen Drucker.")
        s = W["sim"].get(pid)
        if not W["online"].get(pid) or not s:
            raise ApiError(502, "unreachable", "Drucker nicht erreichbar: Zeitüberschreitung")
        c = b.get("command")
        verbs = {"pause": "Pausieren", "resume": "Fortsetzen", "cancel": "Abbrechen", "heatersOff": "Heizungen aus", "preheat": "Vorheizen",
                 "light": "Licht schalten", "speedMode": "Tempo ändern", "speedPercent": "Tempo ändern", "startFile": "Drucken",
                 "setTemperature": "Bett heizen" if b.get("heater") == "bed" else "Düse heizen"}
        verb = verbs.get(c)
        if not verb:
            raise ApiError(400, "invalid", "Ungültige Anfrage.", field="command")
        active = s["state"] in ("printing", "paused")
        title = f"{verb} fehlgeschlagen"
        if c in ("cancel", "heatersOff", "startFile") and b.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.", title=title)
        W["busy"][pid] = verb
        push_state(pid)
        time.sleep(0.7)
        try:
            if c == "pause":
                if s["state"] != "printing":
                    raise ApiError(409, "not_allowed_now", "Nur während eines Drucks möglich.", title=title)
                s["state"], text = "paused", "Druck pausiert"
            elif c == "resume":
                s.update(state="printing", message=None, recovery=None)
                text = "Druck fortgesetzt"
            elif c == "cancel":
                s.update(state="cancelled", message=None, recovery=None)
                text = "Druck abgebrochen"
            elif c == "setTemperature":
                lim = SESSION["limits"]["temperature"]["bed" if b.get("heater") == "bed" else "tool"]
                lo = lim["minWhilePrinting"] if active else lim["min"]
                t = b.get("target")
                if not isinstance(t, int) or not lo <= t <= lim["max"]:
                    raise ApiError(422, "out_of_range", f"Erlaubt: {lo}–{lim['max']} °C.", title=title, field="target")
                if b.get("heater") == "bed":
                    s["bed"][1] = float(t)
                    text = f"Bett auf {t} °C" if t else "Bett aus"
                else:
                    s["tools"][int(b.get("tool", 0))][1] = float(t)
                    text = f"Düse T{int(b.get('tool', 0)) + 1} auf {t} °C"
            elif c == "heatersOff":
                if active:
                    raise ApiError(409, "not_allowed_now", "Während eines Drucks nicht möglich.", title=title)
                s["bed"][1] = 0.0
                for tl in s["tools"]:
                    tl[1] = 0.0
                text = "Heizungen aus"
            elif c == "preheat":
                pre = next(x for x in SESSION["preheat"] if x["material"] == b.get("material"))
                s["bed"][1], s["tools"][0][1] = float(pre["bed"]), float(pre["tool"])
                text = f"Vorheizen {pre['material']}"
            elif c == "light":
                s["light"] = bool(b.get("on"))
                text = "Licht an" if s["light"] else "Licht aus"
            elif c == "speedPercent":
                s["speed"] = float(b["percent"])
                text = f"Tempo {b['percent']} %"
            elif c == "speedMode":
                s["speedMode"] = int(b["mode"])
                text = f"Tempo {SESSION['limits']['speedModes'][s['speedMode']]}"
            elif c == "startFile":
                if active:
                    raise ApiError(409, "not_allowed_now", "Während eines Drucks nicht möglich.", title=title)
                s.update(state="printing", progress=0.0, printDuration=0.0, layer=0, layers=120, file=b.get("path"), message=None, recovery=None)
                text = f"Druck gestartet: {b.get('path')}"
            log("info", text, p["name"], pid)
        except ApiError as e:
            log("error", f"{verb} fehlgeschlagen: {e.body['error']['message']}", p["name"], pid)
            raise
        finally:
            W["busy"].pop(pid, None)
            push_state(pid)
        return self.reply(200, {"ok": True, "state": state_for(pid)})

    def check(self, b):
        p = find(b.get("printerId") or "")
        if not p:
            raise ApiError(404, "not_found", "Drucker nicht gefunden.")
        name = str(b.get("name") or "")
        if not re.search(r"\.(gcode|gco|g|3mf)$", name, re.I):
            raise ApiError(415, "not_gcode", f"„{name}“ ist kein G-Code. Bitte im Slicer slicen und als G-Code oder geslictes 3MF exportieren.")
        if int(b.get("size") or 0) > MAX_UPLOAD:
            raise ApiError(413, "too_large", f"„{name}“ ist zu groß (höchstens 512 MB).")
        problem = model_problem(p, b.get("printerModel"), b.get("modelId"))
        if problem:
            raise ApiError(422, "wrong_printer_model", problem, title="Falscher Drucker")
        if any(j["printerId"] == p["id"] and j["state"] in ("queued", "sending", "starting") for j in W["jobs"].values()):
            raise ApiError(409, "upload_running", "Es wird schon eine Datei an diesen Drucker gesendet.")
        s = W["sim"].get(p["id"])
        can_print = bool(W["online"].get(p["id"]) and s and s["state"] not in ("printing", "paused"))
        if b.get("mode") == "print" and not can_print:
            raise ApiError(409, "printer_busy", "Der Drucker druckt gerade. Die Datei kann nur hochgeladen werden.")
        return {"ok": True, "printerFileName": file_name(name, b.get("plate")), "canPrint": can_print}

    def upload(self, q):
        p = find(q.get("printer", ""))
        if not p:
            raise ApiError(404, "not_found", "Drucker nicht gefunden.")
        mode = q.get("mode", "upload")
        if mode == "print" and q.get("confirm") != "1":
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
        length = int(self.headers.get("Content-Length") or -1)
        if length < 0:
            raise ApiError(411, "invalid", "Content-Length fehlt.")
        if length > MAX_UPLOAD:
            raise ApiError(413, "too_large", "Die Datei ist zu groß (höchstens 512 MB).")
        dec = zlib.decompressobj(31) if q.get("encoding") == "gzip" else None
        got = out = 0
        head = b""
        t0 = time.time()
        while got < length:
            chunk = self.rfile.read(min(65536, length - got))
            if not chunk:
                break
            got += len(chunk)
            data = dec.decompress(chunk) if dec else chunk
            out += len(data)
            if len(head) < 4:
                head += data[:4]
            if out > MAX_UPLOAD:
                raise ApiError(413, "too_large", "Die Datei ist zu groß (höchstens 512 MB).")
            if self.upload_kbps:
                lag = got / (self.upload_kbps * 1024) - (time.time() - t0)
                if lag > 0:
                    time.sleep(lag)
        if got < length or (dec and not dec.eof):
            raise ApiError(400, "invalid", "Die Datei kam unvollständig an. Bitte erneut senden.")
        ftype = q.get("type", "gcode")
        if ftype == "gcode" and head.startswith(b"PK\x03\x04"):
            raise ApiError(415, "not_gcode", f"„{q.get('name')}“ ist kein G-Code. Bitte im Slicer slicen und als G-Code oder geslictes 3MF exportieren.")
        plate = int(q["plate"]) if q.get("plate") else None
        job_id = "u" + uuid.uuid4().hex[:16]
        job = {"id": job_id, "printerId": p["id"], "printerName": p["name"], "sourceName": q.get("name"),
               "printerFileName": file_name(q.get("name", "Datei"), plate), "plate": plate, "mode": mode, "state": "queued",
               "bytesTotal": out, "bytesSent": 0, "progress": 0.0, "text": "Wartet …", "error": None, "createdAt": now(), "finishedAt": None}
        print(f"upload {q.get('name')!r}: body {got} bytes, content {out} bytes ({q.get('encoding')}, {ftype}, plate {plate})", flush=True)
        with LOCK:
            W["jobs"][job_id] = job
        if ftype == "3mf" and plate is None:
            set_job(job_id, state="needsPlate", text="Platte wählen …")
            plates = [{"index": i, "hasGcode": i != 3, "seconds": 4800 * i if i != 3 else None, "filaments": ["PLA", "PETG"][: i] if i != 3 else [],
                       "printerModel": p["modelName"], "modelId": None, "thumbnail": f"/api/uploads/{job_id}/plates/{i}.png", "problem": None}
                      for i in (1, 2, 3)]
            raise ApiError(409, "plate_required", "Das Projekt hat 3 Platten. Bitte eine wählen.", details={"jobId": job_id, "plates": plates})
        threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
        return self.reply(201, {"job": job})


# ================================================================ 0.2 (API.md 13–19)

OPTS = {"slice_seconds": 12.0, "preview_bin": None}
GIB = 1 << 30
DAY = 86400


def _portals():
    """The portal list of the server (discover/portals.py, loaded without importing the server package)."""
    path = Path(__file__).resolve().parent.parent / "server" / "makerslice_web" / "discover" / "portals.py"
    try:
        spec = importlib.util.spec_from_file_location("mock_portals", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.grouped()
    except Exception:  # noqa: BLE001 – the mock must start anyway
        return [{"id": "popular", "title": "Beliebt", "items": [
            {"name": "Printables", "url": "https://www.printables.com/", "icon": "printer", "forModel": None,
             "note": "Prusa – große Community, Downloads ohne Konto."}]}]


ALERT_GROUPS = [
    {"id": "failures", "name": "Fehler und Abbruch", "detail": "Druckfehler, Abbruch, Not-Aus, Klipper aus, Drucker nicht erreichbar, Kamera-Verdacht auf Fehldruck"},
    {"id": "pauses", "name": "Pause und Filament", "detail": "Unerwartete Pause, Filament leer oder verheddert, multiACE-Fehler"},
    {"id": "watch", "name": "Stillstand und Temperatur", "detail": "15 Minuten kein Fortschritt, Kamerabild steht still, Düse oder Bett weicht ab"},
    {"id": "finished", "name": "Druck fertig", "detail": "Wenn ein Druck fertig ist"}]
CLOUD = {
    "printers": ["snapmakerU1", "kobraS1"], "maxModelBytes": 78643200,
    "qualities": [{"id": "draft", "name": "Schnell", "layerHeight": 0.28, "hint": "Schnell: kürzere Druckzeit, sichtbare Schichten."},
                  {"id": "standard", "name": "Standard", "layerHeight": 0.2, "hint": "Standard: gute Balance aus Zeit und Aussehen."},
                  {"id": "fine", "name": "Fein", "layerHeight": 0.12, "hint": "Fein: glatte Oberfläche, dauert deutlich länger."}],
    "infillPatterns": [{"id": "lines", "name": "Linien"}, {"id": "grid", "name": "Gitter"}, {"id": "triangles", "name": "Dreiecke"},
                       {"id": "cubic", "name": "Kubisch"}, {"id": "gyroid", "name": "Gyroid"}],
    "supports": [{"id": "off", "name": "Aus"}, {"id": "buildPlateOnly", "name": "Nur vom Druckbett"}, {"id": "everywhere", "name": "Überall"}],
    "plateTypes": [{"id": "Textured PEI Plate", "name": "Strukturierte PEI-Platte"}, {"id": "High Temp Plate", "name": "Glatte PEI-Platte"},
                   {"id": "Cool Plate", "name": "Cool Plate (glatt, kalt)"}, {"id": "Engineering Plate", "name": "Engineering Plate"}],
    "materials": ["PLA", "PETG", "ABS", "ASA", "TPU", "PLA-CF", "PETG-CF", "PA"],
    "wallLoops": {"min": 1, "max": 10}, "infill": {"min": 0, "max": 100, "step": 5},
    "defaults": {"quality": "standard", "wallLoops": 2, "infillDensity": 15, "infillPattern": "grid", "support": "off", "brim": False,
                 "plateType": "Textured PEI Plate"}}
SESSION["features"] = {
    "discover": {"sources": [{"id": "all", "name": "Alle"}, {"id": "makerWorld", "name": "MakerWorld"}, {"id": "printables", "name": "Printables"}],
                 "orders": [{"id": "relevance", "name": "Relevanz"}, {"id": "popular", "name": "Beliebt"}, {"id": "newest", "name": "Neu"},
                            {"id": "rating", "name": "Bewertung"}],
                 "defaultOrder": "popular", "pageSize": 30, "portals": _portals()},
    "library": {"maxBytes": 2 * GIB, "maxFileBytes": MAX_UPLOAD, "extensions": [".stl", ".3mf", ".obj", ".gcode", ".gco", ".g"]},
    "cloud": CLOUD,
    "share": {"maxViewers": 3, "endGraceSeconds": 3600, "maxLifetimeSeconds": 172800, "publicOrigin": "https://netzpi.taild99820.ts.net:8443"},
    "alerts": {"groups": ALERT_GROUPS},
    "preview": {"maxSegments": 300000},
}
SOURCE_NAMES = {"upload": "Hochgeladen", "printables": "Printables", "makerWorld": "MakerWorld", "cloud": "OrcaSlicer (Cloud)"}


def hex16(prefix: str) -> str:
    return prefix + secrets.token_hex(8)


def fmt_size(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".replace(".", ",") + " MB"
    return f"{n // 1000} KB" if n >= 1000 else f"{n} B"


def part_of(done: int, total: int) -> str:
    if total >= 1_000_000:
        return f"{done / 1_000_000:.1f}".replace(".", ",") + f" von {fmt_size(total)}"
    return f"{done // 1000} von {fmt_size(total)}" if total >= 1000 else f"{done} von {fmt_size(total)}"


def fmt_duration(s: float) -> str:
    t = round(s)
    h, m = t // 3600, (t % 3600) // 60
    return f"{h} h {m} min" if h else f"{max(m, 0)} min"


def body_of(h: "Handler") -> dict:
    b = h.json_body()
    if not isinstance(b, dict):
        raise ApiError(400, "invalid", "Ungültige Anfrage.")
    return b


# ---------------------------------------------------------------- generated pictures (never fetched from the internet)

ART: dict[tuple, bytes] = {}


def art(seed: str, w: int, hgt: int) -> bytes:
    """A small 'product photo' of a printed part on a plate, deterministic for the seed."""
    key = (seed, w, hgt)
    if key in ART:
        return ART[key]
    d = hashlib.sha256(seed.encode()).digest()
    hue, shape = d[0] / 255, d[1] % 4

    def rgb(hh, s, li):
        r, g, b = colorsys.hls_to_rgb(hh % 1, li, s)
        return bytes((int(r * 255), int(g * 255), int(b * 255)))
    top, bottom = colorsys.hls_to_rgb(hue, .93, .35), colorsys.hls_to_rgb(hue, .80, .30)
    shades = [rgb(hue + .45, .62, li) for li in (.68, .56, .42)]
    plate_y, cx = int(hgt * .80), w // 2
    rows = []
    for y in range(hgt):
        t = y / max(1, hgt - 1)
        if y >= plate_y:
            c = bytes((92, 94, 100)) if y < plate_y + 3 else bytes((56, 58, 64))
        else:
            c = bytes(int(255 * (a + (b - a) * t)) for a, b in zip(top, bottom))
        row = bytearray(c * w)
        for x0, x1 in _spans(shape, y, w, hgt, plate_y, cx):
            x0, x1 = max(0, int(x0)), min(w, int(x1))
            if x1 - x0 < 3:
                continue
            a, b = x0 + (x1 - x0) // 4, x1 - (x1 - x0) // 4
            row[x0 * 3:a * 3] = shades[0] * (a - x0)
            row[a * 3:b * 3] = shades[1] * (b - a)
            row[b * 3:x1 * 3] = shades[2] * (x1 - b)
        rows.append(bytes(row))
    data = png(w, hgt, rows)
    if len(ART) > 300:
        ART.clear()
    ART[key] = data
    return data


def _spans(shape, y, w, hgt, plate_y, cx):
    base = plate_y + int(hgt * .03)

    def f(top):
        return (y - top) / max(1, base - top) if top <= y < base else None
    if shape == 0:      # vase
        v = f(int(hgt * .16))
        return [] if v is None else [(cx - w * (.09 + .09 * math.sin(math.pi * v * .9 + .3)), cx + w * (.09 + .09 * math.sin(math.pi * v * .9 + .3)))]
    if shape == 1:      # box with rounded top
        v = f(int(hgt * .40))
        if v is None:
            return []
        k = math.sqrt(max(0.0, 1 - ((.12 - v) / .12) ** 2)) if v < .12 else 1.0
        return [(cx - w * .25 * (0.8 + .2 * k), cx + w * .25 * (0.8 + .2 * k))]
    if shape == 2:      # stand / wedge
        v = f(int(hgt * .22))
        return [] if v is None else [(cx - w * (.05 + .25 * v), cx + w * (.05 + .25 * v))]
    out = []            # two cylinders
    if f(int(hgt * .30)) is not None:
        out.append((cx - w * .24, cx - w * .06))
    if f(int(hgt * .48)) is not None:
        out.append((cx + w * .05, cx + w * .20))
    return out


# ---------------------------------------------------------------- A Entdecken (API.md 14)

MW_BASE = [("1139210", "NEW A1 & A1 Mini Cable Spring (Holder)", "HugoWhite", 4027, 20446, 280),
           ("1509676", "Easy Cable Winder", "KL Worx", 8226, 32105, 170), ("2227259", "LOOP - a decent cable organizer", "Tt", 3419, 10623, 18),
           ("1003508", "Universal Cable Holder", "VC_design", 3040, 25539, 320), ("1775885", "Strong cable clips", "AndresMakes", 4703, 20425, 80)]
PR_BASE = [("359285", "KLAMMA - Locking Cable Clip", "FH", 17191, 42969, 900), ("424351", "KLIPPT - Locking Cable Clip", "FH", 3646, 12079, 700),
           ("122378", "Cable organizer / cable clip", "M3D", 1229, 10442, 1500), ("135542", "Cable Clip", "Pavel", 491, 5211, 1300)]
GENERIC = ["Spiralvase Welle", "Schraubendreher-Halter", "Headphone Stand", "Planter with drainage", "Filament spool holder",
           "Desk organizer modular", "Phone stand adjustable", "Hook for IKEA Skadis", "Raspberry Pi 5 Case", "Calibration Cube 20 mm",
           "Gridfinity Bin 2x3", "Lamp shade Voronoi", "Dice tower", "Key holder magnetic", "Coaster set hexagon", "Pen holder",
           "Tablet stand foldable", "Drawer handle", "Sink strainer", "Shelf bracket", "Bag clip", "Plant label", "Cable chain",
           "Wall mount for headphones", "Toothbrush holder", "Spice rack", "Ableton Move Stand", "Soap dish", "Garden hose guide"]


def _catalog(source: str) -> list[dict]:
    base = MW_BASE if source == "makerWorld" else PR_BASE
    out = []
    for i, (mid, title, author, likes, downloads, age) in enumerate(base):
        out.append({"id": mid, "title": title, "author": author, "likes": likes, "downloads": downloads, "age": age, "pos": i})
    start = 1_400_000 if source == "makerWorld" else 610_000
    authors = ["Makerlab", "Werkbank3D", "printfreund", "Studio Nord", "LayerLiebe", "mk3d", "Juna", "Tobi_prints"]
    for i in range(75 - len(out)):
        name = GENERIC[i % len(GENERIC)] + ("" if i < len(GENERIC) else f" v{i // len(GENERIC) + 1}")
        likes = (i * 7919 + (31 if source == "printables" else 17)) % 3800 + 40
        out.append({"id": str(start + i * 37), "title": name, "author": authors[i % len(authors)], "likes": likes,
                    "downloads": likes * 3 + i * 11, "age": (i * 23) % 400 + 1, "pos": len(out)})
    return out


CATALOG = {"makerWorld": _catalog("makerWorld"), "printables": _catalog("printables")}


def _img(source, mid, w, n=0):
    src = (f"https://makerworld.bblmw.com/makerworld/model/mock{mid}/design/p{n}.png" if source == "makerWorld"
           else f"https://media.printables.com/media/prints/{mid}/images/p{n}.png")
    return f"/api/img?src={quote(src, safe='')}&w={w}"


def _page_url(source, m):
    if source == "makerWorld":
        return f"https://makerworld.com/de/models/{m['id']}"
    return f"https://www.printables.com/model/{m['id']}-{re.sub(r'[^a-z0-9]+', '-', m['title'].lower()).strip('-')}"


def _result(source, m):
    return {"source": source, "id": m["id"], "title": m["title"], "author": m["author"], "image": _img(source, m["id"], 400),
            "likes": m["likes"], "downloads": m["downloads"], "pageUrl": _page_url(source, m)}


def _find_model(source, mid):
    return next((m for m in CATALOG.get(source, []) if m["id"] == mid), None)


def discover_search(q: dict) -> dict:
    text = (q.get("q") or "").strip()[:100]
    source, order, page = q.get("source", "all"), q.get("order", "popular"), max(0, int(q.get("page") or 0))
    if source not in ("all", "makerWorld", "printables") or order not in ("relevance", "popular", "newest", "rating"):
        raise ApiError(400, "invalid", "Ungültige Anfrage.", field="source")
    if text.lower() == "nichts":
        return {"results": [], "notes": [], "more": False}
    time.sleep(0.35)
    lists, notes, more = {}, [], False
    for src in (["makerWorld", "printables"] if source == "all" else [source]):
        if src == "makerWorld" and "fehler" in text.lower():
            notes.append("MakerWorld: MakerWorld antwortet nicht wie erwartet (HTTP 503).")
            continue
        items = CATALOG[src]
        if text:
            hit = [m for m in items if text.lower() in m["title"].lower()]
            items = hit or [dict(m, title=f"{text.title()} – {m['title']}") for m in items[:40]]
        key = {"relevance": lambda m: m["pos"], "popular": lambda m: -m["downloads"], "newest": lambda m: m["age"],
               "rating": lambda m: -m["likes"]}[order if text or order != "relevance" else "popular"]
        items = sorted(items, key=key)
        chunk = items[page * 30:(page + 1) * 30]
        more = more or len(chunk) == 30 and len(items) > (page + 1) * 30
        lists[src] = [_result(src, m) for m in chunk]
    a, b = lists.get("makerWorld", []), lists.get("printables", [])
    mixed = [x for pair in zip(a, b) for x in pair] + a[len(b):] + b[len(a):]
    return {"results": mixed, "notes": notes, "more": more}


MW_LICENSE = ("You shall not share, sub-license, sell, rent, host, transfer, or distribute in any way the digital or 3D printed "
              "versions of this object, nor any other derivative work of this object in its digital or physical format. You may "
              "not use this object for commercial purposes. You may print it for your own personal use.")


def discover_detail(source: str, mid: str) -> dict:
    m = _find_model(source, mid)
    if not m:
        raise ApiError(404, "not_found", "Nicht gefunden.")
    time.sleep(0.4)
    desc = (f"{m['title']}\n\nDruckt ohne Stützen in etwa einer Stunde. Getestet mit PLA und PETG, 0,2 mm Schichthöhe, "
            "2 Wände und 15 % Füllung.\n\n• Passt auf Kabel bis 8 mm\n• Federt dank der Wellenform\n• Lässt sich ohne Werkzeug öffnen\n\n"
            "Viel Spaß beim Drucken! Über ein Foto vom fertigen Druck freue ich mich.")
    detail = {"source": source, "id": m["id"], "title": m["title"], "author": m["author"], "description": desc,
              "images": [_img(source, m["id"], 800, n) for n in range(4)], "likes": m["likes"], "downloads": m["downloads"],
              "pageUrl": _page_url(source, m), "paid": False, "note": None, "profiles": [], "files": []}
    if source == "makerWorld":
        base = int(m["id"])
        detail["license"] = {"name": "Standard Digital File License", "text": MW_LICENSE}
        detail["profiles"] = [
            {"id": str(base + 2053), "title": "P1S 0.4 nozzle – Standard", "isDefault": True, "image": _img(source, m["id"], 200, 1),
             "seconds": 5400, "plates": 1, "grams": 18.2, "materials": ["PLA #DDE5ED"], "printerName": "P1S", "size": 845_112, "needAms": False},
            {"id": str(base + 2054), "title": "A1 & A1 Mini - 3 Sizes", "isDefault": False, "image": _img(source, m["id"], 200, 2),
             "seconds": 6456, "plates": 3, "grams": 26.0, "materials": ["PLA #DDE5ED"], "printerName": "A1", "size": 1_145_499, "needAms": False},
            {"id": str(base + 2055), "title": "Mehrfarbig mit AMS (weiß/blau)", "isDefault": False, "image": _img(source, m["id"], 200, 3),
             "seconds": 9900, "plates": 2, "grams": 41.5, "materials": ["PLA #FFFFFF", "PLA #1E4FD8"], "printerName": "X1C",
             "size": 2_312_004, "needAms": True}]
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", m["title"].lower()).strip("-")[:40]
        detail["license"] = {"name": "Creative Commons — Attribution — Share Alike", "text": None}
        detail["files"] = [
            {"id": str(int(m["id"]) * 10 + 1), "name": f"{slug}-medium-ribbed.stl", "size": 607_884, "format": "stl", "fileType": "stl", "printable": True},
            {"id": str(int(m["id"]) * 10 + 2), "name": f"{slug}-small.stl", "size": 412_300, "format": "stl", "fileType": "stl", "printable": True},
            {"id": str(int(m["id"]) * 10 + 3), "name": f"{slug}-set.3mf", "size": 1_820_445, "format": "3mf", "fileType": "stl", "printable": True},
            {"id": str(int(m["id"]) * 10 + 4), "name": f"{slug}_0.2mm_PETG_MK4.gcode", "size": 2_904_118, "format": "gcode", "fileType": "gcode", "printable": True},
            {"id": str(int(m["id"]) * 10 + 5), "name": f"{slug}-source.f3d", "size": 951_000, "format": "f3d", "fileType": "stl", "printable": False}]
    return detail


def api_discover(h: "Handler", m, path, parts, q) -> bool:
    if path == "/api/discover/search" and m == "GET":
        h.reply(200, discover_search(q))
        return True
    if len(parts) == 4 and parts[:2] == ["discover", "models"] and m == "GET":
        if parts[2] not in ("makerWorld", "printables") or not re.fullmatch(r"[0-9]{1,12}", parts[3]):
            raise ApiError(404, "not_found", "Nicht gefunden.")
        h.reply(200, {"model": discover_detail(parts[2], parts[3])})
        return True
    if path == "/api/img" and m in ("GET", "HEAD"):
        src = q.get("src", "")
        host = urlsplit(src).hostname or ""
        if not src.startswith("https://") or host not in ("makerworld.bblmw.com", "public-cdn.bblmw.com", "media.printables.com"):
            raise ApiError(404, "not_found", "Nicht gefunden.")
        w = int(q.get("w") or 400) if (q.get("w") or "400") in ("200", "400", "800") else 400
        data = art(src, w, w * 3 // 4)
        etag = '"' + hashlib.sha256(data).hexdigest()[:16] + '"'
        if h.headers.get("If-None-Match") == etag:
            h.reply(304, extra={"Cache-Control": "private, max-age=86400"})
        else:
            h.reply(200, data, "image/png", {"Cache-Control": "private, max-age=86400", "ETag": etag})
        return True
    return False


# ---------------------------------------------------------------- B Bibliothek, Import, MakerWorld-Konto (API.md 15)

def lib_item(**kw) -> dict:
    it = {"id": hex16("l"), "name": "", "fileName": "", "format": "stl", "kind": "model", "size": 0, "added": now(),
          "source": "upload", "sourceName": "Hochgeladen", "sourceId": None, "pageUrl": None, "author": None, "license": None,
          "cover": None, "printerModel": None, "estimate": None, "plates": None, "projectFilaments": None, "parentId": None, "busy": None}
    it.update(kw)
    it["sourceName"] = SOURCE_NAMES.get(it["source"], it["source"])
    if kw.get("withCover"):
        it["cover"] = f"/api/library/{it['id']}/cover"
    it.pop("withCover", None)
    return it


def library_json() -> dict:
    items = sorted(W["library"].values(), key=lambda i: -i["added"])
    return {"items": items, "usedBytes": sum(i["size"] for i in items), "maxBytes": 2 * GIB}


def push_library():
    broadcast("library", library_json())


def set_item(iid, **kw):
    with LOCK:
        it = W["library"].get(iid)
        if it:
            it.update(kw)
    push_library()


def _plates(iid, n, sliced, model=None, problem_plate=None):
    return [{"index": i, "hasGcode": sliced, "seconds": 3600 + i * 1500 if sliced else None, "filaments": ["PLA", "PETG"][:1 + i % 2] if sliced else [],
             "printerModel": ("Bambu Lab A1" if i == problem_plate else model) if sliced else None, "modelId": None,
             "thumbnail": f"/api/library/{iid}/plates/{i}.png", "problem": None} for i in range(1, n + 1)]


def library_fixture():
    t = now()
    clip = lib_item(name="KLAMMA - Locking Cable Clip", fileName="klamma-cable-clip-medium-ribbed.stl", format="stl", kind="model", size=607_884,
                    added=t - 3 * DAY, source="printables", sourceId="359285", pageUrl="https://www.printables.com/model/359285-klamma-locking-cable-clip",
                    author="FH", license="CC-BY-SA", withCover=True)
    sliced = lib_item(name="KLAMMA - Locking Cable Clip_0.20mm", fileName="KLAMMA - Locking Cable Clip_0.20mm.gcode", format="gcode", kind="gcode",
                      size=2_412_330, added=t - 3 * DAY + 600, source="cloud", printerModel="Snapmaker U1",
                      estimate={"seconds": 3712, "grams": 12.4, "layers": 120}, parentId=clip["id"])
    spring = lib_item(name="NEW A1 & A1 Mini Cable Spring (Holder) – A1 & A1 Mini - 3 Sizes", fileName="Cable Spring A1.3mf", format="3mf",
                      kind="project", size=1_145_499, added=t - DAY, source="makerWorld", sourceId="1139210",
                      pageUrl="https://makerworld.com/de/models/1139210", author="HugoWhite", license="Standard Digital File License",
                      projectFilaments=[{"type": "PLA", "color": "#DDE5ED"}], withCover=True)
    spring["plates"] = _plates(spring["id"], 3, False)
    halter = lib_item(name="Halter", fileName="Halter.3mf", format="3mf", kind="slicedProject", size=8_123_456, added=t - 5 * 3600,
                      printerModel="Snapmaker U1")
    halter["plates"] = _plates(halter["id"], 2, True, "Snapmaker U1", problem_plate=2)
    vase = lib_item(name="Spiralvase Welle", fileName="Spiralvase Welle.stl", format="stl", kind="model", size=3_904_221, added=t - 1800)
    return {i["id"]: i for i in (clip, sliced, spring, halter, vase)}


def import_job(source, title, file_name, size) -> dict:
    return {"id": hex16("i"), "source": source, "title": title, "fileName": file_name, "state": "queued", "bytesTotal": size, "bytesDone": 0,
            "progress": None, "text": "Wartet …", "error": None, "itemId": None, "createdAt": now(), "finishedAt": None}


def set_import(jid, **kw):
    with LOCK:
        job = W["imports"][jid]
        job.update(kw)
        data = dict(job)
    broadcast("import", data)


def run_import(jid, item_kw):
    job = W["imports"][jid]
    quelle = SOURCE_NAMES[job["source"]]
    set_import(jid, state="linking", text="Download-Link holen …")
    time.sleep(0.8)
    total = job["bytesTotal"] or 1
    for i in range(1, 13):
        if W["imports"].get(jid, {}).get("state") == "cancelled":
            return
        done = total * i // 12
        set_import(jid, state="downloading", bytesDone=done, progress=done / total,
                   text=f"Lade von {quelle} … {done * 100 // total} % · {part_of(done, total)}")
        time.sleep(0.35)
    set_import(jid, state="saving", progress=None, text="Wird geprüft und gespeichert …")
    time.sleep(0.6)
    if W["imports"].get(jid, {}).get("state") == "cancelled":
        return
    it = lib_item(**item_kw)
    if it["kind"] == "project":
        it["plates"] = _plates(it["id"], item_kw.get("_plates", 1), False)
    it.pop("_plates", None)
    with LOCK:
        W["library"][it["id"]] = it
    push_library()
    set_import(jid, state="done", text=f"In der Bibliothek: {it['name']}", itemId=it["id"], finishedAt=now())
    log("info", f"Importiert: {it['name']}", "Bibliothek", None)


def start_import(b: dict) -> dict:
    src = b.get("source")
    if sum(1 for j in W["imports"].values() if j["state"] in ("queued", "linking", "downloading", "saving")) >= 2:
        raise ApiError(409, "upload_running", "Es laufen schon zwei Importe. Bitte warten.")
    if src == "printables":
        d = discover_detail("printables", str(b.get("modelId", "")))
        f = next((f for f in d["files"] if f["id"] == str(b.get("fileId")) and f["printable"]), None)
        if not f:
            raise ApiError(404, "not_found", "Nicht gefunden.")
        fmt = "gcode" if f["format"] == "gcode" else f["format"]
        kind = {"stl": "model", "obj": "model", "3mf": "project", "gcode": "gcode"}[fmt]
        name = f"{d['title']} – {re.sub(r'[.][^.]+$', '', f['name'])}"[:120]
        extra = {"printerModel": "Prusa MK4", "estimate": {"seconds": 2950, "grams": 9.8, "layers": 96}} if kind == "gcode" else {}
        if kind == "project":
            extra["projectFilaments"] = [{"type": "PLA", "color": "#F5F5F0"}, {"type": "PLA", "color": "#1E4FD8"}]
        job = import_job("printables", d["title"], f["name"], f["size"])
        item = dict(name=name, fileName=f["name"], format=fmt, kind=kind, size=f["size"], source="printables", sourceId=d["id"],
                    pageUrl=d["pageUrl"], author=d["author"], license="CC-BY-SA", withCover=True, **extra)
    elif src == "makerWorld":
        if not W["account"]["signedIn"]:
            raise ApiError(409, "login_required", "MakerWorld gibt Modelle nur angemeldet heraus. Unter Einstellungen → MakerWorld-Konto mit dem Bambu-Konto anmelden.")
        d = discover_detail("makerWorld", str(b.get("designId", "")))
        p = next((p for p in d["profiles"] if p["id"] == str(b.get("profileId"))), None)
        if not p:
            raise ApiError(404, "not_found", "Nicht gefunden.")
        name = f"{d['title']} – {p['title']}"[:120]
        fils = [{"type": x.split()[0], "color": x.split()[1] if " " in x else None} for x in p["materials"]]
        job = import_job("makerWorld", d["title"], f"{name}.3mf", p["size"])
        item = dict(name=name, fileName=f"{name}.3mf", format="3mf", kind="project", size=p["size"], source="makerWorld", sourceId=d["id"],
                    pageUrl=d["pageUrl"], author=d["author"], license=d["license"]["name"], projectFilaments=fils, withCover=True, _plates=p["plates"])
    else:
        raise ApiError(400, "invalid", "Ungültige Anfrage.", field="source")
    with LOCK:
        W["imports"][job["id"]] = job
    broadcast("import", job)
    threading.Thread(target=run_import, args=(job["id"], item), daemon=True).start()
    return job


def _item(iid) -> dict:
    it = W["library"].get(iid) if re.fullmatch(r"l[0-9a-f]{16}", iid or "") else None
    if not it:
        raise ApiError(404, "not_found", "Nicht gefunden.")
    return it


def _sendable_check(it, b) -> tuple[dict, bool, int | None]:
    if it["kind"] not in ("gcode", "slicedProject"):
        raise ApiError(415, "not_gcode", f"„{it['name']}“ ist noch nicht geslict. Bitte erst slicen.")
    p = find(b.get("printerId") or "")
    if not p:
        raise ApiError(404, "not_found", "Drucker nicht gefunden.")
    plate = b.get("plate")
    model = it.get("printerModel")
    if it["kind"] == "slicedProject":
        plates = [x for x in it.get("plates") or [] if x["hasGcode"]]
        if plate is None and len(plates) > 1:
            raise ApiError(409, "plate_required", f"Das Projekt hat {len(plates)} Platten. Bitte eine wählen.", details={"jobId": None, "plates": plates})
        pl = next((x for x in plates if x["index"] == plate), plates[0] if plates else None)
        model = pl["printerModel"] if pl else model
        plate = pl["index"] if pl else plate
    problem = model_problem(p, model, None)
    if problem:
        raise ApiError(422, "wrong_printer_model", problem, title="Falscher Drucker")
    if any(j["printerId"] == p["id"] and j["state"] in ("queued", "sending", "starting") for j in W["jobs"].values()):
        raise ApiError(409, "upload_running", "Es wird schon eine Datei an diesen Drucker gesendet.")
    s = W["sim"].get(p["id"])
    can_print = bool(W["online"].get(p["id"]) and s and s["state"] not in ("printing", "paused"))
    if b.get("mode") == "print" and not can_print:
        raise ApiError(409, "printer_busy", "Der Drucker druckt gerade. Die Datei kann nur hochgeladen werden.")
    return p, can_print, plate


def library_send(it, b) -> dict:
    if b.get("mode") not in ("print", "upload"):
        raise ApiError(400, "invalid", "Ungültige Anfrage.", field="mode")
    if b.get("confirm") is not True:
        raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
    if it["busy"]:
        raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.")
    p, _, plate = _sendable_check(it, b)
    job_id = "u" + uuid.uuid4().hex[:16]
    job = {"id": job_id, "printerId": p["id"], "printerName": p["name"], "sourceName": it["fileName"],
           "printerFileName": file_name(it["fileName"], plate if it["kind"] == "slicedProject" else None), "plate": plate, "mode": b["mode"],
           "state": "queued", "bytesTotal": it["size"], "bytesSent": 0, "progress": 0.0, "text": "Wartet …", "error": None,
           "createdAt": now(), "finishedAt": None}
    with LOCK:
        W["jobs"][job_id] = job
    set_item(it["id"], busy="Senden")

    def run():
        try:
            run_job(job_id)
        finally:
            set_item(it["id"], busy=None)
    threading.Thread(target=run, daemon=True).start()
    return job


def library_upload(h: "Handler", q: dict) -> dict:
    name = (q.get("name") or "").strip()
    ext = (re.search(r"(\.[^.]+)$", name) or [None, ""])[1].lower()
    if ext not in SESSION["features"]["library"]["extensions"]:
        raise ApiError(415, "not_gcode", f"„{name}“ ist kein Modell. Erlaubt sind STL, 3MF, OBJ und G-Code.")
    length = int(h.headers.get("Content-Length") or -1)
    if length < 0:
        raise ApiError(411, "invalid", "Content-Length fehlt.")
    dec = zlib.decompressobj(31) if q.get("encoding") == "gzip" else None
    got = out = 0
    head, tail = b"", b""
    t0 = time.time()
    while got < length:
        chunk = h.rfile.read(min(65536, length - got))
        if not chunk:
            break
        got += len(chunk)
        data = dec.decompress(chunk) if dec else chunk
        out += len(data)
        if len(head) < 400_000:
            head += data[:400_000 - len(head)]
        tail = (tail + data)[-65536:]
        if out > MAX_UPLOAD:
            raise ApiError(413, "too_large", f"„{name}“ ist zu groß (höchstens 512 MB).")
        if h.upload_kbps:
            lag = got / (h.upload_kbps * 1024) - (time.time() - t0)
            if lag > 0:
                time.sleep(lag)
    if got < length or (dec and not dec.eof):
        raise ApiError(400, "invalid", "Die Datei kam unvollständig an. Bitte erneut senden.")
    fmt = {".stl": "stl", ".obj": "obj", ".3mf": "3mf"}.get(ext, "gcode")
    kw = {"name": re.sub(r"\.[^.]+$", "", name)[:120] or "Datei", "fileName": name, "format": fmt, "size": out, "source": "upload"}
    if fmt == "gcode":
        m = re.search(rb"; printer_model = ([^\r\n]+)", head)
        kw.update(kind="gcode", printerModel=m.group(1).decode("utf-8", "replace").strip() if m else None)
    elif fmt == "3mf":
        plates = sorted({int(n) for n in re.findall(rb"Metadata/plate_(\d+)\.gcode", tail)})
        kw["kind"] = "slicedProject" if plates else "project"
    else:
        kw["kind"] = "model"
    it = lib_item(**kw)
    if fmt == "3mf":
        n = len(plates) or 1
        it["plates"] = _plates(it["id"], n, bool(plates), "Snapmaker U1")
    with LOCK:
        W["library"][it["id"]] = it
    push_library()
    print(f"library upload {name!r}: body {got} bytes, content {out} bytes ({q.get('encoding')})", flush=True)
    return it


def api_library(h: "Handler", m, path, parts, q) -> bool:
    if parts[0] != "library":
        return False
    if path == "/api/library" and m == "GET":
        h.reply(200, library_json())
    elif path == "/api/library/upload" and m == "POST":
        h.reply(201, {"item": library_upload(h, q)})
    elif path == "/api/library/import" and m == "POST":
        h.reply(202, {"job": start_import(body_of(h))})
    elif path == "/api/library/imports" and m == "GET":
        h.reply(200, {"jobs": list(W["imports"].values())})
    elif len(parts) == 3 and parts[1] == "imports":
        job = W["imports"].get(parts[2])
        if not job:
            raise ApiError(404, "not_found", "Nicht gefunden.")
        if m == "DELETE" and job["state"] in ("queued", "linking", "downloading", "saving"):
            set_import(job["id"], state="cancelled", text="Import abgebrochen.", finishedAt=now())
        h.reply(200, {"job": W["imports"][job["id"]]})
    elif len(parts) >= 2:
        it = _item(parts[1])
        rest = parts[2:]
        if not rest and m == "GET":
            h.reply(200, {"item": it})
        elif not rest and m == "PATCH":
            name = str(body_of(h).get("name") or "").strip()
            if not 1 <= len(name) <= 120:
                raise ApiError(400, "invalid", "Bitte einen Namen mit 1 bis 120 Zeichen eintragen.", field="name")
            set_item(it["id"], name=name)
            h.reply(200, {"item": it})
        elif not rest and m == "DELETE":
            if it["busy"]:
                raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.")
            with LOCK:
                W["library"].pop(it["id"], None)
            push_library()
            h.reply(204)
        elif rest == ["file"] and m == "GET":
            data = (f"; generated by mock_api\n; printer_model = {it['printerModel'] or ''}\nG28\n".encode() if it["kind"] == "gcode"
                    else b"solid mock\nendsolid mock\n")
            h.reply(200, data, "application/octet-stream", {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(it['fileName'])}"})
        elif rest == ["cover"] and m == "GET":
            if not it["cover"]:
                raise ApiError(404, "not_found", "Nicht gefunden.")
            h.reply(200, art(it["sourceId"] or it["id"], 200, 150), "image/png")
        elif len(rest) == 2 and rest[0] == "plates" and m == "GET":
            h.reply(200, art(f"{it['id']}-{rest[1]}", 96, 96), "image/png")
        elif rest == ["check"] and m == "POST":
            _, can_print, plate = _sendable_check(it, body_of(h))
            h.reply(200, {"ok": True, "printerFileName": file_name(it["fileName"], plate if it["kind"] == "slicedProject" else None), "canPrint": can_print})
        elif rest == ["send"] and m == "POST":
            h.reply(201, {"job": library_send(it, body_of(h))})
        else:
            return False
    else:
        return False
    return True


def account_json():
    return dict(W["account"])


def api_account(h: "Handler", m, path, parts, q) -> bool:
    if parts[0] != "makerworld":
        return False
    signed_in = {"signedIn": True, "email": "t…@makerslice.invalid", "expiresAt": now() + 90 * DAY, "expired": False}
    if path == "/api/makerworld/account" and m == "GET":
        h.reply(200, account_json())
    elif path == "/api/makerworld/account" and m == "DELETE":
        W["account"] = {"signedIn": False, "email": None, "expiresAt": None, "expired": False}
        h.reply(204)
    elif path == "/api/makerworld/login" and m == "POST":
        b = body_of(h)
        email, pw = str(b.get("email") or "").strip(), str(b.get("password") or "")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ApiError(400, "invalid", "Bitte eine E-Mail-Adresse eintragen.", field="email")
        if not pw:
            raise ApiError(400, "invalid", "Bitte das Passwort eintragen.", field="password")
        time.sleep(0.6)
        if email == "code@makerslice.invalid":
            h.reply(200, {"step": "emailCode"})
        elif email == "tfa@makerslice.invalid":
            h.reply(200, {"step": "tfa", "loginId": hex16("t")})
        elif email == "test@makerslice.invalid" and pw == "geheim":
            W["account"] = signed_in
            h.reply(200, {"step": "done", "account": account_json()})
        else:
            raise ApiError(502, "bambu_rejected", "E-Mail oder Passwort falsch.")
    elif path == "/api/makerworld/login/code" and m == "POST":
        time.sleep(0.4)
        h.reply(200, {"ok": True})
    elif path == "/api/makerworld/login/verify" and m == "POST":
        b = body_of(h)
        time.sleep(0.5)
        if str(b.get("code") or "") != "123456":
            raise ApiError(502, "bambu_rejected", "Der Code stimmt nicht oder ist abgelaufen.", field="code")
        W["account"] = signed_in
        h.reply(200, {"step": "done", "account": account_json()})
    else:
        return False
    return True


# ---------------------------------------------------------------- C Cloud-Slicing (API.md 16)

def cloud_config(days=31, configured=True, public=True) -> dict:
    if not configured:
        return {"repository": "fxkoch/3D-PrinterApp", "branch": "", "tokenSet": False, "configured": False, "tokenExpiresAt": None,
                "tokenDaysLeft": None, "tokenWarning": None, "repoPrivate": None, "workflowBranch": None, "check": None}
    c = {"repository": "fxkoch/3D-PrinterApp", "branch": "", "tokenSet": True, "configured": True, "repoPrivate": not public, "workflowBranch": "main",
         "check": {"ok": True, "at": now() - 3600, "message": "Bereit – Workflow gefunden (Branch „main“)."}}
    _expiry(c, days)
    return c


def _expiry(c, days):
    if days is None:
        c.update(tokenExpiresAt=None, tokenDaysLeft=None,
                 tokenWarning="Dieser Token läuft nie ab. Empfohlen ist ein Token mit Ablaufdatum (z. B. 90 Tage).")
        return
    at = int(now() // DAY * DAY + days * DAY)
    when = time.strftime("%d.%m.%y", time.localtime(at))
    warn = None
    if days < 0:
        warn = f"Der GitHub-Token ist am {when} abgelaufen. Bitte einen neuen eintragen."
    elif days <= 14:
        warn = f"Der GitHub-Token läuft am {when} ab (noch {days} Tage). Bitte rechtzeitig einen neuen eintragen."
    c.update(tokenExpiresAt=at, tokenDaysLeft=days, tokenWarning=warn)


def cloud_put(b: dict) -> dict:
    c = W["cloud"]
    repo, branch = str(b.get("repository") or "").strip(), str(b.get("branch") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", repo):
        raise ApiError(400, "invalid", "Bitte das Repository als „Besitzer/Name“ eintragen.", field="repository")
    if branch and (not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", branch) or ".." in branch):
        raise ApiError(400, "invalid", "Ungültiger Branch-Name.", field="branch")
    if "token" in b:
        tok = b["token"]
        if tok is None:
            c.update(cloud_config(configured=False), repository=repo, branch=branch)
            return c
        if not isinstance(tok, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,255}", tok):
            raise ApiError(400, "invalid", "Das sieht nicht wie ein GitHub-Token aus.", field="token")
        c.update(tokenSet=True, configured=True, tokenExpiresAt=None, tokenDaysLeft=None, tokenWarning=None, repoPrivate=None, check=None)
        W["cloudToken"] = tok
    if repo != c["repository"] or branch != c["branch"]:
        c.update(check=None, repoPrivate=None)
    c.update(repository=repo, branch=branch)
    return c


def cloud_check() -> dict:
    c = W["cloud"]
    time.sleep(0.9)
    if not c["tokenSet"]:
        c["check"] = {"ok": False, "at": now(), "message": "Cloud-Slicing ist nicht eingerichtet (Einstellungen → Profi-Slicing)."}
    elif W.get("cloudToken", "").startswith("bad"):
        c["check"] = {"ok": False, "at": now(), "message": "GitHub verweigert den Zugriff. Token prüfen: Rechte „Contents“ und „Actions“ (Lesen & Schreiben) für das Repository."}
    else:
        if c["tokenExpiresAt"] is None and c["tokenWarning"] is None:
            _expiry(c, None if W.get("cloudToken", "").endswith("never") else 90)
        c["repoPrivate"] = c["repository"] != "fxkoch/3D-PrinterApp"
        c["workflowBranch"] = c["branch"] or "main"
        c["check"] = {"ok": True, "at": now(), "message": f"Bereit – Workflow gefunden (Branch „{c['workflowBranch']}“)."}
    return c


ACTIVE_SLICE = ("preparing", "uploading", "queued", "slicing", "downloading")


def set_slice(jid, **kw):
    with LOCK:
        job = W["slices"][jid]
        job.update(kw)
        data = dict(job)
    broadcast("sliceJob", data)


def slice_start(b: dict) -> dict:
    it = _item(str(b.get("itemId") or ""))
    if it["kind"] not in ("model", "project"):
        raise ApiError(409, "unsupported", "Das ist schon G-Code – direkt senden.")
    if not W["cloud"]["configured"]:
        raise ApiError(409, "not_configured", "Cloud-Slicing ist nicht eingerichtet (Einstellungen → Profi-Slicing).")
    model = b.get("printerModel")
    if model not in CLOUD["printers"]:
        raise ApiError(409, "unsupported_printer", f"Für den {MODEL_NAMES.get(model, model)} hat der Cloud-Slicer noch keine Profile. In Bambu Studio slicen und die Datei senden.")
    if any(j["state"] in ACTIVE_SLICE for j in W["slices"].values()):
        raise ApiError(409, "slice_running", "Es wird schon ein Modell in der Cloud geslict. Bitte warten, bis es fertig ist.")
    if it["busy"]:
        raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.")
    q = next((x for x in CLOUD["qualities"] if x["id"] == b.get("quality")), None)
    pat = next((x for x in CLOUD["infillPatterns"] if x["id"] == b.get("infillPattern")), None)
    sup = next((x for x in CLOUD["supports"] if x["id"] == b.get("support")), None)
    walls, infill = b.get("wallLoops"), b.get("infillDensity")
    if not q or not pat or not sup or not isinstance(walls, int) or not 1 <= walls <= 10 or not isinstance(infill, int) or not 0 <= infill <= 100:
        raise ApiError(400, "invalid", "Ungültige Anfrage.", field="quality")
    fils = b.get("filaments")
    if not isinstance(fils, list) or len(fils) != 4:
        raise ApiError(400, "invalid", "Bitte das Material für die genutzten Köpfe wählen.", field="filaments")
    pf = it.get("projectFilaments") or []
    if it["kind"] == "project" and len(pf) > 4:
        raise ApiError(422, "too_many_filaments", f"Das Projekt nutzt {len(pf)} Filamente, der {MODEL_NAMES[model]} hat 4 Druckköpfe.")
    need = range(max(1, len(pf))) if it["kind"] == "project" else range(int(b.get("head") or 0) + 1)
    for k in need:
        f = fils[k]
        if not isinstance(f, dict) or f.get("type") not in CLOUD["materials"] or not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(f.get("color") or "")):
            raise ApiError(400, "invalid", "Bitte das Material für die genutzten Köpfe wählen.", field="filaments")
    slug = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]", "-", it["name"].lower())).strip("-")[:24] or "job"
    jid = f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{slug}-{secrets.token_hex(3)}"
    sup_text = {"off": "Stützen aus", "buildPlateOnly": "Stützen vom Druckbett", "everywhere": "Stützen überall"}[sup["id"]]
    settings = (f"{q['layerHeight']:.2f}".replace(".", ",") + f" mm · {walls} {'Wand' if walls == 1 else 'Wände'} · {infill} % {pat['name']} · "
                f"{sup_text} · {'mit Brim' if b.get('brim') else 'ohne Brim'}")
    job = {"id": jid, "itemId": it["id"], "name": it["name"], "printerModel": model, "printerId": b.get("printerId"), "state": "preparing",
           "text": "Cloud-Auftrag vorbereiten … 0 s", "elapsed": 0, "progress": 0.05, "settingsText": settings, "runUrl": None,
           "result": None, "error": None, "createdAt": now(), "finishedAt": None}
    with LOCK:
        W["slices"][jid] = job
    broadcast("sliceJob", job)
    set_item(it["id"], busy="Slicen")
    threading.Thread(target=run_slice, args=(jid, it["id"], q["layerHeight"], sup["id"]), daemon=True).start()
    return job


def run_slice(jid, iid, layer_height, support):
    phases = [("preparing", "Cloud-Auftrag vorbereiten …", 1.5), ("uploading", "Modell wird hochgeladen …", 2.5),
              ("queued", "Warte auf GitHub-Rechner …", 3.0), ("slicing", "OrcaSlicer rechnet …", OPTS["slice_seconds"]),
              ("downloading", "G-Code wird geladen …", 1.5)]
    total = sum(p[2] for p in phases)
    t0 = W["slices"][jid]["createdAt"]
    try:
        for state, text, secs in phases:
            end = time.time() + secs
            while time.time() < end:
                job = W["slices"].get(jid)
                if not job or job["state"] == "cancelled":
                    return
                el = int(time.time() - t0)
                kw = {"state": state, "elapsed": el, "progress": min(0.95, 0.05 + (time.time() - t0) / total * 0.9), "text": f"{text} {el} s"}
                if state in ("queued", "slicing", "downloading") and not job["runUrl"]:
                    kw["runUrl"] = "https://github.com/fxkoch/3D-PrinterApp/actions/runs/" + str(12_000_000_000 + int(t0) % 1_000_000)
                set_slice(jid, **kw)
                time.sleep(1.0)
            if state == "slicing" and "fehler" in W["library"].get(iid, {}).get("name", "").lower():
                msg = ("OrcaSlicer: Ein Objekt liegt außerhalb des Druckbereichs.\n"
                       f"{W['slices'][jid]['runUrl']}")
                set_slice(jid, state="failed", text=msg, error={"code": "cloud_failed", "message": msg}, finishedAt=now())
                log("warning", f"Cloud-Slicen fehlgeschlagen: {msg.splitlines()[0]}", "Cloud", None)
                return
        src = W["library"].get(iid)
        if not src:
            set_slice(jid, state="failed", text="Das Modell liegt nicht mehr in der Bibliothek.",
                      error={"code": "not_found", "message": "Das Modell liegt nicht mehr in der Bibliothek."}, finishedAt=now())
            return
        job = W["slices"][jid]
        name = f"{src['name']}_{layer_height:.2f}mm"[:120]
        seconds = int(2400 + src["size"] / 1000 * 2.1)
        grams = round(8 + src["size"] / 100_000, 1)
        layers = int(24 / layer_height)
        res_item = lib_item(name=name, fileName=f"{name}.gcode", format="gcode", kind="gcode", size=int(src["size"] * 3.7 + 400_000), source="cloud",
                            printerModel=MODEL_NAMES[job["printerModel"]], estimate={"seconds": seconds, "grams": grams, "layers": layers},
                            parentId=src["id"])
        with LOCK:
            W["library"][res_item["id"]] = res_item
        push_library()
        warnings = ["Es gibt Überhänge ohne Stützen – Objekt 1 könnte an der Unterseite unsauber werden."] if support == "off" else []
        result = {"itemId": res_item["id"], "fileName": res_item["fileName"], "seconds": seconds, "grams": grams, "layers": layers,
                  "bytes": res_item["size"], "warnings": warnings}
        set_slice(jid, state="done", text="Fertig geslict.", progress=1.0, result=result, finishedAt=now(), elapsed=int(time.time() - t0))
        log("info", f"In der Cloud geslict: {src['name']} ({fmt_duration(seconds)}, {round(grams)} g)", "Cloud", None)
    finally:
        set_item(iid, busy=None)


def api_cloud(h: "Handler", m, path, parts, q) -> bool:
    if path == "/api/cloud" and m == "GET":
        h.reply(200, W["cloud"])
    elif path == "/api/cloud" and m == "PUT":
        h.reply(200, cloud_put(body_of(h)))
    elif path == "/api/cloud/check" and m == "POST":
        h.reply(200, cloud_check())
    elif path == "/api/slice" and m == "POST":
        h.reply(201, {"job": slice_start(body_of(h))})
    elif path == "/api/slice/jobs" and m == "GET":
        h.reply(200, {"jobs": list(W["slices"].values())})
    elif len(parts) == 3 and parts[:2] == ["slice", "jobs"]:
        job = W["slices"].get(parts[2])
        if not job:
            raise ApiError(404, "not_found", "Nicht gefunden.")
        if m == "DELETE" and job["state"] in ACTIVE_SLICE:
            set_slice(job["id"], state="cancelled", text="Slicen abgebrochen.", finishedAt=now())
            set_item(job["itemId"], busy=None)
        h.reply(200, {"job": W["slices"][job["id"]]})
    else:
        return False
    return True


# ---------------------------------------------------------------- D Livestream teilen (API.md 17)

LIVE_STATES = ("active", "ended")
VIEWER_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; base-uri 'none'; "
              "form-action 'none'; frame-ancestors 'none'")
VIEWER_FILES = {"": ("index.html", "text/html; charset=utf-8"), "live.js": ("live.js", TYPES[".js"]), "live.css": ("live.css", TYPES[".css"]),
                "preview3d.js": ("preview3d.js", TYPES[".js"]), "three.module.min.js": ("vendor/three.module.min.js", TYPES[".js"])}


def funnel_ok() -> bool:
    f = W["funnel"]
    return f.get("helper") is not False and f.get("ok") is not False and f.get("applied") == "on"


def share_json(sh: dict) -> dict:
    f = W["funnel"]
    out = {k: v for k, v in sh.items() if k != "token"}
    url = None
    if sh["state"] == "active" or (sh["state"] == "ended" and (sh["expiresAt"] or 0) > now()):
        if f.get("helper") is False or f.get("ok") is False:
            text = f"Funnel-Fehler: {f.get('message') or 'Der Funnel-Helfer antwortet nicht.'}"
        elif f.get("applied") != "on":
            text = "Öffentliche Adresse wird eingeschaltet …"
        else:
            url = f"{SESSION['features']['share']['publicOrigin']}/live/{sh['token']}/"
            n = sh["viewers"]
            text = ("Öffentlich erreichbar · niemand schaut zu" if n == 0 else f"Öffentlich erreichbar · {n} Zuschauer")
            if sh["state"] == "ended":
                text = f"Druck beendet – der Link gilt noch bis {time.strftime('%H:%M', time.localtime(sh['expiresAt']))}."
    else:
        text = {"revoked": "Beendet.", "expired": "Abgelaufen."}.get(sh["state"], "Beendet.")
    out.update(url=url, text=text)
    return out


def push_share(sh):
    broadcast("share", share_json(sh))


def set_funnel(wanted: str):
    f = W["funnel"]
    if f.get("wanted") == wanted and f.get("applied") == wanted:
        return
    f["wanted"] = wanted
    broadcast("funnel", f)
    if f.get("helper") is False:
        return

    def apply():
        time.sleep(2.0)
        with LOCK:
            f.update(applied=f["wanted"], ok=True, message=None, at=int(now()))
        broadcast("funnel", f)
        for sh in list(W["shares"].values()):
            push_share(sh)
    threading.Thread(target=apply, daemon=True).start()


def default_title(file):
    base = (file or "").split("/")[-1]
    base = re.sub(r"\.gcode\.3mf$", "", base, flags=re.I)
    return re.sub(r"\.(gcode|gco|g|3mf)$", "", base, flags=re.I)[:80] or "Mein 3D-Druck"


def share_create(p: dict, b: dict) -> tuple[int, dict]:
    s = W["sim"].get(p["id"])
    if not (W["online"].get(p["id"]) and s and s["state"] in ("printing", "paused")):
        raise ApiError(409, "share_unavailable", "Teilen geht nur während eines Drucks.")
    for sh in W["shares"].values():
        if sh["printerId"] == p["id"] and sh["fileName"] == s["file"] and sh["state"] in LIVE_STATES:
            return 200, sh
    title = str(b.get("title") or "").strip() or default_title(s["file"])
    if not 1 <= len(title) <= 80:
        raise ApiError(400, "invalid", "Der Titel darf höchstens 80 Zeichen haben.", field="title")
    sh = {"id": hex16("s"), "token": secrets.token_urlsafe(24), "printerId": p["id"], "printerName": p["name"], "title": title, "fileName": s["file"],
          "state": "active", "createdAt": now(), "endedAt": None, "expiresAt": None, "revokedAt": None, "viewers": 0}
    with LOCK:
        W["shares"][sh["id"]] = sh
    print(f"share {sh['id']}: viewer at /live/{sh['token']}/", flush=True)
    log("info", f"Livestream geteilt: {title}", p["name"], p["id"])
    preview_state(p["id"])          # an active share also prepares the preview (API.md 19.1)
    set_funnel("on")
    push_share(sh)
    return 201, sh


def share_end(sh: dict, state: str):
    sh["state"] = state
    if state == "revoked":
        sh["revokedAt"] = now()
        log("info", f"Livestream beendet: {sh['title']}", sh["printerName"], sh["printerId"])
    push_share(sh)
    if not any(x["state"] in LIVE_STATES for x in W["shares"].values()):
        set_funnel("off")


def api_share(h: "Handler", m, path, parts, q) -> bool:
    if path == "/api/shares" and m == "GET":
        h.reply(200, {"shares": [share_json(sh) for sh in W["shares"].values()], "funnel": W["funnel"]})
    elif len(parts) == 3 and parts[0] == "printers" and parts[2] == "share" and m == "POST":
        p = find(parts[1])
        if not p:
            raise ApiError(404, "not_found", "Drucker nicht gefunden.")
        status, sh = share_create(p, body_of(h))
        h.reply(status, {"share": share_json(sh)})
    elif len(parts) == 2 and parts[0] == "shares":
        sh = W["shares"].get(parts[1])
        if not sh:
            raise ApiError(404, "not_found", "Nicht gefunden.")
        if m == "PATCH":
            title = str(body_of(h).get("title") or "").strip()
            if not 1 <= len(title) <= 80:
                raise ApiError(400, "invalid", "Der Titel darf höchstens 80 Zeichen haben.", field="title")
            sh["title"] = title
            push_share(sh)
        elif m == "DELETE":
            if sh["state"] in LIVE_STATES:
                share_end(sh, "revoked")
        elif m != "GET":
            return False
        h.reply(200, {"share": share_json(sh)})
    else:
        return False
    return True


def live_status(sh: dict) -> dict:
    s = W["sim"].get(sh["printerId"]) or {}
    st = status_for(sh["printerId"]) or {}
    pv = W["previews"].get(sh["printerId"]) or {}
    fil = st.get("filaments") or []
    colors = [f.get("color") if f.get("present") else None for f in fil[:4]] + [None] * (4 - len(fil[:4]))
    tools = st.get("tools") or [{}]
    active = st.get("activeTool") or 0
    return {"title": sh["title"], "state": st.get("state"), "stateText": st.get("stateText"), "progress": st.get("progress"),
            "elapsed": st.get("printDuration"), "remaining": st.get("remainingSeconds"), "layer": st.get("currentLayer"),
            "layers": st.get("totalLayers"), "z": st.get("z"),
            "nozzle": [tools[active].get("temperature"), tools[active].get("target")] if tools else None,
            "bed": [st.get("bed", {}).get("temperature"), st.get("bed", {}).get("target")], "pictureAge": 0.8, "camera": True,
            "preview": {"ready": pv.get("state") == "ready" and pv.get("file") == s.get("file"), "key": pv.get("key"),
                        "color": colors[active] if active < len(colors) else None, "colors": colors},
            "ended": sh["state"] == "ended", "until": sh["expiresAt"], "viewers": sh["viewers"]}


def viewer(h: "Handler"):
    """The public viewer (API.md 17.3): only /live/<token>/…, everything else a bare 404."""
    h.viewer_mode = True
    url = urlsplit(h.path)
    m = re.fullmatch(r"/live/([A-Za-z0-9_-]{32})/(|live\.js|live\.css|preview3d\.js|three\.module\.min\.js|status\.json|bild\.jpg|preview\.bin)", url.path)
    sh = None
    if m and h.command in ("GET", "HEAD"):
        for cand in W["shares"].values():
            if secrets.compare_digest(cand["token"], m.group(1)) and (
                    cand["state"] == "active" or (cand["state"] == "ended" and (cand["expiresAt"] or 0) > now())):
                sh = cand
    if not sh:
        return viewer_reply(h, 404)
    name = m.group(2)
    if name in ("status.json", "bild.jpg", "preview.bin"):
        if W.get("viewerFull"):
            return viewer_reply(h, 429)
        W["viewerHits"][h.client_address[0]] = now()
    if name in VIEWER_FILES:
        rel, ctype = VIEWER_FILES[name]
        data = (LIVE / rel).read_bytes()
        if name == "":
            data = data.replace(b"__TITLE__", html.escape(sh["title"]).encode())
        return viewer_reply(h, 200, data, ctype)
    if name == "status.json":
        return viewer_reply(h, 200, json.dumps(live_status(sh), ensure_ascii=False).encode(), "application/json; charset=utf-8")
    if name == "bild.jpg":
        n = W["frame"] // 2
        if n not in PICTURES:
            PICTURES.clear()
            PICTURES[n] = picture(n)
        return viewer_reply(h, 200, PICTURES[n], "image/png")
    pv = W["previews"].get(sh["printerId"]) or {}
    if pv.get("state") != "ready" or pv.get("file") != sh["fileName"]:
        return viewer_reply(h, 204)
    return viewer_reply(h, 200, preview_bytes(), "application/octet-stream")


def viewer_reply(h: "Handler", status, data=b"", ctype=None):
    h.send_response(status)
    for k, v in (("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"), ("X-Robots-Tag", "noindex, nofollow"),
                 ("Content-Security-Policy", VIEWER_CSP), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                 ("Cross-Origin-Resource-Policy", "same-origin"), ("Permissions-Policy", "camera=(), microphone=(), geolocation=()")):
        h.send_header(k, v)
    if ctype and data:
        h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    h.end_headers()
    if data and h.command != "HEAD":
        h.wfile.write(data)


# ---------------------------------------------------------------- E Meldungen (API.md 18)

def alerts_json() -> dict:
    a = W["alerts"]
    return {"groups": dict(a["groups"]), "camAutoPause": a.get("camAutoPause", True), "sentLastHour": a["sent"],
            "spool": {"available": a["spool"], "text": "Meldungen gehen an netzpi (Telegram)." if a["spool"]
                      else "Der Meldungsordner von netzpi fehlt – Meldungen nur im Protokoll."}}


def api_alerts(h: "Handler", m, path, parts, q) -> bool:
    a = W["alerts"]
    if path == "/api/alerts" and m == "GET":
        h.reply(200, alerts_json())
    elif path == "/api/alerts" and m == "PUT":
        body = body_of(h)
        groups, pause = body.get("groups"), body.get("camAutoPause")
        if pause is not None and not isinstance(pause, bool):
            raise ApiError(400, "invalid", "Ungültige Anfrage.", field="camAutoPause")
        if (groups is not None or pause is None) and (not isinstance(groups, dict)
                                                      or any(k not in a["groups"] or not isinstance(v, bool) for k, v in groups.items())):
            raise ApiError(400, "invalid", "Ungültige Anfrage.", field="groups")
        a["groups"].update(groups or {})
        if pause is not None:
            a["camAutoPause"] = pause
        h.reply(200, alerts_json())
    elif path == "/api/alerts/test" and m == "POST":
        a["tests"] = [t for t in a["tests"] if t > now() - 3600]
        if len(a["tests"]) >= 3:
            raise ApiError(429, "rate_limited", "Zu viele Versuche – bitte 60 Minuten warten.")
        time.sleep(0.5)
        a["tests"].append(now())
        a["sent"] += 1
        log("info", "Meldung an netzpi: Testmeldung", "MakerSlice", None, alert="test")
        h.reply(200, {"ok": True, "text": "Testmeldung an netzpi übergeben."})
    else:
        return False
    return True


# ---------------------------------------------------------------- Stromgünstig drucken, EcoFlow (API.md 24)

def plans_for(pid) -> list:
    return W.setdefault("plans", {}).get(pid, [])


def power_for(pid) -> dict:
    t = time.localtime()
    night = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 23, 0, 0, 0, 0, -1))
    # with the end price (spot × 1.19 + 15.3 ct, API.md 25.1)
    out = {"now": 24.3, "nowTotal": 44.22, "cheapest": {"from": "23:00", "to": "03:00", "start": night, "avg": 11.5,
                                                        "avgTotal": 28.99}}
    e = W.setdefault("energy", {})
    if e.get("tibber"):                       # Tibber's own price instead of the estimate (API.md 26)
        out.update(nowTotal=30.2, nowSource="tibber")
    if e.get("serial"):
        out["solar"] = {"watts": 420, "soc": 85}
    return out


def _clock(ts: float) -> str:
    d, n = time.localtime(ts), time.localtime()
    hm = f"{d.tm_hour}:{d.tm_min:02d}"
    return hm if d.tm_yday == n.tm_yday else f"morgen {hm}"


def start_preview(b: dict) -> dict:
    """A 4 h print: start 23:00 (cheap night), 10 min start-up; „fertig bis“ 7:30 by default."""
    t = time.localtime()
    at = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 23, 0, 0, 0, 0, -1))
    if at < now():
        at += 86400
    fb_text = b.get("finishBy") or "07:30"
    hh, mm = (int(x) for x in str(fb_text).split(":"))
    fb = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, 0, 0, 0, -1))
    while fb <= now():
        fb += 86400
    end_now = now() + 4 * 3600 + 600
    end = at + 4 * 3600 + 600
    if end + 1200 > fb:
        late = end_now + 1200 > fb
        text = (f"Bis {_clock(fb)} nicht zu schaffen (fertig frühestens {_clock(end_now)}) – startet sofort" if late
                else f"Jetzt ist es am günstigsten – startet sofort, fertig ca. {_clock(end_now)}")
        return {"available": True, "mode": "now", "at": None, "end": end_now, "endNow": end_now, "latest": None,
                "finishBy": fb, "finishByText": f"{hh:02d}:{mm:02d}", "savingCt": 0.0, "reason": "late" if late else "cheapest",
                "text": text}
    return {"available": True, "mode": "plan", "at": at, "end": end, "endNow": end_now, "latest": fb - 1200 - 4 * 3600 - 600,
            "finishBy": fb, "finishByText": f"{hh:02d}:{mm:02d}", "savingCt": 8.4, "reason": None,
            "text": f"Start {_clock(at)} · fertig ca. {_clock(end)} · spart ≈ 8 ct"}


def plan_command(p: dict, b: dict) -> dict:
    pid, plans = p["id"], W.setdefault("plans", {}).setdefault(p["id"], [])
    if b.get("command") == "planCancel":
        plans[:] = [x for x in plans if x["id"] != b.get("id")]
    elif b.get("kind") == "start":
        pre = start_preview(b)
        expect = b.get("expectAt")                       # API.md 24.1: a plan only for the start the dialog showed
        if (abs(pre["at"] - expect) >= 60 if expect is not None and pre["mode"] == "plan" else
                (expect is not None) != (pre["mode"] == "plan")):
            raise ApiError(409, "plan_changed", f"Die Strompreise haben sich geändert: {pre['text']}. Bitte noch "
                                                "einmal bestätigen.", title="Neu berechnet")
        if pre["mode"] == "plan":
            name = str(b.get("path", "")).rsplit("/", 1)[-1]
            plans.append({"id": hex16("s")[:8], "kind": "start", "at": pre["at"], "afterPrint": False, "path": b.get("path"),
                          "end": pre["end"], "finishBy": pre["finishBy"],
                          "text": f"Druck „{name}“: {pre['text']}"})
            log("info", f"Geplant: Druck „{name}“: {pre['text']}", p["name"], pid)
    push_state(pid)
    return {"ok": True, "state": state_for(pid)}


def energy_json() -> dict:
    e = W.setdefault("energy", {})
    on = bool(e.get("serial"))
    return {"ecoflow": {"configured": on, "accessKey": "hinterlegt" if on else None, "secretKey": "hinterlegt" if on else None,
                        "serial": f"{e['serial'][:4]}…{e['serial'][-2:]}" if on else None,
                        "live": {"solarW": 420.0, "socPercent": 85.0, "gridW": -120.0, "loadW": 300.0, "at": now() - 30} if on else None,
                        "error": None, "profileDays": 3 if on else 0},
            # API.md 26: never the token – only „hinterlegt“
            "tibber": {"configured": bool(e.get("tibber")), "token": "hinterlegt" if e.get("tibber") else None,
                       "now": 30.2 if e.get("tibber") else None, "error": None,
                       "until": time.mktime((*time.localtime()[:3], 23, 45, 0, 0, 0, -1)) + 86400 if e.get("tibber") else None,
                       "fetchedAt": now() - 60 if e.get("tibber") else None}}


def api_energy(h: "Handler", m, path, parts, q) -> bool:
    if path == "/api/energy/tibber" and m in ("PUT", "DELETE"):
        if m == "PUT" and not re.fullmatch(r"[A-Za-z0-9._~+/=-]{16,512}", str(body_of(h).get("token") or "").strip()):
            raise ApiError(400, "invalid", "Bitte den Access Token von developer.tibber.com eintragen.", field="token")
        W.setdefault("energy", {})["tibber"] = m == "PUT"
        h.reply(200, energy_json()) if m == "PUT" else h.reply(204)
        return True
    if path != "/api/energy":
        return False
    if m == "GET":
        h.reply(200, energy_json())
    elif m == "PUT":
        b = body_of(h)
        if b.get("serial"):
            W.setdefault("energy", {})["serial"] = str(b["serial"]).upper()
        h.reply(200, energy_json())
    elif m == "DELETE":
        W["energy"] = {"tibber": W.get("energy", {}).get("tibber")}
        h.reply(204)
    else:
        return False
    return True


# ---------------------------------------------------------------- F 3D-Vorschau (API.md 19)

def mspv(layers: list, plate: tuple, height: float, flags: int = 0) -> bytes:
    """MSPV v1 (API.md 19.3) from [(z, [(tool, [(x, y), …]), …]), …]."""
    xs = [x for _, runs in layers for _, pts in runs for x, _ in pts]
    ys = [y for _, runs in layers for _, pts in runs for _, y in pts]
    x0, y0 = min([plate[0]] + xs), min([plate[1]] + ys)
    step = max(max([plate[2]] + xs) - x0, max([plate[3]] + ys) - y0) / 65535 or 1.0
    tab, runs_b, pts_b = bytearray(), bytearray(), bytearray()
    nrun = nseg = npt = 0
    for z, runs in layers:
        tab += struct.pack("<fII", z, nrun, nseg)
        for tool, pts in runs:
            runs_b += struct.pack("<HBB", len(pts), tool, 0)
            for x, y in pts:
                pts_b += struct.pack("<HH", min(65535, max(0, round((x - x0) / step))), min(65535, max(0, round((y - y0) / step))))
            nrun, nseg, npt = nrun + 1, nseg + len(pts) - 1, npt + len(pts)
    head = struct.pack("<4sHHIIII4ff2ff8x", b"MSPV", 1, flags, len(layers), nrun, npt, nseg, *plate, height, x0, y0, step)
    return head + bytes(tab) + bytes(runs_b) + bytes(pts_b)


def _ring(cx, cy, r, n):
    pts = [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]
    return pts + pts[:1]


def _rounded_square(cx, cy, half, r, rot, per_corner=8):
    pts = []
    for k, (sx, sy) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1))):
        ccx, ccy = sx * (half - r), sy * (half - r)
        for i in range(per_corner + 1):
            a = math.pi / 2 * (k + i / per_corner)
            x, y = ccx + r * math.cos(a), ccy + r * math.sin(a)
            pts.append((cx + x * math.cos(rot) - y * math.sin(rot), cy + x * math.sin(rot) + y * math.cos(rot)))
    return pts + pts[:1]


_DEMO = {}


def preview_bytes() -> bytes:
    if OPTS["preview_bin"]:
        return OPTS["preview_bin"]
    if "bin" not in _DEMO:
        cx, cy, layers = 135.5, 136.0, []
        for L in range(200):
            f = L / 199
            runs = [(0, _rounded_square(cx, cy, 38 * (1 - .22 * f), 11 * (1 - .22 * f), f * math.pi / 3)),
                    (0, _ring(cx, cy, 15 + 3 * math.sin(f * math.pi), 56))]
            if L < 90:
                runs.append((2, _ring(cx + 72, cy - 34, 11, 40)))
            if L < 40:
                runs.append((1, _ring(cx - 74, cy + 30, 9, 36)))
            layers.append((round(0.2 * (L + 1), 3), runs))
        _DEMO["bin"] = mspv(layers, (0.5, 1.0, 270.5, 271.0), 270.0)
    return _DEMO["bin"]


def set_preview(pid, **kw):
    with LOCK:
        W["previews"].setdefault(pid, {}).update(kw)
        data = {k: v for k, v in W["previews"][pid].items() if not k.startswith("_")}
    broadcast("preview", data)
    return data


def preview_state(pid) -> dict:
    p = find(pid)
    base = {"printerId": pid, "text": None, "file": None, "key": None, "layers": None, "segments": None, "bytes": None, "flags": None, "url": None}
    if p["kind"] == "anycubicLAN":
        return base | {"state": "unavailable", "text": "Für diesen Drucker gibt es keine Vorschau."}
    s = W["sim"].get(pid)
    if not (W["online"].get(pid) and s and s["state"] in ("printing", "paused") and s.get("file")):
        return base | {"state": "none", "text": "Kein Druck aktiv."}
    cur = W["previews"].get(pid)
    if cur and cur.get("file") == s["file"]:
        return {k: v for k, v in cur.items() if not k.startswith("_")}
    with LOCK:
        W["previews"][pid] = base | {"state": "loading", "text": "G-Code wird geladen … 0 %", "file": s["file"]}
    threading.Thread(target=run_preview, args=(pid, s["file"]), daemon=True).start()
    return {k: v for k, v in W["previews"][pid].items() if not k.startswith("_")}


def run_preview(pid, file):
    for pct in range(10, 101, 10):
        time.sleep(0.25)
        if W["previews"].get(pid, {}).get("file") != file:
            return
        set_preview(pid, text=f"G-Code wird geladen … {pct} %")
    set_preview(pid, text="Vorschau wird berechnet …")
    time.sleep(1.2)
    data = preview_bytes()
    flags, layers, _, _, segments = struct.unpack_from("<HIIII", data, 6)
    key = hashlib.sha256(f"{pid}|{file}|{len(data)}".encode()).hexdigest()[:32]
    set_preview(pid, state="ready", text=None, key=key, layers=layers, segments=segments, bytes=len(data), flags=flags,
                url=f"/api/printers/{pid}/preview.bin?key={key}")


def api_preview(h: "Handler", m, path, parts, q) -> bool:
    if len(parts) != 3 or parts[0] != "printers" or m not in ("GET", "HEAD"):
        return False
    p = find(parts[1])
    if not p:
        raise ApiError(404, "not_found", "Drucker nicht gefunden.")
    if parts[2] == "preview":
        h.reply(200, {"preview": preview_state(p["id"])})
        return True
    if parts[2] == "preview.bin":
        pv = W["previews"].get(p["id"]) or {}
        if pv.get("state") != "ready" or q.get("key") != pv.get("key"):
            raise ApiError(404, "not_found", "Nicht gefunden.")
        etag = f'"{pv["key"]}"'
        extra = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if h.headers.get("If-None-Match") == etag:
            h.reply(304, extra=extra)
        else:
            h.reply(200, preview_bytes(), "application/octet-stream", extra)
        return True
    return False


# ---------------------------------------------------------------- world and ticker of 0.2

def scenario_v02(name: str, opts: dict) -> None:
    W["library"] = library_fixture() if name != "none" else {}
    W["imports"], W["slices"], W["shares"], W["previews"], W["viewerHits"] = {}, {}, {}, {}, {}
    W["account"] = ({"signedIn": True, "email": "t…@makerslice.invalid", "expiresAt": now() + 90 * DAY, "expired": False}
                    if opts.get("signedIn") == "1" else {"signedIn": False, "email": None, "expiresAt": None, "expired": False})
    days = opts.get("tokenDays")
    W["cloud"] = cloud_config(days=int(days) if days not in (None, "") else 31, configured=opts.get("cloud") != "0")
    W["alerts"] = {"groups": {g["id"]: True for g in ALERT_GROUPS}, "spool": True, "sent": 2, "tests": []}
    W["viewerFull"] = opts.get("viewerFull") == "1"
    if opts.get("funnel") == "missing":
        W["funnel"] = {"wanted": "off", "applied": None, "ok": False, "at": None, "helper": False,
                       "message": "Der Funnel-Helfer ist nicht eingerichtet (makerslice-funnel.path)."}
    else:
        W["funnel"] = {"wanted": "off", "applied": "off", "ok": True, "message": None, "at": int(now()), "helper": True}
    if opts.get("share") == "1" and U1 in W["sim"]:
        s = W["sim"][U1]
        sh = {"id": hex16("s"), "token": secrets.token_urlsafe(24), "printerId": U1, "printerName": "Snapmaker U1",
              "title": default_title(s["file"]), "fileName": s["file"], "state": "active", "createdAt": now() - 600, "endedAt": None,
              "expiresAt": None, "revokedAt": None, "viewers": 0}
        W["shares"][sh["id"]] = sh
        print(f"share {sh['id']}: viewer at /live/{sh['token']}/", flush=True)
        if W["funnel"]["helper"]:
            W["funnel"].update(wanted="on", applied="on")


def tick_v02():
    with LOCK:
        hits = W.get("viewerHits", {})
        for ip in [ip for ip, t in hits.items() if t < now() - 20]:
            hits.pop(ip)
        changed = []
        for sh in W.get("shares", {}).values():
            s = W["sim"].get(sh["printerId"]) or {}
            if sh["state"] == "active" and (s.get("state") not in ("printing", "paused") or s.get("file") != sh["fileName"]):
                other = s.get("state") in ("printing", "paused")
                sh.update(state="expired" if other else "ended", endedAt=now(), expiresAt=None if other else now() + 3600)
                changed.append(sh)
            elif sh["state"] == "ended" and (sh["expiresAt"] or 0) < now():
                sh["state"] = "expired"
                changed.append(sh)
            n = min(3, len(hits)) if sh["state"] in LIVE_STATES else 0
            if n != sh["viewers"]:
                sh["viewers"] = n
                changed.append(sh)
    for sh in changed:
        push_share(sh)
    if changed and not any(x["state"] in LIVE_STATES for x in W["shares"].values()):
        set_funnel("off")


def main():
    ap = argparse.ArgumentParser(description="MakerSlice Web API mock (frontend development)")
    ap.add_argument("--port", type=int, default=28095)
    ap.add_argument("--scenario", default="many")
    ap.add_argument("--upload-kbps", type=int, default=0, help="throttle uploads to simulate the slow Tailscale relay")
    ap.add_argument("--preview-bin", type=Path, help="serve this MSPV file (API.md 19.3) as the U1 preview instead of the synthetic one")
    ap.add_argument("--slice-seconds", type=float, default=12.0, help="how long the fake OrcaSlicer 'rechnet'")
    args = ap.parse_args()
    Handler.upload_kbps = args.upload_kbps
    OPTS["slice_seconds"] = args.slice_seconds
    if args.preview_bin:
        data = args.preview_bin.read_bytes()
        if data[:4] != b"MSPV":
            ap.error("--preview-bin is not an MSPV file")
        OPTS["preview_bin"] = data
    scenario(args.scenario)
    threading.Thread(target=ticker, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    print(f"mock on http://127.0.0.1:{args.port}/ (scenario {args.scenario})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
