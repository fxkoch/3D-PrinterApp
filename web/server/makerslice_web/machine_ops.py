"""Filament handling and automatic calibration on Moonraker printers (port of the app's FilamentControlView,
MoonrakerClient.loadSlot/retractSlot/extrude/setACEDrying/measurePressureAdvance and the U1's own calibration macros).

Commands (POST /api/printers/{id}/command, checked in hub._plan):
    extrude      {millimetres: ±10|±50}                 hot nozzle (≥ 170 °C) of the active head, not while printing
    loadHead     {head: 0..3}                           multiACE: ACE_LOAD_HEAD – the printer heats by itself
    unloadHead   {head: 0..3}                           multiACE: ACE_UNLOAD_HEAD
    aceDry       {unit: 0..3, on, temperature?, minutes?}
    calibrate    {steps: [offsets|mesh|pa|shaper], bedTemperature, confirm: true}   Snapmaker U1 only

Everything that moves filament or heats is refused during a print and while multiACE swaps by itself."""
from __future__ import annotations

from typing import Callable

from .errors import ApiError, invalid

MIN_NOZZLE = 170.0
EXTRUDE_STEPS = (10, 50, -10, -50)
ACE_TIMEOUT = 1800.0
CALIBRATE_TIMEOUT = 4 * 3600.0
LONG = {"loadHead": ACE_TIMEOUT, "unloadHead": ACE_TIMEOUT, "aceDry": 60.0, "calibrate": CALIBRATE_TIMEOUT}
COMMANDS = ("extrude", "loadHead", "unloadHead", "aceDry", "calibrate", "chamber")
CAL_STEPS = {
    "offsets": "Düsenversatz der Köpfe messen (ohne Druckplatte)",
    "mesh": "Druckbett vermessen",
    "pa": "Pressure Advance je Kopf messen",
    "shaper": "Resonanz messen (Input Shaping)",
}
CAL_ORDER = ("offsets", "mesh", "pa", "shaper")
BED_TEMPS = (55, 70, 100)


def capabilities(conn, status) -> dict:
    """Added to the driver's capabilities for the web page."""
    moon = conn.kind == "moonraker"
    ace = moon and status is not None and status.ace is not None
    u1 = moon and conn.model == "snapmakerU1"     # the steps are U1 macros (a Kobra S1 on Rinkhals gets none)
    return {"filament": {"extrude": moon, "aceLoad": ace, "aceDry": ace} if moon else None,
            "autoCalibrate": u1,
            "calibrationSteps": [{"id": k, "name": CAL_STEPS[k]} for k in CAL_ORDER if k != "pa" or ace] if u1 else []}


def dry_max(box) -> int:
    """Highest drying temperature of an ACE box: 65 °C on the ACE 2 Pro (kind v2/ace2k), else 55 °C."""
    return 65 if box is not None and (box.kind or "").lower() in ("v2", "ace2k") else 55


def _int(body: dict, key: str, lo: int, hi: int, message: str) -> int:
    v = body.get(key)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise invalid(message, key)
    return v


def _not_now(message: str) -> ApiError:
    return ApiError(409, "not_allowed_now", message)


def _unsupported(message: str) -> ApiError:
    return ApiError(409, "unsupported", message)


