"""Kamera-Wächter, child process (API.md 18.4): one camera picture → a 96×72 grey thumbnail and its measures, as JSON on
stdout: {"w", "h", "px" (base64 of the grey bytes, row by row), "mean", "edge", "edgeBed"}. Pillow (python3-pil on
netzpi) decodes; without Pillow it exits with code 3 (the camera checks stay off). The comparisons of thumbnails
(camwatch.py) use the pure helpers below in the service itself – 6912 pixels, a few milliseconds.

Usage: python -I -m makerslice_web.alerts.camcheck <in.jpg | - (the JPEG on stdin, ≤ 4 MB)>"""
from __future__ import annotations

import base64
import io
import json
import sys

W, H = 96, 72
RSS_LIMIT_MB = 64
MAX_IN = 4 * 1024 * 1024
PIXEL_DELTA = 16          # a pixel "changed" when it differs by more than this (0–255), JPEG noise stays below

Rows = list[list[int]]


# --- pure helpers on a plain grey image (list of rows of 0–255) – no Pillow -----------------------------------------------

def bed_top(rows: Rows) -> int:
    """First row of the bed region: the lower two thirds of the picture."""
    return len(rows) // 3


def from_bytes(data: bytes, w: int = W, h: int = H) -> Rows:
    return [list(data[y * w:(y + 1) * w]) for y in range(h)]


def to_bytes(rows: Rows) -> bytes:
    return bytes(v for row in rows for v in row)


def mean(rows: Rows, top: int = 0) -> float:
    part = rows[top:]
    n = sum(len(r) for r in part)
    return sum(sum(r) for r in part) / n if n else 0.0


def edge(rows: Rows, top: int = 0) -> float:
    """Texture: mean gradient magnitude (|dx| + |dy| to the right and lower neighbour) from row `top` down."""
    total, n = 0, 0
    for y in range(top, len(rows) - 1):
        row, below = rows[y], rows[y + 1]
        for x in range(len(row) - 1):
            v = row[x]
            total += abs(row[x + 1] - v) + abs(below[x] - v)
            n += 1
    return total / n if n else 0.0


def diff(a: Rows, b: Rows, top: int = 0, offset: float = 0.0) -> float:
    """Mean absolute difference of two pictures of the same size; `offset` (mean(a) − mean(b)) takes out a small
    exposure shift of the whole picture."""
    total, n = 0.0, 0
    for ra, rb in zip(a[top:], b[top:]):
        for va, vb in zip(ra, rb):
            total += abs(va - offset - vb)
            n += 1
    return total / n if n else 0.0


def changed(a: Rows, b: Rows, top: int = 0, offset: float = 0.0, delta: int = PIXEL_DELTA) -> float:
    """Share (0–1) of the pixels that differ by more than `delta` – robust against noise, unlike diff()."""
    hit, n = 0, 0
    for ra, rb in zip(a[top:], b[top:]):
        for va, vb in zip(ra, rb):
            hit += abs(va - offset - vb) > delta
            n += 1
    return hit / n if n else 0.0


def measures(rows: Rows) -> dict:
    return {"mean": round(mean(rows), 2), "edge": round(edge(rows), 3), "edgeBed": round(edge(rows, bed_top(rows)), 3)}


# --- the child -------------------------------------------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    from ..childproc import rss_guard
    try:
        from PIL import Image
    except ImportError:
        sys.stderr.write("Pillow fehlt\n")
        return 3
    Image.MAX_IMAGE_PIXELS = 40_000_000
    src = io.BytesIO(sys.stdin.buffer.read(MAX_IN)) if not argv or argv[0] == "-" else argv[0]
    with Image.open(src) as im:
        if im.format != "JPEG":
            sys.stderr.write("kein JPEG\n")
            return 4
        im.draft("L", (W * 2, H * 2))   # the JPEG decoder scales down by 1/2…1/8 itself: little memory
        im = im.convert("L").resize((W, H), Image.Resampling.BILINEAR)
        rss_guard(RSS_LIMIT_MB)
        data = im.tobytes()
    rows = from_bytes(data)
    sys.stdout.write(json.dumps({"w": W, "h": H, "px": base64.b64encode(data).decode("ascii"), **measures(rows)}))
    rss_guard(RSS_LIMIT_MB)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
