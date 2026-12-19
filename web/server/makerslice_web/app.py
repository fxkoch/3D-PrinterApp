"""aiohttp application: access guard, error format, security headers, static files and the core API routes.

Feature modules plug in through `setup(app)` (see README.md, "Aufbau"): printers/commands/files (hub.py), uploads
(uploads.py), camera (camera.py), log (eventlog.py) and the event stream (sse.py).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time

from aiohttp import web

from . import VERSION, constants, ecoflow, features, memguard, tibber
from .assets import Assets, accepts_gzip
from .config import Config
from .drivers.base import close_http
from .errors import FORBIDDEN_ORIGIN_TEXT, INTERNAL_TEXT, UNAUTHORIZED_TEXT, ApiError, not_found
from .eventlog import EVENTLOG, EventLog
from .eventlog import setup as log_routes
from .features import OUTBOUND, VAULT
from .hub import HUB, PrinterHub
from .hub import setup as hub_routes
from .sse import EventHub
from .outbound import Outbound
from .power import outbound_fetch
from .store import PrinterStore
from .uploads import UPLOADS, UploadManager
from .uploads import setup as upload_routes
from .vault import Vault

log = logging.getLogger("makerslice.app")

CONFIG = web.AppKey("config", Config)
EVENTS = web.AppKey("events", EventHub)
ASSETS = web.AppKey("assets", Assets)
USER = "makerslice.user"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Answers of this size and kind travel as gzip (API.md 1, "Caching"): /api/library 46 → 6 KB, /api/session 10 → 3 KB.
COMPRESS_MIN = 1024
COMPRESS_TYPES = frozenset({"application/json", "text/plain", "text/html"})
CSP = ("default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; script-src 'self'; style-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def _is_api(request: web.Request) -> bool:
    return request.path.startswith("/api/")


def _error_response(request: web.Request, err: ApiError) -> web.Response:
    if _is_api(request) or request.path == "/healthz":
        return web.json_response(err.to_json(), status=err.status)
    return web.Response(status=err.status, text=err.message, content_type="text/plain", charset="utf-8")


@web.middleware
async def error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except ApiError as e:
        return _error_response(request, e)
    except web.HTTPException as e:
        if e.status < 400:
            raise
        if e.status == 404:
            err = not_found()
        elif e.status == 405:
            err = ApiError(405, "invalid", "Methode nicht erlaubt.")
        elif e.status == 413:
            err = ApiError(413, "too_large", "Die Anfrage ist zu groß.")
        else:
            err = ApiError(e.status, "invalid", "Ungültige Anfrage.")
        return _error_response(request, err)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Fehler bei %s %s", request.method, request.path)
        return _error_response(request, ApiError(500, "internal", INTERNAL_TEXT))


@web.middleware
async def compress_middleware(request: web.Request, handler):
    """gzip for larger JSON and text answers when the browser can. Not for files, images, the event stream (they are
    no plain `web.Response`) and not for answers that already are packed or carry their own validator."""
    resp = await handler(request)
    if (type(resp) is web.Response and resp.status == 200 and isinstance(resp.body, bytes)
            and len(resp.body) >= COMPRESS_MIN and resp.content_type in COMPRESS_TYPES
            and "Content-Encoding" not in resp.headers and "ETag" not in resp.headers and accepts_gzip(request)):
        resp.enable_compression(web.ContentCoding.gzip)
        resp.headers["Vary"] = "Accept-Encoding"
    return resp


@web.middleware
async def guard_middleware(request: web.Request, handler):
    """API.md 1.1: Host, Tailscale login, Origin + X-MakerSlice on writes."""
    cfg = request.app[CONFIG]
    if request.headers.get("Host", "") not in cfg.allowed_hosts:
        raise ApiError(421, "bad_host", "Unbekannte Adresse.")
    if request.path == "/healthz":
        return await handler(request)
    login = request.headers.get("Tailscale-User-Login") or cfg.dev_user
    if not login:
        raise ApiError(401, "unauthorized", UNAUTHORIZED_TEXT)
    if cfg.allowed_logins and login not in cfg.allowed_logins:
        raise ApiError(403, "forbidden", f"Kein Zugriff für {login}.")
    if request.method not in SAFE_METHODS:
        if request.headers.get("Origin") not in cfg.allowed_origins or request.headers.get("X-MakerSlice") != "1":
            raise ApiError(403, "forbidden_origin", FORBIDDEN_ORIGIN_TEXT)
    request[USER] = {"login": login, "name": request.headers.get("Tailscale-User-Name") or login}
    return await handler(request)


async def _security_headers(request: web.Request, response: web.StreamResponse) -> None:
    h = response.headers
    h.setdefault("Content-Security-Policy", CSP)
    h["X-Content-Type-Options"] = "nosniff"
    h.setdefault("Referrer-Policy", "no-referrer")    # the shop page sends its origin to PayPal (shop/public.py)
    h["X-Frame-Options"] = "DENY"
    if _is_api(request):
        # 0.2 exceptions (API.md 1): image proxy and preview data set their own caching.
        own = request.path == "/api/img" or request.path.endswith("/preview.bin")
        if not (own and "Cache-Control" in h):
            h["Cache-Control"] = "no-store"
    else:
        h.setdefault("Cache-Control", "no-cache")


# --- Core routes -------------------------------------------------------------------------------------------------------

async def healthz(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def session(request: web.Request) -> web.Response:
    cfg = request.app[CONFIG]
    return web.json_response({
        "user": request[USER],
        "version": VERSION,
        "publicOrigin": cfg.public_origin,
        **constants.session_constants(cfg.max_upload_bytes),
        "features": features.session(request.app),
    })


def _file(path: str, content_type: str | None = None):
    """One fixed file of web/static at a fixed address (manifest, icons)."""
    async def handler(request: web.Request) -> web.StreamResponse:
        assets = request.app[ASSETS]
        target = assets.locate(path)
        if target is None:
            raise not_found()
        return await assets.respond(request, target, content_type=content_type)
    return handler


async def index_page(request: web.Request) -> web.StreamResponse:
    return await request.app[ASSETS].index(request)


async def static_file(request: web.Request) -> web.StreamResponse:
    """/static/… and /static/v/<version>/… (assets.py): the same files; only the address with the current version may
    be kept by the browser without asking again."""
    assets = request.app[ASSETS]
    target = assets.locate(request.match_info["path"])
    if target is None:
        raise not_found()
    return await assets.respond(request, target, keep=request.match_info.get("version") == assets.version())


# --- Lifecycle ---------------------------------------------------------------------------------------------------------

def _prepare_dirs(cfg: Config) -> None:
    for d in (cfg.state_dir, cfg.cache_dir):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    # Leftovers of an upload interrupted by a restart (API.md 11).
    shutil.rmtree(cfg.upload_dir, ignore_errors=True)
    cfg.upload_dir.mkdir(mode=0o700)
    # 0.2: temporary folders of imports, cloud jobs and the preview download (API.md 11).
    for sub in ("import", "cloud", "preview/tmp"):
        shutil.rmtree(cfg.cache_dir / sub, ignore_errors=True)


async def _memguard_ctx(app: web.Application):
    task = asyncio.create_task(memguard.watch(app[CONFIG].rss_limit_mb))
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def _daily_backup_loop(store: PrinterStore) -> None:
    while True:
        await asyncio.sleep(1800)
        try:
            store.daily_copy()
        except OSError as e:
            log.error("Tägliche Sicherung fehlgeschlagen: %s", e)


async def _services_ctx(app: web.Application):
    """Printer runtimes, uploads, event log and the daily backup run while the app runs."""
    cfg = app[CONFIG]
    events = app[EVENTS]
    eventlog = EventLog(cfg.state_dir, notify=events.broadcast)
    store = PrinterStore(cfg.state_dir, cfg.seed)
    hub = PrinterHub(store, eventlog, allow_loopback=cfg.allow_loopback_printers, broadcast=events.broadcast,
                     watchers=lambda: events.count)
    uploads = UploadManager(hub, cfg.upload_dir, cfg.max_upload_bytes)
    hub.print_upload_pending = uploads.print_pending
    app[EVENTLOG], app[HUB], app[UPLOADS] = eventlog, hub, uploads
    outbound = Outbound(cfg.test_endpoints)
    app[OUTBOUND], app[VAULT] = outbound, Vault(cfg.state_dir)
    if cfg.power_prices:
        hub.power.start(outbound_fetch(outbound))      # spot prices for the plans (API.md 23.1); stopped in hub.close()
        # EcoFlow STREAM (API.md 24.3): same switch – never on dev/test servers; asks only once keys are entered
        hub.solar.start(ecoflow.outbound_fetch(outbound))
        # Tibber (API.md 26): same switch; asks only once the owner entered the access token
        hub.tibber.start(tibber.outbound_fetch(outbound))

    def counted(n: int) -> None:
        if n:
            hub.wake_all()  # first viewer: fresh state at once, then the fast polling cadence
    events.on_count_change = counted
    events.snapshot = lambda: {"printers": hub.printers_json(), "states": hub.states_json(),
                               "uploads": uploads.list_json(), "lastLogId": eventlog.last_id, "serverTime": time.time(),
                               "features": features.snapshot(app)}
    eventlog.add("info", f"MakerSlice Web gestartet (Version {VERSION})", "MakerSlice")
    await hub.start()
    uploads.start()
    backup = asyncio.create_task(_daily_backup_loop(store))
    with contextlib.suppress(OSError):
        store.daily_copy()
    yield
    backup.cancel()
    events.close_all()
    await uploads.close()
    await hub.close()
    await eventlog.close()
    await outbound.close()
    await close_http()


async def _on_shutdown(app: web.Application) -> None:
    app[EVENTS].close_all()


async def events_stream(request: web.Request) -> web.StreamResponse:
    from .users import USERS, still_allowed
    check = (lambda: still_allowed(request)) if USERS in request.app else None
    return await request.app[EVENTS].handle(request, check)


def create_app(cfg: Config) -> web.Application:
    _prepare_dirs(cfg)
    app = web.Application(middlewares=[compress_middleware, error_middleware, guard_middleware],
                          client_max_size=constants.JSON_BODY_LIMIT)
    app[CONFIG] = cfg
    app[ASSETS] = Assets(cfg.static_dir, cfg.live_dir)
    app[EVENTS] = EventHub()
    app.on_response_prepare.append(_security_headers)
    app.on_shutdown.append(_on_shutdown)
    app.cleanup_ctx.append(_memguard_ctx)
    app.cleanup_ctx.append(_services_ctx)

    app.router.add_get("/healthz", healthz)
    app.router.add_get("/api/session", session)
    app.router.add_get("/api/events", events_stream)
    hub_routes(app)
    ecoflow.setup(app)                                # /api/energy (owner: PUT/DELETE, users.OWNER_ONLY)
    tibber.setup(app)                                 # /api/energy/tibber (owner only)
    upload_routes(app)
    log_routes(app)
    features.install(app)
    app.router.add_get("/", index_page)
    app.router.add_get("/manifest.webmanifest", _file("manifest.webmanifest", "application/manifest+json"))
    app.router.add_get("/apple-touch-icon.png", _file("icons/apple-touch-icon.png"))
    app.router.add_get("/favicon.ico", _file("icons/icon-192.png", "image/png"))
    # The versioned address first: "v" is no folder of web/static. The 3D renderer of the viewer page (two fixed
    # files of web/live, API.md 19.6) is found by assets.locate under both addresses.
    app.router.add_get("/static/v/{version:[0-9a-f]{12}}/{path:.+}", static_file)
    app.router.add_get("/static/{path:.+}", static_file)
    return app
