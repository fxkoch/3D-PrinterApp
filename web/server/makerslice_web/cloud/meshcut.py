"""Splits a model that does not fit the printer into pieces (port of the app's MeshCutter.autoSplit): planar cuts
along X, Y and Z, every cut face closed (ear clipping with holes), dowel holes in both halves as negative parts
(OrcaSlicer subtracts them) and printed dowel pins; the pieces are packed onto as many plates as needed, one 3MF per
plate. Never scales. Runs as a child process (childproc.py) with its own memory limit.

Usage: meshcut <params.json>
params: {"input", "format": "stl"|"obj", "matrix": [9] (orientation chosen on the page, optional), "bed": [x, y, z],
         "outDir", "name", "head": 0…3}
  + manual cuts (the page's "Zerschneiden"): "cuts": [{"axis": 0|1|2, "at": mm from the low side}],
    "dowels": true|false, "layFlat": true|false (a piece cut sideways is turned so its cut face lies on the bed)
  {"mode": "bounds", "input", "format", "matrix"?} → {"size": [x, y, z]}
stdout: {"plates": [{"file", "pieces", "pins"}], "pieces": n, "pins": n}"""
from __future__ import annotations

import json
import math
import sys
import zipfile
from pathlib import Path

from ..childproc import rss_guard
from .mesh3mf import CONTENT_TYPES, RELS, _esc, fmt, obj_faces, obj_vertices, stl_triangles

RSS_LIMIT_MB = 110
DOWEL_R = 3.0          # 6 mm dowels
DOWEL_DEPTH = 6.0      # into each half
CLEARANCE = 0.2        # per side
GAP = 8.0              # between pieces on a plate
MAX_LOOP = 3000        # cut outlines are simplified to at most this many points before ear clipping


# --- mesh I/O ---------------------------------------------------------------------------------------------------------

def load(params: dict) -> list[tuple]:
    m = params.get("matrix") or [1, 0, 0, 0, 1, 0, 0, 0, 1]

    def tf(p):
        x, y, z = p
        return (m[0] * x + m[1] * y + m[2] * z, m[3] * x + m[4] * y + m[5] * z, m[6] * x + m[7] * y + m[8] * z)
    tris = []
    src = Path(params["input"])
    if params["format"] == "stl":
        for tri in stl_triangles(src):
            tris.append(tuple(tf(p) for _, p in tri))
            if len(tris) % 100000 == 0:
                rss_guard(RSS_LIMIT_MB)
    else:
        verts = list(obj_vertices(src))
        for a, b, c in obj_faces(src):
            tris.append((tf(verts[a]), tf(verts[b]), tf(verts[c])))
    det = (m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]))
    if det < 0:
        tris = [(a, c, b) for a, b, c in tris]
    return normalized(tris)


def bounds(tris):
    lo = [min(p[k] for t in tris for p in t) for k in range(3)]
    hi = [max(p[k] for t in tris for p in t) for k in range(3)]
    return lo, hi


def normalized(tris):
    lo, _ = bounds(tris)
    return [tuple((p[0] - lo[0], p[1] - lo[1], p[2] - lo[2]) for p in t) for t in tris]


# --- cutting ----------------------------------------------------------------------------------------------------------

def _cross_point(a, b, axis, c):
    # deterministic order so the shared edge of two triangles gives the identical point
    u, v = (a, b) if (a[axis], a) <= (b[axis], b) else (b, a)
    f = (c - u[axis]) / (v[axis] - u[axis])
    return tuple(c if k == axis else u[k] + (v[k] - u[k]) * f for k in range(3))


def split(tris, axis, c, keep_flat=False):
    """Triangles below / above the plane coordinate[axis] = c, plus the cut segments (for the cap). keep_flat: keep
    zero-area triangles – a cap from an earlier cut needs them (collinear ears), else a second cut leaves gaps."""
    lower, upper, segs = [], [], []
    for t in tris:
        above = [p[axis] >= c for p in t]
        n = sum(above)
        if n == 3:
            upper.append(t)
            continue
        if n == 0:
            lower.append(t)
            continue
        lone = above.index(True) if n == 1 else above.index(False)
        a, b, d = t[lone], t[(lone + 1) % 3], t[(lone + 2) % 3]
        ab, ad = _cross_point(a, b, axis, c), _cross_point(a, d, axis, c)
        single, q1, q2 = (a, ab, ad), (ab, b, d), (ab, d, ad)
        if n == 1:
            upper.append(single); lower += [q1, q2]
            segs.append((ab, ad))      # walks the lower part's cap boundary
        else:
            lower.append(single); upper += [q1, q2]
            segs.append((ad, ab))
    if keep_flat:
        return lower, upper, segs
    return [t for t in lower if area3(t) > 1e-12], [t for t in upper if area3(t) > 1e-12], segs


