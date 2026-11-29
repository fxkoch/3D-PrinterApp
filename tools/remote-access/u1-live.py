#!/usr/bin/env python3
"""Read-only live page for one print on the Snapmaker U1: camera picture (about one per second) and print status.

Runs on the printer, listens on 127.0.0.1 only and is published with Tailscale Funnel under a secret path:

    python3 u1-live.py <secret> [title] &
    tailscale --socket=/run/tailscale/tailscaled.sock funnel --bg 8765

The page can only look: towards Moonraker it sends GET requests for status, file metadata and the camera picture, plus
the camera wake-up call that Snapmaker's own apps make (camera.start_monitor). Nothing that controls the printer.
One hour after the print has ended (or after 30 hours at the latest) it switches the Funnel off and exits.
Only the standard library is used (the U1 has Python 3.11).
"""
from __future__ import annotations

import base64
import html
import http.server
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

PORT = 8765
MOONRAKER = "http://127.0.0.1:7125"
TAILSCALE = ["/userdata/tailscale/tailscale", "--socket=/run/tailscale/tailscaled.sock"]
OFF_AFTER_END = 3600
MAX_RUNTIME = 30 * 3600
VIEWER_TIMEOUT = 30          # the camera is only woken while someone looked within the last 30 s

SECRET = sys.argv[1] if len(sys.argv) > 1 else ""
TITLE = sys.argv[2] if len(sys.argv) > 2 else "3D-Druck live"
if len(SECRET) < 12:
    sys.exit("usage: u1-live.py <secret of at least 12 characters> [title]")

lock = threading.Lock()
picture: bytes | None = None
picture_time = 0.0
status: dict = {"state": "unbekannt"}
last_view = 0.0
started = time.time()


def log(message: str) -> None:
    print(time.strftime("%H:%M:%S"), message, flush=True)


def get(path: str, timeout: float = 5) -> tuple[bytes, dict]:
    with urllib.request.urlopen(MOONRAKER + path, timeout=timeout) as r:
        return r.read(), dict(r.headers)


def wake_camera() -> None:
    """camera.start_monitor over Moonraker's websocket (the HTTP transport does not offer it)."""
    s = socket.create_connection(("127.0.0.1", 7125), timeout=5)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall(("GET /websocket HTTP/1.1\r\nHost: 127.0.0.1:7125\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        if b" 101 " not in s.recv(4096).split(b"\r\n", 1)[0]:
            raise OSError("websocket refused")
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "camera.start_monitor",
                              "params": {"domain": "lan", "interval": 0}}).encode()
        mask = os.urandom(4)
        header = bytes([0x81, 0x80 | len(payload)]) if len(payload) < 126 else bytes([0x81, 0x80 | 126]) + struct.pack(">H", len(payload))
        s.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        s.settimeout(2)
        try:
            s.recv(4096)
        except OSError:
            pass
        s.sendall(bytes([0x88, 0x80]) + os.urandom(4))
    finally:
        s.close()


def camera_loop() -> None:
    global picture, picture_time
    last_wake = 0.0
    while True:
        if time.time() - last_view > VIEWER_TIMEOUT:
            time.sleep(1)
            continue
        try:
            if time.time() - last_wake > 5:
                last_wake = time.time()
                wake_camera()
            data, _ = get("/server/files/camera/monitor.jpg?t=%d" % time.time())
            if data[:2] == b"\xff\xd8":
                with lock:
                    if data != picture:
                        picture, picture_time = data, time.time()
        except Exception as e:  # keep running, the next round tries again
            log(f"Kamera: {e}")
            time.sleep(2)
        time.sleep(1)


metadata_cache: dict[str, dict] = {}

STATES = {"printing": "Druckt", "paused": "Pausiert", "complete": "Fertig", "cancelled": "Abgebrochen",
          "error": "Fehler", "standby": "Wartet auf den Start"}


