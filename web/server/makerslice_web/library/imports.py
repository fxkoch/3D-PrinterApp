"""Imports from Printables and MakerWorld into the library (API.md 15.5/15.6): the server reads the model again and
takes title, author, licence, picture and file name from there, never from the browser. At most two at a time."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..bambu_account import BambuAccount
from ..discover import Discover
from ..discover import printables
from ..discover.common import PortalFailed
from ..errors import ApiError, invalid, not_found
from ..eventlog import EventLog
from ..filecheck import fmt_mb
from ..outbound import Outbound, OutboundError, TooLarge
from .store import SOURCE, Library, extension

log = logging.getLogger("makerslice.imports")

MAX_RUNNING = 2
FINISHED_KEEP = 3600.0
FINISHED_LISTED = 10
PROGRESS_INTERVAL = 0.25
JOB_RE = re.compile(r"^i[0-9a-f]{16}$")
ID_RE = re.compile(r"^[0-9]{1,12}$")
ACTIVE = ("queued", "linking", "downloading", "saving")
LOGIN_REQUIRED = ("MakerWorld gibt Modelle nur angemeldet heraus. Unter Einstellungen → MakerWorld-Konto mit dem "
                  "Bambu-Konto anmelden.")


def login_required() -> ApiError:
    return ApiError(409, "login_required", LOGIN_REQUIRED, title="Anmeldung nötig")


def mb_text(done: int, total: int | None) -> str:
    def mb(n: int) -> str:
        return f"{n / 1_000_000:.1f}".replace(".", ",")
    return f"{mb(done)} von {mb(total)} MB" if total else f"{mb(done)} MB"


@dataclass
class ImportJob:
    id: str
    source: str
    title: str
    file_name: str
    state: str = "queued"
    bytes_total: int | None = None
    bytes_done: int = 0
    text: str = "Wartet …"
    error: dict | None = None
    item_id: str | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    task: asyncio.Task | None = None
    last_emit: float = 0.0

    @property
    def progress(self) -> float:
        return round(self.bytes_done / self.bytes_total, 4) if self.bytes_total else 0.0

    def to_json(self) -> dict:
        return {"id": self.id, "source": self.source, "title": self.title, "fileName": self.file_name,
                "state": self.state, "bytesTotal": self.bytes_total, "bytesDone": self.bytes_done,
                "progress": self.progress, "text": self.text, "error": self.error, "itemId": self.item_id,
                "createdAt": round(self.created_at, 3),
                "finishedAt": None if self.finished_at is None else round(self.finished_at, 3)}


class Imports:
    def __init__(self, library: Library, discover: Discover, account: BambuAccount, ob: Outbound, eventlog: EventLog,
                 broadcast) -> None:
        self.library = library
        self.discover = discover
        self.account = account
        self.ob = ob
        self.eventlog = eventlog
        self.broadcast = broadcast
        self.jobs: dict[str, ImportJob] = {}

    # --- bookkeeping -----------------------------------------------------------------------------------------------
    def list_json(self) -> list[dict]:
        active = [j for j in self.jobs.values() if j.state in ACTIVE]
        done = sorted((j for j in self.jobs.values() if j.state not in ACTIVE), key=lambda j: j.finished_at or 0,
                      reverse=True)[:FINISHED_LISTED]
        return [j.to_json() for j in sorted(active + done, key=lambda j: j.created_at, reverse=True)]

    def get(self, jid: str) -> ImportJob:
        job = self.jobs.get(jid) if JOB_RE.match(jid or "") else None
        if job is None:
            raise not_found("Import nicht gefunden.")
        return job

    def _emit(self, job: ImportJob, force: bool = True) -> None:
        now = time.monotonic()
        if not force and now - job.last_emit < PROGRESS_INTERVAL:
            return
        job.last_emit = now
        self.broadcast("import", job.to_json())

    def _set(self, job: ImportJob, state: str, text: str) -> None:
        job.state, job.text = state, text
        self._emit(job)

    def clean(self) -> None:
        now = time.time()
        for job in list(self.jobs.values()):
            if job.state not in ACTIVE and job.finished_at and now - job.finished_at > FINISHED_KEEP:
                self.jobs.pop(job.id, None)

    async def close(self) -> None:
        for job in list(self.jobs.values()):
            if job.task and not job.task.done():
                job.task.cancel()
                with contextlib.suppress(BaseException):
                    await job.task

    # --- start -----------------------------------------------------------------------------------------------------
    async def start(self, body: dict) -> ImportJob:
        source = body.get("source")
        if source == "printables":
            plan = await self._plan_printables(body)
        elif source == "makerWorld":
            plan = await self._plan_makerworld(body)
        else:
            raise invalid("Unbekannte Quelle.", "source")
        if sum(1 for j in self.jobs.values() if j.state in ACTIVE) >= MAX_RUNNING:
            raise ApiError(409, "upload_running", "Es laufen schon zwei Importe. Bitte warten.")
        if plan["size"]:
            self.library.make_room(plan["size"])
        job = ImportJob(id="i" + secrets.token_hex(8), source=source, title=plan["name"], file_name=plan["fileName"],
                        bytes_total=plan["size"])
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job, plan))
        self._emit(job)
        return job

    async def _model(self, source: str, model_id: str) -> dict:
        try:
            return await self.discover.model(source, model_id)
        except PortalFailed as e:
            raise e.api() from None

    async def _plan_printables(self, body: dict) -> dict:
        mid, fid, ftype = body.get("modelId"), body.get("fileId"), body.get("fileType", "stl")
        if not isinstance(mid, str) or not ID_RE.match(mid):
            raise invalid("Ungültiges Modell.", "modelId")
        if not isinstance(fid, str) or not ID_RE.match(fid):
            raise invalid("Ungültige Datei.", "fileId")
        if ftype not in ("stl", "gcode"):
            raise invalid("Ungültiger Dateityp.", "fileType")
        model = await self._model("printables", mid)
        printable = [f for f in model["files"] if f["printable"]]
        file = next((f for f in printable if f["id"] == fid and f["fileType"] == ftype), None)
        if file is None or extension(file["name"]) is None:
            raise not_found("Datei nicht gefunden.")
        stem = file["name"][: len(file["name"]) - len(extension(file["name"]) or "")]
        name = model["title"] if len(printable) == 1 else f"{model['title']} – {stem}"
        return {"source": "printables", "model": model, "file": file, "name": name, "fileName": file["name"],
                "size": file.get("size"), "modelId": mid}

    async def _plan_makerworld(self, body: dict) -> dict:
        did, pid = body.get("designId"), body.get("profileId")
        if not isinstance(did, str) or not ID_RE.match(did):
            raise invalid("Ungültiges Modell.", "designId")
        if not isinstance(pid, str) or not ID_RE.match(pid):
            raise invalid("Ungültiges Druckprofil.", "profileId")
        if self.account.headers() is None:
            raise login_required()
        model = await self._model("makerWorld", did)
        profile = next((p for p in model["profiles"] if p["id"] == pid), None)
        if profile is None:
            raise not_found("Druckprofil nicht gefunden.")
        name = f"{model['title']} – {profile['title']}"
        return {"source": "makerWorld", "model": model, "profile": profile, "name": name,
                "fileName": f"{name}.3mf", "size": profile.get("size"), "designId": did}

    # --- run -------------------------------------------------------------------------------------------------------
    async def _run(self, job: ImportJob, plan: dict) -> None:
        label = "Printables" if plan["source"] == "printables" else "MakerWorld"
        tmp = self.library.incoming()
        try:
            self._set(job, "linking", "Download-Link holen …")
            if plan["source"] == "printables":
                url = await self._printables_link(plan)
            else:
                url, name = await self._makerworld_link(plan)
                if name:
                    base = Path(name.replace("\\", "/")).name
                    stem = base[: len(base) - len(extension(base) or "")] if extension(base) else base
                    job.file_name = plan["fileName"] = (stem or plan["name"]) + ".3mf"

            def progress(done: int, total: int | None) -> None:
                job.bytes_done = done
                if total:
                    job.bytes_total = total
                pct = f"{int(job.progress * 100)} % · " if job.bytes_total else ""
                job.text = f"Lade von {label} … {pct}{mb_text(done, job.bytes_total)}"
                self._emit(job, force=False)

            self._set(job, "downloading", f"Lade von {label} … 0 %")
            try:
                status, size, _ = await self.ob.download_to(url, tmp, limit=self.library.max_file_bytes,
                                                            kind="signed", progress=progress)
            except TooLarge:
                raise ApiError(413, "too_large", f"„{plan['fileName']}“ ist zu groß (höchstens "
                                                 f"{fmt_mb(self.library.max_file_bytes)}).") from None
            except OutboundError as e:
                host = urlsplit(url).hostname
                log.info("Import-Download von %s fehlgeschlagen: %s", host, e)
                raise ApiError(502, "portal_failed", f"{label} ist nicht erreichbar: {e}") from None
            if status != 200:
                log.info("Import-Download von %s: HTTP %d", urlsplit(url).hostname, status)
                raise ApiError(502, "portal_failed", f"{label} antwortet nicht wie erwartet (HTTP {status}).")
            job.bytes_done = size
            job.bytes_total = job.bytes_total or size
            self._set(job, "saving", "Wird geprüft und gespeichert …")
            model = plan["model"]
            cover = None
            if model.get("_cover"):
                with contextlib.suppress(Exception):
                    got = await self.discover.images.get(model["_cover"], 200)
                    cover = got[0] if got else None
            item = await self.library.add_file(
                tmp, name=plan["name"], file_name=plan["fileName"], source=plan["source"],
                source_id=model["id"], page_url=model.get("pageUrl"), author=model.get("author"),
                license=model.get("_license"), cover=cover)
        except asyncio.CancelledError:
            tmp.unlink(missing_ok=True)
            self._finish(job, "cancelled", "Import abgebrochen.")
            raise
        except Exception as e:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            if isinstance(e, ApiError):
                code, message = e.code, e.message
            elif isinstance(e, PortalFailed):
                code, message = "portal_failed", str(e)
            else:
                log.exception("Import fehlgeschlagen")
                code, message = "internal", "Import fehlgeschlagen – Details im Journal (journalctl -u makerslice-web)."
            self._finish(job, "failed", message, {"code": code, "message": message})
            self.eventlog.add("warning", f"Import fehlgeschlagen: {message}", SOURCE)
        else:
            job.item_id = item["id"]
            self._finish(job, "done", f"In der Bibliothek: {item['name']}")
            self.eventlog.add("info", f"Importiert: {item['name']}", SOURCE)

    def _finish(self, job: ImportJob, state: str, text: str, error: dict | None = None) -> None:
        job.state, job.text, job.error = state, text, error
        job.finished_at = time.time()
        self._emit(job)

    async def _printables_link(self, plan: dict) -> str:
        file = plan["file"]
        link = await printables.download_link(self.ob, file["id"], plan["modelId"], file["fileType"])
        real = link.startswith("https://") and urlsplit(link).hostname == "files.printables.com"
        fake = "printablesFiles" in self.ob.test and link.startswith(self.ob.base("printablesFiles") + "/")
        if not (real or fake):
            raise ApiError(502, "portal_failed", "Printables hat einen unerwarteten Download-Link geliefert.")
        return link

    async def _makerworld_link(self, plan: dict) -> tuple[str, str | None]:
        headers = self.account.headers()
        if headers is None:
            raise login_required()
        url = f"{self.ob.base('makerworld')}/api/v1/design-service/instance/{plan['profile']['id']}/f3mf?type=download"
        try:
            reply = await self.ob.request("GET", url, headers={**headers, "Accept": "application/json"})
        except OutboundError as e:
            raise ApiError(502, "portal_failed", f"MakerWorld ist nicht erreichbar: {e}") from None
        text = reply.body[:2000].decode("utf-8", "replace").lower()
        if reply.status == 401 or (reply.status == 403 and "log in" in text):
            log.info("MakerWorld-Download: HTTP %d – Anmeldung abgelaufen", reply.status)
            self.account.mark_expired()
            raise login_required()
        if reply.status != 200:
            log.info("MakerWorld-Download: HTTP %d", reply.status)
            raise ApiError(502, "portal_failed", f"MakerWorld antwortet nicht wie erwartet (HTTP {reply.status}).")
        o = reply.json()
        payload = o.get("data") if isinstance(o, dict) and isinstance(o.get("data"), dict) else o
        payload = payload if isinstance(payload, dict) else {}
        link = payload.get("url") or payload.get("downloadUrl")
        if not isinstance(link, str) or not self.ob.allowed(link, "signed"):
            raise ApiError(502, "portal_failed", "MakerWorld hat keinen Download-Link geliefert.")
        log.info("MakerWorld-Download über %s", urlsplit(link).hostname)
        name = payload.get("name") if isinstance(payload.get("name"), str) else None
        return link, name

    async def cancel(self, jid: str) -> ImportJob:
        job = self.get(jid)
        if job.state in ACTIVE and job.task and not job.task.done():
            job.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job.task
        return job
