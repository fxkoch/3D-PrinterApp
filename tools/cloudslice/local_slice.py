"""Slice on this Mac with the installed OrcaSlicer instead of GitHub Actions – the same job as netzpi builds it
(settings check, head map, bed contact, material/surface rules, saved calibration values, manifest) and the same
tools/cloudslice/orca_slice.py, then the G-code goes into the netzpi library and, if wanted, onto the printer
(upload only, never started).

    python3 tools/cloudslice/local_slice.py model.3mf body.json [--name NAME] [--printer-upload]

body.json: what the slice page sends to POST /api/slice (printerModel, quality, filaments, filamentMap, options …).
Needs: /Applications/OrcaSlicer.app (2.5.x), the Snapmaker + OrcaFilamentLibrary JSON profiles of the same version
(--resources, default /private/tmp/claude-501/orca-src-2.5.3/resources), ssh access to netzpi (felix@192.168.68.76)."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web" / "server"))

from makerslice_web.cloud import jobs, orcajob  # noqa: E402
from makerslice_web.calibration.store import ORCA_KEYS  # noqa: E402
from makerslice_web.library.store import inspect  # noqa: E402

PI = "felix@192.168.68.76"
# The profiles the Mac slice worker keeps for good. A copy under /private/tmp was emptied by macOS after three days
# (2026-12-18: "Profil nicht gefunden: Snapmaker U1"); OrcaSlicer.app itself ships them packed, not as JSON.
RESOURCES = Path(os.environ.get("ORCA_RESOURCES") or Path.home() / "Library/Application Support/MakerSlice/slice-worker/resources")
ORCA = Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer")
OWNER = 'OWNER=$(sudo -n python3 -c "import json;print(json.load(open(\'/var/lib/private/makerslice-web/users.json\'))[\'owner\'])")'
CURL = ('c() { curl -s -H "Tailscale-User-Login: $OWNER" -H "Host: netzpi.taild99820.ts.net" '
        '-H "Origin: https://netzpi.taild99820.ts.net" -H "X-MakerSlice: 1" "$@"; }')


def pi(script: str, data: bytes | None = None) -> str:
    """Runs a bash script on netzpi with the owner's API helper `c` and base URL $B."""
    full = f"{OWNER}; {CURL}; B=http://127.0.0.1:8095; {script}"
    return subprocess.run(["ssh", "-o", "BatchMode=yes", PI, "bash -c " + shlex.quote(full)], input=data,
                          capture_output=True, check=True).stdout.decode()


