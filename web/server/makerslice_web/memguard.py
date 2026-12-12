"""Own memory limit: MemoryMax= is ignored on netzpi (no memory cgroup), so the service exits above the limit and
systemd (Restart=on-failure) starts it again – the same approach as netzpi-web."""
from __future__ import annotations

import asyncio
import ctypes
import gc
import logging
import os

log = logging.getLogger("makerslice.memguard")

EXIT_CODE = 75
_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def rss_bytes() -> int | None:
    """Current resident set size, or None where /proc is missing (macOS during development)."""
    try:
        with open("/proc/self/statm", "rb") as f:
            return int(f.read().split()[1]) * _PAGE
    except (OSError, IndexError, ValueError):
        return None


def release() -> None:
    """Hands freed memory back to the system. CPython/glibc keep the pages of a large, already finished operation
    (a 115 MB mesh read on 2026-12-12) resident, and the guard then restarted the service – killing a running slice."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):   # not glibc (macOS during development)
        pass


async def watch(limit_mb: int, interval: float = 10.0) -> None:
    limit = limit_mb * 1024 * 1024
    if rss_bytes() is None:
        log.info("Speicherwächter nicht verfügbar (kein /proc/self/statm)")
        return
    while True:
        rss = rss_bytes() or 0
        if rss > limit * 0.7:
            release()
            rss = rss_bytes() or 0
        if rss > limit:
            log.error("Speichergrenze überschritten (%d MB) – Neustart durch systemd", rss // (1024 * 1024))
            logging.shutdown()
            os._exit(EXIT_CODE)
        await asyncio.sleep(interval)
