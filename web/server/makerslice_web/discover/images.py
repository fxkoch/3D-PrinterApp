"""Image proxy GET /api/img (API.md 14.4): only the fixed image hosts, small variants (MakerWorld OSS resize, Printables
thumbs), magic-byte check, ≤ 1.5 MB, disk LRU in CacheDirectory/img (40 MB, 4000 files; index in memory), at most
four fetches at a time, equal fetches merged. The hub's CSP stays `img-src 'self'`."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from ..outbound import IMAGE_HOSTS, IMAGE_LIMIT, Outbound, OutboundError

log = logging.getLogger("makerslice.images")

WIDTHS = (200, 400, 800)
MAX_BYTES = 40 * 1024 * 1024
MAX_FILES = 4000
TOUCH_EVERY = 3600.0
PICTURE_EXT = ("png", "jpg", "jpeg", "webp", "gif")


def sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def rewrite(src: str, w: int, test_base: str | None = None) -> str | None:
    """The small variant of a portal picture, or None for URLs the proxy does not serve."""
    if not isinstance(src, str) or len(src) > 2048:
        return None
    if test_base and src.startswith(test_base.rstrip("/") + "/"):
        return src.split("?", 1)[0] + f"?x-oss-process=image/resize,w_{w}"
    p = urlsplit(src)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or host not in IMAGE_HOSTS or p.username or p.password or p.port not in (None, 443):
        return None
    if host.endswith("bblmw.com"):
        return urlunsplit(("https", host, p.path, f"x-oss-process=image/resize,w_{w}", ""))
    # media.printables.com: …/<folder>/<name>.<ext> → …/<folder>/thumbs/inside/<size>/<ext>/<name>.webp
    path = p.path
    if "/thumbs/" not in path and "/" in path:
        folder, _, file = path.rpartition("/")
        name, dot, ext = file.rpartition(".")
        if dot and ext.lower() in PICTURE_EXT and name:
            size = "1280x960" if w >= 800 else "640x480"
            path = f"{folder}/thumbs/inside/{size}/{ext.lower()}/{name}.webp"
    return urlunsplit(("https", host, path, "", ""))


class ImageCache:
    def __init__(self, cache_dir: Path, ob: Outbound, *, max_bytes: int = MAX_BYTES, max_files: int = MAX_FILES) -> None:
        self.dir = cache_dir / "img"
        self.ob = ob
        self.max_bytes, self.max_files = max_bytes, max_files
        self.index: dict[str, list] = {}  # key -> [size, mtime]
        self.total = 0
        self.sem = asyncio.Semaphore(4)
        self.inflight: dict[str, asyncio.Future] = {}

    def load(self) -> None:
        """Index from the folder (at start, in a thread)."""
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for sub in self.dir.iterdir():
            if not sub.is_dir():
                sub.unlink(missing_ok=True)
                continue
            for f in sub.iterdir():
                if f.name.endswith(".tmp"):
                    f.unlink(missing_ok=True)
                    continue
                with contextlib.suppress(OSError):
                    st = f.stat()
                    self.index[f.name] = [st.st_size, st.st_mtime]
                    self.total += st.st_size
        self._evict()

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / key

    def _evict(self) -> None:
        if self.total <= self.max_bytes and len(self.index) <= self.max_files:
            return
        for key, (size, _) in sorted(self.index.items(), key=lambda kv: kv[1][1]):
            if self.total <= self.max_bytes * 0.9 and len(self.index) <= self.max_files * 0.9:
                break
            self._path(key).unlink(missing_ok=True)
            self.total -= size
            del self.index[key]

    def _store(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        tmp = path.with_name(key + ".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        old = self.index.get(key)
        if old:
            self.total -= old[0]
        self.index[key] = [len(data), time.time()]
        self.total += len(data)
        self._evict()

    def _read(self, key: str) -> bytes | None:
        entry = self.index.get(key)
        if entry is None:
            return None
        path = self._path(key)
        try:
            data = path.read_bytes()
        except OSError:
            self.total -= entry[0]
            self.index.pop(key, None)
            return None
        if time.time() - entry[1] > TOUCH_EVERY:
            with contextlib.suppress(OSError):
                os.utime(path)
            entry[1] = time.time()
        return data

    async def get(self, src: str, w: int) -> tuple[bytes, str, str] | None:
        """(bytes, content type, ETag) or None (not allowed, host error, not a picture)."""
        if w not in WIDTHS:
            w = 400
        url = rewrite(src, w, self.ob.test.get("images"))
        if url is None:
            return None
        key = hashlib.sha256(url.encode()).hexdigest()
        data = await asyncio.to_thread(self._read, key)
        if data is None:
            fut = self.inflight.get(key)
            if fut is None:
                fut = asyncio.get_running_loop().create_future()
                self.inflight[key] = fut
                try:
                    data = await self._fetch(url, key)
                    fut.set_result(data)
                except BaseException as e:
                    fut.set_result(None)
                    if isinstance(e, asyncio.CancelledError):
                        raise
                    data = None
                finally:
                    self.inflight.pop(key, None)
            else:
                data = await asyncio.shield(fut)
        if data is None:
            return None
        ctype = sniff(data)
        return (data, ctype, f'"{key[:24]}"') if ctype else None

    async def _fetch(self, url: str, key: str) -> bytes | None:
        async with self.sem:
            try:
                reply = await self.ob.request("GET", url, kind="image", limit=IMAGE_LIMIT, timeout=20,
                                              headers={"Accept": "image/webp,image/*"})
            except OutboundError as e:
                log.info("Bild nicht geladen (%s): %s", urlsplit(url).hostname, e)
                return None
        if reply.status != 200 or sniff(reply.body) is None:
            return None
        await asyncio.to_thread(self._store, key, reply.body)
        return reply.body