def area3(t):
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = t
    ux, uy, uz, vx, vy, vz = bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az
    return math.sqrt((uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2) / 2


def plane_uv(axis):
    """The two in-plane coordinates of a cut perpendicular to axis, ordered so (u, v, axis) is right-handed."""
    return {0: (1, 2), 1: (2, 0), 2: (0, 1)}[axis]


def loops(segs, axis):
    """Closed outlines (2D, in plane coordinates) from the cut segments."""
    ui, vi = plane_uv(axis)
    # exact coordinates: the cap must use the very points of the cut side walls (no T-junctions, closed mesh)
    key = lambda p: (p[ui], p[vi])
    nxt = {}
    for a, b in segs:
        ka, kb = key(a), key(b)
        if ka != kb:
            nxt.setdefault(ka, []).append(kb)
    out, used = [], set()
    for start in list(nxt):
        for first in nxt[start]:
            if (start, first) in used:
                continue
            loop, cur, prev = [start], first, start
            used.add((start, first))
            while cur != start and len(loop) < 2_000_000:
                loop.append(cur)
                cands = [n for n in nxt.get(cur, []) if (cur, n) not in used]
                if not cands:
                    break
                prev, cur = cur, cands[0]
                used.add((prev, cur))
            if cur == start and len(loop) >= 3:
                out.append(loop)
    return out


def simplify(loop, tol=0.02):
    """Drops nearly collinear points; keeps at most MAX_LOOP points."""
    pts = loop
    while True:
        keep = []
        n = len(pts)
        for i in range(n):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
            if abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) > tol * math.dist(a, c) or n <= 3:
                keep.append(b)
        if len(keep) == len(pts) and len(keep) <= MAX_LOOP:
            return keep
        if len(keep) == len(pts):
            tol *= 2
        pts = keep if len(keep) >= 3 else pts[:3]
        if len(pts) <= 3:
            return pts


def signed_area(poly):
    return sum(poly[i - 1][0] * poly[i][1] - poly[i][0] * poly[i - 1][1] for i in range(len(poly))) / 2


def inside(pt, poly):
    x, y = pt
    c = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i - 1], poly[i]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def regions(polys):
    """[(outer CCW, [holes CW])] by nesting depth."""
    polys = [p for p in polys if abs(signed_area(p)) > 0.01]
    depth = [sum(1 for j, q in enumerate(polys) if j != i and inside(p[0], q)) for i, p in enumerate(polys)]
    out = []
    for i, p in enumerate(polys):
        if depth[i] % 2:
            continue
        outer = p if signed_area(p) > 0 else p[::-1]
        holes = [q if signed_area(q) < 0 else q[::-1] for j, q in enumerate(polys)
                 if depth[j] == depth[i] + 1 and inside(q[0], p)]
        out.append((outer, holes))
    return out


