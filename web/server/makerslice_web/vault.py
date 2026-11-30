"""Secrets in state_dir/secrets/ (folder 0700, files 0600, atomic writes) – API.md 13.2.

Only names, never contents, may appear in the journal. Nothing in here is ever sent to the browser."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .store import write_atomic

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}(\.json)?$")


class Vault:
    def __init__(self, state_dir: Path) -> None:
        self.dir = state_dir / "secrets"

    def _path(self, name: str) -> Path:
        if not NAME_RE.match(name):
            raise ValueError("invalid secret name")
        return self.dir / name

    def read(self, name: str) -> bytes | None:
        try:
            return self._path(name).read_bytes()
        except FileNotFoundError:
            return None

    def write(self, name: str, data: bytes) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        write_atomic(self._path(name), data, 0o600)

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)

    # --- helpers ---------------------------------------------------------------------------------------------------
    def read_text(self, name: str) -> str | None:
        raw = self.read(name)
        return raw.decode("utf-8", "replace").strip() if raw is not None else None

    def read_json(self, name: str) -> dict | None:
        raw = self.read(name)
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def write_json(self, name: str, data: dict) -> None:
        self.write(name, json.dumps(data, ensure_ascii=False).encode())
