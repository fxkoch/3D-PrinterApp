"""Nutzer (Tailscale-Teilen) – agreed with netzpi on 2026-12-05.

Who may use the hub is decided by the Tailscale-User-Login header that `tailscale serve` sets (the hub listens on
127.0.0.1 only and is never behind Funnel). The list lives in the state dir (users.json, 0600), never in the repo:

    {"owner": "<login>", "members": [{"login", "name", "active", "createdAt", "devices": [<ua hashes>]}]}

- the owner may do everything;
- an active member may print with everything that belongs to it (status, camera, commands incl. starting files,
  uploads, library, discover, cloud slicing, preview) – but never manage printers, access codes, the GitHub token,
  the MakerWorld account, alerts, live shares, guest links or users;
- every other login – unknown, deactivated, or no owner set yet – gets no access at all (no default profile);
- a print start by a member and a member's first request from a new device go to netzpi (source makerslice-zugang).

The dev user of local tests (--dev-user, never set in the unit) always counts as owner."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

_SAVE_LOCK = __import__('threading').Lock()   # saves run from worker threads and the loop


from aiohttp import web

from .errors import ApiError, invalid

log = logging.getLogger("makerslice.users")

LOGIN_RE = re.compile(r"^[^\s@]{1,64}@[^\s@]{1,190}$|^[A-Za-z0-9._-]{1,64}$")
OWNER_ONLY = [
    ("DELETE", re.compile(r"/api/log")),
    ("POST", re.compile(r"/api/printers(/test)?")),
    ("PUT", re.compile(r"/api/printers/[^/]+")),
    ("DELETE", re.compile(r"/api/printers/[^/]+")),
    ("POST", re.compile(r"/api/printers/[^/]+/share")),
    ("*", re.compile(r"/api/shares(/.*)?")),
    ("PUT", re.compile(r"/api/cloud")),
    ("POST", re.compile(r"/api/cloud/check")),
    ("*", re.compile(r"/api/slice/worker(/.*)?")),        # the owner's Mac as local slicer (API.md 16.7)
    ("PUT", re.compile(r"/api/alerts")),
    ("PUT", re.compile(r"/api/costs")),                   # cost settings and calculation (API.md 5.6)
    ("PUT", re.compile(r"/api/energy(/tibber)?(/pause)?")),  # EcoFlow keys, Tibber token (API.md 24.3, 26), their pauses
    ("DELETE", re.compile(r"/api/energy(/tibber)?")),
    ("POST", re.compile(r"/api/alerts/test")),
    ("*", re.compile(r"/api/guests(/.*)?")),
    ("*", re.compile(r"/api/users(/.*)?")),
    ("DELETE", re.compile(r"/api/makerworld/account")),
    ("POST", re.compile(r"/api/makerworld/login(/.*)?")),
    # Test shop (API.md 27): products, PayPal keys and the orders with buyers' addresses. The customer side lives under
    # /api/shop/public/… and needs no role beyond access to the hub.
    ("*", re.compile(r"/api/shop/(products|paypal|orders)(/.*)?")),
]
OWNER_ONLY_TEXT = "Das darf nur der Besitzer."
NO_ACCESS_TEXT = "Kein Zugriff für {login}. Der Besitzer kann dich unter Einstellungen → Nutzer freischalten."


def device_id(user_agent: str) -> str:
    return hashlib.sha256((user_agent or "?").encode("utf-8", "replace")).hexdigest()[:16]


class Users:
    def __init__(self, state_dir: Path, dev_user: str | None = None) -> None:
        self.path = state_dir / "users.json"
        self.dev_user = dev_user
        self.owner: str | None = None
        self.members: list[dict] = []
        self.denied: dict[str, float] = {}   # unknown logins that tried (memory only, for the owner's list)
        self._seen: set[tuple[str, str]] = set()

    def load(self) -> None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            d = {}
        except (OSError, ValueError):
            log.error("users.json nicht lesbar – nur noch der Besitzer aus der Testumgebung hat Zugriff")
            d = {}
        self.owner = d.get("owner") if isinstance(d.get("owner"), str) else None
        self.members = [m for m in d.get("members", []) if isinstance(m, dict) and isinstance(m.get("login"), str)]

    def save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(".users.json.tmp" + '.' + __import__('secrets').token_hex(4))
        with _SAVE_LOCK:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "owner": self.owner, "members": self.members}, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)

    def member(self, login: str) -> dict | None:
        return next((m for m in self.members if m["login"].lower() == login.lower()), None)

    def role(self, login: str) -> str | None:
        """'owner' | 'member' | None (no access)."""
        if self.owner and login.lower() == self.owner.lower():
            return "owner"
        if self.dev_user and login == self.dev_user:   # --dev-user exists only in local tests, never in the unit
            return "owner"
        m = self.member(login)
        if m is not None and m.get("active"):
            return "member"
        return None

    def new_device(self, login: str, user_agent: str) -> bool:
        """True the first time a member is seen with this browser/device (persisted)."""
        key = (login.lower(), device_id(user_agent))
        if key in self._seen:
            return False
        self._seen.add(key)
        m = self.member(login)
        if m is None:
            return False
        devices = m.setdefault("devices", [])
        if key[1] in devices:
            return False
        m["devices"] = (devices + [key[1]])[-10:]
        self.save()
        return True

    def public(self) -> dict:
        return {"owner": self.owner, "members": [
            {"login": m["login"], "name": m.get("name") or m["login"], "active": bool(m.get("active")),
             "createdAt": int(m.get("createdAt") or 0), "devices": len(m.get("devices", []))} for m in self.members],
            "denied": sorted(self.denied, key=lambda k: -self.denied[k])[:10]}


USERS = web.AppKey("users", Users)
INTERNAL = web.AppKey("internal_secret", str)   # shared with the guest listener (guest/server.py Guests.forward)
ROLE = "makerslice.role"
GUEST_PREFIX = "zugang:"


def _guest_role(request: web.Request, login: str) -> str | None:
    """'member' for a forwarded "full" guest session, 'owner' for the right "owner" (the owner's own phone on the
    road): the secret proves the request comes from the guest listener in this process, the guest access must still
    be usable."""
    import hmac
    if not hmac.compare_digest(request.headers.get("X-MakerSlice-Internal", ""), request.app[INTERNAL]):
        return None
    from .guest import ACCESS
    access = request.app.get(ACCESS)
    g = access.store.get(login[len(GUEST_PREFIX):]) if access is not None else None
    if g is None or not access.store.usable(g) or g["rights"] not in ("full", "owner"):
        return None
    return "owner" if g["rights"] == "owner" else "member"


async def _command_name(request: web.Request) -> str | None:
    try:
        body = json.loads(await request.read() or b"{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return body.get("command") if isinstance(body, dict) else None


def _owner_only(method: str, path: str) -> bool:
    return any((m == "*" or m == method) and rx.fullmatch(path) for m, rx in OWNER_ONLY)


async def _notify(app: web.Application, stufe: str, titel: str, text: str = "") -> None:
    from .alerts import ALERTS
    from .eventlog import EVENTLOG
    level = {"info": "info", "warnung": "warning"}[stufe]
    app[EVENTLOG].add(level, titel + (f" – {text}" if text else ""), "Nutzer", None)
    spool = getattr(app.get(ALERTS), "spool", None)
    if spool is None or not spool.available:
        return
    try:
        await asyncio.to_thread(spool.deliver, stufe=stufe, art="zugang", drucker=None, titel=titel, text=text,
                                quelle="makerslice-zugang")
    except Exception as e:  # noqa: BLE001
        log.warning("Meldung an netzpi fehlgeschlagen: %s", e)


async def _print_start(request: web.Request) -> str | None:
    """Printer id if this (successful) request starts a print, else None. Small JSON bodies only (cached)."""
    path, method = request.path, request.method
    if method != "POST":
        return None
    m = re.fullmatch(r"/api/printers/([^/]+)/command", path)
    if m:
        body = await _json(request)
        starts = body.get("command") == "startFile" or (body.get("command") == "plan" and body.get("kind") == "start")
        return m.group(1) if starts else None
    if path == "/api/uploads":
        return request.query.get("printer") or "?" if request.query.get("mode") == "print" else None
    if re.fullmatch(r"/api/uploads/[^/]+/plate", path):
        return "?" if (await _json(request)).get("mode") == "print" else None
    if re.fullmatch(r"/api/library/[^/]+/send", path):
        body = await _json(request)
        return body.get("printerId") or "?" if body.get("mode") == "print" else None
    return None


async def _json(request: web.Request) -> dict:
    try:
        if request.content_length is not None and request.content_length > 65536:
            return {}
        d = json.loads(await request.read() or b"{}")
        return d if isinstance(d, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def still_allowed(request: web.Request) -> bool:
    """For a long open request (the live stream): does its login still have the role it was let in with?"""
    from .app import USER
    user = request.get(USER)
    if user is None:
        return True                      # no user management on this request (tests, local tools)
    login = user["login"]
    role = _guest_role(request, login) if login.startswith(GUEST_PREFIX) else request.app[USERS].role(login)
    return role is not None and role == request.get(ROLE, role)


@web.middleware
async def users_middleware(request: web.Request, handler):
    from .app import USER
    user = request.get(USER)
    if user is None or not request.path.startswith("/api/"):
        if user is not None:
            login = user["login"]
            role = _guest_role(request, login) if login.startswith(GUEST_PREFIX) else request.app[USERS].role(login)
            if role is None:
                raise ApiError(403, "forbidden", NO_ACCESS_TEXT.format(login=user["login"]))
            request[ROLE] = role
        return await handler(request)
    users: Users = request.app[USERS]
    login = user["login"]
    guest = login.startswith(GUEST_PREFIX)
    role = _guest_role(request, login) if guest else users.role(login)
    if role is None:
        if guest:
            raise ApiError(403, "forbidden", "Dieser Zugang ist nicht mehr gültig.")
        users.denied[login] = time.time()
        if len(users.denied) > 50:
            users.denied.pop(min(users.denied, key=users.denied.get))
        raise ApiError(403, "forbidden", NO_ACCESS_TEXT.format(login=login))
    request[ROLE] = role
    user["role"] = role
    if role == "owner":
        return await handler(request)
    if _owner_only(request.method, request.path):
        raise ApiError(403, "owner_only", OWNER_ONLY_TEXT)
    if request.method == "POST" and request.path.endswith("/command") and await _command_name(request) == "calibrate":
        # Rewrites the printer's calibration (SAVE_CONFIG, nozzle offsets without plate): maintenance, owner only.
        raise ApiError(403, "owner_only", OWNER_ONLY_TEXT)
    if not guest and users.new_device(login, request.headers.get("User-Agent", "")):
        await _notify(request.app, "info", f"Nutzer {user.get('name') or login}: neues Gerät",
                      (request.headers.get("User-Agent") or "")[:120])
    starts = await _print_start(request)
    response = await handler(request)
    if starts is not None and 200 <= response.status < 300:
        from .hub import HUB
        rt = request.app[HUB].runtimes.get(starts)
        printer = rt.conn.name if rt is not None else "Drucker"
        await _notify(request.app, "warnung", f"Druckstart durch {user.get('name') or login}", printer)
    return response


# --- Owner's admin routes ----------------------------------------------------------------------------------------------

async def list_users(request: web.Request) -> web.Response:
    return web.json_response(request.app[USERS].public())


async def add_user(request: web.Request) -> web.Response:
    from .features import json_body
    users: Users = request.app[USERS]
    body = await json_body(request)
    login = (body.get("login") or "").strip()
    if not LOGIN_RE.match(login):
        raise invalid("Bitte den Tailscale-Login eintragen (meist die E-Mail-Adresse).", "login")
    if users.member(login) is not None or (users.owner and login.lower() == users.owner.lower()):
        raise invalid("Dieser Login ist schon eingetragen.", "login")
    name = (body.get("name") or "").strip()[:40] or login
    users.members.append({"login": login, "name": name, "active": True, "createdAt": time.time(), "devices": []})
    users.denied.pop(login, None)
    await asyncio.to_thread(users.save)
    log.info("Nutzer hinzugefügt: %s", name)
    return web.json_response(users.public(), status=201)


async def patch_user(request: web.Request) -> web.Response:
    from .features import json_body
    users: Users = request.app[USERS]
    m = users.member(request.match_info["login"])
    if m is None:
        raise ApiError(404, "not_found", "Diesen Nutzer gibt es nicht.")
    body = await json_body(request)
    if "active" in body:
        if not isinstance(body["active"], bool):
            raise invalid("Ungültiger Wert.", "active")
        m["active"] = body["active"]
    if isinstance(body.get("name"), str) and body["name"].strip():
        m["name"] = body["name"].strip()[:40]
    await asyncio.to_thread(users.save)
    return web.json_response(users.public())


async def delete_user(request: web.Request) -> web.Response:
    users: Users = request.app[USERS]
    m = users.member(request.match_info["login"])
    if m is None:
        raise ApiError(404, "not_found", "Diesen Nutzer gibt es nicht.")
    users.members.remove(m)
    await asyncio.to_thread(users.save)
    return web.json_response(users.public())


def setup(app: web.Application) -> None:
    from .app import CONFIG
    cfg = app[CONFIG]
    users = Users(cfg.state_dir, cfg.dev_user)
    users.load()
    if users.owner is None:
        log.warning("Kein Besitzer in users.json – nur der Test-Login hat Zugriff")
    app[USERS] = users
    import secrets
    app[INTERNAL] = secrets.token_urlsafe(32)
    app.middlewares.append(users_middleware)
    r = app.router
    r.add_get("/api/users", list_users)
    r.add_post("/api/users", add_user)
    r.add_patch("/api/users/{login}", patch_user)
    r.add_delete("/api/users/{login}", delete_user)
