"""Print costs (API.md 5.6): material (grams per head × the head's euro per kg, spools.py) + electricity (print hours ×
the printer's average draw while printing × euro per kWh), and a small calculation on top: machine (print hours × the
printer's purchase price / lifetime + wear), failed prints, labour and a markup → Selbstkosten and a Preisvorschlag.
Planned costs use the slicer's time, finished prints the real time the printer was busy (heat-up and pauses included).
costs.json in the state dir (0600): the settings, the print hours per printer (depreciation, never dropped) and the last
1000 finished prints (oldest dropped) – the printer history shows each print's cost and the sum of this and last month."""
from __future__ import annotations

import contextlib
import json
import logging
import math
import time
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .store import write_atomic

log = logging.getLogger("makerslice.costs")

# Average draw while printing (heated bed, nozzles, fans, electronics) – a Richtwert until the user enters what a
# plug-in meter shows. The U1 heats four nozzles and a large bed, the Bambus are frugal.
WATTS = {"snapmakerU1": 150, "kobraS1": 120}
WATTS_BAMBU = 110
WATTS_OTHER = 120
KWH_PRICE = 0.35                 # euro per kWh, German household price 2026
# The machine (Richtwerte): what the printer cost, paid off over its lifetime in print hours, plus wear per print hour
# (nozzles – glow is abrasive –, PEI plates, belts, fans, maintenance). U1: 899 € / 5000 h + 0.10 € ≈ 0.28 € per hour.
PURCHASE_PRICE = {"snapmakerU1": 899, "kobraS1": 400}
PURCHASE_PRICE_BAMBU = 700
PURCHASE_PRICE_OTHER = 600
LIFETIME_HOURS = 5000
WEAR_PER_HOUR = 0.10
# The calculation for all printers (Richtwerte): failed prints on material + electricity + machine, labour (setup per
# print, handling per part) and a markup on the Selbstkosten.
SCRAP_PERCENT = 10
LABOUR_PER_HOUR = 20
SETUP_MINUTES = 10
PART_MINUTES = 0.5
MARKUP_PERCENT = 30
# The dynamic tariff (Tibber, API.md 25.1): what the owner pays per kWh = spot price × (1 + VAT) + a fixed surcharge
# (grid fees, taxes, levies, Tibber's fee). Fitted on 16.12.2026: spot 12.3 ct → 30.0 ct paid, spot 11.0 ct → 28.4 ct.
SURCHARGE_CT = 15.3
VAT_PERCENT = 19

# The settings: name → (lowest, highest, digits kept). Per printer (missing = the model's Richtwert) and for the hub.
PRINTER_FIELDS = {"watts": (10, 2000, 1), "purchasePrice": (0, 20000, 2), "lifetimeHours": (100, 100000, 0),
                  "wearPerHour": (0, 5, 3)}
HUB_FIELDS = {"kwhPrice": (0.01, 2.0, 4), "scrapPercent": (0, 100, 1), "labourPerHour": (0, 200, 2),
              "setupMinutes": (0, 240, 1), "partMinutes": (0, 60, 2), "markupPercent": (0, 500, 1),
              "surchargeCt": (0, 100, 2), "vatPercent": (0, 100, 1)}
CALC_FIELDS = ("scrapPercent", "labourPerHour", "setupMinutes", "partMinutes", "markupPercent")
TYPICAL = {"kwhPrice": KWH_PRICE, "lifetimeHours": LIFETIME_HOURS, "wearPerHour": WEAR_PER_HOUR,
           "scrapPercent": SCRAP_PERCENT, "labourPerHour": LABOUR_PER_HOUR, "setupMinutes": SETUP_MINUTES,
           "partMinutes": PART_MINUTES, "markupPercent": MARKUP_PERCENT, "surchargeCt": SURCHARGE_CT,
           "vatPercent": VAT_PERCENT}
WATTS_RANGE = PRINTER_FIELDS["watts"][:2]
KWH_PRICE_RANGE = HUB_FIELDS["kwhPrice"][:2]
# PUT /api/costs: what a wrong value answers (400 invalid with the field)
ERRORS = {"watts": "Bitte 10 bis 2000 W.", "purchasePrice": "Bitte 0 bis 20.000 €.",
          "lifetimeHours": "Bitte 100 bis 100.000 Druckstunden.", "wearPerHour": "Bitte 0 bis 5 € pro Druckstunde.",
          "kwhPrice": "Bitte 0,01 bis 2 € pro kWh.", "scrapPercent": "Bitte 0 bis 100 %.",
          "labourPerHour": "Bitte 0 bis 200 € pro Stunde.", "setupMinutes": "Bitte 0 bis 240 Minuten.",
          "partMinutes": "Bitte 0 bis 60 Minuten.", "markupPercent": "Bitte 0 bis 500 %.",
          "surchargeCt": "Bitte 0 bis 100 ct pro kWh.", "vatPercent": "Bitte 0 bis 100 %."}

