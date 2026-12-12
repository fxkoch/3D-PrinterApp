"""The preview of the running print (API.md 19.1/19.5): only on request (panel visible, or an active share), at most
once per file, one download and one parse at a time. The G-code comes read-only from the printer, is streamed to
CacheDirectory/preview/tmp/, parsed in a child process with low memory and deleted afterwards."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable

from .. import childproc
from ..drivers.base import NO_PREVIEW, GcodeTooLarge, GcodeUnavailable
from ..errors import PrinterError, UnsupportedError
from ..hub import PrinterHub, Runtime
from .cache import PreviewCache, make_key

log = logging.getLogger("makerslice.preview")

GCODE_LIMIT = 512 * 1024 * 1024
RETRY_AFTER = 300.0
PROGRESS_STEP = 0.05
NONE_TEXT = "Kein Druck aktiv."
LOADING_TEXT = "G-Code wird geladen …"
PARSING_TEXT = "Vorschau wird berechnet …"


def percent(p: float) -> str:
    return f"{round(p * 100)} %"


class PreviewManager:
    def __init__(self, hub: PrinterHub, cache: PreviewCache, broadcast: Callable[[str, dict], None]) -> None:
        self.hub = hub
        self.cache = cache
        self.broadcast = broadcast
        self.states: dict[str, dict] = {}
        self.idents: dict[str, tuple] = {}      # printer → (path, taskId) of the state
        self.tasks: dict[str, asyncio.Task] = {}
        self.failures: dict[tuple, float] = {}  # (printer, path, taskId) → time of the failure
        self.lock = asyncio.Lock()
        self.wanted: Callable[[str], bool] = lambda pid: False  # set by the share part: active share wants a preview

    # --- state -------------------------------------------------------------------------------------------------------
    @staticmethod
    def _ident(rt: Runtime) -> tuple | None:
        s = rt.status
        if s is None or not s.is_active or not s.fileName:
            return None
        return (s.fileName, s.taskId)

    def _state(self, pid: str, state: str, text: str | None = None, *, file: str | None = None, key: str | None = None,
               info: dict | None = None) -> dict:
        info = info or {}
        st = {"printerId": pid, "state": state, "text": text, "file": file, "key": key,
              "layers": info.get("layers"), "segments": info.get("segments"), "bytes": info.get("bytes"),
              "flags": info.get("flags"), "url": f"/api/printers/{pid}/preview.bin?key={key}" if key else None}
        if self.states.get(pid) != st:
            self.states[pid] = st
            self.broadcast("preview", st)
        return st

    def state_json(self, pid: str) -> dict:
        return self.states.get(pid) or self._state(pid, "none", NONE_TEXT)

    def ready_key(self, pid: str, file_name: str | None = None) -> str | None:
        """The finished key of the printer's current print (optionally only when it is `file_name`)."""
        st = self.states.get(pid)
        ident = self.idents.get(pid)
        if not st or st["state"] != "ready" or not st["key"] or ident is None:
            return None
        if file_name is not None and ident[0] != file_name:
            return None
        return st["key"]

    # --- observer (hub.observers) -----------------------------------------------------------------------------------
    def observe(self, rt: Runtime, event: str) -> None:
        pid = rt.conn.id
        if event == "removed":
            self._cancel(pid)
            self.states.pop(pid, None)
            self.idents.pop(pid, None)
            return
        if event != "status":
            return
        ident = self._ident(rt)
        if ident is None:
            if pid in self.idents or (self.states.get(pid) or {}).get("state") not in (None, "none"):
                self._cancel(pid)
                self.idents.pop(pid, None)
                self._state(pid, "none", NONE_TEXT)
            return
        if self.idents.get(pid) != ident:
            # A different print: the old preview no longer applies; build again if somebody still looks.
            had = pid in self.idents
            self._cancel(pid)
            self.idents.pop(pid, None)
            if had or self.wanted(pid):
                self.request(pid)

    def _cancel(self, pid: str) -> None:
        task = self.tasks.pop(pid, None)
        if task is not None and not task.done():
            task.cancel()

    # --- requests ----------------------------------------------------------------------------------------------------
    def request(self, pid: str) -> dict:
        """The current PreviewState; starts the fetch and parse when needed (GET …/preview, active share)."""
        rt = self.hub.runtimes.get(pid)
        if rt is None:
            return self._state(pid, "none", NONE_TEXT)
        ident = self._ident(rt)
        if ident is None:
            self.idents.pop(pid, None)
            return self._state(pid, "none", NONE_TEXT)
        file = ident[0].replace("\\", "/").rsplit("/", 1)[-1]
        running = pid in self.tasks and not self.tasks[pid].done()
        if self.idents.get(pid) == ident and (running or self.states.get(pid, {}).get("state") in ("ready", "unavailable")):
            return self.states[pid]
        failed_at = self.failures.get((pid, *ident))
        if self.idents.get(pid) == ident and failed_at and time.time() - failed_at < RETRY_AFTER:
            return self.states[pid]
        self._cancel(pid)
        self.idents[pid] = ident
        st = self._state(pid, "loading", LOADING_TEXT, file=file)
        self.tasks[pid] = asyncio.create_task(self._build(rt, ident, file))
        return st

    async def _build(self, rt: Runtime, ident: tuple, file: str) -> None:
        pid = rt.conn.id
        path, task_id = ident
        gcode = out = params = None
        try:
            async with self.lock:
                driver = rt.driver
                found = await driver.stat_gcode(path)
                if found is None:
                    raise GcodeUnavailable("Die Druckdatei ist auf dem Drucker nicht lesbar.")
                size, mtime = found
                if size > GCODE_LIMIT:
                    raise GcodeTooLarge()
                key = make_key(pid, path, size, mtime if mtime is not None else task_id)
                info = await asyncio.to_thread(self.cache.lookup, key)
                if info is None:
                    gcode = self.cache.tmp / f"{key}.gcode"
                    shown = [-1.0]

                    def progress(done: int, total: int) -> None:
                        p = done / total if total else 0.0
                        if p - shown[0] >= PROGRESS_STEP:
                            shown[0] = p
                            self._state(pid, "loading", f"{LOADING_TEXT} {percent(min(1.0, p))}", file=file)
                    gcode = await driver.download_gcode(path, gcode, GCODE_LIMIT, progress)
                    self._state(pid, "loading", PARSING_TEXT, file=file)
                    out = self.cache.tmp / f"{key}.bin.part"
                    params = self.cache.tmp / f"{key}.json"
                    params.write_text(json.dumps({"input": str(gcode), "output": str(out), "model": rt.conn.model}))
                    started = time.monotonic()
                    summary = await childproc.run("preview", "preview.parser", [str(params)], timeout=600)
                    gcode.unlink(missing_ok=True)
                    info = await asyncio.to_thread(self.cache.store, key, out)
                    if info is None:
                        raise childproc.ChildError("Ergebnis unlesbar")
                    log.info("Vorschau %s: %s in %.1f s", rt.conn.name, summary.strip()[:200], time.monotonic() - started)
                    keep = {st["key"] for st in self.states.values() if st.get("key")} | {key}
                    await asyncio.to_thread(self.cache.evict, keep)
            self.failures.pop((pid, *ident), None)
            self._state(pid, "ready", None, file=file, key=key, info=info)
        except asyncio.CancelledError:
            raise
        except UnsupportedError:
            self._state(pid, "unavailable", NO_PREVIEW, file=file)
        except GcodeUnavailable as e:
            self._state(pid, "unavailable", str(e), file=file)
        except (PrinterError, childproc.ChildError, OSError) as e:
            self.failures[(pid, *ident)] = time.time()
            reason = str(e) or type(e).__name__
            log.warning("Vorschau %s fehlgeschlagen: %s", rt.conn.name, reason[:300])
            self._state(pid, "failed", f"Vorschau fehlgeschlagen: {reason}", file=file)
        except Exception:  # noqa: BLE001
            self.failures[(pid, *ident)] = time.time()
            log.exception("Vorschau %s fehlgeschlagen", rt.conn.name)
            self._state(pid, "failed", "Vorschau fehlgeschlagen: interner Fehler", file=file)
        finally:
            for p in (gcode, out, params):
                if p is not None:
                    with contextlib.suppress(OSError):
                        p.unlink(missing_ok=True)
            if self.tasks.get(pid) is asyncio.current_task():
                self.tasks.pop(pid, None)

    # --- G-code in the library: the plate as it will come out, before printing (slice result, library item) --------
    def library_request(self, item: dict, path, model: str | None) -> dict:
        """State of the preview of a library G-code; starts building it once (same parser, cache and lock)."""
        from pathlib import Path as _P
        iid = item["id"]
        st = _P(path).stat()
        key = make_key("lib", iid, st.st_size, int(st.st_mtime))
        lib = self.__dict__.setdefault("lib_states", {})
        ready = {"state": "ready", "key": key, "url": f"/api/library/{iid}/preview.bin?key={key}"}
        if self.cache.lookup(key) is not None:
            lib[iid] = ready
            return ready
        cur = lib.get(iid)
        if cur and cur.get("key") == key and cur["state"] in ("loading", "failed"):
            return cur
        lib[iid] = {"state": "loading", "key": key, "text": PARSING_TEXT}
        task = asyncio.create_task(self._build_library(iid, _P(path), key, model))
        self.tasks[f"lib:{iid}"] = task
        task.add_done_callback(lambda t: self.tasks.pop(f"lib:{iid}", None))
        return lib[iid]

    def library_key(self, iid: str) -> str | None:
        st = self.__dict__.get("lib_states", {}).get(iid)
        return st["key"] if st and st["state"] == "ready" else None

    async def _build_library(self, iid: str, path, key: str, model: str | None) -> None:
        lib = self.__dict__.setdefault("lib_states", {})
        out = self.cache.tmp / f"{key}.bin.part"
        params = self.cache.tmp / f"{key}.json"
        try:
            async with self.lock:
                params.write_text(json.dumps({"input": str(path), "output": str(out), "model": model or "snapmakerU1"}))
                started = time.monotonic()
                summary = await childproc.run("preview", "preview.parser", [str(params)], timeout=600)
                info = await asyncio.to_thread(self.cache.store, key, out)
                if info is None:
                    raise childproc.ChildError("Ergebnis unlesbar")
                log.info("Vorschau Bibliothek %s: %s in %.1f s", iid, summary.strip()[:160], time.monotonic() - started)
                keep = {st["key"] for st in self.states.values() if st.get("key")} | \
                       {st["key"] for st in lib.values() if st.get("state") == "ready"} | {key}
                await asyncio.to_thread(self.cache.evict, keep)
            lib[iid] = {"state": "ready", "key": key, "url": f"/api/library/{iid}/preview.bin?key={key}"}
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("Vorschau Bibliothek %s fehlgeschlagen: %s", iid, str(e)[:300])
            lib[iid] = {"state": "failed", "key": key, "text": f"Vorschau fehlgeschlagen: {e}"[:300]}
        finally:
            for q in (out, params):
                with contextlib.suppress(OSError):
                    q.unlink(missing_ok=True)

    async def close(self) -> None:
        tasks = [t for t in self.tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(BaseException):
                await t
