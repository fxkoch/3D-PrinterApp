#!/usr/bin/env python3
"""Home-screen icons for MakerSlice Web (DESIGN.md 5).

The iOS AppIcon set (App/MakerSlice/Assets.xcassets/AppIcon.appiconset) has no picture yet, so by default the icons are
drawn from the Android launcher icon (android/app/src/main/res/drawable/ic_launcher_foreground.xml): blue background
#1F6FEB, build plate and three layers in white, nozzle as a yellow triangle. Standard library only.

    python3 web/tools/make_icons.py                 # draw the Android motif
    python3 web/tools/make_icons.py --from icon.png  # scale an existing square PNG with sips (macOS)

Writes web/static/icons/apple-touch-icon.png (180), icon-192.png, icon-512.png and icon.svg.
"""
from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "static" / "icons"
SIZES = {"apple-touch-icon.png": 180, "icon-192.png": 192, "icon-512.png": 512}

BACKGROUND = (0x1F, 0x6F, 0xEB)
# Android vector, viewport 108 x 108: (x, y, w, h, alpha) in white, then the nozzle triangle.
LAYERS = [(30, 72, 48, 6, 1.0), (38, 62, 32, 6, 1.0), (42, 52, 24, 6, 0.8), (46, 42, 16, 6, 0.6)]
NOZZLE = ((50, 30), (58, 30), (54, 38))
NOZZLE_COLOR = (0xFF, 0xC8, 0x57)
MOTIF = (30, 30, 78, 78)  # bounding box of the motif in the viewport
MOTIF_SHARE = 0.58         # motif edge / icon edge (safe for maskable icons)


def _transform(size: int):
    scale = MOTIF_SHARE * size / (MOTIF[2] - MOTIF[0])
    cx, cy = (MOTIF[0] + MOTIF[2]) / 2, (MOTIF[1] + MOTIF[3]) / 2
    return lambda x, y: ((x - cx) * scale + size / 2, (y - cy) * scale + size / 2), scale


def _blend(px, color, a):
    return tuple(p + (c - p) * a for p, c in zip(px, color))


def _inside(tri, x, y) -> bool:
    (x1, y1), (x2, y2), (x3, y3) = tri
    d1 = (x - x2) * (y1 - y2) - (x1 - x2) * (y - y2)
    d2 = (x - x3) * (y2 - y3) - (x2 - x3) * (y - y3)
    d3 = (x - x1) * (y3 - y1) - (x3 - x1) * (y - y1)
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)


def render(size: int) -> list[list[tuple[float, float, float]]]:
    to_px, scale = _transform(size)
    img = [[BACKGROUND] * size for _ in range(size)]
    for (x, y, w, h, alpha) in LAYERS:
        x0, y0 = to_px(x, y)
        x1, y1 = to_px(x + w, y + h)
        for py in range(max(0, int(y0)), min(size, int(y1) + 1)):
            cov_y = max(0.0, min(py + 1, y1) - max(py, y0))
            if cov_y <= 0:
                continue
            row = img[py]
            for px in range(max(0, int(x0)), min(size, int(x1) + 1)):
                cov = max(0.0, min(px + 1, x1) - max(px, x0)) * cov_y
                if cov > 0:
                    row[px] = _blend(row[px], (255, 255, 255), cov * alpha)
    tri = tuple(to_px(x, y) for x, y in NOZZLE)
    xs, ys = [p[0] for p in tri], [p[1] for p in tri]
    n = 6
    for py in range(max(0, int(min(ys))), min(size, int(max(ys)) + 1)):
        for px in range(max(0, int(min(xs))), min(size, int(max(xs)) + 1)):
            hits = sum(_inside(tri, px + (i + .5) / n, py + (j + .5) / n) for i in range(n) for j in range(n))
            if hits:
                img[py][px] = _blend(img[py][px], NOZZLE_COLOR, hits / (n * n))
    return img


def write_png(path: Path, img) -> None:
    size = len(img)
    raw = bytearray()
    for row in img:
        raw.append(0)
        for r, g, b in row:
            raw += bytes((round(r), round(g), round(b)))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def write_svg(path: Path) -> None:
    hexcol = "#%02X%02X%02X" % BACKGROUND
    size = 108
    scale = MOTIF_SHARE * size / (MOTIF[2] - MOTIF[0])
    shift = size / 2 - 54 * scale
    rects = "".join(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#fff" fill-opacity="{a}"/>' for x, y, w, h, a in LAYERS)
    tri = " ".join(f"{x},{y}" for x, y in NOZZLE)
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">'
        f'<rect width="{size}" height="{size}" rx="24" fill="{hexcol}"/>'
        f'<g transform="translate({shift:.3f} {shift:.3f}) scale({scale:.4f})">{rects}'
        f'<polygon points="{tri}" fill="#FFC857"/></g></svg>\n', encoding="utf-8")


def from_png(source: Path) -> None:
    if not shutil.which("sips"):
        sys.exit("sips fehlt (nur auf macOS vorhanden).")
    for name, size in SIZES.items():
        subprocess.run(["sips", "-s", "format", "png", "-z", str(size), str(size), str(source), "--out", str(OUT / name)],
                       check=True, stdout=subprocess.DEVNULL)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="source", type=Path, help="square PNG to scale instead of drawing the motif")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.source:
        from_png(args.source)
    else:
        for name, size in SIZES.items():
            write_png(OUT / name, render(size))
    write_svg(OUT / "icon.svg")
    print("geschrieben:", ", ".join(sorted([*SIZES, "icon.svg"])))


if __name__ == "__main__":
    main()
