"""Akku-Tagebuch: one line per EcoFlow poll (every 5 min) – what the STREAM system's own AI mode did with the batteries,
next to the price of the moment – so a later evaluation can show when it charged, discharged, fed the grid or bought
expensive power while the batteries were still full.

Wish of 18.12.2026: „Kannst du eigentlich auch bei den Akkus nachverfolgen wie der ki Agent da reagiert und ob man noch
effizienter mit den Systemen arbeite könnte“. Only values MakerSlice reads anyway (no extra call to EcoFlow or Tibber);
the meter's minute record lives on pi2 (tools/meterbridge, verlauf/), this file is its battery side.

- <state dir>/akku-tagebuch/YYYY-MM-DD.csv (local date), ";"-separated, header in the first line, kept 120 days.
- Columns: zeit (local, minute), soc %, akku_w (powGetBpCms as EcoFlow sends it – sign checked against the soc), pv_w
  (raw powGetPvSum: by night it holds the other units' discharge, see ecoflow.sun_up), netz_w (powGetSysGrid), last_w,
  netzanschluss_w (gridConnectionPower), reserve/min/max soc, ki (AI schedule on), eigen (self-powered on),
  einspeisung (feedGridMode), preis_ct (Tibber, the slot's end price).
- Never raises: a full disk costs a journal line, not the polling.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger("makerslice.akkutagebuch")

DIR = "akku-tagebuch"
KEEP_DAYS = 120
COLUMNS = ("zeit", "soc", "akku_w", "pv_w", "netz_w", "last_w", "netzanschluss_w", "reserve_soc", "min_soc", "max_soc",
           "ki", "eigen", "einspeisung", "preis_ct")
# column → key in EcoFlow's answer (ecoflow.DIARY_KEYS, last part of the name)
FROM_ECOFLOW = {"soc": "cmsBattSoc", "akku_w": "powGetBpCms", "pv_w": "powGetPvSum", "netz_w": "powGetSysGrid",
                "last_w": "powGetSysLoad", "netzanschluss_w": "gridConnectionPower", "reserve_soc": "backupReverseSoc",
                "min_soc": "cmsMinDsgSoc", "max_soc": "cmsMaxChgSoc",
                "ki": "operateIntelligentScheduleModeOpen", "eigen": "operateSelfPoweredOpen",
                "einspeisung": "feedGridMode"}


def cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        return f"{v:.1f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))
    return str(v).replace(";", ",").replace("\n", " ")[:40]


class Diary:
    def __init__(self, state_dir: Path, clock: Callable[[], float] = time.time) -> None:
        self.dir = state_dir / DIR
        self.clock = clock
        self._pruned: str | None = None
        self._broken = False

    def line(self, ts: float, values: dict, price_ct: float | None) -> str:
        row = {"zeit": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"), "preis_ct": price_ct}
        for col, key in FROM_ECOFLOW.items():
            row[col] = values.get(key)
        return ";".join(cell(row.get(c)) for c in COLUMNS)

    def record(self, values: dict, price_ct: float | None) -> None:
        if not values:
            return
        now = self.clock()
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self.dir / f"{day}.csv"
            new = not path.exists()
            with path.open("a", encoding="utf-8") as f:
                if new:
                    f.write(";".join(COLUMNS) + "\n")
                f.write(self.line(now, values, price_ct) + "\n")
            if self._pruned != day:
                self._prune(now)
                self._pruned = day
            self._broken = False
        except OSError as e:
            if not self._broken:
                log.warning("Akku-Tagebuch nicht schreibbar: %s", e)
            self._broken = True

    def _prune(self, now: float) -> None:
        cut = (datetime.fromtimestamp(now) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        for p in self.dir.glob("????-??-??.csv"):
            if p.stem < cut:
                p.unlink(missing_ok=True)

    def days(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("????-??-??.csv")) if self.dir.exists() else []
