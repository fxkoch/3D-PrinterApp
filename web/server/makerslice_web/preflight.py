"""Vorab-Check of a sliced G-code: runs by itself for every G-code that enters the library (cloud slice, Mac slice,
upload) – no settings. Two parts:

1. Rules learned from real prints, read from what the printer will actually do (the G-code, not the profile):
   - bed too warm after the first layer for the material printed above it (PETG plate 2026-12-16: 80 °C the whole
     print, ironed tops pitted; 70–75 °C after layer 1 were good),
   - little retraction for a stringy material with many jumps in the first layer (glow PLA 0.4 mm: a thread stood up
     at the lettering, 2026-12-16),
   - no nozzle lift on travels (cookie cutter walls knocked over, 2026-12-06).
2. The difference to a print marked „Gut geworden“ with the same printer, plate and materials (GoodPrints): the
   settings that decide the result, side by side – the night plate's only difference to the good ones was the bed.
"""
from __future__ import annotations

import contextlib
import json
import re
import time
from pathlib import Path

from . import filecheck
from .store import write_atomic

VERSION = 1
CONFIG_TAIL = 1024 * 1024          # OrcaSlicer writes its settings at the end …
CONFIG_HEAD = 2 * 1024 * 1024      # … Bambu Studio near the start
TOP_FEATURES = {"Top surface", "Ironing"}
BED_LIMIT = {"PLA": 65, "PETG": 75}                   # bed under a top surface above this → it stays soft, pits
RETRACT_MIN = {"Glow-PLA": 0.8, "PETG": 0.5}          # stringy materials: less retraction → threads between islands
JUMPS = 25                                            # retractions in layer 1 from which threads matter
MAX_DIFF = 8
MATERIAL_LIMIT = 40

PLATES = {"High Temp Plate": ("hot_plate_temp", "Glatte PEI-Platte"),
          "Textured PEI Plate": ("textured_plate_temp", "Strukturierte PEI-Platte"),
          "Cool Plate": ("cool_plate_temp", "Cool Plate"),
          "Engineering Plate": ("eng_plate_temp", "Engineering Plate"),
          "Supertack Plate": ("supertack_plate_temp", "Supertack-Platte"),
          "Textured Cool Plate": ("textured_cool_plate_temp", "Strukturierte Cool Plate")}

# settings that decide how a print turns out: (key, label, unit); per filament when the value is a list
FIELDS = [
    ("bed_first", "Bett erste Schicht", "°C"), ("bed_after", "Bett ab Schicht 2", "°C"),
    ("nozzle_temperature_initial_layer", "Düse erste Schicht", "°C"), ("nozzle_temperature", "Düse", "°C"),
    ("layer_height", "Schichthöhe", "mm"), ("initial_layer_print_height", "Höhe erste Schicht", "mm"),
    ("initial_layer_line_width", "Linienbreite erste Schicht", "mm"), ("initial_layer_speed", "Tempo erste Schicht", "mm/s"),
    ("top_surface_speed", "Tempo Oberseite", "mm/s"), ("outer_wall_speed", "Tempo Außenwand", "mm/s"),
    ("inner_wall_speed", "Tempo Innenwand", "mm/s"), ("sparse_infill_speed", "Tempo Füllung", "mm/s"),
    ("top_shell_layers", "Deckschichten", ""), ("bottom_shell_layers", "Bodenschichten", ""),
    ("wall_loops", "Wände", ""), ("sparse_infill_density", "Füllung", ""), ("sparse_infill_pattern", "Füllmuster", ""),
    ("top_surface_pattern", "Muster Oberseite", ""), ("bottom_surface_pattern", "Muster Unterseite", ""),
    ("top_solid_infill_flow_ratio", "Fluss Oberseite", ""), ("filament_flow_ratio", "Fluss", ""),
    ("ironing_type", "Bügeln", ""), ("ironing_flow", "Bügeln Fluss", ""), ("ironing_speed", "Bügeln Tempo", "mm/s"),
    ("ironing_spacing", "Bügeln Abstand", "mm"),
    ("retraction", "Rückzug", "mm"), ("z_hop", "Düse anheben", "mm"),
    ("fan_max_speed", "Lüfter max.", "%"), ("fan_min_speed", "Lüfter min.", "%"),
    ("slow_down_layer_time", "Mindest-Schichtzeit", "s"),
    ("filament_max_volumetric_speed", "max. Durchfluss", "mm³/s"), ("pressure_advance", "Pressure Advance", ""),
    ("seam_position", "Naht", ""), ("filament_settings_id", "Filamentprofil", ""),
]
LABELS = {k: (label, unit) for k, label, unit in FIELDS}


