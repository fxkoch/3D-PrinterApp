"""Moonraker (Snapmaker U1, Kobra S1 with Rinkhals), port 7125: /printer/objects/query, print control, M104/M140/M220,
/server/files/list, streaming multipart upload, gcode_store, camera wake-up over the WebSocket. Port of MoonrakerClient.kt."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import zlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from urllib.parse import quote, urljoin

import aiohttp

from .. import constants
from ..errors import PrinterError, UnreachableError, UnsupportedError
from ..status import QUERY_OBJECTS, PrinterStatus, num
from .base import (NOT_READABLE, Driver, Event, GcodeTooLarge, GcodeUnavailable, MultipartFile, Progress, http, read_body,
                   wrap_network)

log = logging.getLogger("makerslice.moonraker")

WAKE_INTERVAL = 5.0
FRAME_INTERVAL = 0.2        # ≈ 5 pictures a second while watched (the U1 writes about that many; 1/s felt jerky)
WEB_PORT = 80               # the printer's web frontend (relative webcam URLs); tests point it at a fake


# "B:70.1 /70.0 C:37.2 /0.0 T0:23.2 /0.0 …" – M105 answers that other clients (touch screen, camera page) ask for
# every few seconds. They would push every real console message out of the bounded log, so they are left out.
TEMPERATURE_REPORT = re.compile(r"^(ok\s+)?([A-Z]\d*:\s*-?[\d.]+\s*/\s*-?[\d.]+\s*)+$")
PARTIAL_RETRY = 0.3


def complete_jpeg(data: bytes) -> bool:
    """A whole JPEG ends with the EOI marker FF D9 (some encoders pad a few bytes after it)."""
    return data[:2] == b"\xff\xd8" and b"\xff\xd9" in data[-16:]

class MoonrakerDriver(Driver):
    kind = "moonraker"
    speed_control = "percent"
    lists_files = True
    camera_kind = "snapshot"

    def __init__(self, conn) -> None:
        super().__init__(conn)
        port = conn.explicit_port or constants.KINDS["moonraker"]["defaultPort"]
        self.base = f"http://{conn.host_only}:{port}"
        self.ws_url = f"ws://{conn.host_only}:{port}/websocket"
        self.firmware: str | None = None
        self._console_seen = 0.0
        self._snapshot_url: str | None = None
        # A light that is a Moonraker power device (Rinkhals on the Kobra S1: "chamber_light"): looked up once, then its
        # state is what was last set – the device list is not polled (GoKlipper printers are asked as little as possible)
        self._light_device: str | None = None
        self._light_looked = False
        self._light_on: bool | None = None

    def _headers(self) -> dict:
        return {"X-Api-Key": self.conn.secret} if self.conn.secret else {}

    async def _request(self, method: str, path: str, *, timeout: float | None = None, **kw) -> dict:
        t = aiohttp.ClientTimeout(total=None, connect=8, sock_connect=8, sock_read=timeout or 15)
        try:
            async with http().request(method, self.base + path, headers={**self._headers(), **kw.pop("headers", {})},
                                      timeout=t, **kw) as r:
                body = await r.read()
        except Exception as e:  # noqa: BLE001
            raise wrap_network(e) from e
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = None
        if not 200 <= r.status < 300:
            message = None
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                message = data["error"].get("message")
            raise PrinterError(f"Drucker meldet Fehler {r.status}: {message or f'HTTP {r.status}'}")
        if not isinstance(data, dict):
            raise PrinterError("Unerwartete Antwort vom Drucker.")
        return data

    async def _get(self, path: str, **kw) -> dict:
        return await self._request("GET", path, **kw)

    async def _post(self, path: str, **kw) -> dict:
        return await self._request("POST", path, **kw)

    # --- status ------------------------------------------------------------------------------------------------------
    async def status(self) -> PrinterStatus:
        q = "&".join(quote(o) for o in QUERY_OBJECTS)
        data = await self._get("/printer/objects/query?" + q)
        st = (data.get("result") or {}).get("status")
        if not isinstance(st, dict):
            raise PrinterError("Unerwartete Antwort vom Drucker.")
        s = PrinterStatus().apply_moonraker(st)
        if self.firmware is None:
            try:
                info = (await self._get("/printer/info")).get("result") or {}
                self.firmware = info.get("software_version") or ""
            except PrinterError:
                self.firmware = ""
        s.firmware = self.firmware or None
        if s.lightOn is None:
            await self._find_light()
            if self._light_device:
                s.lightOn = self._light_on
        self.last_status = s
        return s

    async def _find_light(self) -> None:
        if self._light_looked:
            return
        try:
            devices = ((await self._get("/machine/device_power/devices")).get("result") or {}).get("devices") or []
        except PrinterError:
            devices = []          # no power component: no such light (asked again after a reconnect)
        self._light_looked = True
        for d in devices:
            if isinstance(d, dict) and isinstance(d.get("device"), str) and "light" in d["device"].lower():
                self._light_device = d["device"]
                self._light_on = d.get("status") == "on"
                return

    # --- commands ----------------------------------------------------------------------------------------------------
    # Moonraker answers when the printer's macro is done: the U1's RESUME reheats, reloads from the ACE and purges
    # (16 s on 2026-12-12, after 15 s MakerSlice called it failed while it worked – and every retry queued another
    # RESUME). PAUSE / CANCEL park the head and retract. Two minutes each.
    MACRO_TIMEOUT = 120

    async def pause(self) -> None:
        await self._post("/printer/print/pause", timeout=self.MACRO_TIMEOUT)

    async def resume(self) -> None:
        await self._post("/printer/print/resume", timeout=self.MACRO_TIMEOUT)

    async def cancel(self) -> None:
        await self._post("/printer/print/cancel", timeout=self.MACRO_TIMEOUT)

    async def emergency_stop(self) -> None:
        """Klipper M112: motors and heaters off at once, also in the middle of a macro. Klipper then stands in
        "shutdown" until firmware_restart()."""
        await self._post("/printer/emergency_stop", timeout=10)

    async def firmware_restart(self) -> None:
        await self._post("/printer/firmware_restart", timeout=30)

    async def run_gcode(self, script: str, timeout: float = 10) -> None:
        await self._post("/printer/gcode/script?script=" + quote(script, safe=""), timeout=timeout)

    async def set_bed_temperature(self, t: int) -> None:
        await self.run_gcode(f"M140 S{t}")

    async def set_tool_temperature(self, tool: int, t: int) -> None:
        await self.run_gcode(f"M104 T{tool} S{t}")

    def has_light(self, status: PrinterStatus | None) -> bool:
        # The U1's cavity LED (reported with color_data), or a power device named "…light" (the Kobra S1 on Rinkhals)
        return status is not None and status.lightOn is not None

    async def set_light(self, on: bool) -> None:
        if self.last_status is not None and not self.has_light(self.last_status):
            raise UnsupportedError("Dieser Drucker meldet kein Licht, das sich schalten lässt.")
        if self._light_device:
            await self._post("/machine/device_power/device?device=" + quote(self._light_device, safe="")
                             + "&action=" + ("on" if on else "off"))
            self._light_on = on
            if self.last_status is not None:
                self.last_status.lightOn = on
            return
        # Klipper has no standard light object; the U1 exposes its cavity LED.
        await self.run_gcode("SET_LED LED=cavity_led WHITE=1" if on else "SET_LED LED=cavity_led WHITE=0")

    async def set_speed_percent(self, percent: int) -> None:
        lo, hi = constants.SPEED_PERCENT["min"], constants.SPEED_PERCENT["max"]
        await self.run_gcode(f"M220 S{max(lo, min(hi, percent))}")

    async def set_speed_mode(self, mode: int) -> None:
        await self.set_speed_percent(constants.SPEED_PERCENT["presets"][max(1, min(3, mode)) - 1]["percent"])

    # --- files -------------------------------------------------------------------------------------------------------
    async def files(self) -> list[dict]:
        data = await self._get("/server/files/list?root=gcodes")
        items = data.get("result")
        if not isinstance(items, list):
            raise PrinterError("Unerwartete Antwort vom Drucker.")
        out = []
        for o in items:
            if not isinstance(o, dict) or not isinstance(o.get("path"), str):
                continue
            out.append({"path": o["path"], "name": o["path"].rsplit("/", 1)[-1],
                        "size": int(num(o.get("size")) or 0), "modified": num(o.get("modified")) or 0.0})
        out.sort(key=lambda f: f["modified"], reverse=True)
        return out

    async def _before_print(self) -> None:
        """Snapmaker U1: measure the bed before every print. The firmware skips BED_MESH_CALIBRATE in the start G-code
        while its preference auto_bed_leveling is off and then prints on an old mesh – after the build plate was taken
        off for the nozzle-offset calibration the first layer did not stick on one side (2026-12-06). The preference
        can only be set while idle, so right before the start."""
        if self.conn.model != "snapmakerU1":
            return
        prefs = self.start_prefs() if callable(getattr(self, "start_prefs", None)) else {}
        # The other start options of the printer's print dialog (hub.START_PREFS), set together with the bed mesh.
        flags = (f"BED_LEVEL=1 FLOW_CALIBRATE={int(bool(prefs.get('flow')))} "
                 f"SHAPER_CALIBRATE={int(bool(prefs.get('shaper')))} TIME_LAPSE_CAMERA={int(bool(prefs.get('timelapse')))}")
        # Which spool prints which head of the file (chosen on the page) – always the whole table, so nothing of an
        # aborted earlier start stays behind. Only allowed before the print (firmware), like the preferences.
        m = self.head_map() if callable(getattr(self, "head_map", None)) else None
        table = (m or []) + list(range(len(m or []), 4))
        try:
            await self.run_gcode("\n".join(f"SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER={i} MAP_EXTRUDER={table[i]}"
                                           for i in range(4)), timeout=15)
        except PrinterError as e:
            if m:
                raise PrinterError(f"Spulen-Zuordnung nicht gesetzt: {e}") from e
        if prefs.get("sameColor"):
            # an empty spool only switches to a head with the same material AND colour, otherwise the print pauses
            flags += " AUTO_REPLENISH_FILAMENT=1 REPLENISH_IGNORE_COLOR=0"
        try:
            await self.run_gcode(f"SET_PRINT_PREFERENCES {flags}", timeout=15)
        except PrinterError as e:
            self.log("warning", f"Bettvermessung vor dem Druck nicht eingeschaltet: {e}")

    async def start_file(self, path: str) -> None:
        await self._before_print()
        await self._post("/printer/print/start?filename=" + quote(path, safe="/"))

    async def upload(self, path: Path, name: str, start_print: bool, progress: Progress,
                     starting: Callable[[], None]) -> None:
        if start_print:
            await self._before_print()
        mp = MultipartFile([("root", "gcodes"), ("print", "true" if start_print else "false")], "file", name, path)

        def report(sent: int, total: int) -> None:
            progress(sent, total)
            if start_print and sent >= total:
                starting()
        data = await self._post("/server/files/upload", data=mp.body(report), timeout=600,
                                headers={"Content-Type": mp.content_type, "Content-Length": str(mp.length)})
        result = data.get("result") if isinstance(data.get("result"), dict) else data
        item = result.get("item")
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            # Moonraker confirms a stored file with item.path; anything else (e.g. an empty {"result": {}}) is no upload.
            raise PrinterError("Der Drucker hat das Hochladen nicht bestätigt.")
        if start_print and result.get("print_started") is False and not result.get("print_queued"):
            raise PrinterError("Die Datei ist hochgeladen, aber der Drucker hat den Druck nicht gestartet. "
                               "Druckt er schon oder meldet er einen Fehler?")

    # --- 3D preview (API.md 19.1, read only) ------------------------------------------------------------------------
    async def stat_gcode(self, path: str) -> tuple[int, float | None] | None:
        try:
            data = await self._get("/server/files/metadata?filename=" + quote(path, safe="/"))
        except PrinterError as e:
            if str(e).startswith("Drucker meldet Fehler 404"):
                return None
            raise
        r = data.get("result") if isinstance(data.get("result"), dict) else {}
        size = num(r.get("size"))
        if size is None:
            return None
        return int(size), num(r.get("modified"))

    async def download_gcode(self, path: str, target: Path, limit: int, progress: Progress) -> Path:
        """GET /server/files/gcodes/<path> streamed to `target` in 256 KB blocks (never in memory)."""
        url = self.base + "/server/files/gcodes/" + quote(path, safe="/")
        t = aiohttp.ClientTimeout(total=None, connect=8, sock_connect=8, sock_read=60)
        try:
            async with http().get(url, headers=self._headers(), timeout=t) as r:
                if r.status in (403, 404):
                    raise GcodeUnavailable(NOT_READABLE)
                if r.status != 200:
                    raise PrinterError(f"Drucker meldet Fehler {r.status}: HTTP {r.status}")
                total = r.content_length
                if total is not None and total > limit:
                    raise GcodeTooLarge()
                done = 0
                with open(target, "wb") as f:
                    async for chunk in r.content.iter_chunked(256 * 1024):
                        done += len(chunk)
                        if done > limit:
                            raise GcodeTooLarge()
                        f.write(chunk)
                        progress(done, total or 0)
        except PrinterError:
            target.unlink(missing_ok=True)
            raise
        except Exception as e:  # noqa: BLE001
            target.unlink(missing_ok=True)
            raise wrap_network(e) from e
        return target

    # --- job history (printer page "Letzte Drucke") ------------------------------------------------------------------
    async def history(self, limit: int = 30) -> list[dict]:
        data = await self._get(f"/server/history/list?limit={int(limit)}&order=desc")
        jobs = (data.get("result") or {}).get("jobs")
        out = []
        for j in jobs if isinstance(jobs, list) else []:
            if not isinstance(j, dict) or not isinstance(j.get("filename"), str):
                continue
            meta = j.get("metadata") if isinstance(j.get("metadata"), dict) else {}
            out.append({"file": j["filename"], "status": str(j.get("status") or ""), "start": num(j.get("start_time")),
                        "end": num(j.get("end_time")), "printSeconds": num(j.get("print_duration")),
                        "totalSeconds": num(j.get("total_duration")), "filamentMm": num(j.get("filament_used")),
                        "exists": bool(j.get("exists", True)),
                        "layers": num(meta.get("layer_count")) if meta else None,
                        # which slice it was (library marks: same file name, other version?)
                        "estimate": num(meta.get("estimated_time")) if meta else None})
        # GoKlipper (Kobra S1 on Rinkhals) books a print that ran to its end as "cancelled" while print_stats says
        # "complete" (2026-12-19, calibration plate): the newest job follows print_stats
        s = self.last_status
        if out and s is not None and s.state == "complete" and out[0]["status"] == "cancelled" \
                and s.fileName and out[0]["file"].rsplit("/", 1)[-1] == s.fileName.rsplit("/", 1)[-1]:
            out[0]["status"] = "completed"
        return out

    async def object_lines(self, path: str, limit: int = 8 * 1024 * 1024) -> list[str]:
        """EXCLUDE_OBJECT_DEFINE lines from the start of a printer file (HTTP range; stops at the first layer)."""
        t = aiohttp.ClientTimeout(total=90, connect=8, sock_connect=8, sock_read=20)
        out: list[str] = []
        got, buf = 0, b""
        try:
            async with http().get(self.base + "/server/files/gcodes/" + quote(path, safe="/"), timeout=t,
                                  headers={**self._headers(), "Range": f"bytes=0-{limit - 1}"}) as r:
                if r.status not in (200, 206):
                    raise PrinterError(f"Datei nicht lesbar (HTTP {r.status}).")
                async for chunk in r.content.iter_chunked(65536):
                    got += len(chunk)
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    out += [ln.decode("utf-8", "replace") for ln in lines if ln.startswith(b"EXCLUDE_OBJECT_DEFINE")]
                    if got >= limit or (out and any(ln.startswith((b";LAYER_CHANGE", b"; CHANGE_LAYER")) for ln in lines)):
                        break
        except PrinterError:
            raise
        except Exception as e:  # noqa: BLE001
            raise wrap_network(e) from e
        return out

    async def file_estimate(self, name: str) -> float | None:
        """The slicer's estimated print time of a printer file in seconds (metadata "estimated_time")."""
        from urllib.parse import quote as q
        data = await self._get(f"/server/files/metadata?filename={q(name)}")
        t = (data.get("result") or {}).get("estimated_time")
        return float(t) if isinstance(t, (int, float)) and t > 0 else None

    async def file_types(self, name: str) -> list[str] | None:
        """Filament type per extruder of a printer file (metadata "filament_type" = "PETG;PETG;PETG;PLA")."""
        from urllib.parse import quote as q
        data = await self._get(f"/server/files/metadata?filename={q(name)}")
        t = (data.get("result") or {}).get("filament_type")
        return [x.strip() for x in t.split(";")][:4] if isinstance(t, str) and t else None

    async def file_grams(self, name: str) -> list[float] | None:
        """Filament per extruder in grams of a printer file (Moonraker metadata "filament_weight"); a single-tool file
        (Kobra S1: Anycubic Slicer Next) only has "filament_weight_total" – that is head 0."""
        from urllib.parse import quote
        data = await self._get(f"/server/files/metadata?filename={quote(name)}")
        r = data.get("result") or {}
        w = r.get("filament_weight")
        if isinstance(w, list) and w and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in w):
            return [float(x) for x in w]
        total = r.get("filament_weight_total")
        if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0:
            return [float(total)]
        return None

    # --- console -----------------------------------------------------------------------------------------------------
    async def recent_events(self) -> list[Event]:
        data = await self._get("/server/gcode_store?count=100")
        store = (data.get("result") or {}).get("gcode_store")
        out = []
        newest = self._console_seen
        for item in store if isinstance(store, list) else []:
            if not isinstance(item, dict) or item.get("type") != "response" or not isinstance(item.get("message"), str):
                continue
            t = num(item.get("time")) or 0.0
            if t <= self._console_seen:
                continue
            newest = max(newest, t)
            msg = item["message"]
            level = "error" if msg.startswith("!!") else "warning" if "warn" in msg.lower() else "info"
            text = msg.strip("!/ ").strip()
            if text and not TEMPERATURE_REPORT.match(text):
                out.append(Event(level, text, t))
        self._console_seen = newest
        return out

    # --- camera ------------------------------------------------------------------------------------------------------
    async def _camera_url(self) -> tuple[str, bool]:
        """(snapshot URL, needs the U1 wake-up)."""
        monitor = self.base + "/server/files/camera/monitor.jpg"
        if self._snapshot_url is None:
            snapshot = None
            if self.conn.model != "snapmakerU1":           # the U1 writes its picture to monitor.jpg (wake-up)
                try:
                    cams = ((await self._get("/server/webcams/list")).get("result") or {}).get("webcams") or []
                    cam = next((c for c in cams if isinstance(c, dict) and c.get("enabled", True)), None)
                    snapshot = cam.get("snapshot_url") if cam else None
                except PrinterError:
                    return monitor, True                    # not kept: the list is asked again next time
            if not isinstance(snapshot, str) or not snapshot:
                self._snapshot_url = monitor
            elif snapshot.startswith("http"):
                self._snapshot_url = snapshot
            else:
                # Relative URLs are served by the web frontend on port 80, not by Moonraker (Kobra S1 with Rinkhals:
                # "/webcam/?action=snapshot").
                port = "" if WEB_PORT == 80 else f":{WEB_PORT}"
                self._snapshot_url = urljoin(f"http://{self.conn.host_only}{port}/", snapshot)
        return self._snapshot_url, self._snapshot_url == monitor

    async def wake_camera(self) -> None:
        """camera.start_monitor over Moonraker's WebSocket – the U1 only writes pictures while asked every few seconds
        (HTTP JSON-RPC rejects this method)."""
        msg = {"jsonrpc": "2.0", "id": 1, "method": "camera.start_monitor", "params": {"domain": "lan", "interval": 0}}
        try:
            async with http().ws_connect(self.ws_url, headers=self._headers(), timeout=aiohttp.ClientWSTimeout(ws_close=2),
                                         heartbeat=None, max_msg_size=1024 * 1024, autoping=True) as ws:
                await ws.send_str(json.dumps(msg))
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    try:
                        m = await asyncio.wait_for(ws.receive(), deadline - time.monotonic())
                    except asyncio.TimeoutError:
                        break
                    if m.type != aiohttp.WSMsgType.TEXT:
                        break
                    if '"id": 1' in m.data or '"id":1' in m.data:
                        break
        except Exception as e:  # noqa: BLE001
            raise wrap_network(e) from e

    async def camera_frames(self) -> AsyncIterator[bytes]:
        url, wake = await self._camera_url()
        last_wake = 0.0
        last_crc = None
        etag = None
        partial = False
        while True:
            if partial:
                partial = False
                await asyncio.sleep(PARTIAL_RETRY)
            started = time.monotonic()
            if wake and started - last_wake >= WAKE_INTERVAL:
                last_wake = started
                try:
                    await self.wake_camera()
                except PrinterError as e:
                    log.info("Kamera wecken fehlgeschlagen (%s): %s", self.conn.name, e)
            headers = {**self._headers(), **({"If-None-Match": etag} if etag else {})}
            try:
                async with http().get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    if r.status == 200:
                        etag = r.headers.get("ETag")
                        data = await read_body(r.content, constants.CAMERA_FRAME_LIMIT)
                        if len(data) <= constants.CAMERA_FRAME_LIMIT and data[:2] == b"\xff\xd8":
                            if not complete_jpeg(data):
                                # The U1 was still writing monitor.jpg: drop the half picture, ask again shortly.
                                etag, partial = None, True
                                continue
                            crc = zlib.crc32(data)
                            if crc != last_crc:
                                last_crc = crc
                                yield data
                    elif r.status not in (304, 404):
                        raise UnreachableError(f"Kamera antwortet mit HTTP {r.status}")
            except PrinterError:
                raise
            except Exception as e:  # noqa: BLE001
                raise wrap_network(e) from e
            await asyncio.sleep(max(0.0, FRAME_INTERVAL - (time.monotonic() - started)))
