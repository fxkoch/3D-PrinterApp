"""Camera: latest picture per printer only (≤ 2 MB), fetched on demand; U1 wake-up via Moonraker WebSocket
camera.start_monitor every 5 s while watched; Bambu TLS 6000 stream; Kobra FLV pass-through – API.md 8."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from .drivers.base import Driver
from .errors import PrinterError

log = logging.getLogger("makerslice.camera")

WATCH_TIMEOUT = 15.0  # no picture asked for this long: the feed stops
FIRST_FRAME_GRACE = 10.0  # 204 until then, 503 afterwards
RETRY_DELAY = 3.0


class Feed:
    """Pictures of one printer while somebody asks for them."""

    def __init__(self, driver_of: Callable[[], Driver | None], name: str) -> None:
        self.driver_of = driver_of
        self.name = name
        self.frame: bytes | None = None
        self.seq = 0
        self.frame_time = 0.0
        self.error: str | None = None
        self.started = 0.0
        self.last_request = 0.0
        self.task: asyncio.Task | None = None

    @property
    def watched(self) -> bool:
        return time.monotonic() - self.last_request < WATCH_TIMEOUT

    def touch(self) -> None:
        now = time.monotonic()
        self.last_request = now
        if self.task is None or self.task.done():
            self.started = now
            self.error = None
            self.task = asyncio.create_task(self._run())

    async def _consume(self, driver: Driver) -> None:
        async with contextlib.aclosing(driver.camera_frames()) as frames:
            async for jpeg in frames:
                self.frame = jpeg
                self.seq += 1
                self.frame_time = time.time()
                self.error = None

    async def _run(self) -> None:
        inner: asyncio.Task | None = None
        try:
            while self.watched:
                driver = self.driver_of()
                if driver is None:
                    return
                inner = asyncio.create_task(self._consume(driver))
                while not inner.done() and self.watched:
                    await asyncio.wait({inner}, timeout=1.0)
                if not inner.done():
                    inner.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await inner
                    break
                exc = inner.exception()
                if exc is not None:
                    self.error = str(exc) if isinstance(exc, PrinterError) else "Kamera nicht erreichbar"
                    if not isinstance(exc, PrinterError):
                        log.warning("Kamera %s: %r", self.name, exc)
                await asyncio.sleep(RETRY_DELAY)
        finally:
            # stopped (printer removed, service ends): the reading task goes too – it used to outlive the feed and
            # open a new HTTP session after the shared one was closed
            if inner is not None and not inner.done():
                inner.cancel()
            # Nobody watches: free the picture too (only the latest one is ever kept).
            self.frame = None

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task
        self.task = None
        self.frame = None

    def picture(self) -> tuple[str, bytes | None]:
        """("frame", jpeg) | ("wait", None) | ("unavailable", None)."""
        if self.frame is not None and not (self.error and time.time() - self.frame_time > FIRST_FRAME_GRACE):
            return "frame", self.frame
        if self.error is None and time.monotonic() - self.started < FIRST_FRAME_GRACE:
            return "wait", None
        return "unavailable", None
