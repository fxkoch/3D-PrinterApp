"""Filament calibration on the website (port of the app's CalibrationOverviewView): print a test (temperature, flow,
pressure advance, max flow) through the cloud slicer, pick the best step, the value is saved per printer + material
and used by every later web slice (cloud/jobs.py → orcajob.manifest filament overrides).

Routes (members too – it is printing, not managing):
    GET    /api/calibration                         kinds, saved values, printed tests waiting for a result
    POST   /api/calibration/start                   {printerModel, printerId?, head, material, color, kind} → {job, test}
    POST   /api/calibration/result                  {testId, step} → saved value
    DELETE /api/calibration/{printer}/{material}/{kind}"""
from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time

from aiohttp import web

from ..errors import ApiError, invalid
from ..features import json_body
from . import plans
from .store import CalibrationStore

STORE = web.AppKey("calibration_store", CalibrationStore)


def _public(st: CalibrationStore) -> dict:
    return {"kinds": [{"id": k, "name": plans.NAMES[k], "summary": plans.SUMMARY[k], "effort": plans.EFFORT[k]}
                      for k in plans.KINDS],
            "results": st.results, "pending": st.pending}


async def get_all(request: web.Request) -> web.Response:
    return web.json_response(_public(request.app[STORE]))


async def start(request: web.Request) -> web.Response:
    from ..cloud import SLICES
    from ..library import LIBRARY
    body = await json_body(request)
    kind, material = body.get("kind"), body.get("material")
    if kind not in plans.KINDS:
        raise invalid("Unbekannter Test.", "kind")
    if not isinstance(material, str) or not material:
        raise invalid("Bitte ein Material wählen.", "material")
    st: CalibrationStore = request.app[STORE]
    printer = body.get("printerModel")
    saved = st.get(printer if isinstance(printer, str) else "", material)
    p = plans.plan(kind, material, flow_ratio=saved.get("flow", 1.0), pressure_advance=saved.get("pressureAdvance"))
    library = request.app[LIBRARY]
    tmp = library.incoming(".stl")
    await asyncio.to_thread(tmp.write_bytes, p["mesh"])
    label = f"{p['name']} {p['material']}"
    item = await library.add_file(tmp, name=label, file_name=f"{p['name']}-{p['material']}.stl".replace(" ", "-"),
                                  source="upload")
    slice_body = {"itemId": item["id"], "printerModel": printer, "printerId": body.get("printerId"),
                  "head": body.get("head", 0), "quality": "standard", "wallLoops": 2, "infillDensity": 15,
                  "infillPattern": "grid", "support": "off", "brim": True, "plateType": "Textured PEI Plate",
                  "filaments": [{"type": plans.material_key(material), "color": body.get("color") or "#FFFFFF"}] * 4}
    try:
        job = await request.app[SLICES].start(slice_body, calib=p)
    except BaseException:
        # slicer busy, not set up, wrong printer …: the test model would stay in the library unused (review 06.12.)
        with contextlib.suppress(Exception):
            library.delete(item["id"])
        raise
    test = {"id": "c" + secrets.token_hex(6), "kind": kind, "material": p["material"], "printerModel": printer,
            "head": slice_body["head"], "steps": p["steps"], "note": p["note"], "name": label, "jobId": job.id,
            "at": int(time.time())}
    await asyncio.to_thread(st.add_pending, test)
    return web.json_response({"job": job.to_json(), "test": test}, status=201)


async def result(request: web.Request) -> web.Response:
    body = await json_body(request)
    st: CalibrationStore = request.app[STORE]
    tid, step = body.get("testId"), body.get("step")
    test = next((t for t in st.pending if t["id"] == tid), None)
    if test is None:
        raise ApiError(404, "not_found", "Diesen Testdruck gibt es nicht mehr.")
    chosen = next((s for s in test["steps"] if s["index"] == step), None) if isinstance(step, int) else None
    if chosen is None:
        raise invalid("Bitte eine Stufe wählen.", "step")
    await asyncio.to_thread(st.put, test["printerModel"], test["material"], test["kind"], chosen["value"])
    await asyncio.to_thread(st.take_pending, tid)
    return web.json_response({"saved": {"kind": test["kind"], "material": test["material"], "value": chosen["value"],
                                        "label": chosen["label"]}, **_public(st)})


# Plausible ranges for values set by hand (problem helper: "Düse 5 °C kühler", "max. Fluss senken").
VALUE_RANGES = {"temperature": (170, 320), "flow": (0.8, 1.2), "pressureAdvance": (0, 0.2), "retraction": (0, 6),
                "maxFlow": (1, 40)}


async def set_value(request: web.Request) -> web.Response:
    """A filament value for a printer model and material, stored like a calibration result (API.md 17)."""
    body = await json_body(request)
    st: CalibrationStore = request.app[STORE]
    kind, printer, material, value = body.get("kind"), body.get("printerModel"), body.get("material"), body.get("value")
    if kind not in VALUE_RANGES:
        raise invalid("Unbekannter Wert.", "kind")
    if not isinstance(printer, str) or not re.fullmatch(r"[A-Za-z0-9]{1,40}", printer):
        raise invalid("Unbekannter Drucker.", "printerModel")
    if not isinstance(material, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,20}", material):
        raise invalid("Unbekanntes Material.", "material")
    lo, hi = VALUE_RANGES[kind]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise invalid(f"Wert außerhalb {lo}–{hi}.", "value")
    await asyncio.to_thread(st.put, printer, material, kind, float(value))
    return web.json_response(_public(st))


async def remove(request: web.Request) -> web.Response:
    st: CalibrationStore = request.app[STORE]
    m = request.match_info
    if m["kind"] not in plans.KINDS:
        raise invalid("Unbekannter Test.", "kind")
    await asyncio.to_thread(st.remove, m["printer"], m["material"], m["kind"])
    return web.json_response(_public(st))


async def discard(request: web.Request) -> web.Response:
    st: CalibrationStore = request.app[STORE]
    await asyncio.to_thread(st.take_pending, request.match_info["tid"])
    return web.json_response(_public(st))


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/calibration", get_all)
    r.add_post("/api/calibration/start", start)
    r.add_post("/api/calibration/result", result)
    r.add_post("/api/calibration/value", set_value)
    r.add_delete("/api/calibration/tests/{tid:c[0-9a-f]{12}}", discard)
    r.add_delete("/api/calibration/{printer:[A-Za-z0-9]{1,40}}/{material:[A-Za-z0-9-]{1,20}}/{kind:[A-Za-z]{1,30}}", remove)


async def service(app: web.Application):
    from ..app import CONFIG
    from ..cloud import SLICES
    st = CalibrationStore(app[CONFIG].state_dir)
    await asyncio.to_thread(st.load)
    app[STORE] = st
    app[SLICES].calibration = st
    yield
