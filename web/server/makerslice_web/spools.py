"""Spool fill level per print head (API.md 5.5). Neither the Snapmaker U1 nor the ACE reports what is left on a
spool without RFID tags, so MakerSlice counts: the user says what a spool holds when loading it (e.g. a new 1000 g
roll) and every print that ends takes off what it used per head – the file's filament weight per extruder (Moonraker
metadata / OrcaSlicer header), scaled by the progress for cancelled prints. spools.json in the state directory."""
from __future__ import annotations

import contextlib
import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("makerslice.spools")

HEADS = 4
MAX_GRAMS = 5000          # largest spool that makes sense (5 kg)
SIZES = (250, 500, 1000, 1100)   # usual net weights of a roll; 1 kg is the common one
LOW_GRAMS = 50            # below this a head is shown as "fast leer"
SAFETY = 1.1              # a print needs 10 % more than the slicer says before it counts as "reicht"


def needs_from_header(path: Path) -> list[float] | None:
    """Grams per extruder from an OrcaSlicer/Bambu G-code: "; filament used [g] = 76.82, 0.00, 0.00, 4.81". Orca
    writes it near the top, PrusaSlicer at the end – both ends are read (64 KB each), never the whole file."""
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 65536))
            tail = f.read()
    except OSError:
        return None
    for chunk in (head, tail):
        m = re.search(rb"^; (?:total )?filament used \[g\] = ([0-9., ]+)$", chunk, re.M)
        if m:
            vals = []
            for x in m.group(1).split(b","):
                with contextlib.suppress(ValueError):
                    vals.append(round(float(x), 2))
            return vals[:HEADS] or None
    return None


class SpoolStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, dict]] = {}      # printer id -> head ("0".."3") -> {grams, setAt, used}
        self.counted: dict[str, str] = {}               # printer id -> key of the last print taken off (no double count)
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = {k: v for k, v in (raw.get("printers") or {}).items() if isinstance(v, dict)}
                self.counted = {k: v for k, v in (raw.get("counted") or {}).items() if isinstance(v, str)}

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".spools.json.tmp")
            tmp.write_text(json.dumps({"printers": self.data, "counted": self.counted}))
            tmp.replace(self.path)

    def get(self, pid: str) -> list[dict | None]:
        """Per head: {"grams": left, "setAt": when the spool was set, "used": taken off since} or None (unknown)."""
        heads = self.data.get(pid, {})
        return [heads.get(str(h)) for h in range(HEADS)]

    def set(self, pid: str, head: int, grams: float | None, size: float | None = None) -> None:
        """grams = what is on the roll now; size = what a full roll of this kind holds (250 / 500 / 1000 / 1100 g),
        for the fill bar – defaults to the next usual size at or above grams."""
        heads = self.data.setdefault(pid, {})
        if grams is None:
            heads.pop(str(head), None)
        else:
            full = size or next((z for z in SIZES if z >= grams), max(grams, 1.0))
            heads[str(head)] = {"grams": round(float(grams), 1), "size": float(full), "setAt": time.time(), "used": 0.0}
        self._save()

    def take(self, pid: str, key: str, grams: list[float], fraction: float) -> list[tuple[int, float, float]]:
        """Takes a finished print off the spools it used: [(head, used, left)]. The same print (key) only once."""
        if self.counted.get(pid) == key:
            return []
        self.counted[pid] = key
        out = []
        heads = self.data.get(pid, {})
        for h, g in enumerate(grams[:HEADS]):
            spool = heads.get(str(h))
            used = round(max(0.0, g) * max(0.0, min(1.0, fraction)), 1)
            if spool is None or used <= 0:
                continue
            spool["grams"] = round(max(0.0, spool["grams"] - used), 1)
            spool["used"] = round(spool.get("used", 0.0) + used, 1)
            out.append((h, used, spool["grams"]))
        self._save()
        return out

    def warnings(self, pid: str, needs: list[float] | None, types: list[str | None] | None = None) -> list[str]:
        """Plain-language warnings for a print that needs `needs` grams per head; [] when every known spool is enough.
        A head without a known fill level never warns (we do not know)."""
        if not needs:
            return []
        out = []
        spools = self.get(pid)
        for h, need in enumerate(needs[:HEADS]):
            spool = spools[h]
            if need <= 0 or spool is None:
                continue
            left = spool["grams"]
            if left < need * SAFETY:
                same = [k + 1 for k in range(HEADS) if k != h and types and k < len(types) and types[k]
                        and h < len(types) and types[k] == types[h]]
                tip = (f" Kopf {', '.join(map(str, same))} hat dasselbe Material – der U1 wechselt beim Leerlaufen "
                       "automatisch dorthin." if same else
                       " Gleiches Filament in einen freien Kopf legen – der U1 wechselt beim Leerlaufen automatisch.")
                out.append(f"Kopf {h + 1}: braucht ≈ {need:.0f} g, auf der Rolle sind noch ≈ {left:.0f} g.{tip}")
        return out
