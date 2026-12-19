"""Part E – Auffälligkeiten und Meldungen über netzpi (API.md 18): the detector watches every printer through
PrinterHub.observers; alerts go into the event log and, as files, into netzpi's spool folder (netzpi sends them to
Telegram – there is no Telegram code here). Without the folder: journal and event log only."""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import time
from collections import deque
from pathlib import Path

from aiohttp import web

from .. import childproc
from ..errors import ApiError
from ..store import write_atomic
from . import camwatch
from .camwatch import SAMPLE_EVERY, CamWatch, PlateRefs, Shot
from .detector import GROUPS, Alert, PrinterWatch
from .spool import MAX_PICTURE, InvalidMessage, Spool

log = logging.getLogger("makerslice.alerts")

GROUP_LIST = [
    {"id": "failures", "name": "Fehler und Abbruch",
     "detail": "Druckfehler, Abbruch, Not-Aus, Klipper aus, Drucker nicht erreichbar, Kamera-Verdacht auf Fehldruck"},
    {"id": "pauses", "name": "Pause und Filament", "detail": "Unerwartete Pause, Filament leer oder verheddert, multiACE-Fehler"},
    {"id": "watch", "name": "Stillstand und Temperatur", "detail": "15 Minuten kein Fortschritt, Kamerabild steht still, Düse oder Bett weicht ab"},
    {"id": "finished", "name": "Druck fertig", "detail": "Wenn ein Druck fertig ist"},
    {"id": "firstLayer", "name": "Erste Schicht", "detail": "Foto, sobald die erste Schicht gedruckt ist"},
]
GROUP_IDS = tuple(g["id"] for g in GROUP_LIST)
SPOOL_PER_HOUR = 20
TESTS_PER_HOUR = 3
LOG_LEVEL = {"alarm": "error", "warnung": "warning", "info": "info"}
SPOOL_OK = "Meldungen gehen an netzpi (Telegram)."
SPOOL_MISSING = "Der Meldungsordner von netzpi fehlt – Meldungen nur im Protokoll."
PICTURE_WAIT = 12.0


END_PICTURE_EVERY, END_PICTURE_MAX_AGE = 30.0, 20 * 60.0
# Kamera-Wächter (API.md 18.4)
CAM_ARTS = ("camStill", "camFailure")
CAM_PICTURE_MAX_AGE = 300.0    # the alert carries the very picture that raised it, if not older
END_SETTLE = 15.0              # after a print ended: the picture of the plate with the part (the U1's bed is down by then)
CANDIDATE_MAX_AGE = 900.0      # the plate check's picture is the "empty plate" of a print started this soon after it
AUTO_PAUSE_TEXT = "Automatisch pausiert: Kamera-Verdacht auf Fehldruck"


