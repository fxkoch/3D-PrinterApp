"""Cloud slicing jobs (API.md 16.3/16.5): one at a time; library model → job.json + model on the slice-jobs branch →
workflow_dispatch → wait for the run → G-code back into the library (source „cloud“). While the local slice worker (the
owner's Mac, 16.7) is online the job goes to it instead; GitHub takes over when it does not answer."""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import memguard, childproc
from ..errors import ApiError, invalid, not_found
from ..filaments import CATALOG
from ..eventlog import EventLog
from ..library.store import Library
from ..outbound import Outbound
from ..store import write_atomic
from . import orcajob
from .github import JOBS_BRANCH, CloudSettings, GitHub, cloud_failed
from .worker import WorkerLink, WorkerUnavailable

log = logging.getLogger("makerslice.cloud")

SOURCE = "Cloud"
TIMEOUT = 1800.0
FINISHED_KEEP = 3600.0
FINISHED_LISTED = 10
TICK = 2.0
ACTIVE = ("preparing", "uploading", "queued", "slicing", "downloading")
TEXTS = {"preparing": "Cloud-Auftrag vorbereiten …", "uploading": "Modell wird hochgeladen …",
         "queued": "Warte auf GitHub-Rechner …", "slicing": "OrcaSlicer rechnet …", "downloading": "G-Code wird geladen …"}
MAC_TEXTS = {"preparing": "Auftrag vorbereiten …", "queued": "Warte auf den Mac …",
             "slicing": "OrcaSlicer rechnet auf dem Mac …"}
RESTARTED = "Der Dienst wurde neu gestartet. Bitte erneut slicen."
PRINTER_NAMES = {"snapmakerU1": "Snapmaker U1", "kobraS1": "Anycubic Kobra S1", "bambuP1S": "Bambu Lab P1S",
                 "bambuA1": "Bambu Lab A1"}


def fmt_duration(seconds) -> str:
    s = int(seconds or 0)
    h, m = s // 3600, (s % 3600) // 60
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{max(1, m)} min"


RAW_MESH_MAX = 20 * 1024 * 1024
NAME_OK = re.compile(r"^[\w .,'&+()|-]{1,40}$")      # same rule as tools/cloudslice/name_plate.py


@dataclass
class SliceJob:
    id: str
    item_id: str
    name: str
    printer_model: str
    printer_id: str | None
    settings_text: str
    state: str = "preparing"
    run_url: str | None = None
    result: dict | None = None
    error: dict | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    text_override: str | None = None
    where: str = "github"          # "mac" while the local worker has it (16.7)
    task: asyncio.Task | None = None

    @property
    def elapsed(self) -> int:
        return int((self.finished_at or time.time()) - self.created_at)

    @property
    def progress(self) -> float:
        if self.state == "done":
            return 1.0
        return round(min(0.95, 0.05 + self.elapsed / 300), 3)

    @property
    def text(self) -> str:
        if self.text_override:
            return self.text_override
        texts = MAC_TEXTS if self.where == "mac" and self.state in MAC_TEXTS else TEXTS
        return f"{texts.get(self.state, '')} {self.elapsed} s"

    def to_json(self) -> dict:
        return {"id": self.id, "itemId": self.item_id, "name": self.name, "printerModel": self.printer_model,
                "printerId": self.printer_id, "state": self.state, "text": self.text, "elapsed": self.elapsed,
                "progress": self.progress, "settingsText": self.settings_text, "runUrl": self.run_url, "where": self.where,
                "result": self.result, "error": self.error, "createdAt": round(self.created_at, 3),
                "finishedAt": None if self.finished_at is None else round(self.finished_at, 3)}

    def marker(self) -> dict:
        return {"id": self.id, "itemId": self.item_id, "name": self.name, "printerModel": self.printer_model,
                "printerId": self.printer_id, "settingsText": self.settings_text, "createdAt": self.created_at}