MAX_ENTRIES = 1000
MATCH_SECONDS = 900              # a history row and a logged print belong together within 15 min
DUPLICATE_SECONDS = 600          # the same end noticed twice (state flapping) – a reprint of the same file is not
STATUS = {"complete": "completed", "cancelled": "cancelled", "error": "error"}
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November",
          "Dezember")


def end_price(spot_ct: float, vat_percent: float = VAT_PERCENT, surcharge_ct: float = SURCHARGE_CT) -> float:
    """What a kWh costs the owner in ct: spot price × (1 + VAT) + surcharge (API.md 25.1). 12.3 ct → 29.94 ct."""
    return spot_ct * (1 + vat_percent / 100) + surcharge_ct


def default_watts(model: str | None) -> int:
    if model in WATTS:
        return WATTS[model]
    return WATTS_BAMBU if (model or "").startswith("bambu") else WATTS_OTHER


def default_purchase_price(model: str | None) -> int:
    if model in PURCHASE_PRICE:
        return PURCHASE_PRICE[model]
    return PURCHASE_PRICE_BAMBU if (model or "").startswith("bambu") else PURCHASE_PRICE_OTHER


def typical(field: str, model: str | None = None) -> float:
    """The Richtwert of a setting (per printer: of its model)."""
    if field == "watts":
        return default_watts(model)
    if field == "purchasePrice":
        return default_purchase_price(model)
    return TYPICAL[field]


