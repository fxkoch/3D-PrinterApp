"""Saved filament calibration results: calibration.json in the state dir (0600),
{"version": 1, "results": {printer model: {material key: {kind: {"value": v, "at": unix time}}}}}.
`overrides()` turns them into Orca filament keys for every later web slice."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .plans import KINDS, material_key

ORCA_KEYS = {"temperature": "nozzle_temperature", "flow": "filament_flow_ratio",
             "pressureAdvance": "pressure_advance", "maxFlow": "filament_max_volumetric_speed"}


class CalibrationStore:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "calibration.json"
        self.results: dict = {}

    def load(self) -> None:
        try:
            self.results = json.loads(self.path.read_text(encoding="utf-8")).get("results", {})
        except (OSError, ValueError):
            self.results = {}

    def save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(".calibration.json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "results": self.results}, f, indent=1)
        os.replace(tmp, self.path)

    def put(self, printer: str, material: str, kind: str, value: float) -> None:
        if kind not in KINDS or not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError("kind/value")
        self.results.setdefault(printer, {}).setdefault(material_key(material), {})[kind] = \
            {"value": float(value), "at": int(time.time())}
        self.save()

    def remove(self, printer: str, material: str, kind: str | None = None) -> None:
        mats = self.results.get(printer, {})
        key = material_key(material)
        if kind is None:
            mats.pop(key, None)
        else:
            mats.get(key, {}).pop(kind, None)
        self.save()

    def get(self, printer: str, material: str) -> dict:
        return {k: v["value"] for k, v in self.results.get(printer, {}).get(material_key(material), {}).items()}

    def overrides(self, printer: str, material: str) -> dict:
        """Orca filament overrides from the saved values (strings, as orcajob writes them)."""
        out = {}
        for kind, value in self.get(printer, material).items():
            key = ORCA_KEYS[kind]
            out[key] = str(int(value)) if kind == "temperature" else f"{value:g}"
            if kind == "temperature":
                out["nozzle_temperature_initial_layer"] = str(int(value))
            if kind == "pressureAdvance":
                out["enable_pressure_advance"] = "1"
        return out
