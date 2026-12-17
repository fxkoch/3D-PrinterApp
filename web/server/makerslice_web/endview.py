"""The finished print stays in the camera's picture (API.md 22.3).

Snapmaker's end macro PRINT_END (U1 firmware 2.1.2, read from the printer on 2026-12-17) moves the bed to Z 200
whenever the print ended below Z 195 – far below what the camera sees – and only 5 mm further down when the head
already stands at Z 195…265. The file cannot pass a height to the macro, so MakerSlice writes in front of it:

    G91
    G1 Z25 F600      ; the bed goes down 25 mm from the last layer
    G90
    G92 Z200         ; the macro now reads Z 200 and takes its "5 mm further" branch
    PRINT_END

The bed ends 30 mm below the last layer. G92 moves nothing; the macro switches the motors off (M84) right after, and
the next homing of Z (every print start) puts the true height back (gcode_move: base_position on homing).
Why the pretended height cannot lift the bed into the print: every command the macro runs after its own Z move
(INNER_PRINT_END, the filament unload, PARK_EXTRUDER, G0 X5 Y5) also runs at Z 200 after a print of up to 195 mm
without touching it, so none of them goes up by more than a few mm – here there are 30 mm of air.
Only for prints up to MAX_Z: taller ones keep the firmware's own ending (they stand close to the head anyway).
A cancelled print never reaches this block and goes to Z 200 as before.
User wish 17.12.2026: „dass die Platte nicht komplett runter fährt, sodass man den Druck noch sieht am Ende“."""
from __future__ import annotations

import os
from pathlib import Path

MARK = "; MakerSlice endview 1"
LOWER = 25.0          # mm down from the last layer before PRINT_END; the macro adds MACRO_STEP
MACRO_STEP = 5.0
PRETEND_Z = 200.0     # inside the macro's "Z 195…265: 5 mm further" branch
MAX_Z = 160.0         # print height up to which the rule applies (ends at ≤ 190 mm, below the macro's 195)
BLOCK = (f"{MARK}: Bett am Ende nur {LOWER + MACRO_STEP:.0f} mm absenken, der Druck bleibt im Kamerabild\n"
         f"G91\nG1 Z{LOWER:g} F600\nG90\nG92 Z{PRETEND_Z:g}\n")
TIP = f"Am Ende fährt das Bett nur {LOWER + MACRO_STEP:.0f} mm herunter – der fertige Druck bleibt im Kamerabild"


def _scan(path: Path) -> tuple[float | None, int, bool]:
    """(print height from OrcaSlicer's header, lines that are exactly PRINT_END, already done)"""
    height, ends, done = None, 0, False
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as src:
        for n, line in enumerate(src):
            if n < 400 and height is None and line.startswith("; max_z_height:"):
                try:
                    height = float(line.split(":", 1)[1])
                except ValueError:
                    pass
            elif line.startswith(MARK):
                done = True
            elif line.strip() == "PRINT_END":
                ends += 1
    return height, ends, done


def apply(path: Path) -> bool:
    """Writes the block in front of PRINT_END, in place. False: nothing changed (not such a file, too tall, done)."""
    path = Path(path)
    height, ends, done = _scan(path)
    if done or ends != 1 or height is None or not 0 < height <= MAX_Z:
        return False
    tmp = path.with_name(path.name + ".endview")
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as src, \
            open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="") as out:
        for line in src:
            if line.strip() == "PRINT_END":
                out.write(BLOCK)
            out.write(line)
    os.replace(tmp, path)
    return True
