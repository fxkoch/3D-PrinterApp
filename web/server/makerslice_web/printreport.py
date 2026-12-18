"""Where a print's electricity came from, what it cost, its CO₂ – and the short report at the end of every print
(API.md 25).

Wishes of 16.12.2026:
- „Der Strom kostet mich jetzt grad 30 Cent und später 28,4 Cent inklusive netzendgelte. Packe das mal mit drauf und gib
  mir am Ende jeden Drucks eine Übersicht mit Kostenaufschlüsselung etc. aus“
- „Ich möchte auch den Anteil an solarstrom oder aus in Batterien zwischengespeicherten solarstrom separiert aufgelistet
  haben. Inklusive co2 Abdruck. Gerne als kurzer Bericht nach Auftragsende“

Pure functions on watts, kWh and epoch seconds, and EnergyBook – what is kept in print_energy.json in the state dir:

- Battery mix (battery_sample, every EcoFlow value, printing or not): kWh counted into the battery from the sun and
  from the grid; a discharge takes both out in proportion. Its share of sun is what a print's battery energy is made
  of; with nothing counted yet (or all of it used up) the origin is unknown.
- A running print (sample, every poll): the printer's watts (cost setting) × the time since the last sample, split
  like the house load right now (sources) and booked per 15-min slot: [sun, battery, battery from sun, battery from
  grid, grid]. A gap over MAX_GAP is not filled in. Kept under "printer|start" so a restart of MakerSlice during the
  print goes on with it (same printer and file, start within 15 min).
- At the print end (end → settle): scaled to the kWh of the cost book (print time × watts, so a gap or a late start of
  the sampling counts like the sampled average), every slot's grid kWh priced with that slot's end price and CO₂;
  battery energy from the grid (and of unknown origin) at the print's average grid price and CO₂, battery energy from
  the sun and the sun itself at 0.
- The report (build): a few lines, the same text for netzpi, the event log and the history row. Each report is kept
  (the last MAX_REPORTS) and marks its print as reported – the same end is never reported twice, also after a restart;
  an end whose report was cut off by a restart is reported on the next start (EnergyBook.pending).
"""
from __future__ import annotations

import contextlib
import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .costs import cents, euro
from .store import write_atomic

log = logging.getLogger("makerslice.printreport")

SLOT = 900                      # 15 min, the price grid
MAX_GAP = 300.0                 # a longer gap between two samples is not filled in (the end scales to the cost book)
BATTERY_GAP = 900.0             # the same for two EcoFlow values (asked every 5 min, ecoflow.POLL): one may be missing
MATCH_START = 900.0             # a running print after a restart: same file, start within 15 min
STALE = 48 * 3600.0             # a running record without a sample for 2 days: dropped
DUPLICATE_SECONDS = 600.0       # the same end noticed twice (state flapping, a restart): one report
SAVE_PRINTING = 60.0            # print_energy.json at most every minute while a print runs …
SAVE_IDLE = 900.0               # … and every 15 min for the battery mix alone
MAX_REPORTS = 200
SAME_END_SECONDS = 120.0        # … with the same state: the same print end
EPS = 1e-9

# Material CO₂ (cradle to gate, kg CO₂e per kg filament) – rough estimates from published LCA data of the polymers,
# not measured for any brand: PETG 3.4, PLA 2.0, PLA with glow pigment (strontium aluminate) 2.5, anything else 3.0.
MATERIAL_CO2 = {"PETG": 3.4, "PLA": 2.0, "PLA-Glow": 2.5}
MATERIAL_CO2_OTHER = 3.0

TITLES = {"complete": ("✅", "Fertig"), "cancelled": ("⛔", "Abgebrochen"), "error": ("⚠️", "Fehler")}

# One slot cell: kWh from [sun, battery, battery that came from the sun, battery that came from the grid, grid]; the
# battery energy of unknown origin is battery − both.
SUN, BAT, BAT_SUN, BAT_GRID, GRID = range(5)

