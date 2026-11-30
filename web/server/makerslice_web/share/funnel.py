"""Funnel only while a link is active (API.md 17.4). The service stays unprivileged: it writes the wanted state
("on\\n"/"off\\n", atomically) to StateDirectory/funnel/wanted, a systemd path unit starts the root oneshot
deploy/makerslice-funnel.sh, which only ever runs `tailscale funnel --https=8443 …` and writes its result to
/run/makerslice-funnel/state. The service reads that file back; only a confirmed "on" shows the public link."""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("makerslice.funnel")

FAST, SLOW, PATIENCE = 2.0, 60.0, 60.0
NO_HELPER = "Der Funnel-Helfer ist nicht eingerichtet (makerslice-funnel.path)."
NO_ANSWER = "Der Funnel-Helfer antwortet nicht."


class Funnel:
    def __init__(self, wanted_path: Path, state_path: Path, on_change: Callable[[dict], None] | None = None) -> None:
        self.wanted_path = wanted_path
        self.state_path = state_path
        self.on_change = on_change or (lambda state: None)
        self.wanted = "off"
        self.wanted_since = time.monotonic()
        self.state = self._compose(None)

    # --- wanted --------------------------------------------------------------------------------------------------------
    def want(self, on: bool, force: bool = False) -> None:
        value = "on" if on else "off"
        if value == self.wanted and not force:
            return
        self.wanted = value
        self.wanted_since = time.monotonic()
        self.wanted_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.wanted_path.with_name(".wanted.tmp")
        with open(tmp, "w", encoding="ascii") as f:
            f.write(value + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.wanted_path)
        log.info("Funnel gewünscht: %s", value)
        self.refresh()

    # --- applied ------------------------------------------------------------------------------------------------------
    def _read(self) -> dict | None:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                raw = json.loads(f.read(4096))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _compose(self, raw: dict | None) -> dict:
        if raw is None:
            return {"wanted": self.wanted, "applied": None, "ok": False, "message": NO_HELPER, "at": None,
                    "helper": False}
        applied = raw.get("applied") if raw.get("applied") in ("on", "off") else None
        ok = raw.get("ok") is True
        message = raw.get("message") if isinstance(raw.get("message"), str) else None
        at = raw.get("at") if isinstance(raw.get("at"), (int, float)) else None
        helper_wanted = raw.get("wanted")
        if (helper_wanted != self.wanted or applied != self.wanted) and \
                time.monotonic() - self.wanted_since > PATIENCE:
            ok, message = False, message or NO_ANSWER
        return {"wanted": self.wanted, "applied": applied, "ok": ok, "message": message[:300] if message else None,
                "at": at, "helper": True}

    def refresh(self) -> dict:
        new = self._compose(self._read())
        if new != self.state:
            self.state = new
            self.on_change(new)
        return new

    @property
    def settled(self) -> bool:
        return self.state["applied"] == self.wanted

    @property
    def public(self) -> bool:
        """The public address is confirmed on."""
        return self.wanted == "on" and self.state["applied"] == "on" and self.state["ok"]

    def interval(self) -> float:
        if not self.settled and time.monotonic() - self.wanted_since <= PATIENCE + FAST:
            return FAST
        return SLOW if self.settled else FAST * 5
