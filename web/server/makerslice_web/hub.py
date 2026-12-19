"""PrinterHub: one driver per printer, polling (2 s with SSE clients, else 30 s), PrinterState with capabilities and
busy, state-change log entries, commands with limits (API.md 4, 5, 6) and the routes /api/printers…"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import time
from datetime import datetime
from collections.abc import Callable

from aiohttp import web

from . import constants, drivers, gcodecheck, machine_ops, partcosts, printreport, startplan
from .camera import Feed
from .akkutagebuch import Diary
from .ecoflow import EcoFlow
from .costs import (ERRORS as COST_ERRORS, HUB_FIELDS as COST_HUB_FIELDS, PRINTER_FIELDS as COST_PRINTER_FIELDS, CostStore,
                    check_field, describe, setting_text)
from .drivers.base import Driver
from .errors import ApiError, PrinterError, PrinterTimeout, UnreachableError, invalid, not_found
from .eventlog import EventLog
from .preflight import GoodPrints
from .models import PrinterConnection, check_host, parse_input, require_id
from .maintenance import Maintenance
from .filaments import CATALOG, LoadedStore, expected_report, report_of, u1_filament_gcode
from .plans import (MAX_MINUTES, PlanStore, box_materials, clock_text, ct_text, dry_settings, dry_text, file_name,
                    load_text, span_text, start_text)
from .power import BLOCK_MINUTES, PowerPrices
from .printreport import EnergyBook
from .spools import MAX_GRAMS, SpoolStore, check_head_map
from .status import LoadedFilament, PrinterStatus
from .store import PrinterStore
from .tibber import Tibber
from .vault import Vault

log = logging.getLogger("makerslice.hub")

FAST_POLL, SLOW_POLL = 2.0, 30.0
# Kobra S1 on Rinkhals: GoKlipper's webhooks block under frequent queries and the toolhead MCU then shuts down
# ("Missed scheduling…", Rinkhals issue #111) – never ask it more often than every 5 s.
GOKLIPPER_POLL = 5.0
HEAD_LINK_WARN = 100        # corrupt bytes to the tool head in one print: a warning (first guess; 1094 in 17 h on 19.12.)
POLL_TIMEOUT = 20.0


def hhmm(v) -> int | None:
    """'23:00' → minutes after midnight, None for anything else."""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", v) if isinstance(v, str) else None
    return int(m[1]) * 60 + int(m[2]) if m else None


def in_night(cfg: dict, now: datetime) -> bool:
    """Inside the window from–to (over midnight when from > to)."""
    a, b, t = hhmm(cfg.get("from")), hhmm(cfg.get("to")), now.hour * 60 + now.minute
    if a is None or b is None or a == b:
        return False
    return a <= t < b if a < b else (t >= a or t < b)
CONSOLE_INTERVAL = 30.0
EMIT_MIN_INTERVAL = 1.0
COMMAND_TIMEOUT = 150.0
UNREACHABLE_PREFIX = "Drucker nicht erreichbar: "

NOT_PRINTING = "Nur während eines Drucks möglich."
WHILE_PRINTING = "Während eines Drucks nicht möglich."


def printer_not_found() -> ApiError:
    return not_found("Drucker nicht gefunden.")


# The U1 camera AI pauses with these messages (defect_detection.py) – said plainly.
DEFECT_TEXT = {"detected noodle": "Kamera-KI: Spaghetti erkannt – ein Teil hat sich gelöst oder druckt in die Luft.",
               "detected dirty bed": "Kamera-KI: Die Platte ist nicht leer – Reste oder ein altes Teil liegen darauf.",
               "detected residue": "Kamera-KI: Reste auf dem Bett erkannt.",
               "detected dirty nozzle": "Kamera-KI: Die Düse ist verschmutzt – Filamentklumpen an der Spitze."}


def defect_text(message: str) -> str:
    m = message.strip().lower()
    return next((v for k, v in DEFECT_TEXT.items() if k in m), message)


def busy_seconds(s: PrinterStatus) -> float:
    """How long the printer has been busy with its print (electricity, costs.py): Klipper's total_duration with the
    heat-up and the pauses, else the print time it reports (Kobra), 0 when it reports none (Bambu)."""
    return s.totalDuration or s.printDuration or 0.0


class Runtime:
    """Live side of one configured printer."""

    def __init__(self, hub: PrinterHub, conn: PrinterConnection) -> None:
        self.hub = hub
        self.conn = conn
        self.driver: Driver = drivers.make(conn)
        self.driver.start_prefs = lambda: hub.start_prefs.get(conn.id, {})
        self.driver.head_map = lambda: hub.take_next_map(conn.id)
        self.status: PrinterStatus | None = None
        self.online = False
        self.error: str | None = None
        self.updated_at: float | None = None
        self.busy: str | None = None
        self.had_success = False
        self.poll_lock = asyncio.Lock()
        self.command_lock = asyncio.Lock()
        self.long_task: asyncio.Task | None = None      # a detached long command (ACE load, calibration) – "Stopp"
        self.wake = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.last_console = 0.0
        self.camera = Feed(lambda: self.driver if self.hub.runtimes.get(self.conn.id) is self else None, conn.name)
        # 0.2 hooks (API.md 13.7)
        self.last_command: tuple[str, float] | None = None
        self.offline_since: float | None = None
        self.was_active = False
        self.print_started_at: float | None = None      # when the running print started, as the hub saw it (costs)
        self.link_last: int | None = None                # Kopfkabel: the tool head link's error counter at the last poll
        self.link_count = 0                              # … and its errors in the running print
        # Remaining time (eta()): the slicer's estimate of the file, the print time before the first layer (bed mesh,
        # flow calibration, heating) left out, corrected by the real pace as the print goes on.
        self.est_file: str | None = None
        self.est_total: float | None = None
        # Spool counting during the print (spools.track): grams per file tool of the running file, fetched once.
        self.use_file: str | None = None
        self.use_grams: list[float] | None = None
        self.start_offset: float | None = None
        # Why the printer paused (its console error, e.g. multiACE "Filament wird zermahlen") – shown on the page.
        self.paused_at: float | None = None
        self.pause_reason: str | None = None
        self._last_emitted: str | None = None
        self._last_emit_time = 0.0
        self._emit_handle: asyncio.TimerHandle | None = None

    # --- state -----------------------------------------------------------------------------------------------------
    def state_json(self) -> dict:
        return {
            "id": self.conn.id,
            "connecting": self.status is None and self.error is None,
            "online": self.online,
            "error": self.error,
            "updatedAt": self.updated_at,
            "busy": self.busy,
            "busyLong": self.long_task is not None,           # a long command runs: the page offers "Stopp"
            "capabilities": self.driver.capabilities(self.status),
            "status": self.status.to_json() if self.status else None,
            "quiet": self.hub.quiet.get(self.conn.id),     # None | "hood" | "full"
            "quietNight": ({k: v for k, v in self.hub.night[self.conn.id].items() if k in ("from", "to")}
                           if self.conn.id in self.hub.night else None),   # {"from": "23:00", "to": "06:30"} | None
            "startPrefs": {**PrinterHub.START_PREFS, "hardened": [], "uncalibrated": [], **self.hub.start_prefs.get(self.conn.id, {})},
            "spools": self.hub.spools.get(self.conn.id),     # per head {grams, size, setAt, used} | None
            "spoolsLive": self.hub.spools.live(self.conn.id) if self.status is not None and self.status.is_active else None,
            "costs": self.hub.costs.settings(self.conn.id, self.conn.model),   # watts, kWh price, machine, calculation
            "loaded": self.hub.loaded.get(self.conn.id),     # per head: brand filament {id, vendor, product, …} | None
            "pauseReason": self.pause_reason if self.status is not None and self.status.state == "paused" else None,
            "maintenance": self.hub.maintenance.items(self.conn.id, self.hub.start_prefs.get(self.conn.id, {}).get("hardened")),
            "plans": self.hub.plans_json(self),             # API.md 23.2: [{id, kind, at, afterPrint, text, …}]
            "power": self.hub.power_json(),                 # API.md 23.1/24.3: {now, cheapest, solar?} | None
        }

    def emit(self) -> None:
        """SSE `state` on every change, at most once per second per printer."""
        if self._emit_handle is not None:
            return
        wait = EMIT_MIN_INTERVAL - (time.monotonic() - self._last_emit_time)
        if wait > 0:
            self._emit_handle = asyncio.get_running_loop().call_later(wait, self._emit_now)
        else:
            self._emit_now()

    def _emit_now(self) -> None:
        self._emit_handle = None
        if self.hub.runtimes.get(self.conn.id) is not self:
            return
        state = self.state_json()
        key = json.dumps({k: v for k, v in state.items() if k != "updatedAt"}, sort_keys=True, default=str)
        if key == self._last_emitted:
            return
        self._last_emitted = key
        self._last_emit_time = time.monotonic()
        self.hub.broadcast("state", state)

    # --- polling ---------------------------------------------------------------------------------------------------
    def start(self) -> None:
        self.task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – a broken poll must not end the loop
                log.exception("Abfrage %s fehlgeschlagen", self.conn.name)
            self.wake.clear()
            interval = FAST_POLL if self.hub.watchers() else SLOW_POLL
            if self.conn.model == "kobraS1" and self.conn.kind == "moonraker":
                interval = max(interval, GOKLIPPER_POLL)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.wake.wait(), interval)

    async def poll(self) -> None:
        async with self.poll_lock:
            try:
                new = await asyncio.wait_for(self.driver.status(), POLL_TIMEOUT)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                self._failed(str(PrinterTimeout()))
            except PrinterError as e:
                self._failed(str(e))
            except Exception as e:  # noqa: BLE001
                log.warning("Status %s: %r", self.conn.name, e)
                self._failed(f"{UNREACHABLE_PREFIX}{e}")
            else:
                self._received(new)
                await self.hub.enforce_quiet(self)
                await self.hub.enforce_replenish(self)
                await self.hub.run_plans(self)
            await self._collect_events()
            self.emit()
            self.hub.notify(self, "status" if self.online else "failed")

    def _failed(self, message: str) -> None:
        self.hub.forget_boxes(self.conn.id)              # the ACE was not looked at: the next look only records
        if self.offline_since is None and self.had_success:
            self.offline_since = time.time()
        if self.error is None:
            reason = message.removeprefix(UNREACHABLE_PREFIX)
            self.hub.log("warning", f"Nicht erreichbar: {reason}", self.conn)
        self.error = message
        self.online = False

    def _received(self, new: PrinterStatus) -> None:
        old = self.status
        was_offline, last_seen = self.offline_since is not None, self.updated_at
        if new.is_active and (old is None or not old.is_active):
            # the start as the hub saw it: Bambu printers report no print time, their electricity uses this clock
            self.print_started_at = time.time() - busy_seconds(new)
        if self.error is not None and self.had_success:
            self.hub.log("info", "Verbindung wiederhergestellt", self.conn)
        self.error = None
        self.online = True
        self.had_success = True
        self.offline_since = None
        self.was_active = new.is_active
        self._track_eta(new)
        self._track_spools(new)
        self.status = new
        with contextlib.suppress(Exception):           # touchscreen / RFID / run-out → the loaded filament here
            self.hub.loaded.sync(self.conn.id, self.conn.model, new)
        self.updated_at = time.time()
        self._energy(old, new)
        self._head_link(old, new)
        if old is not None and old.state != new.state:
            if old.is_active and not new.is_active:
                self.hub.print_ended(self, new.state)    # a head load planned for after this print follows how it ended
                if not (new.state in ("complete", "cancelled", "error") and old.fileName):
                    self._energy_call("drop", self.conn.id)  # no end to book (standby, unknown): no report either
            msg = {
                "error": ("error", "Druckfehler" + (f": {new.stateMessage}" if new.stateMessage else "")),
                "complete": ("info", f"Druck fertig: {new.fileName or ''}"),
                "cancelled": ("warning", "Druck abgebrochen"),
                "paused": ("warning", "Druck pausiert" + (f": {new.stateMessage}" if new.stateMessage else "")),
                "printing": ("info", f"Druck läuft: {new.fileName or ''}"),
            }.get(new.state)
            if msg:
                self.hub.log(msg[0], msg[1], self.conn, dedupe=True)
            if new.state == "paused":
                self.paused_at, self.pause_reason = time.time(), None
                self.last_console = 0.0          # read the console right away: it says why
            else:
                self.paused_at = self.pause_reason = None
            if old.is_active and new.state in ("complete", "cancelled", "error") and old.fileName:
                # a print ended: take what it used off the spools (complete: all of it, else up to its progress) and
                # log its cost with the time the printer was busy (its own, the last poll may be a bit behind)
                same = new.fileName == old.fileName
                seconds = max(busy_seconds(old), busy_seconds(new) if same else 0.0)
                end = time.time()
                if was_offline and last_seen:
                    # out of reach when it ended: not long after the last poll that saw it printing (Klipper: plus
                    # the busy time between that poll and the end), else the history row and the month are off
                    end = min(end, last_seen + (max(0.0, busy_seconds(new) - busy_seconds(old)) if same else 0.0))
                if not seconds and self.print_started_at is not None:
                    seconds = max(0.0, end - self.print_started_at)      # Bambu: the hub's own clock
                fraction = 1.0 if new.state == "complete" else old.progress
                key = f"{old.fileName}|{int(getattr(old, 'printDuration', 0) or 0) // 60}|{new.state}"
                # the print's energy record waits for its report – also over a restart (API.md 25.4)
                self._energy_call("end", self.conn.id, old.fileName, new.state, key, fraction, seconds, end)
                self.hub.spawn(self.hub.take_spools(self, old.fileName, fraction, key, new.state, seconds, end))

    def _head_link(self, old: PrinterStatus | None, new: PrinterStatus) -> None:
        """Kopfkabel (Kobra S1): corrupt bytes on the line to the tool head board during a print, booked at its end – a
        worn tool head cable shows here first (19.12.: 1094 in 17 h on the old cable). The counter starts at 0 again
        after a firmware restart."""
        n = new.headLinkErrors
        running = new.is_active or (old is not None and old.is_active)
        if n is not None and running:
            if self.link_last is not None:
                self.link_count += n - self.link_last if n >= self.link_last else n
            self.link_last = n
        if old is not None and old.is_active and not new.is_active:
            if self.link_last is not None and old.fileName:
                level = "warning" if self.link_count >= HEAD_LINK_WARN else "info"
                self.hub.log(level, f"Kopfkabel: {self.link_count} fehlerhafte Bytes zum Druckkopf in diesem Druck"
                             + (" – Kabel zum Druckkopf prüfen" if level == "warning" else ""), self.conn)
            self.link_last, self.link_count = None, 0

    def _energy_call(self, name: str, *args) -> None:
        """hub.energy.<name>(*args) – a fault there is logged, never stops the cost book and the spools."""
        book = getattr(self.hub, "energy", None)
        if book is None:
            return
        try:
            getattr(book, name)(*args)
        except Exception:  # noqa: BLE001
            log.exception("Strombilanz %s", self.conn.name)

    def _energy(self, old: PrinterStatus | None, new: PrinterStatus) -> None:
        """Where the running print's electricity comes from (API.md 25): one sample per poll; on the first status after
        a start of MakerSlice the ends an earlier run could not report. Never raises into the poll."""
        hub = self.hub
        if getattr(hub, "energy", None) is None:          # tests with a partial hub
            return
        try:
            if old is None:
                hub.resume_reports(self, new)
            if new.is_active:
                hub.energy_tick(self, new)
        except Exception:  # noqa: BLE001 – the bookkeeping never breaks polling
            log.exception("Strombilanz %s", self.conn.name)

    def _track_spools(self, s: PrinterStatus) -> None:
        """While a print runs on a printer that says which head prints which tool (U1): count its grams per head."""
        if not s.is_active or not s.fileName or s.headMap is None or not hasattr(self.driver, "file_grams"):
            self.use_file = self.use_grams = None
            return
        if s.fileName != self.use_file:
            self.use_file, self.use_grams = s.fileName, None

            async def fetch(name: str) -> None:
                with contextlib.suppress(Exception):
                    g = await asyncio.wait_for(self.driver.file_grams(name), 15)
                    if self.use_file == name and g:
                        self.use_grams = g
            self.hub.spawn(fetch(s.fileName))
            return
        if self.use_grams:
            self.hub.spools.track(self.conn.id, s.fileName, self.use_grams, s.progress, s.headMap, s.replenished)

    def _track_eta(self, s: PrinterStatus) -> None:
        if not s.is_active or not s.fileName:
            old = self.status
            if (old is not None and old.state == "printing" and s.state == "complete" and self.est_total
                    and self.start_offset is not None and getattr(self, "learnable", False) and self._steady(old)):
                # learn this printer's pace: real printing time vs. the slicer's estimate, and the start-up time
                self.hub.learn_pace(self.conn.id, self.est_total, old.printDuration - self.start_offset, self.start_offset)
            self.est_file = self.est_total = self.start_offset = None
            self.eta_marks, self.eta_half = [], None
            return
        new_file = s.fileName != self.est_file
        if new_file:
            self.est_file, self.est_total, self.start_offset = s.fileName, None, None
            self.eta_marks, self.eta_half = [], None
        # fetch the slicer's estimate – again every 30 s while it is missing (the printer may not answer right after
        # a start or a MakerSlice restart; one failed try left the page at "0 min" for the whole print, 2026-12-14)
        if (self.est_total is None and hasattr(self.driver, "file_estimate")
                and (new_file or time.monotonic() - getattr(self, "est_try", 0.0) >= 30)):
            self.est_try = time.monotonic()

            async def fetch(name: str) -> None:
                with contextlib.suppress(Exception):
                    t = await asyncio.wait_for(self.driver.file_estimate(name), 15)
                    if self.est_file == name:
                        self.est_total = t
            self.hub.spawn(fetch(s.fileName))
        if self.start_offset is None and (s.currentLayer or 0) >= 1 and s.progress > 0:
            kept = self.hub.recall_eta(self.conn.id, s.fileName, s.printDuration) if hasattr(self.hub, "recall_eta") else None
            if kept is not None:
                # MakerSlice restarted during this print: what was measured at its start still holds
                self.start_offset, self.learnable = kept["startOffset"], kept["learnable"]
            elif s.progress < 0.03:
                self.start_offset = s.printDuration      # print time spent before the first layer
                self.learnable = True
            else:
                # first seen mid-print: the usual start-up, NOT "whatever makes the pace 1.0" – that hid a print
                # running 1.5× slower than the slicer said behind 2 h of "start-up" (2026-12-13). Nothing learned.
                usual = (self.hub.start_up_seconds(self.conn.id) if hasattr(self.hub, "start_up_seconds") else None) or 600
                self.start_offset = min(s.printDuration, usual)
                self.learnable = False
            if hasattr(self.hub, "remember_eta"):
                self.hub.remember_eta(self.conn.id, s.fileName, self.start_offset, self.learnable, s.printDuration)
        self._mark_progress(s)
        eta = self.eta(s)
        if eta is not None:
            s.reportedRemainingSeconds = eta

    # The printer's own quiet mode (U1 display) is not visible to MakerSlice: the time between progress steps of the
    # last ~45 min shows the current pace, so a switch between quiet and normal shows within half an hour (2026-12-13).
    RECENT_WINDOW = 45 * 60.0
    RECENT_MIN = 15 * 60.0

    def _mark_progress(self, s) -> None:
        """Remembers (print time, progress) at every change of the (whole-percent) progress – exact step times."""
        if s.state != "printing" or not s.progress or s.progress <= 0:
            return
        marks = self.__dict__.setdefault("eta_marks", [])
        if not marks or s.progress != marks[-1][1]:
            marks.append((s.printDuration, s.progress))
            cut = s.printDuration - self.RECENT_WINDOW * 2
            while len(marks) > 2 and marks[0][0] < cut:
                marks.pop(0)
        if s.progress >= 0.5 and getattr(self, "eta_half", None) is None:
            self.eta_half = (s.printDuration, s.progress)

    def recent_pace(self, s) -> float | None:
        """Real seconds per slicer second over the last ~45 min (whole progress steps), None while too short."""
        marks, est = getattr(self, "eta_marks", None) or [], self.est_total
        if len(marks) < 2 or not est:
            return None
        t1, p1 = marks[-1]
        base = next(((t0, p0) for t0, p0 in marks if t1 - t0 <= self.RECENT_WINDOW), None)
        if base is None or t1 - base[0] < self.RECENT_MIN or p1 - base[1] < 0.02:
            return None
        return max(0.5, min(2.5, (t1 - base[0]) / ((p1 - base[1]) * est)))

    def _steady(self, s) -> bool:
        """First and second half at about the same pace – a print switched between quiet and normal teaches nothing."""
        half, est = getattr(self, "eta_half", None), self.est_total
        if half is None or not est or self.start_offset is None:
            return False
        first = (half[0] - self.start_offset) / (half[1] * est)
        second = (s.printDuration - half[0]) / ((1 - half[1]) * est) if half[1] < 1 else first
        return abs(first / second - 1) < 0.2 if second > 0 else False

    def speed_slowdown(self, s: PrinterStatus) -> float:
        """How much longer than the slicer's time at the speed set on the printer (or the quiet mode about to set it):
        at 50 % the U1 took 1.62× (2026-12-14, night plate: 361 min for 222 estimated) – heating, tool changes and accelerations do not slow down."""
        speed = getattr(s, "speedPercent", None) or 100.0
        hub, conn = getattr(self, "hub", None), getattr(self, "conn", None)
        if speed >= 99.5 and hub is not None and conn is not None and (getattr(hub, "quiet", None) or {}).get(conn.id) == "full":
            if getattr(hub, "QUIET_STRATEGY", "percent") == "limit" and getattr(s, "maxVelocity", None) is not None:
                return hub.QUIET_LIMIT_FACTOR               # tempo limit: only infill and travel are slower
            speed = 50.0                                    # quiet mode on, applied from layer 1 on (enforce_quiet)
        return 1.0 + (100.0 / max(10.0, speed) - 1.0) * 0.78 if speed < 99.5 else 1.0   # 50 %: 1,62× / 1,77× gemessen (14./15.12.)

    def eta(self, s: PrinterStatus) -> float | None:
        est, p = self.est_total, max(0.0, min(1.0, s.progress))
        if not est:
            return None
        slow = Runtime.speed_slowdown(self, s)
        if p <= 0 or self.start_offset is None:
            # still preparing (heating, bed mesh, flow calibration): the slicer's time plus the usual start-up left
            learned = self.hub.pace_factor(self.conn.id) if hasattr(self.hub, "pace_factor") else 1.0
            usual = (self.hub.start_up_seconds(self.conn.id) if hasattr(self.hub, "start_up_seconds") else None) or 600
            return est * (1 - p) * learned * slow + max(0.0, usual - s.printDuration)
        # learned from the last finished prints of this printer (median of real / estimated), 1.0 without history
        learned = self.hub.pace_factor(self.conn.id) if hasattr(self, "hub") and hasattr(self.hub, "pace_factor") else 1.0
        rem = est * (1 - p) * learned * slow
        if self.start_offset is not None and p >= 0.02:
            done = s.printDuration - self.start_offset
            pace = max(0.6, min(1.6, done / (est * p))) if est * p > 0 else 1.0
            w = min(1.0, p / 0.3)                           # trust the real pace more the further the print is
            rem = est * (1 - p) * (learned * slow * (1 - w) + pace * w)
        recent = self.recent_pace(s) if hasattr(self, "recent_pace") else None
        if recent is not None:
            rem = est * (1 - p) * recent                    # the pace right now (quiet/normal, speed changes)
        return rem

    async def _collect_events(self) -> None:
        """Moonraker console (every 30 s) and the MQTT drivers' own notes."""
        if self.driver.kind == "moonraker":
            if not self.online or time.monotonic() - self.last_console < CONSOLE_INTERVAL:
                return
            self.last_console = time.monotonic()
            try:
                events = await asyncio.wait_for(self.driver.recent_events(), 10)
            except (PrinterError, asyncio.TimeoutError):
                return
            for e in events:
                self.hub.eventlog.add(e.level, e.message, f"{self.conn.name} · Konsole", self.conn.id, e.time, merge=True)
                if (self.paused_at is not None and e.level in ("error", "warning") and e.time
                        and self.paused_at - 60 <= e.time <= self.paused_at + 30
                        and (e.level == "error" or self.pause_reason is None)):
                    self.pause_reason = defect_text(e.message.removeprefix("!! "))[:400]
        else:
            for e in self.driver.take_events():
                self.hub.eventlog.add(e.level, e.message, self.conn.name, self.conn.id, e.time)

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task
        if self._emit_handle is not None:
            self._emit_handle.cancel()
            self._emit_handle = None
        await self.camera.stop()
        with contextlib.suppress(Exception):
            await self.driver.close()