PriceOf = Callable[[int], "tuple[float, bool]"]     # slot → (ct/kWh the owner pays, from the spot price)
Co2Of = Callable[[int], "tuple[float, bool]"]       # slot → (g CO₂e/kWh of the grid, measured)


# --- the house right now -------------------------------------------------------------------------------------------

def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def sources(load_w, solar_w, grid_w) -> tuple[float, float, float] | None:
    """Shares (sun, battery, grid) of the house load right now, summing to 1 – the printer is part of that load and
    gets the same mix. EcoFlow: solarW, gridW (+ = drawn from the grid, the STREAM's sign: at night grid = load),
    loadW. The battery's output is derived from the balance, B = max(0, L − G − S), so the unknown sign of the
    battery power key does not matter. The sun covers the load first, then the battery, the grid the rest; with
    consistent values this is the proportional split min(S, L)/L, B/L, G/L. Without a load (≤ 0) None (= all grid);
    without a grid value the rest counts as grid."""
    load, solar, grid = _num(load_w), _num(solar_w), _num(grid_w)
    if load is None or load <= 0:
        return None
    sun = min(max(0.0, solar or 0.0), load)
    rest = load - sun
    if grid is None:
        return sun / load, 0.0, rest / load
    battery = min(max(0.0, load - grid - (solar or 0.0)), rest)
    return sun / load, battery / load, (rest - battery) / load


def charging(load_w, solar_w, grid_w) -> tuple[float, float, float] | None:
    """(W into the battery from the sun, W into it from the grid, W out of it) right now; None without load or grid.
    Charge C = max(0, S + G − L): the sun's surplus over the load first (max(0, S − L)), grid drawn beyond the load the
    rest – the battery charging from the grid at cheap hours (EcoFlow's intelligent schedule). Out: max(0, L − G − S)."""
    load, solar, grid = _num(load_w), _num(solar_w), _num(grid_w)
    if load is None or grid is None:
        return None
    load, solar = max(0.0, load), max(0.0, solar or 0.0)
    charge = max(0.0, solar + grid - load)
    from_sun = min(max(0.0, solar - load), charge)
    return from_sun, charge - from_sun, max(0.0, load - grid - solar)


def pieces(t0: float, t1: float) -> list[tuple[int, float]]:
    """[t0, t1) cut at the 15-min slots: [(slot start, seconds)]."""
    out = []
    s = int(t0) // SLOT * SLOT
    while s < t1:
        share = min(t1, s + SLOT) - max(t0, s)
        if share > 0:
            out.append((s, share))
        s += SLOT
    return out


# --- material ------------------------------------------------------------------------------------------------------

def material_factor(material: str | None, sub: str | None = None) -> float:
    """kg CO₂e per kg filament (MATERIAL_CO2) for a head's material ("PLA" + sub type "Glow" counts as PLA-Glow)."""
    t, st = (material or "").upper(), (sub or "").upper()
    if "GLOW" in t or "GLOW" in st:
        return MATERIAL_CO2["PLA-Glow"]
    if t.startswith("PETG"):
        return MATERIAL_CO2["PETG"]
    if t.startswith("PLA"):
        return MATERIAL_CO2["PLA"]
    return MATERIAL_CO2_OTHER


def material_co2(grams: list[float] | None, materials: list[tuple[str | None, str | None] | None]) -> float | None:
    """g CO₂e of the filament a print used: grams per head × that head's factor; None without grams."""
    if not grams or not any(g > 0 for g in grams):
        return None
    total = 0.0
    for h, g in enumerate(grams):
        if g > 0:
            m = materials[h] if h < len(materials) and materials[h] else (None, None)
            total += g * material_factor(*m)
    return total


# --- the settlement ------------------------------------------------------------------------------------------------

