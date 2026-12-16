"""Routes of the library (API.md 15.4) and the MakerWorld account (15.6)."""
from __future__ import annotations

import asyncio
import json
import math
import shutil
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from .. import childproc, filecheck, threemf
from ..discover.images import sniff
from ..errors import ApiError, invalid, not_found
from ..features import json_body
from ..uploads import UPLOADS, read_body_to
from . import IMPORTS, LIBRARY
from .store import SOURCE, extension, not_a_model

ITEM = r"{id:l[0-9a-f]{16}}"


def _not_sliced(name: str) -> ApiError:
    return ApiError(415, "not_gcode", f"„{name}“ ist noch nicht geslict. Bitte erst slicen.", title="Nicht geslict")


async def list_items(request: web.Request) -> web.Response:
    return web.json_response(request.app[LIBRARY].list_json())


async def get_item(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    return web.json_response({"item": lib.item_json(lib.get(request.match_info["id"]))})


async def patch_item(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    body = await json_body(request)
    it = lib.rename(request.match_info["id"], body.get("name"))
    return web.json_response({"item": lib.item_json(it)})


async def delete_item(request: web.Request) -> web.Response:
    request.app[LIBRARY].delete(request.match_info["id"])
    return web.Response(status=204)


async def item_file(request: web.Request) -> web.StreamResponse:
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    resp = web.FileResponse(lib.path_of(it), chunk_size=256 * 1024)
    resp.content_type = "application/octet-stream"
    resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(it['fileName'], safe='')}"
    return resp


# usable area: the U1 measures its bed from 3 to 267 mm, purge line at y = 1 mm → 264 × 264
BEDS = {"snapmakerU1": [264, 264, 265], "kobraS1": [244, 244, 245]}


async def split_item(request: web.Request) -> web.Response:
    """Too large for the printer: cut into pieces with dowel holes, pack them onto plates, one 3MF per plate in the
    library (cloud/meshcut.py, API.md 15.8). Never scales."""
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    body = await json_body(request)
    if it["kind"] != "model" or it["format"] not in ("stl", "obj"):
        raise ApiError(409, "unsupported", "Teilen geht nur mit STL- oder OBJ-Modellen.")
    bed = BEDS.get(body.get("printerModel") or "snapmakerU1")
    if bed is None:
        raise invalid("Unbekannter Drucker.", "printerModel")
    # "Zerschneiden" on the page: the cuts chosen there, otherwise the automatic split of a model that is too large
    cuts = body.get("cuts")
    if cuts is not None:
        if not isinstance(cuts, list) or not 1 <= len(cuts) <= 3 or any(
                not isinstance(c, dict) or c.get("axis") not in ("x", "y", "z") or isinstance(c.get("at"), bool)
                or not isinstance(c.get("at"), (int, float)) or not math.isfinite(c["at"]) or not 0 < c["at"] < 2000
                for c in cuts):
            raise invalid("Ungültige Schnitte (1 bis 3, je Achse und Position in mm).", "cuts")
        cuts = [{"axis": "xyz".index(c["axis"]), "at": float(c["at"])} for c in cuts]
    if not isinstance(body.get("dowels", True), bool) or not isinstance(body.get("layFlat", True), bool):
        raise invalid("Ungültiger Wert.", "dowels")
    m = body.get("matrix")
    if m is not None and (not isinstance(m, list) or len(m) != 9 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 10 for v in m)):
        raise invalid("Ungültige Lage.", "matrix")
    head = body.get("head", 0)
    if not isinstance(head, int) or isinstance(head, bool) or not 0 <= head <= 3:
        raise invalid("Ungültiger Druckkopf.", "head")
    if it["id"] in lib.busy:
        raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt. Bitte warten.")
    work = lib.incoming("")
    work.mkdir(mode=0o700)
    try:
        with lib.using(it["id"], "Teilen"):
            params = work / "cut.json"
            params.write_text(json.dumps({"input": str(lib.path_of(it)), "format": it["format"], "matrix": m, "bed": bed,
                                          "outDir": str(work), "name": it["name"], "head": head, "cuts": cuts,
                                          "dowels": body.get("dowels", True), "layFlat": body.get("layFlat", True)},
                                         ensure_ascii=False))
            try:
                out = await childproc.run("meshcut", "cloud.meshcut", [str(params)], timeout=900)
                result = json.loads(out.strip().splitlines()[-1])
            except childproc.ChildError as e:
                raise ApiError(422, "split_failed", f"Teilen fehlgeschlagen: {e}") from None
            items = []
            n = len(result["plates"])
            for k, plate in enumerate(result["plates"]):
                what = f"{plate['pieces']} Teil{'e' if plate['pieces'] != 1 else ''}" + (f", {plate['pins']} Dübel" if plate["pins"] else "")
                items.append(await lib.add_file(Path(plate["file"]), name=f"{it['name']} – Platte {k + 1} von {n} ({what})",
                                                file_name=f"{Path(it['fileName']).stem}_platte{k + 1}.3mf", source="split",
                                                parent_id=it["id"]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    lib.emit()
    return web.json_response({"items": [lib.item_json(x) for x in items], "pieces": result["pieces"], "pins": result["pins"]})


async def item_size(request: web.Request) -> web.Response:
    """Outer size of an STL/OBJ model in mm (for "Zerschneiden": where the cuts can go). Child process like the cut."""
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    if it["kind"] != "model" or it["format"] not in ("stl", "obj"):
        raise ApiError(409, "unsupported", "Zerschneiden geht nur mit STL- oder OBJ-Modellen.")
    work = lib.incoming("")
    work.mkdir(mode=0o700)
    try:
        params = work / "size.json"
        params.write_text(json.dumps({"mode": "bounds", "input": str(lib.path_of(it)), "format": it["format"]}))
        try:
            out = await childproc.run("meshcut", "cloud.meshcut", [str(params)], timeout=300)
            result = json.loads(out.strip().splitlines()[-1])
        except childproc.ChildError as e:
            raise ApiError(422, "unreadable", f"Modell nicht lesbar: {e}") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return web.json_response(result)


async def put_cover(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    data = await request.read()
    if sniff(data) not in ("image/png", "image/jpeg") or len(data) > 300 * 1024:
        raise invalid("Bitte ein PNG- oder JPEG-Bild bis 300 KB.", "cover")
    try:
        await asyncio.to_thread(lib.set_cover, request.match_info["id"], data)
    except ValueError:
        raise invalid("Bild zu groß.", "cover") from None
    lib.emit()
    return web.json_response({"item": lib.item_json(lib.get(request.match_info["id"]))})


async def item_cover(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    if not it.get("coverSize"):
        raise not_found()
    try:
        data = await asyncio.to_thread(lib.cover_path(it).read_bytes)
    except OSError:
        raise not_found() from None
    ctype = sniff(data)
    if ctype is None:
        raise not_found()
    return web.Response(body=data, content_type=ctype)


async def item_plate(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    if it["format"] != "3mf":
        raise not_found()
    png = await asyncio.to_thread(threemf.plate_png, lib.path_of(it), int(request.match_info["n"]))
    if png is None:
        raise not_found()
    return web.Response(body=png, content_type="image/png")


async def upload(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    q = request.query
    name, encoding = q.get("name", ""), q.get("encoding", "identity")
    if not name or len(name) > 255 or "/" in name or "\\" in name or "\0" in name:
        raise invalid("Ungültiger Dateiname.", "name")
    if extension(name) is None:
        raise not_a_model(name)
    if encoding not in ("gzip", "identity"):
        raise invalid("Ungültige Anfrage.", "encoding")
    if request.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
        raise invalid("Ungültige Anfrage.")
    length = request.content_length
    size = int(q["size"]) if q.get("size", "").isdigit() else None
    known = size if encoding == "gzip" else (length if length is not None else size)
    for n in (length, size):
        if n is not None and n > lib.max_file_bytes:
            raise filecheck.too_large(name, n, lib.max_file_bytes)
    if known:
        lib.make_room(known)
    tmp = lib.incoming()
    try:
        await read_body_to(request, tmp, name, gzip=encoding == "gzip", length=length, max_bytes=lib.max_file_bytes)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    ext = extension(name) or ""
    it = await lib.add_file(tmp, name=name[: len(name) - len(ext)], file_name=name, source="upload")
    lib.eventlog.add("info", f"Hochgeladen: {it['name']}", SOURCE)
    return web.json_response({"item": lib.item_json(it)}, status=201)


async def start_import(request: web.Request) -> web.Response:
    job = await request.app[IMPORTS].start(await json_body(request))
    return web.json_response({"job": job.to_json()}, status=202)


async def list_imports(request: web.Request) -> web.Response:
    return web.json_response({"jobs": request.app[IMPORTS].list_json()})


async def get_import(request: web.Request) -> web.Response:
    return web.json_response({"job": request.app[IMPORTS].get(request.match_info["id"]).to_json()})


async def cancel_import(request: web.Request) -> web.Response:
    job = await request.app[IMPORTS].cancel(request.match_info["id"])
    return web.json_response({"job": job.to_json()})


def _send_args(it: dict, body: dict) -> tuple[str, str, int | None, str]:
    if it["kind"] not in ("gcode", "slicedProject"):
        raise _not_sliced(it["name"])
    mode = body.get("mode")
    if mode not in ("print", "upload"):
        raise invalid("Ungültiger Modus.", "mode")
    plate = body.get("plate")
    if plate is not None and (not isinstance(plate, int) or isinstance(plate, bool) or not 1 <= plate <= 999):
        raise invalid("Ungültige Platte.", "plate")
    pid = body.get("printerId")
    if not isinstance(pid, str):
        raise not_found("Drucker nicht gefunden.")
    return pid, mode, plate, "3mf" if it["format"] == "3mf" else "gcode"


async def check_item(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    body = await json_body(request)
    pid, mode, plate, typ = _send_args(it, body)
    model, model_id = it.get("printerModel"), None
    if typ == "3mf":
        sliced = [p for p in it.get("plates") or [] if p.get("hasGcode")]
        chosen = next((p for p in sliced if p["index"] == plate), None) if plate else (sliced[0] if len(sliced) == 1 else None)
        if chosen is not None:
            model, model_id = chosen.get("printerModel") or model, chosen.get("modelId")
    result = request.app[UPLOADS].check({"printerId": pid, "name": it["fileName"], "type": typ, "mode": mode,
                                         "size": it["size"], "plate": plate, "printerModel": model, "modelId": model_id})
    # Enough filament on the counted spools? (spools.py) – only for plain G-code, the grams per head are in its header.
    if typ == "gcode":
        from ..hub import HUB
        from ..spools import needs_from_header
        hub = request.app[HUB]
        needs = await asyncio.to_thread(needs_from_header, Path(lib.path_of(it)))
        rt = hub.runtimes.get(pid)
        types = [f"{f.type or ''}-{f.subType or ''}".upper() if f.present else None
                 for f in (rt.status.filaments if rt and rt.status else [])]
        result["filamentNeeds"] = needs
        from ..spools import materials_from_header
        result["fileMaterials"] = await asyncio.to_thread(materials_from_header, Path(lib.path_of(it)))
        result["cost"] = hub.spools.cost(pid, needs, [f.type if f.present else None
                                                      for f in (rt.status.filaments if rt and rt.status else [])])
        result["spoolWarnings"] = hub.spools.warnings(pid, needs, types)
        from .. import gcodecheck
        result["objectWarnings"], parts = await asyncio.to_thread(gcodecheck.scan_file, Path(lib.path_of(it)))
        # material + electricity for the slicer's time (costs.py), per part with more than one object
        result["printCost"] = hub.costs.estimate(pid, rt.conn.model if rt else it.get("printerModel"), result["cost"],
                                                 (it.get("estimate") or {}).get("seconds"), parts)
        used_heads = {i for i, g in enumerate(needs or []) if g > 0}
        result["calibrationWarnings"] = hub.offset_warnings(pid, used_heads) + hub.dry_warnings(pid, used_heads)
        result["preflightWarnings"] = ((await lib.ensure_check(it)) or {}).get("hints") or []     # Vorab-Check
    return web.json_response(result)


async def send_item(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    body = await json_body(request)
    pid, mode, plate, typ = _send_args(it, body)
    if mode == "print" and body.get("confirm") is not True:
        raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
    if body.get("headMap") is not None and mode == "print" and typ == "gcode":
        # which spool prints which head of the file (U1: set right before the start)
        from ..hub import HUB
        from ..spools import check_head_map, needs_from_header
        needs = await asyncio.to_thread(needs_from_header, Path(lib.path_of(it))) or []
        try:
            head_map = check_head_map(body["headMap"], {i for i, g in enumerate(needs) if g > 0} or None)
        except ValueError as e:
            raise invalid(str(e), "headMap") from None
        if head_map:
            request.app[HUB].next_map[pid] = head_map
    with lib.using(it["id"], "Senden"):
        job = await request.app[UPLOADS].submit_local(pid, Path(lib.path_of(it)), name=it["fileName"], type=typ,
                                                      mode=mode, plate=plate, source_label="Bibliothek")
    return web.json_response({"job": job.to_json()}, status=201)


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/library", list_items)
    r.add_post("/api/library/upload", upload)
    r.add_post("/api/library/import", start_import)
    r.add_get("/api/library/imports", list_imports)
    r.add_get(r"/api/library/imports/{id:i[0-9a-f]{16}}", get_import)
    r.add_delete(r"/api/library/imports/{id:i[0-9a-f]{16}}", cancel_import)
    r.add_get(f"/api/library/{ITEM}", get_item)
    r.add_patch(f"/api/library/{ITEM}", patch_item)
    r.add_delete(f"/api/library/{ITEM}", delete_item)
    r.add_get(f"/api/library/{ITEM}/file", item_file)
    r.add_get(f"/api/library/{ITEM}/cover", item_cover)
    r.add_post(f"/api/library/{ITEM}/cover", put_cover)
    r.add_get(f"/api/library/{ITEM}" + r"/plates/{n:\d{1,3}}.png", item_plate)
    r.add_post(f"/api/library/{ITEM}/check", check_item)
    r.add_post(f"/api/library/{ITEM}/send", send_item)
    r.add_post(f"/api/library/{ITEM}/split", split_item)
    r.add_get(f"/api/library/{ITEM}/size", item_size)