def _seg_cross(p1, p2, q1, q2):
    def o(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1, d2, d3, d4 = o(q1, q2, p1), o(q1, q2, p2), o(p1, p2, q1), o(p1, p2, q2)
    return (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0)


def bridge(outer, holes):
    """One polygon: every hole joined to the outline by a cut from its rightmost point (classic hole bridging)."""
    poly = list(outer)
    for h in sorted(holes, key=lambda h: -max(p[0] for p in h)):
        hi = max(range(len(h)), key=lambda i: h[i][0])
        hp = h[hi]
        edges = [(poly[i - 1], poly[i]) for i in range(len(poly))] + [(h[i - 1], h[i]) for i in range(len(h))]
        best = None
        for j in sorted(range(len(poly)), key=lambda j: math.dist(poly[j], hp)):
            pj = poly[j]
            if all(pj in e or hp in e or not _seg_cross(hp, pj, *e) for e in edges):
                best = j
                break
        if best is None:
            best = min(range(len(poly)), key=lambda j: math.dist(poly[j], hp))
        ring = h[hi:] + h[:hi + 1]
        poly = poly[:best + 1] + ring + [poly[best]] + poly[best + 1:]
    return poly


def earclip(poly):
    """Triangles (index triples) of a simple CCW polygon (bridged holes allowed)."""
    n = len(poly)
    idx = list(range(n))
    out = []

    def convex(a, b, c):
        # collinear points count as (zero-area) ears: removing them keeps the cap edges equal to the cut walls
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) >= -1e-12

    def in_tri(p, a, b, c):
        d1 = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        d2 = (c[0] - b[0]) * (p[1] - b[1]) - (c[1] - b[1]) * (p[0] - b[0])
        d3 = (a[0] - c[0]) * (p[1] - c[1]) - (a[1] - c[1]) * (p[0] - c[0])
        return d1 >= 0 and d2 >= 0 and d3 >= 0
    guard = 0
    i = 0
    while len(idx) > 3 and guard < 4 * n * n + 100:
        guard += 1
        m = len(idx)
        ia, ib, ic = idx[(i - 1) % m], idx[i % m], idx[(i + 1) % m]
        a, b, c = poly[ia], poly[ib], poly[ic]
        if convex(a, b, c) and not any(in_tri(poly[k], a, b, c) for k in idx
                                       if k not in (ia, ib, ic) and poly[k] not in (a, b, c)):
            out.append((ia, ib, ic))
            idx.pop(i % m)
            i = max(0, i - 1)
        else:
            i += 1
            if i > 2 * m:      # no ear found (numerically degenerate): fall back to a fan
                break
    if len(idx) >= 3:
        out += [(idx[0], idx[k], idx[k + 1]) for k in range(1, len(idx) - 1)]
    return out


def cap(polys, axis, c, facing_up):
    """Cap triangles (3D) for the cut outlines; facing_up = normal +axis (lower part) else −axis."""
    ui, vi = plane_uv(axis)
    tris = []
    for outer, holes in regions(polys):
        poly = bridge(outer, holes)
        for a, b, d in earclip(poly):
            pts = []
            for p in (poly[a], poly[b], poly[d]):
                q = [0.0, 0.0, 0.0]
                q[axis], q[ui], q[vi] = c, p[0], p[1]
                pts.append(tuple(q))
            tris.append(tuple(pts) if facing_up else (pts[0], pts[2], pts[1]))
    return tris


def dowel_points(polys):
    """Dowel positions on a cut face (plane coordinates): clear of the edges, count by area like the app."""
    out = []
    for outer, holes in regions(polys):
        area = signed_area(outer) - sum(-signed_area(h) for h in holes)
        if area < 200:
            continue
        count = 1 if area < 700 else 2 if area < 4000 else 3 if area < 12000 else 4
        edges = [(outer[i - 1], outer[i]) for i in range(len(outer))] + \
            [(h[i - 1], h[i]) for h in holes for i in range(len(h))]

        def clearance(p):
            if not inside(p, outer) or any(inside(p, h) for h in holes):
                return -1
            best = 1e9
            for (x1, y1), (x2, y2) in edges:
                dx, dy = x2 - x1, y2 - y1
                L = dx * dx + dy * dy
                t = 0 if L == 0 else max(0, min(1, ((p[0] - x1) * dx + (p[1] - y1) * dy) / L))
                best = min(best, math.hypot(p[0] - x1 - t * dx, p[1] - y1 - t * dy))
            return best
        xs, ys = [p[0] for p in outer], [p[1] for p in outer]
        step = max(2.0, (max(xs) - min(xs) + max(ys) - min(ys)) / 60)
        cands = []
        y = min(ys) + step / 2
        while y < max(ys):
            x = min(xs) + step / 2
            while x < max(xs):
                d = clearance((x, y))
                if d >= DOWEL_R + 2.5:
                    cands.append((d, (x, y)))
                x += step
            y += step
        cands.sort(reverse=True)
        chosen = []
        for _, p in cands:
            if all(math.dist(p, q) >= DOWEL_R * 4 for q in chosen):
                chosen.append(p)
            if len(chosen) == count:
                break
        out += chosen
    return out


def cylinder(axis, center_uv, c, z0, z1, r, seg=32):
    """Closed cylinder along axis from c+z0 to c+z1 (3D triangles)."""
    ui, vi = plane_uv(axis)

    def P(u, v, w):
        q = [0.0, 0.0, 0.0]
        q[ui], q[vi], q[axis] = u, v, w
        return tuple(q)
    cu, cv = center_uv
    ring = [(cu + r * math.cos(2 * math.pi * k / seg), cv + r * math.sin(2 * math.pi * k / seg)) for k in range(seg)]
    b, t = P(cu, cv, c + z0), P(cu, cv, c + z1)
    tris = []
    for k in range(seg):
        (u0, v0), (u1, v1) = ring[k], ring[(k + 1) % seg]
        a0, a1, b0, b1 = P(u0, v0, c + z0), P(u1, v1, c + z0), P(u0, v0, c + z1), P(u1, v1, c + z1)
        tris += [(b, a1, a0), (t, b0, b1), (a0, a1, b1), (a0, b1, b0)]
    return tris


