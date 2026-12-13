"""Zerschneiden (cloud/meshcut.py): manual cuts, dowels, laying cut faces flat, model size – no printer, no slicer."""
from __future__ import annotations

import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

import support  # noqa: F401 – import path

from makerslice_web.cloud import meshcut


def box_stl(path: Path, sx: float, sy: float, sz: float) -> None:
    """Closed box 0..sx × 0..sy × 0..sz as binary STL (12 triangles, outward normals)."""
    v = [(x, y, z) for x in (0, sx) for y in (0, sy) for z in (0, sz)]
    quads = [(0, 2, 6, 4), (1, 5, 7, 3), (0, 4, 5, 1), (2, 3, 7, 6), (0, 1, 3, 2), (4, 6, 7, 5)]
    tris = []
    for a, b, c, d in quads:
        tris += [(v[a], v[b], v[c]), (v[a], v[c], v[d])]
    with path.open("wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(tris)))
        for t in tris:
            f.write(struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *p) for p in t) + b"\0\0")


def objects_in(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        cfg = z.read("Metadata/model_settings.config").decode()
    return sorted({line.split('value="')[1].split('"')[0] for line in cfg.splitlines()
                   if 'key="name"' in line and "Loch" not in line})


class ManualCutTests(unittest.TestCase):
    def run_cut(self, size, cuts, **kw):
        d = Path(tempfile.mkdtemp())
        stl = d / "box.stl"
        box_stl(stl, *size)
        params = {"input": str(stl), "format": "stl", "bed": [270, 270, 270], "outDir": str(d), "name": "Box",
                  "head": 0, "cuts": cuts, **kw}
        return meshcut.run(params), d

    def test_size_of_a_model(self):
        d = Path(tempfile.mkdtemp())
        box_stl(d / "b.stl", 40, 30, 120)
        r = meshcut.run({"mode": "bounds", "input": str(d / "b.stl"), "format": "stl"})
        self.assertEqual(r["size"], [40.0, 30.0, 120.0])

    def test_one_cut_across_the_height_with_dowels(self):
        r, d = self.run_cut((60, 60, 100), [{"axis": 2, "at": 50}])
        self.assertEqual(r["pieces"], 2)
        self.assertGreaterEqual(r["pins"], 1, "dowels in a 60 × 60 mm face")
        names = objects_in(Path(r["plates"][0]["file"]))
        self.assertEqual(sum("Teil" in n for n in names), 2)
        self.assertEqual(sum("Dübel" in n for n in names), r["pins"])

    def test_cut_without_dowels_and_two_cuts(self):
        r, _ = self.run_cut((120, 40, 40), [{"axis": 0, "at": 40}, {"axis": 0, "at": 80}], dowels=False)
        self.assertEqual((r["pieces"], r["pins"]), (3, 0))

    def test_sideways_cut_lies_flat_on_the_bed(self):
        tris = []
        d = Path(tempfile.mkdtemp())
        box_stl(d / "b.stl", 100, 20, 60)
        tris = meshcut.load({"input": str(d / "b.stl"), "format": "stl"})
        pieces, _, _ = meshcut.manual_split(tris, [{"axis": 0, "at": 30}])
        flat = [meshcut.lay_flat(p) for p in pieces]
        heights = sorted(round(meshcut.bounds(p["tris"])[1][2] - meshcut.bounds(p["tris"])[0][2], 3) for p in flat)
        self.assertEqual(heights, [30.0, 70.0], "the cut direction became the height: cut face on the bed")
        lo = meshcut.bounds(flat[0]["tris"])[0]
        self.assertTrue(all(len(h) for h in flat[0]["holes"]), "dowel holes turned with the piece")
        self.assertIsNotNone(lo)
        # a horizontal cut keeps the orientation (the original bottom stays on the bed)
        pieces, _, _ = meshcut.manual_split(tris, [{"axis": 2, "at": 20}])
        self.assertEqual([meshcut.lay_flat(p)["tris"] is p["tris"] for p in pieces], [True, True])

    def test_piece_still_too_large_is_refused(self):
        with self.assertRaises(ValueError):
            self.run_cut((400, 40, 40), [{"axis": 2, "at": 20}])


if __name__ == "__main__":
    unittest.main()
