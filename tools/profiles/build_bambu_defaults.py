#!/usr/bin/env python3
"""Writes SliceKit/Resources/<scope>_process_defaults.json: the values of Bambu's own "0.20mm Standard" process for every
slicer option the app knows, so the Bambu printers get the same expert settings as the other printers.

    python3 tools/profiles/build_bambu_defaults.py <OrcaSlicer>/resources p1s   # "0.20mm Standard @BBL X1C" (shared by the P1S)
    python3 tools/profiles/build_bambu_defaults.py <OrcaSlicer>/resources a1    # "0.20mm Standard @BBL A1"
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "cloudslice"))
from orca_slice import Profiles  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "Packages/MakerSliceCore/Sources/SliceKit"
PROCESS = {"p1s": "0.20mm Standard @BBL X1C", "a1": "0.20mm Standard @BBL A1"}


def main():
    scope = sys.argv[2]
    process = Profiles(Path(sys.argv[1]), "BBL").flat(PROCESS[scope])
    keys = set(re.findall(r'SlicerOption\(key: "([^"]+)"', (ROOT / "Settings/SlicerOptions.generated.swift").read_text()))
    out = {}
    for k in keys:
        if k in process:
            v = process[k]
            out[k] = str(v[0] if isinstance(v, list) and v else v)
    (ROOT / f"Resources/{scope}_process_defaults.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, sort_keys=True))
    print(len(out), "von", len(keys), "Optionen mit Bambu-Wert")


if __name__ == "__main__":
    main()