class Alerts:
    def __init__(self, state_dir: Path, work_dir: Path, spool: Spool, hub, eventlog) -> None:
        self.end_pictures: dict[str, tuple[float, bytes]] = {}   # printer id -> (time, JPEG) near the end
        self.origin: str | None = None                              # public origin for the link in each message
        self.grabbing: set[str] = set()
        self.path = state_dir / "alerts.json"
        self.work_dir = work_dir
        self.spool = spool
        self.hub = hub
        self.eventlog = eventlog
        self.groups = {g: True for g in GROUP_IDS}
        self.watches: dict[str, PrinterWatch] = {}
        self.sent: deque[float] = deque()
        self.tests: deque[float] = deque()
        self.tasks: set[asyncio.Task] = set()
        self._missing_logged = False
        # Kamera-Wächter: one CamWatch per printing printer, samples once a minute in a child process (camcheck.py)
        self.cam_pause = True                       # pause automatically when confident (alerts.json "camAutoPause")
        self.cam_off = importlib.util.find_spec("PIL") is None   # Pillow missing: no camera checks (nor wake-ups)
        self.cams: dict[str, CamWatch] = {}
        self.cam_next: dict[str, float] = {}        # printer id -> time of its next sample
        self.cam_busy: set[str] = set()
        self.cam_active: dict[str, bool] = {}       # printer id -> a print ran at its last status (starts and ends)
        self.cam_run: dict[str, object] = {}        # printer id -> its last status while a print ran
        self.after_due: dict[str, float] = {}       # printer id -> when to take the picture after its print
        self.held: dict[str, tuple[float, bytes]] = {}   # printer id -> (time, JPEG) of its last camera alert
        self.plate_refs = PlateRefs(state_dir / "camref.json")
        self.plate_candidate: dict[str, Shot] = {}  # picture of the plate check before a start
        self.plate_printing: dict[str, Shot] = {}   # … of the running print: its "empty plate" once it completes
        self.plate_locks: dict[str, asyncio.Lock] = {}
        self.cam_lit: set[str] = set()              # printers whose light MakerSlice switched on (off again after the print)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for k, v in (raw.get("groups") or {}).items():
                if k in self.groups and isinstance(v, bool):
                    self.groups[k] = v
            if isinstance(raw.get("camAutoPause"), bool):
                self.cam_pause = raw["camAutoPause"]
        except (OSError, ValueError, AttributeError):
            pass

    # --- settings ------------------------------------------------------------------------------------------------------
    def settings_json(self) -> dict:
        available = self.spool.available
        return {"groups": dict(self.groups), "camAutoPause": self.cam_pause,
                "spool": {"available": available, "text": SPOOL_OK if available else SPOOL_MISSING},
                "sentLastHour": self._count(self.sent)}

    def update(self, body: dict) -> None:
        groups, pause = body.get("groups"), body.get("camAutoPause")
        if groups is None and pause is None:
            raise ApiError(400, "invalid", "Ungültige Anfrage.", field="groups")
        if groups is not None:
            if not isinstance(groups, dict) or not groups:
                raise ApiError(400, "invalid", "Ungültige Anfrage.", field="groups")
            for k, v in groups.items():
                if k not in self.groups or not isinstance(v, bool):
                    raise ApiError(400, "invalid", "Ungültige Anfrage.", field="groups")
        if pause is not None and not isinstance(pause, bool):
            raise ApiError(400, "invalid", "Ungültige Anfrage.", field="camAutoPause")
        self.groups.update(groups or {})
        if pause is not None:
            self.cam_pause = pause
        write_atomic(self.path, json.dumps({"groups": self.groups, "camAutoPause": self.cam_pause}).encode(), 0o600)

    @staticmethod
    def _count(q: deque, window: float = 3600.0) -> int:
        now = time.time()
        while q and now - q[0] > window:
            q.popleft()
        return len(q)

    # --- feeding (hub.observers, eventlog.listeners) ----------------------------------------------------------------
    def _watch(self, rt) -> PrinterWatch:
        w = self.watches.get(rt.conn.id)
        if w is None:
            w = self.watches[rt.conn.id] = PrinterWatch(rt.conn.id, rt.conn.name)
        w.name = rt.conn.name
        return w

    def observe(self, rt, event: str) -> None:
        now = time.time()
        if event == "removed":
            self.watches.pop(rt.conn.id, None)
            self.cams.pop(rt.conn.id, None)
            self.plate_refs.drop(rt.conn.id)
            return
        w = self._watch(rt)
        if event == "status" and rt.status is not None:
            self._grab_end_picture(rt)
            self._cam_tick(rt, now)
            alerts = w.status(rt.status, now, rt.last_command, getattr(rt, "pause_reason", None))
        elif event == "failed":
            alerts = w.failed(rt.offline_since, now)
        else:
            return
        for a in alerts:
            self.raise_alert(a, w, now)

    def _grab_end_picture(self, rt) -> None:
        """Near the end of a print (last layer / 98 %) keep a fresh camera picture every 30 s: when "Druck fertig"
        arrives the U1 has already lowered the bed and the camera only sees an empty chamber."""
        s, pid = rt.status, rt.conn.id
        near_end = s.state == "printing" and (
            (s.totalLayers and s.currentLayer and s.currentLayer >= s.totalLayers - 1) or (s.progress or 0) >= 0.98)
        if not near_end or pid in self.grabbing:
            return
        last = self.end_pictures.get(pid)
        if last is not None and time.time() - last[0] < END_PICTURE_EVERY:
            return
        self.grabbing.add(pid)

        async def grab() -> None:
            try:
                jpeg = await self.hub.capture_picture(pid, timeout=10)
                if jpeg is not None and jpeg[:2] == b"\xff\xd8":
                    self.end_pictures[pid] = (time.time(), jpeg)
            except Exception:  # noqa: BLE001 – the message then takes a live picture
                pass
            finally:
                self.grabbing.discard(pid)
        task = asyncio.create_task(grab())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # --- Kamera-Wächter (API.md 18.4) -------------------------------------------------------------------------------
    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @staticmethod
    def _has_camera(rt) -> bool:
        try:
            return rt.driver.capabilities(rt.status).get("camera") == "snapshot"
        except Exception:  # noqa: BLE001 – no camera, no checks
            return False

    def _cam_tick(self, rt, now: float) -> None:
        """Every status: a sample once a minute while printing (the camera feed runs only for it), the plate picture
        shortly after a print ended, the plate check's picture kept as "empty plate" of a print that then completes."""
        s, pid = rt.status, rt.conn.id
        if self.cam_off or not self._has_camera(rt):
            return
        was, active = self.cam_active.get(pid), s.is_active
        self.cam_active[pid] = active
        if active:
            if was is False:                       # a start seen by this service
                cand = self.plate_candidate.pop(pid, None)
                if cand is not None and now - cand.at <= CANDIDATE_MAX_AGE:
                    self.plate_printing[pid] = cand
                self.after_due.pop(pid, None)
            self.cam_run[pid] = s
        elif was:                                  # a print ended
            last = self.cam_run.pop(pid, None)
            empty = self.plate_printing.pop(pid, None)
            if s.state == "complete" and empty is not None:
                self.plate_refs.put(pid, "empty", empty)
            if last is not None and camwatch.warmed(last) and s.state in ("complete", "cancelled", "error"):
                self.after_due[pid] = now + END_SETTLE
            elif pid in self.cam_lit:              # no picture after this print: the light goes off now
                self._spawn(self._light_back_off(rt))
            self.cams.pop(pid, None)
        if pid in self.cam_busy:
            return
        if not active and pid in self.after_due and now >= self.after_due[pid]:
            del self.after_due[pid]
            self.cam_busy.add(pid)
            self._spawn(self._cam_after(rt))
        elif s.state == "printing" and not s.isIdle and camwatch.warmed(s) and now >= self.cam_next.get(pid, 0.0):
            self.cam_next[pid] = now + SAMPLE_EVERY
            self.cam_busy.add(pid)
            self._spawn(self._cam_sample(rt))

    async def _analyze(self, jpeg: bytes | None) -> Shot | None:
        """The picture's thumbnail and measures from the child process; None without picture or Pillow."""
        if self.cam_off or not jpeg or jpeg[:2] != b"\xff\xd8":
            return None
        try:
            out = await childproc.run("camcheck", "alerts.camcheck", ["-"], timeout=60, stdin=jpeg)
            return Shot.from_json(json.loads(out), time.time())
        except childproc.ChildError as e:
            if "Pillow" in str(e):
                self.cam_off = True
                log.warning("Kamera-Wächter aus: Pillow fehlt")
            return None
        except (OSError, ValueError):
            return None

    async def _cam_sample(self, rt) -> None:
        pid = rt.conn.id
        try:
            jpeg = await self.hub.capture_picture(pid, timeout=10)
            shot = await self._analyze(jpeg)
            if shot is not None and pid not in self.cam_lit:     # once a print: a light that does not help stays as is
                shot, jpeg = await self._lit(rt, shot, jpeg)
            s = rt.status
            if shot is None or s is None:
                return
            cw = self.cams.get(pid)
            if cw is None:
                cw = self.cams[pid] = CamWatch(pid, rt.conn.name)
            cw.name = rt.conn.name
            for art, pause in cw.sample(shot, time.time(), s, (s.fileName, getattr(rt, "print_started_at", None)),
                                        self.cam_pause):
                paused = await self._auto_pause(rt) if pause else False
                self.held[pid] = (time.time(), jpeg)
                if not self.raise_alert(cw.alert(art, s, paused), self._watch(rt), time.time()):
                    self.held.pop(pid, None)
        except Exception:  # noqa: BLE001 – a broken sample never stops the watching
            log.exception("Kamera-Wächter %s", rt.conn.name)
        finally:
            self.cam_busy.discard(pid)

    async def _auto_pause(self, rt) -> bool:
        """Pauses like a tap on „Pausieren“ (hub.command: last_command, so no „unexpected pause“ alert follows)."""
        try:
            await self.hub.command(rt.conn.id, {"command": "pause"})
        except Exception as e:  # noqa: BLE001 – the alert still goes out, saying it is not paused
            log.warning("%s: automatisches Pausieren fehlgeschlagen: %s", rt.conn.name, e)
            self.eventlog.add("error", f"Automatisches Pausieren fehlgeschlagen: {e}", rt.conn.name, rt.conn.id)
            return False
        log.warning("%s: %s", rt.conn.name, AUTO_PAUSE_TEXT)
        self.eventlog.add("warning", AUTO_PAUSE_TEXT, rt.conn.name, rt.conn.id)
        return True

    async def _lit(self, rt, shot: Shot, jpeg: bytes | None) -> tuple[Shot, bytes | None]:
        """A dark picture from a printer whose light can be switched (Kobra S1 on Rinkhals): light on, a new picture.
        The light stays on for the print; MakerSlice switches it off again after the picture following the print."""
        s = rt.status
        if shot.mean >= camwatch.DARK or s is None or not rt.driver.capabilities(s).get("light"):
            return shot, jpeg
        pid = rt.conn.id
        self.cam_lit.add(pid)
        try:
            await self.hub.command(pid, {"command": "light", "on": True})
        except Exception as e:  # noqa: BLE001 – then the picture stays dark
            log.warning("%s: Licht für die Kamera nicht einschaltbar: %s", rt.conn.name, e)
            return shot, jpeg
        self.eventlog.add("info", "Kamerabild zu dunkel – Licht eingeschaltet", rt.conn.name, pid)
        await asyncio.sleep(camwatch.LIGHT_SETTLE)
        jpeg2 = await self.hub.capture_picture(pid, timeout=10)
        lit = await self._analyze(jpeg2)
        return (lit, jpeg2) if lit is not None else (shot, jpeg)

    async def _light_back_off(self, rt) -> None:
        self.cam_lit.discard(rt.conn.id)
        if rt.status is not None and not rt.status.is_active:
            with contextlib.suppress(Exception):
                await self.hub.command(rt.conn.id, {"command": "light", "on": False})

    async def _cam_after(self, rt) -> None:
        pid = rt.conn.id
        lit = pid in self.cam_lit
        try:
            shot = await self._analyze(await self.hub.capture_picture(pid, timeout=10))
            if shot is not None and not lit:
                shot, _ = await self._lit(rt, shot, None)
            if shot is not None and rt.status is not None and not rt.status.is_active:
                self.plate_refs.put(pid, "after", shot)
        except Exception:  # noqa: BLE001
            log.exception("Kamera-Wächter %s", rt.conn.name)
        finally:
            if pid in self.cam_lit:
                await self._light_back_off(rt)
            self.cam_busy.discard(pid)

    async def plate_check(self, pid: str) -> dict:
        """Before a start (API.md 18.4): a fresh picture of an idle printer against the one after its last print."""
        rt = self.hub.runtime(pid)
        s = rt.status
        after = self.plate_refs.get(pid, "after")
        if self.cam_off or s is None or s.is_active or after is None or not self._has_camera(rt):
            return {"warnings": []}
        async with self.plate_locks.setdefault(pid, asyncio.Lock()):
            try:
                shot = await self._analyze(await self.hub.capture_picture(pid, timeout=8))
            except Exception:  # noqa: BLE001 – no picture: no warning
                shot = None
            if shot is None:
                return {"warnings": []}
            shot, _ = await self._lit(rt, shot, None)     # a dark chamber: light on – it stays on for the print
            shot.at = time.time()
            self.plate_candidate[pid] = shot
            text = camwatch.plate_warning(shot, after, self.plate_refs.get(pid, "empty"))
        if text:
            log.info("%s: %s", rt.conn.name, text)
        return {"warnings": [text] if text else []}

    def log_entry(self, entry: dict) -> None:
        """Console/driver errors mentioning the ACE during a print (multiACE)."""
        if entry.get("alert") is not None or entry.get("level") != "error" or not entry.get("printerId"):
            return
        w = self.watches.get(entry["printerId"])
        if w is None:
            return
        message = entry.get("message") or ""
        if message.startswith(("Druckfehler", "Nicht erreichbar", "Meldung")):
            return  # the hub's own status entries
        for a in w.console(message, time.time()):
            self.raise_alert(a, w, time.time())

    # --- delivery ------------------------------------------------------------------------------------------------------
    def raise_alert(self, a: Alert, w: PrinterWatch | None, now: float) -> bool:
        """True when the alert goes out (its group is on, not debounced)."""
        if a.art != "test" and not self.groups.get(a.group, True):
            return False
        if w is not None and not w.debounced(a.art, now):
            return False
        self._spawn(self._deliver(a))
        return True

    async def _picture(self, pid: str, art: str = "") -> bytes | None:
        end = self.end_pictures.pop(pid, None) if art == "finished" else None
        held = self.held.pop(pid, None) if art in CAM_ARTS else None
        if end is not None and time.time() - end[0] < END_PICTURE_MAX_AGE:
            jpeg = end[1]      # taken during the last layer, before the bed went down
        elif held is not None and time.time() - held[0] < CAM_PICTURE_MAX_AGE:
            jpeg = held[1]     # the picture the camera check judged
        else:
            try:
                jpeg = await self.hub.capture_picture(pid, timeout=PICTURE_WAIT)
            except Exception:  # noqa: BLE001 – a message goes out without picture
                return None
        if jpeg is None or jpeg[:2] != b"\xff\xd8":
            return None
        if len(jpeg) <= MAX_PICTURE:
            return jpeg
        self.work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        src, dst = self.work_dir / "in.jpg", self.work_dir / "out.jpg"
        try:
            src.write_bytes(jpeg)
            del jpeg
            await childproc.run("shrink", "alerts.shrink", [str(src), str(dst)], timeout=120)
            small = dst.read_bytes()
            return small if small[:2] == b"\xff\xd8" and len(small) <= MAX_PICTURE else None
        except (childproc.ChildError, OSError):
            return None
        finally:
            src.unlink(missing_ok=True)
            dst.unlink(missing_ok=True)

    async def _deliver(self, a: Alert) -> None:
        short = a.titel.removeprefix(f"{a.printer}: ")
        level = LOG_LEVEL[a.stufe]
        to_spool = self.spool.available and (a.art == "test" or self._count(self.sent) < SPOOL_PER_HOUR)
        if not to_spool:
            if not self.spool.available:
                log.warning("netzpi-Meldungsordner fehlt – Meldung nur im Protokoll: %s", a.titel)
            else:
                log.warning("Meldungsgrenze erreicht – nur im Protokoll: %s", a.titel)
            self.eventlog.add(level, f"Meldung (nur Protokoll): {short}", a.printer or "MakerSlice",
                              a.printer_id or None, alert=a.art)
            return
        picture = await self._picture(a.printer_id, a.art) if a.printer_id and a.picture else None
        # direct link to the printer page (opens over Tailscale on the phone)
        text = a.text
        if a.printer_id and self.origin:
            link = f"\n→ {self.origin}/#/drucker/{a.printer_id}"
            text = text[:1500 - len(link)] + link
        try:
            name = await asyncio.to_thread(self.spool.deliver, stufe=a.stufe, art=a.art, drucker=a.printer or None,
                                           titel=a.titel, text=text, picture=picture)
        except (OSError, InvalidMessage) as e:
            log.warning("Meldung an netzpi fehlgeschlagen (%s): %s", e, a.titel)
            self.eventlog.add(level, f"Meldung (nur Protokoll): {short}", a.printer or "MakerSlice",
                              a.printer_id or None, alert=a.art)
            return
        if a.art != "test":
            self.sent.append(time.time())
        log.info("Meldung an netzpi: %s (%s%s)", a.art, name, ", mit Bild" if picture else "")
        self.eventlog.add(level, f"Meldung an netzpi: {short}", a.printer or "MakerSlice", a.printer_id or None,
                          alert=a.art)

    def report(self, r: dict) -> None:
        """The short report after a print (hub.reporters, API.md 25.4): its first line is the title, the rest the
        text. Same switches, hourly limit and spool as every print alert; no debounce (the hub sends each end once)
        and no camera picture („Druck fertig“ already brings the one from the last layer)."""
        lines = [ln for ln in r.get("lines") or [] if ln]
        if not lines:
            return
        art = "report" if r.get("state") == "complete" else "reportFailed"
        printer = r.get("printer") or ""
        a = Alert(art, r.get("printerId") or "", printer, f"{printer}: {lines[0]}"[:120] if printer else lines[0][:120],
                  "\n".join(lines[1:])[:1500], picture=False)
        self.raise_alert(a, None, time.time())

    async def test(self) -> dict:
        if self._count(self.tests) >= TESTS_PER_HOUR:
            raise ApiError(429, "rate_limited", "Zu viele Versuche – bitte 60 Minuten warten.")
        self.tests.append(time.time())
        a = Alert("test", "", "", "MakerSlice Web: Testmeldung",
                  "Wenn diese Nachricht in Telegram ankommt, funktionieren die Meldungen.")
        if not self.spool.available:
            await self._deliver(a)
            return {"ok": False, "text": SPOOL_MISSING}
        await self._deliver(a)
        return {"ok": True, "text": "Testmeldung an netzpi übergeben."}

    async def close(self) -> None:
        for t in list(self.tasks):
            t.cancel()
        for t in list(self.tasks):
            with contextlib.suppress(BaseException):
                await t


