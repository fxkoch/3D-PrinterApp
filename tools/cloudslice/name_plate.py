#!/usr/bin/env python3
"""Personalisierte Platte (web/API.md 16.8): aus einer OpenSCAD-Vorlage und einer Namensliste eine volle Druckplatte
als 3MF – jedes Teil mit seinem Namen (OpenSCAD -D NAME="…"), fest auf dem Bett verteilt, Platz für den Spülturm hinten
links, je Teil der Druckkopf und eigene Orca-Einstellungen (model_settings.config). Läuft auf dem Mac-Slicer
(mac_worker.py); die Vorlagen liegen nur dort (Ordner templates/<id>/template.json), nicht im Repository.

    name_plate.py TEMPLATE_DIR names.json OUT.3mf      # names.json: {"names": ["Lena", "Dr. Anna|Schmidt", …]}

template.json:
  {"id": "…", "title": "…", "scad": "teil.scad", "openscad": "/Applications/OpenSCAD-2021.01.app/Contents/MacOS/OpenSCAD",
   "nameVar": "NAME", "maxLen": 30,
   "parts": [{"name": "Körper", "extruder": 1, "defines": {"PART": "black"}, "personal": true},
             {"name": "Einlage", "extruder": 3, "stl": "einlage.stl", "settings": {"bottom_surface_pattern": "concentric"}},
             {"name": "Name", "extruder": 1, "subtype": "negative_part", "defines": {"PART": "name"}, "personal": true}],
   (personal parts are rendered per name – keep them small, e.g. only the lettering as a negative part Orca subtracts)
   "slice": { …Body wie POST /api/slice, ohne itemId… }}
Nur Standardbibliothek (Python 3.9)."""
from __future__ import annotations

import collections
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

LO, HI = 4.0, 266.0                  # usable area of the U1 bed (mesh 3…267)
GAP = 3.0
FOOT = (-5.0, 31.6, -5.0, 33.1)      # prime tower (PETG, width 30, brim 5) around its origin, measured 2026-12-12
AIR = 2.0
TOWER = (LO, LO + (FOOT[1] - FOOT[0]) + 2 * AIR, HI - (FOOT[3] - FOOT[2]) - 2 * AIR, HI)
TOWER_XY = (round(TOWER[0] + AIR - FOOT[0], 1), round(TOWER[2] + AIR - FOOT[2], 1))
NAME_OK = re.compile(r"^[\w .,'&+()|-]{1,40}$", re.UNICODE)


def load_stl(path: Path) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """ASCII STL (OpenSCAD) → shared vertices and triangles."""
    num = re.compile(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)")
    idx: dict = {}
    verts: list = []
    tris: list = []
    cur: list = []
    with open(path, encoding="ascii", errors="replace") as f:
        for line in f:
            m = num.search(line)
            if not m:
                continue
            key = tuple(round(float(x), 5) for x in m.groups())
            if key not in idx:
                idx[key] = len(verts)
                verts.append(key)
            cur.append(idx[key])
            if len(cur) == 3:
                if len(set(cur)) == 3:
                    tris.append(tuple(cur))
                cur = []
    return verts, tris


def free(x0: float, x1: float, y0: float, y1: float) -> bool:
    tx0, tx1, ty0, ty1 = TOWER
    inside = LO - 1e-6 <= x0 and x1 <= HI + 1e-6 and LO - 1e-6 <= y0 and y1 <= HI + 1e-6
    return inside and (x1 <= tx0 or x0 >= tx1 or y1 <= ty0 or y0 >= ty1)


def cells(w: float, h: float) -> list[tuple[float, float]]:
    """Centres of the densest even grid for a w × h part (cells on the prime tower dropped), back row first."""
    best: list = []
    for nc in range(1, 20):
        for nr in range(1, 20):
            gx = (HI - LO - nc * w) / max(1, nc - 1)
            gy = (HI - LO - nr * h) / max(1, nr - 1)
            if gx < GAP or gy < GAP:
                continue
            out = []
            for r in range(nr):
                for c in range(nc):
                    x0, y0 = LO + c * (w + gx), LO + r * (h + gy)
                    if free(x0, x0 + w, y0, y0 + h):
                        out.append((x0 + w / 2, y0 + h / 2))
            if len(out) > len(best):
                best = out
    return sorted(best, key=lambda p: (-p[1], p[0]))


def capacity(template_dir: Path) -> int:
    t = json.loads((template_dir / "template.json").read_text())
    w, h = t["footprint"]
    return len(cells(w, h))