def _cut(part, axis, pos, dowels):
    """One planar cut through one piece: (lower, upper, pins) with closed cut faces and dowel holes in both."""
    plo, phi = bounds(part["tris"])
    lower, upper, segs = split(part["tris"], axis, pos)
    polys = loops(segs, axis)
    lower += cap(polys, axis, pos, True)
    upper += cap(polys, axis, pos, False)
    rss_guard(RSS_LIMIT_MB)
    depth = min(DOWEL_DEPTH, pos - plo[axis] - 1, phi[axis] - pos - 1)
    lh = [h for h in part["holes"] if bounds(h)[1][axis] <= pos + 0.01]
    uh = [h for h in part["holes"] if bounds(h)[1][axis] > pos + 0.01]
    pins = 0
    if dowels and depth >= 3:
        for p in dowel_points(polys):
            lh.append(cylinder(axis, p, pos, -depth, 0.01, DOWEL_R + CLEARANCE))
            uh.append(cylinder(axis, p, pos, -0.01, depth, DOWEL_R + CLEARANCE))
            pins += 1
    faces = part.get("faces", [])
    return ({"tris": lower, "holes": lh, "faces": faces + [(axis, 1)]},
            {"tris": upper, "holes": uh, "faces": faces + [(axis, -1)]}, pins)


def manual_split(tris, cuts, dowels=True):
    """The cuts chosen on the page: [{"axis": 0|1|2, "at": mm from the model's low side}] → (pieces, pins, pin length)."""
    lo, hi = bounds(tris)
    parts = [{"tris": tris, "holes": [], "faces": []}]
    pins = 0
    for c in sorted(cuts, key=lambda c: (int(c["axis"]), float(c["at"]))):
        axis = int(c["axis"])
        pos = lo[axis] + float(c["at"])
        nxt = []
        for part in parts:
            plo, phi = bounds(part["tris"])
            if not plo[axis] + 1 < pos < phi[axis] - 1:
                nxt.append(part)
                continue
            lower, upper, n = _cut(part, axis, pos, dowels)
            nxt += [lower, upper]
            pins += n
        parts = nxt
    return [p for p in parts if p["tris"]], pins, (2 * DOWEL_DEPTH - 0.8)


def _rot(tris, f):
    return [tuple(f(p) for p in t) for t in tris]


def lay_flat(piece):
    """A piece cut sideways (X or Y) is turned so that cut face lies on the bed: a clean, flat joint without supports
    and round dowel holes. A piece that already stands on a horizontal cut face, or was cut only horizontally,
    keeps its orientation (its original bottom is usually made for the bed)."""
    faces = piece.get("faces", [])
    if (2, -1) in faces:
        return piece
    side = next(((a, s) for a, s in faces if a != 2), None)
    if side is None:
        return piece
    f = {(0, 1): lambda p: (p[2], p[1], -p[0]), (0, -1): lambda p: (-p[2], p[1], p[0]),
         (1, 1): lambda p: (p[0], p[2], -p[1]), (1, -1): lambda p: (p[0], -p[2], p[1])}[side]
    return {**piece, "tris": _rot(piece["tris"], f), "holes": [_rot(h, f) for h in piece["holes"]]}


