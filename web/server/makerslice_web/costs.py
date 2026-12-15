"""Print costs (API.md 5.6): material (grams per head × the head's euro per kg, spools.py) + electricity (print hours ×
the printer's average draw while printing × euro per kWh). Planned costs use the slicer's time, finished prints the
real time the printer was busy (heat-up and pauses included). costs.json in the state dir (0600): the settings and the
last 1000 finished prints (oldest dropped) – the printer history shows each print's cost and the sum of this and last
month."""
from __future__ import annotations

import contextlib
import json
import logging
import math
import time
from datetime import datetime
from pathlib import Path

from .store import write_atomic

log = logging.getLogger("makerslice.costs")

# Average draw while printing (heated bed, nozzles, fans, electronics) – a Richtwert until the user enters what a
# plug-in meter shows. The U1 heats four nozzles and a large bed, the Bambus are frugal.
WATTS = {"snapmakerU1": 150, "kobraS1": 120}
WATTS_BAMBU = 110
WATTS_OTHER = 120
KWH_PRICE = 0.35                 # euro per kWh, German household price 2026
WATTS_RANGE = (10, 2000)
KWH_PRICE_RANGE = (0.01, 2.0)
MAX_ENTRIES = 1000
MATCH_SECONDS = 900              # a history row and a logged print belong together within 15 min
DUPLICATE_SECONDS = 600          # the same end noticed twice (state flapping) – a reprint of the same file is not
STATUS = {"complete": "completed", "cancelled": "cancelled", "error": "error"}
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November",
          "Dezember")


def default_watts(model: str | None) -> int:
    if model in WATTS:
        return WATTS[model]
    return WATTS_BAMBU if (model or "").startswith("bambu") else WATTS_OTHER


