"""Part D – Livestream teilen (API.md 17): one public, read-only link per print, served by a separate listener on
127.0.0.1:8096 that Tailscale Funnel (8443) reaches only while a share is active (root helper, 17.4)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from aiohttp import web

from .funnel import Funnel
from .store import VALID, ShareStore

log = logging.getLogger("makerslice.share")

TICK = 5.0


class Shares:
    """The hub side: store + funnel + the JSON the hub's page sees (with the public URL once the funnel is on)."""

    def __init__(self, store: ShareStore, funnel: Funnel, origin: str, hub, eventlog, broadcast, preview) -> None:
        self.store = store
        self.funnel = funnel
        self.origin = origin.rstrip("/")
        self.hub = hub
        self.eventlog = eventlog
        self.broadcast = broadcast
        self.preview = preview
        self.viewers = lambda sid: 0
        self.total_viewers = lambda: 0
        self._counts: dict[str, int] = {}

    # --- JSON ----------------------------------------------------------------------------------------------------------
    def share_json(self, s: dict) -> dict:
        n = self.viewers(s["id"]) if s["state"] in VALID else 0
        url = f"{self.origin}/live/{s['token']}/" if s["state"] in VALID and self.funnel.public else None
        if s["state"] == "active":
            f = self.funnel.state
            if url:
                text = f"Öffentlich erreichbar · {n} Zuschauer" if n else "Öffentlich erreichbar · niemand schaut zu"
            elif not f["helper"] or (f["ok"] is False and f["message"]):
                text = f"Funnel-Fehler: {f['message']}"
            else:
                text = "Öffentliche Adresse wird eingeschaltet …"
        elif s["state"] == "ended":
            until = time.strftime("%H:%M", time.localtime(s["expiresAt"])) if s["expiresAt"] else "?"
            text = f"Druck beendet – der Link gilt noch bis {until}."
        elif s["state"] == "revoked":
            text = "Beendet."
        else:
            text = "Abgelaufen."
        return {"id": s["id"], "printerId": s["printerId"], "printerName": s["printerName"], "title": s["title"],
                "fileName": s["fileName"], "state": s["state"], "createdAt": s["createdAt"], "endedAt": s["endedAt"],
                "expiresAt": s["expiresAt"], "revokedAt": s["revokedAt"], "viewers": n, "url": url, "text": text}

    def list_json(self) -> list[dict]:
        return [self.share_json(s) for s in self.store.shares]

    def emit(self, s: dict) -> None:
        self.broadcast("share", self.share_json(s))

    # --- changes -------------------------------------------------------------------------------------------------------
    def changed(self, s: dict, what: str) -> None:
        """ShareStore callback: log, SSE, wanted funnel state."""
        source = s["printerName"]
        if what == "created":
            self.eventlog.add("info", f"Livestream geteilt: {s['title']}", source, s["printerId"])
        elif what == "revoked":
            self.eventlog.add("info", f"Livestream beendet: {s['title']}", source, s["printerId"])
        elif what == "expired":
            self.eventlog.add("info", f"Livestream abgelaufen: {s['title']}", source, s["printerId"])
        self.emit(s)
        self.funnel.want(self.store.any_valid())

    def create(self, rt, title) -> tuple[dict, bool]:
        s, created = self.store.create(rt.conn.id, rt.conn.name, rt.status, title)
        if self.preview is not None:
            self.preview.request(rt.conn.id)
        return self.share_json(s), created

    def rename(self, sid: str, title) -> dict:
        return self.share_json(self.store.rename(sid, title))

    def revoke(self, sid: str) -> dict:
        return self.share_json(self.store.revoke(sid))

    def observe(self, rt, event: str) -> None:
        pid = rt.conn.id
        if event == "removed":
            self.store.remove_printer(pid)
            return
        if event != "status" or rt.status is None or not self.store.valid_for(pid):
            return
        from .viewer import live_values
        self.store.observe(pid, rt.status, lambda s: live_values(rt.status, s["title"]))

    def funnel_changed(self, state: dict) -> None:
        self.broadcast("funnel", state)
        for s in self.store.shares:
            if s["state"] in VALID:
                self.emit(s)

    async def loop(self) -> None:
        """Time-based ends, viewer counts (SSE + journal), funnel state read back."""
        next_funnel = next_tick = 0.0
        while True:
            await asyncio.sleep(1.0)
            now = time.monotonic()
            if now >= next_funnel:
                self.funnel.refresh()
                next_funnel = now + self.funnel.interval()
            if now < next_tick:
                continue
            next_tick = now + TICK
            self.store.tick()
            for s in self.store.shares:
                if s["state"] not in VALID:
                    continue
                n = self.viewers(s["id"])
                if self._counts.get(s["id"]) != n:
                    self._counts[s["id"]] = n
                    log.info("Freigabe %s: %d Zuschauer", s["id"], n)
                    self.emit(s)


SHARES = web.AppKey("shares", Shares)


def setup(app: web.Application) -> None:
    from . import routes
    routes.setup(app)


async def service(app: web.Application):
    from ..app import CONFIG, EVENTS
    from ..eventlog import EVENTLOG
    from ..hub import HUB
    from ..preview import PREVIEW
    from .viewer import LIMITS, LiveSource, create_viewer
    cfg = app[CONFIG]
    hub = app[HUB]
    preview = app.get(PREVIEW)
    holder: list[Shares] = []
    store = ShareStore(cfg.state_dir, on_change=lambda s, what: holder[0].changed(s, what) if holder else None)
    funnel = Funnel(cfg.funnel_wanted, cfg.funnel_state, on_change=lambda st: holder[0].funnel_changed(st) if holder else None)
    shares = Shares(store, funnel, cfg.viewer_origin, hub, app[EVENTLOG], app[EVENTS].broadcast, preview)
    holder.append(shares)
    await asyncio.to_thread(store.load)
    funnel.want(store.any_valid(), force=True)  # also "off" at every start (API.md 17.4)
    app[SHARES] = shares

    viewer = create_viewer(LiveSource(store, hub, preview), cfg.live_dir, cfg.viewer_hosts)
    limits = viewer[LIMITS]
    shares.viewers = limits.viewers
    if preview is not None:
        preview.wanted = lambda pid: bool(store.active_for(pid))
    base_watchers = hub.watchers
    hub.watchers = lambda: base_watchers() + limits.viewers()  # viewers keep the fast polling cadence
    hub.observers.append(shares.observe)
    runner = web.AppRunner(viewer, access_log=None, handle_signals=False)
    await runner.setup()
    site = web.TCPSite(runner, cfg.viewer_host, cfg.viewer_port, reuse_address=True)
    await site.start()
    log.info("Zuschauer-Listener auf %s:%d", cfg.viewer_host, cfg.viewer_port)
    task = asyncio.create_task(shares.loop())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    if shares.observe in hub.observers:
        hub.observers.remove(shares.observe)
    hub.watchers = base_watchers
    await runner.cleanup()


def session(app: web.Application) -> dict:
    from ..app import CONFIG
    from .limits import MAX_VIEWERS
    from .store import END_GRACE, MAX_LIFETIME
    return {"maxViewers": MAX_VIEWERS, "endGraceSeconds": int(END_GRACE), "maxLifetimeSeconds": int(MAX_LIFETIME),
            "publicOrigin": app[CONFIG].viewer_origin.rstrip("/")}


def snapshot(app: web.Application) -> dict:
    sh = app[SHARES]
    return {"shares": sh.list_json(), "funnel": sh.funnel.state}