def auto_split(tris, bed):
    """Pieces [{tris, holes: [cylinder tris]}] and the number of dowel pins."""
    usable = (bed[0] - 10, bed[1] - 10, bed[2] - 2)
    lo, hi = bounds(tris)
    parts = [{"tris": tris, "holes": []}]
    pins = 0
    for axis in range(3):
        size = hi[axis] - lo[axis]
        if size <= usable[axis]:
            continue
        count = math.ceil(size / usable[axis])
        for k in range(1, count):
            pos = lo[axis] + size * k / count
            nxt = []
            for part in parts:
                plo, phi = bounds(part["tris"])
                if not plo[axis] + 1 < pos < phi[axis] - 1:
                    nxt.append(part)
                    continue
                lower, upper, segs = split(part["tris"], axis, pos)
                polys = loops(segs, axis)
                lower += cap(polys, axis, pos, True)
                upper += cap(polys, axis, pos, False)
                rss_guard(RSS_LIMIT_MB)
                depth = min(DOWEL_DEPTH, pos - plo[axis] - 1, phi[axis] - pos - 1)
                lh, uh = [h for h in part["holes"] if bounds(h)[1][axis] <= pos + 0.01], \
                    [h for h in part["holes"] if bounds(h)[1][axis] > pos + 0.01]
                if depth >= 3:
                    for p in dowel_points(polys):
                        lh.append(cylinder(axis, p, pos, -depth, 0.01, DOWEL_R + CLEARANCE))
                        uh.append(cylinder(axis, p, pos, -0.01, depth, DOWEL_R + CLEARANCE))
                        pins += 1
                nxt += [{"tris": lower, "holes": lh}, {"tris": upper, "holes": uh}]
            parts = nxt
    return [p for p in parts if p["tris"]], pins, (2 * DOWEL_DEPTH - 0.8)


# --- plates -----------------------------------------------------------------------------------------------------------

def moved(tris, d):
    return [tuple((p[0] + d[0], p[1] + d[1], p[2] + d[2]) for p in t) for t in tris]


def pack(items, bed):
    """Shelf packing onto plates: items [(w, h, payload)] → [[(x, y, payload)]] (lower-left corners)."""
    plates, cur, x, y, row = [], [], 5.0, 5.0, 0.0
    for w, h, payload in sorted(items, key=lambda it: -it[1]):
        if x + w > bed[0] - 5:
            x, y, row = 5.0, y + row + GAP, 0.0
        if y + h > bed[1] - 5:
            plates.append(cur)
            cur, x, y, row = [], 5.0, 5.0, 0.0
        cur.append((x, y, payload))
        x += w + GAP
        row = max(row, h)
    if cur:
        plates.append(cur)
    return plates


def write_3mf(path: Path, objects: list[dict]):
    """objects: [{name, head, parts: [(tris, subtype)]}] – vertices merged per part."""
    res, cfg, build, inst = [], [], [], []
    oid = 1
    for o in objects:
        ids = []
        for part in o["parts"]:
            tris, subtype = part[0], part[1]
            index, verts, faces = {}, [], []
            for t in tris:
                f = []
                for p in t:
                    k = (round(p[0], 5), round(p[1], 5), round(p[2], 5))
                    if k not in index:
                        index[k] = len(verts)
                        verts.append(k)
                    f.append(index[k])
                if len(set(f)) == 3:
                    faces.append(f)
            res.append(f'  <object id="{oid}" type="model">\n   <mesh>\n    <vertices>\n'
                       + "".join(f'     <vertex x="{fmt(x)}" y="{fmt(y)}" z="{fmt(z)}"/>\n' for x, y, z in verts)
                       + "    </vertices>\n    <triangles>\n"
                       + "".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a, b, c in faces)
                       + "    </triangles>\n   </mesh>\n  </object>\n")
            ids.append((oid, subtype, part[2] if len(part) > 2 else None))
            oid += 1
        cid = oid
        oid += 1
        res.append(f'  <object id="{cid}" type="model">\n   <components>\n'
                   + "".join(f'    <component objectid="{i}"/>\n' for i, _, _ in ids) + "   </components>\n  </object>\n")
        build.append(f'  <item objectid="{cid}" printable="1"/>\n')
        n, ext = _esc(o["name"]), int(o["head"]) + 1
        cfg.append(f'  <object id="{cid}">\n    <metadata key="name" value="{n}"/>\n    <metadata key="extruder" value="{ext}"/>\n'
                   + "".join(f'    <part id="{i}" subtype="{st}">\n      <metadata key="name" value="{n}{" Loch" if st != "normal_part" else ""}{f" Kopf {ph + 1}" if ph is not None else ""}"/>\n'
                             f'      <metadata key="extruder" value="{ext if ph is None else int(ph) + 1}"/>\n    </part>\n' for i, st, ph in ids) + "  </object>\n")
        inst.append(f'    <model_instance>\n      <metadata key="object_id" value="{cid}"/>\n      <metadata key="instance_id" value="0"/>\n    </model_instance>\n')
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n <metadata name="Application">MakerSlice</metadata>\n'
             ' <resources>\n' + "".join(res) + ' </resources>\n <build>\n' + "".join(build) + ' </build>\n</model>\n')
    config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "".join(cfg)
              + '  <plate>\n    <metadata key="plater_id" value="1"/>\n' + "".join(inst) + '  </plate>\n</config>\n')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/model_settings.config", config)


