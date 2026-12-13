"""Brand filaments and what is loaded in each head (API.md 5.6).

The catalog (static/data/filaments.json, built by tools/profiles/build_web_filaments.py from OrcaSlicer's brand
profiles + data sheets) gives every brand product its temperatures, fan, flow and max. volumetric speed. What is
loaded per head lives in loaded-filaments.json in the state directory and is kept in step with the printer both
ways: choosing a filament on the website writes it to the U1 (SET_PRINT_FILAMENT_CONFIG – the touchscreen shows the
same), a change on the touchscreen or an RFID spool comes back here. When slicing, the loaded brand's values replace
the profile's and the material tips; calibrated values still win (cloud/jobs.py)."""
from __future__ import annotations

import contextlib
import json
import logging
import time
from pathlib import Path

log = logging.getLogger("makerslice.filaments")

CATALOG_PATH = Path(__file__).resolve().parents[2] / "static" / "data" / "filaments.json"
HEADS = 4
# the printer's type -> the website's material (orcajob.MATERIALS)
MATERIAL = {"PLA": "PLA", "PLA-CF": "PLA-CF", "PETG": "PETG", "PET": "PETG", "PCTG": "PETG", "PETG-CF": "PETG-CF",
            "ABS": "ABS", "ASA": "ASA", "TPU": "TPU", "PA": "PA", "PA6": "PA", "PA12": "PA", "PA-CF": "PA",
            "PA6-CF": "PA", "PAHT-CF": "PA", "PA-GF": "PA", "PA6-GF": "PA"}
# the website's material -> the printer's type / sub type for a filament without a brand entry
PRINTER_TYPE = {"PLA": ("PLA", "Basic"), "PLA-Glow": ("PLA", "Glow"), "PETG": ("PETG", "Basic"),
                "ABS": ("ABS", "Basic"), "ASA": ("ASA", "Basic"), "TPU": ("TPU", "Basic"),
                "PLA-CF": ("PLA-CF", "Basic"), "PETG-CF": ("PETG-CF", "Basic"), "PA": ("PA", "Basic")}


def _norm_vendor(v: str | None) -> str:
    v = (v or "").strip()
    return "Bambu" if v.lower() in ("bambu lab", "bambulab", "bambu") else v


class Catalog:
    def __init__(self, path: Path = CATALOG_PATH) -> None:
        self.path = path
        self._items: list[dict] | None = None
        self._by_id: dict[str, dict] = {}

    def items(self) -> list[dict]:
        if self._items is None:
            try:
                self._items = json.loads(self.path.read_text(encoding="utf-8"))["filaments"]
            except (OSError, ValueError, KeyError):
                log.warning("Filament-Katalog nicht lesbar: %s", self.path)
                self._items = []
            self._by_id = {x["id"]: x for x in self._items}
        return self._items

    def get(self, fid: str | None, model: str | None = None) -> dict | None:
        self.items()
        e = self._by_id.get(fid or "")
        return e if e is not None and (model is None or model in e["printers"]) else None

    def match(self, model: str, vendor: str | None, ptype: str | None, sub: str | None) -> dict | None:
        """The catalog entry for what the printer reports (vendor, type, sub type), or None (no brand entry)."""
        vendor, ptype, sub = _norm_vendor(vendor).lower(), (ptype or "").upper(), (sub or "Basic").lower()
        if not vendor or vendor in ("generic", "none") or not ptype:
            return None
        cand = [x for x in self.items() if model in x["printers"] and x["vendor"].lower() == vendor
                and x["printerType"].upper() == ptype]
        exact = [x for x in cand if x["subType"].lower() == sub]
        pool = exact or ([x for x in cand if x["subType"] == "Basic"] if sub in ("basic", "generic") else [])
        # the plain product first ("Snapmaker PLA" before "Snapmaker PLA Eco")
        return min(pool, key=lambda x: len(x["product"])) if pool else None

    @staticmethod
    def overrides(e: dict, model: str | None = None) -> dict[str, str]:
        """OrcaSlicer filament keys from a brand entry – what the brand says about this filament. Never the
        retraction (the printer's profile, the material tips and the calibration know that better); the flow ratio
        only from a preset made for exactly this printer (the generic brand library is tuned on other machines)."""
        def pct(v):
            return None if v is None else str(round(v * 100))
        o = {"nozzle_temperature": e.get("nozzle"), "nozzle_temperature_initial_layer": e.get("nozzle0"),
             "nozzle_temperature_range_low": e.get("nozzleMin"), "nozzle_temperature_range_high": e.get("nozzleMax"),
             "textured_plate_temp": e.get("bed"), "textured_plate_temp_initial_layer": e.get("bed0"),
             "hot_plate_temp": e.get("bedSmooth"), "hot_plate_temp_initial_layer": e.get("bedSmooth"),
             "fan_max_speed": pct(e.get("fanMax")), "fan_min_speed": pct(e.get("fanMin")),
             "close_fan_the_first_x_layers": e.get("fanOff"), "overhang_fan_speed": pct(e.get("overhangFan")),
             "filament_max_volumetric_speed": e.get("maxVol") or None, "filament_density": e.get("density"),
             "filament_vendor": e.get("vendor")}
        if model is not None and e.get("printers") == [model]:
            o["filament_flow_ratio"] = e.get("flow")
        return {k: (f"{v:g}" if isinstance(v, float) else str(v)) for k, v in o.items() if v is not None and v != ""}


def _report(f, ace_slot, has_ace: bool) -> dict:
    """What the printer says about one head: loaded or not, vendor, type, sub type, colour."""
    present = bool(f and f.present) and (not has_ace or ace_slot is not None)
    return {"present": present, "vendor": _norm_vendor(f.vendor) if f else "", "type": (f.type or "") if f else "",
            "sub": (f.subType or "") if f else "", "color": ((f.color or "").upper()) if f else ""}


