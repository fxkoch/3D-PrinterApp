"""STL/OBJ → 3MF for the cloud slicer when another head than head 1 prints (API.md 16.3), as ThreeMFWriter.swift
writes it: one object, equal points merged, centred on the bed, bottom on z = 0, Metadata/model_settings.config with
the extruder, one plate. Runs as a child process (childproc.py) with its own memory limit (96 MB).

Usage (only paths on the command line): mesh3mf <params.json>
params: {"input": path, "format": "stl"|"obj", "output": path, "head": 0…3, "center": [x, y], "name": text}
or, for objects placed on the slice page: {"output": path, "objects": [{"input", "format", "head", "center",
"name", "matrix": [9 floats, row-major – rotation, tilt and scale]}]}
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
              ' <resources>\n')
CONTENT_TYPES = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
                 ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
                 ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
                 ' <Default Extension="config" ContentType="text/xml"/>\n</Types>\n')
RELS = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n')
IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]


def model_settings(objects: list[dict]) -> str:
    """Metadata/model_settings.config: name and extruder per object (wrapper ids 2, 4, …), all on plate 1."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<config>\n']
    for i, o in enumerate(objects):
        n, ext, oid = _esc(o["name"]), int(o["head"]) + 1, 2 * i + 2
        out.append(f'  <object id="{oid}">\n    <metadata key="name" value="{n}"/>\n    <metadata key="extruder" value="{ext}"/>\n'
                   f'    <part id="{2 * i + 1}" subtype="normal_part">\n      <metadata key="name" value="{n}"/>\n'
                   f'      <metadata key="extruder" value="{ext}"/>\n    </part>\n  </object>\n')
    out.append('  <plate>\n    <metadata key="plater_id" value="1"/>\n')
    for i in range(len(objects)):
        out.append(f'    <model_instance>\n      <metadata key="object_id" value="{2 * i + 2}"/>\n'
                   '      <metadata key="instance_id" value="0"/>\n    </model_instance>\n')
    out.append('  </plate>\n</config>\n')
    return "".join(out)


def _points(o: dict):
    """All vertices of an object's file (STL: per triangle corner; OBJ: the vertex list)."""
    if o["format"] == "stl":
        for tri in stl_triangles(Path(o["input"])):
            for _, xyz in tri:
                yield xyz
    else:
        yield from obj_vertices(Path(o["input"]))


def _write_object(o: dict, vfile: Path, tfile: Path) -> tuple[int, int]:
    """Writes the transformed vertices and the triangles of one object: M (rotation, tilt and scale, row-major 3×3)
    applied, then moved so the box is centred on `center` with the bottom on z = 0."""
    m = [float(v) for v in o.get("matrix") or IDENTITY]
    det = (m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]))
    flip = det < 0          # mirrored: keep the triangles facing outwards

    def tf(x, y, z):
        return (m[0] * x + m[1] * y + m[2] * z, m[3] * x + m[4] * y + m[5] * z, m[6] * x + m[7] * y + m[8] * z)
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    n = 0
    for x, y, z in _points(o):
        a = tf(x, y, z)
        for k in range(3):
            if a[k] < lo[k]:
                lo[k] = a[k]
            if a[k] > hi[k]:
                hi[k] = a[k]
        n += 1
        if n % 150000 == 0:
            rss_guard(RSS_LIMIT_MB)
    if lo[0] == float("inf"):
        raise ValueError(f"„{o['name']}“ enthält keine Dreiecke.")
    cx, cy = float(o["center"][0]), float(o["center"][1])
    dx, dy, dz = cx - (lo[0] + hi[0]) / 2, cy - (lo[1] + hi[1]) / 2, -lo[2]
    vertices = triangles = 0
    with open(vfile, "w", encoding="ascii") as vf, open(tfile, "w", encoding="ascii") as tfh:
        def vertex(x, y, z):
            a = tf(x, y, z)
            vf.write(f'     <vertex x="{fmt(a[0] + dx)}" y="{fmt(a[1] + dy)}" z="{fmt(a[2] + dz)}"/>\n')

        def triangle(i, j, k):
            if flip:
                j, k = k, j
            tfh.write(f'     <triangle v1="{i}" v2="{j}" v3="{k}"/>\n')
        if o["format"] == "stl":
            index: dict[bytes, int] = {}
            for tri in stl_triangles(Path(o["input"])):
                ids = []
                for key, (x, y, z) in tri:
                    i = index.get(key)
                    if i is None:
                        i = index[key] = vertices
                        vertices += 1
                        vertex(x, y, z)
                    ids.append(i)
                if len(set(ids)) == 3:
                    triangle(*ids)
                    triangles += 1
                    if triangles % 50000 == 0:
                        rss_guard(RSS_LIMIT_MB)
            del index
        else:
            for x, y, z in obj_vertices(Path(o["input"])):
                vertex(x, y, z)
                vertices += 1
            for a, b, c in obj_faces(Path(o["input"])):
                triangle(a, b, c)
                triangles += 1
                if triangles % 50000 == 0:
                    rss_guard(RSS_LIMIT_MB)
    if not triangles:
        raise ValueError(f"„{o['name']}“ enthält keine Dreiecke.")
    return vertices, triangles


def convert(params: dict) -> dict:
    """One object (input/format/head/center/name, as before) or several placed ones (objects: [{input, format, head,
    center, name, matrix}]). Each object is its own mesh with the transform baked in; all on plate 1."""
    out = Path(params["output"])
    objects = params.get("objects") or [{k: params[k] for k in ("input", "format", "head", "center")}
                                        | {"name": str(params.get("name") or "Modell")}]
    for o in objects:
        o["name"] = str(o.get("name") or "Modell")
    work = out.with_name(out.name + ".work")
    work.mkdir(exist_ok=True)
    vertices = triangles = 0
    files = []
    for i, o in enumerate(objects):
        vfile, tfile = work / f"v{i}.xml", work / f"t{i}.xml"
        v, t = _write_object(o, vfile, tfile)
        vertices += v
        triangles += t
        files.append((vfile, tfile))
    tmp = out.with_name(out.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        with z.open("3D/3dmodel.model", "w", force_zip64=True) as m:
            m.write(MODEL_HEAD.encode())
            for i, (vfile, tfile) in enumerate(files):
                m.write(f'  <object id="{2 * i + 1}" type="model">\n   <mesh>\n    <vertices>\n'.encode())
                with open(vfile, "rb") as f:
                    shutil.copyfileobj(f, m, BLOCK)
                m.write(b"    </vertices>\n    <triangles>\n")
                with open(tfile, "rb") as f:
                    shutil.copyfileobj(f, m, BLOCK)
                m.write(b"    </triangles>\n   </mesh>\n  </object>\n")
            for i in range(len(files)):
                m.write(f'  <object id="{2 * i + 2}" type="model">\n   <components>\n'
                        f'    <component objectid="{2 * i + 1}"/>\n   </components>\n  </object>\n'.encode())
            m.write(b" </resources>\n <build>\n")
            for i in range(len(files)):
                m.write(f'  <item objectid="{2 * i + 2}" printable="1"/>\n'.encode())
            m.write(b" </build>\n</model>\n")
        z.writestr("Metadata/model_settings.config", model_settings(objects))
    os.replace(tmp, out)
    shutil.rmtree(work, ignore_errors=True)
    return {"objects": len(objects), "vertices": vertices, "triangles": triangles}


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