def saved_calibration(printer: str) -> dict:
    try:
        return (json.loads(pi("c $B/api/calibration")).get("results") or {}).get(printer, {})
    except (subprocess.CalledProcessError, ValueError):
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    ap.add_argument("body", type=Path)
    ap.add_argument("--name")
    ap.add_argument("--resources", type=Path, default=RESOURCES,
                    help="Orca resources with the JSON profiles (default: $ORCA_RESOURCES, else the Mac slice worker's copy)")
    ap.add_argument("--printer-upload", action="store_true", help="also upload to the printer (never starts)")
    ap.add_argument("--out", type=Path, help="also keep a copy of the G-code here (to check it before the printer upload)")
    ap.add_argument("--no-library", action="store_true", help="only slice (with --out): nothing goes to netzpi")
    ap.add_argument("--bed-after", type=int, help="bed °C from layer 2 for every filament (test plates; layer 1 unchanged)")
    ap.add_argument("--filament", action="append", default=[], metavar="KEY=VALUE",
                    help="Orca filament setting for every filament (test plates), e.g. filament_z_hop=0.25; repeatable")
    a = ap.parse_args()
    body = json.loads(a.body.read_text())
    name = a.name or a.model.stem
    fmt = a.model.suffix.lstrip(".").lower()
    meta = inspect(a.model, fmt)
    it = {"id": "local", "name": name, "format": fmt, "kind": meta["kind"], "projectFilaments": meta["projectFilaments"]}
    mgr = jobs.SliceManager.__new__(jobs.SliceManager)
    s = mgr._settings(body, it)
    work = Path(tempfile.mkdtemp(prefix="makerslice-local-"))
    job_dir = work / "job"
    job_dir.mkdir()
    # model as netzpi prepares it (head map rewritten, layout kept only when it lies on the bed)
    if fmt == "3mf" and s.get("filamentMap"):
        jobs.remap_extruders(a.model, job_dir / "model.3mf", s["filamentMap"])
        model_name = "model.3mf"
    else:
        model_name = f"model.{fmt}"
        shutil.copy(a.model, job_dir / model_name)
    if fmt == "3mf" and not s.get("arrange") and not s.get("placement"):
        s["keepPositions"] = jobs.on_bed(job_dir / model_name, orcajob.BED[s["printerModel"]])
    used = [s["head"]] if fmt in ("stl", "obj") else list(range(len(s["filaments"])))
    touching = None
    if fmt == "3mf":
        ext = jobs.touching_extruders(a.model)
        if ext:
            fmap = s.get("filamentMap") or list(range(len(s["filaments"])))
            touching = sorted({fmap[e - 1] if 0 < e <= len(fmap) else e - 1 for e in ext})
    tip_process, tip_fil, tips, hints = orcajob.material_tips(s, s["filaments"], used, touching)
    cal = saved_calibration(s["printerModel"])
    extra = []
    for k, f in enumerate(s["filaments"]):
        base = {"filament_z_hop": "0.4", "filament_z_hop_types": "Normal Lift"} if s["printerModel"] == "snapmakerU1" else {}
        over = {}
        for kind, v in (cal.get(f["type"]) or {}).items():
            key = ORCA_KEYS[kind]
            over[key] = str(int(v["value"])) if kind == "temperature" else f"{v['value']:g}"
            if kind == "pressureAdvance":
                over["enable_pressure_advance"] = "1"
        o = {**base, **tip_fil[k], **over}
        o.update(dict(kv.split("=", 1) for kv in a.filament))
        if a.bed_after:
            o.update({key: str(a.bed_after) for key in orcajob.BED_KEYS if not key.endswith("_initial_layer")})
        if s["printerModel"] == "snapmakerU1" and "pressure_advance" not in o:
            o["enable_pressure_advance"] = "0"
        extra.append(o)
    (job_dir / "job.json").write_bytes(orcajob.manifest(
        s, name=name, model=model_name, plate=s["plate"], arrange=s["arrange"], filaments=s["filaments"],
        process_extra={**tip_process, **s.get("options", {})}, filament_extra=extra))
    print("Regeln:", *tips, sep="\n  ✓ ")
    for h_ in hints:
        print("  •", h_)
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, str(ROOT / "tools/cloudslice/orca_slice.py"), str(job_dir), "--orca", str(ORCA),
                        "--resources", str(a.resources)], capture_output=True, text=True)
    info = json.loads((job_dir / "result.json").read_text()) if (job_dir / "result.json").exists() else {}
    gcode = job_dir / "result.gcode"
    if not info.get("ok") or not gcode.exists():
        print(r.stdout[-3000:], r.stderr[-2000:])
        print("Slicen fehlgeschlagen:", info.get("error"))
        return 1
    mats = sorted({s["filaments"][h_]["type"] for h_ in s["printingHeads"]})
    out_name, file_name = orcajob.result_name(name, s["quality"], "+".join(mats))
    print(f"Gesliced in {time.monotonic() - t0:.0f} s: {file_name} · {round((info.get('seconds') or 0) / 60)} min · "
          f"{info.get('filament_g')} g")
    from makerslice_web import gcodecheck, preflight, speedlock
    if speedlock.ENABLED and s["printerModel"] == "snapmakerU1":   # only with quiet = half speed (API.md 22)
        print(f"{speedlock.TIP} ({speedlock.apply(gcode)} Abschnitte)")
    from makerslice_web import endview
    if s["printerModel"] == "snapmakerU1" and endview.apply(gcode):   # bed 30 mm down at the end (API.md 22.3)
        print(endview.TIP)
    for w in gcodecheck.check_file(gcode):
        print("  ⚠", w)
    check = preflight.scan(gcode)                     # Vorab-Check (API.md 21): rules from real prints
    if check:
        print(f"Vorab-Check ({check['label']}, Bett {check['bed']['first']}/{check['bed']['after']} °C):",
              *(check["hints"] or ["keine bekannte Fehlerquelle"]), sep="\n  • ")
    if a.out:
        shutil.copy(gcode, a.out)
        print("Kopie:", a.out)
    if a.no_library:
        shutil.rmtree(work, ignore_errors=True)
        return 0
    # into the netzpi library (name = what the website shows), then optionally onto the printer
    from urllib.parse import quote
    old = pi("c $B/api/library | python3 -c \"import json,sys;d=json.load(sys.stdin);"
             f"[print(i['id']) for i in d.get('items',d) if i['name']=={out_name!r}]\"").split()
    for oid in old:                                   # the newer slice replaces the older one
        pi(f"c -X DELETE -o /dev/null $B/api/library/{oid}")
    res = pi(f'c -X POST -H "Content-Type: application/octet-stream" --data-binary @- "$B/api/library/upload?name={quote(file_name)}"',
             gcode.read_bytes())
    item = json.loads(res)["item"]
    print("Bibliothek:", item["id"], item["name"])
    good = (item.get("check") or {}).get("good")      # the difference to the print marked „Gut geworden“
    if good:
        print(f"Gegenüber dem guten Druck „{good['file']}“:", *(good["lines"] or ["gleiche Einstellungen"]), sep="\n  – ")
    if a.printer_upload:
        pid = pi("c $B/api/printers | python3 -c \"import json,sys;d=json.load(sys.stdin);"
                 "print([p['id'] for p in d['printers'] if p['model']=='snapmakerU1'][0])\"").strip()
        code = pi(f'c -X POST -H "Content-Type: application/json" -d \'{{"printerId":"{pid}","mode":"upload"}}\' '
                  f'-o /dev/null -w "%{{http_code}}" $B/api/library/{item["id"]}/send')
        print("Auf den Drucker (nur hochladen):", code)
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
