"""Hub routes of the shares (API.md 17.2) – tailnet only, like every hub route."""
from __future__ import annotations

from aiohttp import web

from ..features import json_body
from ..hub import HUB
from . import SHARES

SID = r"{sid:s[0-9a-f]{16}}"


async def list_shares(request: web.Request) -> web.Response:
    sh = request.app[SHARES]
    return web.json_response({"shares": sh.list_json(), "funnel": sh.funnel.state})


async def create_share(request: web.Request) -> web.Response:
    rt = request.app[HUB].runtime(request.match_info["id"])
    body = {}
    if request.can_read_body:
        body = await json_body(request)
    share, created = request.app[SHARES].create(rt, body.get("title"))
    return web.json_response({"share": share}, status=201 if created else 200)


async def patch_share(request: web.Request) -> web.Response:
    body = await json_body(request)
    return web.json_response({"share": request.app[SHARES].rename(request.match_info["sid"], body.get("title"))})


async def delete_share(request: web.Request) -> web.Response:
    return web.json_response({"share": request.app[SHARES].revoke(request.match_info["sid"])})


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/shares", list_shares)
    r.add_post("/api/printers/{id}/share", create_share)
    r.add_patch(f"/api/shares/{SID}", patch_share)
    r.add_delete(f"/api/shares/{SID}", delete_share)
