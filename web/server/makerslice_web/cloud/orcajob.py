"""Cloud slicing job (API.md 16.3): port of OrcaJob.swift for the settings subset of the web page – job id, job.json
with the Orca keys on top of the official profiles (tools/cloudslice/orca_slice.py flattens them), settings text."""
from __future__ import annotations

import json
import math
import re
import secrets
import time
from pathlib import Path

PRINTERS = ("snapmakerU1", "kobraS1")
BED = {"snapmakerU1": (270.0, 270.0), "kobraS1": (250.0, 250.0)}
QUALITIES = [
    {"id": "draft", "name": "Schnell", "layerHeight": 0.28, "hint": "Schnell: kürzere Druckzeit, sichtbare Schichten."},
    {"id": "quick", "name": "Zügig", "layerHeight": 0.24, "hint": "Zügig: etwas dickere Schichten, spart Zeit, kaum sichtbar."},
    {"id": "standard", "name": "Standard", "layerHeight": 0.2, "hint": "Standard: gute Balance aus Zeit und Aussehen."},
    {"id": "fine", "name": "Fein", "layerHeight": 0.12, "hint": "Fein: glatte Oberfläche, dauert deutlich länger."},
]
INFILL_PATTERNS = [{"id": "lines", "name": "Linien"}, {"id": "grid", "name": "Gitter"}, {"id": "triangles", "name": "Dreiecke"},
                   {"id": "cubic", "name": "Kubisch"}, {"id": "gyroid", "name": "Gyroid"}]
SUPPORTS = [{"id": "off", "name": "Aus"}, {"id": "buildPlateOnly", "name": "Nur vom Druckbett"}, {"id": "everywhere", "name": "Überall"}]
PLATE_TYPES = [{"id": "Textured PEI Plate", "name": "Strukturierte PEI-Platte"}, {"id": "High Temp Plate", "name": "Glatte PEI-Platte"},
               {"id": "Cool Plate", "name": "Cool Plate (glatt, kalt)"}, {"id": "Engineering Plate", "name": "Engineering Plate"}]
# Snapmaker U1: the three official steel plates (wiki.snapmaker.com/en/snapmaker_u1/plates). Graphic Effect prints a carbon
# pattern on the underside and takes at most 80 °C; smooth PEI up to 105 °C and wants glue stick for anything but PLA.
U1_PLATES = [{"id": "Textured PEI Plate", "name": "Strukturierte PEI-Platte (Standard)"},
             {"id": "High Temp Plate", "name": "Glatte PEI-Platte"},
             {"id": "Graphic Effect Plate", "name": "Graphic-Effect-Platte (Carbon-Muster)"}]
PLATES_BY_PRINTER = {"snapmakerU1": U1_PLATES, "kobraS1": PLATE_TYPES}
# the slicer's bed type behind a plate (temperatures per plate type in the filament profiles)
# Graphic Effect is handled like smooth PEI: the U1 start G-code then probes with Z_OFFSET -0.07 (Snapmaker's value for
# both plates, wiki.snapmaker.com/en/snapmaker_u1/plates); the bed temperature comes from the bed rule anyway.
BED_TYPE = {"Graphic Effect Plate": "High Temp Plate"}
PLATE_MAX_BED = {"Graphic Effect Plate": 80, "High Temp Plate": 105}
MATERIALS = ["PLA", "PLA-Glow", "PETG", "ABS", "ASA", "TPU", "PLA-CF", "PETG-CF", "PA"]
# Materials with an own vendor preset (Orca type, preset per printer): Glow PLA prints at 220 °C on a 65 °C bed and is
# abrasive (strontium aluminate) – the user's Snapmaker Orca slices used exactly this preset.
PRESETS = {"PLA-Glow": ("PLA", {"snapmakerU1": "Snapmaker PLA Glow @U1 0.4 nozzle"})}
WALL_LOOPS = {"min": 1, "max": 10}
INFILL = {"min": 0, "max": 100, "step": 5}
DEFAULTS = {"quality": "standard", "wallLoops": 2, "infillDensity": 15, "infillPattern": "grid", "support": "off",
            "brim": False, "plateType": "Textured PEI Plate"}
MAX_MODEL_BYTES = 75 * 1024 * 1024
MAX_MESH_BYTES = 50 * 1024 * 1024
JOB_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,24}-[0-9a-f]{6}$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


