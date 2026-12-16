"""Planned actions per printer (API.md 23.2, 24): drying an ACE box at the cheapest electricity, loading a head after
the print, starting a print at the cheapest electricity before a chosen finish (kind "start", startplan.py). Here the
store (plans.json in the state dir, with the last seen spool presence per ACE slot), the drying rules and the German
texts; the hub's poll loop runs the plans (hub.run_plans).

Wishes of 16.12.2026: „Aktiviere auch gerne den Trockner fürs Filament wenn der Strom günstig ist und neues Filament
eingesetzt wurde“ and „Slot 1 ist beladen. Kannst du im Anschluss des Druckes dann laden.“

Which material is in a box (box_materials) – the spool itself counts first, then the head it feeds:
- every slot of the box that reports a spool (`present`) contributes the material the ACE reports for that slot
  (RFID or set on the touchscreen),
- plus the filament type of the head(s) it feeds (status.filaments[k]); which slot feeds which head comes from
  multiACE's head_source (status.ace.headSlots[k].index, box = headUnits[k]; with a single box an unknown box is that
  box),
- a slot no head names is taken to feed the head of the same number, as the U1 multi mode does by default – but only
  with a single box, in multi mode, and only when that head has no other known source,
- no name at all, or one outside the table → "unknown" (45 °C / 240 min, safe for PLA).
Every name found counts, so a disagreement between slot and head can only lower the temperature.
"""
from __future__ import annotations

import contextlib
import json
import secrets
import time
from datetime import datetime
from pathlib import Path

# Drying per material: (°C, minutes). Temperature = the lowest over all spools in the box (a PLA spool next to PETG must
# not soften), capped by the box (65 °C ACE 2 Pro, else 55 °C).
DRY = {"PLA": (45, 240), "PETG": (65, 360), "ASA": (65, 240), "ABS": (65, 240), "TPU": (50, 240), "PA": (70, 480),
       "PC": (70, 480)}
UNKNOWN = (45, 240)
MAX_MINUTES = 720                      # machine_ops: 30–720 min
SLOWER = 1.5                           # dried below the material's own temperature: 50 % longer
KINDS = ("dry", "loadHead", "start")


def family(material: str | None) -> str | None:
    """'PETG-CF' → 'PETG', 'PLA Silk' → 'PLA', 'PA6-CF' → 'PA'; None when unknown."""
    t = (material or "").strip().upper()
    if t.startswith("PCTG"):
        return "PETG"                  # dried like PETG, not like PC
    return next((f for f in ("PETG", "PLA", "ASA", "ABS", "TPU", "PA", "PC") if t.startswith(f)), None)


def dry_settings(families: list[str | None], top: int) -> tuple[int, int]:
    """(°C, minutes) for the materials in one box: the lowest safe temperature (capped at `top`) and the longest time,
    50 % longer for every material dried below its own temperature, at most 12 h."""
    rules = [DRY.get(f, UNKNOWN) if f else UNKNOWN for f in families] or [UNKNOWN]
    temp = min(top, min(t for t, _ in rules))
    minutes = max(int(m * SLOWER) if temp < t else m for t, m in rules)
    return temp, min(MAX_MINUTES, minutes)


def box_materials(status, unit) -> list[str | None]:
    """Material families of the spools in one ACE box (see the module text); one entry per name found, None = unknown."""
    ace = status.ace
    heads = list(getattr(ace, "headSlots", None) or [])
    owners = list(getattr(ace, "headUnits", None) or [])
    single = len(getattr(ace, "units", None) or []) <= 1
    fed: dict[int, list[int]] = {}
    for k, hs in enumerate(heads):
        if hs is None:
            continue
        owner = owners[k] if k < len(owners) else None
        if owner is None and single:
            owner = unit.index
        if owner == unit.index:
            fed.setdefault(hs.index, []).append(k)
    by_number = single and getattr(ace, "mode", "") in ("multi", "head")
    fil = list(getattr(status, "filaments", None) or [])
    out: list[str | None] = []
    for sl in unit.slots:
        if not sl.present:
            continue
        names = [sl.material] if sl.material else []
        ks = fed.get(sl.index) or ([sl.index] if by_number and sl.index < 4
                                   and (sl.index >= len(heads) or heads[sl.index] is None) else [])
        for k in ks:
            f = fil[k] if k < len(fil) else None
            if f is not None and f.present and f.type:
                names.append(f.type)
        out.extend({family(n) for n in names} or {None})
    return out


# --- texts -----------------------------------------------------------------------------------------------------------

def clock_text(ts: float, now: float) -> str:
    """'23:00', 'morgen 2:00', or with the date further ahead."""
    d, n = datetime.fromtimestamp(ts), datetime.fromtimestamp(now)
    hm = f"{d.hour}:{d.minute:02d}"
    days = (d.date() - n.date()).days
    return hm if days <= 0 else f"morgen {hm}" if days == 1 else f"{d.day}.{d.month}. {hm}"