class PrinterHub:
    def __init__(self, store: PrinterStore, eventlog: EventLog, *, allow_loopback: bool,
                 broadcast: Callable[[str, dict], None], watchers: Callable[[], int]) -> None:
        self.store = store
        self.eventlog = eventlog
        self._long_tasks: set[asyncio.Task] = set()
        # Leise-Modus per printer (living room): half speed for every print until switched off. quiet.json in the
        # state dir; the poll loop re-applies it after every print start (start G-code resets the speed factor).
        self.quiet_path = store.path.parent / "quiet.json"
        try:
            raw = json.loads(self.quiet_path.read_text())
            # older files: {pid: true} = the full mode
            self.quiet: dict[str, str] = {k: ("full" if v is True else v) for k, v in raw.items() if v in (True, "hood", "full")}
        except (OSError, ValueError, AttributeError):
            self.quiet = {}
        self._quiet_applied: dict[str, float] = {}
        # Nachts automatisch leise (16.12.2026, „etwa ab 23 Uhr … ab 6:30 wieder schnell“): per printer
        # {"from", "to"} plus the last check ("inside") and whether the night switched quiet on itself ("auto",
        # then it switches back in the morning to "before"). quiet_night.json in the state dir.
        self.night_path = store.path.parent / "quiet_night.json"
        try:
            raw = json.loads(self.night_path.read_text())
            self.night: dict[str, dict] = {k: v for k, v in raw.items() if isinstance(v, dict)
                                           and hhmm(v.get("from")) is not None and hhmm(v.get("to")) is not None}
        except (OSError, ValueError, AttributeError):
            self.night = {}
        # quiet "full" ended during a print inside a protected section (speedlock): the section restores half speed
        # at its end, so the poll loop sets the normal tempo (and cover fan) right after it
        self._speed_back: dict[str, dict] = {}
        # Tempo limit of the quiet mode (QUIET_STRATEGY "limit"): printer → its own max_velocity from before, so the
        # limit is taken back when quiet ends – also after a restart of MakerSlice (quiet_limit.json).
        self.limit_path = store.path.parent / "quiet_limit.json"
        try:
            raw = json.loads(self.limit_path.read_text())
            self._limited: dict[str, float] = {k: float(v) for k, v in raw.items() if isinstance(v, (int, float)) and v > 0}
        except (OSError, ValueError, AttributeError):
            self._limited = {}
        self._started = time.monotonic()
        self.now = datetime.now                     # local time of netzpi (tests set their own)
        self.mono = time.monotonic                  # debounce of new spools: immune to clock steps (tests set it)
        self._replenish_set: dict[str, float] = {}
        # Geplante Aktionen (API.md 23): ACE drying at the cheapest spot price, loading a head after the print; the
        # spot prices of DE-LU (power.py, fetched only when app.py starts it). Both on self.clock = self.now.
        self.plans = PlanStore(store.path.parent / "plans.json")
        self.power = PowerPrices(store.path.parent / "power_prices.json", clock=self.clock)
        # EcoFlow STREAM (API.md 24.3): solar, battery and grid from the EcoFlow cloud (polled only when app.py starts it
        # and the owner entered the keys), the learned solar profile – planning prices = spot minus expected solar
        self.solar = EcoFlow(store.path.parent, Vault(store.path.parent), clock=self.clock)
        # Tibber (API.md 26): what a kWh really costs in each 15-min slot, with the owner's access token (same vault);
        # a slot without it is estimated from the spot price (slot_total)
        self.tibber = Tibber(store.path.parent, self.solar.vault, clock=self.clock)
        self._ace_armed: set[tuple[str, str]] = set()   # (printer, box) observed since this start without a gap
        self._running: set[str] = set()                 # plans whose command runs in this process
        self._too_hot: dict[tuple[str, int], dict] = {}  # (printer, box) drying hotter than a new spool takes
        self._start_armed: set[str] = set()             # start plans made or looked at in this process (API.md 24.1)
        self._start_locks: dict[str, asyncio.Lock] = {}  # one plan_start at a time per printer (one start plan each)
        # (printer, box) too humid: (seconds observed above the limit, clock and mono of the last observable poll)
        self._humid: dict[tuple[str, int], tuple[float, float, float]] = {}
        # Start options per printer (Snapmaker U1, like the printer's own print dialog): calibrate the flow (pressure
        # advance) and the vibration compensation before the print, timelapse. start_prefs.json in the state dir.
        self.start_prefs_path = store.path.parent / "start_prefs.json"
        try:
            raw = json.loads(self.start_prefs_path.read_text())
            self.start_prefs: dict[str, dict] = {
                k: {**{n: v[n] for n in self.START_PREFS if isinstance(v.get(n), bool)},
                    **{k: [h for h in v[k] if isinstance(h, int) and 0 <= h <= 3]
                       for k in ("hardened", "uncalibrated") if isinstance(v.get(k), list)}}
                for k, v in raw.items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            self.start_prefs = {}
        self.spools = SpoolStore(store.path.parent / "spools.json")
        self.costs = CostStore(store.path.parent / "costs.json")      # watts, euro per kWh, cost of finished prints
        self.costs.backfill({c.id: c.model for c in store.printers})   # older log entries: their machine part, once
        # Where each print's electricity came from, its CO₂ and the report at its end (API.md 25, printreport.py): the
        # battery's sun/grid mix from every EcoFlow value, the prints from every poll. Reports go to fn(report) in
        # `reporters` (alerts → netzpi); made while none is registered yet (right after a start) they wait in a queue.
        self.energy = EnergyBook(store.path.parent / "print_energy.json", clock=self.clock)
        self.solar.listeners.append(self.on_ecoflow)
        # Akku-Tagebuch (akkutagebuch.py): what the STREAM's AI mode did, every EcoFlow poll, next to the price
        self.diary = Diary(store.path.parent, clock=self.clock)
        self.reporters: list[Callable[[dict], None]] = []
        self._report_queue: list[dict] = []
        self._reporting: set[tuple] = set()
        self.loaded = LoadedStore(store.path.parent / "loaded-filaments.json", CATALOG)   # brand filament per head
        # Vorab-Check (preflight.py): prints marked „Gut geworden“ in the history; the library (its G-codes and their
        # checks) is set by the library service
        self.good = GoodPrints(store.path.parent / "good-prints.json")
        self.library = None
        # Head map for the next start (file head → physical head, U1 SET_PRINT_EXTRUDER_MAP) and the one of the
        # running print (spool counting / wear go to the heads that really print).
        self.next_map: dict[str, list[int]] = {}
        self.print_map: dict[str, list[int]] = {}
        self.maintenance = Maintenance(store.path.parent / "maintenance.json")
        self.allow_loopback = allow_loopback
        self.broadcast = broadcast
        self.watchers = watchers
        self.runtimes: dict[str, Runtime] = {}
        # 0.2: fn(runtime, "status" | "failed" | "removed"), called in the polling loop; must not wait.
        self.observers: list[Callable[[Runtime, str], None]] = []

    def notify(self, rt: Runtime, event: str) -> None:
        for fn in list(self.observers):
            try:
                fn(rt, event)
            except Exception:  # noqa: BLE001 – an observer never breaks polling
                log.exception("Beobachter für %s fehlgeschlagen", rt.conn.name)

    def watch_camera(self, pid: str) -> Feed | None:
        """Wakes the camera of a printer with a snapshot camera and returns its feed (picture(), frame_time)."""
        rt = self.runtimes.get(pid)
        if rt is None or rt.driver.capabilities(rt.status)["camera"] != "snapshot":
            return None
        rt.camera.touch()
        return rt.camera

    async def capture_picture(self, pid: str, timeout: float = 12.0) -> bytes | None:
        """Wakes the camera and waits for a fresh picture; the newest JPEG or None."""
        start = time.time()
        feed = self.watch_camera(pid)
        if feed is None:
            return None
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            kind, jpeg = feed.picture()
            if kind == "frame" and jpeg is not None and feed.frame_time >= start - 5:
                return jpeg
            if kind == "unavailable":
                break
            await asyncio.sleep(0.5)
            feed = self.watch_camera(pid) or feed
        kind, jpeg = feed.picture()
        return jpeg if kind == "frame" else None

    def log(self, level: str, message: str, conn: PrinterConnection, dedupe: bool = False) -> None:
        if dedupe:
            # A command already noted the same ("Druck pausiert"): no second entry from the status change.
            for e in reversed(self.eventlog.entries):
                if e["printerId"] == conn.id:
                    if e["message"] == message and time.time() - e["time"] < 60:
                        return
                    break
        self.eventlog.add(level, message, conn.name, conn.id)

    async def start(self) -> None:
        for conn in self.store.printers:
            self._add_runtime(conn)

    def _add_runtime(self, conn: PrinterConnection) -> Runtime:
        rt = Runtime(self, conn)
        self.runtimes[conn.id] = rt
        rt.start()
        return rt

    async def close(self) -> None:
        await self.power.stop()
        await self.solar.stop()
        await self.tibber.stop()
        self.energy.flush()
        for rt in list(self.runtimes.values()):
            await rt.stop()
        self.runtimes.clear()

    def wake_all(self) -> None:
        for rt in self.runtimes.values():
            rt.wake.set()

    def runtime(self, pid: str) -> Runtime:
        rt = self.runtimes.get(require_id(pid))
        if rt is None:
            raise printer_not_found()
        return rt

    def printers_json(self) -> list[dict]:
        return [p.to_api() for p in self.store.printers]

    def states_json(self) -> dict:
        return {pid: rt.state_json() for pid, rt in self.runtimes.items()}

    # --- configuration ---------------------------------------------------------------------------------------------
    async def add(self, body: dict) -> Runtime:
        conn = parse_input(body)
        await check_host(conn.host, allow_loopback=self.allow_loopback)
        self.store.add(conn)
        rt = self._add_runtime(conn)
        self.eventlog.add("info", f"Drucker hinzugefügt: {conn.name}", "MakerSlice", conn.id)
        self.broadcast("printers", {"printers": self.printers_json()})
        return rt

    @staticmethod
    def _refuse_while_running(rt: Runtime, what: str) -> None:
        """A long command (calibration, ACE load) belongs to this runtime: a new one would show the printer idle and
        accept a second command while the first still runs on the printer (review 06.12.)."""
        if rt.command_lock.locked():
            raise ApiError(409, "command_running", f"Gerade läuft „{rt.busy or 'ein Befehl'}“. {what} geht erst danach "
                                                   "(oder vorher „Stopp“).")

    async def update(self, pid: str, body: dict) -> Runtime:
        old = self.runtime(pid)
        self._refuse_while_running(old, "Bearbeiten")
        conn = parse_input(body, old.conn)
        await check_host(conn.host, allow_loopback=self.allow_loopback)
        self.store.update(conn)
        await old.stop()
        rt = self._add_runtime(conn)
        self.broadcast("printers", {"printers": self.printers_json()})
        rt.emit()
        return rt

    async def remove(self, pid: str) -> None:
        rt = self.runtime(pid)
        self._refuse_while_running(rt, "Entfernen")
        self.store.remove(pid)
        del self.runtimes[pid]
        self.plans.forget(pid)
        await rt.stop()
        self.notify(rt, "removed")
        self.eventlog.add("info", f"Drucker entfernt: {rt.conn.name}", "MakerSlice", pid)
        self.broadcast("printers", {"printers": self.printers_json()})

    async def test(self, body: dict) -> dict:
        existing = None
        if isinstance(body, dict) and body.get("id") is not None:
            existing = self.runtime(str(body["id"])).conn
        conn = parse_input(body, existing)
        await check_host(conn.host, allow_loopback=self.allow_loopback)
        driver = drivers.make(conn)
        try:
            s = await asyncio.wait_for(driver.status(), POLL_TIMEOUT)
        except asyncio.TimeoutError:
            return {"ok": False, "message": str(PrinterTimeout())}
        except PrinterError as e:
            return {"ok": False, "message": str(e)}
        finally:
            with contextlib.suppress(Exception):
                await driver.close()
        text = constants.JOB_STATES.get(s.state, "Unbekannt")
        message = f"Verbunden – Status: {text}" + (f", Firmware {s.firmware}" if s.firmware else "")
        return {"ok": True, "state": s.state, "stateText": text, "firmware": s.firmware, "message": message}

    async def refresh(self, pid: str) -> Runtime:
        rt = self.runtime(pid)
        await rt.poll()
        return rt

    # --- Rollen-Füllstand (API.md 5.5) ------------------------------------------------------------------------------
    def spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._long_tasks.add(task)
        task.add_done_callback(self._long_tasks.discard)

    @staticmethod
    def single_spool(rt: Runtime | None) -> bool:
        """Kobra S1 with Rinkhals (Moonraker) and no ACE data: one external spool, counted on head 0."""
        return (rt is not None and rt.conn.model == "kobraS1" and rt.conn.kind == "moonraker"
                and getattr(rt.status, "ace", None) is None)

    def head_filaments(self, rt: Runtime) -> list[LoadedFilament]:
        """What is loaded per head: the printer's report, else what was chosen on the page (Kobra S1 with Rinkhals:
        Klipper reports no filament) – for the material price, nozzle wear and the CO₂ of a print."""
        fil = list(rt.status.filaments) if rt.status else []
        loaded = getattr(self, "loaded", None)
        if fil or loaded is None:
            return fil
        return [LoadedFilament(not e.get("empty"), e.get("vendor"), e.get("material") or e.get("printerType"),
                               e.get("subType"), e.get("color")) if e else LoadedFilament(False)
                for e in loaded.get(rt.conn.id)]

    async def take_spools(self, rt: Runtime, file_name: str, fraction: float, key: str, state: str | None = None,
                          seconds: float | None = None, end: float | None = None) -> None:
        """A print ended (at `end`, default now): its grams per head (printer metadata) come off the counted spools and
        go into the wear counters of the nozzles (maintenance.py); with `state` its cost goes into the cost log
        (costs.py)."""
        tracked = self.spools.finish(rt.conn.id, file_name, fraction >= 1.0)
        empty: list[int] = []
        grams: list[float] | None = None
        if tracked is not None:                                  # counted per head while it ran (spools.track)
            grams, empty = tracked
            fraction = 1.0
        elif hasattr(rt.driver, "file_grams"):
            try:
                grams = await asyncio.wait_for(rt.driver.file_grams(file_name), POLL_TIMEOUT)
            except (PrinterError, asyncio.TimeoutError) as e:
                log.warning("Verbrauch von %s nicht abrufbar: %s", file_name, e)
            m = self.print_map.get(rt.conn.id)
            if grams and m:                                      # file heads → the heads that really printed
                phys = [0.0] * len(grams)
                for i, g in enumerate(grams):
                    j = m[i] if i < len(m) else i
                    if j < len(phys):
                        phys[j] += g
                grams = phys
        if grams:
            if self.spools.counted.get(rt.conn.id) != key:      # same print only once (spools.take marks it)
                fil = self.head_filaments(rt)
                mats = [f"{f.type or ''}-{f.subType or ''}" if f.present else None for f in fil]
                self.maintenance.add_print(rt.conn.id, [g * max(0.0, min(1.0, fraction)) for g in grams], mats)
            taken = self.spools.take(rt.conn.id, key, grams, fraction, empty)
            if taken:
                self.log("info", "Filament verbraucht: " + ", ".join(
                    f"Kopf {h + 1} {u:.0f} g ({'leer gelaufen' if h in empty else f'noch ≈ {left:.0f} g'})"
                    for h, u, left in taken), rt.conn)
                rt.emit()
        if state is not None:
            used = [max(0.0, g) * max(0.0, min(1.0, fraction)) for g in grams] if grams else None
            await self.close_print(rt, file_name, state, key, seconds, used, end)

    async def close_print(self, rt: Runtime, file_name: str, state: str, key: str, seconds: float | None,
                          used: list[float] | None, end: float | None = None) -> dict | None:
        """A print ended: its electricity (where from, cost, CO₂ – printreport.settle), the cost book entry with that
        cost, then the report (API.md 25). Returns the report (None when this end was reported already)."""
        end = time.time() if end is None else end
        found = self.energy.take(rt.conn.id, file_name, end)
        rec_key, rec = found if found is not None else (None, None)
        split = None
        try:
            split = self.energy_split(rt, rec, seconds, end)
        except Exception:  # noqa: BLE001 – the cost book then uses the fixed kWh price
            log.exception("Strombilanz %s", rt.conn.name)
        entry = self.record_cost(rt, file_name, state, seconds, used, key, end, split)
        return await self.finish_report(rt, file_name, state, seconds, end, entry, split, rec, rec_key, used)

    def record_cost(self, rt: Runtime, file_name: str, state: str, seconds: float | None, used: list[float] | None,
                    key: str, end: float | None = None, split: dict | None = None) -> dict | None:
        """Cost of a finished print: grams per head it really used × that head's price, the time the printer was busy
        × its watts × what that electricity cost (split: spot price with the tariff, sun and battery – API.md 25; else
        the fixed euro per kWh), that time × its machine rate (costs.py). Logged as „Kosten des Drucks ≈ 3,82 €
        (Material 1,49 € + Strom 0,37 € + Maschine 1,96 €)“ – not „Druckkosten“, which before a print means material +
        electricity only."""
        fil = self.head_filaments(rt)
        material = self.spools.cost(rt.conn.id, used, [f.type if f.present else None for f in fil]) if used else None
        entry = self.costs.record(rt.conn.id, rt.conn.model, file_name, state, seconds, used, material, key, end,
                                  electricity=split["costCt"] / 100 if split is not None else None)
        if entry is not None:
            self.log("info", f"Kosten des Drucks ≈ {describe(entry)}", rt.conn)
        return entry

    # --- Herkunft des Stroms, CO₂, Bericht nach dem Druck (API.md 25, printreport.py) ---------------------------------
    def on_ecoflow(self, live: dict) -> None:
        """Every EcoFlow value (also without a print): the battery's counted sun/grid mix."""
        self.energy.battery_sample(live.get("at") or self.clock(), live.get("solarW"), live.get("gridW"),
                                   live.get("loadW"))
        self.diary.record(self.solar.diary, self.tibber.price_now())

    def energy_tick(self, rt: Runtime, s: PrinterStatus) -> None:
        """A poll of a running print: the energy since the last poll, split like the house load (EcoFlow, at most
        12 min old, ecoflow.FRESH – else grid), plus the slicer's time and the parts on the plate for the report."""
        now = self.clock()
        busy = busy_seconds(s)
        if not busy and rt.print_started_at is not None:
            busy = max(0.0, time.time() - rt.print_started_at)        # Bambu: the hub's own clock, like the cost book
        parts = None
        if s.objects:
            sig = (s.fileName, len(s.objects), len(s.excludedObjects))
            cached = getattr(rt, "parts_cache", None)
            if cached is None or cached[0] != sig:
                rt.parts_cache = cached = (sig, gcodecheck.status_parts(s.objects, s.excludedObjects))
            parts = cached[1]
        self.energy.sample(rt.conn.id, s.fileName or "", now - busy, now, self.costs.watts_for(rt.conn.id, rt.conn.model),
                           self.solar.fresh(), rt.est_total, parts)

    def resume_reports(self, rt: Runtime, s: PrinterStatus) -> None:
        """The first status after a start of MakerSlice. (1) Ends whose report a restart cut off: the normal end path
        again – spools, cost book and report each count one end only once. (2) A print whose record still runs while
        the printer reports it ended with the same file (MakerSlice was off at its end): booked like a seen end, the
        end from Klipper's busy time; without that time (Bambu) or when it does not fit, dropped without a report."""
        pid = rt.conn.id
        for rec in self.energy.pending(pid):
            e = rec["ended"]
            self.spawn(self.take_spools(rt, rec["file"], e["fraction"], e["key"], e["state"], e["seconds"], e["end"]))
        found = self.energy.running(pid)
        if found is None or s.is_active:
            return                                  # running: the next sample goes on with it (or replaces it)
        rec, busy = found[1], busy_seconds(s)
        end = rec["start"] + busy
        if (s.state in ("complete", "cancelled", "error") and s.fileName == rec["file"] and busy > 0
                and rec["last"] - 60 <= end <= self.clock() + 60):
            fraction = 1.0 if s.state == "complete" else s.progress
            key = f"{s.fileName}|{int(s.printDuration or 0) // 60}|{s.state}"
            self.energy.end(pid, s.fileName, s.state, key, fraction, busy, end)
            self.spawn(self.take_spools(rt, s.fileName, fraction, key, s.state, busy, end))
        else:
            self.energy.drop(pid)

    def slot_total(self, slot: int) -> tuple[float, str]:
        """(ct/kWh the owner pays in this 15-min slot, where the number is from) – API.md 26: "tibber" – Tibber's own
        price of the slot (VAT and fees included); else "spot" – estimated, spot × (1 + VAT) + surcharge (API.md
        25.1); without a spot price "fixed" – the fixed kWh price."""
        s = int(slot) // printreport.SLOT * printreport.SLOT
        exact = self.tibber.prices.get(s)
        if exact is not None:
            return exact, "tibber"
        spot = self.power.prices.get(s)
        if spot is None:
            return self.costs.price() * 100, "fixed"
        return self.costs.end_price(spot), "spot"

    def slot_price(self, slot: int) -> tuple[float, bool]:
        """slot_total for printreport.settle: (ct/kWh, from a price of that slot – not the fixed kWh price)."""
        price, source = self.slot_total(slot)
        return price, source != "fixed"

    def energy_split(self, rt: Runtime, rec: dict | None, seconds: float | None, end: float) -> dict | None:
        """printreport.settle of a print that ended at `end`, scaled to the cost book's kWh (time × watts)."""
        secs = max(0.0, float(seconds or 0.0))
        watts = self.costs.watts_for(rt.conn.id, rt.conn.model)
        kwh = secs / 3600 * watts / 1000 if secs > 0 else None
        return printreport.settle(rec, kwh, end - secs, end, self.slot_price, self.power.co2_of,
                                  tibber_of=lambda slot: self.slot_total(slot)[1] == "tibber")

    async def _report_hints(self, file_name: str, slicer: float | None, start: float) -> list[str] | None:
        """The Vorab-Check hints (API.md 21) of the printed G-code in the library; None when it is not there or was not
        checked (calibration, no settings)."""
        if self.library is None:
            return None
        try:
            it = self.library.find_gcode(file_name.rsplit("/", 1)[-1],
                                         {"estimate": slicer, "start": start} if slicer else None)
            check = await asyncio.wait_for(self.library.ensure_check(it), 60) if it is not None else None
        except Exception:  # noqa: BLE001 – the report goes out without hints
            return None
        if not isinstance(check, dict) or not isinstance(check.get("hints"), list):
            return None
        return [str(h) for h in check["hints"]]

    async def _report_kinds(self, rt: Runtime, file_name: str, slicer: float | None, start: float,
                            entry: dict | None) -> list[dict] | None:
        """What a piece of every kind on the plate cost (partcosts.py, API.md 25.6): from the parts the slicing machine
        wrote to the end of the library G-code and this print's cost book entry. None when the file carries none, is
        not in the library, or the entry has no total."""
        if self.library is None or entry is None or entry.get("total") is None:
            return None
        try:
            it = self.library.find_gcode(file_name.rsplit("/", 1)[-1],
                                         {"estimate": slicer, "start": start} if slicer else None)
            stats = await asyncio.to_thread(partcosts.read, self.library.path_of(it)) if it is not None else None
            if stats is None:
                return None
            found, over = partcosts.kinds(stats)
            fil = self.head_filaments(rt)
            m = self.print_map.get(rt.conn.id) or []
            heads = max([len(k["grams"]) for k in found] + [len(over["grams"])], default=0)
            prices = []
            for i in range(heads):                       # file head → the head that really printed → its price per kg
                h = m[i] if i < len(m) else i
                f = fil[h] if h < len(fil) else None
                prices.append(self.spools.price(rt.conn.id, h, f.type if f is not None and f.present else None))
            return partcosts.split(found, over, entry, prices)
        except Exception:  # noqa: BLE001 – the report goes out with „je Teil“ as before
            log.exception("Kosten je Teileart %s", rt.conn.name)
            return None

    @staticmethod
    def _status_parts(rt: Runtime) -> int | None:
        s = rt.status
        return gcodecheck.status_parts(getattr(s, "objects", None), getattr(s, "excludedObjects", None)) if s else None

    async def finish_report(self, rt: Runtime, file_name: str, state: str, seconds: float | None, end: float,
                            entry: dict | None, split: dict | None, rec: dict | None, rec_key: str | None,
                            used: list[float] | None) -> dict | None:
        """The short report of an ended print – exactly once per end: kept (history) and its record dropped before it
        goes to the event log and the reporters (alerts → netzpi)."""
        pid = rt.conn.id
        end = entry["end"] if entry is not None else end
        secs = max(0.0, float(seconds or 0.0))
        if self.energy.was_reported(pid, file_name, end, state):
            if rec_key is not None:
                self.energy.forget(rec_key)
            return None
        token = (pid, file_name, round(end))
        if token in self._reporting:
            return None
        self._reporting.add(token)
        try:
            slicer = (rec or {}).get("slicer") or None
            start = entry["start"] if entry is not None else end - secs
            hints = await self._report_hints(file_name, slicer, start)
            kinds = await self._report_kinds(rt, file_name, slicer, start, entry) if state == "complete" else None
            fil = self.head_filaments(rt)
            materials = [(f.type, getattr(f, "subType", None)) if f.present else None for f in fil]
            report = printreport.build(
                printer=rt.conn.name, printer_id=pid, file=file_name, state=state, start=start, end=end, seconds=secs,
                slicer=slicer, split=split, cost=entry, parts=(rec or {}).get("parts") or self._status_parts(rt),
                material_g=printreport.material_co2(used, materials), hints=hints, kinds=kinds)
            if self.energy.was_reported(pid, file_name, end, state):
                if rec_key is not None:             # reported meanwhile (while the hints were looked up)
                    self.energy.forget(rec_key)
                return None
            self.energy.add_report(report, rec_key)
        except Exception:  # noqa: BLE001 – the cost is booked; the record stays and a restart tries the report again
            log.exception("Bericht nach dem Druck %s", rt.conn.name)
            return None
        finally:
            self._reporting.discard(token)
        self.log("info", report["text"], rt.conn)
        self._send_report(report)
        return report

    def _send_report(self, report: dict) -> None:
        if not self.reporters:
            self._report_queue.append(report)
            del self._report_queue[:-20]
            return
        for fn in list(self.reporters):
            try:
                fn(report)
            except Exception:  # noqa: BLE001 – a reporter never breaks the hub
                log.exception("Bericht nach dem Druck nicht übergeben")

    def add_reporter(self, fn: Callable[[dict], None]) -> None:
        """fn(report) for every report from now on – and the ones made before it was there (right after a start)."""
        self.reporters.append(fn)
        queued, self._report_queue = self._report_queue, []
        for r in queued:
            self._send_report(r)

    def remove_reporter(self, fn: Callable[[dict], None]) -> None:
        if fn in self.reporters:
            self.reporters.remove(fn)

    # --- Druckkosten (API.md 5.6) -------------------------------------------------------------------------------------
    def costs_json(self, pid: str | None = None) -> dict:
        """GET /api/costs: the settings for all printers (euro per kWh, the calculation), per printer its own (watts,
        machine, amortisation), the cost of this and last month (one printer or all)."""
        return {**self.costs.hub_settings(),
                "printers": {p: self.costs.printer_settings(p, rt.conn.model) for p, rt in self.runtimes.items()},
                "summary": self.costs.summary(pid)}

    def set_costs(self, body: dict) -> dict:
        """Any of costs.HUB_FIELDS for the hub ({"kwhPrice": euro per kWh | null, "markupPercent": …}) and/or
        {"printerId", …} with costs.PRINTER_FIELDS for one printer ("watts", "purchasePrice", …); null = Richtwert.
        Everything is checked before anything is saved."""
        hub_values = {f: body[f] for f in COST_HUB_FIELDS if f in body}
        printer_values = {f: body[f] for f in COST_PRINTER_FIELDS if f in body}
        if not hub_values and not printer_values:
            raise invalid("Ungültige Anfrage.")
        for f, v in hub_values.items():
            if not check_field(f, v):
                raise invalid(COST_ERRORS[f], f)
        rt = None
        if printer_values:
            pid = body.get("printerId")
            rt = self.runtime(pid if isinstance(pid, str) else "")
            for f, v in printer_values.items():
                if not check_field(f, v):
                    raise invalid(COST_ERRORS[f], f)
        self.costs.update({**hub_values, **printer_values}, rt.conn.id if rt is not None else None)
        for f, v in hub_values.items():
            self.eventlog.add("info", setting_text(f, self.costs.value(f), v is None), "MakerSlice")
        for f, v in printer_values.items():
            self.log("info", setting_text(f, self.costs.value(f, rt.conn.id, rt.conn.model), v is None), rt.conn)
        for r in (list(self.runtimes.values()) if hub_values else [rt]):
            r.emit()
        return self.costs_json()

    # --- Startoptionen ----------------------------------------------------------------------------------------------
    # sameColor: the U1 refills from another head only with identical material and colour (else it pauses and asks)
    START_PREFS = {"flow": False, "shaper": False, "timelapse": False, "sameColor": False}
    REPLENISH_GCODE = "SET_PRINT_PREFERENCES AUTO_REPLENISH_FILAMENT=1 REPLENISH_IGNORE_COLOR={}"

    def set_start_prefs(self, pid: str, prefs: dict) -> None:
        self.start_prefs[pid] = {k: bool(prefs.get(k, v)) for k, v in self.START_PREFS.items()}
        # heads with a hardened nozzle (for abrasive filament: glow, CF/GF) – only MakerSlice and the slicer need it
        self.start_prefs[pid]["hardened"] = sorted({h for h in prefs.get("hardened") or [] if isinstance(h, int) and 0 <= h <= 3})
        # heads whose nozzle was swapped and whose offset was not measured since (two-colour prints shift)
        self.start_prefs[pid]["uncalibrated"] = sorted({h for h in prefs.get("uncalibrated") or [] if isinstance(h, int) and 0 <= h <= 3})
        with contextlib.suppress(OSError):
            tmp = self.start_prefs_path.with_name(".start_prefs.json.tmp")
            tmp.write_text(json.dumps(self.start_prefs))
            tmp.replace(self.start_prefs_path)

    # --- Leise-Modus ------------------------------------------------------------------------------------------------
    QUIET_PERCENT = 50
    # How "Leise" slows a Klipper printer (user 16.12.2026: „Tempolimit finde ich gut“):
    #   "limit"   SET_VELOCITY_LIMIT VELOCITY=120 – first layer, outer walls, top surfaces and ironing are slower than
    #             that anyway and stay exactly as sliced; only infill and travel (the loud part) are capped. No G-code
    #             is changed, a U1 owner measured about +12 % time instead of +60–75 %.
    #   "percent" M220 50 % with the wrapped sections of speedlock.py (until 16.12.2026) – still used for printers
    #             without a readable max_velocity (Bambu: speed mode "Leise").
    QUIET_STRATEGY = "limit"
    QUIET_LIMIT = 120                # mm/s
    QUIET_LIMIT_FACTOR = 1.05        # how much longer a print takes with the limit – measured 16./17.12.2026
    LEFTOVER_WINDOW = 4 * 3600       # s after a start of MakerSlice: a print still at 50 % from "percent" goes to 100 %
    # „Haubenlüfter nur laut wenn unbedingt nötig bzw sinnvoll“ (16.12.2026): in the cooling mode (PLA/PETG) the cover
    # fan always runs at the quiet base speed and speeds up by itself above the target temperature. The filter modes
    # (ASA/ABS) keep the printer's own speed unless a quiet mode is on.
    HOOD_ALWAYS_QUIET = True

    QUIET_MODES = ("hood", "full")   # hood: only the top cover fan quieter; full: also the tempo

    def set_quiet(self, pid: str, mode: str | None) -> None:
        if mode in self.QUIET_MODES:
            self.quiet[pid] = mode
        else:
            self.quiet.pop(pid, None)
        with contextlib.suppress(OSError):
            tmp = self.quiet_path.with_name(".quiet.json.tmp")
            tmp.write_text(json.dumps(self.quiet))
            tmp.replace(self.quiet_path)

    # speedlock.py: first layer, top surfaces and ironing run at 101 % (the slicer's tested speeds + a marker) and
    # restore the tempo from before at their end – the hub never changes the tempo while such a section runs.
    FIXED_PERCENT = 101

    def in_fixed(self, s: PrinterStatus | None) -> bool:
        return s is not None and s.speedPercent is not None and abs(s.speedPercent - self.FIXED_PERCENT) < 0.5

    def _save_night(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.night_path.with_name(".quiet_night.json.tmp")
            tmp.write_text(json.dumps(self.night))
            tmp.replace(self.night_path)

    def set_night(self, pid: str, cfg: dict | None) -> None:
        if cfg:
            self.night[pid] = {"from": cfg["from"], "to": cfg["to"]}      # checked again at the next poll
        else:
            self.night.pop(pid, None)
        self._save_night()

    def night_tick(self, pid: str, name: str, now: datetime | None = None) -> None:
        """At the start of the night window quiet goes to "full" (unless it already is); at its end back to the mode
        from before – only when the night switched it on itself (a mode chosen by hand at night stays)."""
        cfg = self.night.get(pid)
        if not cfg:
            return
        inside = in_night(cfg, now or self.now())
        if cfg.get("inside") == inside:
            return
        first = "inside" not in cfg
        cfg["inside"] = inside
        cur = self.quiet.get(pid)
        if inside and cur != "full":
            cfg["auto"], cfg["before"] = True, cur
            self.set_quiet(pid, "full")
            self._quiet_applied.pop(pid, None)
            self._speed_back.pop(pid, None)
            self.eventlog.add("info", f"Nachts leise ab {cfg['from']}", name, pid)
        elif not inside and not first and cfg.get("auto"):
            before = cfg.pop("before", None)
            cfg["auto"] = False
            if cur == "full":
                self.set_quiet(pid, before if before in self.QUIET_MODES else None)
                self._speed_back[pid] = {"speed": before != "full", "hood": before is None}
                self._quiet_applied.pop(pid, None)
                self.eventlog.add("info", f"Ab {cfg['to']} wieder normales Tempo", name, pid)
        self._save_night()

    async def _hood_normal(self, s: PrinterStatus, d: Driver) -> None:
        """Top cover fan back to the start G-code's 60 % (cooling mode keeps its temperature control)."""
        p = s.purifier
        if p is not None and p.modeId in (1, 2, 3) and hasattr(d, "run_gcode"):
            extra = (f" ALARM_TEMP={p.criticalTemp or 51:g} DYNAMIC_FAN_CONTROL=1" if p.modeId == 1 else "")
            await d.run_gcode(f"SET_PURIFIER_MODE MODE={p.modeId} DESIRE_TEMP={p.desiredTemp or 45:g} "
                              f"FAN_SPEED=0.6{extra}", timeout=30)

    def uses_limit(self, rt: Runtime) -> bool:
        """Quiet by a tempo limit: Klipper printers whose max_velocity MakerSlice can read and set."""
        return (self.QUIET_STRATEGY == "limit" and hasattr(rt.driver, "run_gcode")
                and getattr(rt.status, "maxVelocity", None) is not None)

    def _save_limited(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.limit_path.with_name(".quiet_limit.json.tmp")
            tmp.write_text(json.dumps(self._limited))
            tmp.replace(self.limit_path)

    async def _limit_off(self, rt: Runtime) -> None:
        """Quiet ended: the printer's own max_velocity from before – printing or not, but never into the blocked
        G-code queue of a start sequence."""
        s, pid = rt.status, rt.conn.id
        before = self._limited.get(pid)
        if before is None or rt.command_lock.locked() or getattr(s, "klippyState", None) not in (None, "ready"):
            return
        if s.state == "printing" and (s.currentLayer is None or s.currentLayer < 1):
            return
        if s.maxVelocity is not None and s.maxVelocity >= before - 1:
            self._limited.pop(pid, None)             # already back (a restart of Klipper resets it)
            self._save_limited()
            return
        if time.monotonic() - self._quiet_applied.get(pid, 0) < 20:
            return
        self._quiet_applied[pid] = time.monotonic()
        try:
            await rt.driver.run_gcode(f"SET_VELOCITY_LIMIT VELOCITY={before:g}", timeout=30)
            self.eventlog.add("info", "Leise-Modus beendet: Tempolimit aufgehoben", rt.conn.name, pid)
        except PrinterError as e:
            self._quiet_applied[pid] = time.monotonic() + 100
            log.warning("Tempolimit aufheben %s: %s", rt.conn.name, e)

    async def enforce_quiet(self, rt: Runtime) -> None:
        """While a quiet mode is on and a print runs: "full" keeps the tempo limit (or half speed / the speed mode
        "Leise" where there is no limit), and the top cover fan stays quiet. Also switches the night window and takes
        the tempo back after quiet ended."""
        s = rt.status
        if s is None:
            return
        pid = rt.conn.id
        self.night_tick(pid, rt.conn.name)
        if s.state not in ("printing", "paused"):
            self._speed_back.pop(pid, None)
        mode = self.quiet.get(pid)
        if pid in self._limited and mode != "full":
            await self._limit_off(rt)
        hood_only = not mode and self.HOOD_ALWAYS_QUIET
        if (not mode and pid not in self._speed_back and not hood_only) or s.state != "printing" or rt.command_lock.locked():
            return
        # Not during the start sequence (heating, bed mesh, flow calibration): the printer's G-code queue is blocked,
        # every try timed out and still stayed queued – eight identical commands piled up (2026-12-12 00:03).
        layer = getattr(s, "currentLayer", None)
        if layer is not None and layer < 1:
            return
        if time.monotonic() - self._quiet_applied.get(rt.conn.id, 0) < 20:
            return
        speed = rt.driver.capabilities(s)["speed"]
        if mode == "full" and self.uses_limit(rt) and s.maxVelocity > self.QUIET_LIMIT + 1:
            # the tempo limit does not touch the speed factor: set it also while an older wrapped file runs a
            # section at 101 % (its top layer irons for hours, 16.12.2026)
            try:
                self._quiet_applied[pid] = time.monotonic()
                self._limited.setdefault(pid, s.maxVelocity)
                self._save_limited()
                await rt.driver.run_gcode(f"SET_VELOCITY_LIMIT VELOCITY={self.QUIET_LIMIT}", timeout=30)
                self.eventlog.add("info", f"Leise-Modus: Tempolimit {self.QUIET_LIMIT} mm/s", rt.conn.name, pid)
            except PrinterError as e:
                self._quiet_applied[pid] = time.monotonic() + 100
                log.warning("Leise-Modus %s: %s", rt.conn.name, e)
            return
        if self.in_fixed(s):
            return                                  # a protected section runs at the slicer's speed – after it
        try:
            back = self._speed_back.pop(pid, None)
            if back:
                self._quiet_applied[pid] = time.monotonic()
                if back.get("speed") and speed == "percent" and (s.speedPercent is None or abs(s.speedPercent - 100) > 2):
                    await rt.driver.set_speed_percent(100)
                elif back.get("speed") and speed == "modes" and s.speedMode != 2:
                    await rt.driver.set_speed_mode(2)
                if back.get("hood") and not self.HOOD_ALWAYS_QUIET:
                    await self._hood_normal(s, rt.driver)
                self.eventlog.add("info", "Leise-Modus beendet: normales Tempo", rt.conn.name, pid)
                return
            if mode != "full":
                pass
            elif self.uses_limit(rt):
                if (speed == "percent" and s.speedPercent is not None and abs(s.speedPercent - self.QUIET_PERCENT) <= 2
                        and time.monotonic() - self._started < self.LEFTOVER_WINDOW):
                    # a print that still runs at half speed from before the tempo limit (deploy during a night print)
                    self._quiet_applied[pid] = time.monotonic()
                    await rt.driver.set_speed_percent(100)
                    self.eventlog.add("info", "Leise-Modus: Tempo wieder 100 % (Tempolimit statt halbem Tempo)", rt.conn.name, pid)
                    return
            elif speed == "percent" and (s.speedPercent is None or abs(s.speedPercent - self.QUIET_PERCENT) > 2):
                self._quiet_applied[rt.conn.id] = time.monotonic()
                await rt.driver.set_speed_percent(self.QUIET_PERCENT)
                self.eventlog.add("info", f"Leise-Modus: Tempo {self.QUIET_PERCENT} %", rt.conn.name, rt.conn.id)
            elif speed == "modes" and s.speedMode != 1:
                self._quiet_applied[rt.conn.id] = time.monotonic()
                await rt.driver.set_speed_mode(1)
                self.eventlog.add("info", "Leise-Modus: Tempo-Stufe Leise", rt.conn.name, rt.conn.id)
            await self._quiet_hood(rt, cooling_only=not mode)
        except PrinterError as e:
            # busy printer: the command may still be queued there – wait 2 minutes instead of sending it again
            self._quiet_applied[rt.conn.id] = time.monotonic() + 100
            log.warning("Leise-Modus %s: %s", rt.conn.name, e)

    def take_next_map(self, pid: str) -> list[int] | None:
        """Used once by the driver right before a start; remembered for the running print."""
        m = self.next_map.pop(pid, None)
        if m:
            self.print_map[pid] = m
        else:
            self.print_map.pop(pid, None)
        return m

    # --- pace of the printer vs. the slicer (remaining time) --------------------------------------------------------
    def learn_pace(self, pid: str, estimated: float, actual: float, start_up: float) -> None:
        if estimated < 600 or actual <= 0:
            return
        ratio = max(0.5, min(2.0, actual / estimated))
        hist = self.__dict__.setdefault("pace", self._load_pace())
        rows = hist.setdefault(pid, [])
        rows.append({"ratio": round(ratio, 3), "startUp": round(start_up), "at": int(time.time())})
        del rows[:-10]
        with contextlib.suppress(OSError):
            (self.store.path.parent / "pace.json").write_text(json.dumps(hist))
        if pid in self.runtimes:
            self.log("info", f"Tempo gelernt: Druck dauerte {ratio:.0%} der Slicer-Schätzung, Vorbereitung "
                             f"{start_up / 60:.0f} min", self.runtimes[pid].conn)

    # what _track_eta measured at the start of the running print, kept across restarts of the service (deploys)
    def remember_eta(self, pid: str, file: str, start_offset: float, learnable: bool, print_duration: float) -> None:
        data = self.__dict__.setdefault("eta_kept", self._load_json("eta.json"))
        data[pid] = {"file": file, "startOffset": round(start_offset, 1), "learnable": learnable,
                     "seen": round(print_duration, 1)}
        with contextlib.suppress(OSError):
            (self.store.path.parent / "eta.json").write_text(json.dumps(data))

    def recall_eta(self, pid: str, file: str, print_duration: float) -> dict | None:
        """The kept start of this print – only for the same file and a print time that went on (not a new print)."""
        k = self.__dict__.setdefault("eta_kept", self._load_json("eta.json")).get(pid)
        if not isinstance(k, dict) or k.get("file") != file or not isinstance(k.get("startOffset"), (int, float)):
            return None
        if print_duration + 1 < float(k.get("seen") or 0):
            return None
        return {"startOffset": float(k["startOffset"]), "learnable": bool(k.get("learnable"))}

    def _load_json(self, name: str) -> dict:
        try:
            raw = json.loads((self.store.path.parent / name).read_text())
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load_pace(self) -> dict:
        try:
            raw = json.loads((self.store.path.parent / "pace.json").read_text())
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def pace_factor(self, pid: str) -> float:
        rows = self.__dict__.setdefault("pace", self._load_pace()).get(pid) or []
        if not rows:
            return 1.0
        vals = sorted(r["ratio"] for r in rows)
        return vals[len(vals) // 2]

    def start_up_seconds(self, pid: str) -> float | None:
        rows = self.__dict__.setdefault("pace", self._load_pace()).get(pid) or []
        return sorted(r["startUp"] for r in rows)[len(rows) // 2] if rows else None

    def offsets_measured(self, pid: str) -> None:
        """After a successful nozzle offset calibration: no head is unmeasured any more."""
        prefs = self.start_prefs.get(pid)
        if prefs and prefs.get("uncalibrated"):
            self.set_start_prefs(pid, {**prefs, "uncalibrated": []})

    # Relative humidity in the ACE above which a material should be dried before printing (PETG/TPU/PA/PC take up
    # water quickly – stringing, bubbles, brittle filament; PLA tolerates more).
    DRY_LIMIT = {"PETG": 40, "TPU": 35, "PA": 30, "PC": 35, "ASA": 45, "ABS": 45, "PLA": 55}

    def dry_warnings(self, pid: str, heads: set[int]) -> list[str]:
        rt = self.runtimes.get(pid)
        s = rt.status if rt else None
        units = [u for u in (getattr(getattr(s, "ace", None), "units", None) or []) if u.connected and u.humidity is not None]
        if not units or not heads:
            return []
        hum = max(u.humidity for u in units)
        out = []
        for h in sorted(heads):
            f = s.filaments[h] if h < len(s.filaments) else None
            t = (f.type or "").upper() if f and f.present else ""
            fam = next((k for k in ("PETG", "TPU", "PA", "PC", "ASA", "ABS", "PLA") if t.startswith(k)), None)
            if fam and hum > self.DRY_LIMIT[fam]:
                out.append(f"Kopf {h + 1} ({f.type}): {round(hum)} % Feuchte im ACE – über {self.DRY_LIMIT[fam]} % "
                           f"wird {fam} fadenziehend und spröde. Vorher trocknen: „Filament & Kalibrierung → Trocknen“ "
                           f"({'65 °C' if fam in ('PETG', 'PA', 'PC') else '55 °C' if fam == 'TPU' else '45 °C'}, 4 h).")
        return out[:2]

    def offset_warnings(self, pid: str, heads: set[int]) -> list[str]:
        """Two or more heads in one print and one of them has an unmeasured new nozzle → the colours shift."""
        bad = sorted(set(self.start_prefs.get(pid, {}).get("uncalibrated") or []) & heads)
        if len(heads) < 2 or not bad:
            return []
        return [f"Kopf {', '.join(str(h + 1) for h in bad)}: neue Düse, Versatz noch nicht gemessen – im Mehrfarb-Druck "
                "liegen die Farben versetzt. Vorher unter „Filament & Kalibrierung → Automatisch kalibrieren“ den "
                "Düsenversatz messen (Druckplatte dafür abnehmen)."]

    async def enforce_replenish(self, rt: Runtime) -> None:
        """"Nachladen nur bei gleicher Farbe" stays on: the printer's touchscreen dialog can switch "ignore colour"
        back on – set it again (at most every 2 minutes)."""
        s = rt.status
        if not self.start_prefs.get(rt.conn.id, {}).get("sameColor") or s is None or rt.command_lock.locked():
            return
        if getattr(s, "replenishIgnoresColor", None) is not True or not hasattr(rt.driver, "run_gcode"):
            return
        if time.monotonic() - self._replenish_set.get(rt.conn.id, -1e9) < 120:
            return
        self._replenish_set[rt.conn.id] = time.monotonic()
        try:
            await rt.driver.run_gcode(self.REPLENISH_GCODE.format(0), timeout=15)
            self.eventlog.add("info", "Nachladen nur bei gleicher Farbe – am Drucker wieder eingestellt", rt.conn.name, rt.conn.id)
        except PrinterError as e:
            log.warning("Nachladen %s: %s", rt.conn.name, e)

    # --- Geplante Aktionen (API.md 23) --------------------------------------------------------------------------------
    # A refusal with one of these codes passes (print running, printer busy, upload on its way, offline): try again at
    # the next poll. Any other refusal drops the plan with its reason.
    PLAN_WAIT = frozenset({"not_allowed_now", "printer_working", "upload_running", "command_running", "unreachable"})
    DRY_LEAD = 600                  # a new spool dries at the earliest 10 min later …
    DRY_HORIZON = 20 * 3600         # … and is done within 20 h
    DRY_LATE = 1800                 # a dry plan held up longer than this (print, offline) looks for the cheapest start again
    DRY_GIVE_UP = 24 * 3600         # box not reported for a day after the planned start: dropped
    PLAN_TRIES = 3                  # a planned command that failed this often is dropped …
    PLAN_RETRY = 300                # … before that it is tried again 5 min after the failure
    LOAD_KEEP = 24 * 3600           # a load after a print: dropped 24 h after the print ended …
    LOAD_UNSEEN = 48 * 3600         # … or 48 h after it was planned when no end was seen
    DRY_STALE = 36 * 3600            # an automatic dry plan older than this is dropped, not run days later
    EMPTY_SETTLE = 20.0             # new spool: the slot read empty on 2+ observable polls at least this far apart
    # Drying on demand (API.md 24.2): a box more humid than its most sensitive spool takes for this long …
    HUMID_HOLD = 3600               # (observed time only: polls at most HUMID_GAP apart, each above the limit) …
    HUMID_GAP = 600                 # a longer gap between two observable polls starts the hour again
    HUMID_REST = 24 * 3600          # … gets a dry plan, but not within 24 h after it dried (or a dry plan went undried)
    HUMID_DEFAULT = 55              # limit without a known material (as PLA)
    DRYER_WATTS = 120.0             # an ACE drying: what the solar surplus must cover to dry right away

    def clock(self) -> float:
        """Epoch seconds of self.now() – one clock for the night window, the plans and the prices (tests set hub.now)."""
        return self.now().timestamp()

    @staticmethod
    def _what(p: dict) -> str:
        if p["kind"] == "start":
            return f"Geplanter Druck „{file_name(p['path'])}“"
        return (f"Geplantes Trocknen (ACE {p['unit'] + 1})" if p["kind"] == "dry"
                else f"Geplantes Laden von Kopf {p['head'] + 1}")

    # --- energy: spot price minus expected solar (API.md 24.3) ------------------------------------------------------
    def power_json(self) -> dict | None:
        """PrinterState.power: the spot prices (power.summary) with what the owner pays ("nowTotal",
        "cheapest.avgTotal") and where that number is from ("nowSource", "cheapest.source"): "tibber" – Tibber's own
        price of the slot, of the block when every slot of it has one (API.md 26); else "spot" – estimated, spot ×
        (1 + VAT) + surcharge (API.md 25.1). Plus "solar": {"watts", "soc"} while EcoFlow delivers."""
        out = self.power.summary()
        exact = self.tibber.price_now()
        if out is not None or exact is not None:    # summary() is cached: never changed in place
            out = out or {"now": None, "cheapest": None}
            cheap = out["cheapest"]
            if cheap:
                avg = self.tibber.average(cheap["start"], BLOCK_MINUTES * 60)
                cheap = {**cheap, "avgTotal": self._total(cheap["avg"]) if avg is None else round(avg, 2),
                         "source": "spot" if avg is None else "tibber"}
            total = self._total(out["now"]) if exact is None else round(exact, 2)
            out = {**out, "nowTotal": total, "cheapest": cheap,
                   "nowSource": None if total is None else "spot" if exact is None else "tibber"}
        solar = self.solar.summary()
        if solar is None:
            return out
        return {**(out or {"now": None, "cheapest": None}), "solar": solar}

    def _total(self, spot: float | None) -> float | None:
        p = self.costs.end_price(spot)
        return None if p is None else round(p, 2)

    def price_fn(self, load_w: float, prices: dict[int, float] | None = None) -> Callable[[int], float | None]:
        """slot start → ct/kWh to plan `load_w` watts with: spot × max(0, 1 − expected solar / load_w). The battery is
        not free (counted at the spot price); without EcoFlow data this is the spot price. prices: another table
        instead of the spot prices (Tibber's totals, start_preview)."""
        solar, prices = self.solar.expected_fn(), self.power.prices if prices is None else prices

        def price(slot: int) -> float | None:
            p = prices.get(int(slot))
            if p is None:
                return None
            w = solar(slot)
            return p if w <= 0 or load_w <= 0 else p * max(0.0, 1.0 - w / load_w)
        return price

    def effective_price(self, slot: int, load_w: float) -> float | None:
        return self.price_fn(load_w)(slot)

    def cheapest(self, minutes: int, earliest: float, latest: float, load_w: float) -> tuple[int, float] | None:
        """power.cheapest_window on the effective prices for `load_w` watts."""
        return self.power.cheapest_window(minutes, earliest, latest, self.price_fn(load_w))

    def _dry_start(self, minutes: int, now: float) -> tuple[int, float | None, bool]:
        """(at, avg ct/kWh, solar) of an automatic dry plan: in 10 min when the solar surplus covers the dryer right
        now, else the cheapest window of the next 20 h (effective prices), without prices in 10 min."""
        surplus = self.solar.surplus_now()
        if surplus is not None and surplus >= self.DRYER_WATTS:
            return int(now + self.DRY_LEAD), None, True
        w = self.cheapest(minutes, now + self.DRY_LEAD, now + self.DRY_HORIZON, self.DRYER_WATTS)
        return (w[0], w[1], False) if w is not None else (int(now + self.DRY_LEAD), None, False)

    @staticmethod
    def _plan_busy(rt: Runtime) -> bool:
        return rt.command_lock.locked() or getattr(rt, "long_task", None) is not None

    def plans_json(self, rt: Runtime) -> list[dict]:
        """PrinterState.plans: [{id, kind, at, afterPrint, text}] (+ unit of a dry plan, head of a load)."""
        now, s = self.clock(), rt.status
        active = s is not None and s.state in ("printing", "paused")
        night = self.night.get(rt.conn.id)
        out = []
        for p in self.plans.of(rt.conn.id):
            running = bool(p.get("running"))
            if p["kind"] == "dry":
                text = dry_text(p, now) + (" – läuft" if running else
                                           " – startet nach dem Druck" if active and p["at"] <= now else "")
                out.append({"id": p["id"], "kind": "dry", "at": p["at"], "afterPrint": False, "unit": p["unit"], "text": text})
            elif p["kind"] == "start":
                text = start_text(p, now) + (" – startet gerade" if running else
                                             " – wartet, bis der Drucker frei ist" if p["at"] <= now else "")
                out.append({"id": p["id"], "kind": "start", "at": p["at"], "afterPrint": False, "path": p["path"],
                            "end": p["end"], "finishBy": p["finishBy"], "text": text})
            else:
                when = ("läuft" if running else "nach dem Druck" if active or (s is None and p.get("afterPrint"))
                        else f"nach der Nachtruhe ({night['to']})" if night and in_night(night, self.now()) else "gleich")
                out.append({"id": p["id"], "kind": "loadHead", "at": None, "afterPrint": bool(p.get("afterPrint")),
                            "head": p["head"], "text": f"{load_text(p)} – {when}"})
        return out

    async def run_plans(self, rt: Runtime) -> None:
        """After every status: notice new spools in the ACE (a dry plan, or a cooler drying when the box already dries)
        and start what is due. Never raises."""
        if rt.status is None:
            return
        pid = rt.conn.id
        try:
            for unit, slots in self._watch_spools(rt):
                await self._auto_dry(rt, unit, slots)
            for unit, limit in self._watch_humidity(rt):
                self._humid_dry(rt, unit, limit)
            for key in [k for k in self._too_hot if k[0] == pid]:
                if self._plan_busy(rt):
                    return
                await self._step_cool(rt, key[1])
            for p in list(self.plans.of(pid)):
                if self._plan_busy(rt):
                    return                  # never next to a running command; at most one start per poll
                if p.get("running"):
                    if p["id"] not in self._running:
                        # started, then cut off (MakerSlice restarted): whether it worked is unknown – not again by itself
                        self._plan_done(rt, p, f"{self._what(p)} entfällt: unterbrochen, Ergebnis unbekannt "
                                               "(MakerSlice wurde neu gestartet)")
                    continue
                step = {"dry": self._step_dry, "loadHead": self._step_load, "start": self._step_start}[p["kind"]]
                await step(rt, p)
        except Exception:  # noqa: BLE001 – a plan never breaks polling
            log.exception("Geplante Aktionen %s", rt.conn.name)

    def _plan_done(self, rt: Runtime, p: dict, text: str) -> None:
        """Dropped: out of the list and into the log."""
        self.plans.remove(rt.conn.id, p["id"])
        if p["kind"] == "dry":
            # any dry plan of the box (new spool or humidity) that went without drying, also by „Stopp“: no humidity
            # plan for this box for 24 h either (API.md 24.2)
            self._humid_rest(rt.conn.id, p["unit"])
        self.eventlog.add("info", text, rt.conn.name, rt.conn.id)
        rt.emit()

    def _plan_started(self, rt: Runtime, p: dict, text: str) -> None:
        """Its command runs: the plan stays (marked) until the command has ended – _plan_result."""
        p["running"] = self.clock()
        self._running.add(p["id"])
        self.plans.save()
        self.eventlog.add("info", text, rt.conn.name, rt.conn.id)
        rt.emit()

    def _plan_result(self, rt: Runtime, plan_id: str) -> Callable:
        """_run_long reports how the planned command ended: done → the plan goes; failed → tried again in 5 min, after
        the third failure dropped with the reason; stopped or cut off → left marked (Stopp drops it itself, after a
        restart run_plans drops it as unknown)."""
        pid = rt.conn.id

        def done(err: BaseException | None) -> None:
            self._running.discard(plan_id)
            p = self.plans.find(pid, plan_id)
            if p is None or isinstance(err, asyncio.CancelledError):
                return                      # cancelled meanwhile (planCancel, Stopp) or cut off
            p.pop("running", None)
            if err is None:
                self.plans.remove(pid, plan_id)
                rt.emit()
                return
            if p["kind"] == "start":
                # a print start that failed (or timed out – it may have started) is never repeated by itself
                self._plan_done(rt, p, f"{self._what(p)} entfällt: Start fehlgeschlagen ({err}) – kein zweiter Versuch "
                                       "ohne dich")
                return
            p["fails"] = int(p.get("fails") or 0) + 1
            if p["fails"] >= self.PLAN_TRIES:
                self._plan_done(rt, p, f"{self._what(p)} entfällt nach {p['fails']} Fehlversuchen: {err}")
                return
            p["retryAt"] = self.clock() + self.PLAN_RETRY
            self.plans.save()
            self.eventlog.add("warning", f"{self._what(p)}: Versuch {p['fails']} von {self.PLAN_TRIES} fehlgeschlagen "
                                         f"({err}) – nächster Versuch in {self.PLAN_RETRY // 60} min", rt.conn.name, pid)
            rt.emit()
        return done

    async def _launch(self, rt: Runtime, body: dict, done: Callable | None = None) -> tuple[str, str | None]:
        """A planned command through the checks of POST …/command (_plan → machine_ops, _guard_busy), then run like a
        long command: under the command lock but detached, so this poll never waits for the printer; `done(error)`
        when it has ended (None = it worked). ("started" | "wait" | "drop", reason)."""
        if rt.command_lock.locked():
            return "wait", None
        try:
            title, text, action = self._plan(rt, body)
            self._guard_busy(rt, body["command"])
        except ApiError as e:
            return ("wait" if e.code in self.PLAN_WAIT else "drop"), e.message
        timeout = machine_ops.LONG.get(body["command"], COMMAND_TIMEOUT)
        await rt.command_lock.acquire()     # free (checked above, nothing awaited since): returns at once
        rt.last_command = (body["command"], time.time())
        rt.busy = title
        task = asyncio.create_task(self._run_long(rt, title, text, action, timeout, done))
        if timeout > COMMAND_TIMEOUT:
            rt.long_task = task             # minutes (ACE load): the page offers "Stopp"
        self._long_tasks.add(task)
        task.add_done_callback(self._long_tasks.discard)
        rt.emit()
        return "started", None

    async def _step_dry(self, rt: Runtime, p: dict) -> None:
        now, s, pid = self.clock(), rt.status, rt.conn.id
        what = self._what(p)
        # the ACE's report counts only while Klipper is ready – else as if the box did not report (wait)
        ready = getattr(s, "klippyState", None) in (None, "ready")
        units = s.ace.units if ready and s.ace is not None else []
        unit = next((u for u in units if u.index == p["unit"] and u.connected), None)
        if unit is not None and unit.drying:
            # dried meanwhile (by hand, from the display) or already drying at its start: no second round
            self._plan_done(rt, p, f"{what} entfällt: die Box trocknet schon")
            return
        if p.get("auto") and now - (p.get("created") or now) > self.DRY_STALE:
            self._plan_done(rt, p, f"{what} entfällt: vor über 36 h geplant (Drucker war aus) – bei Bedarf von Hand trocknen")
            return
        if p["at"] > now or (p.get("retryAt") or 0) > now:
            return
        if unit is None:
            if now > p["at"] + self.DRY_GIVE_UP:
                self._plan_done(rt, p, f"{what} entfällt: die Box meldet sich seit 24 h nicht")
            return
        mats = box_materials(s, unit)
        if not mats:
            self._plan_done(rt, p, f"{what} entfällt: keine Spule mehr in der Box")
            return
        if self.print_upload_pending(pid):
            return                          # a print is about to start: dry once it runs (drying during prints is OK)
        surplus = self.solar.surplus_now()
        if now > p["at"] + self.DRY_LATE and not (surplus is not None and surplus >= self.DRYER_WATTS):
            # held up (a print, offline): the cheapest start from now on instead of whatever hour it is now – unless
            # the sun covers the dryer right now
            w = self.cheapest(p["minutes"], now, now + self.DRY_HORIZON, self.DRYER_WATTS)
            if w is not None and w[0] > now + 900:
                p["at"], p["avg"] = w
                p.pop("solar", None)
                self.plans.save()
                self.eventlog.add("info", f"{what} verschoben: {dry_text(p, now)}", rt.conn.name, pid)
                rt.emit()
                return
        # the box may hold other spools by now: never hotter than every one of them takes
        temp, minutes = dry_settings(mats, machine_ops.dry_max(unit))
        if temp < p["temp"]:
            minutes = max(p["minutes"], minutes)
        else:
            temp, minutes = p["temp"], p["minutes"]
        result, why = await self._launch(rt, {"command": "aceDry", "unit": p["unit"], "on": True,
                                              "temperature": temp, "minutes": minutes}, self._plan_result(rt, p["id"]))
        if result == "started":
            cheap = (" (Sonnenstrom)" if p.get("solar") else f" (günstigster Strom, Ø {ct_text(p['avg'])} ct/kWh)"
                     if p.get("avg") is not None else "")
            self._plan_started(rt, p, f"{what} startet: {temp} °C · {span_text(minutes)}{cheap}")
            self._note_drying(pid, p["unit"])
        elif result == "drop":
            self._plan_done(rt, p, f"{what} entfällt: {why}")

    # --- Stromgünstig starten (API.md 24.1) ---------------------------------------------------------------------------
    async def start_preview(self, rt: Runtime, path: str, finish_by=None) -> dict:
        """When a print of `path` would start and end with the option „Stromgünstig – fertig bis ca. …“ (startplan.py):
        {"available", "mode": "plan" | "now", "at", "end", "endNow", "latest", "finishBy", "finishByText", "savingCt",
        "costCt", "costNowCt", "priceSource", "text", "reason"}. available = prices and the slicer's time are known (else
        the dialog shows no option). priceSource: "tibber" – ranked and told with Tibber's own prices (API.md 26), "spot"
        – with the spot price, null without prices."""
        pid, now = rt.conn.id, self.clock()
        if finish_by is not None and startplan.parse_finish_by(finish_by, now) is None:
            raise invalid("Bitte eine Uhrzeit wie 07:30 angeben (höchstens 48 h voraus).", "finishBy")
        est = None
        if hasattr(rt.driver, "file_estimate"):
            with contextlib.suppress(PrinterError, asyncio.TimeoutError):
                est = await asyncio.wait_for(rt.driver.file_estimate(path), 15)
        out = {"available": False, "mode": "now", "at": None, "end": None, "endNow": None, "latest": None,
               "finishBy": None, "finishByText": None, "savingCt": 0.0, "costCt": None, "costNowCt": None,
               "startUp": None, "priceSource": None}
        if not isinstance(est, (int, float)) or isinstance(est, bool) or not est > 0:
            return {**out, "reason": "estimate", "text": "Druckzeit der Datei unbekannt – startet sofort"}
        work = float(est) * self.pace_factor(pid)
        start_up = float(self.start_up_seconds(pid) or startplan.DEFAULT_START_UP)
        night = self.night.get(pid)
        slow_all = self.quiet.get(pid) == "full" and not (night and night.get("auto"))
        nights = startplan.night_intervals(night, now, now + start_up + work * startplan.QUIET_FACTOR + 86400)
        end_now = startplan.finish_time(now, work, start_up, nights, startplan.QUIET_FACTOR, slow_all)
        fb = (startplan.parse_finish_by(finish_by, now) if finish_by is not None
              else startplan.default_finish_by(now, end_now))
        watts = self.costs.watts_for(pid, rt.conn.model)
        source = None
        if self.tibber.series(now, fb) is not None:
            # Tibber's own price for every 15-min slot up to finishBy (API.md 26): ranked by what the owner pays (minus
            # expected solar) and told as it is – VAT and fees are in it
            r = startplan.optimise(now, fb, work, start_up, watts, self.price_fn(watts, self.tibber.prices), night,
                                   slow_all)
            source = "tibber"
        elif self.power.prices:
            source = "spot"
            r = startplan.optimise(now, fb, work, start_up, watts, self.price_fn(watts), night, slow_all)
            # ranked by the spot price; told in real money: the spot part with VAT (the surcharge per kWh is the same
            # at any hour, API.md 25.1)
            f = self.costs.vat_factor()
            r = {**r, **{k: round(r[k] * f, 2) for k in ("savingCt", "costCt", "costNowCt") if r.get(k) is not None}}
        else:
            r = {**out, "end": end_now, "endNow": end_now, "finishBy": fb, "reason": "noPrices"}
        fbd = datetime.fromtimestamp(fb)

        def at(t: float) -> str:
            return clock_text(t, now)
        reason = r.get("reason")
        if r["mode"] == "plan":
            text = (f"Start {at(r['at'])} · fertig ca. {at(r['end'])} · spart ≈ "
                    f"{startplan.saving_text(r['savingCt'])}" + (" (Tibber)" if source == "tibber" else ""))
        elif reason == "late":
            text = f"Bis {at(fb)} nicht zu schaffen (fertig frühestens {at(end_now)}) – startet sofort"
        elif reason in ("prices", "noPrices"):
            text = f"Strompreise reichen nicht bis zum Druckende – startet sofort, fertig ca. {at(end_now)}"
        elif reason == "small":
            text = f"Später spart kaum etwas – startet sofort, fertig ca. {at(end_now)}"
        elif reason == "night":
            text = f"Kein erlaubter Start vor {at(fb)} (Nachtruhe) – startet sofort, fertig ca. {at(end_now)}"
        else:
            text = f"Jetzt ist es am günstigsten – startet sofort, fertig ca. {at(end_now)}"
        return {**out, **{k: r.get(k) for k in ("mode", "at", "end", "endNow", "latest", "savingCt", "costCt",
                                                  "costNowCt")},
                "available": source is not None, "finishBy": fb, "finishByText": f"{fbd.hour:02d}:{fbd.minute:02d}",
                "startUp": start_up, "priceSource": source, "reason": reason, "text": text}

    EXPECT_SLACK = 60               # plan_start: the recomputed start may differ this little from the one confirmed

    async def plan_start(self, rt: Runtime, body: dict) -> Runtime:
        """{"command": "plan", "kind": "start", "path", "finishBy", "expectAt", "headMap"?, "confirm": true} – the
        user's „Drucken“ with „Stromgünstig“ in the start dialog: a start plan at the cheapest time, or – no saving of
        5 ct, no prices, no estimate, finishBy not reachable – the normal start right now (startFile).
        expectAt is the start the dialog showed (null: „startet sofort“). A plan is made only for that start (± 60 s);
        anything else – another time, a plan where the dialog said „sofort“ or a plan without expectAt at all, „sofort“
        where it said „Einplanen“ – is 409 plan_changed with the new text, nothing planned, nothing started."""
        if body.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
        path = body.get("path")
        if not isinstance(path, str) or not path or len(path) > 255 or ".." in path.split("/") or path.startswith("/"):
            raise invalid("Ungültige Datei.", "path")
        expect = body.get("expectAt")
        if expect is not None and (not isinstance(expect, (int, float)) or isinstance(expect, bool)
                                   or not -1e12 < expect < 1e12):          # also a huge JSON integer: 400, not 500
            raise invalid("Ungültige Startzeit.", "expectAt")
        try:
            head_map = check_head_map(body.get("headMap"))
        except ValueError as e:
            raise invalid(str(e), "headMap") from None
        pid = rt.conn.id
        # one at a time per printer: two confirmations at once never make two start plans (the check below and
        # plans.add are separated by the preview's await)
        async with self._start_locks.setdefault(pid, asyncio.Lock()):
            if not rt.online or rt.status is None:
                raise ApiError(502, "unreachable", rt.error or f"{UNREACHABLE_PREFIX}noch keine Verbindung")
            s = rt.status
            if not rt.driver.capabilities(s)["files"]:
                raise ApiError(409, "unsupported", "Dieser Drucker startet keine gespeicherten Dateien über MakerSlice.")
            if s.is_active:
                raise ApiError(409, "not_allowed_now", WHILE_PRINTING)
            if any(p["kind"] == "start" for p in self.plans.of(pid)):
                raise ApiError(409, "not_allowed_now", "Es ist schon ein Druck eingeplant – erst den anderen abbrechen.")
            prev = await self.start_preview(rt, path, body.get("finishBy"))
            planned = prev["mode"] == "plan"
            same = (planned and abs(prev["at"] - expect) < self.EXPECT_SLACK) if expect is not None else not planned
            if not same:
                # the user confirmed something else (or nothing): ask again instead of starting or planning unseen
                lead = ("Die Strompreise haben sich geändert" if "expectAt" in body
                        else "Ohne bestätigte Startzeit wird nichts eingeplant")
                raise ApiError(409, "plan_changed", f"{lead}: {prev['text']}. Bitte noch einmal bestätigen.",
                               title="Neu berechnet")
            if not planned:
                self.eventlog.add("info", f"Stromgünstig: {prev['text']}", rt.conn.name, pid)
                start = {"command": "startFile", "path": path, "confirm": True}
                if head_map:
                    start["headMap"] = head_map
                return await self.command(pid, start)
            s = rt.status                       # as it is after the preview's await
            if s is None or s.is_active:
                raise ApiError(409, "not_allowed_now", WHILE_PRINTING)
            if any(p["kind"] == "start" for p in self.plans.of(pid)):
                raise ApiError(409, "not_allowed_now", "Es ist schon ein Druck eingeplant – erst den anderen abbrechen.")
            now = self.clock()
            p = self.plans.add(pid, {"kind": "start", "path": path, "headMap": head_map or None, "at": prev["at"],
                                     "end": prev["end"], "latest": prev["latest"], "finishBy": prev["finishBy"],
                                     "startUp": prev["startUp"], "saving": prev["savingCt"], "afterPrint": False,
                                     "created": now, "seen": {"state": s.state, "file": s.fileName}})
        self._start_armed.add(p["id"])
        self.eventlog.add("info", f"Geplant: {start_text(p, now)} (fertig bis {clock_text(p['finishBy'], now)} "
                                  "gewünscht)", rt.conn.name, pid)
        rt.emit()
        return rt

    async def _step_start(self, rt: Runtime, p: dict) -> None:
        """A start plan: at `at` the normal startFile path (all its checks), while the printer is not free it waits –
        never past `latest`, and never while it is night or its start-up (`startUp`, heating and bed probing) would
        reach into the night window. Dropped after a print in between (the plate), after a restart when `at` passed
        more than 15 min ago, and by „Stopp“ (_drop_after_stop)."""
        now, s, pid = self.clock(), rt.status, rt.conn.id
        what = self._what(p)
        if p["id"] not in self._start_armed:
            if now > p["at"] + startplan.LATE_AFTER_RESTART:
                self._plan_done(rt, p, f"{what} entfällt: MakerSlice lief um {clock_text(p['at'], now)} nicht – "
                                       "ohne dich startet ein Druck nur pünktlich")
                return
            self._start_armed.add(p["id"])
        seen = p.get("seen") if isinstance(p.get("seen"), dict) else {}
        if s.is_active:
            self._plan_done(rt, p, f"{what} entfällt: inzwischen läuft ein anderer Druck – die Platte ist nicht frei")
            return
        if s.state in ("complete", "cancelled", "error") and (s.state, s.fileName) != (seen.get("state"), seen.get("file")):
            why = {"cancelled": "ein Druck wurde inzwischen abgebrochen", "error": "ein Druck endete inzwischen mit "
                   "einem Fehler"}.get(s.state, "inzwischen lief ein anderer Druck")
            self._plan_done(rt, p, f"{what} entfällt: {why} – die Platte ist vielleicht nicht frei")
            return
        if now < p["at"]:
            return
        if now > p["latest"]:
            self._plan_done(rt, p, f"{what} entfällt: der Drucker war bis {clock_text(p['latest'], now)} nicht frei – "
                                   f"fertig bis {clock_text(p['finishBy'], now)} ist nicht mehr zu schaffen")
            return
        if getattr(s, "klippyState", None) not in (None, "ready"):
            return
        night = self.night.get(pid)
        if night:
            start_up = p.get("startUp")
            start_up = float(start_up) if isinstance(start_up, (int, float)) and not isinstance(start_up, bool) else 0.0
            if in_night(night, self.now()) or startplan.night_blocked(
                    now, start_up, startplan.night_intervals(night, now, now + start_up + 60)):
                return                          # start sequence and bed probing are loud – also when they end in it
        body = {"command": "startFile", "path": p["path"], "confirm": True}
        if p.get("headMap"):
            body["headMap"] = p["headMap"]
        result, why = await self._launch(rt, body, self._plan_result(rt, p["id"]))
        if result == "started":
            self._plan_started(rt, p, f"{what} startet jetzt (stromgünstig, fertig ca. {clock_text(p['end'], now)})")
        elif result == "drop":
            self._plan_done(rt, p, f"{what} entfällt: {why}")

    def print_ended(self, rt: Runtime, state: str) -> None:
        """Runtime._received saw a print end (active → `state`): the loads planned for after it remember how it ended,
        _step_load decides by that (API.md 23.2)."""
        plans = [p for p in self.plans.of(rt.conn.id) if p["kind"] == "loadHead" and p.get("afterPrint")]
        for p in plans:
            p["ended"] = {"state": state, "at": self.clock(), "file": getattr(rt.status, "fileName", None)}
        if plans:
            self.plans.save()

    async def _step_load(self, rt: Runtime, p: dict) -> None:
        s, pid, now = rt.status, rt.conn.id, self.clock()
        what = self._what(p)
        ended = p.get("ended") if isinstance(p.get("ended"), dict) else None
        if ended is None and now - (p.get("created") or now) > self.LOAD_UNSEEN:
            self._plan_done(rt, p, f"{what} entfällt: seit 48 h geplant, "
                                   + ("kein Druckende gesehen" if p.get("afterPrint") else "nicht ausführbar"))
            return
        if ended is not None and now - ended["at"] > self.LOAD_KEEP:
            self._plan_done(rt, p, f"{what} entfällt: 24 h nach dem Druckende nicht geladen")
            return
        if s.state in ("printing", "paused"):
            if not p.get("afterPrint") or ended is not None:
                p["afterPrint"] = True          # a print started in between: wait for its end like any other
                p.pop("ended", None)
                self.plans.save()
            return
        if p.get("afterPrint"):
            # only a print the hub saw finish as „Fertig“ – everything else may have left the head in any state
            end = ended["state"] if ended is not None else None
            reason = (None if end == "complete" else "Druckende nicht gesehen" if end is None
                      else "der Druck wurde abgebrochen" if end == "cancelled"
                      else "der Druck endete mit einem Fehler" if end == "error"
                      else f"der Druck endete nicht mit „Fertig“ (Status: {constants.JOB_STATES.get(end, end)})")
            if reason is None and (s.state != "complete" or (ended.get("file") and s.fileName != ended.get("file"))):
                # since that end the printer restarted or ran another print the hub did not see: unknown state
                reason = "seit dem Druckende lief ein anderer Druck oder der Drucker startete neu"
            if reason is not None:
                self._plan_done(rt, p, f"{what} entfällt: {reason}")
                return
        elif s.state == "unknown":
            return
        if (p.get("retryAt") or 0) > now or getattr(s, "klippyState", None) not in (None, "ready"):
            return
        night = self.night.get(pid)
        if night and in_night(night, self.now()):
            return                              # loading heats, purges and cuts – not in the quiet night
        result, why = await self._launch(rt, {"command": "loadHead", "head": p["head"]}, self._plan_result(rt, p["id"]))
        if result == "started":
            self._plan_started(rt, p, f"{what}: startet jetzt" + (" (Druck fertig)" if p.get("afterPrint") else ""))
        elif result == "drop":
            self._plan_done(rt, p, f"{what} entfällt: {why}")

    def _drop_after_stop(self, rt: Runtime) -> None:
        """„Stopp“ (emergency stop, firmware restart): no planned load, and no drying that is due, starts by itself
        afterwards. Dry plans for later stay."""
        now = self.clock()
        for p in list(self.plans.of(rt.conn.id)):
            if p["kind"] in ("loadHead", "start") or p["at"] <= now:
                self._plan_done(rt, p, f"{self._what(p)} entfällt: „Stopp“ wurde gedrückt")

    def forget_boxes(self, pid: str) -> None:
        """The ACE of this printer could not be looked at on a poll (offline, Klipper not ready, no ACE, a swap): its
        boxes start again with a first look that only records (API.md 23.3), the humidity hour starts again (24.2)."""
        self._ace_armed = {a for a in self._ace_armed if a[0] != pid}
        self._humid = {k: v for k, v in self._humid.items() if k[0] != pid}
        if self.plans.presence.pop(pid, None):
            self.plans.save()

    # --- drying on demand (API.md 24.2) -------------------------------------------------------------------------------
    def _note_drying(self, pid: str, index: int) -> None:
        """The box dries (seen, or started by a plan): remembered in plans.json, written at most every 10 min."""
        rec = self.plans.dried.setdefault(pid, {})
        now = self.clock()
        if now - rec.get(str(index), 0.0) >= 600:
            rec[str(index)] = now
            self.plans.save()

    def _humid_rest(self, pid: str, index: int) -> None:
        """A dry plan of this box went without drying (cancelled, dropped, „Stopp“ – new spool or humidity): no
        humidity plan for 24 h either, and the humidity hour counted so far starts again."""
        self.plans.dried.setdefault(pid, {})[str(index)] = self.clock()
        self._humid.pop((pid, index), None)
        self.plans.save()

    def humidity_limit(self, families: list[str | None]) -> int:
        """Humidity limit of a box: that of its most sensitive known material (DRY_LIMIT), else as PLA."""
        known = [self.DRY_LIMIT[f] for f in families if f in self.DRY_LIMIT]
        return min(known) if known else self.HUMID_DEFAULT

    def _watch_humidity(self, rt: Runtime) -> list[tuple]:
        """Boxes whose humidity stayed above their limit for at least 60 min of observed time → [(box, limit)]. Only
        the time between two consecutive observable polls that both read above the limit counts. Observable as for new
        spools (_watch_spools); a gap of more than 10 min, a value at or below the limit and a skipped poll (a command
        of the hub, a macro, a print) start the hour again. A box seen drying is remembered (24 h rest)."""
        s, pid = rt.status, rt.conn.id
        ace = getattr(s, "ace", None)
        if ace is None or ace.swapInProgress or getattr(s, "klippyState", None) != "ready" \
                or self._plan_busy(rt) or getattr(s, "klipperBusy", False) or getattr(s, "is_active", False):
            self._humid = {k: v for k, v in self._humid.items() if k[0] != pid}
            return []
        now, mono = self.clock(), self.mono()
        due = []
        for u in ace.units:
            key = (pid, u.index)
            if not u.connected or not u.slots:
                self._humid.pop(key, None)
                continue
            if u.drying:
                self._note_drying(pid, u.index)
                self._humid.pop(key, None)
                continue
            mats = box_materials(s, u)
            limit = self.humidity_limit(mats)
            if not mats or u.humidity is None or u.humidity <= limit:
                self._humid.pop(key, None)
                continue
            seen = 0.0
            last = self._humid.get(key)
            if last is not None:
                dt, dm = now - last[1], mono - last[2]
                # both clocks must agree it was a short step (a jump of the system clock counts for nothing)
                seen = last[0] + min(dt, dm) if 0 <= dt <= self.HUMID_GAP and 0 <= dm <= self.HUMID_GAP else 0.0
            self._humid[key] = (seen, now, mono)
            if seen >= self.HUMID_HOLD:
                due.append((u, limit))
        return due

    def _humid_dry(self, rt: Runtime, unit, limit: int) -> None:
        """One automatic dry plan for a box that stayed too humid: same temperature, duration and placement as for a
        new spool – not when the box dried (or a humidity plan went) in the last 24 h or a dry plan exists."""
        s, pid, now = rt.status, rt.conn.id, self.clock()
        if not (machine_ops.capabilities(rt.conn, s)["filament"] or {}).get("aceDry"):
            return
        last = self.plans.dried.get(pid, {}).get(str(unit.index))
        if last is not None and now - last < self.HUMID_REST:
            return
        if any(p["kind"] == "dry" and p["unit"] == unit.index for p in self.plans.of(pid)):
            return
        mats = box_materials(s, unit)
        temp, minutes = dry_settings(mats, machine_ops.dry_max(unit))
        at, avg, solar = self._dry_start(minutes, now)
        p = self.plans.add(pid, {"kind": "dry", "unit": unit.index, "temp": temp, "minutes": minutes, "at": at,
                                 "avg": avg, "afterPrint": False, "auto": True, "reason": "humid", "created": now,
                                 **({"solar": True} if solar else {})})
        names = sorted({f for f in mats if f}) or ["unbekannt"]
        self.eventlog.add("info", f"ACE {unit.index + 1}: Feuchte {round(unit.humidity)} % seit über 1 h über "
                                  f"{limit} % ({', '.join(names)}) – geplant: {dry_text(p, now)}", rt.conn.name, pid)
        rt.emit()

    def _watch_spools(self, rt: Runtime) -> list[tuple]:
        """A slot that read empty on at least two observable polls 20 s apart and then holds a spool = a new spool →
        [(box, [slot, …])] for _auto_dry (the user's standing wish, 16.12.2026 – the only heating MakerSlice starts by
        itself, so it must not fire on a blip).
        - Not observable (forgets the box: the next look only records): Klipper not ready, no ACE, a swap, a box not
          connected or without slots – and a failed poll (Runtime._failed). Also the first look after a start.
        - Skipped (nothing recorded, a real insertion is only noticed later): a command of the hub runs, or Klipper
          works through something (touchscreen macro, a print: idle_timeout "Printing") – slots may read empty then."""
        s, pid = rt.status, rt.conn.id
        ace = getattr(s, "ace", None)
        if ace is None or ace.swapInProgress or getattr(s, "klippyState", None) != "ready":
            self.forget_boxes(pid)
            return []
        if self._plan_busy(rt) or getattr(s, "klipperBusy", False):
            return []
        now = self.clock()
        seen = self.plans.presence.setdefault(pid, {})
        units = {str(u.index): u for u in ace.units}
        new, dirty = [], False
        for key in [k for k in seen if k not in units]:
            del seen[key]
            dirty = True
        self._ace_armed = {a for a in self._ace_armed if a[0] != pid or a[1] in units}
        for key, u in units.items():
            if not u.connected or not u.slots:
                self._ace_armed.discard((pid, key))
                dirty |= seen.pop(key, None) is not None
                continue
            first = (pid, key) not in self._ace_armed
            self._ace_armed.add((pid, key))
            box = {} if first else seen.get(key, {})        # a record from before counts for nothing
            fresh, slots = {}, []
            for sl in u.slots:
                k, old = str(sl.index), box.get(str(sl.index))
                if sl.present:
                    if old is not None and old["state"] == "settled":
                        slots.append(sl.index)
                    fresh[k] = {"state": "present"}
                elif old is None or old["state"] == "present":
                    fresh[k] = {"state": "empty", "since": now, "mono": self.mono()}
                elif old["state"] == "empty" and now - old["since"] >= self.EMPTY_SETTLE \
                        and self.mono() - old.get("mono", self.mono()) >= self.EMPTY_SETTLE:
                    fresh[k] = {"state": "settled", "since": old["since"], "mono": old.get("mono")}
                else:
                    fresh[k] = old
            if fresh != seen.get(key):
                seen[key] = fresh
                dirty = True
            if slots:
                new.append((u, slots))
        if dirty:
            self.plans.save()
        return new

    async def _auto_dry(self, rt: Runtime, unit, slots: list[int]) -> None:
        """One dry plan for a box with a new spool, at the cheapest window of the next 20 h (API.md 23.3). A box that
        already dries hotter than the spools in it take is cooled down instead (_step_cool)."""
        s, pid = rt.status, rt.conn.id
        if not (machine_ops.capabilities(rt.conn, s)["filament"] or {}).get("aceDry"):
            return
        names = [sl.material for sl in unit.slots if sl.index in slots and sl.material]
        where = f"ACE {unit.index + 1}, Fach {', '.join(str(i + 1) for i in slots)}" + (f" ({', '.join(names)})" if names else "")
        temp, minutes = dry_settings(box_materials(s, unit), machine_ops.dry_max(unit))
        if unit.drying:
            if unit.dryingTarget is not None and unit.dryingTarget > temp:
                self.eventlog.add("warning", f"Neue Spule in {where} – die Box trocknet mit {unit.dryingTarget:g} °C, "
                                             f"die Spulen darin vertragen {temp} °C: Trocknen wird gesenkt",
                                  rt.conn.name, pid)
                self._too_hot[(pid, unit.index)] = {"fails": 0, "retryAt": 0.0}
            else:
                self.eventlog.add("info", f"Neue Spule in {where} – die Box trocknet schon", rt.conn.name, pid)
            return
        if any(p["kind"] == "dry" and p["unit"] == unit.index for p in self.plans.of(pid)):
            return                              # one plan per box – it looks at all spools again when it starts
        now = self.clock()
        at, avg, solar = self._dry_start(minutes, now)
        p = self.plans.add(pid, {"kind": "dry", "unit": unit.index, "temp": temp, "minutes": minutes, "at": at,
                                 "avg": avg, "afterPrint": False, "auto": True, "created": now,
                                 **({"solar": True} if solar else {})})
        self.eventlog.add("info", f"Neue Spule in {where} – geplant: {dry_text(p, now)}", rt.conn.name, pid)
        rt.emit()

    async def _step_cool(self, rt: Runtime, index: int) -> None:
        """A new spool went into a box that dries hotter than it takes: the rest of that drying at the safe temperature
        (ACE_DRY through _launch, at least 30 min). Lowering heat needs no wish; it waits like a plan and gives up after
        3 failures."""
        s, pid, key = rt.status, rt.conn.id, (rt.conn.id, index)
        mark = self._too_hot[key]
        if getattr(s, "klippyState", None) not in (None, "ready") or mark["retryAt"] > self.clock():
            return
        unit = next((u for u in (s.ace.units if s.ace is not None else []) if u.index == index and u.connected), None)
        if unit is None or not unit.drying:
            self._too_hot.pop(key, None)        # stopped meanwhile: nothing to lower
            return
        temp, _ = dry_settings(box_materials(s, unit), machine_ops.dry_max(unit))
        if unit.dryingTarget is None or unit.dryingTarget <= temp:
            self._too_hot.pop(key, None)
            return
        minutes = max(30, min(MAX_MINUTES, round(unit.dryingRemainingMinutes or 0)))
        box = f"ACE {index + 1}"

        def done(err: BaseException | None) -> None:
            if err is None or isinstance(err, asyncio.CancelledError):
                self._too_hot.pop(key, None)
                return
            mark["fails"] += 1
            mark["retryAt"] = self.clock() + self.PLAN_RETRY
            if mark["fails"] >= self.PLAN_TRIES:
                self._too_hot.pop(key, None)
                self.eventlog.add("warning", f"{box}: Trocknen ließ sich nicht senken ({err}) – bitte am Drucker "
                                             f"auf {temp} °C stellen", rt.conn.name, pid)
        result, why = await self._launch(rt, {"command": "aceDry", "unit": index, "on": True, "temperature": temp,
                                              "minutes": minutes}, done)
        if result == "started":
            self.eventlog.add("warning", f"{box}: Trocknen auf {temp} °C gesenkt, noch {span_text(minutes)} "
                                         "(neue Spule)", rt.conn.name, pid)
        elif result == "drop":
            self._too_hot.pop(key, None)
            self.eventlog.add("warning", f"{box}: Trocknen ließ sich nicht senken: {why}", rt.conn.name, pid)

    QUIET_HOOD = 0.3

    async def _quiet_hood(self, rt: Runtime, cooling_only: bool = False) -> None:
        """Snapmaker U1 top cover: lower the base speed of its fan to 30 % – the start G-code sets 60 %. In the cooling
        mode (PLA/PETG) the cover keeps its own temperature control: it still speeds up above the target and alarms
        at the critical temperature, so the chamber cannot overheat. Only the base speed is checked, never the speed
        the cover raised itself."""
        p = getattr(rt.status, "purifier", None)
        if p is None or not hasattr(rt.driver, "run_gcode"):
            return
        q = self.QUIET_HOOD
        if p.modeId == 1 and p.exhaustBase > q + 0.05:
            gcode = (f"SET_PURIFIER_MODE MODE=1 DESIRE_TEMP={p.desiredTemp or 45:g} ALARM_TEMP={p.criticalTemp or 51:g} "
                     f"FAN_SPEED={q} DYNAMIC_FAN_CONTROL=1")
        elif p.modeId in (2, 3) and p.innerBase > q + 0.05 and not cooling_only:
            gcode = f"SET_PURIFIER_MODE MODE={p.modeId} DESIRE_TEMP={p.desiredTemp:g} FAN_SPEED={q}"
        else:
            return
        self._quiet_applied[rt.conn.id] = time.monotonic()
        await rt.driver.run_gcode(gcode, timeout=30)
        self.eventlog.add("info", f"Haubenlüfter auf leiser Grundstufe ({int(q * 100)} %) – dreht hoch, wenn die Kammer zu warm wird",
                          rt.conn.name, rt.conn.id)

    # --- commands (API.md 5) ---------------------------------------------------------------------------------------
    async def command(self, pid: str, body: dict) -> Runtime:
        rt = self.runtime(pid)
        if not isinstance(body, dict) or not isinstance(body.get("command"), str):
            raise invalid("Ungültige Anfrage.", "command")
        if body["command"] == "stop":
            return await self.stop(rt, body)
        if body["command"] == "plan" and body.get("kind") == "start":
            return await self.plan_start(rt, body)      # API.md 24.1: a plan, or the normal start right now
        if body["command"] in ("plan", "planCancel"):
            # bookkeeping only, nothing goes to the printer here: no command lock (a queued load waits for it itself)
            title, text, action = self._plan(rt, body)
            await action(rt.driver)
            self.eventlog.add("info", text, rt.conn.name, rt.conn.id)
            if body["command"] == "plan":
                await rt.poll()             # an idle printer outside the night window starts a queued load right away
            else:
                rt.emit()                   # planCancel works offline too: no poll that waits for the printer
            return rt
        if rt.command_lock.locked():
            raise ApiError(409, "command_running", f"Gerade läuft „{rt.busy}“. Zum Abbrechen „Stopp“ antippen."
                           if rt.long_task is not None and rt.busy else "Es läuft schon ein Befehl für diesen Drucker.")
        title, text, action = self._plan(rt, body)
        self._guard_busy(rt, body["command"])
        timeout = machine_ops.LONG.get(body["command"], COMMAND_TIMEOUT)
        rt.last_command = (body["command"], time.time())
        if timeout > COMMAND_TIMEOUT:
            # Minutes to hours (ACE loads, calibration): run detached, the page follows rt.busy over SSE. Started
            # under the lock right away so a second request is refused.
            await rt.command_lock.acquire()
            rt.busy = title
            rt.emit()
            task = asyncio.create_task(self._run_long(rt, title, text, action, timeout))
            rt.long_task = task
            self._long_tasks.add(task)
            task.add_done_callback(self._long_tasks.discard)
            return rt
        async with rt.command_lock:
            rt.busy = title
            rt.emit()
            try:
                await asyncio.wait_for(action(rt.driver), timeout)
            except (PrinterError, asyncio.TimeoutError) as e:
                err = e if isinstance(e, PrinterError) else PrinterTimeout()
                if isinstance(err, PrinterTimeout) and body["command"] in self.MOVING | {"heatersOff"}:
                    # Klipper queues a command behind a running one and still runs it later (review 06.12.)
                    err = PrinterTimeout("Der Drucker hat nicht rechtzeitig geantwortet. Er führt den Befehl eventuell "
                                         "trotzdem noch aus – erst nachsehen, dann erneut senden.")
                self.eventlog.add("error", f"{text} fehlgeschlagen: {err}", rt.conn.name, rt.conn.id)
                raise err.api(f"{title} fehlgeschlagen") from None
            finally:
                rt.busy = None
            self.eventlog.add("info", text, rt.conn.name, rt.conn.id)
        await rt.poll()
        return rt

    async def _run_long(self, rt: Runtime, title: str, text: str, action: Callable, timeout: float,
                        done: Callable[[BaseException | None], None] | None = None) -> None:
        """A long or planned command, detached under the command lock. `done(error)` (planned commands): None when it
        worked, the error when it failed, CancelledError when it was stopped – before the poll that follows."""
        err: BaseException | None = None
        try:
            await asyncio.wait_for(action(rt.driver), timeout)
            self.eventlog.add("info", text, rt.conn.name, rt.conn.id)
        except (PrinterError, asyncio.TimeoutError) as e:
            err = e if isinstance(e, PrinterError) else PrinterTimeout()
            self.eventlog.add("error", f"{title} fehlgeschlagen: {err}", rt.conn.name, rt.conn.id)
        except asyncio.CancelledError as e:
            err = e
            raise
        except Exception as e:  # noqa: BLE001 – never lose the lock
            err = e
            log.exception("Befehl %s", title)
            self.eventlog.add("error", f"{title} fehlgeschlagen: {e}", rt.conn.name, rt.conn.id)
        finally:
            rt.busy = None
            rt.long_task = None
            rt.command_lock.release()
            if done is not None:
                try:
                    done(err)
                except Exception:  # noqa: BLE001 – the lock is free already, the poll below still runs
                    log.exception("Befehl %s: Ergebnis", title)
            rt.emit()
            with contextlib.suppress(Exception):
                await rt.poll()

    # Commands that heat, move or start a print: they must not queue behind something already running on the printer.
    MOVING = frozenset({"preheat", "setTemperature", "startFile", "extrude", "loadHead", "unloadHead", "calibrate",
                        "chamber", "aceDry"})

    def _guard_busy(self, rt: Runtime, cmd: str) -> None:
        if cmd not in self.MOVING:
            return
        s = rt.status
        if s is not None and s.klipperBusy and not s.is_active and s.state not in ("printing", "paused"):
            raise ApiError(409, "printer_working", "Der Drucker führt gerade einen anderen Befehl aus (zum Beispiel "
                                                   "vom Display). Bitte warten, bis er fertig ist.")
        if cmd in ("startFile", "calibrate", "loadHead", "unloadHead", "extrude") and self.print_upload_pending(rt.conn.id):
            raise ApiError(409, "upload_running", "Gerade wird eine Datei zum Drucken an diesen Drucker gesendet. "
                                                  "Bitte warten, bis der Druck gestartet ist.")

    def print_upload_pending(self, pid: str) -> bool:
        """Set by app.py: an upload that will start a print is on its way to this printer (uploads.py)."""
        return False

    async def stop(self, rt: Runtime, body: dict) -> Runtime:
        """"Stopp" while a long command (ACE load, calibration) or a macro outside a print runs: the hub stops sending
        its steps, Klipper gets an emergency stop (motors and heaters off at once, also inside a macro) and a firmware
        restart so the printer is usable again. Not for prints – those have "Abbrechen"."""
        if body.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
        s = rt.status
        if s is not None and (s.is_active or s.state in ("printing", "paused")):
            raise ApiError(409, "printing", "Ein laufender Druck wird mit „Abbrechen“ beendet.")
        task, title = rt.long_task, rt.busy
        if task is None and not (s is not None and s.klipperBusy):
            raise ApiError(409, "nothing_running", "Gerade läuft nichts, das gestoppt werden müsste.")
        # before the task ends: its result must not count as a failure that is tried again (API.md 23.2)
        self._drop_after_stop(rt)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(task), 5)
        what = title or "Befehl am Drucker"
        if hasattr(rt.driver, "emergency_stop"):
            try:
                await rt.driver.emergency_stop()
                await asyncio.sleep(1.0)
                await rt.driver.firmware_restart()
            except PrinterError as e:
                self.eventlog.add("error", f"Stopp „{what}“: Not-Aus fehlgeschlagen: {e}", rt.conn.name, rt.conn.id)
                raise e.api("Stopp fehlgeschlagen") from None
            self.eventlog.add("warning", f"Gestoppt: {what} – Not-Aus (Motoren und Heizungen aus), Drucker-Software "
                                         "startet neu", rt.conn.name, rt.conn.id)
        else:
            self.eventlog.add("warning", f"Gestoppt: {what} – MakerSlice sendet keine weiteren Schritte",
                              rt.conn.name, rt.conn.id)
        rt.emit()
        rt.wake.set()
        return rt

    def _plan_filament(self, rt: Runtime, body: dict) -> tuple[str, str, Callable]:
        """What is loaded in a head: a brand filament (catalog id) or a material without brand, its colour, and
        optionally a new roll. On the U1 it is written to the printer too, so the touchscreen shows the same."""
        from .cloud import orcajob
        s = rt.status
        head, fid, material, color = body.get("head"), body.get("id"), body.get("material"), body.get("color")
        if not isinstance(head, int) or isinstance(head, bool) or not 0 <= head <= 3:
            raise invalid("Ungültiger Kopf.", "head")
        model = rt.conn.model
        e = None
        if fid is not None:
            e = CATALOG.get(fid, model) if isinstance(fid, str) else None
            if e is None:
                raise invalid("Dieses Filament gibt es für diesen Drucker nicht.", "id")
        elif material not in orcajob.MATERIALS:
            raise invalid("Bitte ein Material wählen.", "material")
        if not isinstance(color, str) or not orcajob.COLOR_RE.match(color):
            raise invalid("Ungültige Farbe.", "color")
        grams, size = body.get("grams"), body.get("size")
        if grams is not None and (not isinstance(grams, (int, float)) or isinstance(grams, bool) or not 0 <= grams <= MAX_GRAMS):
            raise invalid(f"Bitte 0 bis {MAX_GRAMS} g.", "grams")
        if size is not None and (not isinstance(size, (int, float)) or isinstance(size, bool) or not 0 < size <= MAX_GRAMS):
            raise invalid("Ungültige Rollengröße.", "size")
        entry = self.loaded.entry_for(model, e, material=material, color=color.upper(), source="web")
        name = f"{entry['vendor']} {entry['product']}" if entry["vendor"] != "Generic" else entry["product"]
        writes = model == "snapmakerU1" and hasattr(rt.driver, "run_gcode")
        if writes and s is not None and (s.is_active or s.state in ("printing", "paused")):
            raise ApiError(409, "not_allowed_now", "Während eines Drucks bleibt das Filament am Drucker, wie es ist.")

        async def put(d: Driver) -> None:
            if writes:
                try:
                    await d.run_gcode(u1_filament_gcode(head, entry), timeout=15)
                except PrinterError as err:
                    if "official filament" in str(err):
                        raise ApiError(409, "rfid_spool", "Diese Spule hat einen RFID-Chip – Hersteller, Sorte und Farbe "
                                                          "übernimmt der Drucker selbst von der Spule.") from None
                    raise
            rep = report_of(rt.status, head) if rt.status is not None else None
            seen = expected_report(entry, rep["present"] if rep else True) if writes else rep
            self.loaded.choose(rt.conn.id, head, entry, seen)
            if grams is not None:
                self.spools.set(rt.conn.id, head, grams, size)
        roll = f", neue Rolle {grams:.0f} g" if grams is not None else ""
        return "Filament", f"Kopf {head + 1}: {name} {color.upper()}{roll}", put

    def _plan(self, rt: Runtime, body: dict) -> tuple[str, str, Callable]:
        """Checks a command against API.md 5; returns (busy/title, log text, action)."""
        cmd = body["command"]
        known = {"pause", "resume", "cancel", "stop", "filament", "setTemperature", "heatersOff", "preheat", "light", "speedMode",
                 "speedPercent", "startFile", "quiet", "quietNight", "startPrefs", "excludeObject", "spool", "maintenance", "defectDetection",
                 "plan", "planCancel", *machine_ops.COMMANDS}
        if cmd not in known:
            raise invalid("Unbekannter Befehl.", "command")
        if cmd in ("cancel", "heatersOff", "startFile", "excludeObject") and body.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
        if cmd == "defectDetection":
            # U1 camera AI: spaghetti during the print, plate not empty before it, residue (DEFECT_DETECTION_CONFIG)
            kind, enable, sens = body.get("kind"), body.get("enable"), body.get("sensitivity")
            if rt.conn.model != "snapmakerU1" or not hasattr(rt.driver, "run_gcode"):
                raise ApiError(409, "unsupported", "Die Kamera-KI gibt es nur beim Snapmaker U1.")
            if kind not in ("main", "noodle", "clean_bed", "residue") or (enable is not None and not isinstance(enable, bool)) \
                    or (sens is not None and sens not in ("high", "low")) or (enable is None and sens is None):
                raise invalid("Ungültige Einstellung.", "kind")
            parts = []
            if enable is not None:
                parts.append(f"{kind.upper()}_ENABLE={int(enable)}")
            if sens is not None and kind != "main":
                parts.append(f"{kind.upper()}_SENSITIVITY={sens}")
            names = {"main": "Kamera-KI", "noodle": "Spaghetti erkennen", "clean_bed": "Platte leer prüfen", "residue": "Reste erkennen"}
            text = f"{names[kind]}: " + ", ".join(x for x in (("an" if enable else "aus") if enable is not None else None,
                                                              f"Empfindlichkeit {'hoch' if sens == 'high' else 'niedrig'}" if sens else None) if x)
            return "Kamera-KI", text, lambda d: d.run_gcode("DEFECT_DETECTION_CONFIG " + " ".join(parts), timeout=15)
        if cmd == "maintenance":
            # "Erledigt": nozzle of a head swapped/checked, plate cleaned, Z screws greased – the counter starts again
            what, head = body.get("what"), body.get("head")
            if what not in ("nozzle", "clean", "lube") or (what == "nozzle" and (
                    not isinstance(head, int) or isinstance(head, bool) or not 0 <= head <= 3)):
                raise invalid("Ungültige Wartung.", "what")
            text = {"nozzle": f"Düse Kopf {(head or 0) + 1} geprüft/getauscht", "clean": "Druckplatte gereinigt",
                    "lube": "Z-Spindeln geschmiert"}[what]

            async def mark(d: Driver) -> None:
                self.maintenance.done(rt.conn.id, what, head)
            return "Wartung", text, mark
        if cmd == "planCancel":
            # API.md 23.2: a planned action goes (works offline too)
            p = self.plans.find(rt.conn.id, body.get("id")) if isinstance(body.get("id"), str) else None
            if p is None:
                raise not_found("Diese Aktion ist nicht (mehr) geplant.")
            if p["id"] in self._running:
                raise ApiError(409, "command_running", "Diese Aktion läuft schon. Zum Abbrechen „Stopp“ antippen.")
            what = next((x["text"] for x in self.plans_json(rt) if x["id"] == p["id"]), "")

            async def unplan(d: Driver) -> None:
                self.plans.remove(rt.conn.id, p["id"])
                if p["kind"] == "dry":
                    # the user said no to drying this box (new spool or humidity): no humidity plan for 24 h, and the
                    # hour it may have been too humid already starts again (API.md 24.2)
                    self._humid_rest(rt.conn.id, p["unit"])
            return "Geplante Aktion", f"Geplante Aktion abgebrochen: {what}", unplan
        if cmd == "filament":
            return self._plan_filament(rt, body)
        if cmd == "spool":
            # What is on the spool of a head (new roll, or an estimate); null = not counted. Works offline too.
            head, grams, size = body.get("head"), body.get("grams"), body.get("size")
            if not isinstance(head, int) or isinstance(head, bool) or not 0 <= head <= 3:
                raise invalid("Ungültiger Kopf.", "head")
            if "price" in body and "grams" not in body:
                # only the price of the roll (euro per kg), for the cost of each print
                price = body["price"]
                if price is not None and (not isinstance(price, (int, float)) or isinstance(price, bool) or not 0 < price <= 500):
                    raise invalid("Bitte 0,01 bis 500 € pro kg.", "price")

                async def put_price(d: Driver) -> None:
                    self.spools.set_price(rt.conn.id, head, price)
                return "Rolle", (f"Preis Kopf {head + 1}: {price:.2f} €/kg" if price is not None
                                 else f"Preis Kopf {head + 1}: Richtwert"), put_price
            if grams is not None and (not isinstance(grams, (int, float)) or isinstance(grams, bool) or not 0 <= grams <= MAX_GRAMS):
                raise invalid(f"Bitte 0 bis {MAX_GRAMS} g.", "grams")
            if size is not None and (not isinstance(size, (int, float)) or isinstance(size, bool) or not 0 < size <= MAX_GRAMS):
                raise invalid("Ungültige Rollengröße.", "size")

            async def put(d: Driver) -> None:
                self.spools.set(rt.conn.id, head, grams, size)
            return "Rolle", (f"Rolle Kopf {head + 1}: {grams:.0f} g" if grams is not None
                             else f"Rolle Kopf {head + 1}: Füllstand nicht mehr mitzählen"), put
        if not rt.online or rt.status is None:
            raise ApiError(502, "unreachable", rt.error or f"{UNREACHABLE_PREFIX}noch keine Verbindung")
        s = rt.status
        caps = rt.driver.capabilities(s)
        if cmd in machine_ops.COMMANDS:
            return machine_ops.plan(rt, body)
        if cmd == "plan":
            # API.md 23.2: load a head from the ACE once the running print has finished – idle: right away, but never
            # in the quiet night window. The load itself goes through machine_ops when it starts (run_plans).
            if body.get("kind") != "loadHead":
                raise invalid("Unbekannte Aktion.", "kind")
            head = body.get("head")
            if not isinstance(head, int) or isinstance(head, bool) or not 0 <= head <= 3:
                raise invalid("Ungültiger Druckkopf.", "head")
            fcaps = machine_ops.capabilities(rt.conn, s)["filament"]
            if not fcaps or not fcaps.get("aceLoad"):
                raise ApiError(409, "unsupported", "Der ACE ist an diesem Drucker nicht über multiACE eingerichtet.")
            active = s.state in ("printing", "paused")
            night = self.night.get(rt.conn.id)
            when = ("nach dem Druck" if active else f"nach der Nachtruhe ({night['to']})"
                    if night and in_night(night, self.now()) else "jetzt")
            known_plan = any(p["kind"] == "loadHead" and p["head"] == head for p in self.plans.of(rt.conn.id))

            async def queue(d: Driver) -> None:
                if not known_plan:                  # the same load twice is one plan
                    self.plans.add(rt.conn.id, {"kind": "loadHead", "head": head, "at": None, "afterPrint": active,
                                                "created": self.clock()})
            return "Vormerken", f"Geplant: {load_text({'head': head})} – {when}", queue
        if cmd == "excludeObject":
            # One object of the running print stops, the others go on (Klipper EXCLUDE_OBJECT). Only names the printer
            # itself reported for this print, nothing that is already excluded.
            name = body.get("name")
            names = {o["name"] for o in s.objects}
            if s.state not in ("printing", "paused"):
                raise ApiError(409, "not_allowed_now", "Es läuft gerade kein Druck.")
            if not isinstance(name, str) or name not in names or any(ch.isspace() or ch in ";=" for ch in name):
                raise invalid("Dieses Objekt gibt es im laufenden Druck nicht.", "name")
            if name in s.excludedObjects:
                raise ApiError(409, "not_allowed_now", "Dieses Objekt wird schon nicht mehr gedruckt.")
            if len(names - set(s.excludedObjects)) <= 1:
                raise ApiError(409, "not_allowed_now", "Das ist das letzte Objekt – dafür den ganzen Druck abbrechen.")
            if not hasattr(rt.driver, "run_gcode"):
                raise ApiError(409, "unsupported", "Dieser Drucker kann einzelne Objekte nicht abbrechen.")
            return "Objekt abbrechen", f"Objekt nicht weiter gedruckt: {name}", lambda d: d.run_gcode(f"EXCLUDE_OBJECT NAME={name}", timeout=30)
        if cmd == "startPrefs":
            if rt.conn.model != "snapmakerU1":
                raise ApiError(409, "unsupported", "Startoptionen gibt es nur für den Snapmaker U1.")
            prefs = body.get("prefs")
            if not isinstance(prefs, dict) or any(
                    (k not in self.START_PREFS or not isinstance(v, bool)) and not (
                        k in ("hardened", "uncalibrated") and isinstance(v, list) and all(isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 3 for h in v))
                    for k, v in prefs.items()):
                raise invalid("Ungültiger Wert.", "prefs")
            merged = {**self.START_PREFS, **self.start_prefs.get(rt.conn.id, {}), **prefs}
            if "hardened" in prefs:
                # a head newly marked as hardened got a new nozzle: its offset is unmeasured until calibrated
                new = set(prefs["hardened"]) - set(self.start_prefs.get(rt.conn.id, {}).get("hardened", []))
                merged["uncalibrated"] = sorted(set(merged.get("uncalibrated") or []) | new)
            names = {"flow": "Fluss kalibrieren", "shaper": "Schwingungsausgleich messen", "timelapse": "Zeitraffer",
                     "sameColor": "Nachladen nur bei gleicher Farbe"}
            on = [names[k] for k, v in merged.items() if k in names and v]
            if merged.get("hardened"):
                on.append("gehärtete Düse an Kopf " + ", ".join(str(h + 1) for h in merged["hardened"]))
            if merged.get("uncalibrated"):
                on.append("Versatz ungemessen an Kopf " + ", ".join(str(h + 1) for h in merged["uncalibrated"]))

            async def save(d: Driver) -> None:
                if "sameColor" in prefs and hasattr(d, "run_gcode"):
                    # the printer's own setting, right away (allowed while printing) – not only at the next start
                    await d.run_gcode(self.REPLENISH_GCODE.format(0 if prefs["sameColor"] else 1), timeout=15)
                self.set_start_prefs(rt.conn.id, merged)
            return "Startoptionen", "Vor jedem Druck: " + (", ".join(on) if on else "nur Bett vermessen"), save
        if cmd == "quiet":
            mode = body.get("mode")
            if mode is None and isinstance(body.get("on"), bool):      # older pages
                mode = "full" if body["on"] else "off"
            if mode not in ("off", "hood", "full"):
                raise invalid("Ungültiger Wert.", "mode")
            if mode == "full" and caps["speed"] == "none":
                raise ApiError(409, "unsupported", "Dieser Drucker lässt sich nicht langsamer stellen.")
            new = None if mode == "off" else mode
            prev = self.quiet.get(rt.conn.id)

            async def quiet(d: Driver) -> None:
                self.set_quiet(rt.conn.id, new)
                self._quiet_applied.pop(rt.conn.id, None)
                self._speed_back.pop(rt.conn.id, None)
                night = self.night.get(rt.conn.id)
                if night and night.get("auto"):          # chosen by hand: the morning does not switch it back
                    night["auto"] = False
                    night.pop("before", None)
                    self._save_night()
                if self.uses_limit(rt):
                    pass                                 # the next poll sets or lifts the tempo limit (enforce_quiet)
                elif s.state == "printing" or s.state == "paused":
                    if new == "full" or prev == "full":
                        if self.in_fixed(rt.status):
                            # a protected section restores its tempo from before at its end – the poll loop sets
                            # half speed (quiet on) or 100 % (quiet off) right after it
                            if new != "full":
                                self._speed_back[rt.conn.id] = {"speed": True, "hood": False}
                        elif caps["speed"] == "percent":
                            await d.set_speed_percent(self.QUIET_PERCENT if new == "full" else 100)
                        elif caps["speed"] == "modes":
                            await d.set_speed_mode(1 if new == "full" else 2)
                    if new is None and prev and not self.HOOD_ALWAYS_QUIET:
                        await self._hood_normal(s, d)
            text = {"off": "Leise-Modus aus", "hood": "Leise-Modus: nur Haube leise, normales Tempo",
                    "full": (f"Leise-Modus: Tempolimit {self.QUIET_LIMIT} mm/s, Haube leise" if self.uses_limit(rt)
                             else "Leise-Modus: Haube leise und halbes Tempo")}[mode]
            return "Leise-Modus", text, quiet
        if cmd == "quietNight":
            a, b = body.get("from"), body.get("to")
            if a is None:
                cfg = None
            elif hhmm(a) is None or hhmm(b) is None or hhmm(a) == hhmm(b):
                raise invalid("Bitte Uhrzeiten wie 23:00 angeben.", "from")
            elif caps["speed"] == "none":
                raise ApiError(409, "unsupported", "Dieser Drucker lässt sich nicht langsamer stellen.")
            else:
                cfg = {"from": f"{hhmm(a) // 60:02d}:{hhmm(a) % 60:02d}", "to": f"{hhmm(b) // 60:02d}:{hhmm(b) % 60:02d}"}

            async def night(d: Driver) -> None:
                self.set_night(rt.conn.id, cfg)
                self.night_tick(rt.conn.id, rt.conn.name)

            return "Leise-Modus", (f"Nachts automatisch leise: {cfg['from']}–{cfg['to']} Uhr" if cfg
                                   else "Nachts automatisch leise: aus"), night
        if cmd in ("speedPercent", "speedMode") and self.quiet.get(rt.conn.id) == "full" and not self.uses_limit(rt):
            self.set_quiet(rt.conn.id, "hood")   # a speed chosen by hand keeps only the quiet cover (half speed is gone)
        if cmd in ("speedPercent", "speedMode"):
            self._speed_back.pop(rt.conn.id, None)

        def not_now(message: str) -> ApiError:
            return ApiError(409, "not_allowed_now", message)

        if cmd == "pause":
            if s.state != "printing":
                raise not_now(NOT_PRINTING)
            return "Pausieren", "Druck pausiert", lambda d: d.pause()
        if cmd == "resume":
            if s.state != "paused":
                raise not_now("Nur bei einem pausierten Druck möglich.")
            return "Fortsetzen", "Druck fortgesetzt", lambda d: d.resume()
        if cmd == "cancel":
            if s.state not in ("printing", "paused", "error") or s.isIdle:
                raise not_now(NOT_PRINTING)
            return "Abbrechen", "Druck abgebrochen", lambda d: d.cancel()
        if cmd == "setTemperature":
            heater = body.get("heater")
            target = body.get("target")
            if heater not in ("bed", "tool"):
                raise invalid("Ungültige Heizung.", "heater")
            if not isinstance(target, int) or isinstance(target, bool):
                raise invalid("Bitte eine ganze Zahl eintragen.", "target")
            lim = constants.TEMPERATURE_LIMITS[heater]
            lo = lim["minWhilePrinting"] if s.is_active else lim["min"]
            if not lo <= target <= lim["max"]:
                raise ApiError(422, "out_of_range", f"Erlaubt: {lo}–{lim['max']} °C.", field="target")
            if heater == "bed":
                return ("Bett heizen", f"Bett auf {target} °C" if target else "Bett aus",
                        lambda d: d.set_bed_temperature(target))
            tool = body.get("tool", s.activeTool or 0)
            if not isinstance(tool, int) or isinstance(tool, bool) or not 0 <= tool < max(1, min(4, len(s.tools) or 1)):
                raise invalid("Ungültige Düse.", "tool")
            label = f"Düse T{tool + 1}" if len(s.tools) > 1 else "Düse"
            return ("Düse heizen", f"{label} auf {target} °C" if target else f"{label} aus",
                    lambda d: d.set_tool_temperature(tool, target))
        if cmd == "heatersOff":
            if s.is_active:
                raise not_now(WHILE_PRINTING)
            count = max(1, len(s.tools))

            async def off(d: Driver) -> None:
                await d.set_bed_temperature(0)
                for t in range(count):
                    await d.set_tool_temperature(t, 0)
            return "Heizungen aus", "Heizungen aus", off
        if cmd == "preheat":
            preset = next((p for p in constants.PREHEAT if p["material"] == body.get("material")), None)
            if preset is None:
                raise invalid("Unbekanntes Material.", "material")
            if s.is_active:
                raise not_now(WHILE_PRINTING)
            tools = [i for i, t in enumerate(s.tools) if t.target > 0] or [s.activeTool or 0]

            async def heat(d: Driver) -> None:
                for t in tools:
                    await d.set_tool_temperature(t, preset["tool"])
                await d.set_bed_temperature(preset["bed"])
            return "Vorheizen", f"Vorheizen {preset['material']}", heat
        if cmd == "light":
            on = body.get("on")
            if not isinstance(on, bool):
                raise invalid("Ungültiger Wert.", "on")
            if not caps["light"]:
                raise ApiError(409, "unsupported", "Dieser Drucker meldet kein Licht, das sich schalten lässt.")
            return "Licht schalten", "Licht an" if on else "Licht aus", lambda d: d.set_light(on)
        if cmd == "speedMode":
            mode = body.get("mode")
            if not isinstance(mode, int) or isinstance(mode, bool) or not 1 <= mode <= 3:
                raise invalid("Ungültige Tempo-Stufe.", "mode")
            if caps["speed"] != "modes":
                raise ApiError(409, "unsupported", "Dieser Drucker kennt keine Tempo-Stufen.")
            if not s.is_active:
                raise not_now(NOT_PRINTING)
            return "Tempo ändern", f"Tempo {constants.SPEED_MODES[mode]}", lambda d: d.set_speed_mode(mode)
        if cmd == "speedPercent":
            percent = body.get("percent")
            lim = constants.SPEED_PERCENT
            if not isinstance(percent, int) or isinstance(percent, bool) or not lim["min"] <= percent <= lim["max"]:
                raise ApiError(422, "out_of_range", f"Erlaubt: {lim['min']}–{lim['max']} %.", field="percent")
            if caps["speed"] != "percent":
                raise ApiError(409, "unsupported", "Dieser Drucker lässt das Tempo nur in Stufen ändern.")
            if not s.is_active:
                raise not_now(NOT_PRINTING)
            return "Tempo ändern", f"Tempo {percent} %", lambda d: d.set_speed_percent(percent)
        # startFile
        path = body.get("path")
        if not isinstance(path, str) or not path or len(path) > 255 or ".." in path.split("/") or path.startswith("/"):
            raise invalid("Ungültige Datei.", "path")
        if not caps["files"]:
            raise ApiError(409, "unsupported", "Dieser Drucker startet keine gespeicherten Dateien über MakerSlice.")
        if s.is_active:
            raise not_now(WHILE_PRINTING)
        try:
            head_map = check_head_map(body.get("headMap"))
        except ValueError as e:
            raise invalid(str(e), "headMap") from None

        async def start(d: Driver) -> None:
            if head_map:
                self.next_map[rt.conn.id] = head_map
            await d.start_file(path)
        text = f"Druck gestartet: {path.rsplit('/', 1)[-1]}" + (
            " (" + ", ".join(f"Kopf {i + 1} → Spule {j + 1}" for i, j in enumerate(head_map) if i != j) + ")" if head_map else "")
        return "Drucken", text, start

    async def history(self, pid: str) -> dict:
        """The printer's last jobs with what MakerSlice knows about their end (API.md 5.4): warnings, errors and alerts
        of this printer from shortly before to shortly after the job ended."""
        rt = self.runtime(pid)
        if not hasattr(rt.driver, "history"):
            raise ApiError(409, "unsupported", "Dieser Drucker liefert keinen Verlauf.")
        try:
            jobs = await asyncio.wait_for(rt.driver.history(30), POLL_TIMEOUT)
        except asyncio.TimeoutError:
            raise PrinterTimeout().api() from None
        except PrinterError as e:
            raise e.api() from None
        log_entries = self.eventlog.query(printer=pid, min_level="warning", limit=500)
        finished = [(e.get("time") or 0, e["message"][len("Druck fertig: "):])
                    for e in self.eventlog.query(printer=pid, limit=2000) if e["message"].startswith("Druck fertig: ")]
        for j in jobs:
            end = j.get("end") or 0
            if j["status"] == "cancelled" and end and any(
                    abs(t - end) <= 600 and name == j["file"].rsplit("/", 1)[-1] for t, name in finished):
                j["status"] = "completed"     # MakerSlice saw it finish; GoKlipper's history says "cancelled"
            if j["status"] in ("cancelled", "error", "klippy_shutdown", "klippy_disconnect", "interrupted") and end:
                j["reasons"] = [e["message"] for e in reversed(log_entries)
                                if end - 240 <= (e.get("time") or 0) <= end + 60
                                and not e["message"].startswith(("Meldung an netzpi", 'Antwort des Druckers: {"msgid"'))][-5:]
            else:
                j["reasons"] = []
            # „Gut geworden“ (Vorab-Check, API.md 21.3): this very job, and only finished ones with their G-code (this
            # version) in the library
            name = j["file"].rsplit("/", 1)[-1]
            done = j["status"] == "completed"
            j["good"] = done and self.good.is_good_job(pid, name, j.get("end"))
            j["canMarkGood"] = done and self.library is not None and \
                self.library.can_be_good(self.library.find_gcode(name, j))
        self.costs.attach(pid, jobs)                  # job.cost from the cost log (costs.py), else null
        self.energy.attach(pid, jobs)                 # job.report: the report after the print (API.md 25.4), else null
        return {"jobs": jobs, "summary": self.costs.summary(pid)}

    async def mark_good(self, pid: str, body: dict) -> dict:
        """„Gut geworden“ on a finished print (API.md 21.3): the settings of the G-code it printed become the comparison
        for every new G-code with the same printer, plate and materials (Vorab-Check, preflight.py); good=false takes it
        back. The job is named by file and end time as the history lists them."""
        rt = self.runtime(pid)
        file, end = body.get("file"), body.get("end")
        if not isinstance(file, str) or not file.strip() or len(file) > 255:
            raise invalid("Ungültige Datei.", "file")
        if not isinstance(end, (int, float)) or isinstance(end, bool):
            raise invalid("Ungültiger Auftrag.", "end")
        name = file.rsplit("/", 1)[-1]
        if body.get("good") is False:
            if self.good.unmark(pid, name, end):
                self.log("info", f"Nicht mehr Vorbild: {name}", rt.conn)
                if self.library is not None:
                    self.library.emit()
            return {"good": False}
        if not hasattr(rt.driver, "history"):
            raise ApiError(409, "unsupported", "Dieser Drucker liefert keinen Verlauf.")
        try:
            jobs = await asyncio.wait_for(rt.driver.history(30), POLL_TIMEOUT)
        except asyncio.TimeoutError:
            raise PrinterTimeout().api() from None
        except PrinterError as e:
            raise e.api() from None
        job = next((j for j in jobs if j["file"] == file and isinstance(j.get("end"), (int, float))
                    and abs(j["end"] - end) < 1), None)
        if job is None or job["status"] != "completed":
            raise ApiError(409, "not_finished", "Als gut merken lassen sich nur fertige Drucke aus dem Verlauf.")
        it = self.library.find_gcode(name, job) if self.library is not None else None
        if it is None:
            raise ApiError(404, "no_settings", "Die gedruckte Fassung dieser Datei liegt nicht in der Bibliothek – "
                                               "MakerSlice kennt ihre Einstellungen nicht.")
        check = await self.library.ensure_check(it)
        if not check or not isinstance(check.get("fp"), dict):
            raise ApiError(404, "no_settings", "Diese Datei eignet sich nicht als Vorbild: Kalibrier-Tests und G-Code ohne "
                                               "Slicer-Einstellungen vergleicht MakerSlice nicht.")
        self.good.mark(check, file=name, item_id=it["id"], printer=pid, job_end=job["end"])
        self.log("info", f"Gut geworden: {name} – Vorbild für {check.get('label')}", rt.conn)
        self.library.emit()                         # library checks now compare against this print
        return {"good": True, "label": check.get("label")}

    async def file_check(self, pid: str, path: str) -> dict:
        """Before starting a printer file: objects lying on top of each other (gcodecheck) – the 2026-12-12 midday file
        had the glow lettering of eight key rings on one spot."""
        rt = self.runtime(pid)
        if not isinstance(path, str) or not path or len(path) > 255 or ".." in path:
            raise invalid("Ungültige Datei.", "path")
        if not hasattr(rt.driver, "object_lines"):
            return {"objectWarnings": []}
        from . import gcodecheck
        try:
            lines = await asyncio.wait_for(rt.driver.object_lines(path), 60)
        except (PrinterError, asyncio.TimeoutError):
            lines = []                            # not readable: no warning, the start dialog still asks
        heads: set[int] = set()
        grams: list[float] = []
        types: list[str] | None = None
        seconds: float | None = None
        if hasattr(rt.driver, "file_grams"):
            with contextlib.suppress(PrinterError, asyncio.TimeoutError):
                grams = await asyncio.wait_for(rt.driver.file_grams(path), 15) or []
                heads = {i for i, g in enumerate(grams) if g > 0}
            with contextlib.suppress(PrinterError, asyncio.TimeoutError, AttributeError):
                types = await asyncio.wait_for(rt.driver.file_types(path), 15)
        if hasattr(rt.driver, "file_estimate"):
            with contextlib.suppress(PrinterError, asyncio.TimeoutError):
                seconds = await asyncio.wait_for(rt.driver.file_estimate(path), 15)
        objs = gcodecheck.objects(lines)
        material = self.spools.cost(pid, grams, [f.type if f.present else None for f in self.head_filaments(rt)])
        # Vorab-Check of the same G-code in the library (same name and slicer estimate; the printer's copy is not read)
        it = self.library.find_gcode(path.rsplit("/", 1)[-1], {"estimate": seconds, "start": time.time()}) \
            if self.library is not None else None
        check = await self.library.ensure_check(it) if it is not None else None
        return {"objectWarnings": gcodecheck.stacked(objs), "preflightWarnings": (check or {}).get("hints") or [],
                "calibrationWarnings": self.offset_warnings(pid, heads) + self.dry_warnings(pid, heads),
                "filamentNeeds": grams or None, "fileMaterials": types, "cost": material,
                "printCost": self.costs.estimate(pid, rt.conn.model, material, seconds, gcodecheck.parts(objs) or None)}

    async def files(self, pid: str) -> dict:
        rt = self.runtime(pid)
        if not rt.driver.lists_files:
            raise ApiError(409, "unsupported", "Dieser Drucker zeigt seine Dateien nicht an.")
        try:
            files = await asyncio.wait_for(rt.driver.files(), POLL_TIMEOUT)
        except asyncio.TimeoutError:
            raise PrinterTimeout().api() from None
        except PrinterError as e:
            raise e.api() from None
        return {"files": files[:constants.FILES_MAX_LISTED], "total": len(files)}


# --- Routes -------------------------------------------------------------------------------------------------------------

HUB = web.AppKey("hub", PrinterHub)


async def _json(request: web.Request) -> dict:
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise invalid("Ungültige Anfrage.") from None
    if not isinstance(body, dict):
        raise invalid("Ungültige Anfrage.")
    return body


def _pair(rt: Runtime) -> dict:
    return {"printer": rt.conn.to_api(), "state": rt.state_json()}


async def list_printers(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    return web.json_response({"printers": hub.printers_json(), "states": hub.states_json()})


async def add_printer(request: web.Request) -> web.Response:
    rt = await request.app[HUB].add(await _json(request))
    return web.json_response(_pair(rt), status=201)


async def get_printer(request: web.Request) -> web.Response:
    return web.json_response(_pair(request.app[HUB].runtime(request.match_info["id"])))


async def update_printer(request: web.Request) -> web.Response:
    rt = await request.app[HUB].update(request.match_info["id"], await _json(request))
    return web.json_response(_pair(rt))


async def delete_printer(request: web.Request) -> web.Response:
    await request.app[HUB].remove(request.match_info["id"])
    return web.Response(status=204)


async def test_printer(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].test(await _json(request)))


async def refresh_printer(request: web.Request) -> web.Response:
    rt = await request.app[HUB].refresh(request.match_info["id"])
    return web.json_response({"state": rt.state_json()})


async def printer_state(request: web.Request) -> web.Response:
    return web.json_response({"state": request.app[HUB].runtime(request.match_info["id"]).state_json()})


async def printer_command(request: web.Request) -> web.Response:
    rt = await request.app[HUB].command(request.match_info["id"], await _json(request))
    return web.json_response({"ok": True, "state": rt.state_json()})


async def printer_history(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].history(request.match_info["id"]))


async def printer_history_good(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].mark_good(request.match_info["id"], await _json(request)))


async def get_costs(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    pid = request.query.get("printerId")
    if pid is not None:
        hub.runtime(pid)
    return web.json_response(hub.costs_json(pid))


async def put_costs(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].set_costs(await _json(request)))


async def printer_file_check(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].file_check(request.match_info["id"], request.query.get("path", "")))


async def printer_files(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].files(request.match_info["id"]))


