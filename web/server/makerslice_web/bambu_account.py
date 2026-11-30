"""Bambu Lab account for MakerWorld downloads (API.md 15.6): port of android/…/printer/BambuCloud.kt (region
„Weltweit“ only) – password, e-mail code and two-factor login, the token in the vault (bambu-account.json, 0600).

The token never goes to the browser or the journal; a pending 2FA key stays in memory for 10 minutes behind a
loginId. At most 5 login attempts per 15 minutes."""
from __future__ import annotations

import json
import math
import re
import secrets
import time
from collections import deque

from aiohttp import web

from .errors import ApiError, invalid
from .features import OUTBOUND, VAULT, json_body
from .outbound import Outbound, OutboundError
from .vault import Vault

ACCOUNT_FILE = "bambu-account.json"
DEFAULT_EXPIRES = 7_776_000
ATTEMPTS, WINDOW = 5, 900.0
TFA_KEEP = 600.0
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{1,63}$")
CODE_RE = re.compile(r"^[0-9A-Za-z]{4,10}$")
LOGIN_ID_RE = re.compile(r"^t[0-9a-f]{16}$")


class Rejected(Exception):
    """German message for 502 bambu_rejected."""


def error_text(body: bytes, code: int) -> str:
    """BambuCloud.error(): the account service's answer as a German sentence."""
    text = None
    try:
        o = json.loads(body) if body else None
        if isinstance(o, dict):
            text = o.get("error") if isinstance(o.get("error"), str) and o.get("error") else None
            text = text or (o.get("message") if isinstance(o.get("message"), str) and o.get("message") else None)
    except ValueError:
        pass
    low = (text or "").lower()
    if "incorrect account or password" in low:
        return "E-Mail oder Passwort falsch."
    if "verification code" in low or "code is incorrect" in low:
        return "Der Code stimmt nicht oder ist abgelaufen."
    if code == 401:
        return "Die Anmeldung ist abgelaufen. Bitte neu anmelden."
    if code == 403:
        return "Bambu Lab hat die Anfrage abgelehnt (HTTP 403). Später noch einmal versuchen."
    if text:
        return f"Bambu Lab meldet: {text[:300]}"
    return f"Bambu Lab antwortet nicht wie erwartet (HTTP {code})."


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}…@{domain}"


