"""Part F – 3D-Vorschau „So wird es fertig“ (API.md 19): the running print's G-code, read-only from the printer, parsed
in a child process into the compact MSPV binary; served to the hub and (for its own share only) the public viewer."""
from __future__ import annotations

import asyncio

from aiohttp import web

from .cache import PreviewCache
from .fetch import PreviewManager
from .parser import MAX_SEGMENTS

PREVIEW = web.AppKey("preview", PreviewManager)


def setup(app: web.Application) -> None:
    from . import routes
    routes.setup(app)


async def service(app: web.Application):
    from ..app import CONFIG, EVENTS
    from ..hub import HUB
    cache = PreviewCache(app[CONFIG].cache_dir)
    await asyncio.to_thread(cache.prepare)
    mgr = PreviewManager(app[HUB], cache, app[EVENTS].broadcast)
    app[PREVIEW] = mgr
    app[HUB].observers.append(mgr.observe)
    yield
    if mgr.observe in app[HUB].observers:
        app[HUB].observers.remove(mgr.observe)
    await mgr.close()


def session(app: web.Application) -> dict:
    return {"maxSegments": MAX_SEGMENTS}