async def printer_start_preview(request: web.Request) -> web.Response:
    """POST …/startPlan/preview {path, finishBy?} → when „Stromgünstig“ would start and finish (API.md 24.1)."""
    hub = request.app[HUB]
    rt = hub.runtime(request.match_info["id"])
    body = await _json(request)
    path = body.get("path")
    if not isinstance(path, str) or not path or len(path) > 255 or ".." in path.split("/") or path.startswith("/"):
        raise invalid("Ungültige Datei.", "path")
    return web.json_response(await hub.start_preview(rt, path, body.get("finishBy")))


async def camera_jpg(request: web.Request) -> web.Response:
    rt = request.app[HUB].runtime(request.match_info["id"])
    if rt.driver.capabilities(rt.status)["camera"] != "snapshot":
        raise ApiError(409, "unsupported", "Dieser Drucker liefert keine Einzelbilder.")
    feed = rt.camera
    feed.touch()
    kind, jpeg = feed.picture()
    if kind == "wait":
        return web.Response(status=204)
    if kind == "unavailable" or jpeg is None:
        raise ApiError(503, "camera_unavailable", feed.error or
                       "Die Kamera liefert kein Bild. Läuft der Drucker und ist er erreichbar?")
    etag = f'"{feed.seq}"'
    headers = {"ETag": etag, "X-Frame-Time": f"{feed.frame_time:.3f}"}
    if request.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers=headers)
    return web.Response(body=jpeg, content_type="image/jpeg", headers=headers)