class SliceManager:
    def __init__(self, library: Library, settings: CloudSettings, ob: Outbound, eventlog: EventLog, broadcast,
                 work_dir: Path, state_dir: Path) -> None:
        self.library = library
        self.settings = settings
        self.ob = ob
        self.eventlog = eventlog
        self.broadcast = broadcast
        self.work_dir = work_dir
        self.marker_path = state_dir / "slice-running.json"
        self.jobs: dict[str, SliceJob] = {}
        self.poll_interval = 3.0
        self.timeout = TIMEOUT
        self.worker = WorkerLink()
        self.names_jobs: dict[str, dict] = {}     # 16.8 personalised plates (built on the Mac)
        self._names_tasks: set[asyncio.Task] = set()

    # --- bookkeeping -------------------------------------------------------------------------------------------------
    def restore(self) -> None:
        """A job that ran when the service stopped is not continued (API.md 16.5)."""
        try:
            m = json.loads(self.marker_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.marker_path.unlink(missing_ok=True)
        if not isinstance(m, dict) or not orcajob.JOB_ID_RE.match(str(m.get("id", ""))):
            return
        job = SliceJob(id=m["id"], item_id=str(m.get("itemId", "")), name=str(m.get("name", "")),
                       printer_model=str(m.get("printerModel", "")), printer_id=m.get("printerId"),
                       settings_text=str(m.get("settingsText", "")), created_at=float(m.get("createdAt") or time.time()))
        job.state, job.finished_at, job.text_override = "failed", time.time(), RESTARTED
        job.error = {"code": "cloud_failed", "message": RESTARTED}
        self.jobs[job.id] = job
        self.eventlog.add("warning", f"Cloud-Slicen fehlgeschlagen: {RESTARTED}", SOURCE)

    def list_json(self) -> list[dict]:
        active = [j for j in self.jobs.values() if j.state in ACTIVE]
        done = sorted((j for j in self.jobs.values() if j.state not in ACTIVE), key=lambda j: j.finished_at or 0,
                      reverse=True)[:FINISHED_LISTED]
        return [j.to_json() for j in sorted(active + done, key=lambda j: j.created_at, reverse=True)]

    def get(self, jid: str) -> SliceJob:
        job = self.jobs.get(jid) if orcajob.JOB_ID_RE.match(jid or "") else None
        if job is None:
            raise not_found("Auftrag nicht gefunden.")
        return job

    def emit(self, job: SliceJob) -> None:
        self.broadcast("sliceJob", job.to_json())

    def _set(self, job: SliceJob, state: str) -> None:
        if job.state != state:
            job.state = state
            self.emit(job)

    async def tick(self) -> None:
        """Running job: SSE at least every 2 s (elapsed seconds); old finished jobs leave memory after 1 h."""
        while True:
            await asyncio.sleep(TICK)
            now = time.time()
            for job in list(self.jobs.values()):
                if job.state in ACTIVE:
                    self.emit(job)
                elif job.finished_at and now - job.finished_at > FINISHED_KEEP:
                    self.jobs.pop(job.id, None)

    async def close(self) -> None:
        for t in list(self._names_tasks):
            t.cancel()
        for job in list(self.jobs.values()):
            if job.task and not job.task.done():
                job.task.cancel()
                with contextlib.suppress(BaseException):
                    await job.task

    # --- 16.3 validation -----------------------------------------------------------------------------------------------
    def _settings(self, body: dict, it: dict) -> dict:
        d = orcajob.DEFAULTS
        printer = body.get("printerModel")
        if printer not in orcajob.PRINTERS:
            name = PRINTER_NAMES.get(printer, str(printer)[:40]) if isinstance(printer, str) else "diesen Drucker"
            raise ApiError(409, "unsupported_printer", f"Für den {name} hat der Cloud-Slicer noch keine Profile. In Bambu "
                                                       "Studio slicen und die Datei senden.")
        s = {"printerModel": printer}
        quality = body.get("quality", d["quality"])
        if quality not in [q["id"] for q in orcajob.QUALITIES]:
            raise invalid("Unbekannte Qualität.", "quality")
        s["quality"] = quality
        purpose = body.get("purpose")
        if purpose is not None and purpose not in orcajob.PURPOSE_BY_ID:
            raise invalid("Unbekanntes Druckziel.", "purpose")
        s["purpose"] = purpose

        def int_in(key: str, lo: int, hi: int, step: int = 1) -> int:
            v = body.get(key, d[key])
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi or (v - lo) % step:
                raise invalid("Ungültiger Wert.", key)
            return v
        s["wallLoops"] = int_in("wallLoops", orcajob.WALL_LOOPS["min"], orcajob.WALL_LOOPS["max"])
        s["infillDensity"] = int_in("infillDensity", orcajob.INFILL["min"], orcajob.INFILL["max"], orcajob.INFILL["step"])
        for key, options in (("infillPattern", orcajob.INFILL_PATTERNS), ("support", orcajob.SUPPORTS),
                             ("plateType", orcajob.PLATES_BY_PRINTER.get(printer, orcajob.PLATE_TYPES))):
            v = body.get(key, d[key])
            if v not in [o["id"] for o in options]:
                raise invalid("Ungültiger Wert.", key)
            s[key] = v
        brim = body.get("brim", d["brim"])
        if not isinstance(brim, bool):
            raise invalid("Ungültiger Wert.", "brim")
        s["brim"] = brim
        is_mesh = it["format"] in ("stl", "obj")
        head = body.get("head", 0) if is_mesh else 0
        if not isinstance(head, int) or isinstance(head, bool) or not 0 <= head <= 3:
            raise invalid("Ungültiger Druckkopf.", "head")
        s["head"] = head
        sh = body.get("supportHead")
        if sh is not None and (not isinstance(sh, int) or isinstance(sh, bool) or not 0 <= sh <= 3):
            raise invalid("Ungültiger Kopf für die Stützen.", "supportHead")
        # contact layer of the supports from another head; a multi-colour 3MF may use one of its own heads for it
        s["supportHead"] = sh if sh is not None and s.get("support", "off") != "off" and (sh != head or not is_mesh) else None
        plate = body.get("plate", 1) if not is_mesh else 1
        if plate is None:
            plate = 1
        if not isinstance(plate, int) or isinstance(plate, bool) or not 1 <= plate <= 999:
            raise invalid("Ungültige Platte.", "plate")
        s["plate"] = plate
        arrange = body.get("arrange")
        if arrange is not None and not isinstance(arrange, bool):
            raise invalid("Ungültiger Wert.", "arrange")
        s["arrange"] = True if is_mesh else bool(arrange)
        # Objects placed on the page (with a head each) – parsed before the filaments: they decide which heads print.
        placement = self._placement(body.get("placement"), printer, is_mesh)
        # Colour change at heights (app: ColorChangeView) – single STL/OBJ: from z upwards another head.
        changes = body.get("colorChanges")
        if changes is not None:
            if not is_mesh or (placement and len(placement) > 1):
                raise invalid("Farbwechsel nach Höhe gibt es für ein einzelnes STL/OBJ-Modell.", "colorChanges")
            if not isinstance(changes, list) or len(changes) > 8 or any(
                    not isinstance(c, dict) or not isinstance(c.get("z"), (int, float)) or isinstance(c.get("z"), bool)
                    or not 0.1 <= c["z"] <= 1000 or not isinstance(c.get("head"), int) or isinstance(c.get("head"), bool)
                    or not 0 <= c["head"] <= 3 for c in changes):
                raise invalid("Ungültiger Farbwechsel (Höhe 0,1–1000 mm, Kopf 1–4, höchstens 8).", "colorChanges")
            changes = sorted(({"z": float(c["z"]), "head": c["head"]} for c in changes), key=lambda c: c["z"]) or None
        s["colorChanges"] = changes
        fils = body.get("filaments")
        if not isinstance(fils, list) or len(fils) > 4:
            raise invalid("Bitte die Filamente wählen.", "filaments")
        if is_mesh:
            printing = {head, *([s["supportHead"]] if s["supportHead"] is not None else []),
                        *(o["head"] for o in placement or []), *(c["head"] for c in changes or [])}
            used = max(printing) + 1
        else:
            colours = len(it.get("projectFilaments") or [])
            fmap = body.get("filamentMap")
            if fmap is None:
                fmap = list(range(colours))
                if colours > 4:
                    raise ApiError(422, "too_many_filaments", f"Das Projekt nutzt {colours} Filamente, der "
                                                              f"{PRINTER_NAMES[printer]} hat 4 Druckköpfe – bitte Farben Köpfen zuordnen.")
            if not isinstance(fmap, list) or len(fmap) != colours or any(
                    not isinstance(k, int) or isinstance(k, bool) or not 0 <= k <= 3 for k in fmap):
                raise invalid("Ungültige Zuordnung der Farben zu den Köpfen.", "filamentMap")
            s["filamentMap"] = fmap if fmap != list(range(colours)) else None
            pf = it.get("projectFilaments") or []
            # colours no part of the file uses (marked at import) need no head
            live = [h for i, h in enumerate(fmap) if not (i < len(pf) and isinstance(pf[i], dict) and pf[i].get("unused"))]
            printing = (set(live or fmap) or {0}) | ({s["supportHead"]} if s["supportHead"] is not None else set())
            used = max(printing) + 1

        def valid(f) -> bool:
            return isinstance(f, dict) and f.get("type") in orcajob.MATERIALS and isinstance(f.get("color"), str) \
                and bool(orcajob.COLOR_RE.match(f["color"]))
        chosen = []
        for k in range(used):
            f = fils[k] if k < len(fils) else None
            if k in printing and not valid(f):
                raise invalid("Bitte für jeden genutzten Kopf ein Material wählen.", "filaments")
            brand = CATALOG.get(f.get("id"), printer) if k in printing and isinstance(f.get("id"), str) else None
            if brand is not None and brand["material"] != f["type"]:
                brand = None                     # material changed on the page: the brand no longer fits
            chosen.append(({"type": f["type"], "color": f["color"], **({"id": brand["id"]} if brand else {})})
                          if k in printing else None)
        # Heads that print nothing still need a filament slot for the slicer: a copy of a printing head's material, never
        # whatever happens to be loaded there (ASA in an unused head must not show up in temperatures or the name).
        first = next(c for c in chosen if c)
        s["filaments"] = [c or dict(first) for c in chosen]
        s["printingHeads"] = sorted(printing)
        pid = body.get("printerId")
        if pid is not None and not (isinstance(pid, str) and re.match(r"^[0-9A-F-]{36}$", pid)):
            raise invalid("Ungültiger Drucker.", "printerId")
        s["printerId"] = pid
        try:
            s["options"] = orcajob.expert_options(body.get("options"), printer)
        except ValueError as e:
            raise invalid(e.args[1], f"options.{e.args[0]}") from None
        s["placement"] = placement
        if s["placement"]:
            s["arrange"] = False
        return s

    MAX_PLACED = 24

    def _placement(self, raw, printer: str, is_mesh: bool) -> list[dict] | None:
        """Objects placed on the slice page (API.md 16.3 `placement`): library models (STL/OBJ) with a 3×3 matrix
        (rotation, tilt, scale) and the centre on the bed. None = the slicer arranges the one model itself."""
        if raw is None:
            return None
        objs = raw.get("objects") if isinstance(raw, dict) else None
        if not is_mesh or not isinstance(objs, list) or not 1 <= len(objs) <= self.MAX_PLACED:
            raise invalid("Ungültige Anordnung.", "placement")
        bx, by = orcajob.BED[printer]
        out, total = [], 0
        for o in objs:
            if not isinstance(o, dict) or not isinstance(o.get("itemId"), str):
                raise invalid("Ungültige Anordnung.", "placement")
            try:
                item = self.library.get(o["itemId"])
            except ApiError:
                raise invalid("Ein Modell der Anordnung ist nicht mehr in der Bibliothek.", "placement") from None
            if item["kind"] != "model" or item["format"] not in ("stl", "obj"):
                raise invalid(f"„{item['name']}“ lässt sich nicht auf die Platte legen (nur STL/OBJ).", "placement")
            m, x, y, oh = o.get("matrix"), o.get("x"), o.get("y"), o.get("head", 0)
            if not isinstance(oh, int) or isinstance(oh, bool) or not 0 <= oh <= 3:
                raise invalid("Ungültiger Druckkopf in der Anordnung.", "placement")
            nums = (m if isinstance(m, list) else []) + [x, y]
            if not isinstance(m, list) or len(m) != 9 or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                                             or not math.isfinite(v) for v in nums) \
                    or any(abs(v) > 10 for v in m):
                raise invalid("Ungültige Anordnung.", "placement")
            det = (m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]))
            if not 1e-3 <= abs(det) <= 1000 or not 0 <= x <= bx or not 0 <= y <= by:
                raise invalid("Ungültige Anordnung (Größe oder Position).", "placement")
            total += item["size"]
            out.append({"itemId": item["id"], "matrix": [float(v) for v in m], "x": float(x), "y": float(y), "head": oh})
        if total > orcajob.MAX_MODEL_BYTES:
            raise ApiError(413, "too_large", "Zusammen sind die Modelle auf der Platte zu groß für das Cloud-Slicing (höchstens 75 MB).")
        return out

    calibration = None   # calibration.store.CalibrationStore, set by the calibration feature

    async def start(self, body: dict, calib: dict | None = None) -> SliceJob:
        iid = body.get("itemId")
        it = self.library.get(iid if isinstance(iid, str) else "")
        if it["kind"] not in ("model", "project"):
            raise ApiError(409, "unsupported", "Das ist schon G-Code – direkt senden.")
        if it["size"] > orcajob.MAX_MODEL_BYTES:
            raise ApiError(413, "too_large", f"„{it['name']}“ ist zu groß für das Cloud-Slicing (höchstens 75 MB).")
        s = self._settings(body, it)
        s["calibration"] = calib
        if it["format"] in ("stl", "obj") and s["head"] > 0 and it["size"] > orcajob.MAX_MESH_BYTES:
            raise ApiError(413, "too_large", "Für einen anderen Druckkopf als Kopf 1 darf das Modell höchstens 50 MB groß sein.")
        if not self.settings.configured and not self.worker.online():
            raise ApiError(409, "not_configured", "Cloud-Slicing ist nicht eingerichtet (Einstellungen → Profi-Slicing) "
                                                  "und der Mac-Slicer ist nicht erreichbar.")
        if any(j.state in ACTIVE for j in self.jobs.values()):
            raise ApiError(409, "slice_running", "Es wird schon ein Modell in der Cloud geslict. Bitte warten, bis es fertig ist.")
        if iid in self.library.busy:
            raise ApiError(409, "item_busy", f"„{it['name']}“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.")
        job = SliceJob(id=orcajob.job_id(it["name"]), item_id=it["id"], name=it["name"], printer_model=s["printerModel"],
                       printer_id=s["printerId"], settings_text=orcajob.settings_text(s))
        job.where = "mac" if self.worker.online() else "github"
        self.jobs[job.id] = job
        with contextlib.suppress(OSError):
            write_atomic(self.marker_path, json.dumps(job.marker(), ensure_ascii=False).encode())
        busy = self.library.using(it["id"], "Slicen")
        busy.__enter__()
        job.task = asyncio.create_task(self._run(job, it, s, busy))
        self.emit(job)
        return job

    # --- 16.8 personalised plate: the Mac builds the 3MF, puts it into the library and starts its slice job ---------
    def start_names(self, body: dict) -> dict:
        tid = body.get("template")
        t = next((x for x in self.worker.templates if x["id"] == tid), None) if self.worker.online() else None
        if t is None:
            raise ApiError(409, "mac_offline", "Personalisierte Platten baut der Mac – er ist gerade nicht erreichbar.")
        raw = body.get("names")
        names = [n.strip() for n in raw if isinstance(n, str) and n.strip()] if isinstance(raw, list) else []
        if not names:
            raise invalid("Bitte mindestens einen Namen eingeben.", "names")
        if len(names) > t["capacity"]:
            raise invalid(f"{len(names)} Namen – auf eine Platte passen {t['capacity']}.", "names")
        for n in names:
            if len(n) > t["maxLen"] or not NAME_OK.match(n):
                raise invalid(f"„{n[:30]}“: höchstens {t['maxLen']} Zeichen, nur Buchstaben, Ziffern, Leerzeichen und . , ' & + ( ) - |",
                              "names")
        if any(j["state"] == "running" for j in self.names_jobs.values()):
            raise ApiError(409, "names_running", "Der Mac baut schon eine Platte. Bitte kurz warten.")
        jid = orcajob.job_id("namen")
        work = self.work_dir / jid
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        (work / "names.json").write_text(json.dumps({"template": tid, "names": names}, ensure_ascii=False), encoding="utf-8")
        entry = {"id": jid, "template": tid, "title": t["title"], "count": len(names), "state": "running",
                 "text": f"Der Mac baut die Platte mit {len(names)} Namen …", "itemId": None, "sliceJobId": None,
                 "createdAt": round(time.time(), 3)}
        self.names_jobs[jid] = entry
        for old in sorted(self.names_jobs.values(), key=lambda e: e["createdAt"])[:-10]:
            self.names_jobs.pop(old["id"], None)

        async def go() -> None:
            try:
                info = await self.worker.run(jid, {"names.json": work / "names.json"}, None, lambda st: None, kind="names")
                if isinstance(info, dict) and info.get("ok") is True:
                    entry.update(state="done", itemId=info.get("itemId"), sliceJobId=info.get("sliceJobId"),
                                 text=f"Platte mit {len(names)} Namen gebaut" + (" – wird geslict." if info.get("sliceJobId")
                                                                                 else f". {info.get('sliceError') or ''}".rstrip()))
                    self.eventlog.add("info", f"Platte mit {len(names)} Namen gebaut ({t['title']})", SOURCE)
                else:
                    entry.update(state="failed", text=str((info or {}).get("error") or "Der Mac konnte die Platte nicht bauen.")[:500])
            except WorkerUnavailable as e:
                entry.update(state="failed", text=f"{e} Personalisierte Platten gehen nur mit dem Mac.")
            except asyncio.CancelledError:
                entry.update(state="failed", text=RESTARTED)
                raise
            except Exception:  # noqa: BLE001
                log.exception("Namens-Platte fehlgeschlagen")
                entry.update(state="failed", text="Die Platte ließ sich nicht bauen – Details im Journal.")
            finally:
                shutil.rmtree(work, ignore_errors=True)
                self.broadcast("namesPlate", dict(entry))
        task = asyncio.create_task(go())
        self._names_tasks.add(task)
        task.add_done_callback(self._names_tasks.discard)
        return dict(entry)

    def names_job(self, jid: str) -> dict:
        e = self.names_jobs.get(jid)
        if e is None:
            raise not_found("Auftrag nicht gefunden.")
        return dict(e)

    # --- the run ---------------------------------------------------------------------------------------------------
    async def _run(self, job: SliceJob, it: dict, s: dict, busy) -> None:
        work = self.work_dir / job.id
        released = False

        def release() -> None:
            nonlocal released
            if not released:
                released = True
                busy.__exit__(None, None, None)
        prep: list[asyncio.Task] = []
        gcode: Path | None = None
        try:
            work.mkdir(mode=0o700, parents=True, exist_ok=True)
            use_mac = job.where == "mac"
            prep = [asyncio.create_task(self._model_file(it, s, work)),
                    asyncio.create_task(asyncio.to_thread(self._touching, it, s))]
            gh = None
            if not use_mac:
                # Start the runner right away: it boots (~20 s) while the model is converted / remapped / measured
                # here, and its "Fetch job" step waits up to 5 minutes for the job files (cloud-slice.yml).
                self._set(job, "uploading")
                gh = await self._github_start(job)
            (model_path, model_name), touching = await prep[0], await prep[1]
            if it["format"] == "3mf" and not s.get("arrange") and not s.get("placement"):
                # keep a 3MF's own layout only if it is on this bed (OpenSCAD exports lie around 0/0)
                s["keepPositions"] = await asyncio.to_thread(on_bed, model_path, orcajob.BED[s["printerModel"]])
            calib = s.get("calibration")
            used = s["printingHeads"] if s.get("colorChanges") else \
                sorted({o["head"] for o in s["placement"]}) if s.get("placement") else \
                [s["head"]] if it["format"] in ("stl", "obj") else list(range(len(s["filaments"])))
            tip_process, tip_fil, tips, hints = orcajob.material_tips(s, s["filaments"], used, touching) if not calib \
                else ({}, [{} for _ in s["filaments"]], [], [])
            extra = []
            for k, f in enumerate(s["filaments"]):
                # U1: Snapmaker's PETG profile switches z-hop off (filament_z_hop = 0); the nozzle then knocked over the
                # thin walls of cookie cutters (2026-12-06). Always lift 0.4 mm, plain lift – PETG lifts 0.25 mm on a
                # slope instead (material tip, fewer strings); the calibration tests that need it off (retraction
                # tower) override it below.
                base = {"filament_z_hop": "0.4", "filament_z_hop_types": "Normal Lift"} \
                    if s["printerModel"] == "snapmakerU1" else {}
                # profile < material tips < the brand's own values < calibrated values (calibration always wins)
                brand = CATALOG.get(f.get("id"), s["printerModel"]) if f.get("id") else None
                o = {**base, **tip_fil[k], **(CATALOG.overrides(brand, s["printerModel"]) if brand else {}),
                     **(self.calibration.overrides(s["printerModel"], f["type"]) if self.calibration else {})}
                if s["printerModel"] == "snapmakerU1" and "pressure_advance" not in o:
                    # PA measured by the printer / multiACE per spool must not be replaced by the profile default.
                    o["enable_pressure_advance"] = "0"
                if calib and k == s["head"]:
                    o.update(calib["filament"])
                extra.append(o)
            data = orcajob.manifest(s, name=it["name"], model=model_name, plate=s["plate"], arrange=s["arrange"],
                                    filaments=s["filaments"],
                                    process_extra=calib["process"] if calib else {**tip_process, **s.get("options", {})},
                                    filament_extra=extra)
            gcode = self.library.incoming(".gcode")
            info = None
            if use_mac:
                job_file = work / "job.json"
                await asyncio.to_thread(job_file.write_bytes, data)
                self._set(job, "queued")
                try:
                    info = await self.worker.run(job.id, {"job.json": job_file, model_name: model_path}, gcode,
                                                 lambda state: self._set(job, state))
                except WorkerUnavailable as e:
                    log.warning("Mac-Slicer: %s – GitHub übernimmt", e)
                    gcode.unlink(missing_ok=True)
                    if not self.settings.configured:
                        raise cloud_failed(f"{e} GitHub-Slicing ist nicht eingerichtet.") from None
                    self.eventlog.add("info", f"Mac-Slicer: {e} GitHub übernimmt „{it['name']}“.", SOURCE)
                    job.where = "github"
                    self._set(job, "uploading")
                    gh = await self._github_start(job)
            if gh is None:
                release()
                if not info or info.get("ok") is not True:
                    message = info.get("error") if info and isinstance(info.get("error"), str) and info.get("error") \
                        else "Der Mac konnte das Modell nicht slicen."
                    raise cloud_failed(message[:1500])
                if not gcode.is_file() or gcode.stat().st_size == 0:
                    raise cloud_failed("Der Mac hat keinen G-Code geliefert.")
            else:
                job_sha, model_sha = await asyncio.gather(gh.blob_bytes(data), gh.blob_file(model_path))
                release()
                await gh.commit([(f"jobs/{job.id}/job.json", job_sha), (f"jobs/{job.id}/{model_name}", model_sha)],
                                f"Cloud slice job {job.id}")
                self._set(job, "queued")
                run = await self._wait(gh, job)
                info = await gh.result_json(job.id)
                conclusion = run.get("conclusion") if isinstance(run.get("conclusion"), str) else ""
                if conclusion != "success" or not info or info.get("ok") is not True:
                    message = info.get("error") if info and isinstance(info.get("error"), str) and info.get("error") \
                        else f"Der Cloud-Lauf ist fehlgeschlagen ({conclusion or 'unbekannt'})."
                    raise cloud_failed(message[:1500] + (f"\n{job.run_url}" if job.run_url else ""))
                self._set(job, "downloading")
                info = await self._github_download(gh, job, run, work, gcode) or info
            if calib:
                from ..calibration.plans import insert_layer_gcode, rewrite_retractions
                text = await asyncio.to_thread(gcode.read_text, encoding="utf-8", errors="replace")
                text = insert_layer_gcode(text, calib["layerGCode"], calib["footer"])
                if calib.get("retract"):
                    text, moved = rewrite_retractions(text, calib["retract"])
                    if not moved:
                        raise cloud_failed("Im Rückzug-Test fand sich keine Rückzugsbewegung zum Anpassen.")
                await asyncio.to_thread(gcode.write_text, text, encoding="utf-8")
            # first layer, top surfaces and ironing keep the slicer's (tested) speed in quiet mode or any other tempo
            # (speedlock.py, API.md 22) – Klipper on the U1; calibration tests set their own speeds
            from .. import gcodecheck, preflight, speedlock
            if (speedlock.ENABLED and s["printerModel"] == "snapmakerU1" and not calib
                    and await asyncio.to_thread(speedlock.apply, gcode)):
                tips.append(speedlock.TIP)
            # the finished print stays in the camera's picture: the bed goes down 30 mm instead of to Z 200
            # (endview.py, API.md 22.3) – U1 only, its end macro is the one that was read
            from .. import endview
            if s["printerModel"] == "snapmakerU1" and await asyncio.to_thread(endview.apply, gcode):
                tips.append(endview.TIP)
            # objects on top of each other (inlays arranged away from their bodies, 2026-12-12): say so loudly
            from ..library.store import run_check
            stacked, objects = await asyncio.to_thread(gcodecheck.scan_file, gcode)
            hints[:0] = stacked
            # Vorab-Check (preflight.py): rules from real prints + the difference to the print marked good – not for
            # calibration tests, they change such values on purpose (retraction tower without lift)
            check = await run_check(gcode) if not calib else {"v": preflight.VERSION}
            if len(used) > 1:
                # Snapmaker U1 forum: prints with several hundred head changes stalled half way (~600 changes).
                changes = check["toolChanges"] if isinstance(check.get("toolChanges"), int) else \
                    await asyncio.to_thread(count_tool_changes, gcode)
                if changes > 400:
                    hints.append(f"{changes} Kopfwechsel in diesem Druck – sehr viele. Bei mehreren hundert Wechseln ist der "
                                 "U1 schon stehen geblieben: Farben möglichst auf wenige Schichten legen (z. B. Schrift nur "
                                 "unten) oder die Platte in zwei Drucke teilen.")
                elif changes:
                    tips.append(f"{changes} Kopfwechsel")
            mats = sorted({s["filaments"][h]["type"] for h in s["printingHeads"]}) if it["format"] not in ("stl", "obj") \
                or s.get("colorChanges") else \
                sorted({s["filaments"][h]["type"] for h in used}) if s.get("placement") else [s["filaments"][s["head"]]["type"]]
            name, file_name = orcajob.result_name(it["name"], s["quality"], "+".join(mats))
            grams = None
            if isinstance(info.get("filament_g"), str):
                vals = []
                for x in info["filament_g"].split(","):
                    with contextlib.suppress(ValueError):
                        vals.append(float(x.strip()))
                grams = round(sum(vals), 2) if vals else None
            seconds = info.get("seconds") if isinstance(info.get("seconds"), (int, float)) else None
            layers = None
            with contextlib.suppress(TypeError, ValueError):
                layers = int(info.get("layers")) if info.get("layers") is not None else None
            estimate = {"seconds": int(seconds) if seconds else None, "grams": grams, "layers": layers}
            from ..spools import needs_from_header
            spools = getattr(self, "spools", None)
            per_head = await asyncio.to_thread(needs_from_header, gcode) if spools else None
            cost = spools.cost(s.get("printerId"), per_head, [f["type"] for f in s["filaments"]]) if spools else None
            # + electricity for the slicer's time; per part: the pieces the G-code defines (EXCLUDE_OBJECT_DEFINE, an
            # inlay on its body is one piece), without definitions the placed objects when they all print with one
            # head (an inlay always has a head of its own)
            costs = getattr(self, "costs", None)
            placed = s.get("placement")
            parts = objects if objects is not None else \
                len(placed) if placed and len({o["head"] for o in placed}) == 1 else None
            print_cost = costs.estimate(s.get("printerId"), s["printerModel"], cost, estimate["seconds"], parts) \
                if costs else None
            item = await self.library.add_file(gcode, name=name, file_name=file_name, source="cloud", parent_id=it["id"],
                                               estimate=estimate if any(estimate.values()) else None, check=check)
            warnings = [str(w)[:300] for w in info.get("warnings") or [] if isinstance(w, str)][:20]
            job.result = {"cost": cost, "printCost": print_cost, "itemId": item["id"], "fileName": item["fileName"], "seconds": estimate["seconds"],
                          "grams": grams, "layers": layers, "bytes": item["size"], "warnings": warnings,
                          "tips": tips, "hints": hints,
                          "check": preflight.public(check, getattr(self.library, "good", None), item["id"])}
        except asyncio.CancelledError:
            release()
            self._finish(job, "cancelled", "Slicen abgebrochen.")
            raise
        except Exception as e:  # noqa: BLE001
            release()
            if isinstance(e, ApiError):
                code, message = e.code, e.message
            elif isinstance(e, childproc.ChildError):
                code, message = "internal", f"Das Modell ließ sich nicht umwandeln: {e}"
            else:
                log.exception("Cloud-Slicen fehlgeschlagen")
                code, message = "internal", "Cloud-Slicen fehlgeschlagen – Details im Journal (journalctl -u makerslice-web)."
            job.error = {"code": code, "message": message}
            self._finish(job, "failed", message)
            self.eventlog.add("warning", f"Cloud-Slicen fehlgeschlagen: {message}", SOURCE)
        else:
            self._finish(job, "done", "Fertig geslict.")
            extra = ", ".join(x for x in (fmt_duration(job.result["seconds"]) if job.result["seconds"] else None,
                                          f"{round(job.result['grams'])} g" if job.result["grams"] else None) if x)
            where = "Auf dem Mac geslict" if job.where == "mac" else "In der Cloud geslict"
            self.eventlog.add("info", f"{where}: {it['name']}" + (f" ({extra})" if extra else ""), SOURCE)
        finally:
            for t in prep:
                if not t.done():
                    t.cancel()
                    with contextlib.suppress(BaseException):
                        await t
            release()
            if gcode is not None:       # a failed or cancelled job leaves no half file (add_file moved a good one)
                gcode.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)
            self.marker_path.unlink(missing_ok=True)
            memguard.release()   # large models / G-code leave pages behind – give them back before the next job

    async def _github_start(self, job: SliceJob) -> GitHub:
        gh = GitHub(self.ob, self.settings)
        branch, _ = await gh.verify()
        await gh.ensure_jobs_branch(branch)
        await gh.dispatch(job.id, branch)
        return gh

    async def _github_download(self, gh: GitHub, job: SliceJob, run: dict, work: Path, gcode: Path) -> dict | None:
        """result.gcode from the jobs branch, else from the run's artifact (then with the artifact's result.json)."""
        if await gh.raw_to_file(job.id, "result.gcode", gcode):
            return None
        art_info, art_gcode = await gh.artifact(int(run.get("id") or 0), job.id, work)
        if art_gcode is None:
            raise cloud_failed("Der G-Code ist auf GitHub nicht abrufbar." + (f"\n{job.run_url}" if job.run_url else ""))
        shutil.move(str(art_gcode), str(gcode))
        return art_info

    def _finish(self, job: SliceJob, state: str, text: str) -> None:
        job.state, job.text_override = state, text
        job.finished_at = time.time()
        self.emit(job)

    def _touching(self, it: dict, s: dict) -> list[int] | None:
        """Heads whose material lies on the plate (first layer): every placed object stands on it; a single STL/OBJ
        prints with its head; a multi-part 3MF is measured part by part. None = not known (all used heads count)."""
        if s.get("placement"):
            return sorted({o["head"] for o in s["placement"]})
        if it["format"] in ("stl", "obj"):
            return [s["head"]]
        try:
            ext = touching_extruders(self.library.path_of(it))
        except Exception:  # noqa: BLE001 – an unreadable project just counts every head
            return None
        if not ext:
            return None
        fmap = s.get("filamentMap") or list(range(len(s["filaments"])))
        return sorted({fmap[e - 1] if 0 < e <= len(fmap) else e - 1 for e in ext})

    async def _model_file(self, it: dict, s: dict, work: Path) -> tuple[Path, str]:
        src = self.library.path_of(it)
        if s.get("colorChanges"):
            # cut at the change heights, every slice a part with its own head (meshcut.color_layers)
            out = work / "model.3mf"
            params = work / "layers.json"
            one = (s.get("placement") or [None])[0]
            cx, cy = orcajob.BED[s["printerModel"]]
            params.write_text(json.dumps({
                "input": str(src), "format": it["format"], "output": str(out), "name": it["name"],
                "matrix": one["matrix"] if one else None, "center": [one["x"], one["y"]] if one else [cx / 2, cy / 2],
                "head": one["head"] if one else s["head"], "changes": s["colorChanges"]}, ensure_ascii=False))
            await childproc.run("meshcut", "cloud.meshcut", [str(params)], timeout=900)
            return out, "model.3mf"
        if s.get("placement"):
            # Objects placed on the page: one 3MF with every object where the user put it (no arranging).
            out = work / "model.3mf"
            params = work / "mesh.json"
            objs = []
            for o in s["placement"]:
                item = self.library.get(o["itemId"])
                objs.append({"input": str(self.library.path_of(item)), "format": item["format"], "head": o["head"],
                             "center": [o["x"], o["y"]], "name": item["name"], "matrix": o["matrix"]})
            params.write_text(json.dumps({"output": str(out), "objects": objs}, ensure_ascii=False))
            await childproc.run("mesh3mf", "cloud.mesh3mf", [str(params)], timeout=900)
            return out, "model.3mf"
        if it["format"] == "3mf":
            if s.get("filamentMap"):
                # Colours moved to other heads: the parts' extruder numbers in model_settings.config are rewritten.
                out = work / "model.3mf"
                await asyncio.to_thread(remap_extruders, src, out, s["filamentMap"])
                return out, "model.3mf"
            return src, "model.3mf"
        if s["head"] == 0 and it["size"] <= RAW_MESH_MAX:
            return src, f"model.{it['format']}"
        # Large STL/OBJ (often ASCII from CAD tools): as a zip-compressed 3MF – GitHub refuses big blobs (HTTP 422).
        out = work / "model.3mf"
        params = work / "mesh.json"
        cx, cy = orcajob.BED[s["printerModel"]]
        params.write_text(json.dumps({"input": str(src), "format": it["format"], "output": str(out), "head": s["head"],
                                      "center": [cx / 2, cy / 2], "name": it["name"]}, ensure_ascii=False))
        await childproc.run("mesh3mf", "cloud.mesh3mf", [str(params)], timeout=600)
        return out, "model.3mf"

    async def _wait(self, gh: GitHub, job: SliceJob) -> dict:
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(self.poll_interval)
            try:
                run = await gh.find_run(job.id)
            except ApiError as e:   # one failed lookup (network, rate limit) must not kill the job
                log.warning("Cloud-Lauf nicht abfragbar: %s", e.message)
                continue
            if run is None:
                continue
            if isinstance(run.get("html_url"), str):
                job.run_url = run["html_url"]
            status = run.get("status")
            if status == "completed":
                return run
            self._set(job, "slicing" if status == "in_progress" else "queued")
        raise ApiError(504, "timeout", "Der Cloud-Slicer hat nicht rechtzeitig geantwortet.")

    async def cancel(self, jid: str) -> SliceJob:
        job = self.get(jid)
        if job.state in ACTIVE and job.task and not job.task.done():
            job.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job.task
        return job


