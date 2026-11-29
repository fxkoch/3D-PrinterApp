"""Sliced 3MF: list plates (Metadata/plate_<n>.gcode, slice_info.config, plate_<n>.png) and extract one plate's
G-code to a file in blocks; build the Bambu .gcode.3mf (BambuPackage.make) through temp files – API.md 7.4/7.5.

Everything works on files: zipfile only reads the central directory and streams one member at a time, so a large
project never sits in memory."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

from . import constants
from .filecheck import gcode_info

BLOCK = 1024 * 1024
SMALL_LIMIT = 4 * 1024 * 1024  # config/json/png members read into memory
PLATE_RE = re.compile(r"^Metadata/plate_(\d{1,3})\.gcode$")


class ThreeMFError(Exception):
    pass


def _read_small(z: zipfile.ZipFile, name: str, limit: int = SMALL_LIMIT) -> bytes | None:
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limit:
        return None
    with z.open(info) as f:
        return f.read(limit + 1)[:limit]


def _plate_meta(config: str) -> dict[int, dict]:
    """Per plate from slice_info.config: prediction, printer_model_id, filament types."""
    plates: dict[int, dict] = {}
    for block in re.findall(r"<plate>(.*?)</plate>", config, re.S):
        meta = dict(re.findall(r'<metadata\s+key="([^"]*)"\s+value="([^"]*)"', block))
        try:
            idx = int(meta.get("index", ""))
        except ValueError:
            continue
        types = re.findall(r'<filament\s[^>]*\btype="([^"]*)"', block)
        try:
            seconds = int(float(meta.get("prediction", "0") or 0))
        except ValueError:
            seconds = 0
        plates[idx] = {"seconds": seconds or None, "modelId": meta.get("printer_model_id") or None,
                       "filaments": [t for t in types if t]}
    return plates


def open_zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise ThreeMFError(str(e)) from e


def read_plates(path: Path) -> list[dict]:
    """Plates (API.md 7.4) without thumbnail URL and problem – the caller adds those."""
    with open_zip(path) as z:
        names = set(z.namelist())
        gcode = {int(m.group(1)) for n in names if (m := PLATE_RE.match(n))}
        cfg = _read_small(z, "Metadata/slice_info.config")
        meta = _plate_meta(cfg.decode("utf-8", "replace")) if cfg else {}
        printer_model = None
        settings = _read_small(z, "Metadata/project_settings.config", 8 * 1024 * 1024)
        if settings:
            try:
                pm = json.loads(settings).get("printer_model")
                printer_model = pm.strip() if isinstance(pm, str) and pm.strip() else None
            except (ValueError, AttributeError):
                pass
        # Plates that were not sliced only have their preview (plate_<n>.json/.png) – listed as „nicht gesliced“.
        unsliced = {int(m.group(1)) for n in names if (m := re.match(r"^Metadata/plate_(\d{1,3})\.(json|png)$", n))}
        indexes = sorted(gcode | set(meta) | unsliced)
        plates = []
        for i in indexes:
            m = meta.get(i, {})
            plates.append({"index": i, "hasGcode": i in gcode, "seconds": m.get("seconds"),
                           "filaments": m.get("filaments", []), "printerModel": printer_model,
                           "modelId": m.get("modelId"), "hasThumbnail": f"Metadata/plate_{i}.png" in names})
        return plates


def extract_plate(path: Path, plate: int, out: Path, limit: int) -> int:
    """Copies Metadata/plate_<n>.gcode to `out` in 1 MB blocks; raises ThreeMFError beyond `limit` bytes."""
    with open_zip(path) as z:
        try:
            info = z.getinfo(f"Metadata/plate_{plate}.gcode")
        except KeyError:
            raise ThreeMFError("plate missing") from None
        if info.file_size > limit:
            raise ThreeMFError("too large")
        total = 0
        with z.open(info) as src, open(out, "wb") as dst:
            while chunk := src.read(BLOCK):
                total += len(chunk)
                if total > limit:
                    raise ThreeMFError("too large")
                dst.write(chunk)
        return total


def plate_png(path: Path, plate: int) -> bytes | None:
    with open_zip(path) as z:
        data = _read_small(z, f"Metadata/plate_{plate}.png", 2 * 1024 * 1024)
    return data if data and data[:8] == b"\x89PNG\r\n\x1a\n" else None


# --- Bambu .gcode.3mf (BambuPackage.make) -------------------------------------------------------------------------------

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
 <Default Extension="md5" ContentType="text/plain"/>
 <Default Extension="config" ContentType="text/xml"/>
</Types>"""

RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def _model(name: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">
 <metadata name="Application">BambuStudio-01.10.00.00</metadata>
 <metadata name="BambuStudio:3mfVersion">1</metadata>
 <metadata name="Title">{_xml(name)}</metadata>
 <resources/>
 <build/>
</model>"""


def model_id_for_name(name: str | None) -> str | None:
    return {"bambu lab p1s": constants.BAMBU_MODEL_IDS["bambuP1S"],
            "bambu lab a1": constants.BAMBU_MODEL_IDS["bambuA1"]}.get((name or "").strip().lower())


def make_bambu_package(gcode: Path, out: Path, title: str, target_model: str) -> tuple[str, int]:
    """Writes the stored (uncompressed) .gcode.3mf to `out`; returns (MD5 of the G-code, upper case; filament count).
    The model ID comes from the G-code header, else from the target printer (API.md 7.5)."""
    info = gcode_info(gcode)
    model_id = model_id_for_name(info.printer_model) or constants.BAMBU_MODEL_IDS.get(target_model, "C12")
    filaments = "".join(
        f'    <filament id="{i + 1}" tray_info_idx="" type="{_xml(info.types[i] if i < len(info.types) else "PLA")}" '
        f'color="{_xml(info.colors[i] if i < len(info.colors) else "#FFFFFF")}" used_m="{g / 3.0:.2f}" used_g="{g:.2f}" />\n'
        for i, g in enumerate(info.grams_per_slot) if g > 0)
    slice_info = ("""<?xml version="1.0" encoding="UTF-8"?>
<config>
  <header>
    <header_item key="X-BBL-Client-Type" value="slicer"/>
    <header_item key="X-BBL-Client-Version" value="01.10.00.00"/>
  </header>
  <plate>
    <metadata key="index" value="1"/>
""" + f"""    <metadata key="printer_model_id" value="{model_id}"/>
    <metadata key="nozzle_diameters" value="0.4"/>
    <metadata key="prediction" value="{info.seconds}"/>
    <metadata key="weight" value="{info.grams:.2f}"/>
""" + filaments + "  </plate>\n</config>\n")
    md5 = hashlib.md5()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("3D/3dmodel.model", _model(title))
        z.writestr("Metadata/slice_info.config", slice_info)
        with open(gcode, "rb") as src, z.open("Metadata/plate_1.gcode", "w", force_zip64=False) as dst:
            while chunk := src.read(BLOCK):
                md5.update(chunk)
                dst.write(chunk)
        digest = md5.hexdigest().upper()
        z.writestr("Metadata/plate_1.gcode.md5", digest)
    return digest, max(1, len(info.types), len(info.grams_per_slot))
