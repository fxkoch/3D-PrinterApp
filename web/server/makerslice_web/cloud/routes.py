"""Routes of cloud slicing (API.md 16.2/16.5). The GitHub token goes in once and never comes back out."""
from __future__ import annotations

from aiohttp import web

from ..errors import ApiError
from ..features import OUTBOUND, json_body
from . import CLOUD, SLICES
from .github import GitHub

JOB = r"{id:[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,24}-[0-9a-f]{6}}"


async def get_config(request: web.Request) -> web.Response:
    return web.json_response(request.app[CLOUD].config_json())


async def put_config(request: web.Request) -> web.Response:
    settings = request.app[CLOUD]
    settings.update(await json_body(request))
    return web.json_response(settings.config_json())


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
    return web.json_response(settings.config_json())


async def start(request: web.Request) -> web.Response:
    job = await request.app[SLICES].start(await json_body(request))
    return web.json_response({"job": job.to_json()}, status=201)


async def list_jobs(request: web.Request) -> web.Response:
    return web.json_response({"jobs": request.app[SLICES].list_json()})


async def get_job(request: web.Request) -> web.Response:
    return web.json_response({"job": request.app[SLICES].get(request.match_info["id"]).to_json()})


async def cancel_job(request: web.Request) -> web.Response:
    job = await request.app[SLICES].cancel(request.match_info["id"])
    return web.json_response({"job": job.to_json()})


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/cloud", get_config)
    r.add_put("/api/cloud", put_config)
    r.add_post("/api/cloud/check", check)
    r.add_post("/api/slice", start)
    r.add_get("/api/slice/jobs", list_jobs)
    r.add_get(f"/api/slice/jobs/{JOB}", get_job)
    r.add_delete(f"/api/slice/jobs/{JOB}", cancel_job)