class BambuAccount:
    def __init__(self, ob: Outbound, vault: Vault) -> None:
        self.ob = ob
        self.vault = vault
        self.attempts: deque[float] = deque()
        self.pending: dict[str, tuple[str, str, float]] = {}  # loginId -> (tfaKey, email, expires)

    # --- stored account --------------------------------------------------------------------------------------------
    def data(self) -> dict | None:
        d = self.vault.read_json(ACCOUNT_FILE)
        return d if d and isinstance(d.get("token"), str) and d["token"] else None

    def headers(self) -> dict | None:
        """Request headers for MakerWorld (both forms, API.md 15.6), None without a valid sign-in."""
        d = self.data()
        if d is None or d.get("expired") or (d.get("expiresAt") or 0) < time.time():
            return None
        return {"Authorization": f"Bearer {d['token']}", "Cookie": f"token={d['token']}"}

    def mark_expired(self) -> None:
        d = self.data()
        if d is not None:
            d["expired"] = True
            self.vault.write_json(ACCOUNT_FILE, d)

    def account_json(self) -> dict:
        d = self.data()
        if d is None:
            return {"signedIn": False, "email": None, "expiresAt": None, "expired": False}
        expires = d.get("expiresAt")
        return {"signedIn": True, "email": mask_email(str(d.get("email", ""))), "expiresAt": expires,
                "expired": bool(d.get("expired")) or (expires is not None and expires < time.time())}

    def logout(self) -> None:
        self.vault.delete(ACCOUNT_FILE)

    # --- login (BambuCloud.kt) -------------------------------------------------------------------------------------
    def _count_attempt(self) -> None:
        now = time.monotonic()
        while self.attempts and now - self.attempts[0] > WINDOW:
            self.attempts.popleft()
        if len(self.attempts) >= ATTEMPTS:
            wait = math.ceil((WINDOW - (now - self.attempts[0])) / 60)
            raise ApiError(429, "rate_limited", f"Zu viele Versuche – bitte {max(1, wait)} Minuten warten.")
        self.attempts.append(now)

    async def _post(self, url: str, body: dict):
        try:
            reply = await self.ob.request("POST", url, json_body=body, headers={"Accept": "application/json"})
        except OutboundError as e:
            raise Rejected(f"Bambu Lab ist nicht erreichbar: {e}") from None
        if not 200 <= reply.status < 300:
            raise Rejected(error_text(reply.body, reply.status))
        return reply

    async def _finish(self, email: str, token: str, expires_in: int) -> dict:
        try:
            reply = await self.ob.request("GET", f"{self.ob.base('bambu')}/v1/design-user-service/my/preference",
                                          headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        except OutboundError as e:
            raise Rejected(f"Bambu Lab ist nicht erreichbar: {e}") from None
        if not 200 <= reply.status < 300:
            raise Rejected(error_text(reply.body, reply.status))
        o = reply.json() if isinstance(reply.json(), dict) else {}
        uid = o.get("uid")
        if uid in (None, "", "null"):
            raise Rejected("Bambu Lab hat keine Benutzer-ID geliefert.")
        self.vault.write_json(ACCOUNT_FILE, {"email": email, "token": token, "uid": str(uid),
                                             "expiresAt": int(time.time() + expires_in), "region": "global"})
        return {"step": "done", "account": self.account_json()}

    async def _step(self, email: str, o) -> dict:
        o = o if isinstance(o, dict) else {}
        token = o.get("accessToken")
        if isinstance(token, str) and token:
            exp = o.get("expiresIn")
            return await self._finish(email, token, int(exp) if isinstance(exp, (int, float)) and exp > 0 else DEFAULT_EXPIRES)
        kind = o.get("loginType")
        if kind == "verifyCode":
            return {"step": "emailCode"}
        if kind == "tfa":
            key = o.get("tfaKey")
            if not isinstance(key, str) or not key:
                raise Rejected("Bambu Lab verlangt einen Zwei-Faktor-Code, nennt aber keinen Schlüssel.")
            now = time.time()
            for lid in [k for k, v in self.pending.items() if v[2] < now]:
                del self.pending[lid]
            login_id = "t" + secrets.token_hex(8)
            self.pending[login_id] = (key, email, now + TFA_KEEP)
            return {"step": "tfa", "loginId": login_id}
        raise Rejected("Bambu Lab hat die Anmeldung nicht bestätigt.")

    async def login(self, email: str, password: str) -> dict:
        self._count_attempt()
        reply = await self._post(f"{self.ob.base('bambu')}/v1/user-service/user/login",
                                 {"account": email, "password": password})
        return await self._step(email, reply.json())

    async def send_code(self, email: str) -> None:
        self._count_attempt()
        await self._post(f"{self.ob.base('bambu')}/v1/user-service/user/sendemail/code",
                         {"email": email, "type": "codeLogin"})

    async def verify_code(self, email: str, code: str) -> dict:
        self._count_attempt()
        reply = await self._post(f"{self.ob.base('bambu')}/v1/user-service/user/login", {"account": email, "code": code})
        return await self._step(email, reply.json())

    async def verify_tfa(self, login_id: str, code: str) -> dict:
        self._count_attempt()
        pending = self.pending.get(login_id)
        if pending is None or pending[2] < time.time():
            self.pending.pop(login_id, None)
            raise Rejected("Die Anmeldung ist abgelaufen. Bitte neu anmelden.")
        key, email, _ = pending
        reply = await self._post(f"{self.ob.base('bambuWeb')}/api/sign-in/tfa", {"tfaKey": key, "tfaCode": code})
        token = None
        for c in reply.set_cookies:
            name, _, value = c.split(";", 1)[0].partition("=")
            if name.strip() == "token" and value.strip():
                token = value.strip()
        if not token:
            raise Rejected("Bambu Lab hat den Zwei-Faktor-Code nicht angenommen.")
        self.pending.pop(login_id, None)
        return await self._finish(email, token, DEFAULT_EXPIRES)


ACCOUNT = web.AppKey("bambu_account", BambuAccount)


# --- Routes -------------------------------------------------------------------------------------------------------------

def _email(body: dict) -> str:
    email = body.get("email")
    if not isinstance(email, str) or not EMAIL_RE.match(email.strip()):
        raise invalid("Bitte eine gültige E-Mail-Adresse eintragen.", "email")
    return email.strip()


def _code(body: dict) -> str:
    code = body.get("code")
    if not isinstance(code, str) or not CODE_RE.match(code.strip()):
        raise invalid("Bitte den Code eintragen.", "code")
    return code.strip()


def _rejected(e: Rejected) -> ApiError:
    return ApiError(502, "bambu_rejected", str(e), title="Anmeldung fehlgeschlagen")


async def get_account(request: web.Request) -> web.Response:
    return web.json_response(request.app[ACCOUNT].account_json())


async def login(request: web.Request) -> web.Response:
    body = await json_body(request)
    email = _email(body)
    pw = body.get("password")
    if not isinstance(pw, str) or not pw or len(pw) > 256:
        raise invalid("Bitte das Passwort eintragen.", "password")
    try:
        return web.json_response(await request.app[ACCOUNT].login(email, pw))
    except Rejected as e:
        raise _rejected(e) from None


async def send_code(request: web.Request) -> web.Response:
    email = _email(await json_body(request))
    try:
        await request.app[ACCOUNT].send_code(email)
    except Rejected as e:
        raise _rejected(e) from None
    return web.json_response({"ok": True})


async def verify(request: web.Request) -> web.Response:
    body = await json_body(request)
    code = _code(body)
    acc = request.app[ACCOUNT]
    try:
        if body.get("loginId") is not None:
            lid = body.get("loginId")
            if not isinstance(lid, str) or not LOGIN_ID_RE.match(lid):
                raise invalid("Ungültige Anmeldung.", "loginId")
            return web.json_response(await acc.verify_tfa(lid, code))
        return web.json_response(await acc.verify_code(_email(body), code))
    except Rejected as e:
        raise _rejected(e) from None


async def logout(request: web.Request) -> web.Response:
    request.app[ACCOUNT].logout()
    return web.Response(status=204)


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/makerworld/account", get_account)
    r.add_delete("/api/makerworld/account", logout)
    r.add_post("/api/makerworld/login", login)
    r.add_post("/api/makerworld/login/code", send_code)
    r.add_post("/api/makerworld/login/verify", verify)


def create(app: web.Application) -> BambuAccount:
    acc = BambuAccount(app[OUTBOUND], app[VAULT])
    app[ACCOUNT] = acc
    return acc
