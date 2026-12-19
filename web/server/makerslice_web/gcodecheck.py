"""Checks of a sliced G-code before it is printed. stacked(): objects lying on top of each other (Klipper
EXCLUDE_OBJECT_DEFINE outlines). On 2026-12-12 the glow lettering of eight key rings was arranged onto one spot while
the bodies were spread over the plate – eight times the filament piled up there and the head ground the filament.
An inlay exactly over its own body is normal (different names); copies of the same object over each other, or three
and more objects on one spot, are not. "On one spot" means lying on each other: a large object around parts that lie
side by side is no pile (17.12.2026: a thin wind-shield frame around two puzzle pieces raised the warning)."""
from __future__ import annotations

import re

HEAD_BYTES = 8 * 1024 * 1024        # the definitions come right after the start G-code
_DEFINE = re.compile(r"^EXCLUDE_OBJECT_DEFINE\s+NAME=(\S+)(?:\s+CENTER=(\S+))?(?:\s+POLYGON=(\[.*\]))?")
_COPY = re.compile(r"(_id_\d+)?(_copy_\d+)?$")


def objects(lines) -> list[dict]:
    """[{name, base, box: (x0, y0, x1, y1)}] from EXCLUDE_OBJECT_DEFINE lines."""
    out = []
    for line in lines:
        m = _DEFINE.match(line)
        if not m:
            continue
        pts = [(float(x), float(y)) for x, y in re.findall(r"\[\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*\]", m.group(3) or "")]
        if not pts and m.group(2):
            cx, cy = (float(v) for v in m.group(2).split(",")[:2])
            pts = [(cx - 0.5, cy - 0.5), (cx + 0.5, cy + 0.5)]
        if not pts:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        out.append({"name": m.group(1), "base": _COPY.sub("", m.group(1)), "box": (min(xs), min(ys), max(xs), max(ys))})
    return out


def _overlap(a, b) -> float:
    """Shared area of two boxes relative to the smaller one (0…1)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return (w * h) / small if small > 0 else 0.0


def stacked(objs: list[dict], share: float = 0.6) -> list[str]:
    """Plain-language warnings for objects on top of each other (empty when the plate is fine)."""
    n = len(objs)
    if n < 2:
        return []
    near = [[j for j in range(n) if j != i and _overlap(objs[i]["box"], objs[j]["box"]) >= share] for i in range(n)]
    warnings, seen = [], set()
    for i in range(n):
        same = [j for j in near[i] if objs[j]["base"] == objs[i]["base"]]
        # three on one spot: neighbours of i that also lie on each other
        crowd = [j for j in near[i] if any(k != j and k in near[j] for k in near[i])]
        if (same or len(crowd) >= 2) and i not in seen:
            group = sorted({i, *same} if same else {i, *crowd})
            seen.update(group, crowd)            # one warning per spot
            x0, y0, x1, y1 = objs[i]["box"]
            names = sorted({objs[k]["base"] for k in group})
            warnings.append(f"{len(group)} Objekte liegen übereinander bei X {((x0 + x1) / 2):.0f} / Y {((y0 + y1) / 2):.0f} mm "
                            f"({', '.join(names)[:120]}). Vermutlich Einlagen/Schriften, die nicht bei ihren Körpern liegen – "
                            "dort würde sich Filament auftürmen. So nicht drucken: im Slicer die Teile als ein Objekt "
                            "zusammenfassen und neu anordnen.")
    return warnings


# Helper objects a slicer may define next to the parts: they never come off the plate as a piece. A wind shield
# (a thin wall around parts, also Orca's draft shield) is one too – and it is no body for the parts inside it.
_HELPER = re.compile(r"(wipe|prime|purge)[\s_-]*(tower|block)|^(wipe|purge)([\s_-]|$)|wind[\s_-]*(schutz|shield)|"
                     r"draft[\s_-]*shield", re.IGNORECASE)


def is_helper(name: str) -> bool:
    """A prime/wipe tower, purge object or wind shield (by its name) – not a part."""
    return bool(_HELPER.search(name or ""))


def pieces(objs: list[dict], share: float = 0.6) -> list[dict]:
    """The objects that come off the plate as a piece of their own: an object lying mostly on a larger one with another
    name – an inlay or lettering on its body – belongs to that piece; every copy counts; a prime/wipe tower does not.
    The shop (shop/store.py) names their kinds, parts() counts them."""
    objs = [o for o in objs if not is_helper(o["name"])]

    def area(b) -> float:
        return (b[2] - b[0]) * (b[3] - b[1])

    def on_body(i: int, o: dict) -> bool:
        return any(j != i and p["base"] != o["base"] and (area(p["box"]), -j) > (area(o["box"]), -i)
                   and _overlap(o["box"], p["box"]) >= share for j, p in enumerate(objs))
    return [o for i, o in enumerate(objs) if not on_body(i, o)]


def parts(objs: list[dict], share: float = 0.6) -> int:
    """Pieces that come off the plate (cost per part) – see pieces()."""
    return len(pieces(objs, share))


def status_parts(objects: list[dict] | None, excluded: list[str] | None = None) -> int | None:
    """parts() of the running print from Klipper's exclude_object list (PrinterStatus.objects – the G-code's
    EXCLUDE_OBJECT_DEFINE lines: {"name", "polygon", "center"}); objects stopped during the print (excluded) do not
    come off the plate. None without objects."""
    gone = set(excluded or [])
    objs = []
    for o in objects or []:
        name = o.get("name") if isinstance(o, dict) else None
        if not isinstance(name, str) or name in gone:
            continue
        pts = [(p[0], p[1]) for p in (o.get("polygon") or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
        c = o.get("center")
        if not pts and isinstance(c, (list, tuple)) and len(c) >= 2:
            pts = [(c[0] - 0.5, c[1] - 0.5), (c[0] + 0.5, c[1] + 0.5)]
        if not pts:
            pts = [(0.0, 0.0), (0.0, 0.0)]           # no outline: a part of its own (no overlap with anything)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        objs.append({"name": name, "base": _COPY.sub("", name), "box": (min(xs), min(ys), max(xs), max(ys))})
    return parts(objs) or None


def check_file(path) -> list[str]:
    """stacked() for a G-code file, reading only its beginning."""
    return scan_file(path)[0]


def scan_file(path) -> tuple[list[str], int | None]:
    """(stacked() warnings, pieces on the plate – parts(), None without definitions) of a G-code file, reading only its
    beginning once."""
    try:
        with open(path, "rb") as f:
            head = f.read(HEAD_BYTES)
    except OSError:
        return [], None
    objs = objects(head.decode("utf-8", "replace").splitlines())
    return stacked(objs), parts(objs) or None
