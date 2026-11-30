"""Event log: 500 entries in log.json (0600, written at most every 5 s), levels info/warning/error, merge of
printer console events, routes /api/log, /api/log.txt – API.md 9."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from aiohttp import web

from . import constants
from .errors import invalid
from .store import write_atomic

log = logging.getLogger("makerslice.eventlog")

LEVELS = ("info", "warning", "error")
LEVEL_TEXT = {"info": "Info", "warning": "Warnung", "error": "Fehler"}
FLUSH_DELAY = 5.0


class EventLog:
    def __init__(self, state_dir: Path, notify: Callable[[str, dict], None] | None = None) -> None:
        self.path = state_dir / "log.json"
        self.entries: deque[dict] = deque(maxlen=constants.LOG_LIMIT)
        self.notify = notify or (lambda event, data: None)
        # 0.2: functions called with every new entry (alerts look at console/driver errors).
        self.listeners: list[Callable[[dict], None]] = []
        self.next_id = 1
        self._dirty = False
        self._flush_task: asyncio.Task | None = None
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for e in raw if isinstance(raw, list) else []:
            if isinstance(e, dict) and isinstance(e.get("id"), int) and e.get("level") in LEVELS:
                self.entries.append({"id": e["id"], "time": float(e.get("time") or 0), "level": e["level"],
                                     "message": str(e.get("message", "")), "source": str(e.get("source", "")),
                                     "printerId": e.get("printerId") if isinstance(e.get("printerId"), str) else None,
                                     "alert": e.get("alert") if isinstance(e.get("alert"), str) else None})
        if self.entries:
            self.next_id = max(e["id"] for e in self.entries) + 1

    @property
    def last_id(self) -> int:
        return self.next_id - 1

    def add(self, level: str, message: str, source: str, printer_id: str | None = None, when: float | None = None,
            merge: bool = False, alert: str | None = None) -> dict | None:
        """Adds one entry; with `merge` an entry with the same printer, time and text is not added twice (console)."""
        if level not in LEVELS:
            level = "info"
        t = when or time.time()
        if merge:
            for e in reversed(self.entries):
                if e["printerId"] == printer_id and e["message"] == message and abs(e["time"] - t) < 0.001:
                    return None
        entry = {"id": self.next_id, "time": round(t, 3), "level": level, "message": message[:2000], "source": source,
                 "printerId": printer_id, "alert": alert}
        self.next_id += 1
        self.entries.append(entry)
        self._mark_dirty()
        self.notify("log", entry)
        for fn in list(self.listeners):
            try:
                fn(entry)
            except Exception:  # noqa: BLE001 – a listener must not break logging
                log.exception("Protokoll-Beobachter fehlgeschlagen")
        return entry

    def clear(self) -> None:
        self.entries.clear()
        self._mark_dirty()
        self.notify("logCleared", {})

    def query(self, printer: str | None = None, min_level: str | None = None, limit: int = constants.LOG_LIMIT) -> list[dict]:
        floor = LEVELS.index(min_level) if min_level in LEVELS else 0
        out = []
        for e in reversed(self.entries):
            if printer and e["printerId"] != printer:
                continue
            if LEVELS.index(e["level"]) < floor:
                continue
            out.append(e)
            if len(out) >= limit:
                break
        return out

    def text(self, printer: str | None = None) -> str:
        lines = []
        for e in reversed(self.query(printer)):
            stamp = datetime.fromtimestamp(e["time"]).strftime("%d.%m.%Y %H:%M:%S")
            lines.append(f"{stamp}  {LEVEL_TEXT[e['level']]}  {e['source']}  {e['message']}")
        return "\n".join(lines) + ("\n" if lines else "")

    # --- persistence -----------------------------------------------------------------------------------------------
    def _mark_dirty(self) -> None:
        self._dirty = True
        if self._flush_task is None or self._flush_task.done():
            with contextlib.suppress(RuntimeError):
                self._flush_task = asyncio.get_running_loop().create_task(self._flush_later())

    async def _flush_later(self) -> None:
        await asyncio.sleep(FLUSH_DELAY)
        self.flush()

    def flush(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        try:
            write_atomic(self.path, json.dumps(list(self.entries), ensure_ascii=False).encode())
        except OSError as e:
            log.error("log.json nicht geschrieben: %s", e)

    async def close(self) -> None:
        if self._flush_task is not None:
            self._flush_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._flush_task
        self.flush()


# --- Routes ---------------------------------------------------------------------------------------------------------

EVENTLOG = web.AppKey("eventlog", EventLog)


def _printer_param(request: web.Request) -> str | None:
    p = request.query.get("printer")
    if p is not None and not (len(p) == 36 and all(c in "0123456789ABCDEF-" for c in p)):
        raise invalid("Ungültiger Drucker.", "printer")
    return p


async def get_log(request: web.Request) -> web.Response:
    ev = request.app[EVENTLOG]
    try:
        limit = max(1, min(constants.LOG_LIMIT, int(request.query.get("limit", constants.LOG_LIMIT))))
    except ValueError:
        raise invalid("Ungültige Anzahl.", "limit") from None
    min_level = request.query.get("minLevel")
    if min_level is not None and min_level not in LEVELS:
        raise invalid("Ungültige Stufe.", "minLevel")
    return web.json_response({"entries": ev.query(_printer_param(request), min_level, limit)})


async def get_log_text(request: web.Request) -> web.Response:
    text = request.app[EVENTLOG].text(_printer_param(request))
    return web.Response(text=text, content_type="text/plain", charset="utf-8",
                        headers={"Content-Disposition": 'attachment; filename="makerslice-protokoll.txt"'})


async def delete_log(request: web.Request) -> web.Response:
    request.app[EVENTLOG].clear()
    return web.Response(status=204)


def setup(app: web.Application) -> None:
    app.router.add_get("/api/log", get_log)
    app.router.add_get("/api/log.txt", get_log_text)
    app.router.add_delete("/api/log", delete_log)
