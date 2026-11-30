"""Part A – Entdecken (API.md 14): search MakerWorld and Printables directly, model details, portal list, image proxy."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from aiohttp import web

from ..errors import invalid, not_found
from ..features import OUTBOUND
from ..outbound import Outbound
from . import makerworld, printables
from .common import PortalFailed
from .images import ImageCache
from .portals import grouped

PAGE_SIZE = 30
SOURCE_TIMEOUT = 15.0
DETAIL_TTL = 600.0
DETAIL_MAX = 20
SOURCES = {"all": "Alle", "makerWorld": "MakerWorld", "printables": "Printables"}
ORDERS = {"relevance": "Relevanz", "popular": "Beliebt", "newest": "Neu", "rating": "Bewertung"}


def public(model: dict) -> dict:
    return {k: v for k, v in model.items() if not k.startswith("_")}


def interleave(a: list, b: list) -> list:
    out = []
    for i in range(max(len(a), len(b))):
        if i < len(a):
            out.append(a[i])
        if i < len(b):
            out.append(b[i])
    return out


class Discover:
    def __init__(self, ob: Outbound, images: ImageCache) -> None:
        self.ob = ob
        self.images = images
        self.details: OrderedDict[tuple[str, str], tuple[float, dict]] = OrderedDict()

    async def search(self, q: str, source: str, order: str, page: int) -> dict:
        tasks = {}
        if source in ("all", "makerWorld"):
            tasks["makerWorld"] = makerworld.search(self.ob, q, order, page, PAGE_SIZE)
        if source in ("all", "printables"):
            tasks["printables"] = printables.search(self.ob, q, order, page, PAGE_SIZE)
        names = list(tasks)
        outs = await asyncio.gather(*(asyncio.wait_for(t, SOURCE_TIMEOUT) for t in tasks.values()),
                                    return_exceptions=True)
        results: dict[str, list] = {}
        notes, more = [], False
        for name, out in zip(names, outs):
            label = SOURCES[name]
            if isinstance(out, PortalFailed):
                notes.append(f"{label}: {out}")
            elif isinstance(out, (asyncio.TimeoutError, TimeoutError)):
                notes.append(f"{label}: {label} ist nicht erreichbar: Zeitüberschreitung")
            elif isinstance(out, BaseException):
                if isinstance(out, asyncio.CancelledError):
                    raise out
                notes.append(f"{label}: {label} antwortet nicht wie erwartet.")
            else:
                results[name], full = out
                more = more or full
        merged = interleave(results.get("makerWorld", []), results.get("printables", []))
        return {"results": merged, "notes": notes, "more": more}

    async def model(self, source: str, model_id: str) -> dict:
        """The full ModelDetail (with private `_…` fields), 10 minutes in memory (≤ 20)."""
        key = (source, model_id)
        hit = self.details.get(key)
        if hit and time.monotonic() - hit[0] < DETAIL_TTL:
            self.details.move_to_end(key)
            return hit[1]
        fetch = makerworld.detail if source == "makerWorld" else printables.detail
        try:
            model = await asyncio.wait_for(fetch(self.ob, model_id), SOURCE_TIMEOUT)
        except (asyncio.TimeoutError, TimeoutError):
            raise PortalFailed(f"{SOURCES[source]} ist nicht erreichbar: Zeitüberschreitung") from None
        self.details[key] = (time.monotonic(), model)
        while len(self.details) > DETAIL_MAX:
            self.details.popitem(last=False)
        return model


DISCOVER = web.AppKey("discover", Discover)


# --- Routes -------------------------------------------------------------------------------------------------------------

async def search(request: web.Request) -> web.Response:
    q = request.query
    text = (q.get("q") or "").strip()
    if len(text) > 100:
        raise invalid("Der Suchtext ist zu lang (höchstens 100 Zeichen).", "q")
    source, order = q.get("source", "all"), q.get("order", "popular")
    if source not in SOURCES:
        raise invalid("Unbekannte Quelle.", "source")
    if order not in ORDERS:
        raise invalid("Unbekannte Sortierung.", "order")
    page = q.get("page", "0")
    if not page.isdigit() or int(page) > 200:
        raise invalid("Ungültige Seite.", "page")
    return web.json_response(await request.app[DISCOVER].search(text, source, order, int(page)))


def _model_route(source: str):
    async def handler(request: web.Request) -> web.Response:
        try:
            model = await request.app[DISCOVER].model(source, request.match_info["id"])
        except PortalFailed as e:
            raise e.api() from None
        return web.json_response({"model": public(model)})
    return handler


async def image(request: web.Request) -> web.Response:
    src = request.query.get("src", "")
    try:
        w = int(request.query.get("w", "400"))
    except ValueError:
        w = 400
    got = await request.app[DISCOVER].images.get(src, w)
    if got is None:
        raise not_found()
    data, ctype, etag = got
    headers = {"Cache-Control": "private, max-age=86400", "ETag": etag}
    if request.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers=headers)
    return web.Response(body=data, content_type=ctype, headers=headers)


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/discover/search", search)
    r.add_get("/api/discover/models/makerWorld/{id:[0-9]{1,12}}", _model_route("makerWorld"))
    r.add_get("/api/discover/models/printables/{id:[0-9]{1,12}}", _model_route("printables"))
    r.add_get("/api/img", image)


async def service(app: web.Application):
    from ..app import CONFIG
    images = ImageCache(app[CONFIG].cache_dir, app[OUTBOUND])
    await asyncio.to_thread(images.load)
    app[DISCOVER] = Discover(app[OUTBOUND], images)
    yield


def session(app: web.Application) -> dict:
    return {"sources": [{"id": k, "name": v} for k, v in SOURCES.items()],
            "orders": [{"id": k, "name": v} for k, v in ORDERS.items()],
            "defaultOrder": "popular", "pageSize": PAGE_SIZE, "portals": grouped()}
