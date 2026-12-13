"""G-code → MSPV v1 preview (API.md 19.2/19.3). Runs as a child process (childproc.run): reads the file line by line
in 1 MB blocks, never as a whole, watches its own RSS (64 MB) and writes the compact binary.

What it keeps: the outer walls of every layer (OrcaSlicer/Bambu Studio/PrusaSlicer/Cura feature markers) as
polylines with the layer's Z, arcs (G2/G3 with I/J) as chords within 0.05 mm, consecutive points merged while the
deviation stays within 0.05 mm. A file without outer-wall markers falls back to all extrusions (flag bit 0); more than
300 000 segments keep every k-th layer only (flag bit 1). Every layer marker yields one layer – also without outer
walls – so the numbers match Klipper's print_stats.info.current_layer.

Usage: python -I -m makerslice_web.preview.parser <params.json>
params: {"input": "<gcode>", "output": "<bin>", "model": "snapmakerU1" | null}; prints a JSON summary."""
from __future__ import annotations

import json
import math
import re
import struct
import sys
from array import array

TOLERANCE = 0.05
MAX_ARC_PIECES = 64
MAX_SEGMENTS = 300_000
MAX_RUN_POINTS = 65_535
MAX_POINTS_WHILE_PARSING = 700_000  # beyond this the layers are thinned while parsing (bounded memory; 1,5 Mio. sprengte 64 MB)
MAX_DROPPED = 32
RSS_LIMIT_MB = 80   # service 46 MB + child 80 MB stays under the 150 MB of netzpi
BLOCK = 1 << 20
FLAG_FALLBACK, FLAG_THINNED = 1, 2

OUTER = frozenset({"outer wall", "overhang wall", "external perimeter", "overhang perimeter", "wall-outer"})
# The visible flat faces (top and bottom surface hatching) – kept too since 2026-12-14, marked in the run table's spare
# byte (kind 1) so the page draws them flat instead of as walls. Older pages ignore the byte.
SURFACE = frozenset({"top surface", "bottom surface", "top solid infill", "bottom solid infill", "skin"})
KIND_WALL, KIND_SURFACE = 0, 1
# Build volume by printer model when the file names none (API.md 19.2).
MODEL_BEDS = {"snapmakerU1": (0.0, 0.0, 270.0, 270.0, 270.0), "kobraS1": (0.0, 0.0, 250.0, 250.0, 250.0),
              "bambuP1S": (0.0, 0.0, 256.0, 256.0, 256.0), "bambuA1": (0.0, 0.0, 256.0, 256.0, 256.0)}
MODEL_NAMES = {"snapmaker u1": "snapmakerU1", "anycubic kobra s1": "kobraS1", "bambu lab p1s": "bambuP1S",
               "bambu lab a1": "bambuA1"}
POINT_RE = re.compile(r"(-?[\d.]+)\s*x\s*(-?[\d.]+)")

# Layer marker styles: "orca" (;LAYER_CHANGE + ;Z:), "bambu" (; CHANGE_LAYER + ; Z_HEIGHT:), "cura" (;LAYER:n).
STYLE_ORCA, STYLE_BAMBU, STYLE_CURA = 1, 2, 3


