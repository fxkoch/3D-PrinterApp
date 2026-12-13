#!/usr/bin/env python3
"""Vorschaubilder für G-Code ohne eigene (OrcaSlicer-CLI auf dem Mac rendert ohne Desktop-Sitzung keine): die
Druckbahnen schräg von vorn oben, je Kopf in seiner Filamentfarbe, höhere Schichten heller – als PNG in den Größen aus
`; thumbnails = 48x48/PNG, 300x300/PNG` im Orca-Format nach `; HEADER_BLOCK_END` eingefügt (Bibliothek, Moonraker,
Drucker-Display lesen es von dort). Nur Standardbibliothek (Python 3.9).

    gcode_thumbs.py file.gcode [--png out.png]      # fügt ein, wenn noch keins drin ist"""
from __future__ import annotations

import base64
import os
import re
import struct
import sys
import tempfile
import zlib

WORD = re.compile(rb"([XYZE])(-?\d*\.?\d+)")


def has_thumbnail(path: str) -> bool:
    with open(path, "rb") as f:
        head = f.read(2 * 1024 * 1024)
    return b"thumbnail begin" in head or b"thumbnail_PNG begin" in head or b"thumbnail_JPG begin" in head


def settings(path: str) -> dict:
    with open(path, "rb") as f:
        f.seek(max(0, os.path.getsize(path) - 400_000))
        tail = f.read().decode("utf-8", "replace")
    out = {}
    for key in ("filament_colour", "thumbnails"):
        m = re.search(rf"^; {key} = (.*)$", tail, re.M)
        if m:
            out[key] = m.group(1).strip()
    return out


def colors(s: dict) -> list[tuple[int, int, int]]:
    cols = []
    for c in (s.get("filament_colour") or "").split(";"):
        c = c.strip().lstrip("#")
        cols.append(tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) if re.fullmatch(r"[0-9A-Fa-f]{6}", c) else (200, 200, 200))
    return cols or [(200, 200, 200)]


def segments(path: str):
    """(x0, y0, x1, y1, z, tool) of every extrusion (absolute XY, relative or absolute E)."""
    x = y = z = e = 0.0
    tool = 0
    rel_e = False
    with open(path, "rb") as f:
        for raw in f:
            c = raw[:1]
            if c == b"G":
                if raw.startswith((b"G1 ", b"G0 ", b"G2 ", b"G3 ")):
                    nx, ny, nz, ne = x, y, z, None
                    for k, v in WORD.findall(raw.split(b";", 1)[0]):
                        v = float(v)
                        if k == b"X": nx = v
                        elif k == b"Y": ny = v
                        elif k == b"Z": nz = v
                        else: ne = v
                    ext = ne is not None and ((ne > 1e-6) if rel_e else (ne - e > 1e-6))
                    if ne is not None and not rel_e:
                        e = ne
                    if ext and (nx != x or ny != y):
                        yield x, y, nx, ny, nz, tool
                    x, y, z = nx, ny, nz
                elif raw.startswith(b"G92"):
                    m = re.search(rb"E(-?\d*\.?\d+)", raw)
                    if m: e = float(m.group(1))
            elif c == b"M":
                if raw.startswith(b"M83"): rel_e = True
                elif raw.startswith(b"M82"): rel_e = False
            elif c == b"T":
                m = re.match(rb"T(\d+)\s", raw)
                if m: tool = int(m.group(1))


