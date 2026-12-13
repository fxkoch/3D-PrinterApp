"""Local slice worker (API.md 16.7): a computer with OrcaSlicer – the owner's Mac running tools/cloudslice/mac_worker.py –
polls the hub for work. While it is online a slice job goes to it instead of GitHub Actions; GitHub stays the fallback
when the worker does not take the job or stops answering. One job at a time, like the cloud (16.3).

The worker talks to 127.0.0.1:8095 through an SSH tunnel as the owner (same headers as tailscale serve sets), so it needs
no port, no extra secret and no Tailscale on the computer. Files go both ways as streams (memory limit of the service)."""
from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import not_found

ONLINE_FOR = 45.0       # a poll within this many seconds = online
POLL_MAX = 25.0         # longest long-poll
CLAIM_TIMEOUT = 30.0    # an online worker takes a job within a second; 30 s without = gone (sleeping Mac)
BEAT_TIMEOUT = 120.0    # the worker reports every 10 s while OrcaSlicer runs
MAX_GCODE = 1024 ** 3


class WorkerUnavailable(Exception):
    """The worker did not take the job or stopped answering – the caller falls back to GitHub."""


@dataclass
class Offer:
    id: str
    files: dict[str, Path]
    gcode: Path | None
    kind: str = "slice"             # "slice" | "names" (16.8: build a personalised plate, then slice it)
    claimed: asyncio.Event = field(default_factory=asyncio.Event)
    done: asyncio.Future | None = None
    state: str = "offered"          # offered → claimed
    beat: float = 0.0


class WorkerLink:
    def __init__(self) -> None:
        self.last_seen = 0.0
        self.name: str | None = None
        self.orca: str | None = None
        self.jobs_done = 0
        self.templates: list[dict] = []     # personalised plates the Mac can build (16.8), from its hello
        self.offers: dict[str, Offer] = {}  # a names job and the slice job it starts run at the same time
        self._wake: asyncio.Event | None = None

    def _event(self) -> asyncio.Event:
        if self._wake is None:
            self._wake = asyncio.Event()
        return self._wake

    def online(self) -> bool:
        return time.time() - self.last_seen < ONLINE_FOR

    def status_json(self) -> dict:
        return {"online": self.online(), "lastSeen": round(self.last_seen, 3) if self.last_seen else None,
                "name": self.name, "orca": self.orca, "busy": any(o.state == "claimed" for o in self.offers.values()),
                "jobsDone": self.jobs_done, "templates": self.templates if self.online() else []}

    def hello(self, name: str, orca: str, templates: list) -> None:
        self.last_seen = time.time()
        self.name, self.orca = name or self.name, orca or self.orca
        ok = []
        for t in templates[:20] if isinstance(templates, list) else []:
            if isinstance(t, dict) and isinstance(t.get("id"), str) and isinstance(t.get("capacity"), int):
                ok.append({"id": t["id"][:40], "title": str(t.get("title") or t["id"])[:60], "capacity": max(1, min(200, t["capacity"])),
                           "maxLen": max(1, min(60, int(t.get("maxLen") or 30))), "hint": str(t.get("hint") or "")[:200]})
        self.templates = ok

    async def poll(self, name: str, orca: str, wait: float) -> Offer | None:
        """Long-poll of the worker: returns a job it now owns, or None after `wait` seconds."""
        self.name, self.orca = name or self.name, orca or self.orca
        deadline = time.monotonic() + max(0.0, min(wait, POLL_MAX))
        while True:
            self.last_seen = time.time()
            o = next((x for x in self.offers.values() if x.state == "offered"), None)
            if o is not None:
                o.state, o.beat = "claimed", time.time()
                o.claimed.set()
                return o
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            ev = self._event()
            ev.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ev.wait(), timeout=min(left, 5.0))

    def claimed(self, jid: str) -> Offer:
        """The job the worker is working on – 404 once the hub gave it up (cancelled, timed out): the worker stops."""
        o = self.offers.get(jid)
        if o is None or o.state != "claimed":
            raise not_found("Auftrag nicht (mehr) vorhanden.")
        o.beat = self.last_seen = time.time()      # a busy Mac is online
        return o

    def finish(self, jid: str, info: dict) -> None:
        o = self.claimed(jid)
        if o.done is not None and not o.done.done():
            o.done.set_result(info)

    async def run(self, jid: str, files: dict[str, Path], gcode: Path | None, on_state, kind: str = "slice") -> dict:
        """Offers the job and returns the worker's result.json. WorkerUnavailable when it never takes it or goes quiet."""
        o = Offer(id=jid, files=files, gcode=gcode, kind=kind, done=asyncio.get_running_loop().create_future())
        self.offers[jid] = o
        self._event().set()
        try:
            try:
                await asyncio.wait_for(o.claimed.wait(), CLAIM_TIMEOUT)
            except asyncio.TimeoutError:
                raise WorkerUnavailable("Der Mac hat den Auftrag nicht abgeholt.") from None
            on_state("slicing")
            while True:
                try:
                    info = await asyncio.wait_for(asyncio.shield(o.done), 5.0)
                except asyncio.TimeoutError:
                    if time.time() - o.beat > BEAT_TIMEOUT:
                        raise WorkerUnavailable("Der Mac meldet sich nicht mehr.") from None
                    continue
                if isinstance(info, dict) and info.get("retry") is True:
                    # OrcaSlicer crashed on the Mac (its environment, not the model): GitHub gets a go
                    raise WorkerUnavailable(f"Der Mac konnte nicht slicen ({str(info.get('error'))[:200]}).")
                self.jobs_done += 1
                return info
        finally:
            if self.offers.get(jid) is o:
                del self.offers[jid]
