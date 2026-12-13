#!/usr/bin/env python3
"""MakerSlice – der Mac als lokaler Slicer der Website (web/API.md 16.7).

Läuft als LaunchAgent (install_mac_worker.sh): hält einen SSH-Tunnel zu netzpi offen, fragt die Website nach
Slice-Aufträgen, slict sie mit dem installierten OrcaSlicer (tools/cloudslice/orca_slice.py, dieselben Profile wie auf
GitHub) und schickt G-Code und result.json zurück. Ist der Mac aus oder schläft, übernimmt GitHub – nichts geht verloren.
Nur Standardbibliothek (läuft mit /usr/bin/python3 3.9)."""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PI = os.environ.get("MAKERSLICE_PI", "felix@192.168.68.76")
PORT = int(os.environ.get("MAKERSLICE_TUNNEL_PORT", "18095"))
HOST = "netzpi.taild99820.ts.net"
HERE = Path(__file__).resolve().parent
ORCA_APP = Path(os.environ.get("MAKERSLICE_ORCA_APP", "/Applications/OrcaSlicer.app"))
ORCA = ORCA_APP / "Contents/MacOS/OrcaSlicer"
RESOURCES = Path(os.environ.get("MAKERSLICE_RESOURCES", str(HERE / "resources")))
WORK = HERE / "jobs"
TEMPLATES = HERE / "templates"     # personalised plates (16.8) – private, only on this Mac
HELLO_EVERY = 300.0
BEAT = 10.0                 # seconds between "still working" calls while OrcaSlicer runs
JOB_TIMEOUT = 45 * 60.0
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
       "-o", "ServerAliveCountMax=3"]
OWNER_CMD = ("sudo -n python3 -c \"import json;print(json.load(open('/var/lib/private/makerslice-web/users.json'))"
             "['owner'])\"")


def log(*a) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def orca_version() -> str:
    try:
        with open(ORCA_APP / "Contents/Info.plist", "rb") as f:
            return str(plistlib.load(f).get("CFBundleShortVersionString", ""))[:20]
    except (OSError, ValueError):
        return ""


class Tunnel:
    """ssh -N -L PORT:127.0.0.1:8095 – restarted when it dies (netzpi rebooted, network gone)."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None

    def ensure(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(SSH + ["-N", "-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{PORT}:127.0.0.1:8095", PI],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(2.0)
        if self.proc.poll() is not None:
            err = (self.proc.stderr.read() if self.proc.stderr else b"").decode("utf-8", "replace").strip()
            self.proc = None
            raise OSError(f"SSH-Tunnel zu {PI} geht nicht: {err[-300:]}")

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()


class Api:
    def __init__(self, login: str) -> None:
        self.base = f"http://127.0.0.1:{PORT}"
        self.headers = {"Host": HOST, "Tailscale-User-Login": login, "Tailscale-User-Name": "Mac-Slicer",
                        "Origin": f"https://{HOST}", "X-MakerSlice": "1"}

    def call(self, method: str, path: str, data=None, ctype: str | None = None, timeout: float = 60.0,
             length: int | None = None) -> tuple[int, bytes]:
        h = dict(self.headers)
        if ctype:
            h["Content-Type"] = ctype
        if length is not None:
            h["Content-Length"] = str(length)
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def json(self, method: str, path: str, body: dict, timeout: float = 30.0) -> int:
        return self.call(method, path, json.dumps(body).encode(), "application/json", timeout)[0]

    def download(self, path: str, target: Path) -> None:
        req = urllib.request.Request(self.base + path, headers=self.headers)
        with urllib.request.urlopen(req, timeout=120) as r, open(target, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)

    def upload(self, path: str, src: Path) -> int:
        with open(src, "rb") as f:
            return self.call("PUT", path, f, "application/octet-stream", timeout=600, length=src.stat().st_size)[0]


def owner_login() -> str:
    out = subprocess.run(SSH + [PI, OWNER_CMD], capture_output=True, text=True, timeout=30)
    login = out.stdout.strip()
    if out.returncode != 0 or not login:
        raise OSError(f"Besitzer auf netzpi nicht lesbar: {out.stderr.strip()[-200:]}")
    return login


def validate(job_dir: Path) -> list[str]:
    """The same G-code check as the GitHub workflow – its problems go into the job's warnings."""
    try:
        printer = json.loads((job_dir / "job.json").read_text())["printer"]
        r = subprocess.run([sys.executable, str(HERE / "validate_gcode.py"), str(job_dir / "result.gcode"), "--printer", printer],
                           capture_output=True, text=True, timeout=600)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return []
    return [ln.strip()[len("FEHLER:"):].strip() for ln in r.stdout.splitlines() if ln.strip().startswith("FEHLER:")][:10]


