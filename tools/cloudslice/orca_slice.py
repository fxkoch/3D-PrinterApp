#!/usr/bin/env python3
"""Slice a MakerSlice job with the real OrcaSlicer (headless) – used by the cloud-slice workflow.

Job directory layout (written by the app):
    job.json     {"printer": "snapmakerU1"|"kobraS1", "model": "model.3mf",
                  "process": {orca_key: value}, "filaments": [{"preset", "type", "overrides"}]}
    model.3mf    model (3MF or STL)

Output (same directory):
    result.gcode, result.json (estimate + warnings), orca.log

Profiles are resolved from Orca's own resources and flattened, because the CLI does not resolve
"inherits" chains reliably (wrong material/temperatures otherwise – see snapmaker-u1-toolkit notes).
Only the standard library is used.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PRINTERS = {
    "snapmakerU1": {
        "vendor": "Snapmaker",
        "machine": "Snapmaker U1 (0.4 nozzle)",
        "process": "0.20 Standard @Snapmaker U1 (0.4 nozzle)",
        "filament_tag": "@U1",
        "brand": "Snapmaker",
        # Klipper's heater_bed max_temp on the U1 is 100 °C; Snapmaker's own ASA/ABS @U1 presets ask for 110 °C,
        # which the printer rejects (M140 out of range) – cap every bed temperature.
        "max_bed_temp": 100,
    },
    "kobraS1": {
        "vendor": "Anycubic",
        "machine": "Anycubic Kobra S1 0.4 nozzle",
        "process": "0.20mm Standard @Anycubic Kobra S1 0.4 nozzle",
        "filament_tag": "@Anycubic Kobra S1 0.4 nozzle",
        "brand": "Anycubic",
    },
}

DROP_KEYS = {"inherits", "compatible_printers", "compatible_printers_condition",
             "compatible_prints", "compatible_prints_condition", "instantiation", "setting_id", "base_id"}


class Profiles:
    """Index of every profile JSON (by vendor and name) inside Orca's resources."""

    def __init__(self, resources: Path, vendor: str):
        self.vendor = vendor
        self.index: dict[tuple[str, str], Path] = {}
        for root in (resources / "profiles" / vendor, resources / "profiles" / "OrcaFilamentLibrary"):
            for f in root.rglob("*.json"):
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict) and "name" in data:
                    self.index.setdefault((root.name, data["name"]), f)
        self.library_of = {path: lib for (lib, _), path in self.index.items()}

    def path(self, name: str, prefer: str | None = None) -> Path | None:
        """Like Orca: parents are looked up in the library of the child first."""
        for lib in (prefer, self.vendor, "OrcaFilamentLibrary"):
            if lib and (lib, name) in self.index:
                return self.index[(lib, name)]
        return None

    def flat(self, name: str) -> dict:
        """Profile with its whole inherits chain merged (leaf wins)."""
        chain: list[dict] = []
        seen: set[str] = set()
        current: str | None = name
        library: str | None = None
        while current and current not in seen:
            seen.add(current)
            p = self.path(current, prefer=library)
            library = self.library_of.get(p, library)
            if p is None:
                if not chain:
                    raise SystemExit(f"Profil nicht gefunden: {current}")
                break
            data = json.loads(p.read_text(encoding="utf-8"))
            chain.append(data)
            current = data.get("inherits")
        merged: dict = {}
        for layer in reversed(chain):
            merged.update(layer)
        for k in DROP_KEYS:
            merged.pop(k, None)
        merged["name"] = name
        return merged

    def filaments(self) -> list[tuple[str, dict]]:
        out = []
        for (vendor, name), p in self.index.items():
            if "/filament/" in str(p).replace("\\", "/"):
                out.append((name, p))
        return out


def find_filament(profiles: Profiles, preset: str | None, ftype: str, tag: str, brand: str) -> str:
    """Exact preset if Orca has it, otherwise the printer's own profile for the type, else Generic."""
    if preset and profiles.path(preset):
        return preset
    ftype = (ftype or "PLA").upper()
    candidates = []
    for name, p in profiles.filaments():
        if name.endswith(" base") or name.endswith("@base") or "template" in name.lower():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if raw.get("instantiation") == "false":
                continue
            types = profiles.flat(name).get("filament_type") or []
        except (OSError, ValueError, SystemExit):
            continue
        t = (types[0] if isinstance(types, list) and types else str(types)).upper()
        if t == ftype:
            candidates.append(name)
    special = re.compile(r"support|breakaway|silk|matte|cf|gf|metal|marble|wood|glow|translucent|rapid|hs|high speed|esd|lite",
                         re.IGNORECASE)
    plain = [n for n in candidates if not special.search(n.split("@")[0])]
    for wanted in (f"Generic {ftype} {tag}", f"{brand} {ftype} {tag}", f"Generic {ftype} @System"):
        for n in candidates:
            if n.upper() == wanted.upper():
                return n
    for pool in ([n for n in plain if n.endswith(tag)], [n for n in candidates if n.endswith(tag)],
                 [n for n in plain if n.endswith("@System")], plain, candidates):
        if pool:
            return sorted(pool, key=lambda n: (len(n), n))[0]
    return "Generic PLA @System"