def span_text(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def ct_text(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


def dry_text(p: dict, now: float) -> str:
    """„Trocknen 45 °C · 6 h ab 23:00 (günstigster Strom, Ø 11,5 ct/kWh)“ – „(Sonnenstrom)“ when the solar surplus
    covered the dryer (API.md 24.2)."""
    box = f"ACE {p['unit'] + 1}: " if p["unit"] else ""
    why = ("Sonnenstrom" if p.get("solar") else f"günstigster Strom, Ø {ct_text(p['avg'])} ct/kWh"
           if p.get("avg") is not None else "ohne Strompreise")
    return f"{box}Trocknen {p['temp']} °C · {span_text(p['minutes'])} ab {clock_text(p['at'], now)} ({why})"


def load_text(p: dict) -> str:
    return f"Kopf {p['head'] + 1} aus dem ACE laden"


def file_name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def start_text(p: dict, now: float) -> str:
    """„Druck „Box.gcode“: Start 23:45 · fertig ca. morgen 6:50 · spart ≈ 14 ct“ (API.md 24.1)."""
    from .startplan import saving_text
    saving = f" · spart ≈ {saving_text(p['saving'])}" if p.get("saving") else ""
    return (f"Druck „{file_name(p['path'])}“: Start {clock_text(p['at'], now)} · fertig ca. "
            f"{clock_text(p['end'], now)}{saving}")


# --- store -------------------------------------------------------------------------------------------------------------

def _int(v, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _valid(p) -> bool:
    if not isinstance(p, dict) or p.get("kind") not in KINDS or not isinstance(p.get("id"), str):
        return False
    if p["kind"] == "dry":
        return (_int(p.get("unit"), 0, 3) and _int(p.get("temp"), 30, 70) and _int(p.get("minutes"), 30, MAX_MINUTES)
                and _num(p.get("at")))
    if p["kind"] == "start":
        path, head_map = p.get("path"), p.get("headMap")
        return (isinstance(path, str) and 0 < len(path) <= 255 and ".." not in path.split("/")
                and not path.startswith("/") and all(_num(p.get(k)) for k in ("at", "end", "latest", "finishBy"))
                and (p.get("startUp") is None or _num(p.get("startUp")))
                and (head_map is None or (isinstance(head_map, list) and len(head_map) <= 4
                                          and all(_int(h, 0, 3) for h in head_map))))
    return _int(p.get("head"), 0, 3)


def _clean(p: dict) -> dict:
    """Bookkeeping fields of a plan read back from disk: a malformed one goes (the plan stays)."""
    e = p.get("ended")
    if e is not None and not (isinstance(e, dict) and isinstance(e.get("state"), str) and _num(e.get("at"))):
        p.pop("ended")
    for k in ("created", "running", "retryAt"):
        if k in p and not _num(p[k]):
            p.pop(k)
    if "fails" in p and not _int(p["fails"], 0, 99):
        p.pop("fails")
    return p


SLOT_STATES = ("present", "empty", "settled")


def _slot(v) -> dict | None:
    """One slot of the new-spool record: {"state": "present"} or {"state": "empty"|"settled", "since": epoch}."""
    if not isinstance(v, dict) or v.get("state") not in SLOT_STATES:
        return None
    if v["state"] == "present":
        return {"state": "present"}
    return {"state": v["state"], "since": float(v["since"])} if _num(v.get("since")) else None


class PlanStore:
    """plans.json: {"plans": {printer: [plan]}, "presence": {printer: {box: {slot: record}}},
    "dried": {printer: {box: epoch}}} – atomic writes.

    presence is what the hub last saw of each ACE slot (hub._watch_spools): "present", "empty" since when, or
    "settled" (empty on at least two polls 20 s apart). It is written only when a record changes, and a new run of
    the hub does not trust it: the first look at a box after a start only records.
    dried is when each box was last seen drying (the humidity rule waits 24 h after it, API.md 24.2)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            raw = json.loads(path.read_text())
            plans, presence = raw.get("plans") or {}, raw.get("presence") or {}
            self.plans: dict[str, list[dict]] = {k: [_clean(p) for p in v if _valid(p)] for k, v in plans.items()
                                                 if isinstance(v, list)}
            self.presence: dict[str, dict[str, dict[str, dict]]] = {
                k: {u: {s: r for s, r in ((s, _slot(r)) for s, r in slots.items()) if r is not None}
                    for u, slots in v.items() if isinstance(slots, dict)}
                for k, v in presence.items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError, TypeError):
            self.plans, self.presence, raw = {}, {}, {}
        dried = raw.get("dried") if isinstance(raw, dict) else None
        self.dried: dict[str, dict[str, float]] = {
            k: {u: float(t) for u, t in v.items() if isinstance(u, str) and _num(t)}
            for k, v in (dried.items() if isinstance(dried, dict) else []) if isinstance(v, dict)}

    def save(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".plans.json.tmp")
            tmp.write_text(json.dumps({"plans": {k: v for k, v in self.plans.items() if v},
                                       "presence": self.presence, "dried": {k: v for k, v in self.dried.items() if v}}))
            tmp.replace(self.path)

    def of(self, pid: str) -> list[dict]:
        return self.plans.get(pid, [])

    def find(self, pid: str, plan_id) -> dict | None:
        return next((p for p in self.of(pid) if p["id"] == plan_id), None)

    def add(self, pid: str, plan: dict) -> dict:
        plan = {"id": secrets.token_hex(4), "created": time.time(), **plan}
        self.plans.setdefault(pid, []).append(plan)
        self.save()
        return plan

    def remove(self, pid: str, plan_id: str) -> dict | None:
        p = self.find(pid, plan_id)
        if p is not None:
            self.plans[pid].remove(p)
            self.save()
        return p

    def forget(self, pid: str) -> None:
        """The printer was removed: its plans and spool record go too."""
        had = [self.plans.pop(pid, None), self.presence.pop(pid, None), self.dried.pop(pid, None)]
        if any(x is not None for x in had):
            self.save()
