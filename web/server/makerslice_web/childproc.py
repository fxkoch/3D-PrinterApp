"""Child processes for the heavy work (API.md 13.5): preview parser, STL→3MF, picture shrinking.

Each runs as `python3 -I -B -c <bootstrap> <module> <args…>`: isolated mode keeps the working directory and
PYTHONPATH out of sys.path (so `-m` cannot find the package); the fixed bootstrap only adds the server folder.
Arguments are paths, never data (a camera picture goes in over stdin). At most one child per kind at a time, a time limit, and each child watches its own
peak RSS with `rss_guard()` (exit code 71)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import resource
import sys
from pathlib import Path

log = logging.getLogger("makerslice.child")

SERVER_DIR = Path(__file__).resolve().parents[1]
BOOTSTRAP = ("import sys, runpy; sys.path.insert(0, sys.argv[1]); mod = sys.argv[2]; "
             "sys.argv = [mod] + sys.argv[3:]; runpy.run_module(mod, run_name='__main__', alter_sys=True)")
RSS_EXIT = 71
_locks: dict[str, asyncio.Lock] = {}


class ChildError(Exception):
    pass


def peak_rss_mb() -> float:
    """Peak RSS of this process. Linux: VmHWM of its own memory map – ru_maxrss keeps the PARENT's peak across exec
    (the service's high-water mark), so once the service had passed 80 MB every child "exceeded" its limit at start
    (live preview of a 57 MB plate failed all night, 2026-12-13)."""
    with contextlib.suppress(OSError, ValueError):
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def rss_guard(limit_mb: int) -> None:
    """Called by a child now and then: leaves with RSS_EXIT above the limit."""
    if peak_rss_mb() > limit_mb:
        sys.stderr.write(f"Speichergrenze {limit_mb} MB überschritten\n")
        sys.stderr.flush()
        os._exit(RSS_EXIT)


async def run(kind: str, module: str, args: list[str], *, timeout: float = 600.0, stdin: bytes | None = None) -> str:
    """Runs makerslice_web.<module> with args (and `stdin` as its input); returns its stdout (≤ 64 KB). Raises
    ChildError with stderr's last line."""
    lock = _locks.setdefault(kind, asyncio.Lock())
    async with lock:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", "-c", BOOTSTRAP, str(SERVER_DIR), f"makerslice_web.{module}", *args,
            stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
        except BaseException as e:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.shield(proc.wait())
            if isinstance(e, asyncio.TimeoutError):
                raise ChildError("Zeitlimit überschritten") from None
            raise
        if proc.returncode != 0:
            last = (err or b"").decode("utf-8", "replace").strip().splitlines()
            reason = "Speichergrenze überschritten" if proc.returncode == RSS_EXIT else (last[-1] if last else f"Code {proc.returncode}")
            log.warning("Kindprozess %s endete mit %s: %s", module, proc.returncode, reason[:300])
            raise ChildError(reason[:300])
        return (out or b"")[:65536].decode("utf-8", "replace")