def as_orca(value, like):
    """Formats an override the way the base profile stores it (string or list of strings)."""
    if isinstance(value, bool):
        value = "1" if value else "0"
    if isinstance(like, list):
        if isinstance(value, list):
            return [str(v) for v in value]
        return [str(value)] * max(1, len(like))
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return str(value)


def apply(profile: dict, overrides: dict) -> dict:
    for k, v in (overrides or {}).items():
        profile[k] = as_orca(v, profile.get(k, ""))
    return profile


def propagate_plate_temps(f: dict) -> None:
    """Snapmaker filaments often only set hot_plate_temp; Orca would otherwise print 0 °C for other plates."""
    def zero(v):
        if v is None:
            return True
        if isinstance(v, list):
            return not v or str(v[0]).strip() in ("0", "0.0", "")
        return str(v).strip() in ("0", "0.0", "")
    for suffix in ("", "_initial_layer"):
        hot = f.get("hot_plate_temp" + suffix)
        if hot and not zero(hot):
            for k in ("textured_plate_temp", "eng_plate_temp", "cool_plate_temp"):
                if zero(f.get(k + suffix)):
                    f[k + suffix] = hot


def cap_bed_temps(f: dict, limit: int | None) -> None:
    """Every plate temperature (all plate types, first and other layers) at most the printer's bed limit."""
    if not limit:
        return
    for k in list(f):
        if k.endswith("_plate_temp") or k.endswith("_plate_temp_initial_layer"):
            v = f[k]
            vals = v if isinstance(v, list) else [v]
            capped = []
            for x in vals:
                try:
                    capped.append(str(min(int(float(str(x))), limit)) if str(x).strip() else x)
                except ValueError:
                    capped.append(x)
            f[k] = capped if isinstance(v, list) else capped[0]


def find_resources(orca_bin: Path, vendor: str, explicit: Path | None = None) -> Path:
    """Folder whose profiles/<vendor>/machine holds the JSON profiles.

    Since OrcaSlicer 2.5 the AppImage packs every vendor into a <vendor>.opc container; the workflow then
    checks out the JSON files of the same version from the OrcaSlicer repository and passes them here."""
    candidates = ([explicit] if explicit else []) + [orca_bin.parent.parent / "resources", orca_bin.parent / "resources"]
    for cand in candidates:
        if (cand / "profiles" / vendor / "machine").is_dir():
            return cand
    raise SystemExit(f"Orca-Profile ({vendor}) nicht gefunden: {', '.join(str(c) for c in candidates)}")