def templates() -> list[dict]:
    sys.path.insert(0, str(HERE))
    try:
        import name_plate
        return name_plate.templates(TEMPLATES)
    except Exception as e:  # noqa: BLE001 – a broken template must not stop slicing
        log(f"Vorlagen nicht lesbar: {e}")
        return []


def handle_names(api: Api, job: dict) -> None:
    """16.8: build the personalised plate, put the 3MF into the library and start its slice job (comes back to us)."""
    jid = job["id"]
    d = WORK / jid
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    started = time.monotonic()
    try:
        api.download(f"/api/slice/worker/{jid}/files/names.json", d / "names.json")
        req = json.loads((d / "names.json").read_text())
        tdir = TEMPLATES / str(req.get("template", ""))
        if "/" in str(req.get("template", "")) or not (tdir / "template.json").is_file():
            raise ValueError("Unbekannte Vorlage.")
        t = json.loads((tdir / "template.json").read_text())
        names = req["names"]
        out = d / f"{t.get('fileName') or 'Platte'}_{len(names)}x.3mf"
        proc = subprocess.Popen([sys.executable, str(HERE / "name_plate.py"), str(tdir), str(d / "names.json"), str(out)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(d))
        while True:
            try:
                so, se = proc.communicate(timeout=BEAT)
                break
            except subprocess.TimeoutExpired:
                if api.json("POST", f"/api/slice/worker/{jid}/beat", {}) == 404:
                    proc.kill()
                    return
        if proc.returncode != 0 or not out.is_file():
            raise ValueError((se or so or "").strip().splitlines()[-1][:300] if (se or so) else "Platte nicht gebaut.")
        from urllib.parse import quote
        status, body = api.call("POST", f"/api/library/upload?name={quote(out.name)}", open(out, "rb"),
                                "application/octet-stream", timeout=300, length=out.stat().st_size)
        if status not in (200, 201):
            raise ValueError(f"Bibliothek nimmt die Platte nicht an (HTTP {status}): {body[:200]!r}")
        item = json.loads(body)["item"]["id"]
        status, body = api.call("POST", "/api/slice", json.dumps({**t["slice"], "itemId": item}).encode(), "application/json")
        info = {"ok": True, "itemId": item, "count": len(names)}
        if status == 201:
            info["sliceJobId"] = json.loads(body)["job"]["id"]
        else:
            try:
                info["sliceError"] = json.loads(body)["error"]["message"][:300]
            except (ValueError, KeyError, TypeError):
                info["sliceError"] = f"Slicen nicht gestartet (HTTP {status})."
        api.json("POST", f"/api/slice/worker/{jid}/done", info)
        log(f"Namens-Platte {jid}: {len(names)} Namen in {time.monotonic() - started:.0f} s, Slicen {'gestartet' if info.get('sliceJobId') else 'nicht gestartet'}")
    except (OSError, ValueError, KeyError) as e:
        log(f"Namens-Platte {jid}: {e}")
        api.json("POST", f"/api/slice/worker/{jid}/done", {"ok": False, "error": str(e)[:500]})
    finally:
        shutil.rmtree(d, ignore_errors=True)


def handle(api: Api, job: dict) -> None:
    jid = job["id"]
    if not jid.replace("-", "").isalnum():
        return
    if job.get("kind") == "names":
        handle_names(api, job)
        return
    d = WORK / jid
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    started = time.monotonic()
    try:
        for name in job["files"]:
            if "/" in name or name.startswith("."):
                raise ValueError(f"Ungültiger Dateiname {name!r}")
            api.download(f"/api/slice/worker/{jid}/files/{name}", d / name)
        log(f"Auftrag {jid}: {', '.join(job['files'])} geladen – OrcaSlicer {orca_version()} rechnet")
        with open(d / "worker.log", "wb") as out:
            # caffeinate: the Mac does not fall asleep in the middle of a plate
            proc = subprocess.Popen(["/usr/bin/caffeinate", "-i", sys.executable, str(HERE / "orca_slice.py"), str(d),
                                     "--orca", str(ORCA), "--resources", str(RESOURCES),
                                     "--datadir", str(HERE / "orca-data")],
                                    stdout=out, stderr=subprocess.STDOUT, start_new_session=True, cwd=str(d))
            gone = False
            while True:
                try:
                    proc.wait(timeout=BEAT)
                    break
                except subprocess.TimeoutExpired:
                    pass
                status = api.json("POST", f"/api/slice/worker/{jid}/beat", {})
                if status == 404 or time.monotonic() - started > JOB_TIMEOUT:
                    gone = True
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=30)
                    break
        if gone:
            log(f"Auftrag {jid}: abgebrochen (Website hat ihn aufgegeben oder Zeit um)")
            return
        try:
            info = json.loads((d / "result.json").read_text())
        except (OSError, ValueError):
            tail = (d / "worker.log").read_text(errors="replace")[-800:] if (d / "worker.log").exists() else ""
            info = {"ok": False, "error": "OrcaSlicer auf dem Mac ist ohne Ergebnis beendet.\n" + tail}
        if not info.get("ok") and ("(Code -" in str(info.get("error")) or "ohne Ergebnis" in str(info.get("error"))):
            # OrcaSlicer crashed (signal) – a problem of this Mac, not of the model: the website lets GitHub try
            info["retry"] = True
        gcode = d / "result.gcode"
        if info.get("ok") is True and gcode.is_file():
            info["warnings"] = list(info.get("warnings") or []) + [f"G-Code-Prüfung: {w}" for w in validate(d)]
            status = api.upload(f"/api/slice/worker/{jid}/result.gcode", gcode)
            if status != 200:
                log(f"Auftrag {jid}: G-Code nicht angenommen (HTTP {status})")
                return
        elif info.get("ok") is True:
            info = {"ok": False, "error": "OrcaSlicer hat keinen G-Code geschrieben."}
        status = api.json("POST", f"/api/slice/worker/{jid}/done", info)
        log(f"Auftrag {jid}: {'fertig' if info.get('ok') else 'fehlgeschlagen'} in {time.monotonic() - started:.0f} s"
            f" (Antwort {status})" + ("" if info.get("ok") else f" – {str(info.get('error'))[:200]}"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main() -> int:
    if not ORCA.exists():
        log(f"OrcaSlicer fehlt: {ORCA}")
        return 1
    if not (RESOURCES / "profiles").is_dir():
        log(f"Orca-Profile fehlen: {RESOURCES}/profiles – install_mac_worker.sh erneut ausführen")
        return 1
    WORK.mkdir(parents=True, exist_ok=True)
    tunnel, api, version = Tunnel(), None, orca_version()
    log(f"Mac-Slicer gestartet: OrcaSlicer {version}, netzpi {PI}")
    wait = 5.0
    hello_at: float | None = None      # time.monotonic() starts at 0 with this Python – None = announce now
    while True:
        try:
            tunnel.ensure()
            if api is None:
                api = Api(owner_login())
                hello_at = None
            if hello_at is None or time.monotonic() - hello_at > HELLO_EVERY:
                if api.json("POST", "/api/slice/worker/hello", {"name": "Mac", "orca": version, "templates": templates()}) == 200:
                    hello_at = time.monotonic()
            status, body = api.call("GET", f"/api/slice/worker/next?wait=20&name=Mac&orca={version}", timeout=45)
            if status == 204:
                wait = 5.0
                continue
            if status == 200:
                wait = 5.0
                handle(api, json.loads(body)["job"])
                continue
            if status in (401, 403):
                api = None            # owner changed – read again
            hello_at = None            # the website may have restarted: announce the templates again
            log(f"Website antwortet {status}: {body[:200]!r}")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            log(f"Fehler: {e}")
            if isinstance(e, urllib.error.URLError):
                tunnel.close()
            hello_at = None
        time.sleep(wait)
        wait = min(wait * 2, 120.0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
