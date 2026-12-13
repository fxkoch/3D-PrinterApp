"""Server-sent events /api/events: hello snapshot, state/printers/upload/log events, ping every 15 s, at most 8 clients,
bounded queue per client – API.md 10."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable

from aiohttp import web

from . import constants

log = logging.getLogger("makerslice.sse")

PING_INTERVAL = 15.0


class Client:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue(constants.SSE_QUEUE)
        self.closed = False

    def put(self, data: bytes) -> bool:
        if self.closed:
            return False
        try:
            self.queue.put_nowait(data)
            return True
        except asyncio.QueueFull:
            self.close()
            return False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        # Wake the writer; drop queued events to make room for the end marker.
        while True:
            try:
                self.queue.put_nowait(None)
                return
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    self.queue.get_nowait()


def frame(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n".encode()


class EventHub:
    def __init__(self) -> None:
        self.clients: list[Client] = []
        self.snapshot: Callable[[], dict] = lambda: {}
        self.on_count_change: Callable[[int], None] = lambda n: None

    @property
    def count(self) -> int:
        return len(self.clients)

    def broadcast(self, event: str, data: dict) -> None:
        if not self.clients:
            return
        payload = frame(event, data)
        for c in list(self.clients):
            c.put(payload)

    def close_all(self) -> None:
        for c in list(self.clients):
            c.close()

    async def handle(self, request: web.Request, still_allowed: Callable[[], bool] | None = None) -> web.StreamResponse:
        """still_allowed: checked at every event and ping (at least every 15 s) – a user or guest whose access was
        revoked, deactivated or changed loses the open stream too, not only new requests."""
        if len(self.clients) >= constants.SSE_MAX_CLIENTS:
            self.clients[0].close()  # the oldest goes; it reconnects when it is still needed
        client = Client()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream; charset=utf-8",
                                           "Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        await resp.prepare(request)
        self.clients.append(client)
        self.on_count_change(len(self.clients))
        try:
            await resp.write(b"retry: 3000\n\n" + frame("hello", self.snapshot()))
            while not client.closed:
                try:
                    data = await asyncio.wait_for(client.queue.get(), PING_INTERVAL)
                except asyncio.TimeoutError:
                    data = b": ping\n\n"
                if data is None:
                    break
                if still_allowed is not None and not still_allowed():
                    break
                await resp.write(data)
        except (ConnectionResetError, RuntimeError):
            pass
        finally:
            client.closed = True
            if client in self.clients:
                self.clients.remove(client)
            self.on_count_change(len(self.clients))
        return resp