def parse_metadata(gcode: Path) -> dict:
    meta: dict = {}
    pattern = re.compile(r"^; ([^=]+?) = (.*)$")
    with gcode.open("r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            m = pattern.match(line.rstrip("\n"))
            if m:
                meta[m.group(1)] = m.group(2)
            if i > 400 and len(meta) > 20:
                break
    # Estimates are in the footer for Orca.
    size = gcode.stat().st_size
    with gcode.open("rb") as fh:
        fh.seek(max(0, size - 200_000))
        for raw in fh.read().decode("utf-8", "replace").splitlines():
            m = pattern.match(raw)
            if m:
                meta[m.group(1)] = m.group(2)
    return meta


def seconds(text: str | None) -> int | None:
    if not text:
        return None
    total = 0
    for value, unit in re.findall(r"(\d+)\s*([dhms])", text):
        total += int(value) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return total or None


RANGE_ERROR = re.compile(r"^\s*([A-Za-z0-9_]+): (\S+) not in range \[([^,\]]+), ([^\]]+)\]", re.M)


def out_of_range(log: str) -> dict[str, tuple[float, float]]:
    """Keys Orca refused in a project's settings ("Param values in 3mf/config error: key: v not in range [a, b]")."""
    found = {}
    for key, _value, lo, hi in RANGE_ERROR.findall(log):
        try:
            found[key] = (float(lo), float(hi))
        except ValueError:
            continue
    return found


def clamp_text(text: str, lo: float, hi: float) -> str:
    try:
        v = float(text.rstrip("%"))
    except ValueError:
        return text
    if lo <= v <= hi:
        return text
    c = min(max(v, lo), hi)
    s = str(int(c)) if c == int(c) else f"{c:g}"
    return s + ("%" if text.endswith("%") else "")


def fix_project_ranges(model: Path, bad: dict[str, tuple[float, float]], target: Path) -> list[str]:
    """Copy a 3MF with every refused value pulled into Orca's range (project and per-object settings).

    MakerWorld projects from Bambu Studio carry values Orca rejects outright (e.g. raft_first_layer_expansion -1 =
    "automatic" in Bambu Studio) – the CLI then slices nothing at all. Returns the keys changed."""
    import zipfile
    changed = []
    with zipfile.ZipFile(model) as zin, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            name = info.filename.lower()
            if name.endswith("project_settings.config"):
                try:
                    cfg = json.loads(data)
                except ValueError:
                    cfg = None
                if isinstance(cfg, dict):
                    for key, (lo, hi) in bad.items():
                        if key not in cfg:
                            continue
                        old = cfg[key]
                        new = [clamp_text(str(x), lo, hi) for x in old] if isinstance(old, list) \
                            else clamp_text(str(old), lo, hi)
                        if new != old:
                            cfg[key] = new
                            changed.append(key)
                    data = json.dumps(cfg, indent=4).encode()
            elif name.endswith("model_settings.config"):
                text = data.decode("utf-8", "replace")
                for key, (lo, hi) in bad.items():
                    pat = re.compile(r'(key="%s" value=")([^"]*)(")' % re.escape(key))
                    text, n = pat.subn(lambda m: m.group(1) + clamp_text(m.group(2), lo, hi) + m.group(3), text)
                    if n and key not in changed:
                        changed.append(key)
                data = text.encode()
            zout.writestr(info, data)
    return changed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("job_dir", type=Path)
    ap.add_argument("--orca", type=Path, required=True)
    ap.add_argument("--timeout", type=int, default=1500)
    ap.add_argument("--datadir", type=Path, default=os.environ.get("ORCA_DATADIR") or None,
                    help="Orca's data folder (logs, cache) – the Mac slicer runs without a desktop session and needs one")
    ap.add_argument("--resources", type=Path, default=os.environ.get("ORCA_RESOURCES") or None,
                    help="Orca resources folder with the JSON profiles (default: next to the binary)")
    args = ap.parse_args()

    job_dir: Path = args.job_dir
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    printer = PRINTERS[job.get("printer", "snapmakerU1")]
    resources = find_resources(args.orca, printer["vendor"], args.resources)
    profiles = Profiles(resources, printer["vendor"])

    work = job_dir / "profiles"
    work.mkdir(exist_ok=True)
    # The flattened profiles keep their system identity, and process and filaments name the printer
    # explicitly: the CLI refuses a process it cannot match to the printer (exit -17).
    compat = {"compatible_printers": [printer["machine"]], "compatible_printers_condition": ""}
    machine = profiles.flat(printer["machine"])
    machine.update({"type": "machine", "from": "system"})
    apply(machine, job.get("machine", {}))
    process = profiles.flat(printer["process"])
    process.update({"type": "process", "from": "system", **compat})
    apply(process, job.get("process", {}))
    (work / "machine.json").write_text(json.dumps(machine, indent=1))
    (work / "process.json").write_text(json.dumps(process, indent=1))

    filament_paths = []
    used_presets = []
    for i, entry in enumerate(job.get("filaments") or [{"type": "PLA"}]):
        preset = find_filament(profiles, entry.get("preset"), entry.get("type", "PLA"),
                               printer["filament_tag"], printer["brand"])
        f = profiles.flat(preset)
        f.update({"type": "filament", "from": "system", **compat})
        propagate_plate_temps(f)
        apply(f, entry.get("overrides", {}))
        cap_bed_temps(f, printer.get("max_bed_temp"))
        p = work / f"filament_{i + 1}.json"
        p.write_text(json.dumps(f, indent=1))
        filament_paths.append(str(p))
        used_presets.append(preset)

    model = job_dir / job.get("model", "model.3mf")
    out_dir = job_dir / "out"
    out_dir.mkdir(exist_ok=True)
    cmd = [str(args.orca),
           "--load-settings", f"{work / 'machine.json'};{work / 'process.json'}",
           "--load-filaments", ";".join(filament_paths),
           "--allow-newer-file", "--debug", "2",
           "--outputdir", str(out_dir),
           "--slice", str(job.get("plate", 0)),
           str(model)]
    if args.datadir:
        args.datadir.mkdir(parents=True, exist_ok=True)
        cmd[1:1] = ["--datadir", str(args.datadir)]
    if job.get("arrange"):
        cmd[1:1] = ["--arrange", "1"]
    elif job.get("keepPositions"):
        # Objects placed by the user (slice page): the CLI arranges STL files and 3MF files from other programs on its
        # own ("auto") – switched off, every object stays exactly where it was put.
        cmd[1:1] = ["--arrange", "0"]
    env = dict(os.environ)

    def run(command: list[str]) -> subprocess.CompletedProcess:
        print("Orca:", " ".join(command), flush=True)
        p = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           env=env, timeout=args.timeout)
        print(p.stdout[-6000:])
        return p

    proc = run(cmd)
    log = proc.stdout
    produced = sorted(out_dir.glob("*.gcode"), key=lambda p: p.stat().st_mtime, reverse=True)
    # Projects from MakerWorld / Bambu Studio may carry values Orca refuses outright ("… not in range"): pull them
    # into range in a copy of the 3MF and try once more – the model and everything else stay as they are.
    bad = out_of_range(proc.stdout) if not produced and model.suffix.lower() == ".3mf" else {}
    if bad:
        fixed = model.with_name(model.stem + "_orca.3mf")
        changed = fix_project_ranges(model, bad, fixed)
        if changed:
            print("Projektwerte außerhalb von Orcas Bereich angepasst:", ", ".join(changed), flush=True)
            cmd[cmd.index(str(model))] = str(fixed)
            model = fixed
            proc = run(cmd)
            log += "\n--- retry with values pulled into range ---\n" + proc.stdout
            produced = sorted(out_dir.glob("*.gcode"), key=lambda p: p.stat().st_mtime, reverse=True)
    # Projects from MakerWorld / Bambu Studio are placed for another bed (or another plate of a multi-plate
    # project): Orca then finds nothing inside the U1's print volume. Arrange them on this bed and try once more.
    # "return -50" = no object on the plate at all (a 3MF from OpenSCAD lies around 0/0 when kept in place).
    outside = "fully inside the print volume" in proc.stdout or "return -50" in proc.stdout
    if not produced and outside and not job.get("arrange"):
        print("Objekte liegen außerhalb der Druckplatte – ordne sie neu an und versuche es erneut.", flush=True)
        base = cmd[:]
        if "--arrange" in base:                       # drop "--arrange 0" – the later flag would win
            i = base.index("--arrange")
            del base[i:i + 2]
        retry = base[:1] + ["--arrange", "1", "--allow-rotations"] + base[1:]
        proc = run(retry)
        log += "\n--- retry with --arrange 1 --allow-rotations ---\n" + proc.stdout
        produced = sorted(out_dir.glob("*.gcode"), key=lambda p: p.stat().st_mtime, reverse=True)
    (job_dir / "orca.log").write_text(log)

    result = {"ok": False, "returncode": proc.returncode, "presets": {
        "machine": printer["machine"], "process": printer["process"], "filaments": used_presets}}
    warnings = [l.strip() for l in proc.stdout.splitlines() if "warning" in l.lower()][:20]
    result["warnings"] = warnings
    if not produced or produced[0].stat().st_size == 0:
        tail = "\n".join(proc.stdout.strip().splitlines()[-15:])
        result["error"] = f"OrcaSlicer hat keinen G-Code erzeugt (Code {proc.returncode}).\n{tail}"
        (job_dir / "result.json").write_text(json.dumps(result, indent=1))
        print(result["error"], file=sys.stderr)
        return 1
    gcode = job_dir / "result.gcode"
    produced[0].replace(gcode)
    # OrcaSlicer CLI without a desktop session (the Mac slicer) writes no thumbnails: draw our own, so the library and
    # the printer's display show a picture (GitHub's runner renders them itself – then nothing happens here)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import gcode_thumbs
        if gcode_thumbs.add(str(gcode)):
            print("Vorschaubild selbst gezeichnet (Orca hat keins geschrieben)")
    except Exception as e:  # noqa: BLE001 – a picture must never cost the slice
        print(f"Vorschaubild nicht möglich: {e}", file=sys.stderr)
    # What every object takes (filament per head, share of the time) for the cost per kind of part in the print
    # report – computed here, where a pass over the file is cheap, and read by the hub from the end of the file.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import gcode_parts
        n = gcode_parts.add(str(gcode))
        if n:
            print(f"Teile-Bilanz angehängt ({n} Objekte)")
    except Exception as e:  # noqa: BLE001 – never costs the slice
        print(f"Teile-Bilanz nicht möglich: {e}", file=sys.stderr)
    meta = parse_metadata(gcode)
    result.update({
        "ok": True,
        "bytes": gcode.stat().st_size,
        "seconds": seconds(meta.get("estimated printing time (normal mode)") or meta.get("model printing time")),
        "filament_g": meta.get("filament used [g]") or meta.get("total filament used [g]"),
        "filament_mm": meta.get("filament used [mm]"),
        "layers": meta.get("total layer number") or meta.get("total layers count"),
        "printer_model": meta.get("printer_model"),
        "filament_type": meta.get("filament_type"),
    })
    (job_dir / "result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
