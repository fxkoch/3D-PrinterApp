"""The public, read-only viewer listener on 127.0.0.1:8096 (API.md 17.3) – its own aiohttp Application with its own
middleware and one catch-all handler; Tailscale Funnel (8443) forwards to it only while a share is active.

It sees nothing of the hub but a narrow LiveSource (share of a token, a status snapshot, the camera feed of that one
printer, the preview file of that one print). Only /live/<token>/ and its fixed files exist; every other request – an
unknown, revoked or expired token, another path or method, a wrong Host, an internal error – gets a bare 404 with an
empty body, so nobody learns whether a link ever existed. Rate limits answer 429 (empty) the same way for valid and
invalid paths. No printer names, addresses, file names (except the chosen title) or other jobs ever leave here."""
from __future__ import annotations

import gzip
import html
import json
import logging
import re
import time
from pathlib import Path

from aiohttp import web

from .. import constants
from ..preview.routes import send_bin
from .limits import Limits, client_ip, short_ip

log = logging.getLogger("makerslice.viewer")

PATH_RE = re.compile(r"/live/([A-Za-z0-9_-]{32})/(|live\.js|live\.css|preview3d\.js|three\.module\.min\.js|"
                     r"status\.json|bild\.jpg|preview\.bin)")
FILES = {"live.js": ("live.js", "text/javascript; charset=utf-8"),
         "live.css": ("live.css", "text/css; charset=utf-8"),
         "preview3d.js": ("preview3d.js", "text/javascript; charset=utf-8"),
         "three.module.min.js": ("vendor/three.module.min.js", "text/javascript; charset=utf-8")}
WATCHED = ("status.json", "bild.jpg", "preview.bin")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HEADERS = {
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Server": "live",
}
LIVE = web.AppKey("live_source", object)
LIMITS = web.AppKey("live_limits", Limits)
HOSTS = web.AppKey("live_hosts", frozenset)
DIR = web.AppKey("live_dir", Path)


def empty(status: int = 404) -> web.Response:
    return web.Response(status=status, body=b"")


def heater(h) -> list | None:
    if h is None or h.temperature is None:
        return None
    return [round(h.temperature, 1), round(h.target or 0.0, 1)]


def live_values(status, title: str) -> dict:
    """The parts of LiveStatus that come from the printer (no names, addresses, models or file names)."""
    s = status
    tool = s.tools[s.activeTool] if s.tools and s.activeTool is not None and 0 <= s.activeTool < len(s.tools) else \
        (s.tools[0] if s.tools else None)
    remaining = s.remaining_seconds
    return {"title": title, "state": s.state, "stateText": constants.JOB_STATES.get(s.state, s.state),
            "progress": round(max(0.0, min(1.0, s.progress)), 4), "elapsed": round(s.printDuration or 0),
            "remaining": None if remaining is None else round(max(0.0, remaining)),
            "layer": s.currentLayer, "layers": s.totalLayers, "z": None if s.z is None else round(s.z, 2),
            "x": None if getattr(s, "x", None) is None else round(s.x, 1),
            "y": None if getattr(s, "y", None) is None else round(s.y, 1),
            "nozzle": heater(tool), "bed": heater(s.bed)}


def filament_colors(status) -> tuple[str | None, list]:
    if status is None:
        return None, [None, None, None, None]
    colors = [f.color if f.present and isinstance(f.color, str) and re.match(r"^#[0-9A-Fa-f]{6}$", f.color) else None
              for f in status.filaments[:4]]
    colors += [None] * (4 - len(colors))
    active = status.activeTool
    if status.filamentBox is not None and status.filamentBox.activeSlot is not None:
        active = status.filamentBox.activeSlot
    color = colors[active] if active is not None and 0 <= active < 4 else None
    return color, colors


