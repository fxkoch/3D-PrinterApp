"""The public guest listener on 127.0.0.1:8097 (Tailscale Funnel HTTPS 10000 forwards to it only while a guest
access is usable). Its own aiohttp Application; without a valid session every request – an unknown, deactivated or
expired link, another path or method, a wrong Host, an internal error – gets a bare 404 with an empty body.

Flow: /z/<token>/ -> password -> a NEW device waits until the owner approves it in the hub (Telegram tells him) ->
session (cookie, Path=/, Secure, HttpOnly, SameSite=Strict).
- rights "view"/"control": a small page under /z/<token>/ (status, camera, pause/resume/cancel with "control");
- rights "full": the normal MakerSlice website. Requests to /, /static/…, /api/… with a full session are forwarded
  in-process over 127.0.0.1 to the hub with the identity "zugang:<id>", which the hub treats as a member (users.py):
  printing yes, managing printers/codes/tokens/accounts/alerts/shares/guests/users never. Without a session these
  paths are a bare 404 like everything else."""
from __future__ import annotations

import asyncio
import contextlib
import html
import ipaddress
import json
import logging
import re
import secrets
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from ..share.limits import Limits, short_ip
from ..share.viewer import live_values
from .store import DEVICE_DAYS, FULL_SITE, LOCK_SECONDS, GuestStore

log = logging.getLogger("makerslice.guest")

SESSION_SECONDS = DEVICE_DAYS * 86400
COOKIE, DEVICE_COOKIE = "mz_s", "mz_d"
TOKEN_RE = re.compile(r"/z/([A-Za-z0-9_-]{43})/(|login|logout|state\.json|cmd|guest\.js|guest\.css|cam/([0-9])\.jpg)")
ROOT_RE = re.compile(r"/|/logout|/static/[A-Za-z0-9_./-]{1,200}|/api/[A-Za-z0-9_./%@:-]{1,300}|/manifest\.webmanifest|"
                     r"/apple-touch-icon\.png|/favicon\.ico")
SAFE = ("GET", "HEAD")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
ALWAYS = {"Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff",
          "X-Frame-Options": "DENY", "Server": "zugang"}
OWN = {"Cache-Control": "no-store", "Content-Security-Policy": CSP, "Cross-Origin-Resource-Policy": "same-origin",
       "Permissions-Policy": "camera=(), microphone=(), geolocation=()"}
COMMANDS = {"pause": ("Druck pausiert", "info"), "resume": ("Druck fortgesetzt", "info"),
            "cancel": ("Druck abgebrochen", "warnung")}
FORWARD_REQ = ("Content-Type", "Content-Length", "Accept", "Accept-Encoding", "If-None-Match", "If-Modified-Since",
               "Range", "User-Agent", "X-MakerSlice", "Last-Event-ID")
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authenticate",
       "proxy-authorization", "set-cookie", "server"}
PROXIED = "guest.proxied"


