"""Filament calibration test prints – port of SliceKit's CalibrationFactory (CalibrationPlan.swift) for cloud slicing.

A plan is: a small test model (binary STL), Orca overrides, the commands that change the value per height (inserted
into the sliced G-code by `insert_layer_gcode`) and the steps the user picks from after printing. The value of the
chosen step is stored per printer + material and applied to every later web slice (see store.py).

Kinds (same values and shapes as the app):
    temperature     7 steps, 5 °C apart, 8 mm each, pillar tower         M104 S…
    flow            9 steps −8 … +8 %, 3 mm each, staircase              M221 S…   (stored: factor, e.g. 0.96)
    pressureAdvance 13 steps 0.000 … 0.060, 2 mm each, hollow tower      SET_PRESSURE_ADVANCE ADVANCE=…
    maxFlow         11 steps 6 … 26 mm³/s, 3 mm each, vase cylinder      M220 S…   (stored: value − 15 %)"""
from __future__ import annotations

import math
import re
import struct

KINDS = ("temperature", "flow", "pressureAdvance", "retraction", "maxFlow")
NAMES = {"temperature": "Temperatur", "flow": "Fluss", "pressureAdvance": "Pressure Advance", "retraction": "Rückzug",
         "maxFlow": "Max. Fluss"}
SUMMARY = {
    "temperature": "Turm mit 7 Temperaturen – die Stufe mit sauberen Brücken, glatten Wänden und ohne Fäden gewinnt.",
    "flow": "Treppe mit 9 Flussstufen – die Stufe mit der glattesten, geschlossenen Oberseite gewinnt.",
    "pressureAdvance": "Hohler Turm mit 13 Stufen – die Stufe mit den schärfsten Ecken ohne Wülste oder Lücken gewinnt.",
    "retraction": "Turm mit zwei Säulen – die kleinste Rückzugslänge ohne Fäden zwischen den Säulen gewinnt.",
    "maxFlow": "Vasen-Zylinder, der immer schneller wird – die höchste Stufe, die noch glatt und geschlossen ist.",
}
EFFORT = {"temperature": "ca. 45 min", "flow": "ca. 35 min", "pressureAdvance": "ca. 25 min", "retraction": "ca. 50 min",
          "maxFlow": "ca. 20 min"}
WARP_PRONE = ("ABS", "ASA", "PC", "PA")
# Typical nozzle temperatures (profile value, min, max) when the printer does not tell more – as in the app's profiles.
MATERIAL_TEMPS = {"PLA": (215, 190, 230), "PETG": (245, 230, 260), "ABS": (255, 240, 270), "ASA": (260, 240, 270),
                  "TPU": (225, 210, 240), "PLA-CF": (220, 200, 240), "PETG-CF": (250, 240, 270), "PA": (270, 250, 290)}
LAYER = 0.2
RETRACT_MARK = 0.8   # retraction length the test is sliced with; rewrite_retractions() changes it per height
LINE = 0.42


def material_key(material: str) -> str:
    m = (material or "PLA").upper().replace(" ", "-")
    if m in MATERIAL_TEMPS:
        return m
    return next((k for k in ("PETG-CF", "PLA-CF", "PETG", "ASA", "ABS", "TPU", "PLA", "PA") if m.startswith(k)), "PLA")


def is_warp_prone(material: str) -> bool:
    return material_key(material).startswith(WARP_PRONE)


# --- meshes ---------------------------------------------------------------------------------------------------------

def _box(x0, y0, z0, x1, y1, z1) -> list[tuple]:
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    out = []
    for q in quads:
        out.append((v[q[0]], v[q[1]], v[q[2]]))
        out.append((v[q[0]], v[q[2]], v[q[3]]))
    return out


