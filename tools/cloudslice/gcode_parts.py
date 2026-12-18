"""What every object of a sliced plate takes: filament per head and its share of the print time.

One pass over the finished G-code on the machine that slices (a 40 MB file: 2 s on the Mac, 72 s on the Pi – so not
there). The result is written as comment lines in front of the slicer's settings block near the end of the file (so
the estimate and the settings keep their place at the very end, where the printer and the hub look for them); the hub
reads them when the print is over and turns them into the cost per kind of part of the report
(web/server/makerslice_web/partcosts.py, API.md 25.6):

    ; MakerSlice parts 1: objects=13 other_s=412.3 other_g=0,0,1.21,0.38
    ; MakerSlice part: {"n":"Kugel-Gyro_Linse_3_id_9_copy_0","s":3912.4,"g":[0,0,16.86,1.14],"b":[203.5,203.5,266.5,266.5]}

n: the object's name as Klipper knows it (EXCLUDE_OBJECT_START). s: seconds the head works on it (path / feedrate,
without acceleration – a share, not a clock time). g: grams per head (net extrusion: a retraction and its return cancel
out; density and diameter from the slicer's own settings at the end of the file). b: the box of what was extruded.
"other" is everything outside an object: start and end, the prime tower, the way between the objects.

Standard library only: this file is copied next to orca_slice.py on the Mac slicer (install_mac_worker.sh).
"""
from __future__ import annotations

import json
import math
import re
import sys

MARK = "; MakerSlice parts"
ROW = "; MakerSlice part: "
VERSION = 1
MAX_OBJECTS = 400
TAIL = 256 * 1024
BLOCK = b"\n; CONFIG_BLOCK_START"

_NUM = re.compile(rb"([XYZEFPS])(-?\d*\.?\d+)")
_TOOL = re.compile(rb"T(\d{1,2})\s*(?:;.*)?$")
_LIST = re.compile(rb";\s*(filament_density|filament_diameter)\s*=\s*(.+)")


def scan(path: str) -> dict:
    """{"objects": [{"n", "s", "mm": {tool: mm}, "b": [x0, y0, x1, y1] | None}], "other": {"s", "mm"}, "density": [...],
    "diameter": [...]} – objects in the order they first appear."""
    objects: dict[bytes, dict] = {}
    other = {"s": 0.0, "mm": {}, "b": None}
    cur = other
    tool, x, y, z, feed = 0, 0.0, 0.0, 0.0, 1200.0
    absolute_e, last_e = False, 0.0
    lists: dict[str, list[float]] = {}
    with open(path, "rb") as fh:
        for line in fh:
            c = line[:2]
            if c in (b"G1", b"G0", b"G2", b"G3") and line[2:3] in (b" ", b"\t"):
                nx, ny, nz, e = x, y, z, None
                for a, v in _NUM.findall(line.split(b";", 1)[0]):
                    if a == b"X":
                        nx = float(v)
                    elif a == b"Y":
                        ny = float(v)
                    elif a == b"Z":
                        nz = float(v)
                    elif a == b"E":
                        e = float(v)
                    elif a == b"F":
                        feed = float(v)
                d = math.sqrt((nx - x) ** 2 + (ny - y) ** 2 + (nz - z) ** 2)
                if e is not None:
                    if absolute_e:
                        e, last_e = e - last_e, e
                    mm = cur["mm"]
                    mm[tool] = mm.get(tool, 0.0) + e
                    if d == 0.0:
                        d = abs(e)                        # a retraction or its return: the filament's own way
                    elif e > 0.0:
                        b = cur["b"]
                        if b is None:
                            cur["b"] = [min(x, nx), min(y, ny), max(x, nx), max(y, ny)]
                        else:
                            if nx < b[0] or x < b[0]:
                                b[0] = min(x, nx)
                            if ny < b[1] or y < b[1]:
                                b[1] = min(y, ny)
                            if nx > b[2] or x > b[2]:
                                b[2] = max(x, nx)
                            if ny > b[3] or y > b[3]:
                                b[3] = max(y, ny)
                if feed > 0.0:
                    cur["s"] += d / feed * 60.0
                x, y, z = nx, ny, nz
            elif c == b"EX":
                if line.startswith(b"EXCLUDE_OBJECT_START"):
                    name = line.split(b"NAME=", 1)[-1].split(b";", 1)[0].strip()
                    cur = objects.get(name)
                    if cur is None:
                        cur = objects[name] = {"s": 0.0, "mm": {}, "b": None}
                elif line.startswith(b"EXCLUDE_OBJECT_END"):
                    cur = other
            elif c[:1] == b"T":
                m = _TOOL.match(line.strip())
                if m:
                    tool = int(m.group(1))
            elif c == b"G9":
                if line.startswith(b"G92") and b"E" in line.split(b";", 1)[0]:
                    m = re.search(rb"E(-?\d*\.?\d+)", line)
                    last_e = float(m.group(1)) if m else 0.0
            elif c == b"G4":
                for a, v in _NUM.findall(line.split(b";", 1)[0]):
                    if a == b"P":
                        cur["s"] += float(v) / 1000.0
                    elif a == b"S":
                        cur["s"] += float(v)
            elif c == b"M8":
                if line.startswith(b"M82"):
                    absolute_e = True
                elif line.startswith(b"M83"):
                    absolute_e = False
            elif c == b"; ":
                m = _LIST.match(line)
                if m:
                    try:
                        lists[m.group(1).decode()] = [float(v) for v in m.group(2).decode().strip().split(",")]
                    except ValueError:
                        pass
    return {"objects": [{"n": k.decode("utf-8", "replace"), **v} for k, v in objects.items()], "other": other,
            "density": lists.get("filament_density") or [], "diameter": lists.get("filament_diameter") or []}


