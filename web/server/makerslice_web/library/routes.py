"""Routes of the library (API.md 15.4) and the MakerWorld account (15.6)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from .. import filecheck, threemf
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
    return web.json_response(result)


async def send_item(request: web.Request) -> web.Response:
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    body = await json_body(request)
    pid, mode, plate, typ = _send_args(it, body)
    if mode == "print" and body.get("confirm") is not True:
        raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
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