def check_number(value, lo: float, hi: float) -> bool:
    """A JSON number (not a bool) within lo…hi."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and lo <= value <= hi


def _entry_ok(e) -> bool:
    """A logged print from costs.json that the history and the sums can use (a hand-edited file never breaks them)."""
    return (isinstance(e, dict) and isinstance(e.get("file"), str) and check_number(e.get("end"), 0, 4e9)
            and all(e.get(k) is None or check_number(e[k], 0, 1e7) for k in ("total", "material", "electricity", "kWh",
                                                                            "seconds")))


def euro(v: float) -> str:
    return f"{v:.2f}".replace(".", ",") + " €"


def price_text(p: float) -> str:
    """Euro per kWh with 2 to 4 digits: 0.35 → „0,35“, 0.3215 → „0,3215“."""
    s = f"{p:.4f}"
    while s.endswith("0") and len(s.split(".")[1]) > 2:
        s = s[:-1]
    return s.replace(".", ",")


def describe(c: dict) -> str:
    """„1,86 € (Material 1,49 € + Strom 0,37 €)“ for a breakdown or a logged print."""
    parts = " + ".join(x for x in (f"Material {euro(c['material'])}" if c.get("material") is not None else None,
                                   f"Strom {euro(c['electricity'])}" if c.get("electricity") is not None else None) if x)
    return euro(c["total"]) + (f" ({parts})" if parts else "")


def breakdown(material: float | None, seconds: float | None, watts: float, kwh_price: float,
              parts: int | None = None) -> dict | None:
    """{"total", "material", "electricity", "kWh", "watts", "kwhPrice", "hours"} in euro (2 digits; the total is the
    sum of the rounded parts, so the page adds up). "parts"/"perPart" only for more than one object on the plate.
    None when neither the material nor the print time is known."""
    known_time = isinstance(seconds, (int, float)) and seconds > 0
    if material is None and not known_time:
        return None
    mat = round(material, 2) if material is not None else None
    kwh = seconds / 3600 * watts / 1000 if known_time else None
    elec = round(kwh * kwh_price, 2) if kwh is not None else None
    total = round((mat or 0.0) + (elec or 0.0), 2)
    out = {"total": total, "material": mat, "electricity": elec, "kWh": round(kwh, 3) if kwh is not None else None,
           "watts": watts, "kwhPrice": kwh_price, "hours": round(seconds / 3600, 2) if known_time else None}
    if isinstance(parts, int) and parts > 1:
        out["parts"] = parts
        out["perPart"] = round(total / parts, 2)
    return out


class CostStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.kwh_price: float | None = None          # None = Richtwert KWH_PRICE
        self.watts: dict[str, float] = {}           # printer id -> average watts while printing (else Richtwert)
        self.entries: list[dict] = []               # finished prints, oldest first
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                p, w, entries = raw.get("kwhPrice"), raw.get("watts"), raw.get("entries")
                self.kwh_price = float(p) if check_number(p, *KWH_PRICE_RANGE) else None
                self.watts = {k: float(v) for k, v in w.items()
                              if isinstance(k, str) and check_number(v, *WATTS_RANGE)} if isinstance(w, dict) else {}
                self.entries = [e for e in entries if _entry_ok(e)][-MAX_ENTRIES:] if isinstance(entries, list) else []

    def _save(self) -> None:
        try:
            write_atomic(self.path, json.dumps({"version": 1, "kwhPrice": self.kwh_price, "watts": self.watts,
                                                "entries": self.entries}, ensure_ascii=False).encode())
        except OSError as e:
            log.warning("costs.json nicht gespeichert: %s", e)

    # --- settings ------------------------------------------------------------------------------------------------------
    def price(self) -> float:
        return self.kwh_price if self.kwh_price is not None else KWH_PRICE

    def watts_for(self, pid: str | None, model: str | None) -> float:
        w = self.watts.get(pid) if pid else None
        return w if w is not None else float(default_watts(model))

    def settings(self, pid: str | None, model: str | None) -> dict:
        """PrinterState.costs: what the cost of this printer's prints is calculated with (…Default: the Richtwert is
        used, …Typical: the Richtwert)."""
        return {"watts": self.watts_for(pid, model), "wattsDefault": not (pid and pid in self.watts),
                "wattsTypical": default_watts(model), "kwhPrice": self.price(),
                "kwhPriceDefault": self.kwh_price is None, "kwhPriceTypical": KWH_PRICE}

    def set_kwh_price(self, price: float | None) -> None:
        self.kwh_price = None if price is None else round(float(price), 4)
        self._save()

    def set_watts(self, pid: str, watts: float | None) -> None:
        if watts is None:
            self.watts.pop(pid, None)
        else:
            self.watts[pid] = round(float(watts), 1)
        self._save()

    def estimate(self, pid: str | None, model: str | None, material: float | None, seconds: float | None,
                 parts: int | None = None) -> dict | None:
        """Planned cost of a print (slicer time) on this printer, or on a printer of this model when none is chosen."""
        return breakdown(material, seconds, self.watts_for(pid, model), self.price(), parts)

    # --- log of finished prints ------------------------------------------------------------------------------------------
    def record(self, pid: str, model: str | None, file: str, state: str, seconds: float | None,
               grams: list[float] | None, material: float | None, key: str | None = None,
               now: float | None = None) -> dict | None:
        """A print ended (complete / cancelled / error) at `now`: its cost with the real print time. The same end
        (key, minutes apart) only once – a reprint of the same file is a print of its own. None when nothing is known
        (no grams, no time) or it cost less than a cent (cancelled during heat-up)."""
        now = time.time() if now is None else now
        if key and any(e.get("key") == key and e.get("printerId") == pid and abs(now - e["end"]) < DUPLICATE_SECONDS
                       for e in self.entries[-20:]):
            return None
        secs = max(0.0, float(seconds or 0.0))
        b = breakdown(material, secs, self.watts_for(pid, model), self.price())
        if b is None or b["total"] < 0.01:
            return None
        entry = {"printerId": pid, "file": file[:255], "start": round(now - secs), "end": round(now),
                 "status": STATUS.get(state, state), "seconds": round(secs),
                 "grams": [round(max(0.0, g), 1) for g in grams[:4]] if grams else None,
                 "material": b["material"], "kWh": b["kWh"], "electricity": b["electricity"], "total": b["total"],
                 "key": key}
        self.entries.append(entry)
        del self.entries[:-MAX_ENTRIES]
        self._save()
        return entry

    @staticmethod
    def public(e: dict) -> dict:
        return {k: e.get(k) for k in ("total", "material", "electricity", "kWh", "grams", "seconds", "status")}

    def attach(self, pid: str, jobs: list[dict]) -> None:
        """Puts the logged cost on the printer's history rows (job.cost, else None): same file and the printer's end
        time within 15 min of the logged end (the hub notices the end a poll later). Nearest pairs first, each logged
        print on one row; a running row (no end yet) has no cost."""
        by_file: dict[str, list[dict]] = {}
        for e in self.entries:
            if e.get("printerId") == pid:
                by_file.setdefault(e["file"], []).append(e)
        pairs = []
        for i, j in enumerate(jobs):
            j["cost"] = None
            end = j.get("end")
            for e in by_file.get(j.get("file"), []) if isinstance(end, (int, float)) and end > 0 else []:
                d = abs(end - e["end"])
                if d <= MATCH_SECONDS:
                    pairs.append((d, i, id(e), e))
        rows, used = set(), set()
        for _, i, eid, e in sorted(pairs, key=lambda p: p[0]):
            if i not in rows and eid not in used:
                rows.add(i)
                used.add(eid)
                jobs[i]["cost"] = self.public(e)

    def summary(self, pid: str | None = None, now: float | None = None) -> dict:
        """{"month": this month, "previous": last month} – each {"label", "year", "month", "count", "total", "material",
        "electricity", "kWh"} (local time of the hub; one printer or all)."""
        t = datetime.fromtimestamp(time.time() if now is None else now)
        y, m = t.year, t.month
        py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
        sums = {(y, m): [0, 0.0, 0.0, 0.0, 0.0], (py, pm): [0, 0.0, 0.0, 0.0, 0.0]}
        for e in self.entries:
            if pid is not None and e.get("printerId") != pid:
                continue
            d = datetime.fromtimestamp(e["end"])
            s = sums.get((d.year, d.month))
            if s is None:
                continue
            s[0] += 1
            s[1] += e.get("total") or 0.0
            s[2] += e.get("material") or 0.0
            s[3] += e.get("electricity") or 0.0
            s[4] += e.get("kWh") or 0.0

        def block(year: int, month: int) -> dict:
            n, total, mat, elec, kwh = sums[(year, month)]
            return {"label": MONTHS[month - 1], "year": year, "month": month, "count": n, "total": round(total, 2),
                    "material": round(mat, 2), "electricity": round(elec, 2), "kWh": round(kwh, 2)}
        return {"month": block(y, m), "previous": block(py, pm)}