def empty(status: int = 404) -> web.Response:
    # text/plain: without a type Safari offers the empty body as a download ("login laden?").
    return web.Response(status=status, body=b"", content_type="text/plain")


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
    """For messages: 203.0.x.x / 2001:db8:abcd:…"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "unbekannt"
    if a.version == 4:
        return ".".join(str(a).split(".")[:2]) + ".x.x"
    return ":".join(a.exploded.split(":")[:3]) + ":…"


def device_label(user_agent: str) -> str:
    ua = user_agent or ""
    os_ = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac OS", "Mac"),
                               ("Windows", "Windows"), ("Linux", "Linux")) if k in ua), "Gerät")
    br = next((n for k, n in (("CriOS", "Chrome"), ("FxiOS", "Firefox"), ("EdgiOS", "Edge"), ("Edg/", "Edge"),
                              ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("Safari", "Safari")) if k in ua), "Browser")
    return f"{os_} · {br}"


class Guests:
    """Everything the guest listener may do – nothing more."""

    def __init__(self, store: GuestStore, hub, eventlog, spool, origin: str, *, upstream: str = "",
                 hub_host: str = "", hub_origin: str = "", secret: str = "") -> None:
        self.store = store
        self.hub = hub
        self.eventlog = eventlog
        self.spool = spool
        self.origin = origin.rstrip("/")
        self.upstream = upstream.rstrip("/")      # http://127.0.0.1:8095
        self.hub_host = hub_host                  # Host the hub accepts
        self.hub_origin = hub_origin              # Origin the hub accepts on writes
        self.secret = secret                      # shared with the hub: proves the request comes from here
        self.sessions: dict[str, dict] = {}
        self.http: aiohttp.ClientSession | None = None

    # --- sessions ------------------------------------------------------------------------------------------------------
    def new_session(self, g: dict, d: dict) -> str:
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {"gid": g["id"], "epoch": g["epoch"], "device": d["id"], "until": time.time() + SESSION_SECONDS}
        return sid

    def session(self, request: web.Request) -> tuple[dict, dict] | None:
        """(guest, session) of the cookie if still valid in every respect."""
        s = self.sessions.get(request.cookies.get(COOKIE, ""))
        if s is None or time.time() > s["until"]:
            return None
        g = self.store.get(s["gid"])
        if g is None or not self.store.usable(g) or g["epoch"] != s["epoch"]:
            return None
        d = self.store.device(g, s["device"])
        if not self.store.device_ok(d):
            return None
        self.store.renew_owner(g, d)          # the owner's own phone: does not run out while it is used
        return g, s

    def end_session(self, request: web.Request) -> None:
        self.sessions.pop(request.cookies.get(COOKIE, ""), None)

    def purge(self) -> None:
        for sid in list(self.sessions):
            s = self.sessions[sid]
            g = self.store.get(s["gid"])
            if g is None or g["epoch"] != s["epoch"] or not self.store.usable(g) or time.time() > s["until"] or \
                    not self.store.device_ok(self.store.device(g, s["device"])):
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

    # --- data for the small page ---------------------------------------------------------------------------------------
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

    # --- forwarding for "full" -----------------------------------------------------------------------------------------
    async def forward(self, request: web.Request, g: dict) -> web.StreamResponse:
        if self.http is None:
            self.http = aiohttp.ClientSession(auto_decompress=False)
        headers = {k: request.headers[k] for k in FORWARD_REQ if k in request.headers}
        headers.update({"Host": self.hub_host, "Tailscale-User-Login": f"zugang:{g['id']}",
                        "Tailscale-User-Name": g["name"], "X-MakerSlice-Internal": self.secret})
        if request.method not in SAFE:
            headers["Origin"] = self.hub_origin
        long = request.path == "/api/events"
        timeout = aiohttp.ClientTimeout(total=None, sock_read=None) if long else aiohttp.ClientTimeout(total=1800)
        body = request.content.iter_chunked(65536) if request.can_read_body else None
        async with self.http.request(request.method, self.upstream + request.raw_path, headers=headers, data=body,
                                     allow_redirects=False, timeout=timeout) as up:
            out = web.StreamResponse(status=up.status)
            for k, v in up.headers.items():
                if k.lower() not in HOP and not (k.lower() == "content-length" and long):
                    out.headers[k] = v
            request[PROXIED] = True
            await out.prepare(request)
            checked = time.monotonic()
            async for chunk in up.content.iter_any():
                if time.monotonic() - checked > 1.0:
                    # revoked, rights changed, device removed or password reset: an open live stream or camera
                    # image ends as well, not only the next request (the hub pings the stream every 15 s)
                    checked = time.monotonic()
                    cur = self.session(request)
                    if cur is None or cur[0]["id"] != g["id"] or cur[0]["rights"] not in FULL_SITE:
                        break
                await out.write(chunk)
            with contextlib.suppress(ConnectionResetError, RuntimeError):
                await out.write_eof()
            return out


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
    except (ConnectionResetError, asyncio.CancelledError):
        raise
    except Exception:  # noqa: BLE001 – never an error page
        log.exception("Gast-Anfrage fehlgeschlagen")
        return empty(404)


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    for k, v in ALWAYS.items():
        response.headers[k] = v
    if not request.get(PROXIED):      # the hub's own pages keep the hub's CSP and caching
        for k, v in OWN.items():
            response.headers[k] = v


def _page(title: str, body: str, token: str, refresh: int | None = None) -> web.Response:
    meta = f"<meta http-equiv=\"refresh\" content=\"{refresh}\">" if refresh else ""
    doc = ("<!doctype html><html lang=\"de\"><head><meta charset=\"utf-8\">"
           "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
           "<meta name=\"robots\" content=\"noindex\"><meta name=\"referrer\" content=\"no-referrer\">"
           f"{meta}<title>{html.escape(title)}</title><link rel=\"stylesheet\" href=\"/z/{token}/guest.css\"></head>"
           f"<body>{body}</body></html>")
    return web.Response(text=doc, content_type="text/html", charset="utf-8")


NOTE = "<p class=\"note\">Anmeldungen und Aktionen werden protokolliert und dem Besitzer gemeldet.</p>"


def _login_page(token: str, message: str | None = None) -> web.Response:
    msg = f"<p class=\"err\">{html.escape(message)}</p>" if message else ""
    body = (f"<main class=\"login\"><h1>MakerSlice</h1><p>Zugang zur Drucker-Zentrale</p>{msg}"
            f"<form method=\"post\" action=\"/z/{token}/login\">"
            "<label for=\"pw\">Passwort</label>"
            "<input id=\"pw\" name=\"password\" type=\"password\" autocomplete=\"current-password\" required autofocus>"
            "<button type=\"submit\">Anmelden</button></form>" + NOTE + "</main>")
    return _page("MakerSlice – Anmelden", body, token)


def _wait_page(token: str) -> web.Response:
    body = ("<main class=\"login\"><h1>Fast geschafft</h1>"
            "<p>Dieses Gerät ist neu. Der Besitzer bekommt jetzt eine Nachricht und muss es einmal freigeben.</p>"
            "<p class=\"muted\">Die Seite prüft das alle 5 Sekunden von selbst. Danach bleibt dieses Gerät bis zu 90 Tage "
            "angemeldet.</p>" + NOTE + "</main>")
    return _page("MakerSlice – Warte auf Freigabe", body, token, refresh=5)


def _app_page(token: str) -> web.Response:
    body = (f"<main id=\"app\" data-base=\"/z/{token}/\"><header><h1>Drucker</h1>"
            f"<form method=\"post\" action=\"/z/{token}/logout\"><button type=\"submit\" class=\"plain\">Abmelden</button></form>"
            "</header><div id=\"list\"><p class=\"muted\">Lädt …</p></div>" + NOTE + "</main>"
            f"<script type=\"module\" src=\"/z/{token}/guest.js\"></script>")
    return _page("MakerSlice", body, token)


def _same_origin(request: web.Request, origin: str) -> bool:
    """CSRF check for writes. Form posts (login, logout) carry "Origin: null" because of Referrer-Policy: no-referrer
    (Fetch spec); then the browser-set Sec-Fetch-Site must say same-origin (Safari ≥ 16.4, Chrome, Firefox)."""
    got = request.headers.get("Origin", "")
    if got == origin or (got == f"http://{request.host}" and request.host.startswith(("127.0.0.1:", "localhost:"))):
        return True
    return got in ("", "null") and request.headers.get("Sec-Fetch-Site") == "same-origin"


def _cookie(resp: web.StreamResponse, name: str, value: str) -> None:
    resp.set_cookie(name, value, max_age=SESSION_SECONDS, path="/", secure=True, httponly=True, samesite="Strict")


async def handle(request: web.Request) -> web.StreamResponse:
    app = request.app
    guests: Guests = app[GUESTS]
    limits: Limits = app[LIMITS]
    ip = client_ip(request)
    if request.host not in app[HOSTS]:
        return empty(404)
    path = request.raw_path.split("?", 1)[0]
    m = TOKEN_RE.fullmatch(path)
    if m is None:
        # Root paths: only for a valid "full" session; everything else is a bare 404.
        if not ROOT_RE.fullmatch(path) or ".." in path:
            return empty(404) if limits.allow_request(ip) else empty(429)
        got = guests.session(request)
        if path == "/logout" and request.method == "POST" and got is not None and _same_origin(request, guests.origin):
            guests.end_session(request)
            resp = _page("MakerSlice – Abgemeldet", "<main class=\"login\"><h1>Abgemeldet</h1><p>Zum Anmelden einfach "
                         "wieder deinen Link öffnen.</p></main>", "x")
            resp.del_cookie(COOKIE, path="/")
            return resp
        if got is None or got[0]["rights"] not in FULL_SITE:
            return empty(404) if limits.allow_request(ip) else empty(429)
        if request.method not in SAFE and not _same_origin(request, guests.origin):
            return empty(404)
        return await guests.forward(request, got[0])

    token, name, cam = m.group(1), m.group(2), m.group(3)
    g = guests.store.by_token(token)          # cheap hash lookup first: a valid link is not stopped by 404 noise
    if not limits.allow_request(ip, known=g is not None):
        return empty(429)
    if g is None:
        return empty(404)
    method = request.method

    if name in ("guest.js", "guest.css") and method in SAFE:
        data, ctype = app[ASSETS][name]
        return web.Response(body=data, headers={"Content-Type": ctype})

    got = guests.session(request)
    mine = got is not None and got[0]["id"] == g["id"]

    if name == "" and method in SAFE:
        if mine:
            return see_other("/") if g["rights"] in FULL_SITE else _app_page(token)
        d = guests.store.device_by_token(g, request.cookies.get(DEVICE_COOKIE))
        if d is not None and d.get("pendingLogin"):
            if not guests.store.device_ok(d):
                return _wait_page(token)
            d["pendingLogin"] = False       # first session right after approval, without asking again
            guests.store.save()
            resp = see_other("/" if g["rights"] in FULL_SITE else f"/z/{token}/")
            _cookie(resp, COOKIE, guests.new_session(g, d))
            return resp
        return _login_page(token)

    if name == "login" and method == "POST":
        if not _same_origin(request, guests.origin):
            return empty(404)
        wait = guests.store.locked_for(g, ip)
        if wait > 0:
            return _login_page(token, f"Zu viele falsche Versuche – bitte in {int(wait // 60) + 1} Minuten erneut.")
        form = await request.post()
        password = str(form.get("password", ""))[:128]
        result = await asyncio.to_thread(guests.store.check_password, g, password, ip)
        net = coarse_net(ip)
        if result == "ok":
            log.info("Gast %s: Passwort richtig (%s)", g["id"], short_ip(ip))
            d = guests.store.device_by_token(g, request.cookies.get(DEVICE_COOKIE))
            if guests.store.device_ok(d):
                d["lastSeen"] = time.time()
                guests.store.save()
                await guests.notify(g, "info", "zugang", f"Zugang {g['name']}: angemeldet", f"{d['label']} · Netz {net}")
                resp = see_other("/" if g["rights"] in FULL_SITE else f"/z/{token}/")
                _cookie(resp, COOKIE, guests.new_session(g, d))
                return resp
            if d is None:
                d, dtoken = guests.store.add_device(g, device_label(request.headers.get("User-Agent", "")), net)
                d["pendingLogin"] = True
                guests.store.save()
                await guests.notify(g, "warnung", "zugang", f"Zugang {g['name']}: neues Gerät wartet auf Freigabe",
                                    f"{d['label']} · Netz {net}. Freigeben in MakerSlice: Einstellungen → Gastzugänge.")
                resp = see_other(f"/z/{token}/")
                _cookie(resp, DEVICE_COOKIE, dtoken)
                return resp
            if d.get("approved") and not d.get("pendingLogin"):
                # approved once, but the 90 days ran out: the owner has to approve it again – tell them
                await guests.notify(g, "warnung", "zugang", f"Zugang {g['name']}: Freigabe abgelaufen",
                                    f"{d['label']} · Netz {net} wartet auf eine neue Freigabe (nach 90 Tagen). "
                                    "Freigeben in MakerSlice: Einstellungen → Gastzugänge.")
            d["pendingLogin"] = True        # known but not (yet / any more) approved device
            guests.store.save()
            return see_other(f"/z/{token}/")
        log.info("Gast %s: falsches Passwort (%s, %d gesamt)", g["id"], short_ip(ip), g["failTotal"])
        if result == "disabled":
            await guests.notify(g, "alarm", "zugang", f"Zugang {g['name']}: gesperrt",
                                "20 falsche Passwörter – der Link wurde automatisch deaktiviert. Nur im Menü wieder einschaltbar.")
            return empty(404)
        if result == "locked":
            await guests.notify(g, "warnung", "zugang", f"Zugang {g['name']}: Passwort-Sperre",
                                f"5 falsche Passwörter aus Netz {net} – 15 Minuten gesperrt.")
            return _login_page(token, f"Zu viele falsche Versuche – bitte in {LOCK_SECONDS // 60} Minuten erneut.")
        return _login_page(token, "Passwort falsch.")

    if not mine:
        return empty(404)

    if name == "logout" and method == "POST":
        if not _same_origin(request, guests.origin):
            return empty(404)
        guests.end_session(request)
        resp = see_other(f"/z/{token}/")
        resp.del_cookie(COOKIE, path="/")
        return resp

    if name == "state.json" and method in SAFE:
        return web.Response(body=json.dumps(guests.state(g), ensure_ascii=False).encode(),
                            headers={"Content-Type": "application/json; charset=utf-8"})

    if cam is not None and method in SAFE:
        if not limits.allow_picture(ip):
            return empty(429)
        jpeg = guests.picture(int(cam))
        return empty(204) if jpeg is None else web.Response(body=jpeg, headers={"Content-Type": "image/jpeg"})

    if name == "cmd" and method == "POST":
        if not _same_origin(request, guests.origin) or request.headers.get("X-MakerSlice") != "1":
            return empty(404)
        if g["rights"] == "view":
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


async def _close(app: web.Application) -> None:
    http = app[GUESTS].http
    if http is not None:
        await http.close()


def create_guest_app(guests: Guests, assets_dir: Path, hosts: frozenset[str]) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=4096)
    app[GUESTS] = guests
    app[LIMITS] = Limits()
    app[HOSTS] = hosts
    app[ASSETS] = {"guest.js": ((assets_dir / "guest.js").read_bytes(), "text/javascript; charset=utf-8"),
                   "guest.css": ((assets_dir / "guest.css").read_bytes(), "text/css; charset=utf-8")}
    app.on_response_prepare.append(_headers)
    app.on_cleanup.append(_close)
    app.router.add_route("*", "/{tail:.*}", handle)
    return app