FLV_VIEWERS = web.AppKey("flv_viewers", set)


async def camera_flv(request: web.Request) -> web.StreamResponse:
    rt = request.app[HUB].runtime(request.match_info["id"])
    if rt.driver.capabilities(rt.status)["camera"] != "flv" or not hasattr(rt.driver, "flv_stream"):
        raise ApiError(409, "unsupported", "Dieser Drucker liefert keinen Videostrom.")
    viewers = request.app[FLV_VIEWERS]
    if rt.conn.id in viewers:
        raise ApiError(409, "unsupported", "Die Kamera wird schon angezeigt.")
    viewers.add(rt.conn.id)
    resp: web.StreamResponse | None = None
    try:
        async with contextlib.aclosing(rt.driver.flv_stream()) as stream:
            async for chunk in stream:
                if resp is None:
                    resp = web.StreamResponse(headers={"Content-Type": "video/x-flv", "Cache-Control": "no-store"})
                    await resp.prepare(request)
                await resp.write(chunk)
    except PrinterError as e:
        if resp is None:
            raise ApiError(503, "camera_unavailable", str(e)) from None
    except (ConnectionResetError, RuntimeError):
        pass
    finally:
        viewers.discard(rt.conn.id)
    if resp is None:
        raise ApiError(503, "camera_unavailable", "Die Kamera liefert kein Bild. Läuft der Drucker und ist er erreichbar?")
    return resp