ALERTS = web.AppKey("alerts", Alerts)


# --- routes ---------------------------------------------------------------------------------------------------------------

async def get_alerts(request: web.Request) -> web.Response:
    return web.json_response(request.app[ALERTS].settings_json())


async def put_alerts(request: web.Request) -> web.Response:
    from ..features import json_body
    al = request.app[ALERTS]
    al.update(await json_body(request))
    return web.json_response(al.settings_json())


async def test_alert(request: web.Request) -> web.Response:
    return web.json_response(await request.app[ALERTS].test())


async def plate_check(request: web.Request) -> web.Response:
    return web.json_response(await request.app[ALERTS].plate_check(request.match_info["id"]))


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/alerts", get_alerts)
    r.add_put("/api/alerts", put_alerts)
    r.add_post("/api/alerts/test", test_alert)
    r.add_get("/api/printers/{id}/plateCheck", plate_check)


async def service(app: web.Application):
    from ..app import CONFIG
    from ..eventlog import EVENTLOG
    from ..hub import HUB
    cfg = app[CONFIG]
    al = Alerts(cfg.state_dir, cfg.cache_dir / "alerts", Spool(cfg.spool_dir), app[HUB], app[EVENTLOG])
    al.origin = cfg.public_origin.rstrip("/")
    if not al.spool.available:
        log.warning("netzpi-Meldungsordner %s fehlt – Meldungen nur im Protokoll", cfg.spool_dir)
    app[ALERTS] = al
    app[HUB].observers.append(al.observe)
    app[HUB].add_reporter(al.report)
    app[EVENTLOG].listeners.append(al.log_entry)
    yield
    app[HUB].remove_reporter(al.report)
    if al.observe in app[HUB].observers:
        app[HUB].observers.remove(al.observe)
    if al.log_entry in app[EVENTLOG].listeners:
        app[EVENTLOG].listeners.remove(al.log_entry)
    await al.close()


def session(app: web.Application) -> dict:
    return {"groups": GROUP_LIST}


__all__ = ["ALERTS", "Alerts", "GROUPS"]