def render(path: str, size: int, segs=None) -> bytes:
    """RGBA PNG: oblique view from the front (u = x + 0.45·y·sin, v = 0.45·y + z), z-buffer, lighter with height."""
    cols = colors(settings(path))
    segs = segs if segs is not None else list(segments(path))
    if not segs:
        return b""
    proj = lambda x, y, z: (x + 0.30 * y, 0.55 * y + 1.6 * z)
    us, vs, zmax = [], [], 0.0
    for x0, y0, x1, y1, z, _ in segs[::max(1, len(segs) // 20000)]:
        for px, py in ((x0, y0), (x1, y1)):
            u, v = proj(px, py, z); us.append(u); vs.append(v)
        zmax = max(zmax, z)
    zmax = max(zmax, max(s[4] for s in segs))
    umin, umax, vmin = min(us), max(us), min(vs)
    vmax = max(vs) + 1.6 * zmax
    margin = size * 0.04
    scale = (size - 2 * margin) / max(umax - umin, vmax - vmin, 1e-6)
    off_u = margin + ((size - 2 * margin) - (umax - umin) * scale) / 2
    off_v = margin + ((size - 2 * margin) - (vmax - vmin) * scale) / 2
    img = bytearray(size * size * 4)
    depth = [-1e9] * (size * size)
    for x0, y0, x1, y1, z, t in segs:
        r, g, b = cols[t] if t < len(cols) else cols[0]
        lum = 0.3 * r + 0.59 * g + 0.11 * b
        if lum < 70:                                     # black PETG: visible as dark grey with shading
            r, g, b = (r + 55, g + 55, b + 60)
        shade = 0.55 + 0.45 * (z / zmax if zmax else 1)
        col = (min(255, int(r * shade)), min(255, int(g * shade)), min(255, int(b * shade)))
        u0, v0 = proj(x0, y0, z); u1, v1 = proj(x1, y1, z)
        n = max(1, int(max(abs(u1 - u0), abs(v1 - v0)) * scale))
        key = z - 0.02 * (y0 + y1)                       # nearer (front) and higher wins
        for i in range(n + 1):
            u = u0 + (u1 - u0) * i / n; v = v0 + (v1 - v0) * i / n
            px = int(off_u + (u - umin) * scale)
            py = size - 1 - int(off_v + (v - vmin) * scale)
            if 0 <= px < size and 0 <= py < size:
                k = py * size + px
                if key >= depth[k]:
                    depth[k] = key
                    img[4 * k:4 * k + 4] = bytes((col[0], col[1], col[2], 255))
    raw = b"".join(b"\x00" + bytes(img[row * size * 4:(row + 1) * size * 4]) for row in range(size))
    chunk = lambda tag, data: struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def sizes(s: dict) -> list[tuple[int, int]]:
    out = []
    for part in (s.get("thumbnails") or "48x48/PNG, 300x300/PNG").split(","):
        m = re.match(r"\s*(\d+)x(\d+)", part)
        if m:
            out.append((int(m.group(1)), int(m.group(2))))
    return out or [(48, 48), (300, 300)]


def add(path: str) -> bool:
    """Inserts thumbnails into `path` when it has none. True when it added them."""
    if has_thumbnail(path):
        return False
    s = settings(path)
    segs = list(segments(path))
    block = ["; THUMBNAIL_BLOCK_START"]
    for w, h in sizes(s):
        png = render(path, max(w, h), segs)
        if not png:
            return False
        b64 = base64.b64encode(png).decode()
        block += [";", f"; thumbnail begin {w}x{h} {len(b64)}"] + [f"; {b64[i:i + 78]}" for i in range(0, len(b64), 78)] + ["; thumbnail end"]
    block += [";", "; THUMBNAIL_BLOCK_END", ""]
    text = "\n".join(block).encode()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".gcode")
    inserted = False
    with os.fdopen(fd, "wb") as out, open(path, "rb") as f:
        for line in f:
            out.write(line)
            if not inserted and line.startswith(b"; HEADER_BLOCK_END"):
                out.write(text)
                inserted = True
        if not inserted:
            pass
    if not inserted:            # no Orca header – put it at the very top
        with open(tmp, "wb") as out, open(path, "rb") as f:
            out.write(text)
            while True:
                b = f.read(1 << 20)
                if not b: break
                out.write(b)
    os.replace(tmp, path)
    return True


if __name__ == "__main__":
    p = sys.argv[1]
    if "--png" in sys.argv:
        open(sys.argv[sys.argv.index("--png") + 1], "wb").write(render(p, 300))
    else:
        print("Vorschaubild eingefügt" if add(p) else "hat schon ein Vorschaubild")
