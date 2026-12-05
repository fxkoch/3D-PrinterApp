"""The public guest listener on 127.0.0.1:8097 (Tailscale Funnel HTTPS 10000 forwards to it only while a guest
access is usable). Its own aiohttp Application: a fixed list of paths under /z/<token>/, every other request – an
unknown, deactivated or expired link, another path or method, a wrong Host, an internal error – gets a bare 404 with
an empty body. No route reaches the hub listener (8095); the hub is only called in-process through a narrow API
(status, camera picture, pause/resume/cancel)."""
from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import logging
import re
import secrets
import time
from pathlib import Path

from aiohttp import web

from ..share.limits import Limits, short_ip
from ..share.viewer import live_values
from .store import LOCK_SECONDS, GuestStore

log = logging.getLogger("makerslice.guest")

SESSION_SECONDS = 12 * 3600
COOKIE = "mz_s"
PATH_RE = re.compile(r"/z/([A-Za-z0-9_-]{43})/(|login|logout|state\.json|cmd|guest\.js|guest\.css|cam/([0-9])\.jpg)")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
HEADERS = {
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Server": "zugang",
}
COMMANDS = {"pause": ("Druck pausiert", "info"), "resume": ("Druck fortgesetzt", "info"),
            "cancel": ("Druck abgebrochen", "warnung")}


def empty(status: int = 404) -> web.Response:
    return web.Response(status=status, body=b"")


def see_other(location: str) -> web.Response:
    return web.Response(status=303, headers={"Location": location}, body=b"")


def client_ip(request: web.Request) -> str:
    """X-Forwarded-For is trusted only from 127.0.0.1 (tailscaled's Funnel proxy); its last entry is the client."""
    peer = request.remote or "?"
    if peer not in ("127.0.0.1", "::1"):
        return peer
    xff = request.headers.get("X-Forwarded-For", "")
    for part in reversed([p.strip() for p in xff.split(",") if p.strip()]):
        try:
            return str(ipaddress.ip_address(part.split("%")[0]))
        except ValueError:
            break
    return peer


