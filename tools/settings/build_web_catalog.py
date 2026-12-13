#!/usr/bin/env python3
"""Builds web/static/data/slicer-options.json – the app's expert catalog for the website – from the generated Swift
catalogs: SlicerOptions.generated.swift (every vendor-slicer process setting: page, group, type, German title and
summary, range, choices, vendor default per printer), SlicerOptionDetails.generated.swift (meaning, more, less,
example) and the Bambu process defaults. Run after build_catalog.py / build_details.py:

    python3 tools/settings/build_web_catalog.py
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "Packages/MakerSliceCore/Sources/SliceKit/Settings"
RESOURCES = ROOT / "Packages/MakerSliceCore/Sources/SliceKit/Resources"
OUT = ROOT / "web/static/data/slicer-options.json"

STR = r'"((?:[^"\\]|\\.)*)"'
PAGE_ORDER = ["Qualität", "Festigkeit", "Geschwindigkeit", "Stützen", "Mehrfarben", "Sonstiges"]
DIAGRAM_CAPTIONS = {}   # filled from SlicerOptionDetails.swift


def unescape(s: str) -> str:
    s = re.sub(r"\\u\{([0-9a-fA-F]+)\}", lambda m: chr(int(m.group(1), 16)), s)
    return s.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")


def field(line: str, name: str) -> str | None:
    m = re.search(name + r": " + STR, line)
    return unescape(m.group(1)) if m else None


def number(line: str, name: str):
    m = re.search(name + r": (nil|-?[0-9.eE+]+)", line)
    if not m or m.group(1) == "nil":
        return None
    v = float(m.group(1))
    return int(v) if v == int(v) else v


def options() -> list[dict]:
    out = []
    for line in (SETTINGS / "SlicerOptions.generated.swift").read_text().splitlines():
        line = line.strip()
        if not line.startswith("SlicerOption(key:"):
            continue
        choices_src = re.search(r"choices: \[(.*?)\], availableFor:", line).group(1)
        choices = [[unescape(a), unescape(b)] for a, b in re.findall(r"\(" + STR + r", " + STR + r"\)", choices_src)]
        printers = re.findall(r"\.(\w+)", re.search(r"availableFor: \[([^\]]*)\]", line).group(1))
        vendor_src = re.search(r"vendor: \[(.*)\]\),?$", line)
        vendor = {k: unescape(v) for k, v in re.findall(r"\.(\w+): " + STR, vendor_src.group(1))} if vendor_src else {}
        out.append({
            "key": field(line, "key"), "page": field(line, "page"), "group": field(line, "group"),
            "kind": re.search(r"kind: \.(\w+)", line).group(1), "title": field(line, "title"),
            "summary": field(line, "summary"), "unit": field(line, "unit") or "",
            "min": number(line, "min"), "max": number(line, "max"), "choices": choices,
            "printers": printers, "vendor": vendor,
        })
    for model, scope in (("bambuP1S", "p1s"), ("bambuA1", "a1")):
        path = RESOURCES / f"{scope}_process_defaults.json"
        if path.exists():
            defaults = json.loads(path.read_text())
            for o in out:
                if o["key"] in defaults:
                    o["vendor"][model] = str(defaults[o["key"]])
    return out


def details() -> dict:
    src = (SETTINGS / "SlicerOptionDetails.generated.swift").read_text()
    caps = {}
    for m in re.finditer(r"case \.(\w+): return \(" + STR + r", " + STR + r"\)",
                         (SETTINGS / "SlicerOptionDetails.swift").read_text()):
        caps[m.group(1)] = [unescape(m.group(2)), unescape(m.group(3))]
    out = {}
    for line in src.splitlines():
        m = re.match(r'\s*"([a-z0-9_]+)": SlicerOptionDetail\((.*)\),?$', line)
        if not m:
            continue
        body = m.group(2)
        d = {k: field(body, k) for k in ("meaning", "more", "less", "example")}
        dm = re.search(r"diagram: \.(\w+)", body)
        if dm and dm.group(1) in caps:
            d["diagram"] = caps[dm.group(1)]
        out[m.group(1)] = {k: v for k, v in d.items() if v}
    return out


# Web only (not in the app's catalog): where the prime tower stands – needed when objects keep their own positions
# on a fully packed plate, the tower then goes into the corner left free for it.
EXTRA = [
    {"key": k, "page": "Mehrfarben", "group": "Reinigungsturm", "kind": "float", "title": f"Reinigungsturm: Position {axis}",
     "summary": f"{axis}-Position der vorderen linken Ecke des Turms auf dem Druckbett.", "unit": "mm", "min": 0, "max": 270,
     "choices": [], "printers": ["kobraS1", "snapmakerU1"], "vendor": {"snapmakerU1": v, "kobraS1": v}}
    for k, axis, v in (("wipe_tower_x", "X", "15"), ("wipe_tower_y", "Y", "220"))]


# Choice options whose values the app's catalog leaves empty (OrcaSlicer's enums) – without them every value is refused.
PATTERNS = [["monotonic", "Monoton"], ["monotonicline", "Monoton (Linien)"], ["rectilinear", "Linien"],
            ["alignedrectilinear", "Linien (ausgerichtet)"], ["concentric", "Konzentrisch"], ["hilbertcurve", "Hilbert-Kurve"],
            ["archimedeanchords", "Archimedische Sehnen"], ["octagramspiral", "Achtstern-Spirale"]]
CHOICES = {
    "bottom_surface_pattern": PATTERNS, "internal_solid_infill_pattern": PATTERNS,
    "brim_type": [["auto_brim", "Automatisch"], ["brim_ears", "Ohren"], ["outer_only", "Nur außen"], ["inner_only", "Nur innen"],
                  ["outer_and_inner", "Außen und innen"], ["no_brim", "Kein Rand"]],
    "timelapse_type": [["0", "Klassisch"], ["1", "Glatt"]],
    "wipe_tower_wall_type": [["rectangle", "Rechteck"], ["cone", "Kegel"], ["rib", "Rippen"]],
    "counterbore_hole_bridging": [["none", "Keine"], ["partiallybridge", "Teilweise überbrücken"], ["sacrificiallayer", "Opferschicht"]],
}


def main() -> None:
    opts = options() + [o for o in EXTRA]
    for o in opts:
        if o.get("kind") == "choice" and not o.get("choices") and o["key"] in CHOICES:
            o["choices"] = CHOICES[o["key"]]
    det = details()
    for o in opts:
        if o["key"] in det:
            o["detail"] = det[o["key"]]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"pages": PAGE_ORDER, "options": opts}, ensure_ascii=False, separators=(",", ":")))
    print(f"{len(opts)} Einstellungen, {sum('detail' in o for o in opts)} mit Erklärung → {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