# Print goals of the app (PrintPurpose.swift): layer height (as quality), walls, shells (mm), infill. The page sets its
# own fields from them; the server adds what depends on the filament (part cooling, shells, wall speed …).
PURPOSES = [
    {"id": "balanced", "name": "Ausgewogen", "summary": "Guter Standard für fast alles.",
     "quality": "standard", "walls": 2, "topMM": 1.0, "bottomMM": 0.6, "infill": 15, "pattern": "grid"},
    {"id": "robust", "name": "Robust", "summary": "Zäh und bruchfest: viele Wände – Halter, Clips, Werkzeug.",
     "quality": "standard", "walls": 4, "topMM": 1.2, "bottomMM": 1.0, "infill": 25, "pattern": "gyroid"},
    {"id": "strong", "name": "Stabil", "summary": "Steif und tragfähig: fünf Wände – Teile unter Last.",
     "quality": "standard", "walls": 5, "topMM": 1.2, "bottomMM": 1.0, "infill": 30, "pattern": "gyroid"},
    {"id": "light", "name": "Leicht", "summary": "Möglichst leicht: wenig Füllung – Deko, Lampen, Modellbau.",
     "quality": "standard", "walls": 2, "topMM": 0.8, "bottomMM": 0.6, "infill": 5, "pattern": "gyroid"},
    {"id": "saving", "name": "Sparsam", "summary": "Wenig Filament und Abfall bei brauchbarer Festigkeit.",
     "quality": "quick", "walls": 2, "topMM": 0.8, "bottomMM": 0.6, "infill": 10, "pattern": "gyroid"},
    {"id": "fast", "name": "Schnell", "summary": "Kürzeste Druckzeit: dicke Schichten, wenig Füllung.",
     "quality": "draft", "walls": 2, "topMM": 0.84, "bottomMM": 0.56, "infill": 10, "pattern": "grid"},
    {"id": "fastStrong", "name": "Schnell & stabil", "summary": "Zügig, aber belastbar: drei Wände, kubische Füllung.",
     "quality": "quick", "walls": 3, "topMM": 1.0, "bottomMM": 0.72, "infill": 20, "pattern": "cubic"},
    {"id": "fine", "name": "Schön", "summary": "Sichtteile: feine Schichten, ruhige Außenwand, versteckte Naht.",
     "quality": "fine", "walls": 3, "topMM": 1.0, "bottomMM": 0.6, "infill": 15, "pattern": "gyroid"},
]
PURPOSE_BY_ID = {p["id"]: p for p in PURPOSES}


def session_block() -> dict:
    return {"printers": list(PRINTERS), "maxModelBytes": MAX_MODEL_BYTES, "qualities": QUALITIES,
            "infillPatterns": INFILL_PATTERNS, "supports": SUPPORTS, "plateTypes": PLATE_TYPES, "platesByPrinter": PLATES_BY_PRINTER, "materials": MATERIALS,
            "wallLoops": WALL_LOOPS, "infill": INFILL, "defaults": DEFAULTS, "nativeKeys": list(NATIVE_KEYS),
            "purposes": PURPOSES}


# --- Expert mode: every setting of the vendor slicer (the app's SlicerOptionsView) --------------------------------
# web/static/data/slicer-options.json is generated from the app's catalog (tools/settings/build_web_catalog.py).
CATALOG_PATH = Path(__file__).resolve().parents[3] / "static" / "data" / "slicer-options.json"
# Set by the page's own controls (quality, walls, infill, supports, brim, plate) – not offered twice.
NATIVE_KEYS = ("layer_height", "wall_loops", "sparse_infill_density", "sparse_infill_pattern", "enable_support",
               "support_on_build_plate_only", "brim_type", "curr_bed_type")
MAX_OPTIONS = 300
_catalog: dict[str, dict] | None = None
_NUM = re.compile(r"^-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")


def catalog() -> dict[str, dict]:
    global _catalog
    if _catalog is None:
        try:
            _catalog = {o["key"]: o for o in json.loads(CATALOG_PATH.read_text())["options"]}
        except (OSError, ValueError, KeyError):
            _catalog = {}
    return _catalog


def expert_options(raw, printer: str) -> dict[str, str]:
    """Checks the expert values of a slice request: known key for this printer, value of the right kind. Raises
    ValueError(key, message)."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_OPTIONS:
        raise ValueError("options", "Ungültige Experten-Einstellungen.")
    cat = catalog()
    out = {}
    for key, value in raw.items():
        o = cat.get(key) if isinstance(key, str) else None
        if key in NATIVE_KEYS:
            raise ValueError(key, "Diese Einstellung wird oben auf der Seite gewählt.")
        if o is None or printer not in o["printers"]:
            raise ValueError(str(key)[:60], "Diese Einstellung gibt es für diesen Drucker nicht.")
        if not isinstance(value, str) or len(value) > 200 or any(ord(c) < 32 for c in value):
            raise ValueError(key, f"Ungültiger Wert für „{o['title']}“.")
        v = value.strip().replace(",", ".") if o["kind"] != "text" else value.strip()
        kind = o["kind"]
        ok = {"bool": v in ("0", "1"), "choice": v in [c[0] for c in o["choices"]],
              "int": re.fullmatch(r"-?[0-9]+", v) is not None, "float": _NUM.match(v) is not None,
              "floatOrPercent": _NUM.match(v.removesuffix("%")) is not None,
              "percent": _NUM.match(v.removesuffix("%")) is not None, "text": True}.get(kind, False)
        if ok and kind in ("int", "float") and (o["min"] is not None and float(v) < o["min"]
                                                  or o["max"] is not None and float(v) > o["max"]):
            ok = False
        if not ok:
            rng = f" ({o['min']}–{o['max']} {o['unit']})".replace("None", "…") if kind in ("int", "float") else ""
            raise ValueError(key, f"Ungültiger Wert für „{o['title']}“{rng}.")
        out[key] = v
    return out


def num(v: float, digits: int = 3) -> str:
    """OrcaJob.num / formatDecimal: at most `digits` decimals, no trailing zeros, "." as separator."""
    s = f"{round(v, digits):.{digits}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def job_id(name: str, now: float | None = None) -> str:
    """OrcaJob.init: yyyyMMdd-HHmmss (UTC) - slug - 6 hex."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now if now is not None else time.time()))
    slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in name.lower())
    short = "-".join(p for p in slug.split("-") if p)[:24]
    return f"{stamp}-{short or 'job'}-{secrets.token_hex(3)}"


