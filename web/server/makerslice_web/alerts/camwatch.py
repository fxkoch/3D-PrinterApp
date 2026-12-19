"""Kamera-Wächter (API.md 18.4) – pure logic, testable with made-up thumbnails and a fake clock. One CamWatch per
printer gets a camera sample about once a minute while a print runs and says when the picture stands still
(camStill) or suddenly looks like a failed print (camFailure; confident → pause). plate_warning() is the check before a
start: does the plate look just like right after the last print? PlateRefs keeps those reference thumbnails."""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from ..store import write_atomic
from .camcheck import H, W, Rows, bed_top, changed, from_bytes, to_bytes
from .detector import Alert, PrinterWatch

log = logging.getLogger("makerslice.camwatch")

# First guesses, to be tuned from real prints: every sample is logged at debug level ("Kamera ‹Drucker›: …").
SAMPLE_EVERY = 60.0        # one camera picture a minute while a print runs (the camera feed stops 15 s after it)
WARMUP = 600.0             # print time ignored at the start (heating, levelling, calibration) – or until layer 2
GAP = 300.0                # no sample for this long: the stand-still time starts again
LIGHT_JUMP = 12.0          # mean brightness (0–255) changed more: light switched – no comparison, new baseline
DARK = 20.0                # darker picture: the light is off (Kobra S1 19.12.: 8 off, 57 on) – switch it on if it can be
LIGHT_SETTLE = 2.0         # seconds after switching the light on before the next picture
STILL_CHANGED = 0.002      # stand still: under 0.2 % of the pixels changed from one sample to the next …
STILL_AFTER = 600.0        # … for 10 minutes
BASE_SAMPLES = 3           # normal samples of a print before the failure check judges
BASE_WEIGHT = 0.1          # running baseline of the bed texture, follows a growing part (≈ 10 samples)
REF_EVERY = 300.0          # the comparison picture: a normal sample, renewed every 5 minutes
FAIL_RISE = 1.6            # suspicion: texture of the bed region ≥ 1.6 × its baseline,
FAIL_EDGE_MIN = 1.5        # at least 1.5 grey levels per pixel above it,
FAIL_CHANGED = 0.12        # and ≥ 12 % of the bed region changed against the comparison picture,
FAIL_SAMPLES = 3           # in 3 samples in a row → camFailure
SURE_RISE = 2.5            # confident (automatic pause): all 3 samples ≥ 2.5 × the baseline
SURE_CHANGED = 0.25        # and ≥ 25 % of the bed region changed
PLATE_SAME = 0.004         # before a start: under 0.4 % changed against the picture after the last print = same plate
PLATE_VISIBLE = 0.01       # the last print changed ≥ 1 % against the empty plate – else the camera cannot tell

PLATE_TEXT = "Auf der Platte liegt vermutlich noch der letzte Druck – bitte Platte prüfen."


@dataclass
class Shot:
    """One analysed camera picture: the grey thumbnail and its measures (camcheck.py)."""
    rows: Rows
    mean: float
    edge: float
    edge_bed: float
    at: float = 0.0

    @classmethod
    def from_json(cls, o: dict, at: float | None = None) -> Shot | None:
        try:
            data = base64.b64decode(o["px"], validate=True)
            if o.get("w", W) != W or o.get("h", H) != H or len(data) != W * H:
                return None
            return cls(from_bytes(data), float(o["mean"]), float(o["edge"]), float(o["edgeBed"]),
                       float(o.get("at", 0.0) if at is None else at))
        except (KeyError, TypeError, ValueError):
            return None

    def to_json(self) -> dict:
        return {"w": W, "h": H, "px": base64.b64encode(to_bytes(self.rows)).decode("ascii"), "mean": self.mean,
                "edge": self.edge, "edgeBed": self.edge_bed, "at": self.at}


def light_jump(a: Shot, b: Shot) -> bool:
    return abs(a.mean - b.mean) > LIGHT_JUMP


def share_changed(a: Shot, b: Shot, top: int = 0) -> float:
    """Changed pixels between two samples, a small exposure shift taken out."""
    return changed(a.rows, b.rows, top, a.mean - b.mean)


def warmed(s) -> bool:
    """Past heating and levelling: from layer 2 on, or – without layers – after WARMUP of print time."""
    if getattr(s, "currentLayer", None) is not None and getattr(s, "totalLayers", None):
        return s.currentLayer >= 2
    return (getattr(s, "printDuration", 0) or 0) >= WARMUP


