"""What one piece of every kind on a plate cost (API.md 25.6) – for the report at the end of a print.

A plate with five spinners and six small pendants: "je Teil" as total / 11 says nothing about either. The slicing
machine has written, per object, its filament per head and its share of the print time to the end of the G-code
(tools/cloudslice/gcode_parts.py). Here:

- read(): those lines from the last 256 KB of the library file (one small read, no pass over the G-code on the Pi);
- kinds(): objects → kinds of pieces. An inlay or lettering lying on a larger body with another name belongs to that
  body (the rule of gcodecheck.parts); a prime tower or wind shield is no piece, what it took is shared out; copies
  and numbered objects ("Kugel-Gyro Linse 3") are one kind;
- split(): the print's real cost (cost book entry) shared out – material by each kind's grams per head at that head's
  price, electricity and machine by its share of the time. The kinds add up to the entry's total;
- line(): one line for the report.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import gcodecheck
from .costs import cents, euro

MARK = b"; MakerSlice parts"
ROW = "; MakerSlice part: "
TAIL = 256 * 1024                      # the lines stand in front of the slicer's settings block (about 35 KB)
MAX_OBJECTS = 400
_HEAD = re.compile(r"; MakerSlice parts (\d+): objects=(\d+) other_s=([0-9.]+) other_g=([0-9.,]*)")
_NUMBERED = re.compile(r"(?:[\s_]+\d+)+$")


def _floats(values, n: int | None = None) -> list[float] | None:
    if not isinstance(values, list) or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        return None
    out = [max(0.0, float(v)) for v in values[:16]]
    return out if n is None or len(out) == n else None


def read(path: Path) -> dict | None:
    """{"objects": [{"name", "seconds", "grams": [per file head], "box": (x0, y0, x1, y1) | None}], "other":
    {"seconds", "grams"}} from the end of a G-code; None when it carries no parts (another slicer, an older file) or
    the lines do not fit together."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL))
            tail = f.read()
    except OSError:
        return None
    at = tail.rfind(MARK + b" ")
    if at < 0:
        return None
    text = tail[at:].decode("utf-8", "replace").splitlines()
    m = _HEAD.match(text[0])
    if not m or m.group(1) != "1":
        return None
    count = int(m.group(2))
    try:
        other_g = [max(0.0, float(v)) for v in m.group(4).split(",") if v != ""]
        other_s = max(0.0, float(m.group(3)))
    except ValueError:
        return None
    objects = []
    for line in text[1:]:
        if not line.startswith(ROW):
            break
        try:
            row = json.loads(line[len(ROW):])
        except ValueError:
            return None
        name, secs, grams = row.get("n"), row.get("s"), _floats(row.get("g"))
        if not isinstance(name, str) or not name or not isinstance(secs, (int, float)) or isinstance(secs, bool) \
                or grams is None:
            return None
        box = _floats(row.get("b"), 4)
        objects.append({"name": name[:120], "seconds": max(0.0, float(secs)), "grams": grams,
                        "box": tuple(box) if box and box[2] >= box[0] and box[3] >= box[1] else None})
    if not objects or len(objects) != count or count > MAX_OBJECTS:
        return None
    return {"objects": objects, "other": {"seconds": other_s, "grams": other_g}}


def kind_name(name: str) -> str:
    """„Kugel-Gyro_Linse_3_id_9_copy_0“ → „Kugel-Gyro Linse“: without Klipper's copy mark and without the number of
    the piece, underscores as spaces."""
    base = gcodecheck._COPY.sub("", name)
    plain = _NUMBERED.sub("", base).replace("_", " ")
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain or base.replace("_", " ").strip() or name


def _add(into: list[float], grams: list[float]) -> None:
    into.extend([0.0] * (len(grams) - len(into)))
    for h, g in enumerate(grams):
        into[h] += g


