"""Guest access links (Gastzugang mit PIN) – rules agreed with netzpi (2026-12-05):

- one link per person: random token (secrets.token_urlsafe(32)), stored only as SHA-256; a 6-digit PIN stored with
  scrypt; both are shown to the owner once, at creation (the PIN again only when it is reset);
- expiry is required, at most 90 days, no "unlimited";
- rights: "view" (status + camera) or "control" (additionally pause / resume / cancel – never start, heat, move,
  G-code or upload);
- PIN lock: 5 wrong PINs per link and IP -> 15 minutes locked for that IP; 20 wrong PINs in total -> the link is
  deactivated (only the owner switches it on again);
- deactivating, expiry, a PIN change or deleting ends every session at once (epoch counter).

File: guests.json in the state dir (0600, written atomically). Never logged: tokens, PINs, hashes, full IPs."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

MAX_DAYS = 90
RIGHTS = ("view", "control")
PIN_LEN = 6
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60
DISABLE_AFTER = 20
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}   # ~16 MB, ~0.1 s on the Pi 3 – once per login attempt


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "replace")).hexdigest()


def pin_hash(pin: str, salt: bytes) -> str:
    return hashlib.scrypt(pin.encode(), salt=salt, maxmem=64 * 1024 * 1024, **SCRYPT).hex()


def new_pin() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(PIN_LEN))


def valid_pin(pin) -> bool:
    return isinstance(pin, str) and len(pin) == PIN_LEN and pin.isdigit()


class GuestStore:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "guests.json"
        self.guests: list[dict] = []
        self.fails: dict[tuple[str, str], list[float]] = {}   # (guest id, ip) -> recent failure times (memory only)

    # --- persistence ---------------------------------------------------------------------------------------------------
    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.guests = [g for g in data.get("guests", []) if isinstance(g, dict) and g.get("id")]
        except FileNotFoundError:
            self.guests = []
        except (OSError, ValueError):
            self.guests = []

    def save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(".guests.json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "guests": self.guests}, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    # --- queries -------------------------------------------------------------------------------------------------------
    def get(self, gid: str) -> dict | None:
        return next((g for g in self.guests if g["id"] == gid), None)

    def by_token(self, token: str) -> dict | None:
        """The guest of a link if it may be used right now (active and not expired), else None."""
        if not isinstance(token, str) or not 20 <= len(token) <= 64:
            return None
        h = token_hash(token)
        for g in self.guests:
            if hmac.compare_digest(g["tokenHash"], h):
                return g if self.usable(g) else None
        return None

    @staticmethod
    def usable(g: dict, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return bool(g.get("active")) and now < g["expiresAt"]

    def any_usable(self) -> bool:
        return any(self.usable(g) for g in self.guests)

    # --- owner actions (hub, tailnet only) -----------------------------------------------------------------------------
    def create(self, name: str, days: int, rights: str, pin: str | None = None) -> tuple[dict, str, str]:
        name = (name or "").strip()[:40]
        if not name:
            raise ValueError("name")
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
            raise ValueError("days")
        if rights not in RIGHTS:
            raise ValueError("rights")
        if pin is not None and not valid_pin(pin):
            raise ValueError("pin")
        pin = pin or new_pin()
        token = secrets.token_urlsafe(32)
        salt = secrets.token_bytes(16)
        now = time.time()
        g = {"id": "g" + secrets.token_hex(8), "name": name, "rights": rights, "active": True,
             "createdAt": now, "expiresAt": now + days * 86400, "tokenHash": token_hash(token),
             "pinSalt": salt.hex(), "pinHash": pin_hash(pin, salt), "epoch": 1, "failTotal": 0,
             "disabledReason": None, "knownNets": [], "lastLoginAt": None, "lastActionAt": None}
        self.guests.append(g)
        self.save()
        return g, token, pin

    def update(self, gid: str, *, active: bool | None = None, days: int | None = None, rights: str | None = None,
               reset_pin: bool = False) -> tuple[dict, str | None]:
        g = self.get(gid)
        if g is None:
            raise KeyError(gid)
        pin = None
        end_sessions = False
        if rights is not None:
            if rights not in RIGHTS:
                raise ValueError("rights")
            end_sessions |= rights != g["rights"]
            g["rights"] = rights
        if days is not None:
            if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
                raise ValueError("days")
            g["expiresAt"] = time.time() + days * 86400
        if active is not None:
            if not active:
                end_sessions = True
            elif not g["active"]:
                g["failTotal"] = 0
                g["disabledReason"] = None
                self.fails = {k: v for k, v in self.fails.items() if k[0] != gid}
            g["active"] = bool(active)
        if reset_pin:
            pin = new_pin()
            salt = secrets.token_bytes(16)
            g["pinSalt"], g["pinHash"] = salt.hex(), pin_hash(pin, salt)
            end_sessions = True
        if end_sessions:
            g["epoch"] += 1
        self.save()
        return g, pin

    def delete(self, gid: str) -> dict:
        g = self.get(gid)
        if g is None:
            raise KeyError(gid)
        self.guests.remove(g)
        self.fails = {k: v for k, v in self.fails.items() if k[0] != gid}
        self.save()
        return g

    # --- logins (guest listener) ---------------------------------------------------------------------------------------
    def locked_for(self, g: dict, ip: str, now: float | None = None) -> float:
        """Seconds this IP must still wait for this link (0 = may try)."""
        now = time.time() if now is None else now
        recent = [t for t in self.fails.get((g["id"], ip), []) if now - t < LOCK_SECONDS]
        self.fails[(g["id"], ip)] = recent
        if len(recent) >= LOCK_AFTER:
            return max(0.0, recent[-LOCK_AFTER] + LOCK_SECONDS - now)
        return 0.0

    def check_pin(self, g: dict, pin: str, ip: str, net: str) -> str:
        """'ok' | 'wrong' | 'locked' (this IP, just now) | 'disabled' (link switched off after too many failures).
        On 'ok' also returns whether the network was new via g['_newNet'] (not persisted)."""
        now = time.time()
        good = valid_pin(pin) and hmac.compare_digest(pin_hash(pin, bytes.fromhex(g["pinSalt"])), g["pinHash"])
        if good:
            self.fails.pop((g["id"], ip), None)
            g["failTotal"] = 0
            g["_newNet"] = net not in g["knownNets"]
            if g["_newNet"]:
                g["knownNets"] = (g["knownNets"] + [net])[-20:]
            g["lastLoginAt"] = now
            self.save()
            return "ok"
        self.fails.setdefault((g["id"], ip), []).append(now)
        g["failTotal"] += 1
        result = "wrong"
        if g["failTotal"] >= DISABLE_AFTER:
            g["active"] = False
            g["disabledReason"] = "Zu viele falsche PINs – automatisch deaktiviert."
            g["epoch"] += 1
            result = "disabled"
        elif len([t for t in self.fails[(g["id"], ip)] if now - t < LOCK_SECONDS]) == LOCK_AFTER:
            result = "locked"
        self.save()
        return result

    def touch_action(self, g: dict) -> None:
        g["lastActionAt"] = time.time()
        self.save()
