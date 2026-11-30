"""Part B – Bibliothek und Import (API.md 15): models and G-code on the Pi (2 GB, oldest first), imports from
Printables/MakerWorld, own uploads, sending from the library; the Bambu account for MakerWorld (bambu_account.py)."""
from __future__ import annotations

import asyncio
import contextlib

from aiohttp import web

from .imports import Imports
from .store import EXTENSIONS, Library

LIBRARY = web.AppKey("library", Library)
IMPORTS = web.AppKey("imports", Imports)


def setup(app: web.Application) -> None:
    from .. import bambu_account
    from . import routes
    routes.setup(app)
    bambu_account.setup(app)


async def _clean_loop(imports: Imports) -> None:
    while True:
        await asyncio.sleep(30)
        imports.clean()


async def service(app: web.Application):
    from .. import bambu_account
    from ..app import CONFIG, EVENTS
    from ..discover import DISCOVER
    from ..eventlog import EVENTLOG
    from ..features import OUTBOUND
    cfg = app[CONFIG]
    lib = Library(cfg.library_dir, cfg.library_bytes, cfg.max_upload_bytes, app[EVENTLOG], app[EVENTS].broadcast)
    await asyncio.to_thread(lib.load)
    account = bambu_account.create(app)
    imports = Imports(lib, app[DISCOVER], account, app[OUTBOUND], app[EVENTLOG], app[EVENTS].broadcast)
    app[LIBRARY], app[IMPORTS] = lib, imports
    task = asyncio.create_task(_clean_loop(imports))
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await imports.close()


def session(app: web.Application) -> dict:
    from ..app import CONFIG
    cfg = app[CONFIG]
    return {"maxBytes": cfg.library_bytes, "maxFileBytes": cfg.max_upload_bytes, "extensions": list(EXTENSIONS)}


def snapshot(app: web.Application) -> dict:
    return {"imports": app[IMPORTS].list_json()}