def kinds(stats: dict) -> tuple[list[dict], dict]:
    """([{"name", "count", "seconds", "grams"}] in the order of the plate, {"seconds", "grams"} of everything that is
    no piece). An object without a box (nothing extruded) is nothing."""
    objs = [o for o in stats["objects"] if o["seconds"] > 0 or any(o["grams"])]
    over = {"seconds": float(stats["other"]["seconds"]), "grams": list(stats["other"]["grams"])}
    pieces = []
    for o in objs:
        if gcodecheck.is_helper(o["name"]):
            over["seconds"] += o["seconds"]
            _add(over["grams"], o["grams"])
        else:
            pieces.append({**o, "base": gcodecheck._COPY.sub("", o["name"]), "seconds": o["seconds"], "grams": list(o["grams"])})

    def area(b) -> float:
        return (b[2] - b[0]) * (b[3] - b[1])

    def body_of(i: int) -> int | None:
        o = pieces[i]
        if o["box"] is None:
            return None
        best = None
        for j, p in enumerate(pieces):
            if j == i or p["box"] is None or p["base"] == o["base"]:
                continue
            if (area(p["box"]), -j) > (area(o["box"]), -i) and gcodecheck._overlap(o["box"], p["box"]) >= 0.6:
                if best is None or (area(p["box"]), -j) > (area(pieces[best]["box"]), -best):
                    best = j
        return best
    carrier = [body_of(i) for i in range(len(pieces))]
    for i in range(len(pieces)):
        j, seen = carrier[i], {i}
        while j is not None and carrier[j] is not None and j not in seen:      # an inlay on an inlay: down to the body
            seen.add(j)
            j = carrier[j]
        if j is not None and j != i:
            pieces[j]["seconds"] += pieces[i]["seconds"]
            _add(pieces[j]["grams"], pieces[i]["grams"])
            carrier[i] = j
    out: dict[str, dict] = {}
    for i, o in enumerate(pieces):
        if carrier[i] is not None:
            continue
        k = out.setdefault(kind_name(o["name"]), {"name": kind_name(o["name"]), "count": 0, "seconds": 0.0, "grams": []})
        k["count"] += 1
        k["seconds"] += o["seconds"]
        _add(k["grams"], o["grams"])
    return list(out.values()), over


def split(found: list[dict], over: dict, entry: dict, prices: list[float]) -> list[dict] | None:
    """The cost book entry shared out over the kinds: [{"name", "count", "material", "electricity", "machine", "total",
    "each"}] (euro), the largest total first. prices: euro per kg for each head of the file. None without kinds, a
    total or any time."""
    time_all = sum(k["seconds"] for k in found)
    total = entry.get("total")
    if not found or time_all <= 0 or not isinstance(total, (int, float)) or total <= 0:
        return None
    heads = max([len(k["grams"]) for k in found] + [len(over["grams"])])
    # the money each head's filament cost in this file (objects and waste), scaled to the material the entry booked
    worth = []
    for h in range(heads):
        grams = sum(k["grams"][h] for k in found if h < len(k["grams"])) + (over["grams"][h] if h < len(over["grams"]) else 0.0)
        worth.append(grams / 1000.0 * (prices[h] if h < len(prices) and prices[h] > 0 else 0.0))
    material = float(entry.get("material") or 0.0)
    scale = material / sum(worth) if sum(worth) > 0 else 0.0
    rows = []
    for k in found:
        share = k["seconds"] / time_all
        mat = 0.0
        for h in range(heads):
            of_kinds = sum(q["grams"][h] for q in found if h < len(q["grams"]))
            if of_kinds > 0 and h < len(k["grams"]):
                mat += worth[h] * scale * k["grams"][h] / of_kinds       # the head's waste goes with its filament
        rows.append({"name": k["name"], "count": k["count"], "material": mat,
                     "electricity": float(entry.get("electricity") or 0.0) * share,
                     "machine": float(entry.get("machine") or 0.0) * share})
    # a head that only fed waste (no object used it): its money goes by time, so the kinds still add up
    missing = material - sum(r["material"] for r in rows)
    for r, k in zip(rows, found):
        r["material"] += missing * k["seconds"] / time_all
        r["total"] = r["material"] + r["electricity"] + r["machine"]
        r["each"] = r["total"] / r["count"]
    for r in rows:
        for key in ("material", "electricity", "machine", "total", "each"):
            r[key] = cents(r[key])
    return sorted(rows, key=lambda r: -r["total"])


def line(rows: list[dict] | None, limit: int = 4) -> str | None:
    """„Je Stück: Kugel-Gyro Linse 0,61 € (5×) · ITM Ligand 0,10 € (3×) · und 2 weitere Arten“; None for a plate with
    one kind (the report then says „je Teil“ as before)."""
    if not rows or len(rows) < 2:
        return None
    shown = rows[:limit] if len(rows) > limit + 1 else rows
    bits = [f"{r['name'][:40]} {euro(r['each'])} ({r['count']}×)" for r in shown]
    rest = len(rows) - len(shown)
    if rest:
        bits.append(f"und {rest} weitere Arten")
    return "Je Stück: " + " · ".join(bits)
