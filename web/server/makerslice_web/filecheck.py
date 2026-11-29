"""G-code header info (BambuPackage.info: first 400 000 + last 60 000 bytes, read from a file) and the printer-model
check (PrintFileCheck.kt) – API.md 7.5. Also the file-name rules of API.md 7.6."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import constants
from .errors import ApiError

HEAD_BYTES = 400_000
TAIL_BYTES = 60_000


@dataclass
class GcodeInfo:
    seconds: int = 0
    grams: float = 0.0
    types: list[str] = field(default_factory=list)
    colors: list[str] = field(default_factory=list)
    grams_per_slot: list[float] = field(default_factory=list)
    printer_model: str | None = None


def parse_duration(text: str) -> int:
    """"1d 2h 3m 4s" → seconds."""
    total = 0
    for part in text.split():
        n, unit = part[:-1], part[-1:]
        if not n.isdigit():
            continue
        total += int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}.get(unit, 0)
    return total


def info_from_text(text: str) -> GcodeInfo:
    info = GcodeInfo()
    for line in text.splitlines():
        if not line.startswith("; "):
            continue
        line = line[2:]

        def value(key: str) -> str | None:
            return line[len(key) + 3:] if line.startswith(key + " = ") else None
        if (v := value("estimated printing time (normal mode)")) is not None:
            info.seconds = parse_duration(v)
        elif (v := value("total filament used [g]")) is not None:
            try:
                info.grams = float(v)
            except ValueError:
                pass
        elif (v := value("filament_type")) is not None:
            if not info.types:
                info.types = v.split(";")
        elif (v := value("filament_colour")) is not None:
            if not info.colors:
                info.colors = v.split(";")
        elif (v := value("printer_model")) is not None:
            if info.printer_model is None and v.strip():
                info.printer_model = v.strip()
        elif (v := value("filament used [g]")) is not None:
            if not info.grams_per_slot:
                out = []
                for x in v.split(","):
                    try:
                        out.append(float(x.strip()))
                    except ValueError:
                        pass
                info.grams_per_slot = out
    return info


def read_head_tail(path: Path) -> tuple[bytes, bytes]:
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(HEAD_BYTES)
        tail = b""
        if size > HEAD_BYTES:
            start = max(HEAD_BYTES, size - TAIL_BYTES)
            f.seek(start)
            tail = f.read(TAIL_BYTES)
    return head, tail


def gcode_info(path: Path) -> GcodeInfo:
    head, tail = read_head_tail(path)
    return info_from_text(head.decode("utf-8", "replace") + "\n" + tail.decode("utf-8", "replace"))


def is_zip(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(2) == b"PK"


def looks_binary(head: bytes) -> bool:
    """Not G-code text: ZIP, Prusa binary G-code or NUL bytes near the start."""
    return head[:2] == b"PK" or head[:4] == b"GCDE" or b"\0" in head[:8192]


# --- File names ---------------------------------------------------------------------------------------------------------

def has_print_extension(name: str) -> bool:
    return name.lower().endswith(constants.PRINT_EXTENSIONS)


def base_name(name: str) -> str:
    n = Path(name.replace("\\", "/")).name
    return re.sub(r"(?i)(\.gcode\.3mf|\.3mf|\.gcode|\.gco|\.g)$", "", n)


def printer_file_name(source_name: str, plate: int | None, bambu: bool) -> str:
    """API.md 7.6: allowed characters, at most 80, `_plate<n>`, `.gcode` / `.gcode.3mf`."""
    base = re.sub(r"[^A-Za-z0-9 ._()+\-äöüÄÖÜß]", "_", base_name(source_name)).strip(" .") or "Druck"
    base = base[:80]
    if plate is not None:
        base = f"{base}_plate{plate}"
    return base + (".gcode.3mf" if bambu else ".gcode")


def fmt_mb(n: int) -> str:
    mb = n / (1024 * 1024)
    if mb >= 100 or float(mb).is_integer():
        return f"{mb:.0f} MB"
    return f"{mb:.1f} MB".replace(".", ",")


# --- Model check (PrintFileCheck.kt) ------------------------------------------------------------------------------------

def matches(model: str, target: str) -> bool:
    m = model.lower()
    if target == "snapmakerU1":
        return "snapmaker" in m and re.search(r"\bu1\b", m) is not None
    if target == "kobraS1":
        return "kobra s1" in m
    if target == "bambuP1S":
        return "bambu" in m and "p1s" in m
    if target == "bambuA1":
        return "bambu" in m and re.search(r"\ba1\b(?!\s*mini)", m) is not None
    return True


def model_problem(printer_model: str | None, target: str) -> str | None:
    if not printer_model or not printer_model.strip() or matches(printer_model, target):
        return None
    name = constants.MODELS[target]["name"]
    return (f"Die Datei wurde für „{printer_model.strip()}“ gesliced, nicht für den {name}. Bitte für diesen Drucker neu "
            "slicen – sonst stimmen Startablauf und Bauraum nicht.")


def model_id_problem(model_id: str | None, target: str) -> str | None:
    own = constants.BAMBU_MODEL_IDS.get(target)
    if own is None or not model_id or model_id == own:
        return None
    other = next((k for k, v in constants.BAMBU_MODEL_IDS.items() if v == model_id), None)
    name = constants.MODELS[other]["name"] if other else f"Modell-ID {model_id}"
    return (f"Die 3MF-Datei ist für „{name}“ gesliced, nicht für den {constants.MODELS[target]['name']}. Bitte in Bambu "
            "Studio für diesen Drucker neu slicen.")


def wrong_model(message: str) -> ApiError:
    return ApiError(422, "wrong_printer_model", message, title="Falscher Drucker")


def check_model(printer_model: str | None, target: str) -> None:
    if (p := model_problem(printer_model, target)) is not None:
        raise wrong_model(p)


def check_model_id(model_id: str | None, target: str) -> None:
    if (p := model_id_problem(model_id, target)) is not None:
        raise wrong_model(p)


def not_gcode(name: str) -> ApiError:
    return ApiError(415, "not_gcode", f"„{name}“ ist kein G-Code. Bitte im Slicer slicen und als G-Code oder geslictes 3MF "
                                      "exportieren.", title="Datei nicht geeignet")


def too_large(name: str, size: int, limit: int) -> ApiError:
    return ApiError(413, "too_large", f"„{name}“ ist mit {fmt_mb(size)} zu groß (höchstens {fmt_mb(limit)}).",
                    title="Datei zu groß")


NO_GCODE_IN_3MF = ("Die 3MF-Datei enthält keinen gesliceten Druck. Im Slicer erst slicen, dann „Druckplatte gesliced "
                   "exportieren“ bzw. das Projekt nach dem Slicen sichern.")


def no_gcode_in_3mf() -> ApiError:
    return ApiError(422, "no_gcode_in_3mf", NO_GCODE_IN_3MF, title="Nicht gesliced")