# --- reading ------------------------------------------------------------------------------------------------------------

def _config_from(text: str) -> dict[str, str]:
    start = text.find("; CONFIG_BLOCK_START")
    if start < 0:
        return {}
    end = text.find("; CONFIG_BLOCK_END", start)
    out = {}
    for line in text[start:end if end > 0 else len(text)].splitlines()[1:]:
        if line.startswith("; ") and " = " in line:
            k, v = line[2:].split(" = ", 1)
            out[k.strip()] = v.strip()
    return out


def read_config(path: Path) -> dict[str, str]:
    """The slicer's settings block (`; key = value` between CONFIG_BLOCK_START/END) – {} when there is none."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - CONFIG_TAIL))
        cfg = _config_from(f.read().decode("utf-8", "replace"))
        if not cfg:
            f.seek(0)
            cfg = _config_from(f.read(CONFIG_HEAD).decode("utf-8", "replace"))
    return cfg


def _list(v: str | None) -> list[str]:
    if v is None:
        return []
    v = v.strip()
    parts = v.split(";") if ";" in v else v.split(",")
    return [p.strip().strip('"') for p in parts]


def _num(v) -> float | None:
    try:
        return float(str(v).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None


def material(types: list[str], ids: list[str], i: int) -> str:
    """„PETG“, „Glow-PLA“, „PLA“ … of filament i (OrcaSlicer calls glow PLA „PLA“ – its profile name says glow)."""
    t = (types[i] if i < len(types) else "").upper() or "?"
    pid = ids[i].lower() if i < len(ids) else ""
    if "GLOW" in t or "glow" in pid:
        return "Glow-PLA"
    return t[:MATERIAL_LIMIT]


def family(mat: str) -> str:
    m = mat.upper()
    if "PETG" in m:
        return "PETG"
    if "PLA" in m:
        return "PLA"
    return m


def scan_motion(path: Path) -> dict:
    """One pass over the G-code: bed set point per layer, which tool prints where, retractions in layer 1, head changes.
    Reads line by line (60 MB plates on netzpi), parses E only where it still tells something new."""
    layer, bed = 0, 0.0
    bed_first: float | None = None           # warmest bed set point while printing in layer 1 …
    bed_after: float | None = None           # … and in the layers above (set point at the time of printing)
    tool, prev_tool, changes = 0, None, 0
    absolute, last_e, last_sign = False, 0.0, 0
    used: set[int] = set()
    marked: set[int] = set()                 # tools seen printing in this layer since the last bed change …
    marked_top: set[int] = set()             # … and printing a top surface
    top = False
    top_bed: dict[int, float] = {}           # tool → warmest bed while it printed top surfaces / ironing (layer ≥ 2)
    jumps: dict[int, int] = {}               # tool → retractions in layer 1
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            c = line[:1]
            if c == "G":
                c2 = line[1:3]
                if c2 == "92":
                    if " E" in line:
                        last_e = 0.0
                    continue
                if c2 not in ("1 ", "0 ", "2 ", "3 ") or \
                        (layer >= 2 and tool in marked and (not top or tool in marked_top)):
                    continue
                i = line.find(" E")
                if i < 0:
                    continue
                semi = line.find(";")
                if 0 <= semi < i:
                    continue
                e = _num(line[i + 2:].split(None, 1)[0].split(";")[0]) if line[i + 2:].strip() else None
                if e is None:
                    continue
                if absolute:
                    e, last_e = e - last_e, e
                if e > 0:
                    used.add(tool)
                    if layer == 1:
                        bed_first = bed if bed_first is None else max(bed_first, bed)
                    elif layer >= 2:
                        bed_after = bed if bed_after is None else max(bed_after, bed)
                        if top and (" X" in line or " Y" in line):     # not the unretract before the next ;TYPE:
                            top_bed[tool] = max(top_bed.get(tool, 0.0), bed)
                            marked_top.add(tool)
                        marked.add(tool)
                    last_sign = 1
                elif e < 0:
                    if layer == 1 and last_sign > 0:
                        jumps[tool] = jumps.get(tool, 0) + 1
                    last_sign = -1
            elif c == ";":
                if line.startswith((";LAYER_CHANGE", "; CHANGE_LAYER")):       # OrcaSlicer, Bambu Studio
                    layer += 1
                    marked.clear()
                    marked_top.clear()
                elif line.startswith((";TYPE:", "; FEATURE:")):
                    top = line.split(":", 1)[1].strip() in TOP_FEATURES
            elif c == "M":
                if line.startswith(("M140 ", "M190 ")):
                    m = re.search(r"\bS(-?[0-9.]+)", line.split(";")[0])
                    if m:
                        bed = float(m.group(1))
                        marked.clear()
                        marked_top.clear()
                elif line.startswith("M82"):
                    absolute = True
                elif line.startswith("M83"):
                    absolute = False
            elif c == "T" and line[1:2].isdigit():
                t = line.split()[0]
                if t[1:].isdigit():
                    n = int(t[1:])
                    if prev_tool is not None and n != prev_tool:
                        changes += 1
                        top = False        # the new head's feature comes with its own ;TYPE: (after its unretract)
                    prev_tool = tool = n
    return {"layers": layer, "bedFirst": bed_first, "bedAfter": bed_after,
            "used": sorted(used), "topBed": top_bed, "jumps": jumps, "toolChanges": changes}


# --- fingerprint, rules ---------------------------------------------------------------------------------------------------

FILAMENT_KEYS = {"nozzle_temperature", "nozzle_temperature_initial_layer", "fan_max_speed", "fan_min_speed",
                 "slow_down_layer_time", "pressure_advance", "enable_pressure_advance"}     # + every filament_* key


class Settings:
    """The settings block, read per filament: filament values are one per filament, process and printer values one per
    extruder – on the U1 always four, whatever the number of filaments (`filament_map` names each filament's head)."""

    def __init__(self, cfg: dict[str, str]) -> None:
        self.cfg = cfg
        self.n = len(_list(cfg.get("filament_type"))) or 1
        fm = _list(cfg.get("filament_map"))
        self.ext = [int(x) - 1 if x.isdigit() and int(x) > 0 else i for i, x in enumerate(fm)]

    def value(self, key: str, i: int) -> str | None:
        vals = _list(self.cfg.get(key))
        if not vals:
            return None
        if len(vals) == 1:
            return vals[0]
        if key.startswith("filament_") or key in FILAMENT_KEYS:
            return vals[i] if i < len(vals) else None
        e = self.ext[i] if i < len(self.ext) else i
        return vals[e] if e < len(vals) else vals[0]

    def effective(self, own: str, machine: str, i: int) -> float | None:
        """A filament's own value when set (not "nil"), else the printer's for its head."""
        v = self.value(own, i)
        if v in (None, "", "nil"):
            v = self.value(machine, i)
        return _num(v)


def _fmt(v) -> str:
    n = _num(v)
    if n is not None and not str(v).strip().endswith("%"):
        return (f"{n:.3f}".rstrip("0").rstrip(".") or "0").replace(".", ",")
    return str(v).replace(".", ",") if n is not None else str(v)


def fingerprint(cfg: dict, motion: dict, mats: dict[int, str]) -> dict[str, str]:
    """{field: text} of the settings in FIELDS – per used filament as „PETG 240 · Glow-PLA 220“ when they differ."""
    st = Settings(cfg)
    used = [i for i in motion["used"] if i in mats] or sorted(mats)
    fp: dict[str, str] = {}
    if motion.get("bedFirst") is not None:
        fp["bed_first"] = _fmt(motion["bedFirst"])
    if motion.get("bedAfter") is not None:
        fp["bed_after"] = _fmt(motion["bedAfter"])

    def per(get) -> str | None:
        texts = [(mats[i], _fmt(v)) for i in used if (v := get(i)) not in (None, "", "nil")]
        if not texts:
            return None
        if len({t for _, t in texts}) == 1:
            return texts[0][1]
        seen, out = set(), []
        for m, t in texts:
            if (m, t) not in seen:
                seen.add((m, t))
                out.append(f"{m} {t}")
        return " · ".join(out)

    for key, _, _ in FIELDS:
        if key in ("bed_first", "bed_after"):
            continue
        if key == "retraction":
            v = per(lambda i: st.effective("filament_retraction_length", "retraction_length", i))
        elif key == "z_hop":
            v = per(lambda i: st.effective("filament_z_hop", "z_hop", i))
        elif key == "pressure_advance":
            v = per(lambda i: st.value(key, i) if st.value("enable_pressure_advance", i) == "1" else "aus")
        elif key not in cfg:
            continue
        else:
            v = per(lambda i, k=key: st.value(k, i))
        if v is not None:
            fp[key] = v[:120]
    return fp


def _de(n: float) -> str:
    return (f"{n:.2f}".rstrip("0").rstrip(".")).replace(".", ",")


def rules(cfg: dict, motion: dict, mats: dict[int, str]) -> list[str]:
    hints: list[str] = []
    # 1. bed while a material prints its top surfaces (layer 2 and up)
    worst: dict[str, float] = {}
    for t, b in motion["topBed"].items():
        fam = family(mats.get(t, ""))
        if fam in BED_LIMIT and b > BED_LIMIT[fam]:
            worst[fam] = max(worst.get(fam, 0.0), b)
    for fam, b in sorted(worst.items()):
        hints.append(f"Bett {b:.0f} °C unter den Oberseiten aus {fam} – so warm bleibt {fam} weich, Oberseiten und Bügeln "
                     f"werden narbig (Platte vom 16.12.). Besser: höchstens {BED_LIMIT[fam]} °C ab Schicht 2.")
    # 2. stringy material, little retraction, many jumps in the first layer
    st = Settings(cfg)
    for t, count in sorted(motion["jumps"].items()):
        m = mats.get(t, "")
        need = RETRACT_MIN.get(m) or (RETRACT_MIN["PETG"] if family(m) == "PETG" else None)
        have = st.effective("filament_retraction_length", "retraction_length", t) if t < st.n else None
        if need and have is not None and count >= JUMPS and have < need:
            hints.append(f"{m}: {count} Sprünge in der ersten Schicht bei nur {_de(have)} mm Rückzug – zwischen Inseln wie "
                         f"Buchstaben bleiben Fäden stehen und stören den Druck darüber. Besser: mindestens {_de(need)} mm.")
    # 3. no lift on travels over printed parts
    flat = [mats.get(t, "?") for t in motion["used"]
            if t < st.n and (st.effective("filament_z_hop", "z_hop", t) or 0) <= 0]
    if flat and motion["layers"] >= 10 and cfg:
        hints.append(f"Die Düse hebt bei Fahrten nicht an ({', '.join(sorted(set(flat)))}) – dünne Wände und Schrift "
                     "können umgestoßen werden (Ausstecher 6.12.). Besser: 0,4 mm anheben.")
    # 4. PETG lifted high: more strings above 0.3 mm (Ellis' guide, research 16.12.2026)
    high = sorted({_de(v) for t in motion["used"] if t < st.n and family(mats.get(t, "")) == "PETG"
                   for v in [st.effective("filament_z_hop", "z_hop", t)] if v is not None and v > 0.3})
    if high:
        hints.append(f"PETG hebt die Düse {' / '.join(high)} mm an – über 0,3 mm zieht PETG mehr Fäden. "
                     "Besser: 0,25 mm, schräg anheben („Slope Lift“).")
    return hints


def scan(path: Path) -> dict | None:
    """The Vorab-Check of a G-code file: {v, key, label, hints, fp, toolChanges, bed}; None when it is no slicer
    G-code we can read (no settings block, no layer marks)."""
    cfg = read_config(path)
    if not cfg or "filament_type" not in cfg:
        return None
    motion = scan_motion(path)
    if not motion["layers"]:
        return None
    types, ids = _list(cfg.get("filament_type")), _list(cfg.get("filament_settings_id"))
    mats = {i: material(types, ids, i) for i in range(len(types))}
    used = [i for i in motion["used"] if i in mats]
    names = sorted({mats[i] for i in used}) or sorted(set(mats.values()))
    plate = cfg.get("curr_bed_type", "").strip('"')
    model = cfg.get("printer_model", "").strip('"')
    plate_name = PLATES.get(plate, (None, plate))[1]
    return {"v": VERSION, "key": f"{model}|{plate}|{'+'.join(names)}"[:200],
            "label": " + ".join(names) + (f" · {plate_name}" if plate_name else ""),
            "hints": rules(cfg, motion, mats), "fp": fingerprint(cfg, motion, mats),
            "toolChanges": motion["toolChanges"], "bed": {"first": motion["bedFirst"], "after": motion["bedAfter"]}}


def diff(now: dict, good: dict) -> list[str]:
    """„Bett ab Schicht 2: 80 °C statt 70 °C“ for each field that differs (both known), in FIELDS order."""
    out = []
    for key, label, unit in FIELDS:
        a, b = now.get(key), good.get(key)
        if a is None or b is None or a == b:
            continue
        u = f" {unit}" if unit else ""
        out.append(f"{label}: {a}{u} statt {b}{u}")
    if len(out) > MAX_DIFF:
        rest = len(out) - MAX_DIFF
        out = out[:MAX_DIFF] + [f"… und {rest} weitere"]
    return out


# --- prints marked good -------------------------------------------------------------------------------------------------

def same_file(a: str | None, b: str | None) -> bool:
    """The library's and the printer's name of one G-code: both clean names alike (API.md 7.6), so folder, extension
    and case aside they are equal. Names without a letter or digit (non-Latin titles cleaned to „___“) never match."""
    if not a or not b:
        return False
    na = filecheck.base_name(a).lower().strip()
    return re.search(r"[0-9a-zäöüß]", na) is not None and na == filecheck.base_name(b).lower().strip()


class GoodPrints:
    """The print marked „Gut geworden“ per printer model + plate + materials (good-prints.json next to the printers):
    which job (printer, end time, file) and which library G-code (item id) – a later slice under the same name is a
    new G-code and gets compared with it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.refs: dict[str, dict] = {}
        with contextlib.suppress(OSError, ValueError, AttributeError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.refs = {k: v for k, v in (raw.get("refs") or {}).items()
                         if isinstance(v, dict) and isinstance(v.get("fp"), dict)}

    def _save(self) -> None:
        write_atomic(self.path, json.dumps({"version": 1, "refs": self.refs}, ensure_ascii=False).encode())

    def mark(self, check: dict, *, file: str, item_id: str | None, printer: str | None, job_end: float | None,
             now: float | None = None) -> dict:
        ref = {"file": file[:255], "itemId": item_id, "printer": printer, "jobEnd": job_end,
               "time": round(now if now is not None else time.time()), "label": check.get("label"), "fp": check["fp"]}
        self.refs[check["key"]] = ref
        self._save()
        return ref

    @staticmethod
    def _is_job(ref: dict, printer: str, file: str, end) -> bool:
        return ref.get("printer") == printer and isinstance(end, (int, float)) and \
            isinstance(ref.get("jobEnd"), (int, float)) and abs(ref["jobEnd"] - end) < 1 and same_file(ref.get("file"), file)

    def unmark(self, printer: str, file: str, end) -> bool:
        gone = [k for k, v in self.refs.items() if self._is_job(v, printer, file, end)]
        for k in gone:
            del self.refs[k]
        if gone:
            self._save()
        return bool(gone)

    def is_good_job(self, printer: str, file: str, end) -> bool:
        return any(self._is_job(v, printer, file, end) for v in self.refs.values())

    def is_good_item(self, item_id: str | None) -> bool:
        return bool(item_id) and any(v.get("itemId") == item_id for v in self.refs.values())

    def compare(self, check: dict | None, item_id: str | None = None) -> dict | None:
        """{file, time, label, same, lines} against the good print of the same kind; None without one (or for the good
        print's own G-code)."""
        if not check or not isinstance(check.get("fp"), dict):
            return None
        ref = self.refs.get(check.get("key") or "")
        if not ref or (item_id and ref.get("itemId") == item_id):
            return None
        lines = diff(check["fp"], ref["fp"])
        return {"file": ref["file"], "time": ref["time"], "label": ref.get("label"), "same": not lines, "lines": lines}


def public(check: dict | None, good: GoodPrints | None, item_id: str | None = None) -> dict | None:
    """What the pages show: hints and the comparison with the good print (never the raw fingerprint)."""
    if not check or not isinstance(check.get("fp"), dict):
        return None
    return {"label": check.get("label"), "hints": check.get("hints") or [],
            "good": good.compare(check, item_id) if good else None,
            "isGood": bool(good and good.is_good_item(item_id))}
