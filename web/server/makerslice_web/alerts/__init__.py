"""Part E – Auffälligkeiten und Meldungen über netzpi (API.md 18): the detector watches every printer through
PrinterHub.observers; alerts go into the event log and, as files, into netzpi's spool folder (netzpi sends them to
Telegram – there is no Telegram code here). Without the folder: journal and event log only."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from pathlib import Path

from aiohttp import web

from .. import childproc
from ..errors import ApiError
from ..store import write_atomic
from .detector import GROUPS, Alert, PrinterWatch
from .spool import MAX_PICTURE, InvalidMessage, Spool

log = logging.getLogger("makerslice.alerts")

GROUP_LIST = [
    {"id": "failures", "name": "Fehler und Abbruch",
     "detail": "Druckfehler, Abbruch, Not-Aus, Klipper aus, Drucker nicht erreichbar"},
    {"id": "pauses", "name": "Pause und Filament", "detail": "Unerwartete Pause, Filament leer oder verheddert, multiACE-Fehler"},
    {"id": "watch", "name": "Stillstand und Temperatur", "detail": "15 Minuten kein Fortschritt, Düse oder Bett weicht ab"},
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
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for k, v in (raw.get("groups") or {}).items():
                if k in self.groups and isinstance(v, bool):
                    self.groups[k] = v
        except (OSError, ValueError, AttributeError):
            pass

    # --- settings ------------------------------------------------------------------------------------------------------
    def settings_json(self) -> dict:
        available = self.spool.available
        return {"groups": dict(self.groups), "spool": {"available": available,
                                                        "text": SPOOL_OK if available else SPOOL_MISSING},
                "sentLastHour": self._count(self.sent)}

    def update(self, body: dict) -> None:
        groups = body.get("groups")
        if not isinstance(groups, dict) or not groups:
            raise ApiError(400, "invalid", "Ungültige Anfrage.", field="groups")
        for k, v in groups.items():
            if k not in self.groups or not isinstance(v, bool):
                raise ApiError(400, "invalid", "Ungültige Anfrage.", field="groups")
        self.groups.update(groups)
        write_atomic(self.path, json.dumps({"groups": self.groups}).encode(), 0o600)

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
            return
        w = self._watch(rt)
        if event == "status" and rt.status is not None:
            self._grab_end_picture(rt)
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
    def raise_alert(self, a: Alert, w: PrinterWatch | None, now: float) -> None:
        if a.art != "test" and not self.groups.get(a.group, True):
            return
        if w is not None and not w.debounced(a.art, now):
            return
        task = asyncio.create_task(self._deliver(a))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _picture(self, pid: str, art: str = "") -> bytes | None:
        end = self.end_pictures.pop(pid, None) if art == "finished" else None
        if end is not None and time.time() - end[0] < END_PICTURE_MAX_AGE:
            jpeg = end[1]      # taken during the last layer, before the bed went down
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


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/alerts", get_alerts)
    r.add_put("/api/alerts", put_alerts)
    r.add_post("/api/alerts/test", test_alert)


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
