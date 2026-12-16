"""The library on the Pi (API.md 15.1–15.3): StateDirectory/library/ (0700) with `<id>.<ext>` files and `<id>.cover`
pictures (0600), index library.json (atomic), a 2 GB cap that deletes the oldest entries first, content checks and the
metadata of G-code and 3MF files. New files arrive in library/.incoming/ (same file system → a rename, no copy)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

from .. import filecheck, preflight, threemf
from ..errors import ApiError, not_found
from ..eventlog import EventLog
from ..store import write_atomic

log = logging.getLogger("makerslice.library")

ID_RE = re.compile(r"^l[0-9a-f]{16}$")
EXTENSIONS = (".stl", ".3mf", ".obj", ".gcode", ".gco", ".g")
FORMAT = {".stl": "stl", ".obj": "obj", ".3mf": "3mf", ".gcode": "gcode", ".gco": "gcode", ".g": "gcode"}
SOURCES = {"upload": "Hochgeladen", "printables": "Printables", "makerWorld": "MakerWorld", "cloud": "OrcaSlicer (Cloud)",
           "split": "Geteilt"}
COVER_LIMIT = 300 * 1024
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
SOURCE = "Bibliothek"


class BadContent(Exception):
    pass


def item_not_found() -> ApiError:
    return not_found("Eintrag nicht gefunden.")


def not_a_model(name: str) -> ApiError:
    return ApiError(415, "not_gcode", f"„{name}“ ist kein Modell. Erlaubt sind STL, 3MF, OBJ und G-Code.",
                    title="Datei nicht geeignet")


def library_full() -> ApiError:
    return ApiError(413, "library_full", "In der Bibliothek ist kein Platz mehr frei (2 GB), auch nach dem Löschen alter "
                                         "Einträge. Bitte Einträge löschen.", title="Bibliothek voll")


def clean_name(s: str | None, limit: int = 120) -> str:
    s = re.sub(r"\s+", " ", CONTROL.sub("", s or "")).strip()
    return s[:limit].strip()


def extension(name: str) -> str | None:
    low = name.lower()
    return next((e for e in sorted(EXTENSIONS, key=len, reverse=True) if low.endswith(e)), None)


def safe_file_name(name: str) -> str:
    """API.md 7.6 rules for the visible file name (the disk uses ids)."""
    ext = extension(name) or ""
    base = Path(name.replace("\\", "/")).name
    base = base[: len(base) - len(ext)] if ext else base
    base = re.sub(r"[^A-Za-z0-9 ._()+\-äöüÄÖÜß]", "_", base).strip(" .")[:80] or "Datei"
    return base + ext.lower()


# --- content checks and metadata (blocking: run in a thread) ------------------------------------------------------------

def _layers_from_text(text: str) -> int | None:
    m = re.search(r"^; total layer number: (\d+)", text, re.M) or re.search(r"^; total layers count = (\d+)", text, re.M)
    return int(m.group(1)) if m else None


def _estimate(seconds, grams, layers) -> dict | None:
    if not seconds and not grams and not layers:
        return None
    return {"seconds": int(seconds) if seconds else None, "grams": round(grams, 2) if grams else None,
            "layers": int(layers) if layers else None}


def inspect(path: Path, fmt: str) -> dict:
    """kind, printerModel, estimate, plates, projectFilaments of a file; BadContent if it is not what it claims."""
    size = path.stat().st_size
    out = {"kind": "model", "printerModel": None, "estimate": None, "plates": None, "projectFilaments": None,
           "projectProcess": None}
    if size == 0:
        raise BadContent("leer")
    with open(path, "rb") as f:
        head = f.read(65536)
    if fmt == "stl":
        n = int.from_bytes(head[80:84], "little") if len(head) >= 84 else -1
        if size == 84 + 50 * n:
            return out
        if head.lstrip()[:5].lower() == b"solid" and b"\0" not in head[:4096]:
            return out
        raise BadContent("kein STL")
    if fmt == "obj":
        text = head.decode("utf-8", "replace")
        if b"\0" in head or not re.search(r"^v\s", text, re.M) or not re.search(r"^f\s", text, re.M):
            raise BadContent("kein OBJ")
        return out
    if fmt == "gcode":
        h, t = filecheck.read_head_tail(path)
        if filecheck.looks_binary(h):
            raise BadContent("kein G-Code")
        text = h.decode("utf-8", "replace") + "\n" + t.decode("utf-8", "replace")
        if not re.search(r"^\s*G[0-3]\b", text, re.M):
            raise BadContent("kein G-Code")
        info = filecheck.info_from_text(text)
        out.update(kind="gcode", printerModel=info.printer_model,
                   estimate=_estimate(info.seconds, info.grams, _layers_from_text(text)))
        return out
    # 3MF
    if head[:2] != b"PK":
        raise BadContent("kein 3MF")
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "3D/3dmodel.model" not in names:
                raise BadContent("kein 3MF")
            settings = _small(z, "Metadata/project_settings.config", 8 * 1024 * 1024)
            model_settings = _small(z, "Metadata/model_settings.config", 8 * 1024 * 1024)
    except (zipfile.BadZipFile, OSError) as e:
        raise BadContent(str(e)) from None
    try:
        plates = threemf.read_plates(path)
    except threemf.ThreeMFError as e:
        raise BadContent(str(e)) from None
    filaments = None
    project = None
    if settings:
        with contextlib.suppress(ValueError, AttributeError, TypeError):
            cfg = json.loads(settings)
            project = project_process(cfg)
            types = cfg.get("filament_type") or []
            colors = cfg.get("filament_colour") or []
            if isinstance(types, list) and types:
                filaments = [{"type": str(t)[:20], "color": (str(colors[i]) if i < len(colors) else None)}
                             for i, t in enumerate(types[:16])]
    if filaments is None and model_settings:
        # 3MF without project settings (OpenSCAD, MakerSlice, other tools): parts that name an extruder → that many
        # filaments, so a two-colour model is sliced with two heads instead of one.
        nums = [int(n) for n in re.findall(rb'key="extruder" value="(\d+)"', model_settings) if 0 < int(n) <= 16]
        if nums and max(nums) > 1:
            # slots no part uses (extruders 1 and 3 → slot 2 empty) are marked: they need no head and no material;
            # part names like "Schwarz PETG" / "Glow PLA" give material and colour for the head suggestion
            hints = part_hints(model_settings)
            filaments = [{**hints.get(k + 1, {"type": None, "color": None}), **({} if k + 1 in nums else {"unused": True})}
                         for k in range(max(nums))]
    sliced = [p for p in plates if p["hasGcode"]]
    if not sliced and not plates and model_settings:
        count = len(re.findall(rb"<plate>", model_settings))
        plates = [{"index": i + 1, "hasGcode": False, "seconds": None, "filaments": [], "printerModel": None,
                   "modelId": None, "hasThumbnail": f"Metadata/plate_{i + 1}.png" in names} for i in range(count)]
    out["plates"] = plates or None
    out["projectFilaments"] = filaments
    out["projectProcess"] = project
    if sliced:
        out["kind"] = "slicedProject"
        out["printerModel"] = sliced[0].get("printerModel")
        out["estimate"] = _estimate(sliced[0].get("seconds"), None, None)
    else:
        out["kind"] = "project"
    return out


# Print settings a Bambu Studio / OrcaSlicer project brings along (MakerWorld profiles: fine layers, more walls,
# ironing …) – offered on the slice page to take over (app: ProjectProfileView). Page fields + expert options.
PROJECT_OPTIONS = ("ironing_type", "top_shell_layers", "bottom_shell_layers", "seam_position", "fuzzy_skin",
                   "only_one_wall_top", "top_surface_pattern", "wall_generator", "support_type", "support_threshold_angle")
_PATTERN = {"grid": "grid", "gyroid": "gyroid", "cubic": "cubic", "triangles": "triangles", "line": "lines",
            "lines": "lines", "rectilinear": "lines", "zig-zag": "lines", "alignedrectilinear": "lines"}


def project_process(cfg: dict) -> dict | None:
    """{layerHeight, wallLoops, infillDensity, infillPattern, support, options} from project_settings.config; None when
    the file brings no process settings."""
    def one(k):
        v = cfg.get(k)
        if isinstance(v, list):
            v = v[0] if v else None
        return str(v).strip() if v is not None else None
    if one("layer_height") is None and one("wall_loops") is None:
        return None
    out: dict = {"options": {}}
    with contextlib.suppress(ValueError, TypeError):
        lh = float(one("layer_height"))
        if 0.04 <= lh <= 0.6:
            out["layerHeight"] = round(lh, 3)
    with contextlib.suppress(ValueError, TypeError):
        w = int(float(one("wall_loops")))
        if 1 <= w <= 10:
            out["wallLoops"] = w
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        d = float(one("sparse_infill_density").rstrip("%"))
        if 0 <= d <= 100:
            out["infillDensity"] = int(round(d / 5) * 5)
    pat = _PATTERN.get((one("sparse_infill_pattern") or "").lower())
    if pat:
        out["infillPattern"] = pat
    if one("enable_support") is not None:
        out["support"] = "off" if one("enable_support") in ("0", "false") else \
            "buildPlateOnly" if one("support_on_build_plate_only") in ("1", "true") else "everywhere"
    # only values the slicer accepts and that differ from the Snapmaker U1 profile (else nothing to take over)
    from ..cloud.orcajob import catalog
    cat = catalog()
    for k in PROJECT_OPTIONS:
        v, o = one(k), cat.get(k)
        if v in (None, "", "nil") or o is None:
            continue
        if o["kind"] == "choice" and v not in [c[0] for c in o["choices"]]:
            continue
        if o["kind"] in ("int", "float"):
            try:
                if (o["min"] is not None and float(v) < o["min"]) or (o["max"] is not None and float(v) > o["max"]):
                    continue
            except ValueError:
                continue
        default = (o.get("vendor") or {}).get("snapmakerU1")
        if (default is not None and str(default).strip() == v) or v in ("none", "no ironing") \
                or (k.startswith("support_") and out.get("support") == "off"):
            continue
        out["options"][k] = v[:40]
    return out


_COLOR_WORDS = {"schwarz": "#1A1A1A", "black": "#1A1A1A", "weiß": "#F5F5F5", "weiss": "#F5F5F5", "white": "#F5F5F5",
                "rot": "#D32F2F", "red": "#D32F2F", "grün": "#2E7D32", "gruen": "#2E7D32", "green": "#2E7D32",
                "blau": "#1565C0", "blue": "#1565C0", "gelb": "#FBC02D", "yellow": "#FBC02D", "orange": "#EF6C00",
                "grau": "#808080", "grey": "#808080", "gray": "#808080", "silber": "#C0C0C0", "silver": "#C0C0C0",
                "gold": "#C9A227", "lila": "#7B1FA2", "violett": "#7B1FA2", "purple": "#7B1FA2", "pink": "#E91E63",
                "braun": "#6D4C41", "brown": "#6D4C41", "transparent": "#E0F7FA", "natur": "#EFE6D2"}


def part_hints(model_settings: bytes) -> dict[int, dict]:
    """Material and colour per extruder from the part names of a 3MF (OpenSCAD and similar tools name parts after
    their filament): {extruder: {"type": "PETG" | None, "color": "#…" | None}} – only where a name says something."""
    out: dict[int, dict] = {}
    text = model_settings.decode("utf-8", "replace")
    for m in re.finditer(r'<part\b[^>]*>(.*?)</part>', text, re.S):
        body = m.group(1)
        name = re.search(r'key="name" value="([^"]*)"', body)
        ext = re.search(r'key="extruder" value="(\d+)"', body)
        if not name or not ext:
            continue
        words = re.findall(r"[a-zäöüß]+", name.group(1).lower())
        typ = "PLA-Glow" if "glow" in words else next(
            (t for t in ("PETG", "PLA", "ASA", "ABS", "TPU", "PC", "PA") if t.lower() in words), None)
        color = next((_COLOR_WORDS[w] for w in words if w in _COLOR_WORDS), None)
        if typ or color:
            cur = out.setdefault(int(ext.group(1)), {"type": None, "color": None})
            cur["type"] = cur["type"] or typ
            cur["color"] = cur["color"] or color
    return out


def _small(z: zipfile.ZipFile, name: str, limit: int) -> bytes | None:
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limit:
        return None
    with z.open(info) as f:
        return f.read(limit)


# --- the library -------------------------------------------------------------------------------------------------------

async def run_check(path: Path) -> dict:
    """The Vorab-Check (preflight.scan) in a thread – {"v": …} alone for G-code it cannot read (no slicer settings), so
    it is not tried again. A failing check never stops an upload."""
    try:
        return await asyncio.to_thread(preflight.scan, path) or {"v": preflight.VERSION}
    except Exception:  # noqa: BLE001
        log.exception("Vorab-Check fehlgeschlagen: %s", path.name)
        return {"v": preflight.VERSION}


def gcode_thumbnail(path: Path, head: int = 3 * 1024 * 1024) -> bytes | None:
    """The largest PNG thumbnail (`; thumbnail begin WxH LEN` … `; thumbnail end`) in the first MB of a G-code."""
    import base64
    import binascii
    try:
        with open(path, "rb") as f:
            text = f.read(head).decode("ascii", "replace")
    except OSError:
        return None
    best, best_px = None, 0
    for m in re.finditer(r"^; thumbnail(?:_PNG)? begin (\d+)x(\d+) \d+\n(.*?)^; thumbnail(?:_PNG)? end", text, re.M | re.S):
        px = int(m.group(1)) * int(m.group(2))
        if px <= best_px:
            continue
        b64 = "".join(line[2:].strip() for line in m.group(3).splitlines() if line.startswith(";"))
        try:
            png = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            continue
        if png.startswith(b"\x89PNG"):
            best, best_px = png, px
    return best


class Library:
    def __init__(self, root: Path, max_bytes: int, max_file_bytes: int, eventlog: EventLog,
                 broadcast: Callable[[str, dict], None]) -> None:
        self.dir = root
        self.print_marks: dict[str, dict] = {}      # set by the library service (printmarks.py)
        self.incoming_dir = root / ".incoming"
        self.index_path = root / "library.json"
        self.max_bytes = max_bytes
        self.max_file_bytes = max_file_bytes
        self.eventlog = eventlog
        self.broadcast = broadcast
        self.items: dict[str, dict] = {}
        self.busy: dict[str, str] = {}
        self.good: preflight.GoodPrints | None = None   # set by the library service (the hub's prints marked good)

    # --- loading and saving ----------------------------------------------------------------------------------------
    def load(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        if self.incoming_dir.exists():
            for f in self.incoming_dir.iterdir():
                f.unlink(missing_ok=True)
        self.incoming_dir.mkdir(mode=0o700, exist_ok=True)
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            items = raw.get("items", []) if isinstance(raw, dict) else []
        except FileNotFoundError:
            items = []
        except (OSError, ValueError) as e:
            log.error("library.json nicht lesbar (%s) – Bibliothek startet leer, Dateien bleiben", e)
            aside = self.index_path.with_name(f"library.unreadable-{time.strftime('%Y%m%d-%H%M%S')}.json")
            with contextlib.suppress(OSError):
                os.replace(self.index_path, aside)
            items = []
        for it in items:
            if not isinstance(it, dict) or not ID_RE.match(str(it.get("id", ""))) or it.get("format") not in FORMAT.values():
                continue
            if not self.path_of(it).is_file():
                log.warning("Bibliothek: Datei von %s fehlt – Eintrag entfernt", it["id"])
                continue
            self.items[it["id"]] = it
        known = set()
        for it in self.items.values():
            known.add(self.path_of(it).name)
            known.add(f"{it['id']}.cover")
        for f in self.dir.iterdir():
            if f.is_file() and f.name not in known and f.name != "library.json" and not f.name.startswith("."):
                log.warning("Bibliothek: Datei ohne Eintrag gelöscht: %s", f.name)
                f.unlink(missing_ok=True)
        self.save()

    def save(self) -> None:
        ordered = sorted(self.items.values(), key=lambda i: i["added"])
        write_atomic(self.index_path, json.dumps({"version": 1, "items": ordered}, ensure_ascii=False).encode())

    def emit(self) -> None:
        self.broadcast("library", self.list_json())

    # --- access ----------------------------------------------------------------------------------------------------
    def path_of(self, it: dict) -> Path:
        ext = {"stl": ".stl", "obj": ".obj", "3mf": ".3mf", "gcode": ".gcode"}[it["format"]]
        return self.dir / f"{it['id']}{ext}"

    def set_cover(self, iid: str, data: bytes) -> dict:
        """A picture rendered on a phone for a model without one (POST /api/library/{id}/cover); never replaces an
        existing cover (3MF thumbnails, MakerWorld/Printables images)."""
        it = self.get(iid)
        if it.get("coverSize"):
            return it
        if len(data) > COVER_LIMIT:
            raise ValueError("too large")
        write_atomic(self.cover_path(it), data)
        it["coverSize"] = len(data)
        self.save()
        return it

    def cover_path(self, it: dict) -> Path:
        return self.dir / f"{it['id']}.cover"

    def get(self, iid: str) -> dict:
        it = self.items.get(iid) if ID_RE.match(iid or "") else None
        if it is None:
            raise item_not_found()
        return it

    def find_gcode(self, file: str, job: dict | None = None) -> dict | None:
        """The library G-code that is this printer file: same name (folder and cleaning aside) and – with a job
        {estimate, start} of the printer – the same version (printmarks.same_version: a later slice under the same name
        is another G-code). The newest when several fit."""
        from .printmarks import same_version
        hits = [i for i in self.items.values() if i["format"] == "gcode" and preflight.same_file(i["fileName"], file)
                and (job is None or same_version(i, job))]
        return max(hits, key=lambda i: i["added"]) if hits else None

    @staticmethod
    def can_be_good(it: dict | None) -> bool:
        """A G-code whose settings can become the comparison: checked with a fingerprint, or not checked yet."""
        c = (it or {}).get("check")
        return it is not None and (c is None or c.get("v") != preflight.VERSION or isinstance(c.get("fp"), dict))

    async def ensure_check(self, it: dict) -> dict | None:
        """The item's Vorab-Check – run now for G-code that came before the check (or an older check version)."""
        c = it.get("check")
        if it["format"] != "gcode" or (c and c.get("v") == preflight.VERSION):
            return c
        c = await run_check(self.path_of(it))
        if it["id"] in self.items:
            it["check"] = c
            self.save()
        return c

    def used_bytes(self) -> int:
        return sum(it["size"] + it.get("coverSize", 0) for it in self.items.values())

    def item_json(self, it: dict) -> dict:
        iid = it["id"]
        plates = None
        if it.get("plates"):
            plates = [{"index": p["index"], "hasGcode": p["hasGcode"], "seconds": p.get("seconds"),
                       "filaments": p.get("filaments", []), "printerModel": p.get("printerModel"),
                       "modelId": p.get("modelId"),
                       "thumbnail": f"/api/library/{iid}/plates/{p['index']}.png" if p.get("hasThumbnail") else None,
                       "problem": None} for p in it["plates"]]
        return {"id": iid, "name": it["name"], "fileName": it["fileName"], "format": it["format"], "kind": it["kind"],
                "size": it["size"], "added": it["added"], "source": it["source"],
                "sourceName": SOURCES.get(it["source"], it["source"]), "sourceId": it.get("sourceId"),
                "pageUrl": it.get("pageUrl"), "author": it.get("author"), "license": it.get("license"),
                "cover": f"/api/library/{iid}/cover" if it.get("coverSize") else None,
                "printed": self.print_marks.get(iid),     # „bereits gedruckt“ (printmarks.py)
                "printerModel": it.get("printerModel"), "estimate": it.get("estimate"), "plates": plates,
                "projectFilaments": it.get("projectFilaments"), "projectProcess": it.get("projectProcess"),
                "parentId": it.get("parentId"),
                "check": preflight.public(it.get("check"), self.good, iid),    # Vorab-Check (G-code)
                "busy": self.busy.get(iid)}

    def list_json(self) -> dict:
        items = sorted(self.items.values(), key=lambda i: i["added"], reverse=True)
        return {"items": [self.item_json(i) for i in items], "usedBytes": self.used_bytes(), "maxBytes": self.max_bytes}

    # --- busy ------------------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def using(self, iid: str, label: str):
        it = self.get(iid)
        if iid in self.busy:
            raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.")
        self.busy[iid] = label
        self.emit()
        try:
            yield it
        finally:
            self.busy.pop(iid, None)
            if iid in self.items:
                self.emit()

    # --- space (15.2) ----------------------------------------------------------------------------------------------
    def make_room(self, need: int) -> None:
        """Deletes the oldest entries that are not busy until `need` more bytes fit; else 413 library_full."""
        if need > self.max_bytes:
            raise library_full()
        changed = False
        while self.used_bytes() + need > self.max_bytes:
            candidates = sorted((i for i in self.items.values() if i["id"] not in self.busy), key=lambda i: i["added"])
            if not candidates:
                if changed:
                    self.save()
                    self.emit()
                raise library_full()
            victim = candidates[0]
            self._remove(victim)
            changed = True
            self.eventlog.add("warning", f"Bibliothek voll – gelöscht: {victim['name']}", SOURCE)
        if changed:
            self.save()
            self.emit()

    # --- changes ---------------------------------------------------------------------------------------------------
    def incoming(self, suffix: str = ".part") -> Path:
        self.incoming_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self.incoming_dir / f"{secrets.token_hex(8)}{suffix}"

    async def add_file(self, tmp: Path, *, name: str, file_name: str, source: str, source_id: str | None = None,
                       page_url: str | None = None, author: str | None = None, license: str | None = None,  # noqa: A002
                       cover: bytes | None = None, parent_id: str | None = None, estimate: dict | None = None,
                       check: dict | None = None) -> dict:
        """Checks the arrived file, makes room and moves it into the library. The temp file is gone afterwards. G-code
        gets its Vorab-Check (preflight.py) – `check` when the caller already ran it."""
        try:
            ext = extension(file_name)
            if ext is None:
                raise not_a_model(file_name)
            fmt = FORMAT[ext]
            size = tmp.stat().st_size
            if size > self.max_file_bytes:
                raise filecheck.too_large(file_name, size, self.max_file_bytes)
            try:
                meta = await asyncio.to_thread(inspect, tmp, fmt)
            except BadContent:
                raise not_a_model(file_name) from None
            if cover is None and fmt == "gcode":
                # the slicer's own picture in the G-code (OrcaSlicer/Bambu Studio; MakerSlice draws one when the Mac's
                # Orca CLI could not) – G-code uploaded without its model had no picture at all (2026-12-13)
                cover = await asyncio.to_thread(gcode_thumbnail, tmp)
            cover = cover if cover and len(cover) <= COVER_LIMIT else None
            if fmt == "gcode" and check is None:
                check = await run_check(tmp)
            self.make_room(size + (len(cover) if cover else 0))
            iid = "l" + secrets.token_hex(8)
            it = {"id": iid, "name": clean_name(name) or Path(file_name).stem[:120] or "Modell",
                  "fileName": safe_file_name(file_name), "format": fmt, "kind": meta["kind"], "size": size,
                  "added": round(time.time(), 3), "source": source, "sourceId": source_id, "pageUrl": page_url,
                  "author": clean_name(author, 80) or None, "license": clean_name(license, 120) or None,
                  "printerModel": meta["printerModel"], "estimate": estimate or meta["estimate"],
                  "plates": meta["plates"], "projectFilaments": meta["projectFilaments"],
                  "projectProcess": meta.get("projectProcess"), "parentId": parent_id,
                  "coverSize": 0, **({"check": check} if check else {})}
            target = self.path_of(it)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
            if cover:
                write_atomic(self.cover_path(it), cover)
                it["coverSize"] = len(cover)
            self.items[iid] = it
            self.save()
            self.emit()
            return it
        finally:
            tmp.unlink(missing_ok=True)

    def _remove(self, it: dict) -> None:
        self.path_of(it).unlink(missing_ok=True)
        self.cover_path(it).unlink(missing_ok=True)
        self.items.pop(it["id"], None)

    def delete(self, iid: str) -> None:
        it = self.get(iid)
        if iid in self.busy:
            raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.")
        self._remove(it)
        self.save()
        self.emit()

    def rename(self, iid: str, name) -> dict:
        it = self.get(iid)
        if not isinstance(name, str) or not (clean := clean_name(name)) or len(name.strip()) > 120:
            from ..errors import invalid
            raise invalid("Der Name muss 1–120 Zeichen lang sein.", "name")
        it["name"] = clean
        self.save()
        self.emit()
        return it
