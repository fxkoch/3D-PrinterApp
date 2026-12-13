#!/usr/bin/env python3
"""Builds web/static/data/filaments.json – the brand filaments the website offers per head – from OrcaSlicer's
profile resources (the same JSON the Mac slicer uses) plus hand-made entries from manufacturer data sheets.

    python3 tools/profiles/build_web_filaments.py "<…>/slice-worker/resources"

Per entry: brand, product, the website's material (one of orcajob.MATERIALS, for slicing), the printer's own type
and sub type (U1 SET_PRINT_FILAMENT_CONFIG, so the touchscreen shows the same) and the values the slicer takes from
it (temperatures, fan, flow, max. volumetric speed, retraction). Calibrated values still win (cloud/jobs.py).
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cloudslice"))
sys.path.insert(0, str(HERE))
from orca_slice import Profiles  # noqa: E402
import build_filaments as bf  # noqa: E402

OUT = HERE.parents[1] / "web/static/data/filaments.json"
EXTRA = HERE / "extra_filaments.json"

# Orca filament type -> the website's material (only those the website can slice)
MATERIAL = {"PLA": "PLA", "PLA-CF": "PLA-CF", "PETG": "PETG", "PET": "PETG", "PCTG": "PETG", "PETG-CF": "PETG-CF",
            "ABS": "ABS", "ASA": "ASA", "TPU": "TPU", "PA": "PA", "PA6": "PA", "PA12": "PA", "PA-CF": "PA",
            "PA6-CF": "PA", "PAHT-CF": "PA", "PA-GF": "PA", "PA6-GF": "PA"}
# words in the product name -> the U1's sub type (filament_parameters.py: Basic, Matte, Silk, Glow, HF, …)
SUBTYPES = [("glow", "Glow"), ("luminous", "Glow"), ("silk", "Silk"), ("matte", "Matte"), ("matt ", "Matte"), ("translucent", "Translucent"),
            ("transparent", "Translucent"), ("wood", "Wood"), ("marble", "Marble"), ("rainbow", "Rainbow"),
            ("multicolor", "Rainbow"), ("galaxy", "Starlight"), ("sparkle", "Starlight"), ("starlight", "Starlight"),
            ("support", "Support"), ("high flow", "HF"), (" hf", "HF"), ("high speed", "HF"), ("hyper", "HF"),
            ("rapid", "HF"), ("snapspeed", "SnapSpeed")]


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


def sub_type(name: str, orca_type: str) -> str:
    low = f" {name.lower()} "
    for word, sub in SUBTYPES:
        if word in low:
            return sub
    if orca_type == "TPU":
        m = re.search(r"(\d{2})\s*a\b", low)
        return f"{m.group(1)}A" if m else "Basic"
    return "Basic"


def web_entry(e: dict, printers: list[str]) -> dict | None:
    orca_type = e["type"]
    material = MATERIAL.get(orca_type)
    if material is None:
        return None
    sub = sub_type(e["name"], orca_type)
    if material == "PLA" and sub == "Glow":
        material = "PLA-Glow"
    vendor = "Bambu" if e["vendor"] == "Bambu Lab" else e["vendor"]
    product = e["name"][len(e["vendor"]):].strip() if e["name"].startswith(e["vendor"]) else e["name"]
    return {
        "id": slug(f"{vendor} {product}"), "vendor": vendor, "product": product or orca_type,
        "material": material, "printerType": {"PET": "PETG", "PCTG": "PETG"}.get(orca_type, orca_type),
        "subType": sub, "printers": printers,
        "nozzle": e["nozzleTemp"], "nozzle0": e["firstLayerNozzleTemp"], "nozzleMin": e["nozzleTempMin"],
        "nozzleMax": e["nozzleTempMax"], "bed": e["bedTemp"], "bed0": e["firstLayerBedTemp"],
        "bedSmooth": e["smoothPlateBedTemp"], "fanMax": round(e["fanMax"], 2), "fanMin": round(e["fanMin"], 2),
        "fanOff": e["fanOffLayers"], "overhangFan": round(e["overhangFan"], 2), "maxVol": e["maxVolumetricSpeed"],
        "retract": e["retractLength"], "flow": e["flowRatio"], "density": e["density"],
        "color": e["color"], "source": e["source"],
    }


def main() -> None:
    resources = Path(sys.argv[1])
    version = (resources / "VERSION").read_text().strip() if (resources / "VERSION").exists() else "?"
    snapmaker, anycubic = Profiles(resources, "Snapmaker"), Profiles(resources, "Anycubic")
    names = lambda p, lib: sorted(n for (lb, n) in p.index if lb == lib)  # noqa: E731
    out: dict[str, dict] = {}

    def add(e, printers):
        w = web_entry(e, printers) if e else None
        if w is None:
            return
        old = out.get(w["id"])
        if old is None:
            out[w["id"]] = w
        else:                                   # same product for several printers: printer-specific values first
            old["printers"] = sorted(set(old["printers"]) | set(printers))
    for n in names(snapmaker, "Snapmaker"):
        if "@U1 0.4 nozzle" in n or n.endswith("@Snapmaker U1") or (n.endswith("@U1") and not n.endswith(" base")):
            add(bf.entry(snapmaker, n, "u1"), ["snapmakerU1"])
    for n in names(anycubic, "Anycubic"):
        if n.endswith("@Anycubic Kobra S1 0.4 nozzle"):
            add(bf.entry(anycubic, n, "kobraS1"), ["kobraS1"])
    if not any("kobraS1" in x["printers"] for x in out.values()):
        # the Mac slicer only checks out Snapmaker's vendor folder: Kobra S1 presets from the app's catalog
        app = json.loads(bf.OUT.read_text(encoding="utf-8")) if bf.OUT.exists() else []
        for e in app:
            if e.get("printer") == "kobraS1":
                add(e, ["kobraS1"])
    for n in names(snapmaker, "OrcaFilamentLibrary"):
        if n.endswith("@System") and not n.startswith("fdm_") and not n.startswith("Generic"):
            add(bf.entry(snapmaker, n, "any"), ["snapmakerU1", "kobraS1"])
    extra = json.loads(EXTRA.read_text(encoding="utf-8")) if EXTRA.exists() else []
    # data-sheet entries: only the temperatures the manufacturer gives – fan, flow, speed and retraction stay with the
    # printer's profile, the material tips and the calibration (filaments.Catalog.overrides skips what is None)
    for x in extra:
        e = {"fanMax": None, "fanMin": None, "fanOff": None, "overhangFan": None, "maxVol": None, "retract": None,
             "flow": None, "density": None, "nozzle0": x["nozzle"], "bed0": x["bed"], "bedSmooth": x["bed"],
             "color": None, **x, "printers": x.get("printers") or ["snapmakerU1", "kobraS1"]}
        e.setdefault("id", slug(f"{x['vendor']} {x['product']}"))
        if e["id"] in out:                      # a vendor preset exists (Kobra S1): it now also serves the U1
            out[e["id"]]["printers"] = sorted(set(out[e["id"]]["printers"]) | set(e["printers"]))
        else:
            out[e["id"]] = e
    items = sorted(out.values(), key=lambda x: (x["vendor"].lower(), x["material"], x["product"].lower()))
    OUT.write_text(json.dumps({"version": f"OrcaSlicer {version} + Datenblätter", "filaments": items},
                              ensure_ascii=False, separators=(",", ":")))
    print(len(items), "Filamente,", len({x["vendor"] for x in items}), "Hersteller →", OUT)
    print(Counter(x["material"] for x in items))


if __name__ == "__main__":
    main()
