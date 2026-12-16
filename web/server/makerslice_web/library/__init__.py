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


MARKS_EVERY = 90.0


async def _marks_loop(app: web.Application, lib: Library) -> None:
    """„Bereits gedruckt“: every 90 s the job histories of the online printers (kept in jobs-history.json, so the marks
    stay while a printer is off), matched against the library (printmarks.marks)."""
    import json
    import logging
    from ..app import CONFIG
    from .printmarks import marks
    log = logging.getLogger("makerslice.library")
    path = app[CONFIG].state_dir / "jobs-history.json"
    try:
        known = json.loads(path.read_text())
        known = known if isinstance(known, dict) else {}
    except (OSError, ValueError):
        known = {}
    while True:
        try:
            from ..hub import HUB
            hub = app.get(HUB)
            changed = False
            for pid, rt in list(getattr(hub, "runtimes", {}).items()):
                if not rt.online or not hasattr(rt.driver, "history"):
                    continue
                with contextlib.suppress(Exception):
                    jobs = await asyncio.wait_for(rt.driver.history(80), 15)
                    rows = [{"file": j["file"], "status": j["status"], "start": j.get("start"), "end": j.get("end"),
                             "estimate": j.get("estimate"), "printer": rt.conn.name} for j in jobs]
                    if rows != known.get(pid):
                        known[pid] = rows
                        changed = True
            if changed:
                with contextlib.suppress(OSError):
                    path.write_text(json.dumps(known))
            new = marks(list(lib.items.values()), [j for rows in known.values() for j in rows])
            if new != lib.print_marks:
                lib.print_marks = new
                lib.emit()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 – marks are a nicety, never a reason to stop
            log.exception("Druck-Markierungen")
        await asyncio.sleep(MARKS_EVERY)


async def service(app: web.Application):
    from .. import bambu_account
    from ..app import CONFIG, EVENTS
    from ..discover import DISCOVER
    from ..eventlog import EVENTLOG
    from ..features import OUTBOUND
    cfg = app[CONFIG]
    lib = Library(cfg.library_dir, cfg.library_bytes, cfg.max_upload_bytes, app[EVENTLOG], app[EVENTS].broadcast)
    await asyncio.to_thread(lib.load)
    from ..hub import HUB
    if HUB in app:
        # Vorab-Check: prints marked „Gut geworden“ live with the hub (history), the G-codes and their checks here
        lib.good, app[HUB].library = app[HUB].good, lib
    account = bambu_account.create(app)
    imports = Imports(lib, app[DISCOVER], account, app[OUTBOUND], app[EVENTLOG], app[EVENTS].broadcast)
    app[LIBRARY], app[IMPORTS] = lib, imports
    tasks = [asyncio.create_task(_clean_loop(imports)), asyncio.create_task(_marks_loop(app, lib))]
    yield
    for task in tasks:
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