def plan(rt, body: dict) -> tuple[str, str, Callable]:
    cmd = body["command"]
    s = rt.status
    caps = capabilities(rt.conn, s)
    if caps["filament"] is None:
        raise _unsupported("Dieser Drucker lässt sich über MakerSlice nicht beim Filament bedienen.")
    # Drying is passive and the ACE dries while it feeds (user OK 16.12.2026: „ACE darf auch während drucken
    # trocknen“) – everything that moves filament or the machine waits for the end of the print.
    if cmd != "aceDry" and (s.is_active or s.state in ("printing", "paused")):
        raise _not_now("Während eines Drucks bewegt MakerSlice kein Filament und kalibriert nicht.")
    if s.ace is not None and s.ace.swapInProgress:
        raise _not_now("multiACE wechselt gerade Filament. Bitte warten, bis der Wechsel fertig ist.")
    driver = rt.driver

    if cmd == "chamber":
        # Snapmaker U1 top cover: preheat the chamber for ASA/ABS (bed 100 °C + cover in preheat mode, inner fan
        # circulates the bed's heat) or switch the cover back to idle and the bed off.
        if rt.conn.model != "snapmakerU1":
            raise _unsupported("Kammer vorheizen gibt es für den Snapmaker U1 mit Haube.")
        on = body.get("on")
        if not isinstance(on, bool):
            raise invalid("Ungültiger Wert.", "on")
        if on:
            return "Kammer vorheizen", "Kammer vorheizen (Bett 100 °C, Haube Vorheizen 50 °C)", \
                lambda d: d.run_gcode("M140 S100\nSET_PURIFIER_MODE MODE=2 DESIRE_TEMP=50 FAN_SPEED=0.6", timeout=30)
        return "Kammer aus", "Kammer vorheizen beendet", \
            lambda d: d.run_gcode("SET_PURIFIER_MODE MODE=0\nM140 S0", timeout=30)

    if cmd == "extrude":
        mm = body.get("millimetres")
        if mm not in EXTRUDE_STEPS or isinstance(mm, bool):
            raise invalid("Erlaubt: 10 oder 50 mm vor oder zurück.", "millimetres")
        head = s.activeTool or 0
        temp = s.tools[head].temperature if 0 <= head < len(s.tools) else 0.0
        if temp < MIN_NOZZLE:
            raise _not_now(f"Die Düse ist mit {int(temp)} °C zu kalt – erst auf mindestens {int(MIN_NOZZLE)} °C heizen.")
        speed = 180 if mm > 0 else 300
        text = f"{abs(mm)} mm {'vorgeschoben' if mm > 0 else 'zurückgezogen'}"
        return "Filament bewegen", text, lambda d: d.run_gcode(f"M83\nG1 E{mm:.1f} F{speed}", timeout=60)

    if cmd in ("loadHead", "unloadHead", "aceDry") and not caps["filament"]["aceLoad"]:
        raise _unsupported("Der ACE ist an diesem Drucker nicht über multiACE eingerichtet.")

    if cmd == "loadHead":
        head = _int(body, "head", 0, 3, "Ungültiger Druckkopf.")
        return (f"Kopf {head + 1} laden", f"Kopf {head + 1} aus dem ACE geladen",
                lambda d: d.run_gcode(f"ACE_LOAD_HEAD HEAD={head}", timeout=ACE_TIMEOUT))
    if cmd == "unloadHead":
        head = _int(body, "head", 0, 3, "Ungültiger Druckkopf.")
        return (f"Kopf {head + 1} entladen", f"Kopf {head + 1} zurück in den ACE gezogen",
                lambda d: d.run_gcode(f"ACE_UNLOAD_HEAD HEAD={head}", timeout=ACE_TIMEOUT))
    if cmd == "aceDry":
        unit = _int(body, "unit", 0, 3, "Ungültige ACE-Box.")
        on = body.get("on")
        if not isinstance(on, bool):
            raise invalid("Ungültiger Wert.", "on")
        if not on:
            return "Trocknen aus", f"ACE {unit + 1}: Trocknen beendet", \
                lambda d: d.run_gcode(f"ACE_STOP_DRYING ACE={unit}", timeout=60)
        top = dry_max(next((u for u in s.ace.units if u.index == unit), None))
        temp = _int({"t": body.get("temperature", min(45, top))}, "t", 30, top, f"Erlaubt: 30–{top} °C.")
        minutes = _int({"m": body.get("minutes", 240)}, "m", 30, 720, "Erlaubt: 30–720 Minuten.")
        return "Trocknen", f"ACE {unit + 1}: Trocknen {temp} °C, {minutes} min", \
            lambda d: d.run_gcode(f"ACE_DRY ACE={unit} TEMP={temp} DURATION={minutes}", timeout=60)

    # calibrate
    if not caps["autoCalibrate"]:
        raise _unsupported("Die automatische Kalibrierung gibt es für den Snapmaker U1.")
    if body.get("confirm") is not True:
        raise ApiError(400, "confirm_required", "Bitte zuerst bestätigen.")
    steps = body.get("steps")
    allowed = {x["id"] for x in caps["calibrationSteps"]}
    if not isinstance(steps, list) or not steps or any(x not in allowed for x in steps):
        raise invalid("Bitte mindestens einen Schritt wählen.", "steps")
    steps = [k for k in CAL_ORDER if k in steps]
    if "offsets" in steps and ("mesh" in steps or "pa" in steps):
        # The U1 measures nozzle offsets WITHOUT the build plate (it probes into the hole at x13 y233);
        # the bed mesh and pressure advance need the plate. Two separate runs.
        raise invalid("Düsenversatz misst der U1 ohne Druckplatte und am besten mit leeren Köpfen; Bett braucht die "
                      "Platte, Pressure Advance geladene Köpfe – bitte getrennt starten.", "steps")
    bed = body.get("bedTemperature", 55)
    if bed not in BED_TEMPS or isinstance(bed, bool):
        raise invalid("Erlaubt: 55, 70 oder 100 °C.", "bedTemperature")
    # Soft TPU/PEBA has no machine PA measurement on the U1 – skip those heads.
    heads = [i for i, h in enumerate(s.ace.headSlots if s.ace else []) if h is not None and h.present
             and not (h.material or "").upper().startswith(("TPU", "PEBA"))][:4]
    if "pa" in steps and not heads:
        raise _not_now("Für Pressure Advance muss mindestens ein Kopf Filament (nicht TPU) geladen haben.")
    tools = max(1, len(s.tools))
    return "Kalibrieren", "Automatische Kalibrierung: " + ", ".join(CAL_STEPS[k] for k in steps), \
        lambda d: _calibrate(rt, d, steps, bed, heads, tools)