class Collector:
    """Points, runs and layers while parsing; only floats in typed arrays (8 bytes per point)."""

    def __init__(self) -> None:
        self.xs = array("f")
        self.ys = array("f")
        self.run_start = array("I")   # first point of each run
        self.run_tool = array("B")
        self.run_kind = array("B")
        self.layer_z = array("f")
        self.layer_run = array("I")   # first run of each layer
        self.keep_every = 1
        self.open = False             # a run is being extended
        self.anchor = -1              # index of the last kept point before the candidate
        self.dropped: list[tuple[float, float]] = []

    # --- layers ----------------------------------------------------------------------------------------------------
    def new_layer(self, z: float) -> None:
        self.close_run()
        self.layer_z.append(z)
        self.layer_run.append(len(self.run_start))

    def set_layer_z(self, z: float) -> None:
        if self.layer_z:
            self.layer_z[-1] = z

    @property
    def layer_count(self) -> int:
        return len(self.layer_z)

    def keeping(self) -> bool:
        return (len(self.layer_z) - 1) % self.keep_every == 0

    # --- runs ------------------------------------------------------------------------------------------------------
    def close_run(self) -> None:
        if self.open:
            self.open = False
            if len(self.xs) - self.run_start[-1] < 2:  # a run of one point is no line
                start = self.run_start.pop()
                self.run_tool.pop()
                self.run_kind.pop()
                del self.xs[start:]
                del self.ys[start:]

    def extrude(self, x0: float, y0: float, x1: float, y1: float, tool: int, kind: int = KIND_WALL) -> None:
        """One extruded segment from (x0, y0) to (x1, y1); joins the open run when it continues it."""
        if not self.layer_z or not self.keeping():
            return
        xs, ys = self.xs, self.ys
        if (not self.open or abs(xs[-1] - x0) > 1e-4 or abs(ys[-1] - y0) > 1e-4 or self.run_tool[-1] != tool
                or self.run_kind[-1] != kind):
            self.close_run()
            self.run_start.append(len(xs))
            self.run_tool.append(tool)
            self.run_kind.append(kind)
            xs.append(x0)
            ys.append(y0)
            self.open = True
            self.anchor = -1
            self.dropped = []
        n = len(xs)
        if n - self.run_start[-1] >= 2:
            # Candidate = last point; drop it when it (and all dropped before it) stay within TOLERANCE of anchor→new.
            a = self.anchor if self.anchor >= 0 else n - 2
            ax, ay = xs[a], ys[a]
            cx, cy = xs[n - 1], ys[n - 1]
            if len(self.dropped) < MAX_DROPPED and _near(ax, ay, x1, y1, cx, cy) and \
                    all(_near(ax, ay, x1, y1, px, py) for px, py in self.dropped):
                self.anchor = a
                self.dropped.append((cx, cy))
                xs[n - 1] = x1
                ys[n - 1] = y1
                return
            self.anchor = n - 1
            self.dropped = []
        xs.append(x1)
        ys.append(y1)
        if len(xs) - self.run_start[-1] >= MAX_RUN_POINTS:
            lx, ly = xs[-1], ys[-1]
            self.close_run()
            self.run_start.append(len(xs))
            self.run_tool.append(tool)
            self.run_kind.append(kind)
            xs.append(lx)
            ys.append(ly)
            self.open = True
            self.anchor = -1
            self.dropped = []

    def segment_count(self) -> int:
        return len(self.xs) - len(self.run_start)

    def thin(self, k: int) -> None:
        """Keeps only layers whose index is a multiple of k (the others stay in the table with no runs)."""
        self.close_run()
        if k <= self.keep_every:
            return
        xs, ys, rs, rt, rk = array("f"), array("f"), array("I"), array("B"), array("B")
        new_layer_run = array("I")
        total_runs = len(self.run_start)
        for li in range(len(self.layer_z)):
            new_layer_run.append(len(rs))
            if li % k:
                continue
            r0 = self.layer_run[li]
            r1 = self.layer_run[li + 1] if li + 1 < len(self.layer_z) else total_runs
            for r in range(r0, r1):
                p0 = self.run_start[r]
                p1 = self.run_start[r + 1] if r + 1 < total_runs else len(self.xs)
                rs.append(len(xs))
                rt.append(self.run_tool[r])
                rk.append(self.run_kind[r])
                xs.extend(self.xs[p0:p1])
                ys.extend(self.ys[p0:p1])
        self.xs, self.ys, self.run_start, self.run_tool, self.run_kind, self.layer_run = xs, ys, rs, rt, rk, new_layer_run
        self.keep_every = k


