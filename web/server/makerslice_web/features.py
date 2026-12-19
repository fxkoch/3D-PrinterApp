"""The parts of version 0.2 (API.md 13.2). Each package may offer

    setup(app)            routes (registered before the static files)
    service(app)          async generator for app.cleanup_ctx (runs after the hub is up, in the order below)
    session(app) -> dict  its block in GET /api/session → features.<name>
    snapshot(app) -> dict entries for the SSE hello → features

and reaches the shared objects through the app keys below and those of app.py/hub.py/eventlog.py/uploads.py."""
from __future__ import annotations

import importlib

from aiohttp import web

from .errors import invalid
from .outbound import Outbound
from .vault import Vault

# Order matters: later parts use earlier ones (cloud → library, share → preview, alerts → hub/eventlog, shop → library).
# "users" first: its middleware decides owner / member / no access before anything else runs.
FEATURES = ("users", "discover", "library", "cloud", "calibration", "preview", "share", "alerts", "guest", "shop")

OUTBOUND = web.AppKey("outbound", Outbound)
VAULT = web.AppKey("vault", Vault)


def modules() -> list[tuple[str, object]]:
    return [(name, importlib.import_module(f"{__package__}.{name}")) for name in FEATURES]


def install(app: web.Application) -> None:
    for _, mod in modules():
        if hasattr(mod, "setup"):
            mod.setup(app)
        if hasattr(mod, "service"):
            app.cleanup_ctx.append(mod.service)


def session(app: web.Application) -> dict:
    return {name: mod.session(app) for name, mod in modules() if hasattr(mod, "session")}


def snapshot(app: web.Application) -> dict:
    out: dict = {}
    for _, mod in modules():
        if hasattr(mod, "snapshot"):
            try:
                out.update(mod.snapshot(app))
            except KeyError:
                pass  # part not started yet
    return out


async def json_body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise invalid("Ungültige Anfrage.") from None
    if not isinstance(body, dict):
        raise invalid("Ungültige Anfrage.")
    return body
