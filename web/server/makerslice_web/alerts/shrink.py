"""Child process (API.md 18.3): re-encodes a camera picture that is larger than 1 MB to at most 1280 px edge length,
JPEG quality 80, with Pillow (python3-pil on netzpi). Without Pillow it exits with code 3 (the alert goes without picture).

Usage: python -I -m makerslice_web.alerts.shrink <in.jpg> <out.jpg>"""
from __future__ import annotations

import sys

MAX_EDGE = 1280
QUALITY = 80
RSS_LIMIT_MB = 64


def main(argv: list[str]) -> int:
    from ..childproc import rss_guard
    try:
        from PIL import Image
    except ImportError:
        sys.stderr.write("Pillow fehlt\n")
        return 3
    Image.MAX_IMAGE_PIXELS = 40_000_000
    with Image.open(argv[0]) as im:
        if im.format != "JPEG":
            sys.stderr.write("kein JPEG\n")
            return 4
        im.draft("RGB", (MAX_EDGE, MAX_EDGE))  # decode smaller right away (less memory)
        im = im.convert("RGB")
        im.thumbnail((MAX_EDGE, MAX_EDGE))
        rss_guard(RSS_LIMIT_MB)
        im.save(argv[1], "JPEG", quality=QUALITY, optimize=True)
    rss_guard(RSS_LIMIT_MB)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