def pillar_tower(segments: int, segment: float, base: bool = False) -> list[tuple]:
    """Two pillars with a bridge on top of every segment: shows stringing (gap) and bridging (span).
    base: a 0.6 mm plate under both pillars – ASA/ABS shrink and tear the small pillars off the brim otherwise."""
    gap, pillar, depth = 20.0, 8.0, 10.0
    m = 6.0   # margin of the base plate around the pillars
    tris = _box(-m, -m, 0, 2 * pillar + gap + m, depth + m, 0.6) if base else []
    for i in range(segments):
        z0, z1 = i * segment, (i + 1) * segment
        tris += _box(0, 0, z0, pillar, depth, z1)
        tris += _box(pillar + gap, 0, z0, 2 * pillar + gap, depth, z1)
        tris += _box(pillar, 0, z1 - 1.6, pillar + gap, depth, z1)
    return tris


def staircase(tiers: int, height: float) -> list[tuple]:
    tris = []
    for i in range(tiers):
        size = 44 - 4.0 * i
        o = (44 - size) / 2
        tris += _box(o, o, i * height, o + size, o + size, (i + 1) * height)
    return tris


def hollow_tower(size: float, wall: float, height: float) -> list[tuple]:
    t = wall
    return (_box(0, 0, 0, size, t, height) + _box(0, size - t, 0, size, size, height)
            + _box(0, t, 0, t, size - t, height) + _box(size - t, t, 0, size, size - t, height))


def cylinder(radius: float, height: float, sides: int = 96) -> list[tuple]:
    tris = []
    pts = [(radius * math.cos(2 * math.pi * k / sides), radius * math.sin(2 * math.pi * k / sides)) for k in range(sides)]
    for k in range(sides):
        (ax, ay), (bx, by) = pts[k], pts[(k + 1) % sides]
        tris.append(((0, 0, 0), (bx, by, 0), (ax, ay, 0)))
        tris.append(((0, 0, height), (ax, ay, height), (bx, by, height)))
        tris.append(((ax, ay, 0), (bx, by, 0), (bx, by, height)))
        tris.append(((ax, ay, 0), (bx, by, height), (ax, ay, height)))
    return tris


def stl(tris: list[tuple], name: str = "MakerSlice") -> bytes:
    out = bytearray(name.encode("ascii", "replace")[:80].ljust(80, b" "))
    out += struct.pack("<I", len(tris))
    for a, b, c in tris:
        ux, uy, uz = (b[i] - a[i] for i in range(3))
        vx, vy, vz = (c[i] - a[i] for i in range(3))
        n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
        ln = math.sqrt(sum(x * x for x in n)) or 1.0
        out += struct.pack("<12fH", *(x / ln for x in n), *a, *b, *c, 0)
    return bytes(out)


# --- plans ----------------------------------------------------------------------------------------------------------

def _step(i, value, label, z0, z1) -> dict:
    return {"index": i, "value": value, "label": label, "zFrom": round(z0, 3), "zTo": round(z1, 3)}