def layer_height(quality: str) -> float:
    return next(q["layerHeight"] for q in QUALITIES if q["id"] == quality)


def first_layer(printer: str, quality: str) -> float:
    if printer == "snapmakerU1":
        return 0.2 if quality == "fine" else 0.25
    return 0.2


def process_overrides(s: dict) -> dict:
    """The chosen values as Orca keys (rules of PrintSettings.apply / OrcaJob.processOverrides)."""
    h = layer_height(s["quality"])
    infill = "line" if s["infillPattern"] == "lines" else s["infillPattern"]
    o = {
        "layer_height": num(h),
        "initial_layer_print_height": num(first_layer(s["printerModel"], s["quality"])),
        "top_shell_layers": str(max(3, math.ceil(PURPOSE_BY_ID.get(s.get("purpose") or "", {}).get("topMM", 1.0) / h - 1e-9))),
        "bottom_shell_layers": str(max(2, math.ceil(PURPOSE_BY_ID.get(s.get("purpose") or "", {}).get("bottomMM", 0.6) / h - 1e-9))),
        "wall_loops": str(s["wallLoops"]),
        "sparse_infill_density": f"{s['infillDensity']}%",
        "sparse_infill_pattern": infill,
        "enable_support": "0" if s["support"] == "off" else "1",
        "support_on_build_plate_only": "1" if s["support"] == "buildPlateOnly" else "0",
        "brim_type": "outer_only" if s["brim"] else "no_brim",
        "brim_width": "5" if s["brim"] else "0",
        "curr_bed_type": BED_TYPE.get(s["plateType"], s["plateType"]),
    }
    if s["support"] != "off":
        o["support_type"] = "normal(auto)"
    if s["support"] != "off":
        # Only where it matters: supports start below overhangs flatter than 30° from horizontal (steeper than 60° from
        # vertical) – the U1 prints everything else cleanly; tree supports touch the part at few points.
        o.update({"support_threshold_angle": "30", "support_type": "tree(auto)"})
    sh = s.get("supportHead")
    if s["support"] != "off" and sh is not None:
        # Contact layer of another material (PLA under PETG, PETG under PLA …): the two do not bond, so no gap is needed
        # and the surface stays smooth. Body of the supports in the part's material – fewer tool changes and less waste.
        o.update({"support_filament": "0", "support_interface_filament": str(sh + 1),
                  "support_top_z_distance": "0", "support_bottom_z_distance": "0",
                  "support_interface_top_layers": "3", "support_interface_bottom_layers": "0",
                  "support_interface_spacing": "0", "enable_prime_tower": "1"})
    return o


WARP_FAMILIES = ("ASA", "ABS", "PC", "PA", "PPA", "PPS", "HIPS")


def is_warp_prone(material: str) -> bool:
    """ASA, ABS, PC, PA …: shrink while cooling and peel off the bed (rules as in the app's WarpGuard.swift)."""
    t = (material or "").upper().strip()
    return any(t == f or t.startswith(f + "-") or t.startswith(f + " ") for f in WARP_FAMILIES) \
        or t.startswith("PA6") or t.startswith("PA12")