class LoadedStore:
    """Per printer and head: {id (catalog or None), vendor, product, material, subType, color, empty, source, at,
    seen (the printer's report we last took over or wrote)}."""

    def __init__(self, path: Path, catalog: Catalog) -> None:
        self.path, self.catalog = path, catalog
        self.data: dict[str, dict[str, dict]] = {}
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = {k: v for k, v in raw.items() if isinstance(v, dict)}

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".loaded-filaments.json.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False))
            tmp.replace(self.path)

    def get(self, pid: str) -> list[dict | None]:
        heads = self.data.get(pid, {})
        return [({k: v for k, v in heads[str(h)].items() if k != "seen"} if str(h) in heads else None)
                for h in range(HEADS)]

    def entry_for(self, model: str, e: dict | None, *, material: str | None, color: str, source: str) -> dict:
        if e is not None:
            return {"id": e["id"], "vendor": e["vendor"], "product": e["product"], "material": e["material"],
                    "printerType": e["printerType"], "subType": e["subType"], "color": color, "empty": False,
                    "source": source, "at": time.time()}
        ptype, sub = PRINTER_TYPE.get(material or "PLA", ("PLA", "Basic"))
        return {"id": None, "vendor": "Generic", "product": material or "PLA", "material": material or "PLA",
                "printerType": ptype, "subType": sub, "color": color, "empty": False, "source": source,
                "at": time.time()}

    def choose(self, pid: str, head: int, entry: dict, seen: dict | None) -> None:
        self.data.setdefault(pid, {})[str(head)] = {**entry, "seen": seen}
        self._save()

    def sync(self, pid: str, model: str, status) -> bool:
        """Takes over what changed on the printer (touchscreen, RFID spool, a spool that ran out). True if anything
        changed. Our own choice is not taken back: it was written to the printer and is its last report."""
        fil = list(getattr(status, "filaments", None) or [])
        if not fil:
            return False
        ace = getattr(status, "ace", None)
        slots = list(ace.headSlots) if ace is not None else []
        heads = self.data.setdefault(pid, {})
        changed = False
        for h in range(min(HEADS, len(fil))):
            rep = _report(fil[h], slots[h] if h < len(slots) else None, ace is not None)
            cur = heads.get(str(h))
            if cur is not None and cur.get("seen") == rep:
                continue
            if cur is not None and cur.get("seen") and not rep["present"] and cur["seen"].get("present"):
                # unloaded or ran out: keep what it was, marked empty (a new roll is chosen again)
                heads[str(h)] = {**cur, "empty": True, "seen": rep, "at": time.time()}
                changed = True
                continue
            if cur is not None and cur.get("seen") and rep["present"] and {**cur["seen"], "present": True} == rep:
                heads[str(h)] = {**cur, "empty": False, "seen": rep}            # loaded again, same filament
                changed = True
                continue
            e = self.catalog.match(model, rep["vendor"], rep["type"], rep["sub"])
            material = MATERIAL.get(rep["type"].upper(), None)
            if material == "PLA" and rep["sub"].lower() == "glow":
                material = "PLA-Glow"
            if e is None and material is None:
                if cur is None:
                    heads[str(h)] = {"id": None, "vendor": rep["vendor"] or "", "product": rep["type"] or "",
                                     "material": None, "printerType": rep["type"], "subType": rep["sub"],
                                     "color": rep["color"] or None, "empty": not rep["present"],
                                     "source": "printer", "at": time.time(), "seen": rep}
                    changed = True
                continue
            entry = self.entry_for(model, e, material=material, color=rep["color"] or "#FFFFFF", source="printer")
            if e is None and rep["vendor"] and rep["vendor"].lower() not in ("generic", "none"):
                entry["vendor"] = rep["vendor"]
            entry["empty"] = not rep["present"]
            heads[str(h)] = {**entry, "seen": rep}
            changed = True
        if changed:
            self._save()
        return changed


def u1_filament_gcode(head: int, entry: dict) -> str:
    """U1 G-code that sets a head's filament like the touchscreen does (print_task_config.py)."""
    q = lambda v: '"' + str(v).replace('"', "") + '"'  # noqa: E731 – the U1's splitter understands quotes
    color = (entry.get("color") or "#FFFFFF").lstrip("#").upper()[:6]
    return (f"SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER={head} VENDOR={q(entry['vendor'] or 'Generic')} "
            f"FILAMENT_TYPE={q(entry['printerType'])} FILAMENT_SUBTYPE={q(entry['subType'] or 'Basic')} "
            f"FILAMENT_COLOR_RGBA={color}FF")


def expected_report(entry: dict, present: bool) -> dict:
    """What the printer reports after u1_filament_gcode() (same form as _report): the sync then sees no change."""
    return {"present": present, "vendor": _norm_vendor(entry["vendor"] or "Generic"), "type": entry["printerType"],
            "sub": entry["subType"] or "Basic", "color": (entry.get("color") or "#FFFFFF").upper()}


def report_of(status, head: int) -> dict | None:
    """The printer's current report for one head (for expected_report's presence)."""
    fil = list(getattr(status, "filaments", None) or [])
    if head >= len(fil):
        return None
    ace = getattr(status, "ace", None)
    slots = list(ace.headSlots) if ace is not None else []
    return _report(fil[head], slots[head] if head < len(slots) else None, ace is not None)


CATALOG = Catalog()        # one per process: the hub (loaded filaments) and the slicer (brand values) share it