def coarse_net(ip: str) -> str:
    """For messages and 'new network' detection: 203.0.x.x / 2001:db8:abcd:…"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "unbekannt"
    if a.version == 4:
        return ".".join(str(a).split(".")[:2]) + ".x.x"
    return ":".join(a.exploded.split(":")[:3]) + ":…"


class Guests:
    """Everything the guest listener may do – nothing more."""

    def __init__(self, store: GuestStore, hub, eventlog, spool, origin: str) -> None:
        self.store = store
        self.hub = hub
        self.eventlog = eventlog
        self.spool = spool
        self.origin = origin.rstrip("/")
        self.sessions: dict[str, dict] = {}

    # --- sessions ------------------------------------------------------------------------------------------------------
    def new_session(self, g: dict, net: str) -> str:
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {"gid": g["id"], "epoch": g["epoch"], "until": time.time() + SESSION_SECONDS, "net": net}
        return sid

    def session_guest(self, request: web.Request, g: dict) -> dict | None:
        sid = request.cookies.get(COOKIE, "")
        s = self.sessions.get(sid)
        if s is None or s["gid"] != g["id"] or s["epoch"] != g["epoch"] or time.time() > s["until"]:
            return None
        return s

    def end_session(self, request: web.Request) -> None:
        self.sessions.pop(request.cookies.get(COOKIE, ""), None)

    def purge(self) -> None:
        now = time.time()
        for sid, s in list(self.sessions.items()):
            g = self.store.get(s["gid"])
            if g is None or g["epoch"] != s["epoch"] or not self.store.usable(g, now) or now > s["until"]:
                del self.sessions[sid]

    def count(self, gid: str) -> int:
        return sum(1 for s in self.sessions.values() if s["gid"] == gid)

    # --- notifications -------------------------------------------------------------------------------------------------
    async def notify(self, g: dict, stufe: str, art: str, titel: str, text: str = "", drucker: str | None = None) -> None:
        level = {"info": "info", "warnung": "warning", "alarm": "error"}[stufe]
        self.eventlog.add(level, f"{titel}" + (f" – {text}" if text else ""), "Gastzugang", None)
        if self.spool is None or not self.spool.available:
            return
        try:
            await asyncio.to_thread(self.spool.deliver, stufe=stufe, art=art, drucker=drucker, titel=titel, text=text,
                                    quelle="makerslice-zugang")
        except Exception as e:  # noqa: BLE001 – a message must never break the guest page
            log.warning("Meldung an netzpi fehlgeschlagen: %s", e)

    # --- data ----------------------------------------------------------------------------------------------------------
    def printers(self) -> list:
        return list(self.hub.runtimes.values())

    def state(self, g: dict) -> dict:
        out = []
        for i, rt in enumerate(self.printers()[:10]):
            st = rt.status if rt.online else None
            values = live_values(st, rt.conn.name) if st is not None else {
                "title": rt.conn.name, "state": "offline", "stateText": "Nicht erreichbar", "progress": 0.0}
            camera = st is not None and rt.driver.capabilities(st)["camera"] == "snapshot"
            values.update({"index": i, "name": rt.conn.name, "camera": camera,
                           "file": (st.fileName or "").rsplit("/", 1)[-1] if st is not None else "",
                           "canPause": st is not None and st.state == "printing",
                           "canResume": st is not None and st.state == "paused",
                           "canCancel": st is not None and st.state in ("printing", "paused") and not st.isIdle})
            out.append(values)
        return {"name": g["name"], "rights": g["rights"], "expiresAt": int(g["expiresAt"]), "printers": out,
                "now": int(time.time())}

    def picture(self, index: int) -> bytes | None:
        ps = self.printers()
        if not 0 <= index < len(ps):
            return None
        feed = self.hub.watch_camera(ps[index].conn.id)
        if feed is None:
            return None
        kind, jpeg = feed.picture()
        return jpeg if kind == "frame" else None


GUESTS = web.AppKey("guests_obj", Guests)
LIMITS = web.AppKey("guest_limits", Limits)
HOSTS = web.AppKey("guest_hosts", frozenset)
ASSETS = web.AppKey("guest_assets", dict)


@web.middleware
async def guard(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException as e:
        return empty(429 if e.status == 429 else 404)
    except Exception:  # noqa: BLE001 – never an error page
        log.exception("Gast-Anfrage fehlgeschlagen")
        return empty(404)


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    for k, v in HEADERS.items():
        response.headers[k] = v


def _page(title: str, body: str, token: str) -> web.Response:
    doc = ("<!doctype html><html lang=\"de\"><head><meta charset=\"utf-8\">"
           "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
           "<meta name=\"robots\" content=\"noindex\"><meta name=\"referrer\" content=\"no-referrer\">"
           f"<title>{html.escape(title)}</title><link rel=\"stylesheet\" href=\"/z/{token}/guest.css\"></head>"
           f"<body>{body}</body></html>")
    return web.Response(text=doc, content_type="text/html", charset="utf-8")


def _login_page(token: str, message: str | None = None) -> web.Response:
    msg = f"<p class=\"err\">{html.escape(message)}</p>" if message else ""
    body = (f"<main class=\"login\"><h1>MakerSlice</h1><p>Zugang zur Drucker-Zentrale</p>{msg}"
            f"<form method=\"post\" action=\"/z/{token}/login\" autocomplete=\"off\">"
            "<label for=\"pin\">PIN</label>"
            "<input id=\"pin\" name=\"pin\" type=\"password\" inputmode=\"numeric\" pattern=\"[0-9]{6}\" maxlength=\"6\" "
            "autocomplete=\"one-time-code\" required autofocus>"
            "<button type=\"submit\">Anmelden</button></form>"
            "<p class=\"note\">Anmeldungen und Aktionen werden protokolliert und dem Besitzer gemeldet.</p></main>")
    return _page("MakerSlice – Anmelden", body, token)


def _app_page(token: str) -> web.Response:
    body = (f"<main id=\"app\" data-base=\"/z/{token}/\"><header><h1>Drucker</h1>"
            f"<form method=\"post\" action=\"/z/{token}/logout\"><button type=\"submit\" class=\"plain\">Abmelden</button></form>"
            "</header><div id=\"list\"><p class=\"muted\">Lädt …</p></div>"
            "<p class=\"note\">Anmeldungen und Aktionen werden protokolliert und dem Besitzer gemeldet.</p></main>"
            f"<script type=\"module\" src=\"/z/{token}/guest.js\"></script>")
    return _page("MakerSlice", body, token)


def _same_origin(request: web.Request, origin: str) -> bool:
    got = request.headers.get("Origin", "")
    return got == origin or got in (f"http://{request.host}",) and request.host.startswith(("127.0.0.1:", "localhost:"))


async def handle(request: web.Request) -> web.StreamResponse:
    app = request.app
    limits: Limits = app[LIMITS]
    ip = client_ip(request)
    if not limits.allow_request(ip):
        return empty(429)
    if request.host not in app[HOSTS]:
        return empty(404)
    m = PATH_RE.fullmatch(request.raw_path.split("?", 1)[0])
    if m is None:
        return empty(404)
    token, name, cam = m.group(1), m.group(2), m.group(3)
    guests: Guests = app[GUESTS]
    g = guests.store.by_token(token)
    if g is None:
        return empty(404)
    method = request.method

    if name in ("guest.js", "guest.css") and method in ("GET", "HEAD"):
        data, ctype = app[ASSETS][name]
        return web.Response(body=data, headers={"Content-Type": ctype})

    if name == "" and method in ("GET", "HEAD"):
        return _app_page(token) if guests.session_guest(request, g) else _login_page(token)

    if name == "login" and method == "POST":
        if not _same_origin(request, guests.origin):
            return empty(404)
        wait = guests.store.locked_for(g, ip)
        if wait > 0:
            return _login_page(token, f"Zu viele falsche Versuche – bitte in {int(wait // 60) + 1} Minuten erneut.")
        form = await request.post()
        pin = str(form.get("pin", ""))[:12]
        net = coarse_net(ip)
        result = await asyncio.to_thread(guests.store.check_pin, g, pin, ip, net)
        if result == "ok":
            new = g.pop("_newNet", False)
            log.info("Gast %s angemeldet (%s)", g["id"], short_ip(ip))
            await guests.notify(g, "warnung" if new and g["knownNets"][:-1] else "info", "zugang",
                                f"Zugang {g['name']}: angemeldet" + (" (neues Netz)" if new and g["knownNets"][:-1] else ""),
                                f"Netz {net}")
            resp = see_other(f"/z/{token}/")
            resp.set_cookie(COOKIE, guests.new_session(g, net), max_age=SESSION_SECONDS, path=f"/z/{token}/",
                            secure=True, httponly=True, samesite="Strict")
            return resp
        log.info("Gast %s: falsche PIN (%s, %d gesamt)", g["id"], short_ip(ip), g["failTotal"])
        if result == "disabled":
            await guests.notify(g, "alarm", "zugang", f"Zugang {g['name']}: gesperrt",
                                "20 falsche PINs – der Link wurde automatisch deaktiviert. Nur im Menü wieder einschaltbar.")
            return empty(404)
        if result == "locked":
            await guests.notify(g, "warnung", "zugang", f"Zugang {g['name']}: PIN-Sperre",
                                f"5 falsche PINs aus Netz {net} – 15 Minuten gesperrt.")
            return _login_page(token, f"Zu viele falsche Versuche – bitte in {LOCK_SECONDS // 60} Minuten erneut.")
        return _login_page(token, "PIN falsch.")

    session = guests.session_guest(request, g)
    if session is None:
        return empty(404)

    if name == "logout" and method == "POST":
        if not _same_origin(request, guests.origin):
            return empty(404)
        guests.end_session(request)
        resp = see_other(f"/z/{token}/")
        resp.del_cookie(COOKIE, path=f"/z/{token}/")
        return resp

    if name == "state.json" and method in ("GET", "HEAD"):
        return web.Response(body=json.dumps(guests.state(g), ensure_ascii=False).encode(),
                            headers={"Content-Type": "application/json; charset=utf-8"})

    if cam is not None and method in ("GET", "HEAD"):
        if not limits.allow_picture(ip):
            return empty(429)
        jpeg = guests.picture(int(cam))
        return empty(204) if jpeg is None else web.Response(body=jpeg, headers={"Content-Type": "image/jpeg"})

    if name == "cmd" and method == "POST":
        if not _same_origin(request, guests.origin) or request.headers.get("X-MakerSlice") != "1":
            return empty(404)
        if g["rights"] != "control":
            return web.json_response({"error": "Dieser Zugang darf nur ansehen."}, status=403)
        try:
            body = await request.json()
        except (ValueError, UnicodeDecodeError):
            return web.json_response({"error": "Ungültige Anfrage."}, status=400)
        cmd, idx = body.get("command"), body.get("printer")
        if cmd not in COMMANDS or not isinstance(idx, int) or isinstance(idx, bool):
            return web.json_response({"error": "Ungültige Anfrage."}, status=400)
        printers = guests.printers()
        if not 0 <= idx < len(printers):
            return web.json_response({"error": "Unbekannter Drucker."}, status=400)
        rt = printers[idx]
        try:
            await guests.hub.command(rt.conn.id, {"command": cmd, "confirm": body.get("confirm") is True})
        except Exception as e:  # noqa: BLE001 – ApiError / printer errors as a plain message
            message = getattr(e, "message", None) or str(e) or "Fehlgeschlagen."
            return web.json_response({"error": message}, status=409)
        text, stufe = COMMANDS[cmd]
        guests.store.touch_action(g)
        await guests.notify(g, stufe, "zugang", f"Zugang {g['name']}: {text}", rt.conn.name, drucker=rt.conn.name)
        return web.json_response({"ok": True})

    return empty(404)


def create_guest_app(guests: Guests, assets_dir: Path, hosts: frozenset[str]) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=4096)
    app[GUESTS] = guests
    app[LIMITS] = Limits()
    app[HOSTS] = hosts
    app[ASSETS] = {"guest.js": ((assets_dir / "guest.js").read_bytes(), "text/javascript; charset=utf-8"),
                   "guest.css": ((assets_dir / "guest.css").read_bytes(), "text/css; charset=utf-8")}
    app.on_response_prepare.append(_headers)
    app.router.add_route("*", "/{tail:.*}", handle)
    return app
