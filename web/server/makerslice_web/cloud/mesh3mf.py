"""STL/OBJ → 3MF for the cloud slicer when another head than head 1 prints (API.md 16.3), as ThreeMFWriter.swift
writes it: one object, equal points merged, centred on the bed, bottom on z = 0, Metadata/model_settings.config with
the extruder, one plate. Runs as a child process (childproc.py) with its own memory limit (96 MB).

Usage (only paths on the command line): mesh3mf <params.json>
params: {"input": path, "format": "stl"|"obj", "output": path, "head": 0…3, "center": [x, y], "name": text}
Streams: one pass for the bounds, one pass that writes vertices and triangles to temp files, then the ZIP."""
from __future__ import annotations

import json
import os
import shutil
import struct
import sys
import zipfile
from pathlib import Path

from ..childproc import rss_guard

RSS_LIMIT_MB = 96
BLOCK = 1024 * 1024


def fmt(v: float) -> str:
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


# --- readers: yield triangles as three (x, y, z) tuples with a raw key per vertex ---------------------------------------

def _binary_stl(path: Path) -> bool:
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(84)
    return len(head) == 84 and size == 84 + 50 * int.from_bytes(head[80:84], "little")


def stl_triangles(path: Path):
    """(key, (x, y, z)) × 3 per triangle; key = the exact float32 bytes (equal coordinates = one point)."""
    if _binary_stl(path):
        unpack = struct.Struct("<12f").unpack_from
        with open(path, "rb") as f:
            f.seek(84)
            while True:
                buf = f.read(50 * 4096)
                if not buf:
                    break
                for off in range(0, len(buf) - 49, 50):
                    v = unpack(buf, off)
                    yield ((buf[off + 12:off + 24], v[3:6]), (buf[off + 24:off + 36], v[6:9]),
                           (buf[off + 36:off + 48], v[9:12]))
        return
    pack = struct.Struct("<3f").pack
    tri: list = []
    with open(path, "r", encoding="ascii", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) == 4 and parts[0].lower() == "vertex":
                try:
                    xyz = (float(parts[1]), float(parts[2]), float(parts[3]))
                except ValueError:
                    continue
                key = pack(*xyz)
                tri.append((key, struct.unpack("<3f", key)))
                if len(tri) == 3:
                    yield tuple(tri)
                    tri = []
            elif parts and parts[0].lower() == "endfacet":
                tri = []


def obj_vertices(path: Path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("v "):
                p = line.split()
                try:
                    yield float(p[1]), float(p[2]), float(p[3])
                except (ValueError, IndexError):
                    yield 0.0, 0.0, 0.0


def obj_faces(path: Path):
    """Triangles as 0-based vertex indices (polygons as fans, negative indices relative)."""
    count = 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("v "):
                count += 1
            elif line.startswith("f "):
                idx = []
                for tok in line.split()[1:]:
                    try:
                        i = int(tok.split("/", 1)[0])
                    except ValueError:
                        idx = []
                        break
                    idx.append(i - 1 if i > 0 else count + i)
                for k in range(1, len(idx) - 1):
                    tri = (idx[0], idx[k], idx[k + 1])
                    if all(0 <= t < count for t in tri) and len(set(tri)) == 3:
                        yield tri


# --- writer -------------------------------------------------------------------------------------------------------------

MODEL_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
              'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n <metadata name="Application">MakerSlice</metadata>\n'
              ' <resources>\n  <object id="1" type="model">\n   <mesh>\n    <vertices>\n')
MODEL_MID = "    </vertices>\n    <triangles>\n"
MODEL_TAIL = ('    </triangles>\n   </mesh>\n  </object>\n  <object id="2" type="model">\n   <components>\n'
              '    <component objectid="1"/>\n   </components>\n  </object>\n </resources>\n <build>\n'
              '  <item objectid="2" printable="1"/>\n </build>\n</model>\n')
CONTENT_TYPES = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
                 ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
                 ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
                 ' <Default Extension="config" ContentType="text/xml"/>\n</Types>\n')
RELS = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n')


