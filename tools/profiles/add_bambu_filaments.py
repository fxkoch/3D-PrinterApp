#!/usr/bin/env python3
"""Adds Bambu Lab filament profiles for one printer to SliceKit/Resources/filaments.json.

    python3 tools/profiles/add_bambu_filaments.py <OrcaSlicer>/resources p1s
    python3 tools/profiles/add_bambu_filaments.py <OrcaSlicer>/resources a1

p1s: the P1S shares the X1C's hotend, so Bambu's own filament presets for the X1C apply (a P1S-specific preset wins when
it exists). a1: Bambu's presets "@BBL A1" (the A1 has its own hotend; the A1 mini's "@BBL A1M" presets are not used).
Existing entries of that printer are replaced, all other entries stay as they are.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "cloudslice"))
from build_filaments import OUT, entry  # noqa: E402
from orca_slice import Profiles  # noqa: E402

# Preset suffixes per printer scope, the preferred one last.
SUFFIXES = {
    "p1s": ["@BBL X1C", "@BBL P1S"],
    "a1": ["@BBL A1"],
}


def main():
    resources, scope = Path(sys.argv[1]), sys.argv[2]
    suffixes = SUFFIXES[scope]
    bbl = Profiles(resources, "BBL")
    names = sorted(n for (lib, n) in bbl.index if lib == "BBL")
    chosen = {}
    for n in names:
        rank = next((i for i, s in enumerate(suffixes) if n.endswith(s)), None)
        if rank is None:
            continue
        base = n.rsplit("@", 1)[0].strip()
        if base not in chosen or rank >= chosen[base][0]:
            chosen[base] = (rank, n)
    entries = []
    for _, n in chosen.values():
        e = entry(bbl, n, scope)
        if e:
            e["source"] = f"OrcaSlicer (Bambu Lab): {n}"
            entries.append(e)
    data = [e for e in json.loads(OUT.read_text(encoding="utf-8")) if e.get("printer") != scope]
    OUT.write_text(json.dumps(data + entries, indent=1, ensure_ascii=False))
    print(len(entries), f"{scope}-Profile hinzugefügt,", len(data), "andere unverändert")


if __name__ == "__main__":
    main()
