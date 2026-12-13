"""Upload jobs (API.md 7): preflight check, streaming receive with gzip decompression into the cache dir, checks,
plate selection, forwarding to the printer with progress, one job per printer.

Nothing of a print file is held in memory: the body is read in 64 KB blocks, gzip is unpacked block by block with a
bounded output size, 3MF plates are extracted and the Bambu package is built through files in blocks of 1 MB."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import re
import secrets
import shutil
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
from aiohttp import web

from . import filecheck, threemf
from .errors import ApiError, PrinterError, invalid, not_found
from .hub import HUB, PrinterHub, Runtime, printer_not_found
from .models import PrinterConnection

log = logging.getLogger("makerslice.uploads")

READ_BLOCK = 64 * 1024
INFLATE_LIMIT = 1024 * 1024  # bytes of output per decompress call (gzip bombs stay bounded)
MAX_JOBS = 2
PLATE_HOLD = 600.0
FINISHED_KEEP = 3600.0
FINISHED_LISTED = 10
PROGRESS_INTERVAL = 0.25
JOB_ID_RE = re.compile(r"^u[0-9a-f]{16}$")
ACTIVE = ("needsPlate", "queued", "sending", "starting")
INCOMPLETE = "Die Datei kam unvollständig an. Bitte erneut senden."


def upload_not_found() -> ApiError:
    return not_found("Upload nicht gefunden.")


@dataclass
class Job:
    id: str
    printer_id: str
    printer_name: str
    source_name: str
    mode: str
    conn: PrinterConnection
    dir: Path
    state: str = "queued"
    printer_file_name: str | None = None
    plate: int | None = None
    bytes_total: int = 0
    bytes_sent: int = 0
    text: str = "Wartet …"
    error: dict | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    payload: Path | None = None
    source_3mf: Path | None = None
    plates: list[dict] | None = None
    expires: float | None = None
    task: asyncio.Task | None = None
    last_progress_emit: float = 0.0

    @property
    def progress(self) -> float:
        return round(self.bytes_sent / self.bytes_total, 4) if self.bytes_total else 0.0

    def to_json(self) -> dict:
        return {"id": self.id, "printerId": self.printer_id, "printerName": self.printer_name,
                "sourceName": self.source_name, "printerFileName": self.printer_file_name, "plate": self.plate,
                "mode": self.mode, "state": self.state, "bytesTotal": self.bytes_total, "bytesSent": self.bytes_sent,
                "progress": self.progress, "text": self.text, "error": self.error, "createdAt": round(self.created_at, 3),
                "finishedAt": None if self.finished_at is None else round(self.finished_at, 3)}


class UploadManager:
    def __init__(self, hub: PrinterHub, upload_dir: Path, max_bytes: int) -> None:
        self.hub = hub
        self.upload_dir = upload_dir
        self.max_bytes = max_bytes
        self.jobs: dict[str, Job] = {}
        self.receiving: set[str] = set()  # printer ids with a body being received
        self._janitor: asyncio.Task | None = None

    # --- bookkeeping -------------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._janitor = asyncio.create_task(self._clean_loop())
        self._marker = asyncio.create_task(self._marker_loop())

    async def _marker_loop(self) -> None:
        """upload-running in the state dir while a file goes to a printer or a printer command runs – the deploy script
        waits for it (a restart would break the transfer or cut a calibration short)."""
        marker = self.hub.store.path.parent / "upload-running"
        while True:
            try:
                # also long printer commands (calibration, ACE loads): a restart would cut their remaining steps off
                # (2026-12-13: the nozzle offset calibration lost its last step and the heaters-off)
                busy = any(getattr(rt, "busy", None) for rt in self.hub.runtimes.values())
                if self._running() or busy:
                    if not marker.exists():
                        marker.write_text("1")
                else:
                    marker.unlink(missing_ok=True)
            except OSError:
                pass
            await asyncio.sleep(2)

    async def close(self) -> None:
        if self._janitor:
            self._janitor.cancel()
        if getattr(self, "_marker", None):
            self._marker.cancel()
            (self.hub.store.path.parent / "upload-running").unlink(missing_ok=True)
        for job in list(self.jobs.values()):
            if job.task and not job.task.done():
                job.task.cancel()
                with contextlib.suppress(BaseException):
                    await job.task
            self._remove_files(job)

    def list_json(self) -> list[dict]:
        active = [j for j in self.jobs.values() if j.state in ACTIVE]
        done = sorted((j for j in self.jobs.values() if j.state not in ACTIVE), key=lambda j: j.finished_at or 0,
                      reverse=True)[:FINISHED_LISTED]
        return [j.to_json() for j in sorted(active + done, key=lambda j: j.created_at, reverse=True)]

    def get(self, jid: str) -> Job:
        job = self.jobs.get(jid) if JOB_ID_RE.match(jid or "") else None
        if job is None:
            raise upload_not_found()
        return job

    def _busy_for(self, printer_id: str) -> bool:
        return printer_id in self.receiving or any(
            j.printer_id == printer_id and j.state in ("queued", "sending", "starting") for j in self.jobs.values())

    def _running(self) -> int:
        return len(self.receiving) + sum(1 for j in self.jobs.values() if j.state in ("queued", "sending", "starting"))

    def _check_slots(self, printer_id: str) -> None:
        if self._busy_for(printer_id):
            raise ApiError(409, "upload_running", "Es wird schon eine Datei an diesen Drucker gesendet.")
        if self._running() >= MAX_JOBS:
            raise ApiError(409, "upload_running", "Es werden schon zwei Dateien gesendet. Bitte warten, bis eine fertig ist.")

    def _emit(self, job: Job, force: bool = True) -> None:
        now = time.monotonic()
        if not force and now - job.last_progress_emit < PROGRESS_INTERVAL:
            return
        job.last_progress_emit = now
        self.hub.broadcast("upload", job.to_json())

    def _remove_files(self, job: Job) -> None:
        shutil.rmtree(job.dir, ignore_errors=True)
        job.payload = job.source_3mf = None

    async def _clean_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            now = time.time()
            for job in list(self.jobs.values()):
                if job.state == "needsPlate" and job.expires and now > job.expires:
                    self._finish(job, "cancelled", "Senden abgebrochen.")
                elif job.state not in ACTIVE and job.finished_at and now - job.finished_at > FINISHED_KEEP:
                    self.jobs.pop(job.id, None)

    def _finish(self, job: Job, state: str, text: str, error: dict | None = None) -> None:
        job.state, job.text, job.error = state, text, error
        job.finished_at = time.time()
        self._remove_files(job)
        self._emit(job)

    def _printer(self, pid) -> Runtime:
        if not isinstance(pid, str):
            raise printer_not_found()
        return self.hub.runtime(pid)

    @staticmethod
    def _require_printable(rt: Runtime, mode: str) -> None:
        if mode != "print":
            return
        if not rt.online or rt.status is None:
            raise ApiError(502, "unreachable", rt.error or "Drucker nicht erreichbar: noch keine Verbindung")
        if rt.status.is_active:
            raise ApiError(409, "printer_busy", "Der Drucker druckt gerade. Die Datei kann nur hochgeladen werden.")
        if rt.command_lock.locked() or rt.busy:
            raise ApiError(409, "command_running", f"Gerade läuft „{rt.busy or 'ein Befehl'}“. Drucken geht erst danach – "
                                                   "die Datei kann solange nur hochgeladen werden.")
        if rt.status.klipperBusy:
            raise ApiError(409, "printer_working", "Der Drucker führt gerade einen anderen Befehl aus (zum Beispiel vom "
                                                   "Display). Drucken geht erst danach – die Datei kann solange nur "
                                                   "hochgeladen werden.")

    # --- 7.2 preflight -----------------------------------------------------------------------------------------------
    def check(self, body: dict) -> dict:
        rt = self._printer(body.get("printerId"))
        name, typ, mode = body.get("name"), body.get("type"), body.get("mode")
        if not isinstance(name, str) or not name or len(name) > 255:
            raise invalid("Ungültiger Dateiname.", "name")
        if not filecheck.has_print_extension(name):
            raise filecheck.not_gcode(name)
        if typ not in ("gcode", "3mf"):
            raise invalid("Ungültiger Dateityp.", "type")
        if mode not in ("print", "upload"):
            raise invalid("Ungültiger Modus.", "mode")
        size = body.get("size")
        if size is not None and (not isinstance(size, int) or isinstance(size, bool) or size < 0):
            raise invalid("Ungültige Größe.", "size")
        if size and size > self.max_bytes:
            raise filecheck.too_large(name, size, self.max_bytes)
        plate = body.get("plate")
        if plate is not None and (not isinstance(plate, int) or isinstance(plate, bool) or not 1 <= plate <= 999):
            raise invalid("Ungültige Platte.", "plate")
        model = rt.conn.model
        pm, mid = body.get("printerModel"), body.get("modelId")
        filecheck.check_model_id(mid if isinstance(mid, str) else None, model)
        filecheck.check_model(pm if isinstance(pm, str) else None, model)
        self._check_slots(rt.conn.id)
        self._require_printable(rt, mode)
        can_print = rt.online and rt.status is not None and not rt.status.is_active
        return {"ok": True, "canPrint": bool(can_print),
                "printerFileName": filecheck.printer_file_name(name, plate if typ == "3mf" else None, rt.conn.is_bambu)}

    # --- 7.3 receive -------------------------------------------------------------------------------------------------
    async def receive(self, request: web.Request) -> Job:
        q = request.query
        rt = self._printer(q.get("printer"))
        name = q.get("name", "")
        typ, encoding, mode = q.get("type"), q.get("encoding", "identity"), q.get("mode")
        if not name or len(name) > 255 or "/" in name or "\\" in name:
            raise invalid("Ungültiger Dateiname.", "name")
        if not filecheck.has_print_extension(name):
            raise filecheck.not_gcode(name)
        if typ not in ("gcode", "3mf") or encoding not in ("gzip", "identity") or mode not in ("print", "upload"):
            raise invalid("Ungültige Anfrage.")
        if mode == "print" and q.get("confirm") != "1":
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
        plate = None
        if q.get("plate"):
            if not q["plate"].isdigit() or not 1 <= int(q["plate"]) <= 999:
                raise invalid("Ungültige Platte.", "plate")
            plate = int(q["plate"])
        from_3mf = q.get("source") == "3mf"
        if request.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
            raise invalid("Ungültige Anfrage.")
        # The page always sends Content-Length; a proxy that forwards chunked is accepted too (size limit still applies).
        length = request.content_length
        if length is not None and length > self.max_bytes:
            raise filecheck.too_large(name, length, self.max_bytes)
        if q.get("size", "").isdigit() and int(q["size"]) > self.max_bytes:
            raise filecheck.too_large(name, int(q["size"]), self.max_bytes)
        self._check_slots(rt.conn.id)
        self._require_printable(rt, mode)

        job = Job(id="u" + secrets.token_hex(8), printer_id=rt.conn.id, printer_name=rt.conn.name, source_name=name,
                  mode=mode, conn=rt.conn, dir=self.upload_dir / "pending")
        job.dir = self.upload_dir / job.id
        self.receiving.add(rt.conn.id)
        try:
            job.dir.mkdir(mode=0o700, parents=True)
            body = job.dir / ("body.3mf" if typ == "3mf" else "body.gcode")
            await self._read_body(request, body, name, gzip=encoding == "gzip", length=length)
            if typ == "3mf":
                job.source_3mf = body
                await self._prepare_3mf(job, plate)
            else:
                await self._prepare_gcode(job, body, plate if from_3mf else None)
        except ApiError as e:
            if e.code != "plate_required":
                self._remove_files(job)
            raise
        except BaseException:
            self._remove_files(job)
            raise
        finally:
            self.receiving.discard(rt.conn.id)
        return job

    async def _read_body(self, request: web.Request, target: Path, name: str, *, gzip: bool, length: int | None) -> None:
        await read_body_to(request, target, name, gzip=gzip, length=length, max_bytes=self.max_bytes)

    # --- 13.7 submit_local: a file that is already on the Pi --------------------------------------------------------
    async def submit_local(self, printer_id: str, path: Path, *, name: str, type: str, mode: str,  # noqa: A002
                           plate: int | None = None, source_label: str = "Bibliothek") -> Job:
        """Like 7.3 from "Inhalt prüfen" on, with a file on the Pi as the source. The job folder gets a hard link (else
        a copy in 1 MB blocks); the source is never touched or deleted. Same errors as 7.3."""
        rt = self._printer(printer_id)
        if type not in ("gcode", "3mf") or mode not in ("print", "upload"):
            raise invalid("Ungültige Anfrage.")
        if not filecheck.has_print_extension(name):
            raise filecheck.not_gcode(name)
        size = path.stat().st_size
        if size > self.max_bytes:
            raise filecheck.too_large(name, size, self.max_bytes)
        self._check_slots(rt.conn.id)
        self._require_printable(rt, mode)
        job = Job(id="u" + secrets.token_hex(8), printer_id=rt.conn.id, printer_name=rt.conn.name, source_name=name,
                  mode=mode, conn=rt.conn, dir=self.upload_dir / "pending")
        job.dir = self.upload_dir / job.id
        self.receiving.add(rt.conn.id)
        try:
            job.dir.mkdir(mode=0o700, parents=True)
            body = job.dir / ("body.3mf" if type == "3mf" else "body.gcode")
            await asyncio.to_thread(link_or_copy, path, body)
            log.info("Senden aus %s: %s an %s", source_label, name, rt.conn.name)
            if type == "3mf":
                job.source_3mf = body
                await self._prepare_3mf(job, plate)
            else:
                await self._prepare_gcode(job, body, plate)
        except ApiError as e:
            if e.code != "plate_required":
                self._remove_files(job)
            raise
        except BaseException:
            self._remove_files(job)
            raise
        finally:
            self.receiving.discard(rt.conn.id)
        return job

    async def _prepare_gcode(self, job: Job, gcode: Path, plate: int | None) -> None:
        def work() -> None:
            head, _ = filecheck.read_head_tail(gcode)
            if filecheck.looks_binary(head):
                raise filecheck.not_gcode(job.source_name)
            info = filecheck.gcode_info(gcode)
            filecheck.check_model(info.printer_model, job.conn.model)
            self._package(job, gcode, plate)
        await asyncio.to_thread(work)
        self._queue(job)

    def _package(self, job: Job, gcode: Path, plate: int | None) -> None:
        """Blocking: final file for the printer (Bambu: .gcode.3mf)."""
        job.plate = plate
        job.printer_file_name = filecheck.printer_file_name(job.source_name, plate, job.conn.is_bambu)
        if job.conn.is_bambu:
            pkg = job.dir / "print.gcode.3mf"
            threemf.make_bambu_package(gcode, pkg, filecheck.base_name(job.printer_file_name), job.conn.model)
            gcode.unlink(missing_ok=True)
            job.payload = pkg
        else:
            job.payload = gcode
        job.bytes_total = job.payload.stat().st_size

    def _plates_json(self, job: Job, plates: list[dict]) -> list[dict]:
        out = []
        for p in plates:
            problem = filecheck.model_id_problem(p.get("modelId"), job.conn.model) if job.conn.is_bambu else None
            problem = problem or filecheck.model_problem(p.get("printerModel"), job.conn.model)
            out.append({"index": p["index"], "hasGcode": p["hasGcode"], "seconds": p["seconds"],
                        "filaments": p["filaments"], "printerModel": p["printerModel"], "modelId": p["modelId"],
                        "thumbnail": f"/api/uploads/{job.id}/plates/{p['index']}.png" if p.get("hasThumbnail") else None,
                        "problem": problem})
        return out

    async def _prepare_3mf(self, job: Job, plate: int | None) -> None:
        src = job.source_3mf
        assert src is not None
        if job.plates is None:
            if not await asyncio.to_thread(filecheck.is_zip, src):
                raise filecheck.not_gcode(job.source_name)
            try:
                job.plates = await asyncio.to_thread(threemf.read_plates, src)
            except threemf.ThreeMFError:
                raise filecheck.not_gcode(job.source_name) from None
        sliced = [p for p in job.plates if p["hasGcode"]]
        if not sliced:
            raise filecheck.no_gcode_in_3mf()
        if plate is None:
            if len(sliced) > 1:
                job.state, job.text = "needsPlate", "Platte wählen …"
                job.expires = time.time() + PLATE_HOLD
                self.jobs[job.id] = job
                raise ApiError(409, "plate_required", f"Das Projekt hat {len(sliced)} Platten. Bitte eine wählen.",
                               title="Platte wählen", details={"jobId": job.id, "plates": self._plates_json(job, job.plates)})
            plate = sliced[0]["index"]
        chosen = next((p for p in sliced if p["index"] == plate), None)
        if chosen is None:
            raise invalid(f"Platte {plate} enthält keinen G-Code.", "plate")
        if job.conn.is_bambu:
            filecheck.check_model_id(chosen.get("modelId"), job.conn.model)

        def work() -> None:
            gcode = job.dir / "plate.gcode"
            try:
                try:
                    threemf.extract_plate(src, plate, gcode, self.max_bytes)
                except threemf.ThreeMFError as e:
                    if str(e) == "too large":
                        raise filecheck.too_large(job.source_name, self.max_bytes + 1, self.max_bytes) from None
                    raise filecheck.no_gcode_in_3mf() from None
                head, _ = filecheck.read_head_tail(gcode)
                if filecheck.looks_binary(head):
                    raise filecheck.not_gcode(job.source_name)
                filecheck.check_model(filecheck.gcode_info(gcode).printer_model, job.conn.model)
            except BaseException:
                # The project stays for another plate choice; only the extracted plate goes.
                gcode.unlink(missing_ok=True)
                raise
            src.unlink(missing_ok=True)
            job.source_3mf = None
            self._package(job, gcode, plate)
        await asyncio.to_thread(work)
        job.plates = None
        job.expires = None
        self._queue(job)

    async def choose_plate(self, jid: str, body: dict) -> Job:
        job = self.get(jid)
        if job.state != "needsPlate" or job.source_3mf is None:
            raise ApiError(409, "not_allowed_now", "Die Platte ist schon gewählt.")
        plate, mode = body.get("plate"), body.get("mode", job.mode)
        if not isinstance(plate, int) or isinstance(plate, bool):
            raise invalid("Bitte eine Platte wählen.", "plate")
        if mode not in ("print", "upload"):
            raise invalid("Ungültiger Modus.", "mode")
        if mode == "print" and body.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
        rt = self.hub.runtime(job.printer_id)
        if self._busy_for(job.printer_id):
            raise ApiError(409, "upload_running", "Es wird schon eine Datei an diesen Drucker gesendet.")
        self._require_printable(rt, mode)
        job.mode = mode
        job.conn = rt.conn
        job.state, job.text = "queued", "Wartet …"
        self.receiving.add(job.printer_id)
        try:
            await self._prepare_3mf(job, plate)
        except ApiError as e:
            job.state, job.text = "needsPlate", "Platte wählen …"
            if e.code not in ("invalid", "wrong_printer_model"):
                self._finish(job, "failed", e.message, {"code": e.code, "message": e.message})
            raise
        except BaseException:
            self._finish(job, "failed", "Senden fehlgeschlagen.", {"code": "internal", "message": "Senden fehlgeschlagen."})
            raise
        finally:
            self.receiving.discard(job.printer_id)
        return job

    def plate_png(self, jid: str, plate: str) -> bytes:
        job = self.get(jid)
        if job.state != "needsPlate" or job.source_3mf is None or not plate.isdigit():
            raise not_found()
        png = threemf.plate_png(job.source_3mf, int(plate))
        if png is None:
            raise not_found()
        return png

    # --- sending -------------------------------------------------------------------------------------------------------
    def _queue(self, job: Job) -> None:
        job.state, job.text = "queued", "Wartet …"
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._send(job))
        self._emit(job)

    def print_pending(self, pid: str) -> bool:
        """An upload that will start a print is queued or on its way to this printer (hub._guard_busy)."""
        return any(j.printer_id == pid and j.mode == "print" and j.state in ("queued", "sending", "starting")
                   for j in self.jobs.values())

    async def _send(self, job: Job) -> None:
        rt = self.hub.runtimes.get(job.printer_id)
        driver = rt.driver if rt else None
        name = job.printer_file_name or "Datei"
        try:
            if driver is None or job.payload is None:
                raise PrinterError("Der Drucker wurde entfernt.")
            if job.mode == "print" and (rt.command_lock.locked() or rt.busy):
                # started while the file was still waiting: a calibration or ACE load got there first
                raise PrinterError(f"Gerade läuft „{rt.busy or 'ein Befehl'}“ – der Druck wurde nicht gestartet.")
            job.state, job.text = "sending", "An den Drucker senden … 0 %"
            self._emit(job)

            def progress(sent: int, total: int) -> None:
                job.bytes_sent = min(sent, job.bytes_total or total)
                job.text = f"An den Drucker senden … {int(job.progress * 100)} %"
                self._emit(job, force=sent >= total)

            def starting() -> None:
                job.state, job.text = "starting", "Druck wird gestartet …"
                self._emit(job)
            await driver.upload(job.payload, name, job.mode == "print", progress, starting)
        except asyncio.CancelledError:
            self._finish(job, "cancelled", "Senden abgebrochen.")
            self.hub.eventlog.add("warning", f"Senden abgebrochen: {name}", job.printer_name, job.printer_id)
            raise
        except Exception as e:  # noqa: BLE001
            if isinstance(e, PrinterError):
                code, message = e.code, str(e)
            else:
                log.exception("Senden an %s fehlgeschlagen", job.printer_name)
                code, message = "internal", "Senden fehlgeschlagen – Details im Journal (journalctl -u makerslice-web)."
            self._finish(job, "failed", message, {"code": code, "message": message})
            self.hub.eventlog.add("error", f"Senden fehlgeschlagen: {message}", job.printer_name, job.printer_id)
        else:
            job.bytes_sent = job.bytes_total
            text = f"Druck gestartet: {name}" if job.mode == "print" else f"Hochgeladen: {name}"
            self._finish(job, "done", text)
            self.hub.eventlog.add("info", text, job.printer_name, job.printer_id)
            if rt is not None and self.hub.runtimes.get(job.printer_id) is rt:
                rt.wake.set()

    async def cancel(self, jid: str) -> Job:
        job = self.get(jid)
        if job.state in ("starting", "done"):
            raise ApiError(409, "not_allowed_now", "Der Druck wird schon gestartet – Abbrechen am Drucker.")
        if job.state == "needsPlate":
            self._finish(job, "cancelled", "Senden abgebrochen.")
        elif job.state in ("queued", "sending") and job.task and not job.task.done():
            job.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job.task
        return job


def link_or_copy(src: Path, dst: Path) -> None:
    """Hard link (same file system and mount), else a copy in 1 MB blocks."""
    try:
        os.link(src, dst)
        return
    except OSError as e:
        if e.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP, errno.EACCES):
            raise
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        shutil.copyfileobj(fi, fo, 1024 * 1024)


async def read_body_to(request: web.Request, target: Path, name: str, *, gzip: bool, length: int | None,
                       max_bytes: int) -> int:
    """Request body → file in 64 KB blocks, gzip unpacked block by block with a bounded output (API.md 7.3).
    Returns the bytes written; raises 413 too_large / 400 invalid (incomplete)."""
    inflater = zlib.decompressobj(wbits=31) if gzip else None
    received = written = 0
    try:
        with open(target, "wb") as out:
            while True:
                chunk = await request.content.read(READ_BLOCK)
                if not chunk:
                    break
                received += len(chunk)
                if (length is not None and received > length) or received > max_bytes:
                    raise filecheck.too_large(name, received, max_bytes)
                if inflater is None:
                    out.write(chunk)
                    written += len(chunk)
                    continue
                data = chunk
                while data:
                    part = inflater.decompress(data, INFLATE_LIMIT)
                    written += len(part)
                    if written > max_bytes:
                        raise filecheck.too_large(name, written, max_bytes)
                    out.write(part)
                    if inflater.eof:
                        # A second gzip member may follow (concatenated streams).
                        data = inflater.unused_data
                        inflater = zlib.decompressobj(wbits=31) if data else inflater
                    else:
                        data = inflater.unconsumed_tail
            while inflater is not None and not inflater.eof:
                # Output zlib still holds back after the last input block.
                part = inflater.decompress(inflater.unconsumed_tail, INFLATE_LIMIT)
                if not part:
                    break
                written += len(part)
                if written > max_bytes:
                    raise filecheck.too_large(name, written, max_bytes)
                out.write(part)
    except zlib.error:
        raise invalid(INCOMPLETE) from None
    except (ConnectionError, asyncio.IncompleteReadError, aiohttp.ClientPayloadError):
        raise invalid(INCOMPLETE) from None
    if (length is not None and received != length) or (inflater is not None and not inflater.eof) or written == 0:
        raise invalid(INCOMPLETE)
    return written


# --- Routes -------------------------------------------------------------------------------------------------------------

UPLOADS = web.AppKey("uploads", UploadManager)


async def _json(request: web.Request) -> dict:
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise invalid("Ungültige Anfrage.") from None
    if not isinstance(body, dict):
        raise invalid("Ungültige Anfrage.")
    return body


async def check_upload(request: web.Request) -> web.Response:
    return web.json_response(request.app[UPLOADS].check(await _json(request)))


async def post_upload(request: web.Request) -> web.Response:
    job = await request.app[UPLOADS].receive(request)
    return web.json_response({"job": job.to_json()}, status=201)


async def list_uploads(request: web.Request) -> web.Response:
    return web.json_response({"jobs": request.app[UPLOADS].list_json()})


async def get_upload(request: web.Request) -> web.Response:
    return web.json_response({"job": request.app[UPLOADS].get(request.match_info["id"]).to_json()})


async def delete_upload(request: web.Request) -> web.Response:
    job = await request.app[UPLOADS].cancel(request.match_info["id"])
    return web.json_response({"job": job.to_json()})


async def choose_plate(request: web.Request) -> web.Response:
    job = await request.app[UPLOADS].choose_plate(request.match_info["id"], await _json(request))
    return web.json_response({"job": job.to_json()})


async def plate_png(request: web.Request) -> web.Response:
    png = await asyncio.to_thread(request.app[UPLOADS].plate_png, request.match_info["id"], request.match_info["n"])
    return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "no-store"})


def setup(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/uploads/check", check_upload)
    r.add_post("/api/uploads", post_upload)
    r.add_get("/api/uploads", list_uploads)
    r.add_get("/api/uploads/{id}", get_upload)
    r.add_delete("/api/uploads/{id}", delete_upload)
    r.add_post("/api/uploads/{id}/plate", choose_plate)
    r.add_get(r"/api/uploads/{id}/plates/{n:\d{1,3}}.png", plate_png)


__all__ = ["HUB", "UPLOADS", "UploadManager", "setup"]