__all__ = ["JOBS_BRANCH", "SliceManager"]


def remap_extruders(src: Path, out: Path, fmap: list[int]) -> None:
    """Copies a 3MF with every `key="extruder" value="N"` of model_settings.config set to fmap[N-1] + 1."""
    import zipfile

    def sub(m: re.Match) -> bytes:
        n = int(m.group(2))
        return m.group(1) + str(fmap[n - 1] + 1 if 0 < n <= len(fmap) else n).encode() + m.group(3)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename == "Metadata/model_settings.config":
                zout.writestr(info, re.sub(rb'(key="extruder" value=")(\d+)(")', sub, zin.read(info.filename)))
                continue
            # meshes can be >100 MB unpacked (36-part plates): copy in 1 MB chunks, the service is limited to 150 MB
            zi = zipfile.ZipInfo(info.filename, info.date_time)
            zi.compress_type = zipfile.ZIP_DEFLATED   # ZipInfo defaults to STORED – 115 MB raw is too big for GitHub
            with zin.open(info) as fin, zout.open(zi, "w", force_zip64=info.file_size > 0x7FFF0000) as fout:
                shutil.copyfileobj(fin, fout, 1024 * 1024)


def count_tool_changes(path: Path) -> int:
    """Tool changes in a G-code (lines T0…T3 that switch to another head than the one before)."""
    count, cur = 0, None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if len(line) >= 2 and line[0] == "T" and line[1].isdigit():
                t = line.split()[0]
                if t[1:].isdigit():
                    if cur is not None and t != cur:
                        count += 1
                    cur = t
    return count