def plan(kind: str, material: str, *, flow_ratio: float = 1.0, pressure_advance: float | None = None) -> dict:
    """{kind, name, note, steps, mesh (STL bytes), process, filament, layerGCode [(z, [lines])], footer [lines]}."""
    if kind not in KINDS:
        raise ValueError("kind")
    key = material_key(material)
    nozzle, t_min, t_max = MATERIAL_TEMPS[key]
    process = {"enable_support": "0", "enable_prime_tower": "0", "ironing_type": "no ironing", "spiral_mode": "0",
               "brim_type": "outer_only", "brim_width": "10" if is_warp_prone(key) else "4", "brim_object_gap": "0",
               "layer_height": "0.2", "initial_layer_print_height": "0.2"}
    filament: dict = {}
    layer: list[tuple[float, list[str]]] = []
    footer: list[str] = []

    if kind == "temperature":
        low = t_min - 5 if t_min > 150 else nozzle - 25
        top = min(max(nozzle + 15, low + 30), 300, max(t_max, nozzle))
        temps = [top - 5 * i for i in range(7)]
        seg = 8.0
        steps = [_step(i, float(t), f"{t} °C", i * seg, (i + 1) * seg) for i, t in enumerate(temps)]
        filament.update({"nozzle_temperature": str(temps[0]), "nozzle_temperature_initial_layer": str(temps[0])})
        layer = [(st["zFrom"] - LAYER, [f"M104 S{int(st['value'])}"]) for st in steps[1:]]
        footer = ["M104 S0"]
        mesh, name = pillar_tower(len(steps), seg, base=is_warp_prone(key)), "Temperaturturm"
        note = f"7 Stufen von {temps[0]} °C (unten) bis {temps[6]} °C (oben), alle 8 mm."
    elif kind == "flow":
        deltas = [-0.08, -0.06, -0.04, -0.02, 0, 0.02, 0.04, 0.06, 0.08]
        tier = 3.0
        steps = [_step(i, round(flow_ratio * (1 + d) * 1000) / 1000, f"{d * 100:+.0f} %", i * tier, (i + 1) * tier)
                 for i, d in enumerate(deltas)]
        process.update({"top_shell_layers": "6", "bottom_shell_layers": "4", "sparse_infill_density": "15%", "wall_loops": "2"})
        filament["filament_flow_ratio"] = f"{flow_ratio:g}"   # the base the steps (and the stored value) refer to
        layer = [(0.0 if i == 0 else st["zFrom"] + 0.01, [f"M221 S{round(100 * (1 + deltas[i]))}"]) for i, st in enumerate(steps)]
        footer = ["M221 S100"]
        mesh, name = staircase(len(steps), tier), "Fluss-Treppe"
        note = f"9 Stufen von −8 % (unten) bis +8 % (oben) um den Flussfaktor {flow_ratio:.3f}."
    elif kind == "pressureAdvance":
        values = [i * 0.005 for i in range(13)]
        seg = 2.0
        steps = [_step(i, round(v, 3), f"{v:.3f}", i * seg, (i + 1) * seg) for i, v in enumerate(values)]
        # Walls at the speeds real prints use (profile + material tips): a 120 mm/s tower against 200/300 mm/s prints
        # hid the PA bulges, the picked step came out too low (review 06.12.; the app takes max(profile, 120)).
        process.update({"wall_loops": "2", "top_shell_layers": "0", "bottom_shell_layers": "3", "sparse_infill_density": "0%"})
        filament.update({"slow_down_layer_time": "0", "enable_pressure_advance": "0"})
        layer = [(0.0 if i == 0 else st["zFrom"] + 0.01, [f"SET_PRESSURE_ADVANCE ADVANCE={st['value']:.3f}"])
                 for i, st in enumerate(steps)]
        footer = [f"SET_PRESSURE_ADVANCE ADVANCE={pressure_advance if pressure_advance is not None else 0.02:.3f}"]
        mesh, name = hollow_tower(36, 0.9, seg * len(steps)), "Pressure-Advance-Turm"
        note = "13 Stufen von 0,000 bis 0,060, alle 2 mm Höhe."
    elif kind == "retraction":
        values = [0, 0.2, 0.4, 0.6, 0.8, 1.0] if key.startswith("TPU") else [0.2, 0.4, 0.6, 0.8, 1.0, 1.2, 1.4, 1.6]
        seg = 8.0
        steps = [_step(i, v, f"{v:.1f} mm", i * seg, (i + 1) * seg) for i, v in enumerate(values)]
        # A known retraction length the post-processor can find, no z-hop and no wipe (they hide the stringing).
        filament.update({"filament_retraction_length": f"{RETRACT_MARK}", "filament_z_hop": "0", "filament_wipe": "0"})
        mesh, name = pillar_tower(len(steps), seg, base=is_warp_prone(key)), "Rückzug-Turm"
        note = f"{len(steps)} Stufen von {values[0]:.1f} mm (unten) bis {values[-1]:.1f} mm (oben), alle 8 mm."
    else:  # maxFlow
        targets = [6.0 + 2 * i for i in range(11)]
        seg = 3.0
        base = targets[0] / (LINE * LAYER)
        process.update({"spiral_mode": "1", "bottom_shell_layers": "4", "outer_wall_speed": f"{base:.0f}",
                        "inner_wall_speed": f"{base:.0f}", "outer_wall_line_width": str(LINE)})
        filament.update({"slow_down_layer_time": "0", "filament_max_volumetric_speed": "30"})
        steps = [_step(i, round(t * 0.85, 1), f"{t:.0f} mm³/s", i * seg + 1.0, (i + 1) * seg + 1.0) for i, t in enumerate(targets)]
        layer = [(0.0, ["M220 S100"])] + [(i * seg + 1.0, [f"M220 S{round(t / targets[0] * 100)}"])
                                          for i, t in enumerate(targets) if i > 0]
        footer = ["M220 S100"]
        mesh, name = cylinder(15, seg * len(targets) + 1), "Max-Fluss-Turm"
        note = "11 Stufen von 6 bis 26 mm³/s, alle 3 mm Höhe (Vasenmodus). Gespeichert wird der gewählte Wert minus 15 %."
    retract = [(st["zFrom"], st["value"]) for st in steps] if kind == "retraction" else []
    return {"kind": kind, "name": name, "note": note, "material": key, "steps": steps, "mesh": stl(mesh, name),
            "process": process, "filament": filament, "layerGCode": layer, "footer": footer, "retract": retract}