def read_status() -> dict:
    query = "print_stats&display_status&virtual_sdcard&heater_bed&toolhead&extruder&extruder1&extruder2&extruder3"
    raw = json.loads(get("/printer/objects/query?" + query)[0])["result"]["status"]
    ps = raw.get("print_stats", {})
    filename = ps.get("filename") or ""
    meta = {}
    if filename:
        if filename not in metadata_cache:
            try:
                metadata_cache[filename] = json.loads(get("/server/files/metadata?filename=" + urllib.parse.quote(filename))[0])["result"]
            except Exception:
                metadata_cache[filename] = {}
        meta = metadata_cache[filename]
    progress = raw.get("display_status", {}).get("progress") or raw.get("virtual_sdcard", {}).get("progress") or 0.0
    estimate = meta.get("estimated_time")
    remaining = estimate * (1 - progress) if estimate and progress > 0 else estimate if estimate else None
    tool = raw.get("toolhead", {}).get("extruder") or "extruder"
    nozzle = raw.get(tool, {})
    bed = raw.get("heater_bed", {})
    info = ps.get("info") or {}
    state = ps.get("state", "unbekannt")
    return {
        "state": state,
        "state_text": STATES.get(state, state),
        "file": filename.rsplit("/", 1)[-1],
        "progress": progress,
        "elapsed": ps.get("total_duration") or 0,
        "remaining": remaining if state in ("printing", "paused") else None,
        "layer": info.get("current_layer"),
        "layers": info.get("total_layer") or meta.get("layer_count"),
        "nozzle": [nozzle.get("temperature"), nozzle.get("target")],
        "bed": [bed.get("temperature"), bed.get("target")],
        "filament_g": meta.get("filament_weight_total"),
    }


def status_loop() -> None:
    global status
    seen_printing = False
    ended_at = None
    while True:
        try:
            s = read_status()
            with lock:
                status = s
            if s["state"] in ("printing", "paused"):
                if not seen_printing:
                    log(f"Druck läuft: {s['file']}")
                seen_printing, ended_at = True, None
            elif seen_printing and ended_at is None:
                ended_at = time.time()
                log(f"Druck beendet ({s['state']}), Seite geht in {OFF_AFTER_END // 60} min offline")
        except Exception as e:
            log(f"Status: {e}")
        if (ended_at and time.time() - ended_at > OFF_AFTER_END) or time.time() - started > MAX_RUNTIME:
            shut_down()
        time.sleep(3 if time.time() - last_view < VIEWER_TIMEOUT else 15)


def shut_down() -> None:
    log("Funnel aus, Ende")
    subprocess.run(TAILSCALE + ["serve", "reset"], timeout=20)
    os._exit(0)


