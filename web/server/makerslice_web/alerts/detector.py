"""Anomaly detection during a print (API.md 18.1) – pure logic, testable without network: one PrinterWatch per printer
is fed every status (or a failed poll) and returns the alerts of that moment. Only observed transitions after the
service started count; the first status is the starting point (no alert for the past, like PrintAlert.swift)."""
from __future__ import annotations

import re
from dataclasses import dataclass

DEBOUNCE = 600.0
OFFLINE_AFTER = 120.0
STALL_AFTER = 900.0
TEMP_BAND = 10.0
TEMP_AFTER = 180.0
SHUTDOWN_WINDOW = 300.0
OWN_COMMAND_WINDOW = 120.0

# The report after a print (API.md 25.4) follows the switch of its end: „Druck fertig“ for a finished print,
# „Fehler und Abbruch“ for a cancelled or failed one – no switch of its own.
GROUPS = {"error": "failures", "cancelled": "failures", "emergencyStop": "failures", "shutdown": "failures",
          "offline": "failures", "paused": "pauses", "filament": "pauses", "multiAce": "pauses", "stall": "watch",
          "temperature": "watch", "finished": "finished", "firstLayer": "firstLayer", "test": "test",
          "report": "finished", "reportFailed": "failures", "camFailure": "failures", "camStill": "watch"}
LEVELS = {"error": "alarm", "cancelled": "alarm", "emergencyStop": "alarm", "shutdown": "alarm", "offline": "alarm",
          "paused": "warnung", "filament": "warnung", "multiAce": "warnung", "stall": "warnung",
          "temperature": "warnung", "finished": "info", "firstLayer": "info", "test": "info", "report": "info",
          "reportFailed": "info", "camFailure": "alarm", "camStill": "warnung"}
# FilamentCheck.isFilamentMessage + tangles (API.md 18.1).
FILAMENT_WORDS = ("filament", "retract", "rückgang", "rueckgang", "abnormal", "runout", "clog", "jam", "feed", "extru",
                  "tangle", "verheddert")
ACE_WORD = re.compile(r"(?<![a-z])(ace|multiace)", re.IGNORECASE)
# Klipper names its hot-end heater "extruder": "Heater extruder not heating at expected rate" is a heater fault
# (API.md 18.3 example: art "error"), not a filament problem – "extru" alone must not turn it into one.
HEATER_FAULT_WORDS = ("heater", "not heating", "thermistor", "adc out of range", "mcu ")


def is_filament_message(text: str | None) -> bool:
    low = (text or "").lower()
    if any(w in low for w in HEATER_FAULT_WORDS):
        return False
    return any(w in low for w in FILAMENT_WORDS)


def fmt_duration(seconds) -> str:
    s = int(seconds or 0)
    h, m = s // 3600, (s % 3600) // 60
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{max(1, m)} min"


def base_name(path: str | None) -> str | None:
    return path.replace("\\", "/").rsplit("/", 1)[-1] if path else None


@dataclass
class Alert:
    art: str
    printer_id: str
    printer: str
    titel: str
    text: str
    picture: bool = True        # a camera picture with the message (the report after a print has none)

    @property
    def group(self) -> str:
        return GROUPS[self.art]

    @property
    def stufe(self) -> str:
        return LEVELS[self.art]


def running(s) -> bool:
    return s is not None and s.state in ("printing", "paused") and not s.isIdle


def where(s) -> str:
    """Where a print stopped: layer, progress and print time, as far as the printer tells."""
    parts = []
    if getattr(s, "currentLayer", None) and getattr(s, "totalLayers", None):
        parts.append(f"bei Schicht {s.currentLayer} von {s.totalLayers}")
    if getattr(s, "progress", None) is not None:
        parts.append(f"{round(s.progress * 100)} %")
    if getattr(s, "printDuration", None):
        parts.append(f"nach {fmt_duration(s.printDuration)} Druckzeit")
    return ", ".join(parts) or "Zeitpunkt unbekannt"


class HeaterWatch:
    """One heater: armed once it was within ±10 °C of the target since the last target change."""

    def __init__(self) -> None:
        self.target: float | None = None
        self.armed = False
        self.off_since: float | None = None
        self.reported = False

    def feed(self, temp: float | None, target: float | None, now: float) -> float | None:
        """Seconds outside the band (only when armed), else None."""
        if temp is None or target is None or target <= 0:
            self.target, self.armed, self.off_since, self.reported = target, False, None, False
            return None
        if self.target is None or abs(target - self.target) > 0.5:
            self.target, self.armed, self.off_since, self.reported = target, False, None, False
        if abs(temp - target) <= TEMP_BAND:
            self.armed, self.off_since, self.reported = True, None, False
            return None
        if not self.armed:
            return None
        if self.off_since is None:
            self.off_since = now
        return now - self.off_since