def touching_extruders(path: Path) -> set[int] | None:
    """Extruders (1-based) of the parts that reach down to the lowest point of a 3MF – read line by line, so even large
    plates stay within the service's memory. Only plain 3MF files with their meshes in 3D/3dmodel.model and parts in
    Metadata/model_settings.config (OpenSCAD, MakerSlice); Bambu/Orca projects with external object files → None."""
    import io
    import zipfile
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "Metadata/model_settings.config" not in names or any(n.startswith("3D/Objects/") for n in names):
            return None
        cfg = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
        part_ext = {int(m.group(1)): int(m.group(2)) for m in re.finditer(
            r'<part id="(\d+)"[^>]*>\s*(?:<metadata key="name"[^>]*/>\s*)?<metadata key="extruder" value="(\d+)"', cfg)}
        if not part_ext:
            return None
        mins: dict[int, float] = {}
        cur = None
        with z.open("3D/3dmodel.model") as raw:
            for line in io.TextIOWrapper(raw, encoding="utf-8", errors="replace"):
                if "<object " in line:
                    m = re.search(r'<object id="(\d+)"', line)
                    cur = int(m.group(1)) if m else None
                elif cur is not None and "<vertex " in line:
                    m = re.search(r' z="([-0-9.eE+]+)"', line)
                    if m:
                        zval = float(m.group(1))
                        if zval < mins.get(cur, float("inf")):
                            mins[cur] = zval
    if not mins:
        return None
    low = min(mins.values())
    return {part_ext[o] for o, zmin in mins.items() if o in part_ext and zmin <= low + 0.05} or None


def on_bed(path: Path, bed: tuple[float, float]) -> bool:
    """True when every mesh vertex of a plain 3MF lies on the bed (0…width, 0…depth) – then OrcaSlicer may keep the
    layout. Projects with their own settings (Bambu Studio / Orca) and build transforms are left to Orca (False).
    Read line by line: plates of 100+ MB stay within the service's memory."""
    import io
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "Metadata/project_settings.config" in names or any(n.startswith("3D/Objects/") for n in names):
                return False
            x0 = y0 = float("inf")
            x1 = y1 = float("-inf")
            with z.open("3D/3dmodel.model") as raw:
                for line in io.TextIOWrapper(raw, encoding="utf-8", errors="replace"):
                    if "<vertex " in line:
                        mx = re.search(r' x="([-0-9.eE+]+)"', line)
                        my = re.search(r' y="([-0-9.eE+]+)"', line)
                        if mx and my:
                            x, y = float(mx.group(1)), float(my.group(1))
                            x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
                    elif "<item " in line and "transform=" in line:
                        return False
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        return False
    return x0 >= 0 and y0 >= 0 and x1 <= bed[0] and y1 <= bed[1]