def _near(ax: float, ay: float, bx: float, by: float, px: float, py: float) -> bool:
    """Distance of p to the segment a–b within TOLERANCE."""
    dx, dy = bx - ax, by - ay
    ll = dx * dx + dy * dy
    if ll < 1e-12:
        ex, ey = px - ax, py - ay
    else:
        t = ((px - ax) * dx + (py - ay) * dy) / ll
        t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
        ex, ey = px - (ax + t * dx), py - (ay + t * dy)
    return ex * ex + ey * ey <= TOLERANCE * TOLERANCE


def arc_points(x0: float, y0: float, x1: float, y1: float, i: float, j: float, clockwise: bool) -> list[tuple[float, float]]:
    """Chords of a G2/G3 arc (I/J form) with at most TOLERANCE deviation, at most 64 pieces; ends exactly at x1/y1."""
    cx, cy = x0 + i, y0 + j
    r = math.hypot(i, j)
    if r < 1e-6:
        return [(x1, y1)]
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    sweep = a1 - a0
    if clockwise:
        if sweep >= -1e-9:
            sweep -= 2 * math.pi
    elif sweep <= 1e-9:
        sweep += 2 * math.pi
    if r <= TOLERANCE:
        pieces = 1
    else:
        step = 2 * math.acos(max(-1.0, min(1.0, 1 - TOLERANCE / r)))
        pieces = max(1, min(MAX_ARC_PIECES, math.ceil(abs(sweep) / step)))
    out = []
    for k in range(1, pieces):
        a = a0 + sweep * k / pieces
        out.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    out.append((x1, y1))
    return out


def _value(text: str) -> float | None:
    try:
        v = float(text)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _num_after(line: str, sep: str) -> float | None:
    _, _, rest = line.partition(sep)
    return _value(rest.strip().split()[0]) if rest.strip() else None


class Meta:
    def __init__(self) -> None:
        self.bed: tuple[float, float, float, float] | None = None
        self.height: float | None = None
        self.model: str | None = None

    def comment(self, low: str) -> None:
        """Header/config comments: printable_area / bed_shape, printable_height / max_print_height, printer_model."""
        if low.startswith(("; printable_area", "; bed_shape")) and self.bed is None and "=" in low:
            pts = [(float(a), float(b)) for a, b in POINT_RE.findall(low.split("=", 1)[1])]
            if len(pts) >= 3:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                if max(xs) - min(xs) > 1 and max(ys) - min(ys) > 1:
                    self.bed = (min(xs), min(ys), max(xs), max(ys))
        elif low.startswith("; printable_height") and "=" in low:
            v = _num_after(low, "=")
            if v and v > 0:
                self.height = v
        elif low.startswith("; max_print_height") and "=" in low and self.height is None:
            v = _num_after(low, "=")
            if v and v > 0:
                self.height = v
        elif low.startswith("; printer_model") and "=" in low:
            self.model = MODEL_NAMES.get(low.split("=", 1)[1].strip(), self.model)