def render(openscad: str, scad: Path, out: Path, defines: dict) -> None:
    args = [openscad, "-o", str(out)]
    for k, v in defines.items():
        args += ["-D", f"{k}={json.dumps(v, ensure_ascii=False)}"]
    r = subprocess.run(args + [str(scad)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"OpenSCAD: {(r.stderr or '').strip()[-300:]}")


def build(template_dir: Path, names: list[str], out: Path, log=print) -> dict:
    t = json.loads((template_dir / "template.json").read_text())
    names = [n.strip() for n in names if n.strip()]
    if not names:
        raise ValueError("Keine Namen.")
    for n in names:
        if len(n) > int(t.get("maxLen", 30)) or not NAME_OK.match(n) or '"' in n:
            raise ValueError(f"Name nicht erlaubt: {n[:40]!r}")
    w, h = t["footprint"]
    spots = cells(w, h)
    if len(names) > len(spots):
        raise ValueError(f"{len(names)} Namen, auf eine Platte passen {len(spots)}.")
    scad = template_dir / t["scad"]
    parts = t["parts"]
    work = Path(tempfile.mkdtemp(prefix="nameplate-"))
    meshes: dict = {}

    def mesh_for(pi: int, name: str | None, j: int = -1) -> tuple:
        p = parts[pi]
        key = (pi, name if p.get("personal") else None)
        if key in meshes:
            return meshes[key]
        if p.get("stl"):
            path = template_dir / p["stl"]
        else:
            path = work / f"p{pi}_{j}.stl"          # j: own file per render job (threads)
            d = dict(p.get("defines") or {})
            if p.get("personal"):
                d[t.get("nameVar", "NAME")] = name
            render(t.get("openscad", "openscad"), scad, path, d)
        meshes[key] = load_stl(path)
        return meshes[key]

    # personal parts in parallel (OpenSCAD is single-threaded), the shared ones once
    jobs = [(pi, n) for n in names for pi, p in enumerate(parts) if p.get("personal")]
    jobs += [(pi, None) for pi, p in enumerate(parts) if not p.get("personal")]
    with concurrent.futures.ThreadPoolExecutor(max(1, (os.cpu_count() or 4) - 2)) as ex:
        list(ex.map(lambda ij: mesh_for(ij[1][0], ij[1][1], ij[0]), enumerate(jobs)))
    log(f"{len(names)} Namen gerendert")

    res, cfg_obj, build_s, inst = [], [], [], []
    oid = 1
    for k, name in enumerate(names):
        cx, cy = spots[k]
        ms = [mesh_for(pi, name) for pi in range(len(parts))]
        solid = [m for pi, m in enumerate(ms) if parts[pi].get("subtype", "normal_part") != "negative_part"]
        xs = [v[0] for vs, _ in solid for v in vs]
        ys = [v[1] for vs, _ in solid for v in vs]
        dx, dy = cx - (min(xs) + max(xs)) / 2, cy - (min(ys) + max(ys)) / 2
        ids = []
        for verts, tris in ms:
            vtx = "".join(f'     <vertex x="{x + dx:.4f}" y="{y + dy:.4f}" z="{z:g}"/>\n' for x, y, z in verts)
            tri = "".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a, b, c in tris)
            res.append(f'  <object id="{oid}" type="model">\n   <mesh>\n    <vertices>\n{vtx}    </vertices>\n'
                       f'    <triangles>\n{tri}    </triangles>\n   </mesh>\n  </object>\n')
            ids.append(oid)
            oid += 1
        cid = oid
        oid += 1
        comps = "".join(f'    <component objectid="{i}"/>\n' for i in ids)
        res.append(f'  <object id="{cid}" type="model">\n   <components>\n{comps}   </components>\n  </object>\n')
        build_s.append(f'  <item objectid="{cid}" printable="1"/>\n')
        label = _xml(name.replace("|", " "))
        po = "".join(
            f'    <part id="{ids[pi]}" subtype="{_xml(p.get("subtype", "normal_part"))}">\n      <metadata key="name" value="{_xml(p["name"])}"/>\n'
            f'      <metadata key="extruder" value="{int(p["extruder"])}"/>\n'
            + "".join(f'      <metadata key="{_xml(k2)}" value="{_xml(str(v2))}"/>\n' for k2, v2 in (p.get("settings") or {}).items())
            + '    </part>\n' for pi, p in enumerate(parts))
        cfg_obj.append(f'  <object id="{cid}">\n    <metadata key="name" value="{label}"/>\n'
                       f'    <metadata key="extruder" value="{int(parts[0]["extruder"])}"/>\n{po}  </object>\n')
        inst.append(f'    <model_instance>\n      <metadata key="object_id" value="{cid}"/>\n'
                    f'      <metadata key="instance_id" value="0"/>\n    </model_instance>\n')
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n <metadata name="Application">MakerSlice</metadata>\n'
             ' <resources>\n' + "".join(res) + ' </resources>\n <build>\n' + "".join(build_s) + ' </build>\n</model>\n')
    cfg = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "".join(cfg_obj) + '  <plate>\n    <metadata key="plater_id" value="1"/>\n'
           + "".join(inst) + '  </plate>\n</config>\n')
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
          ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
          ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
          ' <Default Extension="config" ContentType="text/xml"/>\n</Types>\n')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
            '</Relationships>\n')
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/model_settings.config", cfg)
    for f in work.iterdir():
        f.unlink()
    work.rmdir()
    return {"count": len(names), "capacity": len(spots), "towerXY": list(TOWER_XY), "title": t.get("title")}


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def templates(root: Path) -> list[dict]:
    """The templates in root/<id>/template.json – what the website may offer."""
    out = []
    for f in sorted(root.glob("*/template.json")):
        try:
            t = json.loads(f.read_text())
            out.append({"id": f.parent.name, "title": str(t.get("title") or f.parent.name)[:60],
                        "capacity": len(cells(*t["footprint"])), "maxLen": int(t.get("maxLen", 30)),
                        "hint": str(t.get("hint") or "")[:200]})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


if __name__ == "__main__":
    tdir, names_file, out_file = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    print(json.dumps(build(tdir, json.loads(names_file.read_text())["names"], out_file), ensure_ascii=False))