def manifest(s: dict, *, name: str, model: str, plate: int, arrange: bool, filaments: list[dict],
             process_extra: dict | None = None, filament_extra: list[dict] | None = None) -> bytes:
    """filament_extra[i]: more Orca filament keys for filament i (saved calibration values, a calibration test)."""
    process = process_overrides(s)
    # Warping materials without a chosen brim get OrcaSlicer's auto brim (sized from height, footprint, material).
    if process["brim_type"] == "no_brim" and any(is_warp_prone(f.get("type", "")) for f in filaments):
        process["brim_type"] = "auto_brim"
        process.pop("brim_width", None)
    if s["printerModel"] == "snapmakerU1":
        # Travel around printed walls instead of across them: thin, tall parts are not hit by the nozzle.
        process["reduce_crossing_wall"] = "1"
        # Prime tower that does not tip over (community + Snapmaker advice): rib walls with fillets and a wider brim,
        # wider still for ASA/ABS/PC/PA. Only used when the job has more than one filament.
        warp = any(is_warp_prone(f.get("type", "")) for f in filaments)
        process.update({"wipe_tower_wall_type": "rib", "wipe_tower_extra_rib_length": "10", "wipe_tower_rib_width": "10",
                        "wipe_tower_fillet_wall": "1", "prime_tower_brim_width": "8" if warp else "5"})
    job = {
        "printer": s["printerModel"], "name": name, "model": model, "plate": plate, "arrange": arrange,
        # placed on the page, or a 3MF sliced without "anordnen": Orca must not rearrange it (it does for 3MF files
        # from other programs unless --arrange 0 is given – dense giveaway plates came out rearranged)
        "keepPositions": bool(s.get("placement")) or bool(s.get("keepPositions")),
        "process": {**process, **(process_extra or {})},
        # U1: Auto Lift trips the XY travel limit (error 0003-0522-000x-0013) – community and Snapmaker advice.
        # Snapmaker Orca (start G-code 2026-01-28) measures the bed with 11 × 11 points, the OrcaSlicer profile with 6 × 6.
        "machine": {"z_hop_types": "Normal Lift", "bed_mesh_probe_count": "11,11"} if s["printerModel"] == "snapmakerU1" else {},
        "filaments": [{"preset": PRESETS.get(f["type"], ("", {}))[1].get(s["printerModel"], ""),
                       "type": PRESETS.get(f["type"], (f["type"],))[0],
                       "overrides": {**((filament_extra or [])[i] if i < len(filament_extra or []) else {}),
                                     "filament_type": PRESETS.get(f["type"], (f["type"],))[0], "filament_colour": f["color"].upper()}}
                      for i, f in enumerate(filaments)],
    }
    return (json.dumps(job, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def settings_text(s: dict) -> str:
    h = f"{layer_height(s['quality']):.2f}".replace(".", ",")
    walls = f"{s['wallLoops']} Wand" if s["wallLoops"] == 1 else f"{s['wallLoops']} Wände"
    pattern = next(p["name"] for p in INFILL_PATTERNS if p["id"] == s["infillPattern"])
    support = {"off": "Stützen aus", "buildPlateOnly": "Stützen vom Druckbett", "everywhere": "Stützen überall"}[s["support"]]
    n = len(s.get("options") or {})
    extra = f" · {n} Experten-Einstellung{'en' if n != 1 else ''}" if n else ""
    k = len(s.get("placement") or [])
    if k:
        extra = f" · {k} {'Objekt' if k == 1 else 'Objekte'} selbst angeordnet" + extra
    return f"{h} mm · {walls} · {s['infillDensity']} % {pattern} · {support} · {'mit Brim' if s['brim'] else 'ohne Brim'}{extra}"


def result_name(model_name: str, quality: str, material: str | None = None) -> tuple[str, str]:
    """(library name, file name): „‹Modellname›_‹Material›_‹0.20›mm“ (material: what the model prints with)."""
    mat = re.sub(r"[^A-Za-z0-9+-]", "", material or "")
    named = mat and mat.upper() in re.split(r"[^A-Z0-9+-]+", model_name.upper())   # "Halter ASA" stays "Halter ASA"
    tag = (f"{mat}_" if mat and not named else "") + f"{layer_height(quality):.2f}mm"
    base = re.sub(r"[^A-Za-z0-9 ._()+\-äöüÄÖÜß]", "_", model_name).strip(" .")[:80] or "Modell"
    return f"{model_name[:110]}_{tag}", f"{base}_{tag}.gcode"


def _slower(current: str | None, limit: float) -> str:
    """The lower of an already set speed and a limit, as Orca text."""
    try:
        v = min(float(current), limit) if current else limit
    except ValueError:
        v = limit
    return str(int(v)) if v == int(v) else str(v)


# Bed temperature per material (°C): ideal and the range that still works. Plate types that do not change it are left
# out; textured / smooth PEI share it (smooth: glue stick for everything but PLA). Sources: Snapmaker U1 profiles,
# Prusa / Bambu material guides; PLA above ~70 °C softens in the first layer (blurred edges, elephant foot).
BED_TEMPS = {"PLA": (60, 50, 70), "PETG": (75, 70, 85), "ABS": (100, 90, 110), "ASA": (100, 90, 110), "TPU": (45, 30, 60),
             "PA": (90, 80, 100), "PC": (105, 95, 115)}
BED_KEYS = ("hot_plate_temp", "hot_plate_temp_initial_layer", "textured_plate_temp", "textured_plate_temp_initial_layer",
            "cool_plate_temp", "cool_plate_temp_initial_layer", "eng_plate_temp", "eng_plate_temp_initial_layer")


def bed_family(t: str) -> str:
    t = t.upper()
    return next((k for k in ("PETG", "PLA", "ASA", "ABS", "TPU", "PA", "PC") if t.startswith(k)), "PLA")


def bed_temperature(types_on_bed: list[str], plate: str | None) -> tuple[int, str | None]:
    """The best bed temperature for the materials that touch the plate: ideal of a single material, else the middle
    of the range they share (PLA + PETG → 70 °C); the plate's own limit always wins. (temperature, hint or None)."""
    fams = sorted({bed_family(t) for t in types_on_bed}) or ["PLA"]
    lo = max(BED_TEMPS[f][1] for f in fams)
    hi = min(BED_TEMPS[f][2] for f in fams)
    hint = None
    if len(fams) == 1:
        temp = BED_TEMPS[fams[0]][0]
    elif lo <= hi:
        temp = round((lo + hi) / 2 / 5) * 5 if hi - lo > 10 else lo
    else:
        # no common range (PLA with ASA …): the warping material needs the heat, the other may go soft at its edges
        temp = max(BED_TEMPS[f][0] for f in fams if is_warp_prone(f)) if any(is_warp_prone(f) for f in fams) \
            else max(BED_TEMPS[f][0] for f in fams)
        hint = (f"{' und '.join(fams)} liegen beide auf dem Bett, haben aber keine gemeinsame Betttemperatur – gedruckt mit "
                f"{temp} °C. Besser nur ein Material in der ersten Schicht (z. B. das andere erst ab Schicht 2).")
    limit = PLATE_MAX_BED.get(plate or "")
    if limit and temp > limit:
        hint = (hint + " " if hint else "") + f"Die Platte verträgt höchstens {limit} °C – darauf begrenzt."
        temp = limit
    return temp, hint


def material_tips(s: dict, filaments: list[dict], used: list[int],
                  touching: list[int] | None = None) -> tuple[dict, list[dict], list[str], list[str]]:
    """The app's material tips (PrintAdvisor) applied automatically: (process keys, filament keys per filament,
    applied tips, hints). Filament keys are defaults – saved calibration values replace them (jobs.py)."""
    process: dict = {}
    per = [{} for _ in filaments]
    applied, hints = [], []
    types = {filaments[i]["type"].upper() for i in used if i < len(filaments)}
    for i in used:
        if i >= len(filaments):
            continue
        t = filaments[i]["type"].upper()
        if is_warp_prone(t):
            per[i].update({"fan_min_speed": "10", "fan_max_speed": "20", "overhang_fan_speed": "40",
                           "close_fan_the_first_x_layers": "3"})
            process.update({"outer_wall_speed": "100", "inner_wall_speed": "150", "sparse_infill_speed": "150",
                            "internal_solid_infill_speed": "150", "top_surface_speed": "100"})
            process["initial_layer_infill_speed"] = _slower(process.get("initial_layer_infill_speed"), 50)
            applied.append(f"{t}: Lüfter 10–20 %, erste 3 Schichten ohne Lüfter, Wände max. 100/150 mm/s, "
                           "erste Schicht max. 50 mm/s (gegen Verziehen)")
        elif t.startswith("PETG"):
            # Z-hop stays ON (printer's 0.4 mm): without it the nozzle knocked over the thin walls of cookie cutters
            # (2026-12-06). Walls slower: tall thin PETG walls wobble at 200/300 mm/s.
            # First layer slow and the bed a bit warmer: the U1 profile prints first-layer solid areas at ~95 mm/s,
            # large PETG areas (cookie-stamp plates) then did not stick and were dragged along (2026-12-06).
            per[i].update({"nozzle_temperature": "240", "filament_retraction_length": "0.6",
                           "fan_min_speed": "30", "fan_max_speed": "40"})
            process.setdefault("outer_wall_speed", "150")
            process.setdefault("inner_wall_speed", "200")
            process["initial_layer_speed"] = _slower(process.get("initial_layer_speed"), 30)
            process["initial_layer_infill_speed"] = _slower(process.get("initial_layer_infill_speed"), 40)
            applied.append(f"{t}: Düse 240 °C, Rückzug 0,6 mm, Lüfter 30–40 %, Wände max. 150/200 mm/s, "
                           "erste Schicht 30/40 mm/s (weniger Fäden, feste Schichten, gute Haftung)")
            if s.get("printerModel") == "snapmakerU1":
                # Fewer PETG strings (research 16.12.2026: Ellis' guide – a lift above 0.3 mm gives more strings;
                # Snapmaker's own PETG HF profile uses Slope Lift). 0.25 mm still clears thin walls and lettering.
                # Retract most of it before the wipe and wipe 1 mm: the U1 profile retracted during a 2 mm wipe over
                # the last line, which left a burr where the seam sits. Both ran on the giveaway plates since 17.12.
                per[i].update({"filament_z_hop": "0.25", "filament_z_hop_types": "Slope Lift",
                               "filament_retract_before_wipe": "70%", "filament_wipe_distance": "1"})
                applied.append(f"{t}: Düse 0,25 mm schräg anheben, 70 % Rückzug vor 1 mm Wischen (weniger Fäden und "
                               "kein Grat an der Naht)")
        elif t.startswith("TPU"):
            per[i].update({"filament_retraction_length": "0.8", "filament_retract_length_toolchange": "3",
                           "filament_max_volumetric_speed": "3.5"})
            process["initial_layer_speed"] = _slower(process.get("initial_layer_speed"), 20)
            process["initial_layer_infill_speed"] = _slower(process.get("initial_layer_infill_speed"), 20)
            applied.append(f"{t}: Rückzug 0,8 mm, beim Kopfwechsel 3 mm, max. 3,5 mm³/s, erste Schicht 20 mm/s "
                           "(gegen Stauchen und Staus)")
    if any(i < len(filaments) for i in used):
        # Every material: large solid first-layer areas at the profile's ~95 mm/s come off the plate.
        process["initial_layer_infill_speed"] = _slower(process.get("initial_layer_infill_speed"), 60)
    wet = sorted(t for t in types if t.startswith(("PETG", "TPU", "PA", "PC")))
    if wet:
        hints.append(f"{', '.join(wet)} trocken verarbeiten: PETG 6–8 h bei 60–65 °C, TPU 50–55 °C, PA/PC 70–80 °C.")
    if any(is_warp_prone(t) for t in types):
        hints.append("ASA/ABS: Haube zu, Kammer 15–20 min vorheizen, Platte waschen, dünn Klebestift.")
    # Bed temperature from the materials that actually touch the plate (first layer), the same for every filament so the
    # slicer cannot pick another one; limited by the plate.
    plate = s.get("plateType")
    on_bed = [i for i in (touching if touching else used) if i < len(filaments)]
    if touching and len({filaments[i]["type"].upper() + filaments[i].get("color", "").upper() for i in on_bed}) >= 2:
        # Two materials or colours in the first layer (lettering, inlays): the elephant-foot compensation moves the
        # outlines of small letters and makes them wavy, the more the larger it is (OrcaSlicer #6712, research
        # 16.12.2026). A little is kept for parts that have to fit or turn (puzzle tabs, print-in-place gaps).
        process.setdefault("elefant_foot_compensation", "0.05")
        applied.append("Einlagen in der ersten Schicht: Elefantenfuß-Ausgleich nur 0,05 mm (scharfe Buchstaben)")
    temp, bed_hint = bed_temperature([filaments[i]["type"] for i in on_bed], plate)
    for i in used:
        if i < len(filaments):
            per[i].update({k: str(temp) for k in BED_KEYS})
    names = sorted({filaments[i]["type"] for i in on_bed})
    applied.append(f"Bett {temp} °C – passend für {' + '.join(names)} auf der Platte"
                   + (" (berührt das Bett)" if touching and len(set(on_bed)) < len([i for i in used if i < len(filaments)]) else ""))
    if bed_hint:
        hints.append(bed_hint)
    if plate in ("High Temp Plate", "Graphic Effect Plate"):
        # Smooth and graphic plates: "moderate first layer speed" (Snapmaker) – an even, glossy or cleanly embossed underside.
        process["initial_layer_speed"] = _slower(process.get("initial_layer_speed"), 30)
        process["initial_layer_infill_speed"] = _slower(process.get("initial_layer_infill_speed"), 40)
        applied.append("Glatte bzw. Graphic-Platte: erste Schicht 30/40 mm/s und 0,07 mm tiefer (wie Snapmaker Orca)")
    if plate == "Graphic Effect Plate":
        hints.append("Graphic-Effect-Platte: keinen Klebestift – er füllt die Struktur und das Muster wird nicht übertragen.")
    if plate == "Graphic Effect Plate" and any(is_warp_prone(t) for t in types):
        hints.append("Die Graphic-Effect-Platte verträgt nur 80 °C – für ASA/ABS zu kühl: lieber die strukturierte Platte nehmen.")
    elif plate == "High Temp Plate" and s.get("printerModel") == "snapmakerU1":
        if any(not t.startswith("PLA") for t in types):
            hints.append("Glatte PEI-Platte: außer bei PLA dünn Klebestift auftragen – PETG klebt sonst so fest, dass es die "
                         "PEI-Schicht beschädigen kann. Nicht mit dem Schaber arbeiten, Platte zum Lösen biegen.")
    if any("CF" in t for t in types):
        hints.append("Carbonfaser-Filament nur mit gehärteter Düse drucken – Messingdüsen verschleißen schnell.")
    if "PLA-GLOW" in types:
        # Giveaways 12.–15.12.: Glow-Einlagen in schwarzem PETG – 0,6 mm leuchteten schwach, seitdem 1,2 mm;
        # PLA und PETG verkleben kaum, gehalten hat ein 0,3 mm breiterer Hinterschnitt-Flansch hinter der Sichtfläche.
        hints.append("Glow-PLA leuchtet umso heller, je dicker es ist – Glow-Flächen mindestens 1 mm dick planen. Es ist "
                     "leicht abrasiv (gehärtete Düse schont die Messingdüse).")
        if any(t.startswith("PETG") for t in types):
            hints.append("Glow-PLA und PETG verkleben kaum: Einlagen formschlüssig einbetten (Hinterschnitt), nicht nur "
                         "aufeinander drucken.")
        # Snapmakers Glow-Profil zieht nur 0,4 mm zurück (normales PLA am U1: 1,5 mm). Bei Glow-Schrift mit vielen kleinen
        # Inseln in Schicht 1 blieben Fäden stehen, die die Sichtseite störten (16.12.) → 0,8 mm, bleibt unter der
        # Grenze, ab der Glow-Partikel in der Düse eher stauen. Eine gespeicherte Kalibrierung ersetzt den Wert.
        for i in used:
            if i < len(filaments) and filaments[i]["type"].upper() == "PLA-GLOW":
                per[i].setdefault("filament_retraction_length", "0.8")
        applied.append("Glow-PLA: Rückzug 0,8 mm statt 0,4 mm (weniger Fäden zwischen den Buchstaben)")
    if any(t.startswith("TPU") for t in types):
        hints.append("TPU langsam drucken und möglichst von Hand laden, nicht über den ACE.")
    surface_and_purpose(s, filaments, used, process, per, applied, hints)
    return process, per, applied, hints


# Top surfaces: how fast each material still lies flat and closed (Snapmaker / Prusa / Bambu profiles, U1 default 200).
TOP_SPEED = {"PLA": 150, "PETG": 100, "ASA": 120, "ABS": 120, "TPU": 40, "PA": 80, "PC": 80}
# Ironing per material: flow, speed, line spacing (guides: 8–12 % flow, 0.1 mm spacing, 15–30 mm/s for PLA/PETG on a
# 0.4 mm nozzle – printago.io, stacksheriff.com). PETG smears and picks up residue when ironed fast: slow, topmost only.
IRONING = {"PLA": ("10%", "30", "0.1"), "PETG": ("10%", "20", "0.1"), "ASA": ("10%", "25", "0.1"),
           "ABS": ("10%", "25", "0.1"), "PA": ("8%", "20", "0.1"), "PC": ("8%", "20", "0.1")}
# More per material, only where a test showed it matters (calibration plate of 18.12.2026, 2^(6-2) plan on PETG):
# "angle" – direction of the ironing lines against the top layer's lines in degrees (OrcaSlicer's own default is 0 =
# along them), "fan" – part cooling in percent while ironing (the filament's own fan otherwise).
IRONING_MORE: dict[str, dict] = {}


def surface_and_purpose(s: dict, filaments: list[dict], used: list[int], process: dict, per: list[dict],
                        applied: list[str], hints: list[str]) -> None:
    """Smooth walls and tops tuned to the filament, and what the print goal (PrintPurpose) changes per filament.
    Everything here is a default: the user's own expert options are applied after it and win."""
    purpose = s.get("purpose") or "balanced"
    fams = {i: bed_family(filaments[i]["type"]) for i in used if i < len(filaments)}
    if not fams:
        return
    if purpose not in ("fast", "saving"):
        # Scarf seam on outer walls (OrcaSlicer 2.x), only where the wall is smooth enough – the seam nearly vanishes.
        process.setdefault("seam_slope_type", "external")
        process.setdefault("seam_slope_conditional", "1")
        process.setdefault("staggered_inner_seams", "1")        # inner seams offset: no bulge behind the outer seam
        top = min(TOP_SPEED.get(f, 150) for f in fams.values())
        if purpose == "fine":
            top = round(top * 0.7)
        process["top_surface_speed"] = _slower(process.get("top_surface_speed"), top)
        applied.append(f"Glatte Oberflächen: versteckte Naht (Scarf), Oberseite max. {top} mm/s "
                       f"({' + '.join(sorted(set(fams.values())))})")
    if purpose in ("fine", "robust", "strong", "fastStrong"):
        # inner / outer / inner: the outer wall is laid between two inner ones – cleaner surface (no fine vertical
        # artefacts) and walls that bond better (OrcaSlicer wiki, Polyfab3D strength guide)
        process.setdefault("wall_sequence", "inner-outer-inner wall")
    if purpose in ("robust", "strong", "fastStrong"):
        # strength comes from the walls: slightly wider inner walls and infill lines bond better
        process.setdefault("inner_wall_line_width", "0.5")
        process.setdefault("sparse_infill_line_width", "0.5")
        applied.append("Fest: Wände innen/außen/innen, innere Wände und Füllung 0,5 mm breit")
    if purpose == "fine":
        process["outer_wall_speed"] = _slower(process.get("outer_wall_speed"), 100)
        process.setdefault("outer_wall_acceleration", "2500")
        applied.append("Schön: Außenwand max. 100 mm/s mit sanfter Beschleunigung (keine Wellen)")
    # Ironing (switched on by the shape tip or by hand): values of the most delicate material on the plate.
    iron = [IRONING[f] for f in fams.values() if f in IRONING]
    if iron:
        flow, speed, spacing = min(iron, key=lambda v: (float(v[0].rstrip("%")), float(v[1])))
        process.setdefault("ironing_flow", flow)
        process.setdefault("ironing_speed", speed)
        process.setdefault("ironing_spacing", spacing)
        chosen = next(f for f in fams.values() if IRONING.get(f) == (flow, speed, spacing))
        more = IRONING_MORE.get(chosen) or {}
        if more.get("angle") is not None:
            process.setdefault("ironing_angle", str(more["angle"]))
            process.setdefault("ironing_angle_fixed", "0")
        for i, f in fams.items():                      # the fan is a filament key: each material irons with its own
            fan = (IRONING_MORE.get(f) or {}).get("fan")
            if fan is not None:
                per[i].setdefault("ironing_fan_speed", str(fan))
    # PETG mit Bügeln („Glättung“), getestet an den Giveaways 13.–15.12.: am glattesten wurde die Oberseite mit 80 mm/s
    # und Bügeln 10 % / 20 mm/s / 0,1 mm (zweimal vorn im Vergleich). Langsamer (40 mm/s) mit 15 % schob das zu viele
    # Material zu „Fingerabdruck“-Wellen. Auf der glatten PEI-Platte dazu die Sichtseite: erste Schicht 25 mm/s,
    # 0,5 mm breite Bahnen, gerade Linien (seit 18.12., vorher konzentrisch), Bett 80 °C.
    ironing_on = ((s.get("options") or {}).get("ironing_type") or process.get("ironing_type") or "no ironing") != "no ironing"
    petg = "PETG" in fams.values()
    if ironing_on and petg:
        process["top_surface_speed"] = _slower(process.get("top_surface_speed"), 80)
        applied.append("PETG geglättet: Oberseite max. 80 mm/s, Bügeln 10 % mit 20 mm/s (glatte Fläche ohne Wellen)")
    # Die Bettseite gilt für jeden PETG-Druck auf glatter PEI, nicht nur mit Bügeln (15.12.: Schrift-Sichtseiten von
    # Puzzle und Anhänger „sehr gut“). Nur „schnell“ / „sparsam“ behalten die schnellere erste Schicht.
    if petg and s.get("plateType") == "High Temp Plate" and purpose not in ("fast", "saving"):
        process["initial_layer_speed"] = _slower(process.get("initial_layer_speed"), 25)
        process["initial_layer_infill_speed"] = _slower(process.get("initial_layer_infill_speed"), 25)
        process.setdefault("initial_layer_line_width", "0.5")
        # straight, parallel lines: the most even visible side (calibration plate 18.12.2026 – rings left an „X“ on
        # square parts and rings around details; the user: „Mir gefällt die gerade Linie auf jeden Fall besser“)
        process.setdefault("bottom_surface_pattern", "monotonic")
        # 80 °C nur für die erste Schicht: danach die normale Betttemperatur. Lief das Bett den ganzen Druck auf 80 °C
        # (≈ Glasübergang von PETG), blieben dünne Teile weich und die gebügelte Oberseite wurde löchrig und rau
        # (Test3 15.12. und Nachtplatte 16.12.; P1/D mit 70–75 °C ab Schicht 2 waren die schönsten).
        bed = min(80, PLATE_MAX_BED.get("High Temp Plate") or 80)
        for i in fams:
            per[i].update({k: str(bed) for k in BED_KEYS if k.endswith("_initial_layer")})
        later = next((per[i].get("hot_plate_temp") for i in fams if per[i].get("hot_plate_temp")), None)
        applied.append(f"PETG auf glatter PEI: gleichmäßige Unterseite – erste Schicht 25 mm/s, Bahnen 0,5 mm, gerade Linien, "
                       f"Bett {bed} °C" + (f", ab Schicht 2 {later} °C (feste Oberseite zum Bügeln)" if later else ""))
    if "TPU" in fams.values():
        process["ironing_type"] = "no ironing"
        process["sparse_infill_pattern"] = "gyroid"            # flexible: gyroid gives evenly
    if purpose in ("robust", "strong", "fastStrong"):
        # layers must hold together: PETG / ASA / ABS with little part cooling (app: PrintPurpose.bondingFan)
        for i, f in fams.items():
            if f == "PETG" or is_warp_prone(f):
                cap = "20" if is_warp_prone(f) else "30"
                per[i]["fan_max_speed"] = cap
                per[i]["fan_min_speed"] = str(min(int(per[i].get("fan_min_speed", cap)), int(cap)))
                applied.append(f"{filaments[i]['type']}: Lüfter höchstens {cap} % – die Schichten verbinden fester")
    if purpose == "saving":
        process.setdefault("prime_volume", "30")
        applied.append("Sparsam: weniger Spülmenge am Turm (30 statt 45 mm³)")