def grams(mm: dict, density: list[float], diameter: list[float]) -> list[float]:
    """Grams per head from the net millimetres of filament; without a density for a head 1.24 g/cm³ and 1.75 mm."""
    n = (max(mm) + 1) if mm else 0
    out = []
    for t in range(min(n, 16)):
        d = diameter[t] if t < len(diameter) and diameter[t] > 0 else 1.75
        rho = density[t] if t < len(density) and density[t] > 0 else 1.24
        out.append(round(max(0.0, mm.get(t, 0.0)) * math.pi * (d / 2) ** 2 * rho / 1000.0, 2))
    return out


def lines(stats: dict) -> list[str]:
    """The comment lines for the end of the file; [] when the plate has no objects (or far too many)."""
    objs = stats["objects"]
    if not objs or len(objs) > MAX_OBJECTS:
        return []
    den, dia = stats["density"], stats["diameter"]
    heads = max([len(grams(o["mm"], den, dia)) for o in objs] + [len(grams(stats["other"]["mm"], den, dia))])

    def padded(mm: dict) -> list[float]:
        g = grams(mm, den, dia)
        return g + [0.0] * (heads - len(g))
    other = stats["other"]
    out = [f"{MARK} {VERSION}: objects={len(objs)} other_s={other['s']:.1f} other_g={','.join(f'{g:g}' for g in padded(other['mm']))}"]
    for o in objs:
        row = {"n": o["n"][:120], "s": round(o["s"], 1), "g": padded(o["mm"])}
        if o["b"] is not None:
            row["b"] = [round(v, 1) for v in o["b"]]
        out.append(ROW + json.dumps(row, ensure_ascii=True, separators=(",", ":")))
    return out


def has(path: str) -> bool:
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - TAIL))
        return MARK.encode() in fh.read()


def add(path: str) -> int:
    """Writes the lines into the G-code (once): in front of the slicer's settings block, at the end of a file without
    one. Returns the number of objects written, 0 when there was nothing to do."""
    if has(path):
        return 0
    rows = lines(scan(path))
    if not rows:
        return 0
    text = ("\n".join(rows) + "\n").encode()
    with open(path, "rb+") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        start = max(0, size - TAIL)
        fh.seek(start)
        tail = fh.read()
        at = tail.rfind(BLOCK)
        if at >= 0:
            fh.seek(start + at + 1)                # after the line break in front of the block
            fh.write(text + tail[at + 1:])
        else:
            fh.seek(0, 2)
            if size > 0 and not tail.endswith(b"\n"):
                fh.write(b"\n")
            fh.write(text)
    return len(rows) - 1


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(p, add(p), "Objekte")