PAGE = """<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>__TITLE__</title>
<style>
:root{color-scheme:dark;--bg:#111315;--card:#1b1e21;--text:#e8eaec;--muted:#9aa1a8;--accent:#4fb37a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.4 system-ui,-apple-system,sans-serif}
main{max-width:900px;margin:0 auto;padding:16px}h1{font-size:1.2rem;margin:0 0 12px}
.cam{position:relative;background:#000;border-radius:12px;overflow:hidden;aspect-ratio:16/9}
.cam img{width:100%;height:100%;object-fit:contain;display:block}
.cam span{position:absolute;right:8px;bottom:8px;background:#000a;padding:2px 8px;border-radius:6px;font-size:.8rem;color:var(--muted)}
.card{background:var(--card);border-radius:12px;padding:14px 16px;margin-top:12px}
.bar{height:10px;background:#2a2e33;border-radius:5px;overflow:hidden;margin:8px 0 4px}.bar div{height:100%;background:var(--accent);width:0}
.row{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}.big{font-size:1.6rem;font-weight:600}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-top:10px}
.grid div{color:var(--muted);font-size:.85rem}.grid b{display:block;color:var(--text);font-size:1.05rem;font-weight:600}
footer{color:var(--muted);font-size:.8rem;margin-top:12px}
</style></head><body><main>
<h1>__TITLE__</h1>
<div class="cam"><img id="cam" alt="Kamera"><span id="age">Kamera startet …</span></div>
<div class="card">
 <div class="row"><span id="state" class="big">…</span><span id="pct" class="big"></span></div>
 <div class="bar"><div id="bar"></div></div>
 <div class="grid">
  <div>Restzeit<b id="rem">–</b></div><div>Fertig um<b id="eta">–</b></div>
  <div>Läuft seit<b id="el">–</b></div><div>Schicht<b id="layer">–</b></div>
  <div>Düse<b id="noz">–</b></div><div>Bett<b id="bed">–</b></div>
 </div>
</div>
<footer>Nur zum Zuschauen. Das Bild kommt etwa einmal pro Sekunde.</footer>
</main><script>
const $=id=>document.getElementById(id);const cam=$('cam'),state=$('state'),pct=$('pct'),bar=$('bar'),rem=$('rem'),eta=$('eta'),
 el=$('el'),layer=$('layer'),noz=$('noz'),bed=$('bed'),age=$('age');let loading=false;
function dur(s){if(s==null)return'–';s=Math.round(s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?h+' h '+m+' min':m+' min'}
function t(v){return v&&v[0]!=null?Math.round(v[0])+' °C'+(v[1]?' / '+Math.round(v[1])+' °C':''):'–'}
function pic(){if(loading)return;loading=true;const i=new Image();i.onload=()=>{cam.src=i.src;loading=false};i.onerror=()=>{loading=false};i.src='bild.jpg?t='+Date.now()}
async function stat(){try{const s=await (await fetch('status.json?t='+Date.now(),{cache:'no-store'})).json();
 const p=Math.round((s.progress||0)*1000)/10;
 state.textContent=s.state_text;pct.textContent=s.state==='printing'||s.state==='paused'||s.state==='complete'?p+' %':'';
 bar.style.width=(s.progress||0)*100+'%';rem.textContent=dur(s.remaining);
 eta.textContent=s.remaining!=null?new Date(Date.now()+s.remaining*1000).toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'}):'–';
 el.textContent=s.elapsed?dur(s.elapsed):'–';layer.textContent=s.layer!=null&&s.layers?s.layer+' / '+s.layers:'–';
 noz.textContent=t(s.nozzle);bed.textContent=t(s.bed);
 age.textContent=s.picture_age==null?'Kamera startet …':s.picture_age<10?'live':'Bild von vor '+dur(s.picture_age);
}catch(e){state.textContent='Keine Verbindung'}}
pic();stat();setInterval(pic,1500);setInterval(stat,5000);
</script></body></html>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "live"
    sys_version = ""

    def log_message(self, *args) -> None:
        pass

    def send(self, code: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self) -> None:
        global last_view
        path = urllib.parse.urlsplit(self.path).path
        base = "/" + SECRET
        if path == base:
            self.send_response(301)
            self.send_header("Location", base + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == base + "/":
            self.send(200, PAGE.replace("__TITLE__", html.escape(TITLE)).encode(), "text/html; charset=utf-8")
        elif path == base + "/bild.jpg":
            last_view = time.time()
            with lock:
                data = picture
            if data:
                self.send(200, data, "image/jpeg")
            else:
                self.send(503, b"Kamera startet")
        elif path == base + "/status.json":
            last_view = time.time()
            with lock:
                s = dict(status)
                s["picture_age"] = round(time.time() - picture_time) if picture else None
            self.send(200, json.dumps(s).encode(), "application/json")
        else:
            self.send(404, b"Nicht gefunden")

    do_HEAD = do_GET


def main() -> None:
    threading.Thread(target=camera_loop, daemon=True).start()
    threading.Thread(target=status_loop, daemon=True).start()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    log(f"Live-Seite auf 127.0.0.1:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