def parse(path: str, *, outer_only: bool, use_markers: bool, guard=None) -> tuple[Collector, Meta, bool, bool]:
    """One pass. Returns (collector, meta, outer walls seen, layer markers seen)."""
    col = Collector()
    meta = Meta()
    absolute, rel_e = True, False
    x = y = z = e = 0.0
    tool = 255
    outer = False if outer_only else True
    kind_now = KIND_WALL
    style = 0
    seen_outer = seen_marker = False
    cura_pending = False
    last_layer_z: float | None = None
    lines = 0
    with open(path, encoding="latin-1", errors="replace", buffering=BLOCK, newline=None) as f:
        for raw in f:
            lines += 1
            if guard is not None and not lines & 0xFFFF:
                guard()
                if col.segment_count() > MAX_POINTS_WHILE_PARSING:
                    col.thin(col.keep_every * 2)
            c0 = raw[:1]
            if c0 == ";":
                low = raw.lower().rstrip()
                if low.startswith((";type:", "; feature:")):
                    kind = low.split(":", 1)[1].strip()
                    is_outer = kind in OUTER
                    if is_outer:
                        seen_outer = True
                    keep = is_outer or kind in SURFACE
                    kind_now = KIND_SURFACE if kind in SURFACE else KIND_WALL
                    if outer_only:
                        if outer and not keep:
                            col.close_run()
                        outer = keep
                    continue
                if use_markers:
                    if low.startswith(";layer_change") and style in (0, STYLE_ORCA):
                        style, seen_marker = STYLE_ORCA, True
                        col.new_layer(z)
                        continue
                    if low.startswith("; change_layer") and style in (0, STYLE_BAMBU):
                        style, seen_marker = STYLE_BAMBU, True
                        col.new_layer(z)
                        continue
                    if low.startswith(";layer:") and style in (0, STYLE_CURA):
                        style, seen_marker = STYLE_CURA, True
                        col.new_layer(z)
                        cura_pending = True
                        continue
                    if style == STYLE_ORCA and low.startswith(";z:"):
                        v = _value(low[3:].strip())
                        if v is not None:
                            col.set_layer_z(v)
                        continue
                    if style == STYLE_BAMBU and low.startswith("; z_height:"):
                        v = _value(low[11:].strip())
                        if v is not None:
                            col.set_layer_z(v)
                        continue
                if low.startswith("; "):
                    meta.comment(low)
                continue
            if c0 not in ("G", "g", "M", "m", "T", "t"):
                continue
            code = raw.split(";", 1)[0] if ";" in raw else raw
            parts = code.split()
            if not parts:
                continue
            cmd = parts[0].upper()
            if cmd in ("G1", "G0", "G2", "G3"):
                nx, ny, nz = x, y, z
                ne = None
                ai = aj = None
                for w in parts[1:]:
                    k = w[0]
                    if k in "XxYyZzEeIiJj":
                        v = _value(w[1:])
                        if v is None:
                            continue
                        k = k.upper()
                        if k == "X":
                            nx = v if absolute else x + v
                        elif k == "Y":
                            ny = v if absolute else y + v
                        elif k == "Z":
                            nz = v if absolute else z + v
                        elif k == "E":
                            ne = v
                        elif k == "I":
                            ai = v
                        else:
                            aj = v
                extruding = False
                if ne is not None:
                    if rel_e:
                        extruding = ne > 1e-7
                    else:
                        extruding = ne - e > 1e-7
                        e = ne
                if nz != z:
                    if cura_pending:
                        col.set_layer_z(nz)
                        cura_pending = False
                moved = nx != x or ny != y
                if extruding and moved and outer:
                    if not use_markers:
                        if last_layer_z is None or abs(nz - last_layer_z) >= 0.01:
                            col.new_layer(nz)
                            last_layer_z = nz
                    elif cura_pending:
                        col.set_layer_z(nz)
                        cura_pending = False
                    if cmd in ("G2", "G3") and (ai is not None or aj is not None):
                        px, py = x, y
                        for qx, qy in arc_points(x, y, nx, ny, ai or 0.0, aj or 0.0, cmd == "G2"):
                            col.extrude(px, py, qx, qy, tool, kind_now)
                            px, py = qx, qy
                    else:
                        col.extrude(x, y, nx, ny, tool, kind_now)
                elif moved:
                    col.close_run()
                x, y, z = nx, ny, nz
            elif cmd == "G92":
                for w in parts[1:]:
                    v = _value(w[1:])
                    if v is None:
                        continue
                    k = w[0].upper()
                    if k == "E":
                        e = v
                    elif k == "X":
                        x = v
                    elif k == "Y":
                        y = v
                    elif k == "Z":
                        z = v
            elif cmd == "G90":
                absolute = True
            elif cmd == "G91":
                absolute = False
            elif cmd == "M82":
                rel_e = False
            elif cmd == "M83":
                rel_e = True
            elif cmd[0] == "T" and cmd[1:].isdigit():
                n = int(cmd[1:])
                if n != tool:
                    col.close_run()
                tool = n if n < 255 else 254
    col.close_run()
    return col, meta, seen_outer, seen_marker


