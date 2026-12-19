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
# Euro per kg when the user set no price for a head (typical German online prices 2026).
PRICE_PER_KG = {"PLA": 20.0, "PETG": 20.0, "ASA": 25.0, "ABS": 22.0, "TPU": 30.0, "PA": 45.0, "PC": 40.0}


def default_price(material: str | None) -> float:
    t = (material or "").upper()
    if "GLOW" in t:
        return 35.0
    return next((v for k, v in PRICE_PER_KG.items() if t.startswith(k)), 25.0)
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


def materials_from_header(path: Path) -> list[str] | None:
    """Filament type per extruder of a sliced G-code ("; filament_type = PETG;PETG;PETG;PLA")."""
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262144))
            tail = f.read()
    except OSError:
        return None
    for chunk in (head, tail):
        m = re.search(rb"^; filament_type = ([^\n]+)$", chunk, re.M)
        if m:
            return [t.strip() for t in m.group(1).decode("utf-8", "replace").split(";")][:HEADS]
    return None


def check_head_map(raw, used: set[int] | None = None) -> list[int] | None:
    """A head map from the page: [physical head for file head 0, 1, 2, 3] – identity when None. Two file heads that
    print must not land on the same physical head. Raises ValueError with a German message."""
    if raw is None:
        return None
    if not isinstance(raw, list) or not 1 <= len(raw) <= HEADS or any(
            not isinstance(h, int) or isinstance(h, bool) or not 0 <= h < HEADS for h in raw):
        raise ValueError("Ungültige Zuordnung der Köpfe.")
    full = list(raw) + list(range(len(raw), HEADS))
    active = sorted(used) if used else list(range(HEADS))
    targets = [full[i] for i in active if i < HEADS]
    if len(set(targets)) != len(targets):
        raise ValueError("Zwei Köpfe der Datei können nicht auf dieselbe Spule.")
    return None if full == list(range(HEADS)) else full


class SpoolStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, dict]] = {}      # printer id -> head ("0".."3") -> {grams, setAt, used}
        self.counted: dict[str, str] = {}               # printer id -> key of the last print taken off (no double count)
        # printer id -> the print running now: {file, grams per file tool, last progress, used per head, map, empty}
        self.running: dict[str, dict] = {}
        self._saved_at = 0.0
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = {k: v for k, v in (raw.get("printers") or {}).items() if isinstance(v, dict)}
                self.counted = {k: v for k, v in (raw.get("counted") or {}).items() if isinstance(v, str)}
                self.running = {k: v for k, v in (raw.get("running") or {}).items()
                                if isinstance(v, dict) and isinstance(v.get("heads"), list) and len(v["heads"]) == HEADS}

    def _save(self) -> None:
        self._saved_at = time.monotonic()
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".spools.json.tmp")
            tmp.write_text(json.dumps({"printers": self.data, "counted": self.counted, "running": self.running}))
            tmp.replace(self.path)

    # --- the print running now (Snapmaker U1: the printer says which head prints which file tool) -------------------
    def track(self, pid: str, file: str, grams: list[float], progress: float, head_map: list[int],
              replenished: list[int] | None) -> None:
        """Counts what the running print used per head so far: every bit of progress takes the file's grams per tool
        × that bit off the head printing the tool right now – so a spool that ran out mid-print (the U1 switches to
        another head with the same filament) is counted on the right heads. First seen mid-print (MakerSlice was
        down): what is done so far goes to the heads printing now, except what a run-out head still had on it."""
        progress = max(0.0, min(1.0, progress))
        empty = {i for i, j in enumerate(replenished or []) if i < HEADS and j != i}
        r = self.running.get(pid)
        if r is None or r.get("file") != file or progress < r.get("last", 0.0) - 0.02:
            heads = [0.0] * HEADS
            for t, g in enumerate(grams[:HEADS]):
                done = max(0.0, g) * progress
                j = head_map[t]
                for i in sorted(empty):
                    if replenished[i] == j and done > 0:
                        sp = self.data.get(pid, {}).get(str(i))
                        take = min(done, sp["grams"]) if sp and sp.get("grams") is not None else 0.0
                        heads[i] += take
                        done -= take
                heads[j] += done
            self.running[pid] = {"file": file, "grams": [max(0.0, g) for g in grams[:HEADS]], "last": progress,
                                 "heads": heads, "map": list(head_map), "empty": sorted(empty)}
            self._save()
            return
        moved = r["map"] != list(head_map) or set(r["empty"]) != (set(r["empty"]) | empty)
        dp = progress - r["last"]
        if dp > 0:
            for t, g in enumerate(r["grams"]):
                r["heads"][head_map[t]] += g * dp
            r["last"] = progress
        r["map"], r["empty"] = list(head_map), sorted(set(r["empty"]) | empty)
        if moved or time.monotonic() - self._saved_at > 60:
            self._save()

    def live(self, pid: str) -> dict | None:
        """{"used": grams per head the running print took so far, "empty": heads whose spool ran out} or None."""
        r = self.running.get(pid)
        return {"used": [round(x, 1) for x in r["heads"]], "empty": r["empty"]} if r else None

    def finish(self, pid: str, file: str, complete: bool) -> tuple[list[float], list[int]] | None:
        """The running print ended: (grams per head it used, heads that ran empty) – None when it was not tracked."""
        r = self.running.pop(pid, None)
        if r is None or r.get("file") != file:
            if r is not None:
                self._save()
            return None
        used = list(r["heads"])
        if complete and r["last"] < 1.0:        # the last polls before "complete" may miss a few per mille
            for t, g in enumerate(r["grams"]):
                used[r["map"][t]] += g * (1.0 - r["last"])
        self._save()
        return used, list(r["empty"])

    def get(self, pid: str) -> list[dict | None]:
        """Per head: {"grams": left, "setAt": when the spool was set, "used": taken off since} or None (unknown)."""
        heads = self.data.get(pid, {})
        prices = heads.get("prices") or {}
        out = []
        for h in range(HEADS):
            sp = heads.get(str(h))
            out.append({**sp, "price": prices.get(str(h))} if sp else ({"price": prices[str(h)], "grams": None}
                                                                         if str(h) in prices else None))
        return out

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

    def set_price(self, pid: str, head: int, price: float | None) -> None:
        """Euro per kg of the roll on a head (kept with the head, also when the fill level is not counted)."""
        prices = self.data.setdefault(pid, {}).setdefault("prices", {})
        if price is None:
            prices.pop(str(head), None)
        else:
            prices[str(head)] = round(float(price), 2)
        self._save()

    def price(self, pid: str, head: int, material: str | None) -> float:
        p = (self.data.get(pid, {}).get("prices") or {}).get(str(head))
        return float(p) if p else default_price(material)

    def cost(self, pid: str | None, grams: list[float] | None, materials: list[str | None]) -> float | None:
        """Material cost of a print in euro (grams per head × price per kg of that head)."""
        if not grams or not any(g > 0 for g in grams):
            return None
        total = sum(g / 1000 * (self.price(pid, h, materials[h] if h < len(materials) else None) if pid
                                else default_price(materials[h] if h < len(materials) else None))
                    for h, g in enumerate(grams) if g > 0)
        return round(total, 2)

    def take(self, pid: str, key: str, grams: list[float], fraction: float,
             empty: list[int] | tuple = ()) -> list[tuple[int, float, float]]:
        """Takes a finished print off the spools it used: [(head, used, left)]. The same print (key) only once. A head
        in `empty` ran out during the print: it used all it had, whatever the count says."""
        if self.counted.get(pid) == key:
            return []
        self.counted[pid] = key
        out = []
        heads = self.data.get(pid, {})
        for h in range(HEADS):
            g = grams[h] if h < len(grams) else 0.0
            spool = heads.get(str(h))
            used = round(max(0.0, g) * max(0.0, min(1.0, fraction)), 1)
            if spool is not None and h in empty:
                used = spool["grams"]
            if spool is None or used <= 0:
                continue
            spool["grams"] = round(max(0.0, spool["grams"] - used), 1)
            spool["used"] = round(spool.get("used", 0.0) + used, 1)
            out.append((h, used, spool["grams"]))
        self._save()
        return out

    def warnings(self, pid: str, needs: list[float] | None, types: list[str | None] | None = None,
                 single: bool = False) -> list[str]:
        """Plain-language warnings for a print that needs `needs` grams per head; [] when every known spool is enough.
        A head without a known fill level never warns (we do not know). single: one spool, no head to switch to
        (Kobra S1 with Rinkhals)."""
        if not needs:
            return []
        out = []
        spools = self.get(pid)
        if single:
            need, spool = sum(max(0.0, g) for g in needs), spools[0]
            if need > 0 and spool is not None and spool.get("grams") is not None and spool["grams"] < need * SAFETY:
                out.append(f"Braucht ≈ {need:.0f} g, auf der Rolle sind noch ≈ {spool['grams']:.0f} g – vor dem Start "
                           "eine neue Rolle einlegen.")
            return out
        for h, need in enumerate(needs[:HEADS]):
            spool = spools[h]
            if need <= 0 or spool is None or spool.get("grams") is None:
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
