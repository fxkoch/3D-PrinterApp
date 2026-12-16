"""Tested speeds stay tested speeds (API.md 22): the first layer and every visible surface of a print – outer and
overhang walls, bridges, bottom and top surfaces, gap fill, ironing – run at the speed the slicer wrote, whatever tempo
the printer is set to. Quiet mode at night (50 %), "schnell" or a speed chosen by hand only change what nobody sees:
infill, inner walls, the prime tower and every travel (and there the loud fast moves are).

Each such section of an OrcaSlicer G-code is wrapped with Klipper built-ins:

    SAVE_GCODE_STATE NAME=MS_FIX     ; remembers the tempo set right now (50 %, 100 %, 125 % …)
    M220 S101                        ; the section at the slicer's speed – 101 % marks it for MakerSlice
    …
    RESTORE_GCODE_STATE NAME=MS_FIX  ; back to the tempo from before
    G1 F<last feed rate>             ; the feed rate the slicer expects to continue with

On the U1 RESTORE_GCODE_STATE also puts back every fan speed saved with SAVE_GCODE_STATE (Snapmaker's Klipper,
gcode_move.py): the fan commands of the slicer inside a section (overhang fan, fans off at the end of the print) are
written again right after the restore, so the fans end up as the slicer meant.
101 instead of 100 % lets the hub see that a protected section is running (it must not set quiet mode then). Sections
never span a layer change or a head change, so a head change macro always runs at the printer's tempo; a travel longer
than 2 mm inside a section is cut out of it the same way.
User feedback 16.12.2026: „die Einstellungen für Bügeln sollten egal ob leise oder normal identisch sein“, „auch die
erste Schicht sollte immer gleich sein … damit gerade solche heiklen Teile identisch gedruckt werden“."""
from __future__ import annotations

import math
import os
from pathlib import Path

MARK = "; MakerSlice speedlock 3"                  # in the file once: already wrapped (any version)
PERCENT = 101
# Off since 16.12.2026: "Leise" is a tempo limit now (hub.QUIET_STRATEGY "limit"), which leaves every visible feature
# as sliced without touching the G-code – no SAVE/RESTORE that a power-loss resume or the fans could trip over.
# Files wrapped before keep working. Set to True together with QUIET_STRATEGY "percent".
ENABLED = False
# OrcaSlicer feature types that end up visible, plus the whole first layer
PROTECTED = frozenset({"Outer wall", "Overhang wall", "Bridge", "Bottom surface", "Top surface", "Ironing", "Gap infill"})
OPEN = f"SAVE_GCODE_STATE NAME=MS_FIX\nM220 S{PERCENT}\n"
CLOSE = "RESTORE_GCODE_STATE NAME=MS_FIX\n"
TRAVEL_MM = 2.0      # longer moves without extrusion inside a section run at the printer's tempo
TIP = ("Gleiche Qualität leise wie normal: erste Schicht, Außenwände, Brücken, Ober- und Unterseiten und Bügeln laufen "
       "immer mit den getesteten Werten – der Leise-Modus verlangsamt nur Füllung, Innenwände und Fahrwege")


def _feed(line: str) -> str | None:
    if not line.startswith(("G1 ", "G0 ", "G2 ", "G3 ")):
        return None
    for tok in line.split(";", 1)[0].split()[1:]:
        if tok[:1] == "F":
            return tok[1:]
    return None


def apply(path: Path) -> int:
    """Wraps the protected sections in place; returns how many (0: nothing to do, not an Orca G-code or done before)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".speedlock")
    layer, typ, inside, feed, count = 0, None, False, None, 0
    x = y = 0.0
    fans: dict[str, str] = {}             # fan → its last M106/M107 inside the open section (written again after it)

    def close() -> str:
        text = CLOSE + "".join(fans.values()) + (f"G1 F{feed}\n" if feed else "")
        fans.clear()
        return text
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as src:
        head = src.read(4096)
        if "; MakerSlice speedlock" in head:
            return 0
        src.seek(0)
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="") as out:
            out.write(MARK + "\n")
            for line in src:
                s = line.lstrip()
                if s.startswith(";LAYER_CHANGE") or s.startswith("; CONFIG_BLOCK_START") or s.startswith(";TYPE:") \
                        or s.startswith("; EXECUTABLE_BLOCK_END") or (s[:1] == "T" and s[1:2].isdigit()):
                    if s.startswith(";LAYER_CHANGE"):
                        layer, typ = layer + 1, None        # the travel to the next layer is no top surface
                    elif s.startswith(";TYPE:"):
                        typ = s[6:].strip()
                    end = s.startswith(("; CONFIG_BLOCK_START", "; EXECUTABLE_BLOCK_END")) or typ == "Custom"
                    tool = s[:1] == "T"
                    want = not end and not tool and (layer == 1 or typ in PROTECTED)
                    if inside and (not want or tool or s.startswith(";LAYER_CHANGE")):
                        out.write(close())
                        inside = False
                    out.write(line)
                    if want and not inside and layer >= 1:
                        out.write(OPEN)
                        inside, count = True, count + 1
                    continue
                if s.startswith(("G0 ", "G1 ")):
                    nx, ny, has_e, f = x, y, False, None
                    for tok in s.split(";", 1)[0].split()[1:]:
                        c = tok[:1]
                        try:
                            if c == "X":
                                nx = float(tok[1:])
                            elif c == "Y":
                                ny = float(tok[1:])
                        except ValueError:
                            pass
                        if c == "E":
                            has_e = True
                        elif c == "F":
                            f = tok[1:]
                    if inside and not has_e and math.hypot(nx - x, ny - y) > TRAVEL_MM:
                        # a travel is no surface: it follows the printer's tempo (quiet at night), the section goes on
                        out.write(close() + line + OPEN)
                        count += 1
                    else:
                        out.write(line)
                    x, y = nx, ny
                    if f is not None:
                        feed = f
                    continue
                if inside and s.startswith(("M106", "M107")):
                    cmd = s.split(";", 1)[0].strip()
                    fan = next((tok for tok in cmd.split()[1:] if tok[:1] == "P"), "P0")
                    fans[fan] = cmd + "\n"
                f = _feed(s)
                if f is not None:
                    feed = f
                out.write(line)
            if inside:
                out.write(close())
    if not count:
        tmp.unlink(missing_ok=True)
        return 0
    os.replace(tmp, path)
    return count