def write_mspv(path: str, col: Collector, meta: Meta, model: str | None, flags: int) -> dict:
    layers = col.layer_count
    runs = len(col.run_start)
    points = len(col.xs)
    segments = points - runs
    m = meta.model or model
    if meta.bed is not None:
        bx0, by0, bx1, by1 = meta.bed
        height = meta.height or (MODEL_BEDS[m][4] if m in MODEL_BEDS else 0.0)
    elif m in MODEL_BEDS:
        bx0, by0, bx1, by1, height = MODEL_BEDS[m]
        height = meta.height or height
    else:
        bx0 = by0 = bx1 = by1 = 0.0
        height = meta.height or 0.0
    minx, miny, maxx, maxy = bx0, by0, bx1, by1
    if points:
        minx, maxx = min(minx, min(col.xs)), max(maxx, max(col.xs))
        miny, maxy = min(miny, min(col.ys)), max(maxy, max(col.ys))
    if not meta.bed and m not in MODEL_BEDS and points:
        bx0, by0, bx1, by1 = minx, miny, maxx, maxy
    extent = max(maxx - minx, maxy - miny, 1.0)
    step = extent / 65535.0
    with open(path, "wb") as f:
        f.write(struct.pack("<4sHHIIII4f f 2f f 8x", b"MSPV", 1, flags, layers, runs, points, segments,
                            bx0, by0, bx1, by1, height, minx, miny, step))
        seg_before = 0
        table = bytearray()
        for li in range(layers):
            r0 = col.layer_run[li]
            table += struct.pack("<fII", col.layer_z[li], r0, seg_before)
            r1 = col.layer_run[li + 1] if li + 1 < layers else runs
            if r1 > r0:
                p0 = col.run_start[r0]
                p1 = col.run_start[r1] if r1 < runs else points
                seg_before += (p1 - p0) - (r1 - r0)
        f.write(table)
        rtab = bytearray()
        for r in range(runs):
            p1 = col.run_start[r + 1] if r + 1 < runs else points
            rtab += struct.pack("<HBB", p1 - col.run_start[r], col.run_tool[r], col.run_kind[r])
        f.write(rtab)
        inv = 1.0 / step
        xs, ys = col.xs, col.ys
        q = array("H")
        for i in range(points):
            qx = int((xs[i] - minx) * inv + 0.5)
            qy = int((ys[i] - miny) * inv + 0.5)
            q.append(qx if qx < 65535 else 65535)
            q.append(qy if qy < 65535 else 65535)
            if len(q) >= 262144:
                if sys.byteorder != "little":
                    q.byteswap()
                f.write(q.tobytes())
                q = array("H")
        if sys.byteorder != "little":
            q.byteswap()
        f.write(q.tobytes())
        size = f.tell()
    return {"layers": layers, "runs": runs, "points": points, "segments": segments, "flags": flags, "bytes": size}


def build(src: str, out: str, model: str | None = None, guard=None) -> dict:
    col, meta, seen_outer, seen_marker = parse(src, outer_only=True, use_markers=True, guard=guard)
    flags = 0
    if not seen_outer or not seen_marker or col.segment_count() == 0:
        if not seen_outer or col.segment_count() == 0:
            flags |= FLAG_FALLBACK
        col, meta2, _, _ = parse(src, outer_only=not (flags & FLAG_FALLBACK), use_markers=seen_marker, guard=guard)
        meta = meta if meta.bed else meta2
    segs = col.segment_count()
    if segs > MAX_SEGMENTS or col.keep_every > 1:
        k = max(col.keep_every, math.ceil(segs * col.keep_every / MAX_SEGMENTS))
        while True:
            col.thin(k)
            if col.segment_count() <= MAX_SEGMENTS:
                break
            k *= 2
        flags |= FLAG_THINNED
    return write_mspv(out, col, meta, model, flags)


def main(argv: list[str]) -> int:
    from ..childproc import rss_guard
    with open(argv[0], encoding="utf-8") as f:
        params = json.load(f)
    summary = build(params["input"], params["output"], params.get("model"), guard=lambda: rss_guard(RSS_LIMIT_MB))
    rss_guard(RSS_LIMIT_MB)
    sys.stdout.write(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
