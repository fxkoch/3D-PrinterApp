"""Hub routes of the 3D preview (API.md 19.5)."""
from __future__ import annotations

from pathlib import Path

from aiohttp import web

from ..errors import not_found
from ..hub import HUB
from . import PREVIEW
from .cache import KEY_RE


async def get_preview(request: web.Request) -> web.Response:
    rt = request.app[HUB].runtime(request.match_info["id"])
    return web.json_response({"preview": request.app[PREVIEW].request(rt.conn.id)})


async def send_bin(request: web.Request, bin_path: Path, key: str, headers: dict | None = None) -> web.StreamResponse:
    """The finished file streamed (gzip copy when the browser takes it), ETag = key, 304 on a match."""
    etag = f'"{key}"'
    base = {"ETag": etag, **(headers or {})}
    if request.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers=base)
    gz = bin_path.with_name(bin_path.name + ".gz")
    use_gz = "gzip" in request.headers.get("Accept-Encoding", "").lower() and gz.is_file()
    path = gz if use_gz else bin_path
    try:
        f = open(path, "rb")  # noqa: SIM115 – closed below
    except OSError:
        raise not_found() from None
    with f:
        size = Path(path).stat().st_size
        resp = web.StreamResponse(headers={**base, "Content-Type": "application/octet-stream",
                                           "Content-Length": str(size)})
        if use_gz:
            resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
        await resp.prepare(request)
        if request.method != "HEAD":
            while chunk := f.read(256 * 1024):
                await resp.write(chunk)
        await resp.write_eof()
    return resp


async def get_bin(request: web.Request) -> web.StreamResponse:
    rt = request.app[HUB].runtime(request.match_info["id"])
    key = request.query.get("key", "")
    mgr = request.app[PREVIEW]
    if not KEY_RE.match(key) or mgr.ready_key(rt.conn.id) != key:
        raise not_found()
    return await send_bin(request, mgr.cache.bin_path(key), key, {"Cache-Control": "private, no-cache"})


async def library_preview(request: web.Request) -> web.Response:
    """Preview of a G-code in the library (API.md 19.6): state, built once on first request."""
    from ..library import LIBRARY
    lib = request.app[LIBRARY]
    it = lib.get(request.match_info["id"])
    if it["kind"] != "gcode":
        raise not_found("Nur für G-Code.")
    return web.json_response({"preview": request.app[PREVIEW].library_request(it, lib.path_of(it), it.get("printerModel"))})


async def library_bin(request: web.Request) -> web.StreamResponse:
    key = request.query.get("key", "")
    mgr = request.app[PREVIEW]
    if not KEY_RE.match(key) or mgr.library_key(request.match_info["id"]) != key:
        raise not_found()
    return await send_bin(request, mgr.cache.bin_path(key), key, {"Cache-Control": "private, max-age=3600"})


def setup(app: web.Application) -> None:
    app.router.add_get("/api/printers/{id}/preview", get_preview)
    app.router.add_get(r"/api/library/{id:l[0-9a-f]{16}}/preview", library_preview)
    app.router.add_get(r"/api/library/{id:l[0-9a-f]{16}}/preview.bin", library_bin)
    app.router.add_get("/api/printers/{id}/preview.bin", get_bin)
