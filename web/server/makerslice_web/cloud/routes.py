"""Routes of cloud slicing (API.md 16.2/16.5/16.7). The GitHub token goes in once and never comes back out. The local
slice worker (the owner's Mac) fetches jobs and returns results under /api/slice/worker – owner only."""
from __future__ import annotations

import time

from aiohttp import web

from ..errors import ApiError, invalid, not_found
from ..features import OUTBOUND, json_body
from . import CLOUD, SLICES
from .github import GitHub
from .worker import MAX_GCODE, POLL_MAX

JOB = r"{id:[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,24}-[0-9a-f]{6}}"


def _config(request: web.Request) -> dict:
    return {**request.app[CLOUD].config_json(), "worker": request.app[SLICES].worker.status_json()}


async def get_config(request: web.Request) -> web.Response:
    return web.json_response(_config(request))


async def put_config(request: web.Request) -> web.Response:
    settings = request.app[CLOUD]
    settings.update(await json_body(request))
    return web.json_response(_config(request))


async def check(request: web.Request) -> web.Response:
    """Like CloudSliceClient.verify: repository, workflow on the branch; reads the token's expiry on the way."""
    settings = request.app[CLOUD]
    try:
        gh = GitHub(request.app[OUTBOUND], settings)
        branch, info = await gh.verify()
    except ApiError as e:
        settings.record_check(False, e.message)
    else:
        settings.record_check(True, f"Bereit – Workflow gefunden (Branch „{branch}“).", private=info.get("private"),
                              branch=branch)
        settings.daily_warning()
    return web.json_response(_config(request))


async def start(request: web.Request) -> web.Response:
    job = await request.app[SLICES].start(await json_body(request))
    return web.json_response({"job": job.to_json()}, status=201)


async def names_start(request: web.Request) -> web.Response:
    return web.json_response({"job": request.app[SLICES].start_names(await json_body(request))}, status=202)


async def names_get(request: web.Request) -> web.Response:
    return web.json_response({"job": request.app[SLICES].names_job(request.match_info["id"])})


async def list_jobs(request: web.Request) -> web.Response:
    return web.json_response({"jobs": request.app[SLICES].list_json()})


async def get_job(request: web.Request) -> web.Response:
    return web.json_response({"job": request.app[SLICES].get(request.match_info["id"]).to_json()})


async def cancel_job(request: web.Request) -> web.Response:
    job = await request.app[SLICES].cancel(request.match_info["id"])
    return web.json_response({"job": job.to_json()})


# --- 16.7 local slice worker ------------------------------------------------------------------------------------------
async def worker_status(request: web.Request) -> web.Response:
    return web.json_response({"worker": request.app[SLICES].worker.status_json()})


async def worker_next(request: web.Request) -> web.Response:
    q = request.query
    try:
        wait = min(POLL_MAX, max(0.0, float(q.get("wait", "20"))))
    except ValueError:
        raise invalid("Ungültige Wartezeit.", "wait") from None
    offer = await request.app[SLICES].worker.poll(q.get("name", "")[:40], q.get("orca", "")[:20], wait)
    if offer is None:
        return web.Response(status=204)
    return web.json_response({"job": {"id": offer.id, "kind": offer.kind, "files": sorted(offer.files)}})


async def worker_file(request: web.Request) -> web.StreamResponse:
    offer = request.app[SLICES].worker.claimed(request.match_info["id"])
    path = offer.files.get(request.match_info["name"])
    if path is None or not path.is_file():
        raise not_found("Datei nicht gefunden.")
    return web.FileResponse(path, headers={"Cache-Control": "no-store"})


async def worker_beat(request: web.Request) -> web.Response:
    request.app[SLICES].worker.claimed(request.match_info["id"])
    return web.json_response({"ok": True})


async def worker_result(request: web.Request) -> web.Response:
    """The G-code as a stream straight to disk (the service has 150 MB – a plate's G-code can be several hundred)."""
    worker = request.app[SLICES].worker
    offer = worker.claimed(request.match_info["id"])
    if offer.gcode is None:
        raise not_found("Dieser Auftrag liefert keinen G-Code.")
    size = 0
    with offer.gcode.open("wb") as f:
        async for chunk in request.content.iter_chunked(1 << 16):
            size += len(chunk)
            if size > MAX_GCODE:
                raise ApiError(413, "too_large", "G-Code zu groß.")
            f.write(chunk)
            offer.beat = time.time()
    return web.json_response({"ok": True, "bytes": size})


async def worker_hello(request: web.Request) -> web.Response:
    body = await json_body(request)
    request.app[SLICES].worker.hello(str(body.get("name") or "")[:40], str(body.get("orca") or "")[:20], body.get("templates"))
    return web.json_response({"ok": True})


async def worker_done(request: web.Request) -> web.Response:
    request.app[SLICES].worker.finish(request.match_info["id"], await json_body(request))
    return web.json_response({"ok": True})


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/cloud", get_config)
    r.add_put("/api/cloud", put_config)
    r.add_post("/api/cloud/check", check)
    r.add_post("/api/slice", start)
    r.add_get("/api/slice/jobs", list_jobs)
    r.add_get(f"/api/slice/jobs/{JOB}", get_job)
    r.add_delete(f"/api/slice/jobs/{JOB}", cancel_job)
    r.add_post("/api/names-plate", names_start)
    r.add_get(f"/api/names-plate/{JOB}", names_get)
    r.add_get("/api/slice/worker", worker_status)
    r.add_get("/api/slice/worker/next", worker_next)
    r.add_post("/api/slice/worker/hello", worker_hello)
    r.add_get(f"/api/slice/worker/{JOB}/files/{{name:[A-Za-z0-9._-]{{1,40}}}}", worker_file)
    r.add_post(f"/api/slice/worker/{JOB}/beat", worker_beat)
    r.add_put(f"/api/slice/worker/{JOB}/result.gcode", worker_result)
    r.add_post(f"/api/slice/worker/{JOB}/done", worker_done)
