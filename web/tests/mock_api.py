#!/usr/bin/env python3
"""Mock of the makerslice-web API (web/API.md) for developing and checking the frontend. Standard library only.

Serves web/static/ and fakes three printers (Snapmaker U1 printing with multiACE, Bambu Lab P1S idle, Kobra S1 offline),
live events, commands, file list, uploads (gzip is really unpacked and counted), camera pictures and the event log.
It never talks to a real printer. Listens on 127.0.0.1 only.

    python3 -I web/tests/mock_api.py --port 28095 [--upload-kbps 400]

Test hooks (not part of the API): GET /__mock/scenario?name=many|one|none|paused|error switches the fixture.
"""
from __future__ import annotations

import argparse
import json
import math
import queue
import re
import struct
import threading
import time
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

STATIC = Path(__file__).resolve().parent.parent / "static"
CSP = ("default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; script-src 'self'; style-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".webmanifest": "application/manifest+json", ".json": "application/json"}
MAX_UPLOAD = 512 * 1024 * 1024
U1, P1S, KOBRA = "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87", "A1B2C3D4-0000-4000-8000-00000000B001", "A1B2C3D4-0000-4000-8000-00000000C001"

SESSION = {
    "user": {"login": "felix@github", "name": "Felix"}, "version": "0.1.0-mock",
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


def scenario(name: str) -> None:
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
            log("info", "Licht an", "Snapmaker U1", U1, t=now() - 120)
        W["files"] = [{"path": f"Teil_{i:02d}.gcode", "name": f"Teil_{i:02d}.gcode", "size": 1_200_000 + i * 731_000,
                       "modified": now() - i * 5400} for i in range(1, 19)]
        W["files"][0].update(path="Ableton-Move-Staender_PETG.gcode", name="Ableton-Move-Staender_PETG.gcode", size=23_068_672)
    broadcast("hello", hello())


def log(level, message, source, pid, t=None):
    with LOCK:
        W["logid"] += 1
        e = {"id": W["logid"], "time": t or now(), "level": level, "message": message, "source": source, "printerId": pid}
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
            "status": status_for(pid) if online else None}


def find(pid):
    return next((p for p in W["printers"] if p["id"] == pid), None)


def hello():
    with LOCK:
        return {"printers": W["printers"], "states": {p["id"]: state_for(p["id"]) for p in W["printers"]},
                "uploads": list(W["jobs"].values()), "lastLogId": W["log"][0]["id"] if W["log"] else 0, "serverTime": now()}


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
        rows.append(b"\x00" + base)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, hgt, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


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
    def do_DELETE(self): self.dispatch()
    def do_HEAD(self): self.dispatch()

    def dispatch(self):
        try:
            self.guard()
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            path = url.path
            if path.startswith("/__mock/scenario"):
                scenario(q.get("name", "many"))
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
            if rest == ["files"] and m == "GET":
                if p["kind"] != "moonraker":
                    raise ApiError(409, "unsupported", "Dieser Drucker zeigt seine Dateien nicht an.")
                time.sleep(0.3)
                return self.reply(200, {"files": W["files"], "total": len(W["files"])})
            if rest == ["camera.jpg"]:
                return self.camera(p)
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


def main():
    ap = argparse.ArgumentParser(description="MakerSlice Web API mock (frontend development)")
    ap.add_argument("--port", type=int, default=28095)
    ap.add_argument("--scenario", default="many")
    ap.add_argument("--upload-kbps", type=int, default=0, help="throttle uploads to simulate the slow Tailscale relay")
    args = ap.parse_args()
    Handler.upload_kbps = args.upload_kbps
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
