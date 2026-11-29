"""printers.json in the state dir (0600, atomic writes), seeding from MAKERSLICE_SEED, backups: previous version
before every change (keep 10) and one daily copy (keep 7) – API.md 3.3."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

from . import constants
from .models import PrinterConnection, new_id

log = logging.getLogger("makerslice.store")

DAILY_AT = (3, 40)


def write_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    """temp file + fsync + rename, so a power cut never leaves half a file."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


class PrinterStore:
    def __init__(self, state_dir: Path, seed: str | None = None) -> None:
        self.path = state_dir / "printers.json"
        self.backups = state_dir / "backups"
        self.daily = self.backups / "daily"
        self.printers: list[PrinterConnection] = []
        self._load(seed)

    # --- loading ---------------------------------------------------------------------------------------------------
    def _load(self, seed: str | None) -> None:
        if not self.path.exists():
            self.printers = self._seeded(seed)
            if self.printers:
                self._write()
                log.info("Erststart: Drucker „%s“ aus MAKERSLICE_SEED angelegt", self.printers[0].name)
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = raw if isinstance(raw, list) else raw.get("printers", [])
            self.printers = [PrinterConnection.from_store(o) for o in items if isinstance(o, dict)]
        except (OSError, ValueError, AttributeError) as e:
            # Never overwrite a file that could not be read: the user restores it (README).
            log.error("printers.json nicht lesbar (%s) – Liste bleibt leer, Datei unverändert", e)
            self.printers = []
            self._broken = True
            return
        os.chmod(self.path, 0o600)

    _broken = False

    @staticmethod
    def _seeded(seed: str | None) -> list[PrinterConnection]:
        if not seed:
            return []
        parts = seed.split(":", 2)
        if len(parts) != 3 or parts[0] not in constants.MODELS or parts[1] not in constants.MODELS[parts[0]]["kinds"]:
            log.warning("MAKERSLICE_SEED ungültig: %s", seed)
            return []
        model, kind, host = parts
        return [PrinterConnection(id=new_id(), name=constants.MODELS[model]["name"], host=host, model=model, kind=kind)]

    # --- access ------------------------------------------------------------------------------------------------------
    def get(self, pid: str) -> PrinterConnection | None:
        return next((p for p in self.printers if p.id == pid), None)

    def add(self, p: PrinterConnection) -> None:
        self._change([*self.printers, p])

    def update(self, p: PrinterConnection) -> None:
        self._change([p if q.id == p.id else q for q in self.printers])

    def remove(self, pid: str) -> None:
        self._change([q for q in self.printers if q.id != pid])

    # --- writing and backups -----------------------------------------------------------------------------------------
    def _serialize(self, printers: list[PrinterConnection]) -> bytes:
        return (json.dumps([p.to_store() for p in printers], ensure_ascii=False, indent=2) + "\n").encode()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.path, self._serialize(self.printers))

    def _change(self, printers: list[PrinterConnection]) -> None:
        if self._broken:
            # Keep the unreadable file for a manual restore: move it aside first.
            aside = self.path.with_name(f"printers.unreadable-{time.strftime('%Y%m%d-%H%M%S')}.json")
            os.replace(self.path, aside)
            log.warning("Unlesbare printers.json nach %s verschoben", aside.name)
            self._broken = False
        if self.path.exists():
            self._rotate()
        self.printers = printers
        self._write()
        self.daily_copy(force_today=True)

    def _rotate(self) -> None:
        self.backups.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.backups / f"printers-{stamp}.json"
        n = 1
        while target.exists():
            target = self.backups / f"printers-{stamp}-{n}.json"
            n += 1
        write_atomic(target, self.path.read_bytes())
        old = sorted(self.backups.glob("printers-*.json"))
        for f in old[: max(0, len(old) - constants.BACKUPS_KEPT)]:
            f.unlink(missing_ok=True)

    def daily_copy(self, force_today: bool = False) -> bool:
        """One copy per day: at the first save of the day, or from the daily run after 03:40."""
        now = datetime.now()
        if not force_today and (now.hour, now.minute) < DAILY_AT:
            return False
        if not self.path.exists() or self._broken:
            return False
        self.daily.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.daily / f"printers-{now:%Y-%m-%d}.json"
        if target.exists():
            return False
        write_atomic(target, self.path.read_bytes())
        old = sorted(self.daily.glob("printers-*.json"))
        for f in old[: max(0, len(old) - constants.DAILY_BACKUPS_KEPT)]:
            f.unlink(missing_ok=True)
        return True