def model_settings(name: str, extruder: int) -> str:
    n = _esc(name)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="2">\n'
            f'    <metadata key="name" value="{n}"/>\n    <metadata key="extruder" value="{extruder}"/>\n'
            '    <part id="1" subtype="normal_part">\n'
            f'      <metadata key="name" value="{n}"/>\n      <metadata key="extruder" value="{extruder}"/>\n'
            '    </part>\n  </object>\n  <plate>\n    <metadata key="plater_id" value="1"/>\n'
            '    <model_instance>\n      <metadata key="object_id" value="2"/>\n'
            '      <metadata key="instance_id" value="0"/>\n    </model_instance>\n  </plate>\n</config>\n')


def convert(params: dict) -> dict:
    src, out = Path(params["input"]), Path(params["output"])
    fmt_in = params["format"]
    head = int(params["head"])
    cx, cy = float(params["center"][0]), float(params["center"][1])
    work = out.with_name(out.name + ".work")
    work.mkdir(exist_ok=True)
    vfile, tfile = work / "v.xml", work / "t.xml"
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    # Pass 1: bounds
    if fmt_in == "stl":
        n = 0
        for tri in stl_triangles(src):
            for _, (x, y, z) in tri:
                lo[0], lo[1], lo[2] = min(lo[0], x), min(lo[1], y), min(lo[2], z)
                hi[0], hi[1], hi[2] = max(hi[0], x), max(hi[1], y), max(hi[2], z)
            n += 1
            if n % 50000 == 0:
                rss_guard(RSS_LIMIT_MB)
    else:
        for x, y, z in obj_vertices(src):
            lo[0], lo[1], lo[2] = min(lo[0], x), min(lo[1], y), min(lo[2], z)
            hi[0], hi[1], hi[2] = max(hi[0], x), max(hi[1], y), max(hi[2], z)
    if lo[0] == float("inf"):
        raise ValueError("Das Modell enthält keine Dreiecke.")
    dx, dy, dz = cx - (lo[0] + hi[0]) / 2, cy - (lo[1] + hi[1]) / 2, -lo[2]
    vertices = triangles = 0
    # Pass 2: vertices and triangles into temp files
    with open(vfile, "w", encoding="ascii") as vf, open(tfile, "w", encoding="ascii") as tf:
        if fmt_in == "stl":
            index: dict[bytes, int] = {}
            for tri in stl_triangles(src):
                ids = []
                for key, (x, y, z) in tri:
                    i = index.get(key)
                    if i is None:
                        i = index[key] = vertices
                        vertices += 1
                        vf.write(f'     <vertex x="{fmt(x + dx)}" y="{fmt(y + dy)}" z="{fmt(z + dz)}"/>\n')
                    ids.append(i)
                if len(set(ids)) == 3:
                    tf.write(f'     <triangle v1="{ids[0]}" v2="{ids[1]}" v3="{ids[2]}"/>\n')
                    triangles += 1
                    if triangles % 50000 == 0:
                        rss_guard(RSS_LIMIT_MB)
            del index
        else:
            for x, y, z in obj_vertices(src):
                vf.write(f'     <vertex x="{fmt(x + dx)}" y="{fmt(y + dy)}" z="{fmt(z + dz)}"/>\n')
                vertices += 1
            for a, b, c in obj_faces(src):
                tf.write(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n')
                triangles += 1
                if triangles % 50000 == 0:
                    rss_guard(RSS_LIMIT_MB)
    if not triangles:
        raise ValueError("Das Modell enthält keine Dreiecke.")
    tmp = out.with_name(out.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        with z.open("3D/3dmodel.model", "w", force_zip64=True) as m:
            m.write(MODEL_HEAD.encode())
            with open(vfile, "rb") as f:
                shutil.copyfileobj(f, m, BLOCK)
            m.write(MODEL_MID.encode())
            with open(tfile, "rb") as f:
                shutil.copyfileobj(f, m, BLOCK)
            m.write(MODEL_TAIL.encode())
        z.writestr("Metadata/model_settings.config", model_settings(str(params.get("name") or "Modell"), head + 1))
    os.replace(tmp, out)
    shutil.rmtree(work, ignore_errors=True)
    return {"vertices": vertices, "triangles": triangles}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: mesh3mf <params.json>\n")
        return 2
    params = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    try:
        result = convert(params)
    except (ValueError, OSError, struct.error) as e:
        sys.stderr.write(f"{e}\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
