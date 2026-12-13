"""Guest access links (Gastzugang) – one public link per person (Funnel HTTPS 10000), no Tailscale needed.

Rules (netzpi 2026-12-05, extended by the owner's decision for full printing rights):
- link token secrets.token_urlsafe(32), stored only as SHA-256; password (≥ 10 characters, scrypt) shown once;
- a NEW DEVICE must be approved by the owner in the hub before it gets a session (Telegram tells the owner);
  approved devices stay signed in up to 90 days (device cookie, stored only as SHA-256);
- expiry required, at most 90 days; rights "view" (status, camera), "control" (+ pause/resume/cancel) or "full"
  (the whole hub UI as a member: print, start, upload, library, discover, slicing – never printer management,
  access codes, tokens, accounts, alerts, shares, guest links or users);
- lock: 5 wrong passwords per link and IP -> 15 minutes; 20 in total -> link deactivated (owner switches it on);
- deactivating, expiry, rights or password change ends every session (epoch); removing a device ends its sessions.
File guests.json in the state dir (0600). Never logged: tokens, passwords, hashes, full IPs."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

_SAVE_LOCK = __import__('threading').Lock()   # saves run from worker threads and the loop


MAX_DAYS = 90
# "owner": like "full", but with the owner's rights (settings, users, guests) – the owner's own phone on the road
RIGHTS = ("view", "control", "full", "owner")
FULL_SITE = ("full", "owner")     # rights that get the whole website (forwarded to the hub)
MIN_PASSWORD = 10
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60
DISABLE_AFTER = 20
MAX_DEVICES = 10
DEVICE_DAYS = 90
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}   # ~16 MB, ~0.1 s on the Pi 3 – once per login attempt
WORDS = ("Ahorn", "Birke", "Wolke", "Tiger", "Kiesel", "Mond", "Feder", "Lampe", "Nebel", "Otter", "Pinie", "Quelle",
         "Rabe", "Sonne", "Tulpe", "Ufer", "Welle", "Zebra", "Anker", "Blitz", "Dachs", "Eule", "Fuchs", "Garten",
         "Hafen", "Insel", "Kerze", "Linde", "Marke", "Nuss", "Perle", "Regen", "Stern", "Wiese", "Kompass", "Biber")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("ascii", "replace")).hexdigest()


token_hash = sha


def secret_hash(secret: str, salt: bytes) -> str:
    return hashlib.scrypt(secret.encode(), salt=salt, maxmem=64 * 1024 * 1024, **SCRYPT).hex()


def new_password() -> str:
    """Readable, ~62 bits: three words and four digits, e.g. "Otter-Regen-Linde-4821"."""
    return "-".join(secrets.choice(WORDS) for _ in range(3)) + "-" + "".join(secrets.choice("0123456789") for _ in range(4))


def valid_password(pw) -> bool:
    return isinstance(pw, str) and MIN_PASSWORD <= len(pw) <= 128


class GuestStore:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "guests.json"
        self.guests: list[dict] = []
        self.fails: dict[tuple[str, str], list[float]] = {}   # (guest id, ip) -> recent failure times (memory only)

    # --- persistence ---------------------------------------------------------------------------------------------------
    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.guests = [g for g in data.get("guests", []) if isinstance(g, dict) and g.get("id") and g.get("pwHash")]
        except (FileNotFoundError, OSError, ValueError):
            self.guests = []

    def save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(".guests.json.tmp" + '.' + __import__('secrets').token_hex(4))
        with _SAVE_LOCK:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 2, "guests": self.guests}, f, ensure_ascii=False, indent=1)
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

    @staticmethod
    def device(g: dict, did: str) -> dict | None:
        return next((d for d in g.get("devices", []) if d["id"] == did), None)

    def device_by_token(self, g: dict, token: str | None) -> dict | None:
        if not token or not 20 <= len(token) <= 64:
            return None
        h = sha(token)
        return next((d for d in g.get("devices", []) if hmac.compare_digest(d["tokenHash"], h)), None)

    @staticmethod
    def device_ok(d: dict | None, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return d is not None and d.get("approved") and now < d.get("approvedAt", 0) + DEVICE_DAYS * 86400

    # --- owner actions (hub, tailnet only) -----------------------------------------------------------------------------
    def create(self, name: str, days: int, rights: str, password: str | None = None) -> tuple[dict, str, str]:
        name = (name or "").strip()[:40]
        if not name:
            raise ValueError("name")
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
            raise ValueError("days")
        if rights not in RIGHTS:
            raise ValueError("rights")
        if password is not None and not valid_password(password):
            raise ValueError("password")
        password = password or new_password()
        token = secrets.token_urlsafe(32)
        salt = secrets.token_bytes(16)
        now = time.time()
        g = {"id": "g" + secrets.token_hex(8), "name": name, "rights": rights, "active": True,
             "createdAt": now, "expiresAt": now + days * 86400, "tokenHash": token_hash(token),
             "pwSalt": salt.hex(), "pwHash": secret_hash(password, salt), "epoch": 1, "failTotal": 0,
             "disabledReason": None, "devices": [], "lastLoginAt": None, "lastActionAt": None}
        self.guests.append(g)
        self.save()
        return g, token, password

    def renew_owner(self, g: dict, d: dict | None, now: float | None = None) -> None:
        """Rights "owner" (the owner's own phone): the access and the device's approval do not run out while they
        are used – each use pushes both 90 days ahead (saved at most once a day). Unused for 90 days they still end."""
        if g.get("rights") != "owner":
            return
        now = time.time() if now is None else now
        changed = False
        if g["expiresAt"] - now < (MAX_DAYS - 1) * 86400:
            g["expiresAt"] = now + MAX_DAYS * 86400
            changed = True
        if d is not None and d.get("approved") and now - d.get("approvedAt", 0) > 86400:
            d["approvedAt"] = now
            changed = True
        if changed:
            self.save()

    def update(self, gid: str, *, active: bool | None = None, days: int | None = None, rights: str | None = None,
               reset_password: bool = False) -> tuple[dict, str | None]:
        g = self.get(gid)
        if g is None:
            raise KeyError(gid)
        password = None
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
        if reset_password:
            password = new_password()
            salt = secrets.token_bytes(16)
            g["pwSalt"], g["pwHash"] = salt.hex(), secret_hash(password, salt)
            end_sessions = True
        if end_sessions:
            g["epoch"] += 1
        self.save()
        return g, password

    def approve_device(self, gid: str, did: str) -> dict:
        g = self.get(gid)
        d = self.device(g, did) if g else None
        if d is None:
            raise KeyError(did)
        d["approved"] = True
        d["approvedAt"] = time.time()
        self.save()
        return g

    def remove_device(self, gid: str, did: str) -> dict:
        g = self.get(gid)
        d = self.device(g, did) if g else None
        if d is None:
            raise KeyError(did)
        g["devices"].remove(d)
        self.save()
        return g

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
        if recent:
            self.fails[(g["id"], ip)] = recent
        else:
            # no entry for an IP without recent failures: one POST per address must not grow memory (review 06.12.)
            self.fails.pop((g["id"], ip), None)
        if len(recent) >= LOCK_AFTER:
            return max(0.0, recent[-LOCK_AFTER] + LOCK_SECONDS - now)
        return 0.0

    def check_password(self, g: dict, password: str, ip: str) -> str:
        """'ok' | 'wrong' | 'locked' (this IP, just now) | 'disabled' (link switched off after too many failures)."""
        now = time.time()
        good = isinstance(password, str) and 0 < len(password) <= 128 and \
            hmac.compare_digest(secret_hash(password, bytes.fromhex(g["pwSalt"])), g["pwHash"])
        if good:
            self.fails.pop((g["id"], ip), None)
            g["failTotal"] = 0
            g["lastLoginAt"] = now
            self.save()
            return "ok"
        self.fails.setdefault((g["id"], ip), []).append(now)
        g["failTotal"] += 1
        result = "wrong"
        if g["failTotal"] >= DISABLE_AFTER:
            g["active"] = False
            g["disabledReason"] = "Zu viele falsche Passwörter – automatisch deaktiviert."
            g["epoch"] += 1
            result = "disabled"
        elif len([t for t in self.fails[(g["id"], ip)] if now - t < LOCK_SECONDS]) == LOCK_AFTER:
            result = "locked"
        self.save()
        return result

    def add_device(self, g: dict, label: str, net: str) -> tuple[dict, str]:
        """A new, NOT yet approved device after a correct password; returns (device, cookie token)."""
        token = secrets.token_urlsafe(32)
        d = {"id": "d" + secrets.token_hex(6), "tokenHash": sha(token), "approved": False, "createdAt": time.time(),
             "approvedAt": 0, "lastSeen": time.time(), "label": (label or "Gerät")[:60], "net": net}
        devices = g.setdefault("devices", [])
        # Keep at most MAX_DEVICES: drop the oldest unapproved ones first.
        while len(devices) >= MAX_DEVICES:
            victim = next((x for x in devices if not x.get("approved")), devices[0])
            devices.remove(victim)
        devices.append(d)
        self.save()
        return d, token

    def touch_action(self, g: dict) -> None:
        g["lastActionAt"] = time.time()
        self.save()