# OrcaSlicer: ";Z:0.2" (generic printers) or "; Z_HEIGHT: 0.2" (Bambu-style G-code).
Z_RE = re.compile(r"^;\s*(?:Z|Z_HEIGHT):\s*([0-9.]+)\s*$")
END_RE = re.compile(r"^;\s*(MACHINE_END_GCODE_START|EXECUTABLE_BLOCK_END|filament end gcode)", re.I)


def insert_layer_gcode(gcode: str, layer: list[tuple[float, list[str]]], footer: list[str]) -> str:
    """Insert each entry's lines after the first layer-change comment (";Z:<z>", OrcaSlicer) with z >= its height,
    the footer before the printer's end G-code. Raises ValueError when the G-code has no layer comments."""
    pending = sorted(layer, key=lambda e: e[0])
    out: list[str] = []
    seen_layer = False
    footer_done = not footer
    for line in gcode.splitlines():
        if not footer_done and seen_layer and END_RE.match(line):
            out += [f"; MakerSlice Kalibrierung: Ende", *footer]
            footer_done = True
        out.append(line)
        m = Z_RE.match(line)
        if m:
            seen_layer = True
            z = float(m.group(1))
            while pending and z + 1e-6 >= pending[0][0]:
                zz, lines = pending.pop(0)
                out += [f"; MakerSlice Kalibrierung: ab {zz:.2f} mm", *lines]
    if not seen_layer:
        raise ValueError("Der G-Code hat keine Schicht-Kommentare (;Z:).")
    if not footer_done:
        out += ["; MakerSlice Kalibrierung: Ende", *footer]
    return "\n".join(out) + "\n"


E_ONLY_RE = re.compile(r"^G1 E(-?)(\d*\.\d+|\d+)((?: F\d+(?:\.\d+)?)?)\s*(;.*)?$")


def rewrite_retractions(gcode: str, steps: list[tuple[float, float]], mark: float = RETRACT_MARK) -> tuple[str, int]:
    """Retraction test: every pure-E move of exactly ±mark (retract / unretract, sliced without wipe) gets the length
    of the step at the current layer height. Returns (G-code, number of changed moves)."""
    steps = sorted(steps)
    out, changed, value = [], 0, steps[0][1] if steps else mark
    for line in gcode.splitlines():
        m = Z_RE.match(line)
        if m:
            z = float(m.group(1))
            value = next((v for zz, v in reversed(steps) if z + 1e-6 >= zz), value)
        else:
            e = E_ONLY_RE.match(line)
            if e and abs(float(e.group(2)) - mark) < 1e-6:
                if value <= 0:
                    line = "; MakerSlice Kalibrierung: kein Rückzug"
                else:
                    line = f"G1 E{e.group(1)}{value:.2f}{e.group(3)}"
                changed += 1
        out.append(line)
    return "\n".join(out) + "\n", changed