class Files:
    """The four fixed files of web/live, read once (and again after a change), with a gzip copy in memory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.cache: dict[str, tuple[float, bytes, bytes]] = {}

    def get(self, rel: str) -> tuple[bytes, bytes] | None:
        path = self.root / rel
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        hit = self.cache.get(rel)
        if hit is None or hit[0] != mtime:
            data = path.read_bytes()
            hit = (mtime, data, gzip.compress(data, 6, mtime=0))
            self.cache[rel] = hit
        return hit[1], hit[2]


def _send_bytes(request: web.Request, data: bytes, gz: bytes | None, ctype: str) -> web.Response:
    use_gz = gz is not None and "gzip" in request.headers.get("Accept-Encoding", "").lower()
    resp = web.Response(body=gz if use_gz else data, headers={"Content-Type": ctype, "Vary": "Accept-Encoding"})
    if use_gz:
        resp.headers["Content-Encoding"] = "gzip"
    return resp


@web.middleware
async def guard(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException as e:
        return empty(429 if e.status == 429 else 404)
    except Exception:  # noqa: BLE001 – never an error page
        log.exception("Zuschauer-Anfrage fehlgeschlagen")
        return empty(404)


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    for k, v in HEADERS.items():
        response.headers[k] = v


async def handle(request: web.Request) -> web.StreamResponse:
    app = request.app
    limits: Limits = app[LIMITS]
    ip = client_ip(request.headers, request.remote)
    raw = request.raw_path.split("?", 1)[0]
    m = PATH_RE.fullmatch(raw)
    # a valid share link is not stopped by 404 noise from many addresses (only by its own IP's budget)
    known = m is not None and app[LIVE].share(m.group(1)) is not None
    if not limits.allow_request(ip, known=known):
        log.info("Zuschauer %s: Anfragegrenze", short_ip(ip))
        return empty(429)
    if request.method not in ("GET", "HEAD") or request.host not in app[HOSTS]:
        return empty(404)
    if m is None:
        return empty(404)
    token, name = m.group(1), m.group(2)
    if name in WATCHED and not limits.viewer_slot(ip):
        return empty(429)
    if name == "bild.jpg" and not limits.allow_picture(ip):
        return empty(429)
    if name == "preview.bin" and not limits.allow_preview(ip):
        return empty(429)
    source = app[LIVE]
    share = source.share(token)
    if share is None:
        return empty(404)
    if name in ("status.json", "bild.jpg"):
        limits.seen(ip, share["id"])
    if name == "":
        page = app[FILES_KEY].get("index.html")
        if page is None:
            return empty(404)
        text = page[0].decode("utf-8").replace("__TITLE__", html.escape(share["title"], quote=True))
        data = text.encode("utf-8")
        return _send_bytes(request, data, gzip.compress(data, 6, mtime=0), "text/html; charset=utf-8")
    if name in FILES:
        rel, ctype = FILES[name]
        got = app[FILES_KEY].get(rel)
        if got is None:
            return empty(404)
        return _send_bytes(request, got[0], got[1], ctype)
    if name == "status.json":
        body = json.dumps(source.status(share, limits.viewers(share["id"])), ensure_ascii=False).encode()
        return web.Response(body=body, headers={"Content-Type": "application/json; charset=utf-8"})
    if name == "bild.jpg":
        jpeg = source.picture(share)
        if jpeg is None:
            return empty(204)
        return web.Response(body=jpeg, headers={"Content-Type": "image/jpeg"})
    got = source.preview_file(share)  # preview.bin
    if got is None:
        return empty(204)
    path, key = got
    return await send_bin(request, path, key)


FILES_KEY = web.AppKey("live_files", Files)


def create_viewer(source, live_dir: Path, hosts: frozenset[str]) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=4096)
    app[LIVE] = source
    app[LIMITS] = Limits()
    app[HOSTS] = hosts
    app[FILES_KEY] = Files(live_dir)
    app.on_response_prepare.append(_headers)
    app.router.add_route("*", "/{tail:.*}", handle)
    return app


class LiveSource:
    """The narrow, read-only view of the hub the viewer gets: nothing but one share's print."""

    def __init__(self, store, hub, preview) -> None:
        self._store = store
        self._hub = hub
        self._preview = preview

    def share(self, token: str) -> dict | None:
        return self._store.by_token(token)

    def _runtime(self, share: dict):
        return self._hub.runtimes.get(share["printerId"])

    def preview_key(self, share: dict) -> str | None:
        if share["state"] == "active" and self._preview is not None:
            key = self._preview.ready_key(share["printerId"], share["fileName"])
            if key is None:
                self._preview.request(share["printerId"])
            elif share.get("previewKey") != key:
                share["previewKey"] = key
            return key
        key = share.get("previewKey")
        if key and self._preview is not None and self._preview.cache.lookup(key) is not None:
            return key
        return None

    def status(self, share: dict, viewers: int) -> dict:
        rt = self._runtime(share)
        ended = share["state"] != "active"
        st = rt.status if rt is not None else None
        if ended or st is None:
            values = dict(share.get("final") or {"title": share["title"], "state": "unknown", "stateText": "Unbekannt",
                                                  "progress": 0.0, "elapsed": None, "remaining": None, "layer": None,
                                                  "layers": None, "z": None, "nozzle": None, "bed": None})
            values["title"] = share["title"]
        else:
            values = live_values(st, share["title"])
        camera = rt is not None and rt.driver.capabilities(rt.status)["camera"] == "snapshot"
        age = None
        if camera and rt.camera.frame is not None and rt.camera.frame_time:
            age = round(max(0.0, time.time() - rt.camera.frame_time), 1)
        color, colors = filament_colors(st)
        key = self.preview_key(share)
        values.update({"pictureAge": age, "camera": camera,
                       "preview": {"ready": key is not None, "key": key, "color": color, "colors": colors},
                       "ended": ended, "until": share["expiresAt"] if ended else None, "viewers": viewers})
        return values

    def picture(self, share: dict) -> bytes | None:
        feed = self._hub.watch_camera(share["printerId"])
        if feed is None:
            return None
        kind, jpeg = feed.picture()
        return jpeg if kind == "frame" else None

    def preview_file(self, share: dict) -> tuple[Path, str] | None:
        key = self.preview_key(share)
        if key is None:
            return None
        return self._preview.cache.bin_path(key), key