def setup(app: web.Application) -> None:
    app[FLV_VIEWERS] = set()
    r = app.router
    r.add_get("/api/printers", list_printers)
    r.add_post("/api/printers", add_printer)
    r.add_post("/api/printers/test", test_printer)
    r.add_get("/api/printers/{id}", get_printer)
    r.add_put("/api/printers/{id}", update_printer)
    r.add_delete("/api/printers/{id}", delete_printer)
    r.add_post("/api/printers/{id}/refresh", refresh_printer)
    r.add_get("/api/printers/{id}/state", printer_state)
    r.add_post("/api/printers/{id}/command", printer_command)
    r.add_get("/api/printers/{id}/files", printer_files)
    r.add_get("/api/printers/{id}/files/check", printer_file_check)
    r.add_post("/api/printers/{id}/startPlan/preview", printer_start_preview)
    r.add_get("/api/printers/{id}/history", printer_history)
    r.add_post("/api/printers/{id}/history/good", printer_history_good)
    r.add_get("/api/printers/{id}/camera.jpg", camera_jpg)
    r.add_get("/api/printers/{id}/camera.flv", camera_flv)
    r.add_get("/api/costs", get_costs)
    r.add_put("/api/costs", put_costs)


__all__ = ["HUB", "PrinterHub", "Runtime", "UnreachableError", "setup"]