async def _calibrate(rt, d, steps: list[str], bed: int, heads: list[int], tools: int) -> None:
    script: list[tuple[str, str, float]] = [("Referenzfahrt", "G28", 300)]
    if "offsets" in steps:
        # As the display does it: plate must be off, every nozzle heated, purged/brushed clean and cooled, then
        # probed (XYZ_OFFSET_CALIBRATE_ALL saves the result), finally heaters off and Z up.
        script.append(("Prüfen, ob die Druckplatte abgenommen ist", "DETECT_BED_PLATE PRESENCE=0", 120))
        script.append(("Düsen vorheizen", "_EXTRUDER_OFFSET_ACTION_PREHEAT", 600))
        for t in range(tools):
            script.append((f"Düse {t + 1} reinigen", f"_EXTRUDER_OFFSET_ACTION_HEAT_T{t} HEAT_TEMP=200\n"
                           f"_EXTRUDER_OFFSET_ACTION_AUTO_CLEAN_T{t}\n_EXTRUDER_OFFSET_ACTION_WAIT_COOL_T{t} TEMP=140", 900))
        script.append((CAL_STEPS["offsets"], "XYZ_OFFSET_CALIBRATE_ALL", ACE_TIMEOUT))
        script.append(("Abschluss", "_EXTRUDER_OFFSET_ACTION_EXIT", 120))
    if "mesh" in steps:
        script.append(("Prüfen, ob die Druckplatte liegt", "DETECT_BED_PLATE", 120))
        script.append((f"{CAL_STEPS['mesh']} (Bett {bed} °C)", f"AUTO_BED_MESH_CALIBRATE TEMP={bed}",
                       ACE_TIMEOUT))
        script.append(("Bettprofil sichern", "BED_MESH_PROFILE SAVE=default", 30))
    if "pa" in steps:
        for h in heads:
            script.append((f"Pressure Advance Kopf {h + 1}", f"ACE_PA_CALIBRATE HEAD={h} FORCE=1", ACE_TIMEOUT))
    if "shaper" in steps:
        script.append((CAL_STEPS["shaper"], "SHAPER_CALIBRATE", ACE_TIMEOUT))   # U1 macro saves itself (RESTART=0)
    if "mesh" in steps:
        script.append(("Werte speichern", "SAVE_CONFIG RESTART=0", 60))
    try:
        for i, (label, gcode, timeout) in enumerate(script, 1):
            rt.busy = f"Kalibrieren {i}/{len(script)}: {label}"
            rt.emit()
            await d.run_gcode(gcode, timeout=timeout)
        measured = getattr(getattr(rt, "hub", None), "offsets_measured", None)
        if "offsets" in steps and measured:
            measured(rt.conn.id)
    finally:
        rt.busy = "Kalibrieren: Heizungen aus"
        rt.emit()
        try:
            await d.run_gcode("M140 S0\n" + "\n".join(f"M104 T{t} S0" for t in range(tools)), timeout=30)
        except Exception:  # noqa: BLE001 – the original error matters more
            pass