class CamWatch:
    def __init__(self, printer_id: str, name: str) -> None:
        self.id = printer_id
        self.name = name
        self.key = None
        self._reset()

    def _reset(self) -> None:
        self.prev: Shot | None = None           # the last sample (stand still)
        self.still_since: float | None = None
        self.still_reported = False
        self.ref: Shot | None = None            # comparison picture: a normal sample of this print
        self.base = 0.0                         # running baseline of the bed texture
        self.normal = 0                         # normal samples in the baseline
        self.streak: list[tuple[float, float]] = []   # suspicious samples in a row: (rise, changed share)
        self.failure_reported = False
        self.paused = False                     # paused automatically in this print (at most once)

    def sample(self, shot: Shot, now: float, s, key=None, auto_pause: bool = True) -> list[tuple[str, bool]]:
        """A new camera sample of the print `key` (file, start). Returns [(art, pause)]: "camStill" / "camFailure",
        pause = pause this print now (confident, switched on, not yet done in this print)."""
        if key != self.key:
            self.key = key
            self._reset()
        shot.at = now
        if s is None or s.state != "printing" or getattr(s, "isIdle", False) or not warmed(s):
            self.prev, self.still_since, self.streak = shot, None, []
            return []
        out = self._still(shot, now)
        out += self._failure(shot, auto_pause)
        return out

    def _still(self, shot: Shot, now: float) -> list[tuple[str, bool]]:
        prev, self.prev = self.prev, shot
        if prev is None:
            return []
        if now - prev.at > GAP or light_jump(prev, shot):
            self.still_since = None
            return []
        ch = share_changed(prev, shot)
        log.debug("Kamera %s: hell %.1f, Bildänderung %.4f", self.name, shot.mean, ch)
        if ch >= STILL_CHANGED:
            self.still_since, self.still_reported = None, False
            return []
        self.still_since = self.still_since or prev.at
        if now - self.still_since < STILL_AFTER or self.still_reported:
            return []
        self.still_reported = True
        return [("camStill", False)]

    def _failure(self, shot: Shot, auto_pause: bool) -> list[tuple[str, bool]]:
        if self.ref is None or light_jump(self.ref, shot):
            # first judged sample of the print, or the light was switched: new comparison picture and baseline
            self.ref, self.base, self.normal, self.streak = shot, shot.edge_bed, 1, []
            return []
        ch = share_changed(self.ref, shot, bed_top(shot.rows))
        rise = shot.edge_bed / max(self.base, 0.5)
        log.debug("Kamera %s: Kante Bett %.2f (Basis %.2f, ×%.2f), Bett geändert %.3f, Folge %d", self.name,
                  shot.edge_bed, self.base, rise, ch, len(self.streak))
        if (self.normal >= BASE_SAMPLES and rise >= FAIL_RISE and shot.edge_bed - self.base >= FAIL_EDGE_MIN
                and ch >= FAIL_CHANGED):
            self.streak.append((rise, ch))      # baseline and comparison picture stay as they were
            if len(self.streak) < FAIL_SAMPLES or self.failure_reported:
                return []
            self.failure_reported = True
            sure = all(r >= SURE_RISE and c >= SURE_CHANGED for r, c in self.streak[-FAIL_SAMPLES:])
            pause = sure and auto_pause and not self.paused
            self.paused = self.paused or pause
            return [("camFailure", pause)]
        self.streak, self.failure_reported = [], False
        self.base += BASE_WEIGHT * (shot.edge_bed - self.base)
        self.normal += 1
        if shot.at - self.ref.at >= REF_EVERY:
            self.ref = shot
        return []

    def alert(self, art: str, s, paused: bool = False) -> Alert:
        if art == "camStill":
            titel = "Kamerabild steht still"
            text = ("Seit 10 Minuten bewegt sich im Kamerabild nichts, obwohl der Drucker druckt. "
                    "Hängt der Drucker? Bitte nachsehen.")
        else:
            titel = "Verdacht auf Fehldruck" + (" – pausiert" if paused else "")
            text = ("Das Kamerabild hat sich über mehrere Minuten stark verändert – Fadensalat oder ein gelöstes Teil? "
                    "Bitte das Foto prüfen.")
            text += (" Automatisch pausiert: in MakerSlice fortsetzen, wenn alles in Ordnung ist, sonst abbrechen."
                     if paused else " Der Druck läuft weiter.")
        extra = PrinterWatch._detail(s)
        return Alert(art, self.id, self.name, f"{self.name}: {titel}"[:120], (f"{text}\n{extra}" if extra else text)[:1500])


def plate_warning(cur: Shot | None, after: Shot | None, empty: Shot | None = None) -> str | None:
    """Before a start on an idle printer: the warning when the plate looks just like right after the last print (same
    brightness, almost nothing changed). With a picture of the empty plate: only when the last print made a visible
    difference against it (else a small part cannot be told from an empty plate)."""
    if cur is None or after is None or light_jump(cur, after):
        return None
    same = share_changed(after, cur)
    visible = share_changed(empty, after) if empty is not None and not light_jump(empty, after) else None
    log.debug("Platte: geändert %.4f gegen nach dem Druck, Druck sichtbar %s", same,
              "?" if visible is None else f"{visible:.4f}")
    if same > PLATE_SAME:
        return None
    if visible is not None and visible < PLATE_VISIBLE:
        return None
    return PLATE_TEXT


class PlateRefs:
    """camref.json in the state dir: per printer the thumbnail of the plate right after the last print ("after") and
    the one before the last complete print ("empty") – ≤ 2 × 10 KB per printer, no full pictures."""

    KINDS = ("after", "empty")

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.data: dict[str, dict] = {p: {k: v for k, v in refs.items() if k in self.KINDS and isinstance(v, dict)}
                                          for p, refs in raw.items() if isinstance(refs, dict)}
        except (OSError, ValueError, AttributeError):
            self.data = {}

    def get(self, pid: str, kind: str) -> Shot | None:
        o = self.data.get(pid, {}).get(kind)
        return Shot.from_json(o) if o else None

    def put(self, pid: str, kind: str, shot: Shot) -> None:
        self.data.setdefault(pid, {})[kind] = shot.to_json()
        self._save()

    def drop(self, pid: str) -> None:
        if self.data.pop(pid, None) is not None:
            self._save()

    def _save(self) -> None:
        try:
            write_atomic(self.path, json.dumps(self.data).encode(), 0o600)
        except OSError as e:
            log.warning("Kamerabezug nicht gespeichert: %s", e)