def check_number(value, lo: float, hi: float) -> bool:
    """A JSON number (not a bool) within lo…hi. The range first: a JSON integer beyond float range (1 and 400 zeros)
    compares fine but would overflow in isfinite."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi
            and math.isfinite(value))


def check_field(field: str, value) -> bool:
    """A value for a setting of PRINTER_FIELDS / HUB_FIELDS within its limits (None = back to the Richtwert)."""
    lo, hi, _ = PRINTER_FIELDS.get(field) or HUB_FIELDS[field]
    return value is None or check_number(value, lo, hi)


def _entry_ok(e) -> bool:
    """A logged print from costs.json that the history and the sums can use (a hand-edited file never breaks them)."""
    return (isinstance(e, dict) and isinstance(e.get("file"), str) and check_number(e.get("end"), 0, 4e9)
            and all(e.get(k) is None or check_number(e[k], 0, 1e7) for k in ("total", "material", "electricity", "kWh",
                                                                            "seconds", "machine", "machineRate")))


CENT = Decimal("0.01")


def cents(v: float) -> float:
    """Euro on 2 digits, a half cent up as on a bill: 4.175 → 4.18 (round() gives 4.17 – the float is 4.17499…). Float
    noise below 1e-9 is dropped first, so a computed 4.1749999999 counts as 4.175."""
    return float(Decimal(f"{v:.9f}").quantize(CENT, ROUND_HALF_UP))


def euro(v: float) -> str:
    return f"{v:.2f}".replace(".", ",") + " €"


def german(s: str) -> str:
    """„1,299.5“ (Python's grouping) → „1.299,5“."""
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def number_text(v: float) -> str:
    """A German number without trailing zeros, thousands grouped: 0.5 → „0,5“, 10.0 → „10“, 1299.0 → „1.299“."""
    return german(f"{v:,.4f}".rstrip("0").rstrip("."))


def price_text(p: float) -> str:
    """Euro per kWh with 2 to 4 digits: 0.35 → „0,35“, 0.3215 → „0,3215“."""
    s = f"{p:.4f}"
    while s.endswith("0") and len(s.split(".")[1]) > 2:
        s = s[:-1]
    return s.replace(".", ",")


# What the protocol says when a setting changes („Strompreis: 0,32 €/kWh“, „Anschaffungspreis: 899 €“)
SETTING_TEXT = {
    "watts": ("Strom beim Drucken", lambda v: f"{v:.0f} W"),
    "purchasePrice": ("Anschaffungspreis", lambda v: f"{number_text(v)} €"),
    "lifetimeHours": ("Lebensdauer", lambda v: german(f"{v:,.0f}") + " Druckstunden"),
    "wearPerHour": ("Verschleiß", lambda v: f"{price_text(v)} € je Druckstunde"),   # 3 digits kept: 0,125
    "kwhPrice": ("Strompreis", lambda v: f"{price_text(v)} €/kWh"),
    "scrapPercent": ("Fehldrucke", lambda v: f"+{number_text(v)} %"),
    "labourPerHour": ("Arbeitslohn", lambda v: f"{number_text(v)} € pro Stunde"),
    "setupMinutes": ("Rüsten", lambda v: f"{number_text(v)} min je Druck"),
    "partMinutes": ("Handgriffe", lambda v: f"{number_text(v)} min je Teil"),
    "markupPercent": ("Aufschlag", lambda v: f"{number_text(v)} %"),
    "surchargeCt": ("Abgaben und Netzentgelte", lambda v: f"{number_text(v)} ct/kWh"),
    "vatPercent": ("Mehrwertsteuer auf den Börsenpreis", lambda v: f"{number_text(v)} %"),
}


def setting_text(field: str, value: float, default: bool) -> str:
    label, fmt = SETTING_TEXT[field]
    return f"{label}: {fmt(value)}" + (" (Richtwert)" if default else "")


def describe(c: dict) -> str:
    """„3,82 € (Material 1,49 € + Strom 0,37 € + Maschine 1,96 €)“ for a logged print (its total includes the machine),
    „1,86 € (Material 1,49 € + Strom 0,37 €)“ for a planned one (its total is material + electricity; the machine is
    part of the calculation next to it)."""
    machine = c.get("machine") if "selbstkosten" not in c else None
    parts = " + ".join(x for x in (f"Material {euro(c['material'])}" if c.get("material") is not None else None,
                                   f"Strom {euro(c['electricity'])}" if c.get("electricity") is not None else None,
                                   f"Maschine {euro(machine)}" if machine is not None else None) if x)
    return euro(c["total"]) + (f" ({parts})" if parts else "")


def calculation(material: float | None, electricity: float | None, seconds: float | None, machine_rate: float,
                calc: dict, parts: int | None = None) -> dict:
    """The calculation on top of material and electricity (euro, 2 digits rounded with cents(); every sum is made of
    the rounded parts, so the page adds up):
      machine      = print hours × machine_rate (purchase price / lifetime + wear per hour)
      scrap        = (material + electricity + machine) × scrapPercent
      labour       = labourPerHour × (setupMinutes + partMinutes × parts) / 60
      selbstkosten = material + electricity + machine + scrap + labour
      markup       = selbstkosten × markupPercent,  preis = selbstkosten + markup
    machine is None without a print time; scrap … preis are None unless material and print time are both known (a price
    without one of them would be too low). selbstkostenPerPart / preisPerPart only for more than one part."""
    known_time = isinstance(seconds, (int, float)) and seconds > 0
    machine = cents(seconds / 3600 * machine_rate) if known_time else None
    n = parts if isinstance(parts, int) and parts > 1 else 1
    minutes = calc["setupMinutes"] + calc["partMinutes"] * n
    out = {"machine": machine, "machineRate": round(machine_rate, 4), "scrap": None,
           "scrapPercent": calc["scrapPercent"], "labour": None, "labourMinutes": round(minutes, 2),
           "labourPerHour": calc["labourPerHour"], "selbstkosten": None, "markup": None,
           "markupPercent": calc["markupPercent"], "preis": None}
    if material is None or electricity is None or machine is None:
        return out
    base = cents(material + electricity + machine)
    scrap = cents(base * calc["scrapPercent"] / 100)
    labour = cents(calc["labourPerHour"] * minutes / 60)
    selbstkosten = cents(base + scrap + labour)
    markup = cents(selbstkosten * calc["markupPercent"] / 100)
    preis = cents(selbstkosten + markup)
    out.update(scrap=scrap, labour=labour, selbstkosten=selbstkosten, markup=markup, preis=preis)
    if n > 1:
        out["selbstkostenPerPart"] = cents(selbstkosten / n)
        out["preisPerPart"] = cents(preis / n)
    return out


def breakdown(material: float | None, seconds: float | None, watts: float, kwh_price: float,
              parts: int | None = None, machine_rate: float | None = None, calc: dict | None = None) -> dict | None:
    """{"total", "material", "electricity", "kWh", "watts", "kwhPrice", "hours"} in euro (2 digits; the total is the
    sum of the rounded parts, so the page adds up). "parts"/"perPart" only for more than one object on the plate. With
    machine_rate and calc also the calculation() fields (total and perPart stay material + electricity). None when
    neither the material nor the print time is known."""
    known_time = isinstance(seconds, (int, float)) and seconds > 0
    if material is None and not known_time:
        return None
    mat = cents(material) if material is not None else None
    kwh = seconds / 3600 * watts / 1000 if known_time else None
    elec = cents(kwh * kwh_price) if kwh is not None else None
    total = cents((mat or 0.0) + (elec or 0.0))
    out = {"total": total, "material": mat, "electricity": elec, "kWh": round(kwh, 3) if kwh is not None else None,
           "watts": watts, "kwhPrice": kwh_price, "hours": round(seconds / 3600, 2) if known_time else None}
    if isinstance(parts, int) and parts > 1:
        out["parts"] = parts
        out["perPart"] = cents(total / parts)
    if machine_rate is not None and calc is not None:
        out.update(calculation(mat, elec, seconds, machine_rate, calc, parts))
    return out


def match_rows(jobs: list[dict], entries: list[dict]) -> dict[int, dict]:
    """Which logged print ({"file", "end"}: cost book, print report) belongs to which history row of the printer:
    same file and the printer's end time within 15 min of the logged end (the hub notices the end a poll later).
    Nearest pairs first, each logged print on one row; a running row (no end yet) gets none. → {row index: entry}."""
    by_file: dict[str, list[dict]] = {}
    for e in entries:
        by_file.setdefault(e.get("file"), []).append(e)
    pairs = []
    for i, j in enumerate(jobs):
        end = j.get("end")
        for e in by_file.get(j.get("file"), []) if isinstance(end, (int, float)) and end > 0 else []:
            d = abs(end - e["end"])
            if d <= MATCH_SECONDS:
                pairs.append((d, i, id(e), e))
    out: dict[int, dict] = {}
    used: set[int] = set()
    for _, i, eid, e in sorted(pairs, key=lambda p: p[0]):
        if i not in out and eid not in used:
            used.add(eid)
            out[i] = e
    return out


class CostStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.hub_values: dict[str, float] = {}                          # HUB_FIELDS the owner set (else Richtwert)
        self.printer_values: dict[str, dict[str, float]] = {f: {} for f in PRINTER_FIELDS}   # field → printer → value
        self.busy: dict[str, float] = {}            # printer id → seconds of all its logged prints (not capped)
        self.entries: list[dict] = []               # finished prints, oldest first
        raw = None
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return
        for f, (lo, hi, _) in HUB_FIELDS.items():
            if check_number(raw.get(f), lo, hi):
                self.hub_values[f] = float(raw[f])
        for f, (lo, hi, _) in PRINTER_FIELDS.items():
            m = raw.get(f)
            if isinstance(m, dict):
                self.printer_values[f] = {k: float(v) for k, v in m.items() if isinstance(k, str) and check_number(v, lo, hi)}
        entries = raw.get("entries")
        self.entries = [e for e in entries if _entry_ok(e)][-MAX_ENTRIES:] if isinstance(entries, list) else []
        busy = raw.get("busySeconds")
        if isinstance(busy, dict):
            self.busy = {k: float(v) for k, v in busy.items() if isinstance(k, str) and check_number(v, 0, 1e10)}
        else:                                       # costs.json from before the calculation: the logged prints
            for e in self.entries:
                if isinstance(e.get("printerId"), str) and e.get("seconds"):
                    self.busy[e["printerId"]] = self.busy.get(e["printerId"], 0.0) + e["seconds"]

    def _save(self) -> None:
        try:
            write_atomic(self.path, json.dumps({"version": 2, **{f: self.hub_values.get(f) for f in HUB_FIELDS},
                                                **self.printer_values, "busySeconds": self.busy,
                                                "entries": self.entries}, ensure_ascii=False).encode())
        except OSError as e:
            log.warning("costs.json nicht gespeichert: %s", e)

    # --- settings ------------------------------------------------------------------------------------------------------
    @property
    def kwh_price(self) -> float | None:            # None = Richtwert KWH_PRICE
        return self.hub_values.get("kwhPrice")

    @property
    def watts(self) -> dict[str, float]:            # printer id → average watts while printing (else Richtwert)
        return self.printer_values["watts"]

    def value(self, field: str, pid: str | None = None, model: str | None = None) -> float:
        """A setting in use: what the owner entered, else the Richtwert (per printer: of its model)."""
        v = self.hub_values.get(field) if field in HUB_FIELDS else self.printer_values[field].get(pid) if pid else None
        return v if v is not None else float(typical(field, model))

    def price(self) -> float:
        return self.value("kwhPrice")

    def watts_for(self, pid: str | None, model: str | None) -> float:
        return self.value("watts", pid, model)

    def machine_rate(self, pid: str | None, model: str | None) -> float:
        """Euro per print hour for the machine: purchase price / lifetime + wear."""
        return (self.value("purchasePrice", pid, model) / self.value("lifetimeHours", pid, model)
                + self.value("wearPerHour", pid, model))

    def calc(self) -> dict:
        return {f: self.value(f) for f in CALC_FIELDS}

    def end_price(self, spot_ct: float | None) -> float | None:
        """ct/kWh the owner pays at this spot price (the tariff settings), None without a spot price."""
        if spot_ct is None:
            return None
        return end_price(spot_ct, self.value("vatPercent"), self.value("surchargeCt"))

    def vat_factor(self) -> float:
        return 1 + self.value("vatPercent") / 100

    def amortisation(self, pid: str | None, model: str | None) -> dict:
        """How much of the purchase price the logged print hours have paid off: hours / lifetime × price (at most all
        of it). Only the device – the wear goes into nozzles and plates."""
        hours = self.busy.get(pid, 0.0) / 3600 if pid else 0.0
        price = self.value("purchasePrice", pid, model)
        share = min(1.0, hours / self.value("lifetimeHours", pid, model))
        return {"hours": round(hours, 1), "amount": cents(price * share), "price": price,
                "percent": round(share * 100, 1)}

    def hub_settings(self) -> dict:
        """The settings for all printers: {"kwhPrice", "kwhPriceDefault", "kwhPriceTypical", "scrapPercent", …}."""
        out = {}
        for f in HUB_FIELDS:
            out.update({f: self.value(f), f + "Default": f not in self.hub_values, f + "Typical": typical(f)})
        return out

    def printer_settings(self, pid: str | None, model: str | None) -> dict:
        """One printer's settings ({"watts", "wattsDefault", "wattsTypical", "purchasePrice", …}), its machine rate
        (euro per print hour) and its amortisation."""
        out = {}
        for f in PRINTER_FIELDS:
            out.update({f: self.value(f, pid, model), f + "Default": not (pid and pid in self.printer_values[f]),
                        f + "Typical": typical(f, model)})
        out["machineRate"] = round(self.machine_rate(pid, model), 4)
        out["amortisation"] = self.amortisation(pid, model)
        return out

    def settings(self, pid: str | None, model: str | None) -> dict:
        """PrinterState.costs: what the cost of this printer's prints is calculated with (…Default: the Richtwert is
        used, …Typical: the Richtwert)."""
        return {**self.printer_settings(pid, model), **self.hub_settings()}

    def update(self, values: dict, pid: str | None = None) -> None:
        """Sets checked values (check_field) of HUB_FIELDS and – for printer pid – PRINTER_FIELDS, None = back to the
        Richtwert; one write."""
        for f, v in values.items():
            target = self.hub_values if f in HUB_FIELDS else self.printer_values[f]
            key = f if f in HUB_FIELDS else pid
            if key is None:                         # a printer's value without the printer
                continue
            if v is None:
                target.pop(key, None)
            else:
                digits = (HUB_FIELDS.get(f) or PRINTER_FIELDS[f])[2]
                target[key] = round(float(v), digits)
        self._save()

    def set_kwh_price(self, price: float | None) -> None:
        self.update({"kwhPrice": price})

    def set_watts(self, pid: str, watts: float | None) -> None:
        self.update({"watts": watts}, pid)

    def estimate(self, pid: str | None, model: str | None, material: float | None, seconds: float | None,
                 parts: int | None = None) -> dict | None:
        """Planned cost of a print (slicer time) on this printer, or on a printer of this model when none is chosen –
        with the calculation (Selbstkosten, Preisvorschlag)."""
        return breakdown(material, seconds, self.watts_for(pid, model), self.price(), parts,
                         self.machine_rate(pid, model), self.calc())

    # --- log of finished prints ------------------------------------------------------------------------------------------
    def record(self, pid: str, model: str | None, file: str, state: str, seconds: float | None,
               grams: list[float] | None, material: float | None, key: str | None = None,
               now: float | None = None, electricity: float | None = None) -> dict | None:
        """A print ended (complete / cancelled / error) at `now`: its cost with the real print time – material +
        electricity + machine (the time × the machine rate). `electricity` (euro): what the print's electricity
        really cost (spot price with the tariff, sun and battery – printreport.settle, API.md 25); without it the
        kWh × the fixed kWh price. The same end (key, minutes apart) only once – a reprint of the same file is a print
        of its own. None when nothing is known (no grams, no time) or material and electricity cost less than a cent
        (cancelled during heat-up)."""
        now = time.time() if now is None else now
        if key and any(e.get("key") == key and e.get("printerId") == pid and abs(now - e["end"]) < DUPLICATE_SECONDS
                       for e in self.entries[-20:]):
            return None
        secs = max(0.0, float(seconds or 0.0))
        b = breakdown(material, secs, self.watts_for(pid, model), self.price())
        if b is not None and electricity is not None and b["electricity"] is not None:
            b["electricity"] = cents(max(0.0, electricity))
            b["total"] = cents((b["material"] or 0.0) + b["electricity"])
        if b is None or b["total"] < 0.01:
            return None
        rate = self.machine_rate(pid, model)
        machine = cents(secs / 3600 * rate) if secs > 0 else None
        entry = {"printerId": pid, "file": file[:255], "start": round(now - secs), "end": round(now),
                 "status": STATUS.get(state, state), "seconds": round(secs),
                 "grams": [round(max(0.0, g), 1) for g in grams[:4]] if grams else None,
                 "material": b["material"], "kWh": b["kWh"], "electricity": b["electricity"], "machine": machine,
                 "machineRate": round(rate, 4), "total": cents(b["total"] + (machine or 0.0)), "key": key}
        self.entries.append(entry)
        del self.entries[:-MAX_ENTRIES]
        if secs > 0:
            self.busy[pid] = round(self.busy.get(pid, 0.0) + secs)
        self._save()
        return entry

    def backfill(self, models: dict[str, str | None]) -> int:
        """Entries logged before the calculation (no "machine"): once, the machine part from their duration × the
        machine rate in use now (models: printer id → model of the configured printers); an entry of a printer that
        is gone gets none (null). Its total then includes the machine like every new one. Returns how many changed."""
        changed = 0
        for e in self.entries:
            if "machine" in e:
                continue
            pid = e.get("printerId")
            if pid in models and e.get("seconds"):
                rate = self.machine_rate(pid, models[pid])
                e["machine"] = cents(e["seconds"] / 3600 * rate)
                e["machineRate"] = round(rate, 4)
                e["total"] = cents((e.get("total") or 0.0) + e["machine"])
            else:
                e["machine"] = None
            changed += 1
        if changed:
            self._save()
        return changed

    @staticmethod
    def public(e: dict) -> dict:
        return {k: e.get(k) for k in ("total", "material", "electricity", "machine", "kWh", "grams", "seconds",
                                      "status")}

    def attach(self, pid: str, jobs: list[dict]) -> None:
        """Puts the logged cost on the printer's history rows (job.cost, else None) – match_rows()."""
        found = match_rows(jobs, [e for e in self.entries if e.get("printerId") == pid])
        for i, j in enumerate(jobs):
            j["cost"] = self.public(found[i]) if i in found else None

    def summary(self, pid: str | None = None, now: float | None = None) -> dict:
        """{"month": this month, "previous": last month} – each {"label", "year", "month", "count", "total", "material",
        "electricity", "machine", "kWh"} (local time of the hub; one printer or all; total = material + electricity +
        machine)."""
        t = datetime.fromtimestamp(time.time() if now is None else now)
        y, m = t.year, t.month
        py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
        keys = ("total", "material", "electricity", "machine", "kWh")
        sums = {(y, m): [0] + [0.0] * len(keys), (py, pm): [0] + [0.0] * len(keys)}
        for e in self.entries:
            if pid is not None and e.get("printerId") != pid:
                continue
            d = datetime.fromtimestamp(e["end"])
            s = sums.get((d.year, d.month))
            if s is None:
                continue
            s[0] += 1
            for i, k in enumerate(keys, 1):
                s[i] += e.get(k) or 0.0

        def block(year: int, month: int) -> dict:
            n, *values = sums[(year, month)]
            return {"label": MONTHS[month - 1], "year": year, "month": month, "count": n,
                    **{k: round(v, 2) for k, v in zip(keys, values)}}
        return {"month": block(y, m), "previous": block(py, pm)}
