"""Shares of one print each (API.md 17.1): token from secrets.token_urlsafe(24) (192 bit), bound to printer + file
(+ task id). active → ended (print over; link valid 1 h more) → expired; revoked at any time; a different print on the
printer or 48 h after creation → expired. Kept in shares.json (0600, atomic) so they survive restarts; expired and
revoked ones are dropped after 24 h. Tokens never appear in the journal (only the internal id)."""
from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import time
from pathlib import Path

from ..errors import ApiError, invalid, not_found
from ..store import write_atomic

log = logging.getLogger("makerslice.share")

END_GRACE = 3600.0
MAX_LIFETIME = 48 * 3600.0
FORGET_AFTER = 24 * 3600.0
MAX_SHARES = 50
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")
SID_RE = re.compile(r"^s[0-9a-f]{16}$")
VALID = ("active", "ended")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def share_unavailable() -> ApiError:
    return ApiError(409, "share_unavailable", "Teilen geht nur während eines Drucks.")


def default_title(file_name: str | None) -> str:
    name = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    low = name.lower()
    for suffix in (".gcode.3mf", ".3mf", ".gcode", ".gco", ".g"):
        if low.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return clean_title(name) or "Druck"


def clean_title(value) -> str:
    if not isinstance(value, str):
        return ""
    return CONTROL.sub("", value).strip()[:80]


def check_title(value) -> str:
    t = clean_title(value)
    if not t:
        raise invalid("Bitte einen Titel eintragen (1–80 Zeichen).", "title")
    return t


class ShareStore:
    def __init__(self, state_dir: Path, on_change=None) -> None:
        self.path = state_dir / "shares.json"
        self.shares: list[dict] = []
        self.on_change = on_change or (lambda share, what: None)

    # --- persistence -------------------------------------------------------------------------------------------------
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.error("shares.json nicht lesbar (%s) – keine Freigaben", e)
            return
        items = raw.get("shares") if isinstance(raw, dict) else None
        for s in items if isinstance(items, list) else []:
            if not isinstance(s, dict) or not SID_RE.match(str(s.get("id", ""))) or \
                    not TOKEN_RE.match(str(s.get("token", ""))) or s.get("state") not in (*VALID, "expired", "revoked"):
                continue
            self.shares.append(s)
        self.tick(save=False)
        self.save()

    def save(self) -> None:
        write_atomic(self.path, json.dumps({"version": 1, "shares": self.shares}, ensure_ascii=False).encode(), 0o600)

    # --- lookups -------------------------------------------------------------------------------------------------------
    def get(self, sid: str) -> dict:
        s = next((s for s in self.shares if s["id"] == sid), None) if SID_RE.match(sid or "") else None
        if s is None:
            raise not_found("Freigabe nicht gefunden.")
        return s

    def by_token(self, token: str) -> dict | None:
        """The valid share of a token; compares with every known token in constant time."""
        if not TOKEN_RE.match(token or ""):
            return None
        found = None
        given = token.encode()
        for s in self.shares:
            if hmac.compare_digest(given, s["token"].encode()) and s["state"] in VALID:
                found = s
        if found is not None and not self._still_valid(found, time.time()):
            return None
        return found

    def any_valid(self) -> bool:
        return any(s["state"] in VALID for s in self.shares)

    def valid_for(self, printer_id: str) -> list[dict]:
        return [s for s in self.shares if s["printerId"] == printer_id and s["state"] in VALID]

    def active_for(self, printer_id: str) -> list[dict]:
        return [s for s in self.shares if s["printerId"] == printer_id and s["state"] == "active"]

    # --- changes -------------------------------------------------------------------------------------------------------
    def create(self, printer_id: str, printer_name: str, status, title) -> tuple[dict, bool]:
        """(share, created); an active share of the same print is returned as it is."""
        if status is None or not status.is_active or status.isIdle or not status.fileName:
            raise share_unavailable()
        for s in self.active_for(printer_id):
            if s["fileName"] == status.fileName and (not s.get("taskId") or s["taskId"] == status.taskId):
                return s, False
        chosen = default_title(status.fileName) if title is None else check_title(title)
        now = time.time()
        s = {"id": "s" + secrets.token_hex(8), "token": secrets.token_urlsafe(24), "printerId": printer_id,
             "printerName": printer_name, "title": chosen, "fileName": status.fileName, "taskId": status.taskId,
             "state": "active", "createdAt": round(now, 3), "endedAt": None, "expiresAt": None, "revokedAt": None,
             "final": None}
        self.shares.insert(0, s)
        del self.shares[MAX_SHARES:]
        self.save()
        log.info("Freigabe %s angelegt", s["id"])
        self.on_change(s, "created")
        return s, True

    def rename(self, sid: str, title) -> dict:
        s = self.get(sid)
        s["title"] = check_title(title)
        self.save()
        self.on_change(s, "renamed")
        return s

    def revoke(self, sid: str) -> dict:
        s = self.get(sid)
        if s["state"] in VALID:
            s["state"], s["revokedAt"] = "revoked", round(time.time(), 3)
            self.save()
            log.info("Freigabe %s widerrufen", s["id"])
            self.on_change(s, "revoked")
        return s

    def _expire(self, s: dict, why: str) -> None:
        s["state"] = "expired"
        if s["expiresAt"] is None or s["expiresAt"] > time.time():
            s["expiresAt"] = round(time.time(), 3)
        log.info("Freigabe %s abgelaufen (%s)", s["id"], why)
        self.on_change(s, "expired")

    def _still_valid(self, s: dict, now: float) -> bool:
        if now - s["createdAt"] > MAX_LIFETIME:
            return False
        return not (s["state"] == "ended" and s["expiresAt"] is not None and now >= s["expiresAt"])

    def tick(self, save: bool = True) -> bool:
        """Time-based changes; returns whether anything changed."""
        now = time.time()
        changed = False
        for s in list(self.shares):
            if s["state"] in VALID and not self._still_valid(s, now):
                self._expire(s, "Zeit")
                changed = True
            elif s["state"] in ("expired", "revoked"):
                gone = s.get("revokedAt") or s.get("expiresAt") or s.get("endedAt") or s["createdAt"]
                if now - gone > FORGET_AFTER:
                    self.shares.remove(s)
                    changed = True
        if changed and save:
            self.save()
        return changed

    def observe(self, printer_id: str, status, snapshot) -> bool:
        """A fresh status of the printer: the shared print ends, or a different print starts. `snapshot(share)` builds
        the values kept after the end. Returns whether a share changed."""
        changed = False
        for s in self.valid_for(printer_id):
            same = status.fileName == s["fileName"] and (not s.get("taskId") or not status.taskId
                                                        or status.taskId == s["taskId"])
            running = status.is_active and not status.isIdle
            if running and not same:
                self._expire(s, "anderer Druck")
                changed = True
            elif s["state"] == "active" and not running:
                now = time.time()
                s["final"] = snapshot(s)
                s["state"], s["endedAt"], s["expiresAt"] = "ended", round(now, 3), round(now + END_GRACE, 3)
                log.info("Freigabe %s: Druck beendet", s["id"])
                self.on_change(s, "ended")
                changed = True
        if changed:
            self.save()
        return changed

    def remove_printer(self, printer_id: str) -> None:
        changed = False
        for s in self.valid_for(printer_id):
            self._expire(s, "Drucker entfernt")
            changed = True
        if changed:
            self.save()
