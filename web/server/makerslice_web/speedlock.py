"""Tested speeds stay tested speeds (API.md 22): the first layer, top surfaces and ironing of a print run at the speed
the slicer wrote, whatever tempo the printer is set to – quiet mode at night (50 %), "schnell" or a speed chosen by
hand only changes the rest of the print.

Each such section of an OrcaSlicer G-code is wrapped with Klipper built-ins:

    SAVE_GCODE_STATE NAME=MS_FIX     ; remembers the tempo set right now (50 %, 100 %, 125 % …)
    M220 S101                        ; the section at the slicer's speed – 101 % marks it for MakerSlice
    …
    RESTORE_GCODE_STATE NAME=MS_FIX  ; back to the tempo from before
    G1 F<last feed rate>             ; the feed rate the slicer expects to continue with

101 instead of 100 % lets the hub see that a protected section is running (it must not set quiet mode then). Sections
never span a layer change or a head change, so a head change macro always runs at the printer's tempo.
User feedback 16.12.2026: „die Einstellungen für Bügeln sollten egal ob leise oder normal identisch sein“."""
from __future__ import annotations

import os
from pathlib import Path

MARK = "; MakerSlice speedlock 1"                  # in the file once: already wrapped
PERCENT = 101
PROTECTED = frozenset({"Top surface", "Ironing"})   # plus the whole first layer
OPEN = f"SAVE_GCODE_STATE NAME=MS_FIX\nM220 S{PERCENT}\n"
CLOSE = "RESTORE_GCODE_STATE NAME=MS_FIX\n"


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
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as src:
        head = src.read(4096)
        if MARK in head:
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
                        out.write(CLOSE + (f"G1 F{feed}\n" if feed else ""))
                        inside = False
                    out.write(line)
                    if want and not inside and layer >= 1:
                        out.write(OPEN)
                        inside, count = True, count + 1
                    continue
                f = _feed(s)
                if f is not None:
                    feed = f
                out.write(line)
            if inside:
                out.write(CLOSE + (f"G1 F{feed}\n" if feed else ""))
    if not count:
        tmp.unlink(missing_ok=True)
        return 0
    os.replace(tmp, path)
    return count
