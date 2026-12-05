"""Gastzugang mit PIN – a public link + PIN for one person (e.g. the owner's girlfriend), agreed with netzpi:
own listener 127.0.0.1:8097, Tailscale Funnel on HTTPS 10000 only while at least one access is usable (root helper
makerslice-guest-funnel.path/.service), rights "view" or "control" (pause / resume / cancel only), expiry ≤ 90 days,
PIN lock, every login and action logged and sent to netzpi (source "makerslice-zugang").

Hub routes (tailnet only, like every hub route):
    GET    /api/guests              list + funnel state
    POST   /api/guests              {name, days, rights, pin?} → {guest, link, pin}   (link and PIN shown once)
    PATCH  /api/guests/{gid}        {active?, days?, rights?, resetPin?} → {guest, pin?}
    DELETE /api/guests/{gid}"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from urllib.parse import urlsplit

from aiohttp import web

from ..errors import ApiError, invalid
from ..share.funnel import Funnel
from .store import MAX_DAYS, RIGHTS, GuestStore

log = logging.getLogger("makerslice.guest")

GUEST_HOST, GUEST_PORT, PUBLIC_PORT = "127.0.0.1", 8097, 10000
TICK = 30.0


class GuestAccess:
    def __init__(self, store: GuestStore, funnel: Funnel, guests, origin: str) -> None:
        self.store = store
        self.funnel = funnel
        self.guests = guests
        self.origin = origin

    def public_json(self, g: dict) -> dict:
        now = time.time()
        if not g["active"]:
            state, text = "off", g.get("disabledReason") or "Ausgeschaltet."
        elif now >= g["expiresAt"]:
            state, text = "expired", "Abgelaufen."
        else:
            state = "on"
            text = ("Öffentlich erreichbar" if self.funnel.public else "Öffentliche Adresse wird eingeschaltet …") + \
                f" · {self.guests.count(g['id'])} angemeldet"
        return {"id": g["id"], "name": g["name"], "rights": g["rights"], "active": g["active"], "state": state,
                "text": text, "createdAt": int(g["createdAt"]), "expiresAt": int(g["expiresAt"]),
                "lastLoginAt": g.get("lastLoginAt") and int(g["lastLoginAt"]),
                "lastActionAt": g.get("lastActionAt") and int(g["lastActionAt"]),
                "failTotal": g.get("failTotal", 0), "sessions": self.guests.count(g["id"])}

    def link(self, token: str) -> str:
        return f"{self.origin}/z/{token}/"

    def sync(self) -> None:
        self.guests.purge()
        self.funnel.want(self.store.any_usable())

    async def loop(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            try:
                self.sync()
                self.funnel.refresh()
            except Exception:  # noqa: BLE001
                log.exception("Gastzugang-Prüfung fehlgeschlagen")


ACCESS = web.AppKey("guest_access", GuestAccess)


def _days(v) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= MAX_DAYS:
        raise invalid(f"Gültigkeit: 1 bis {MAX_DAYS} Tage.", "days")
    return v


async def list_guests(request: web.Request) -> web.Response:
    a = request.app[ACCESS]
    return web.json_response({"guests": [a.public_json(g) for g in a.store.guests], "funnel": a.funnel.state,
                              "maxDays": MAX_DAYS, "rights": list(RIGHTS)})


async def create_guest(request: web.Request) -> web.Response:
    from ..features import json_body
    a = request.app[ACCESS]
    body = await json_body(request)
    rights = body.get("rights", "view")
    if rights not in RIGHTS:
        raise invalid("Ungültige Rechte.", "rights")
    pin = body.get("pin") or None
    if pin is not None and not (isinstance(pin, str) and len(pin) == 6 and pin.isdigit()):
        raise invalid("Die PIN hat genau 6 Ziffern.", "pin")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise invalid("Bitte einen Namen eintragen.", "name")
    g, token, pin = await asyncio.to_thread(a.store.create, name, _days(body.get("days")), rights, pin)
    a.sync()
    log.info("Gastzugang %s angelegt (%s, %s Tage)", g["id"], rights, body.get("days"))
    return web.json_response({"guest": a.public_json(g), "link": a.link(token), "pin": pin}, status=201)


async def patch_guest(request: web.Request) -> web.Response:
    from ..features import json_body
    a = request.app[ACCESS]
    body = await json_body(request)
    kw = {}
    if "active" in body:
        if not isinstance(body["active"], bool):
            raise invalid("Ungültiger Wert.", "active")
        kw["active"] = body["active"]
    if "days" in body:
        kw["days"] = _days(body["days"])
    if "rights" in body:
        if body["rights"] not in RIGHTS:
            raise invalid("Ungültige Rechte.", "rights")
        kw["rights"] = body["rights"]
    try:
        g, pin = await asyncio.to_thread(a.store.update, request.match_info["gid"], reset_pin=body.get("resetPin") is True, **kw)
    except KeyError:
        raise ApiError(404, "not_found", "Diesen Zugang gibt es nicht mehr.") from None
    a.sync()
    out = {"guest": a.public_json(g)}
    if pin:
        out["pin"] = pin
    return web.json_response(out)


async def delete_guest(request: web.Request) -> web.Response:
    a = request.app[ACCESS]
    try:
        await asyncio.to_thread(a.store.delete, request.match_info["gid"])
    except KeyError:
        raise ApiError(404, "not_found", "Diesen Zugang gibt es nicht mehr.") from None
    a.sync()
    return web.json_response({"ok": True})


GID = r"{gid:g[0-9a-f]{16}}"


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/guests", list_guests)
    r.add_post("/api/guests", create_guest)
    r.add_patch(f"/api/guests/{GID}", patch_guest)
    r.add_delete(f"/api/guests/{GID}", delete_guest)


async def service(app: web.Application):
    from ..alerts import ALERTS
    from ..app import CONFIG
    from ..eventlog import EVENTLOG
    from ..hub import HUB
    from .server import Guests, create_guest_app
    cfg = app[CONFIG]
    host = urlsplit(cfg.viewer_origin).hostname or "localhost"
    origin = f"https://{host}:{PUBLIC_PORT}"
    store = GuestStore(cfg.state_dir)
    await asyncio.to_thread(store.load)
    alerts = app.get(ALERTS)
    spool = getattr(alerts, "spool", None)
    guests = Guests(store, app[HUB], app[EVENTLOG], spool, origin)
    funnel = Funnel(cfg.state_dir / "guest-funnel" / "wanted", cfg.guest_funnel_state)
    access = GuestAccess(store, funnel, guests, origin)
    funnel.want(store.any_usable(), force=True)   # also "off" at every start
    app[ACCESS] = access
    hosts = frozenset({f"{host}:{PUBLIC_PORT}", host, f"127.0.0.1:{cfg.guest_port}", f"localhost:{cfg.guest_port}"})
    guest_app = create_guest_app(guests, cfg.live_dir.parent / "guest", hosts)
    runner = web.AppRunner(guest_app, access_log=None, handle_signals=False)
    await runner.setup()
    site = web.TCPSite(runner, GUEST_HOST, cfg.guest_port, reuse_address=True)
    await site.start()
    log.info("Gast-Listener auf %s:%d", GUEST_HOST, cfg.guest_port)
    task = asyncio.create_task(access.loop())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await runner.cleanup()


def session(app: web.Application) -> dict:
    return {"maxDays": MAX_DAYS, "rights": list(RIGHTS), "publicPort": PUBLIC_PORT}