class PrinterWatch:
    def __init__(self, printer_id: str, name: str) -> None:
        self.id = printer_id
        self.name = name
        self.last = None            # last successful status
        self.last_running = None    # last status while a print ran
        self.last_running_at = 0.0
        self.offline_reported = False
        self.progress_key = None
        self.progress_since = 0.0
        self.stall_reported = False
        self.heaters: dict[str, HeaterWatch] = {}
        self.ace_connected: dict[int, bool] = {}
        self.klippy_reported: str | None = None
        self.sent: dict[str, float] = {}

    # --- helpers ---------------------------------------------------------------------------------------------------
    def _alert(self, art: str, titel_rest: str, text: str, status=None) -> Alert:
        extra = self._detail(status or self.last_running or self.last)
        body = f"{text}\n{extra}" if extra else text
        return Alert(art, self.id, self.name, f"{self.name}: {titel_rest}"[:120], body[:1500])

    @staticmethod
    def _detail(s) -> str | None:
        if s is None or not s.fileName:
            return None
        parts = [base_name(s.fileName), f"{round(max(0.0, min(1.0, s.progress)) * 100)} %"]
        if s.currentLayer is not None and s.totalLayers:
            parts.append(f"Schicht {s.currentLayer} von {s.totalLayers}")
        elif s.currentLayer is not None:
            parts.append(f"Schicht {s.currentLayer}")
        return " · ".join(parts)

    def _file(self, s=None) -> str:
        s = s or self.last_running or self.last
        return base_name(s.fileName) if s is not None and s.fileName else "?"

    def debounced(self, art: str, now: float) -> bool:
        """True (and remembered) when this kind may be sent now: at most one per printer and kind in 10 minutes."""
        last = self.sent.get(art)
        if last is not None and now - last < DEBOUNCE:
            return False
        self.sent[art] = now
        return True

    # --- feeding -----------------------------------------------------------------------------------------------------
    def failed(self, offline_since: float | None, now: float) -> list[Alert]:
        """A failed poll: printer unreachable for more than 2 minutes while a print ran."""
        if offline_since is None or self.offline_reported or not running(self.last):
            return []
        if now - offline_since <= OFFLINE_AFTER:
            return []
        self.offline_reported = True
        minutes = max(2, int((now - offline_since) // 60))
        return [self._alert("offline", "nicht erreichbar",
                            f"Seit {minutes} Minuten keine Antwort während des Drucks „{self._file()}“. "
                            "Strom, WLAN oder Absturz prüfen.")]

    def status(self, s, now: float, last_command: tuple[str, float] | None = None,
               pause_reason: str | None = None) -> list[Alert]:
        prev = self.last
        self.last = s
        self.offline_reported = False
        if prev is None:  # starting point only
            self._remember(s, now)
            return []
        out: list[Alert] = []
        was = running(prev)
        message = s.stateMessage or ""
        recently_running = was or (self.last_running is not None and now - self.last_running_at <= SHUTDOWN_WINDOW)
        klippy_bad = s.klippyState in ("shutdown", "error")
        if klippy_bad and recently_running and self.klippy_reported != s.klippyState:
            self.klippy_reported = s.klippyState
            km = s.klippyMessage or message or "unbekannter Grund"
            first = km.strip().splitlines()[0][:300] if km.strip() else km
            if s.klippyState == "shutdown" and ("m112" in km.lower() or "emergency" in km.lower()):
                out.append(self._alert("emergencyStop", "Not-Aus",
                                       f"Klipper wurde per Not-Aus angehalten ({first}). Der Druck ist verloren. "
                                       "Vor dem nächsten Druck die Firmware neu starten.", prev))
            else:
                out.append(self._alert("shutdown", "Klipper abgeschaltet",
                                       f"Klipper meldet: {first}. Der Drucker steht still – bitte nachsehen.", prev))
        elif not klippy_bad:
            self.klippy_reported = None
        if was and not running(s):
            if s.state == "error" and not klippy_bad:
                if is_filament_message(message):
                    out.append(self._alert("filament", "Filamentproblem",
                                           f"{message.strip()} Der Druck wurde angehalten.", prev))
                else:
                    out.append(self._alert("error", "Druckfehler", (message.strip() or "Der Drucker meldet einen Fehler.")
                                           + f" ({where(prev)})", prev))
            elif s.state == "cancelled":
                own = last_command is not None and last_command[0] == "cancel" and now - last_command[1] <= OWN_COMMAND_WINDOW
                who = "über MakerSlice" if own else "am Drucker, über die Snapmaker-App oder durch die Firmware"
                out.append(self._alert("cancelled", "Druck abgebrochen",
                                       f"Der Druck „{self._file(prev)}“ wurde {who} abgebrochen – {where(prev)}."
                                       + (f" Meldung des Druckers: {message.strip()[:300]}" if message and message.strip() else "")
                                       + ("" if own else " Gründe im Protokoll („Protokoll & Fehler“) direkt davor."), prev))
            elif s.state == "complete":
                out.append(self._alert("finished", "Druck fertig",
                                       f"Der Druck „{self._file(prev)}“ ist fertig ({fmt_duration(prev.printDuration)}). "
                                       "Teil entnehmen, sobald das Bett abgekühlt ist.", s))
        if prev.state == "printing" and s.state == "paused" and not s.isIdle:
            # the printer's console error that came with the pause (hub: Runtime.pause_reason) when it set no message
            message = message if message.strip() else (pause_reason or "")
            if is_filament_message(message):
                hint = (" Kein anderer Kopf hat dasselbe Material in derselben Farbe – neue Rolle einlegen und in MakerSlice "
                        "„Fortsetzen“ tippen." if getattr(s, "replenish", None) and getattr(s, "replenishIgnoresColor", None) is False
                        else "")
                out.append(self._alert("filament", "Filamentproblem", f"{message.strip()} Der Druck wurde angehalten.{hint}", s))
            else:
                own = last_command is not None and last_command[0] == "pause" and now - last_command[1] <= OWN_COMMAND_WINDOW
                if not own:
                    out.append(self._alert("paused", "Druck pausiert",
                                           message.strip() or f"Der Druck „{self._file(s)}“ wurde angehalten.", s))
        # First layer done: a camera picture, so a bad first layer is seen from anywhere (abort single parts on the page).
        if (prev.state == "printing" and s.state == "printing" and prev.currentLayer == 1
                and (s.currentLayer or 0) >= 2):
            out.append(self._alert("firstLayer", "Erste Schicht fertig",
                                   f"Die erste Schicht von „{self._file(s)}“ ist fertig – so sieht sie aus. Liegt alles flach, "
                                   "geschlossen und nichts doppelt? Sonst in MakerSlice einzelne Teile oder den Druck abbrechen.", s))
        if running(s):
            out += self._ace(s)
        if s.state == "printing" and not s.isIdle:
            out += self._stall(s, now)
            out += self._temperatures(s, now)
        else:
            self.progress_key, self.stall_reported = None, False
            for h in self.heaters.values():
                h.off_since, h.reported = None, False
        self._remember(s, now)
        return out

    def _remember(self, s, now: float) -> None:
        if running(s):
            self.last_running, self.last_running_at = s, now
        if s.ace is not None:
            for u in s.ace.units:
                self.ace_connected[u.index] = u.connected

    def _ace(self, s) -> list[Alert]:
        out = []
        if s.ace is None:
            return out
        for u in s.ace.units:
            before = self.ace_connected.get(u.index, True)
            if before and not u.connected:
                out.append(self._alert("multiAce", "multiACE-Fehler",
                                       f"{u.model or 'ACE'} {u.index + 1} ist nicht mehr verbunden.", s))
        return out

    def console(self, message: str, now: float) -> list[Alert]:
        """A console/driver message of level error during a print: multiACE errors."""
        if not running(self.last) or not ACE_WORD.search(message or ""):
            return []
        return [self._alert("multiAce", "multiACE-Fehler", message.strip()[:1000] or "multiACE meldet einen Fehler.")]

    def _stall(self, s, now: float) -> list[Alert]:
        key = (round(s.progress, 4), s.currentLayer, s.reportedRemainingSeconds)
        if key != self.progress_key:
            self.progress_key, self.progress_since, self.stall_reported = key, now, False
            return []
        if self.stall_reported or now - self.progress_since <= STALL_AFTER:
            return []
        self.stall_reported = True
        layer = f", Schicht {s.currentLayer}" if s.currentLayer is not None else ""
        return [self._alert("stall", "kein Fortschritt",
                            f"Seit 15 Minuten kein Fortschritt ({round(s.progress * 100)} %{layer}). "
                            "Düse verstopft oder Drucker hängt?", s)]

    def _temperatures(self, s, now: float) -> list[Alert]:
        out = []
        heaters = []
        many = len(s.tools) > 1
        for i, t in enumerate(s.tools):
            if i == s.activeTool or (t.target or 0) > 0 or (s.activeTool is None and i == 0):
                heaters.append((f"tool{i}", f"Düse T{i + 1}" if many else "Düse", t))
        heaters.append(("bed", "Bett", s.bed))
        for key, label, h in heaters:
            w = self.heaters.setdefault(key, HeaterWatch())
            off = w.feed(h.temperature, h.target, now)
            if off is not None and off > TEMP_AFTER and not w.reported:
                w.reported = True
                out.append(self._alert("temperature", "Temperatur weicht ab",
                                       f"{label}: {round(h.temperature)} °C statt {round(h.target)} °C seit über 3 Minuten.",
                                       s))
        return out
