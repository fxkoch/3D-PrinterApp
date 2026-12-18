"""Static files of the website: gzip from memory and an address browsers may keep for good (API.md 1, "Caching").

Measured on netzpi on 2026-12-18: opening the page fetched 49 files uncompressed (557 KB; 192 KB as gzip) and asked
the hub about every one of them again on each visit. Now

- text files travel as gzip, compressed once per file and kept in memory (renewed when the file changes);
- `/static/v/<version>/…` serves the same files under an address that changes whenever one of them changes. The browser
  may keep such a file for a year without asking again. index.html points its styles and its script there; the modules,
  the worker and the data files follow, because they are addressed relative to the script that loads them;
- `/static/…` stays as it was (the browser asks again every time) for fixed addresses and for old tabs.

Files are served only from web/static after resolving the real path, plus the two files of web/live the page shares
with the viewer (API.md 19.6).
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import os
import time
from pathlib import Path

from aiohttp import web

from .errors import not_found

TEXT_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html",
              ".json": "application/json", ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json",
              ".txt": "text/plain", ".map": "application/json"}
# The viewer's 3D renderer, also used by the page: address below /static → file below web/live.
LIVE_FILES = {"live/preview3d.js": "preview3d.js", "live/three.module.min.js": "vendor/three.module.min.js"}
KEEP = "private, max-age=31536000, immutable"   # only for an address that carries the current version
VERSION_TTL = 1.0             # s between two looks at the files: a changed file shows within a second
MAX_CACHED = 4 * 1024 * 1024  # bytes; a bigger text file goes out uncompressed straight from the disk


def accepts_gzip(request: web.Request) -> bool:
    return "gzip" in request.headers.get("Accept-Encoding", "").lower()


def etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    return header.strip() == "*" or any(t.strip().removeprefix("W/") == etag for t in header.split(","))


def _stats(root: Path, names: list[str] | None = None):
    """(address, size, mtime) of every file below root, in a fixed order; with names only those files."""
    if names is not None:
        for rel in names:
            try:
                st = (root / rel).stat()
            except OSError:
                continue
            yield rel, st.st_size, st.st_mtime_ns
        return
    stack = [""]
    while stack:
        base = stack.pop()
        try:
            entries = sorted(os.scandir(root / base), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            if e.name.startswith("."):
                continue
            rel = f"{base}{e.name}"
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(rel + "/")
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    yield rel, st.st_size, st.st_mtime_ns
            except OSError:
                continue


class Assets:
    def __init__(self, static_dir: Path, live_dir: Path) -> None:
        self.static = static_dir.resolve()
        self.live = live_dir.resolve()
        self._gz: dict[Path, tuple[int, int, bytes]] = {}       # file → (mtime, size, gzip body)
        self._version: tuple[float, str] | None = None
        self._index: tuple[tuple, bytes, bytes, str] | None = None

    # --- version ---------------------------------------------------------------------------------------------------
    def version(self) -> str:
        """12 hex digits that change whenever a file of the page changes, appears or goes."""
        now = time.monotonic()
        if self._version is None or not 0 <= now - self._version[0] < VERSION_TTL:
            h = hashlib.sha256()
            for root, names in ((self.static, None), (self.live, sorted(LIVE_FILES.values()))):
                for rel, size, mtime in _stats(root, names):
                    h.update(f"{rel}\0{size}\0{mtime}\n".encode())
                h.update(b"--\n")
            self._version = (now, h.hexdigest()[:12])
        return self._version[1]

    # --- address → file --------------------------------------------------------------------------------------------
    def locate(self, rel: str) -> Path | None:
        """The file behind an address below /static, None for everything that is not a plain file in there."""
        if not rel or "\x00" in rel or "\\" in rel or any(not p or p.startswith(".") for p in rel.split("/")):
            return None
        root, name = (self.live, LIVE_FILES[rel]) if rel in LIVE_FILES else (self.static, rel)
        try:
            real = (root / name).resolve()
            if root not in real.parents or not real.is_file():
                return None
        except (OSError, ValueError, RuntimeError):
            return None
        return real

    # --- answers ---------------------------------------------------------------------------------------------------
    async def _gzipped(self, target: Path) -> tuple[int, int, bytes] | None:
        try:
            st = target.stat()
        except OSError:
            return None
        hit = self._gz.get(target)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit
        if st.st_size > MAX_CACHED:
            return None
        try:
            body = await asyncio.to_thread(lambda: gzip.compress(target.read_bytes(), 6, mtime=0))
        except OSError:
            return None
        hit = (st.st_mtime_ns, st.st_size, body)
        self._gz[target] = hit
        return hit

    async def respond(self, request: web.Request, target: Path, *, keep: bool = False,
                      content_type: str | None = None) -> web.StreamResponse:
        """The file, as gzip from memory when it is text and the browser can; keep: may be kept for good."""
        ctype = content_type or TEXT_TYPES.get(target.suffix.lower())
        if ctype in TEXT_TYPES.values() and accepts_gzip(request) and "Range" not in request.headers:
            hit = await self._gzipped(target)
            if hit is not None:
                mtime, size, body = hit
                etag = f'"{mtime:x}-{size:x}-gz"'
                headers = {"ETag": etag, "Vary": "Accept-Encoding"}
                if keep:
                    headers["Cache-Control"] = KEEP
                if etag_matches(request.headers.get("If-None-Match"), etag):
                    return web.Response(status=304, headers=headers)
                headers["Content-Encoding"] = "gzip"
                return web.Response(body=body, headers=headers, content_type=ctype, charset="utf-8")
        resp = web.FileResponse(target)
        if content_type:
            resp.content_type = content_type
        if keep:
            resp.headers["Cache-Control"] = KEEP
        return resp

    async def index(self, request: web.Request) -> web.Response:
        """index.html with its styles and its script at the versioned address. Never kept without asking."""
        path = self.static / "index.html"
        try:
            st = path.stat()
        except OSError:
            raise not_found() from None
        version = self.version()
        key = (version, st.st_mtime_ns, st.st_size)
        if self._index is None or self._index[0] != key:
            raw = await asyncio.to_thread(path.read_bytes)
            prefix = f'"/static/v/{version}/'.encode()
            page = raw.replace(b'"/static/css/', prefix + b"css/").replace(b'"/static/js/', prefix + b"js/")
            self._index = (key, page, gzip.compress(page, 6, mtime=0), hashlib.sha256(page).hexdigest()[:20])
        _, page, packed, digest = self._index
        use_gz = accepts_gzip(request)
        etag = f'"{digest}-gz"' if use_gz else f'"{digest}"'
        headers = {"ETag": etag, "Vary": "Accept-Encoding"}
        if etag_matches(request.headers.get("If-None-Match"), etag):
            return web.Response(status=304, headers=headers)
        if use_gz:
            headers["Content-Encoding"] = "gzip"
        return web.Response(body=packed if use_gz else page, headers=headers, content_type="text/html", charset="utf-8")
