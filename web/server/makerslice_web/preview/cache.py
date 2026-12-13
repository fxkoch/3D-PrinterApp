"""Finished previews on disk (API.md 19.5): CacheDirectory/preview/<key>.bin + <key>.bin.gz, 64 MB, LRU by mtime.
The key is sha256(printerId | path | size | mtime-or-taskId)[:32]; the downloaded G-code never stays."""
from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import shutil
import struct
import time
from pathlib import Path

log = logging.getLogger("makerslice.preview")

BUDGET = 64 * 1024 * 1024
KEY_RE = re.compile(r"^[0-9a-f]{32}$")
TOUCH_INTERVAL = 3600.0


def make_key(printer_id: str, path: str, size: int, stamp) -> str:
    raw = f"{printer_id}|{path}|{size}|{stamp}|s2".encode("utf-8", "replace")   # s2: with surfaces (2026-12-14)
    return hashlib.sha256(raw).hexdigest()[:32]


def header_info(path: Path) -> dict | None:
    """layers, segments, flags and size from an MSPV file's 64-byte header."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
        size = path.stat().st_size
    except OSError:
        return None
    if len(head) < 64 or head[:4] != b"MSPV":
        return None
    _, version, flags, layers, _runs, _points, segments = struct.unpack_from("<4sHHIIII", head, 0)
    if version != 1:
        return None
    return {"layers": layers, "segments": segments, "flags": flags, "bytes": size}


class PreviewCache:
    def __init__(self, cache_dir: Path, budget: int = BUDGET) -> None:
        self.dir = cache_dir / "preview"
        self.tmp = self.dir / "tmp"
        self.budget = budget

    def prepare(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def bin_path(self, key: str) -> Path:
        if not KEY_RE.match(key):
            raise ValueError("bad key")
        return self.dir / f"{key}.bin"

    def gz_path(self, key: str) -> Path:
        return self.bin_path(key).with_name(f"{key}.bin.gz")

    def lookup(self, key: str) -> dict | None:
        p = self.bin_path(key)
        info = header_info(p)
        if info is None:
            return None
        try:
            if time.time() - p.stat().st_mtime > TOUCH_INTERVAL:
                os.utime(p)
        except OSError:
            pass
        return info

    def store(self, key: str, built: Path) -> dict | None:
        """Moves a finished file in, writes the gzip copy (blocking – worker thread) and keeps the budget."""
        target = self.bin_path(key)
        os.replace(built, target)
        os.chmod(target, 0o600)
        gz_tmp = self.tmp / f"{key}.gz.part"
        with open(target, "rb") as src, gzip.open(gz_tmp, "wb", compresslevel=6) as dst:
            while chunk := src.read(256 * 1024):
                dst.write(chunk)
        os.replace(gz_tmp, self.gz_path(key))
        return header_info(target)

    def evict(self, keep: set[str]) -> None:
        files = []
        total = 0
        for p in self.dir.glob("*.bin*"):
            try:
                st = p.stat()
            except OSError:
                continue
            total += st.st_size
            files.append((st.st_mtime, p, st.st_size))
        files.sort()
        for mtime, p, size in files:
            if total <= self.budget:
                break
            key = p.name.split(".", 1)[0]
            if key in keep:
                continue
            p.unlink(missing_ok=True)
            total -= size
            log.info("Vorschau-Cache: %s entfernt", p.name)