def color_layers(params: dict) -> dict:
    """Colour change at heights (app: ColorChangeView): the model cut horizontally at every change, each cut face
    closed, the slices as parts of ONE object with their own head – OrcaSlicer prints them like a multi-part model.
    params: {"input", "format", "matrix"?, "output", "center": [x, y], "name", "head", "changes": [{"z", "head"}]}"""
    tris = load(params)
    if not tris:
        raise ValueError("Das Modell enthält keine Dreiecke.")
    lo, hi = bounds(tris)
    cx, cy = params["center"]
    tris = moved(tris, (cx - (lo[0] + hi[0]) / 2, cy - (lo[1] + hi[1]) / 2, 0))
    head = int(params.get("head", 0))
    parts, rest = [], tris
    for ch in sorted(params.get("changes") or [], key=lambda c: c["z"]):
        z = float(ch["z"])
        if not 0.05 < z < hi[2] - 0.05:
            continue
        lower, upper, segs = split(rest, 2, z, keep_flat=True)
        polys = loops(segs, 2)
        lower += cap(polys, 2, z, True)
        upper += cap(polys, 2, z, False)
        if lower:
            parts.append((lower, "normal_part", head))
        rest, head = upper, int(ch["head"])
        rss_guard(RSS_LIMIT_MB)
    if rest:
        parts.append((rest, "normal_part", head))
    write_3mf(Path(params["output"]), [{"name": str(params.get("name") or "Modell"), "head": parts[0][2], "parts": parts}])
    return {"parts": len(parts), "heads": sorted({p[2] for p in parts})}


def run(params: dict) -> dict:
    if params.get("changes") is not None:
        return color_layers(params)
    tris = load(params)
    if not tris:
        raise ValueError("Das Modell enthält keine Dreiecke.")
    if params.get("mode") == "bounds":
        lo, hi = bounds(tris)
        return {"size": [round(hi[k] - lo[k], 2) for k in range(3)], "triangles": len(tris)}
    bed = params["bed"]
    if params.get("cuts"):
        pieces, pins, pin_len = manual_split(tris, params["cuts"], bool(params.get("dowels", True)))
        if params.get("layFlat", True):
            pieces = [lay_flat(p) for p in pieces]
        for p in pieces:
            lo, hi = bounds(p["tris"])
            if hi[0] - lo[0] > bed[0] - 10 or hi[1] - lo[1] > bed[1] - 10 or hi[2] - lo[2] > bed[2] - 2:
                raise ValueError("Ein Teil ist noch zu groß für das Druckbett – bitte noch einmal schneiden.")
    else:
        pieces, pins, pin_len = auto_split(tris, bed)
    head, name = int(params.get("head", 0)), str(params.get("name") or "Modell")
    items = []
    for i, p in enumerate(pieces):
        lo, hi = bounds(p["tris"])
        items.append((hi[0] - lo[0], hi[1] - lo[1], ("piece", i, lo)))
    for k in range(pins):
        items.append((2 * DOWEL_R, 2 * DOWEL_R, ("pin", k, None)))
    out_dir = Path(params["outDir"])
    result = []
    for n, plate in enumerate(pack(items, bed)):
        objects, np_, npin = [], 0, 0
        for x, y, (kind, i, lo) in plate:
            if kind == "piece":
                d = (x - lo[0], y - lo[1], -lo[2])
                parts = [(moved(pieces[i]["tris"], d), "normal_part")] + [(moved(h, d), "negative_part") for h in pieces[i]["holes"]]
                objects.append({"name": f"{name} – Teil {i + 1}", "head": head, "parts": parts})
                np_ += 1
            else:
                pin = cylinder(2, (x + DOWEL_R, y + DOWEL_R), 0, 0, pin_len, DOWEL_R)
                objects.append({"name": f"{name} – Dübel {i + 1}", "head": head, "parts": [(pin, "normal_part")]})
                npin += 1
        f = out_dir / f"plate{n + 1}.3mf"
        write_3mf(f, objects)
        result.append({"file": str(f), "pieces": np_, "pins": npin})
        rss_guard(RSS_LIMIT_MB)
    return {"plates": result, "pieces": len(pieces), "pins": pins}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: meshcut <params.json>\n")
        return 2
    try:
        result = run(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
    except (ValueError, OSError) as e:
        sys.stderr.write(f"{e}\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