def _spread(kwh: float, start: float, end: float) -> dict[str, list[float]]:
    """No samples: the cost book's kWh over [start, end] as grid (without EcoFlow data a print counts as grid)."""
    parts = pieces(start, end) if end > start else [(int(end) // SLOT * SLOT, 1.0)]
    total = sum(s for _, s in parts)
    return {str(slot): [0.0, 0.0, 0.0, 0.0, kwh * s / total] for slot, s in parts}


def settle(rec: dict | None, kwh_total: float | None, start: float, end: float, price_of: PriceOf,
           co2_of: Co2Of, tibber_of: Callable[[int], bool] | None = None) -> dict | None:
    """A print's electricity: {"kWh", "sun", "battery", "batterySun", "batteryGrid", "batteryUnknown", "grid",
    "batteryShare" (sun share of the battery energy, None when unknown), "eco" (EcoFlow values were there),
    "costCt", "avgCt" (ct/kWh the bought electricity cost on average), "spot" (priced with spot prices),
    "tibber" (most of it priced with Tibber's own prices, API.md 26), "sunSavedCt" (what the sun's kWh – direct and
    through the battery – would have cost from the grid in their quarter hours),
    "co2G", "avgCo2" (g/kWh of the grid on average), "co2Measured"} – None when nothing is known.
    kwh_total: the cost book's kWh (print time × watts), the sampled slots are scaled to it. tibber_of(slot): the
    slot's price is Tibber's own, not the estimate from the spot price."""
    slots = {k: list(v) for k, v in ((rec or {}).get("slots") or {}).items()}
    sampled = sum(sum(c[i] for i in (SUN, BAT, GRID)) for c in slots.values())
    if sampled > EPS:
        f = kwh_total / sampled if kwh_total and kwh_total > 0 else 1.0
    elif kwh_total and kwh_total > 0:
        slots, f = _spread(kwh_total, start, end), 1.0
    else:
        return None
    sums = [0.0] * 5
    grid_cost = grid_co2 = 0.0
    all_cost = all_co2 = 0.0                       # every kWh at the grid's price / CO₂: the averages without grid
    spot_kwh = measured_kwh = tibber_kwh = 0.0
    total = sun_saved = 0.0
    for key, cell in slots.items():
        slot = int(key)
        cell = [x * f for x in cell]
        for i in range(5):
            sums[i] += cell[i]
        here = cell[SUN] + cell[BAT] + cell[GRID]
        total += here
        price, spot = price_of(slot)
        g, measured = co2_of(slot)
        grid_cost += cell[GRID] * price
        grid_co2 += cell[GRID] * g
        sun_saved += (cell[SUN] + cell[BAT_SUN]) * price
        all_cost += here * price
        all_co2 += here * g
        spot_kwh += here if spot else 0.0
        tibber_kwh += here if tibber_of is not None and tibber_of(slot) else 0.0
        measured_kwh += here if measured else 0.0
    if total <= EPS:
        return None
    grid = sums[GRID]
    avg_ct = grid_cost / grid if grid > EPS else all_cost / total
    avg_co2 = grid_co2 / grid if grid > EPS else all_co2 / total
    battery = sums[BAT]
    unknown = max(0.0, battery - sums[BAT_SUN] - sums[BAT_GRID])
    from_grid = sums[BAT_GRID] + unknown           # bought electricity that went through the battery
    known = sums[BAT_SUN] + sums[BAT_GRID]
    return {"kWh": total, "sun": sums[SUN], "battery": battery, "batterySun": sums[BAT_SUN],
            "batteryGrid": sums[BAT_GRID], "batteryUnknown": unknown, "grid": grid,
            "batteryShare": sums[BAT_SUN] / battery if battery > EPS and known > EPS else None,
            "eco": bool((rec or {}).get("eco")),
            "costCt": grid_cost + from_grid * avg_ct, "avgCt": avg_ct, "spot": spot_kwh >= total / 2,
            "tibber": tibber_kwh >= total / 2, "sunSavedCt": sun_saved,
            "co2G": grid_co2 + from_grid * avg_co2, "avgCo2": avg_co2, "co2Measured": measured_kwh >= total / 2}


# --- the report ----------------------------------------------------------------------------------------------------

def _de(v: float, digits: int) -> str:
    return f"{v:.{digits}f}".replace(".", ",")


def clock(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.hour}:{d.minute:02d}"


def duration(seconds: float) -> str:
    """„10 h 34 min“, „2 h“, „45 min“."""
    s = int(round(seconds or 0))
    h, m = s // 3600, (s % 3600) // 60
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{max(1, m)} min"


def mass(g: float) -> str:
    """CO₂: whole grams under 1 kg, else kg with one decimal: „850 g“, „1,4 kg“."""
    return f"{round(g)} g" if g < 999.5 else f"{_de(g / 1000, 1)} kg"


def display_name(file: str) -> str:
    """„Platte 1/Nacht_8Paare.gcode“ → „Nacht_8Paare“."""
    name = (file or "?").replace("\\", "/").rsplit("/", 1)[-1]
    return name[:-6] if name.lower().endswith(".gcode") else name


def build(*, printer: str, printer_id: str, file: str, state: str, start: float, end: float, seconds: float | None,
          slicer: float | None = None, split: dict | None = None, cost: dict | None = None, parts: int | None = None,
          material_g: float | None = None, hints: list[str] | None = None, kinds: list[dict] | None = None) -> dict:
    """The short report: {"printerId", "printer", "file", "state", "start", "end", "title", "lines", "text"} – lines
    without data are left out, never an empty line. cost: the cost book entry; hints: the Vorab-Check (None =
    unknown, [] = none); kinds: what a piece of every kind cost (partcosts.split, API.md 25.6) – with two kinds or more
    a line of its own instead of „je Teil“, and kept as "kinds" in the report."""
    from .partcosts import line as kinds_line
    per_kind = kinds_line(kinds) if cost is not None and cost.get("total") is not None else None
    icon, word = TITLES.get(state, ("ℹ️", "Beendet"))
    title = f"{icon} {word}: {display_name(file)}"
    lines = [title]
    secs = max(0.0, float(seconds or 0.0))
    when = f"{clock(start)}–{clock(end)} · {duration(secs)}" if secs > 0 else f"Ende {clock(end)}"
    if slicer and slicer > 0:
        when += f" (Slicer {duration(slicer)})"
    lines.append(when)
    if split is not None:
        digits = 1 if split["kWh"] >= 0.995 else 2

        def k(v: float) -> str:
            return _de(v, digits)
        if split["eco"]:
            share = split["batteryShare"]
            bat = f"Akku {k(split['battery'])}" + (f" (~{round(share * 20) * 5} % Sonne)" if share is not None else "")
            saved = cents((split.get("sunSavedCt") or 0.0) / 100)
            lines.append(f"Strom {k(split['kWh'])} kWh: Netz {k(split['grid'])} · {bat} · "
                         f"Sonne direkt {k(split['sun'])} kWh" + (f" · durch Sonne gespart {euro(saved)}" if saved >= 0.01 else ""))
        else:
            lines.append(f"Strom {k(split['kWh'])} kWh: Netz {k(split['kWh'])} kWh (ohne EcoFlow-Werte)")
    if cost is not None and cost.get("total") is not None:
        bits = []
        if cost.get("material") is not None:
            bits.append(f"Material {euro(cost['material'])}")
        if cost.get("electricity") is not None:
            # Tibber's own prices for most of it; else estimated from the spot price (nothing said) or the fixed price
            fixed = ("" if split is None else ", Tibber" if split.get("tibber") else "" if split["spot"]
                     else ", fester Preis")
            avg = f" (Ø {_de(split['avgCt'], 1)} ct/kWh{fixed})" if split is not None else ""
            bits.append(f"Strom {euro(cost['electricity'])}{avg}")
        if cost.get("machine") is not None:
            bits.append(f"Maschine {euro(cost['machine'])}")
        if parts and parts > 1 and per_kind is None:
            bits.append(f"je Teil {euro(cents(cost['total'] / parts))} ({parts} Teile)")
        lines.append(f"Kosten {euro(cost['total'])}" + (f": {' · '.join(bits)}" if bits else ""))
        if per_kind is not None:
            lines.append(per_kind)
    elec_g = split["co2G"] if split is not None else None
    if elec_g is not None or material_g is not None:
        bits = []
        if elec_g is not None:
            rough = "" if split["co2Measured"] else ", Richtwert"
            bits.append(f"Strom {mass(elec_g)} (Netz Ø {round(split['avgCo2'])} g/kWh{rough})")
        if material_g is not None:
            bits.append(f"Material {mass(material_g)}")
        lines.append(f"CO₂ ≈ {mass((elec_g or 0.0) + (material_g or 0.0))}: {' · '.join(bits)}")
    if hints is not None:
        lines.append("Hinweise: " + (" · ".join(h.strip() for h in hints[:3] if h.strip()) or "keine"))
    lines = [ln.replace("\n", " ").strip() for ln in lines if ln and ln.strip()]
    report = {"printerId": printer_id, "printer": printer, "file": file, "state": state, "start": round(start),
              "end": round(end), "title": lines[0], "lines": lines, "text": "\n".join(lines)}
    if per_kind is not None:
        report["kinds"] = [{k: r[k] for k in ("name", "count", "material", "electricity", "machine", "total", "each")}
                           for r in kinds]
    return report


# --- the book ------------------------------------------------------------------------------------------------------

def _cell_ok(v) -> bool:
    return isinstance(v, list) and len(v) == 5 and all(_num(x) is not None for x in v)


class EnergyBook:
    """print_energy.json in the state dir (0600): {"battery": {"sun", "grid", "at"}, "prints": {"printer|start":
    record}, "reports": [report …]}. A record: {"printerId", "file", "start", "last", "slots": {slot: cell},
    "sampled", "eco", "slicer", "parts"} and, once the print ended, {"ended": {"state", "key", "fraction", "seconds",
    "end"}}."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self.battery: dict = {"sun": 0.0, "grid": 0.0, "at": None}
        self.prints: dict[str, dict] = {}
        self.reports: list[dict] = []
        self._dirty = False
        self._saved_at = 0.0
        # the reports live in their own file, written only when one is added – not every minute of a print (SD card)
        self.reports_path = path.with_name("print_reports.json")
        raw, rep = None, None
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
        with contextlib.suppress(OSError, ValueError):
            rep = json.loads(self.reports_path.read_text(encoding="utf-8"))
        old = raw.get("reports") if isinstance(raw, dict) else None       # until 16.12.2026 inside print_energy.json
        rows = rep.get("reports") if isinstance(rep, dict) else old
        self.reports = [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("file"), str)
                        and _num(r.get("end")) is not None and isinstance(r.get("lines"), list)][-MAX_REPORTS:]
        if not isinstance(raw, dict):
            return
        b = raw.get("battery")
        if isinstance(b, dict) and _num(b.get("sun")) is not None and _num(b.get("grid")) is not None:
            self.battery = {"sun": max(0.0, b["sun"]), "grid": max(0.0, b["grid"]),
                            "at": _num(b.get("at"))}
        for k, r in (raw.get("prints") or {}).items() if isinstance(raw.get("prints"), dict) else ():
            if (isinstance(k, str) and isinstance(r, dict) and isinstance(r.get("printerId"), str)
                    and isinstance(r.get("file"), str) and _num(r.get("start")) is not None
                    and _num(r.get("last")) is not None and isinstance(r.get("slots"), dict)):
                r["slots"] = {s: c for s, c in r["slots"].items() if str(s).isdigit() and _cell_ok(c)}
                self.prints[k] = r

    # --- persistence ---------------------------------------------------------------------------------------------
    def save(self) -> None:
        self._dirty = False
        self._saved_at = self.clock()
        try:
            write_atomic(self.path, json.dumps({"v": 1, "battery": self.battery, "prints": self.prints},
                                               ensure_ascii=False).encode())
        except OSError as e:
            log.warning("print_energy.json nicht gespeichert: %s", e)

    def save_reports(self) -> None:
        try:
            write_atomic(self.reports_path, json.dumps({"v": 1, "reports": self.reports}, ensure_ascii=False).encode())
        except OSError as e:
            log.warning("print_reports.json nicht gespeichert: %s", e)

    def _touch(self, now: float) -> None:
        self._dirty = True
        running = any("ended" not in r for r in self.prints.values())
        if now - self._saved_at >= (SAVE_PRINTING if running else SAVE_IDLE) or now < self._saved_at:
            self.save()

    def flush(self) -> None:
        if self._dirty:
            self.save()

    # --- the battery ---------------------------------------------------------------------------------------------
    def battery_sample(self, now: float, solar_w, grid_w, load_w) -> None:
        """An EcoFlow value: the time since the last one (at most BATTERY_GAP) charges or discharges the counted mix."""
        b = self.battery
        last, b["at"] = b.get("at"), now
        flows = charging(load_w, solar_w, grid_w)
        if last is None or flows is None or not 0 < now - last <= BATTERY_GAP:
            self._touch(now)
            return
        hours = (now - last) / 3600
        from_sun, from_grid, out = flows
        b["sun"] += from_sun * hours / 1000
        b["grid"] += from_grid * hours / 1000
        stored = b["sun"] + b["grid"]
        if out > 0 and stored > 0:
            keep = max(0.0, 1 - out * hours / 1000 / stored)
            b["sun"], b["grid"] = b["sun"] * keep, b["grid"] * keep
        if b["sun"] + b["grid"] < 1e-4:                 # used up: what is left in it is of unknown origin
            b["sun"] = b["grid"] = 0.0
        self._touch(now)

    def battery_share(self) -> float | None:
        """Share of sun in what the battery holds (as counted), None when nothing is counted."""
        total = self.battery["sun"] + self.battery["grid"]
        return self.battery["sun"] / total if total > 1e-4 else None

    # --- prints --------------------------------------------------------------------------------------------------
    def running(self, pid: str) -> tuple[str, dict] | None:
        return next(((k, r) for k, r in self.prints.items() if r["printerId"] == pid and "ended" not in r), None)

    def sample(self, pid: str, file: str, start: float, now: float, watts: float, live: dict | None,
               slicer: float | None = None, parts: int | None = None) -> None:
        """A poll of a running print: the energy since the last one (≤ MAX_GAP), split like the house load in `live`
        (EcoFlow, None = all grid), its battery part split by the battery mix, booked per 15-min slot."""
        found = self.running(pid)
        if found is not None and (found[1]["file"] != file or abs(found[1]["start"] - start) > MATCH_START):
            del self.prints[found[0]]                   # that print ended unseen (MakerSlice was off): no report
            found = None
        for k in [k for k, r in self.prints.items() if "ended" not in r and now - r["last"] > STALE]:
            del self.prints[k]
        if found is None:
            key = f"{pid}|{int(start)}"
            if key in self.prints:                      # its end is still being reported (a flapping state)
                return
            rec = {"printerId": pid, "file": file, "start": round(start), "last": now, "slots": {}, "sampled": 0.0,
                   "eco": 0.0, "slicer": None, "parts": None}
            self.prints[key] = rec
        else:
            rec = found[1]
            dt = now - rec["last"]
            if 0 < dt <= MAX_GAP:
                shares = sources(live.get("loadW"), live.get("solarW"), live.get("gridW")) if live else None
                sun, bat, grid = shares or (0.0, 0.0, 1.0)
                mix = self.battery_share()
                for slot, secs in pieces(rec["last"], now):
                    kwh = watts / 1000 * secs / 3600
                    b = kwh * bat
                    cell = rec["slots"].setdefault(str(slot), [0.0] * 5)
                    add = (kwh * sun, b, b * mix if mix is not None else 0.0,
                           b * (1 - mix) if mix is not None else 0.0, kwh * grid)
                    for i in range(5):
                        cell[i] += add[i]
                rec["sampled"] = round(rec["sampled"] + dt, 1)
                if shares is not None:
                    rec["eco"] = round(rec["eco"] + dt, 1)
            if dt > 0:
                rec["last"] = now
        if slicer and slicer > 0:
            rec["slicer"] = round(float(slicer))
        if parts:
            rec["parts"] = int(parts)
        self._touch(now)

    def end(self, pid: str, file: str, state: str, key: str, fraction: float, seconds: float, end: float) -> str:
        """The print ended (complete / cancelled / error): its record waits for the report (also over a restart).
        Without samples (started before this MakerSlice ran) an empty one. Returns the record's key."""
        found = self.running(pid)
        if found is not None and found[1]["file"] != file:
            del self.prints[found[0]]
            found = None
        if found is None:
            k = f"{pid}|{int(end - (seconds or 0))}"
            if k in self.prints:
                k += "|e"
            self.prints[k] = {"printerId": pid, "file": file, "start": round(end - (seconds or 0)), "last": end,
                              "slots": {}, "sampled": 0.0, "eco": 0.0, "slicer": None, "parts": None}
        else:
            k = found[0]
        self.prints[k]["ended"] = {"state": state, "key": key, "fraction": round(float(fraction), 4),
                                   "seconds": round(float(seconds or 0), 1), "end": round(end, 1)}
        self.save()
        return k

    def drop(self, pid: str) -> None:
        """A print vanished without an end MakerSlice can book (standby, an unknown state): no report."""
        found = self.running(pid)
        if found is not None:
            del self.prints[found[0]]
            self._touch(self.clock())

    def pending(self, pid: str) -> list[dict]:
        """Ended prints of this printer whose report is still missing (cut off by a restart)."""
        return [r for r in self.prints.values() if r["printerId"] == pid and "ended" in r]

    def take(self, pid: str, file: str, end: float) -> tuple[str, dict] | None:
        """The ended record of this end (as end() stored it)."""
        return next(((k, r) for k, r in self.prints.items() if r["printerId"] == pid and r["file"] == file
                     and "ended" in r and abs(r["ended"]["end"] - end) < 2), None)

    def was_reported(self, pid: str, file: str, end: float, state: str | None = None) -> bool:
        """The same end again (a restart, state flapping) – not another short print of the same file right after it:
        with the state given, only the same state within SAME_END_SECONDS counts."""
        if state is None:
            return any(r.get("printerId") == pid and r["file"] == file and abs(r["end"] - end) < DUPLICATE_SECONDS
                       for r in self.reports[-50:])
        return any(r.get("printerId") == pid and r["file"] == file and r.get("state") == state
                   and abs(r["end"] - end) < SAME_END_SECONDS for r in self.reports[-50:])

    def add_report(self, report: dict, record_key: str | None = None) -> None:
        """Keeps the report (history), forgets the print's record and writes at once – before anything is sent."""
        self.reports.append({k: report[k] for k in ("printerId", "printer", "file", "state", "start", "end", "title",
                                                     "lines")})
        del self.reports[:-MAX_REPORTS]
        if record_key is not None:
            self.prints.pop(record_key, None)
        self.save_reports()
        self.save()

    def forget(self, record_key: str) -> None:
        if self.prints.pop(record_key, None) is not None:
            self.save()

    def attach(self, pid: str, jobs: list[dict]) -> None:
        """job.report = {"title", "lines"} of the printer's history rows (costs.match_rows), else None."""
        from .costs import match_rows
        found = match_rows(jobs, [r for r in self.reports if r.get("printerId") == pid])
        for i, j in enumerate(jobs):
            r = found.get(i)
            j["report"] = {"title": r["title"], "lines": r["lines"]} if r else None
