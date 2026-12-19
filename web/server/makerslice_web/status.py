"""PrinterStatus as a dataclass with to_json() (API.md 4.2) and the parsers: apply_moonraker (incl. multiACE `ace`, U1
`purifier`, GoKlipper's empty objects), apply_anycubic, apply_bambu. Port of PrinterStatus.kt / PrinterStatus.swift."""
from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field

from .constants import JOB_STATES


def num(v) -> float | None:
    """A JSON number however the printer wrote it (number, numeric string, boolean) – Json.kt jsonNumber."""
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    if isinstance(v, str):
        try:
            f = float(v.strip())
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def sval(d: dict, key: str) -> str | None:
    v = d.get(key) if isinstance(d, dict) else None
    return v if isinstance(v, str) else None


def nonempty(v) -> str | None:
    return v if isinstance(v, str) and v else None


def obj(d, key: str) -> dict | None:
    v = d.get(key) if isinstance(d, dict) else None
    return v if isinstance(v, dict) else None


def arr(d, key: str) -> list:
    v = d.get(key) if isinstance(d, dict) else None
    return v if isinstance(v, list) else []


def hex_color(v) -> str | None:
    """"#RRGGBB" from "RRGGBBAA", "#rrggbb" or an [r, g, b] array."""
    if isinstance(v, str):
        s = v.replace("#", "")
        if len(s) >= 6 and re.fullmatch(r"[0-9A-Fa-f]+", s[:6]):
            return "#" + s[:6].upper()
        return None
    if isinstance(v, list) and len(v) >= 3:
        c = [max(0, min(255, int(num(x) or 0))) for x in v[:3]]
        return "#%02X%02X%02X" % tuple(c)
    return None


@dataclass
class Heater:
    temperature: float = 0.0
    target: float = 0.0

    def to_json(self) -> dict:
        return {"temperature": round(self.temperature, 1), "target": round(self.target, 1)}


@dataclass
class LoadedFilament:
    present: bool
    vendor: str | None = None
    type: str | None = None
    subType: str | None = None  # noqa: N815
    color: str | None = None

    @property
    def display_name(self) -> str:
        if not self.present:
            return "Leer"
        parts = [p for p in (self.vendor, self.type, self.subType) if p and p != "NONE"]
        return " ".join(parts) or "Unbekannt"

    def to_json(self) -> dict:
        return {"present": self.present, "vendor": self.vendor, "type": self.type, "subType": self.subType,
                "color": self.color, "displayName": self.display_name}


@dataclass
class FilamentBox:
    temperature: float | None = None
    humidity: float | None = None
    drying: bool = False
    dryingTarget: float | None = None  # noqa: N815
    dryingRemainingMinutes: float | None = None  # noqa: N815
    activeSlot: int | None = None  # noqa: N815

    def to_json(self) -> dict:
        return dict(self.__dict__)


@dataclass
class AceSlot:
    index: int
    present: bool
    material: str | None = None
    color: str | None = None

    def to_json(self) -> dict:
        return dict(self.__dict__)


@dataclass
class AceUnit:
    index: int
    model: str
    kind: str | None
    connected: bool
    humidity: float | None = None
    temperature: float | None = None
    drying: bool = False
    dryingTarget: float | None = None  # noqa: N815
    dryingRemainingMinutes: float | None = None  # noqa: N815
    slots: list[AceSlot] = field(default_factory=list)

    def to_json(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "slots"}
        d["slots"] = [s.to_json() for s in self.slots]
        return d


@dataclass
class MultiACE:
    mode: str
    units: list[AceUnit]
    headSlots: list[AceSlot | None]  # noqa: N815
    swapInProgress: bool  # noqa: N815
    # Not in the JSON: which ACE box (unit index) feeds head k (multiACE head_source.ace_index), None when unknown –
    # plans.box_materials needs it to tell the boxes apart.
    headUnits: list[int | None] = field(default_factory=list)  # noqa: N815

    def to_json(self) -> dict:
        return {"mode": self.mode, "isMultiMode": self.mode in ("multi", "head"), "swapInProgress": self.swapInProgress,
                "units": [u.to_json() for u in self.units],
                "headSlots": [s.to_json() if s else None for s in self.headSlots]}


@dataclass
class Purifier:
    mode: str
    exhaustPercent: float  # noqa: N815
    innerPercent: float  # noqa: N815
    filterHours: float  # noqa: N815
    # Raw values for the Leise-Modus (not in the JSON): mode number, base fan speeds 0..1, chamber targets.
    modeId: int = 0  # noqa: N815
    exhaustBase: float = 0.0  # noqa: N815
    innerBase: float = 0.0  # noqa: N815
    desiredTemp: float = 0.0  # noqa: N815
    criticalTemp: float = 0.0  # noqa: N815

    def to_json(self) -> dict:
        return {"mode": self.mode, "exhaustPercent": round(self.exhaustPercent, 1),
                "innerPercent": round(self.innerPercent, 1), "filterHours": round(self.filterHours, 1)}


PURIFIER_MODES = {0: "Leerlauf", 1: "Abluft (kühlt die Kammer)", 2: "Vorheizen (Umluft)", 3: "Umluft (Filter)"}

# Objects requested from Klipper (PrinterStatus.swift queryObjects + the U1's cavity LED for the light switch).
QUERY_OBJECTS = ["print_stats", "virtual_sdcard", "display_status", "heater_bed", "extruder", "extruder1", "extruder2",
                 "extruder3", "toolhead", "gcode_move", "print_task_config", "ace", "purifier", "fan", "led cavity_led",
                 "webhooks", "exclude_object", "defect_detection", "idle_timeout", "mcu nozzle_mcu"]


@dataclass
class PrinterStatus:
    state: str = "unknown"
    isIdle: bool = False  # noqa: N815
    stateMessage: str | None = None  # noqa: N815
    fileName: str | None = None  # noqa: N815
    progress: float = 0.0
    printDuration: float = 0.0  # noqa: N815
    # Klipper print_stats.total_duration (not in the JSON): heat-up before the first extrusion and pauses included –
    # the time the heaters ran, for the electricity of a finished print (costs.py)
    totalDuration: float = 0.0  # noqa: N815
    currentLayer: int | None = None  # noqa: N815
    totalLayers: int | None = None  # noqa: N815
    bed: Heater = field(default_factory=Heater)
    tools: list[Heater] = field(default_factory=list)
    activeTool: int | None = None  # noqa: N815
    filaments: list[LoadedFilament] = field(default_factory=list)
    chamber: Heater | None = None
    fanPercent: float | None = None  # noqa: N815
    auxFanPercent: float | None = None  # noqa: N815
    speedMode: int | None = None  # noqa: N815
    speedPercent: float | None = None  # noqa: N815
    maxVelocity: float | None = None   # noqa: N815 – toolhead.max_velocity (mm/s), the quiet tempo limit sets it
    lightOn: bool | None = None  # noqa: N815
    filamentBox: FilamentBox | None = None  # noqa: N815
    ace: MultiACE | None = None
    # Snapmaker U1: an empty spool switches to another head with the same filament (auto_replenish_filament);
    # replenishIgnoresColor = any head with the same material, whatever its colour.
    # Snapmaker U1 camera AI (defect_detection): {"main": bool, "noodle"/"clean_bed"/"residue"/"nozzle": {enable, sensitivity}}
    defect: dict | None = None
    replenish: bool | None = None
    replenishIgnoresColor: bool | None = None  # noqa: N815
    # Snapmaker U1, not in the JSON: which head prints file tool T0..T3 (extruder_map_table) and, per head, the head
    # that took over when its spool ran out (extruders_replenished; its own index = not run out). Spool counting.
    headMap: list[int] | None = None  # noqa: N815
    replenished: list[int] | None = None
    purifier: Purifier | None = None
    firmware: str | None = None
    cameraStreamUrl: str | None = None  # noqa: N815
    reportedRemainingSeconds: float | None = None  # noqa: N815
    taskId: str | None = None  # noqa: N815
    needsAuthorization: bool | None = None  # noqa: N815
    # 0.2 (API.md 4.2): Z from gcode_move (3D preview), Klippy state and message (alerts). Moonraker only.
    z: float | None = None
    x: float | None = None
    y: float | None = None
    klippyState: str | None = None  # noqa: N815
    klippyMessage: str | None = None  # noqa: N815
    # Klipper works through a command outside a print (a macro from the touchscreen, a load, a calibration): new heat,
    # move or print commands would only queue behind it. idle_timeout "Printing" for at least 3 s (not a short blip).
    klipperBusy: bool = False  # noqa: N815
    # Objects of the running print (Klipper exclude_object): each can be stopped alone, the rest goes on.
    objects: list[dict] = field(default_factory=list)
    excludedObjects: list[str] = field(default_factory=list)  # noqa: N815
    currentObject: str | None = None  # noqa: N815
    # Not in the JSON: corrupt bytes on the serial line to the tool head board since its last restart (Kobra S1 "mcu
    # nozzle_mcu", 576000 baud through the tool head cable) – the hub books them per print (Kopfkabel)
    headLinkErrors: int | None = None  # noqa: N815

    def clone(self) -> PrinterStatus:
        return copy.deepcopy(self)

    @property
    def is_active(self) -> bool:
        return self.state in ("printing", "paused")

    @property
    def remaining_seconds(self) -> float | None:
        if not self.is_active:
            return None
        if self.reportedRemainingSeconds is not None:
            return self.reportedRemainingSeconds
        if self.progress <= 0.01:
            return None
        return self.printDuration / self.progress - self.printDuration

    def to_json(self) -> dict:
        from .phase import phase, recovery
        return {
            "state": self.state, "stateText": JOB_STATES.get(self.state, "Unbekannt"),
            "isIdle": self.isIdle, "isActive": self.is_active, "stateMessage": self.stateMessage,
            "fileName": self.fileName, "progress": round(max(0.0, min(1.0, self.progress)), 4),
            "printDuration": round(self.printDuration, 1),
            "remainingSeconds": None if self.remaining_seconds is None else round(max(0.0, self.remaining_seconds), 0),
            "currentLayer": self.currentLayer, "totalLayers": self.totalLayers,
            "bed": self.bed.to_json(), "tools": [t.to_json() for t in self.tools], "activeTool": self.activeTool,
            "chamber": self.chamber.to_json() if self.chamber else None,
            "fanPercent": self.fanPercent, "auxFanPercent": self.auxFanPercent,
            "speedMode": self.speedMode, "speedPercent": self.speedPercent, "lightOn": self.lightOn,
            "filaments": [f.to_json() for f in self.filaments],
            "objects": self.objects, "excludedObjects": self.excludedObjects, "currentObject": self.currentObject,
            "filamentBox": self.filamentBox.to_json() if self.filamentBox else None,
            "ace": self.ace.to_json() if self.ace else None,
            "replenish": self.replenish, "replenishIgnoresColor": self.replenishIgnoresColor, "defect": self.defect,
            "purifier": self.purifier.to_json() if self.purifier else None,
            "firmware": self.firmware, "needsAuthorization": self.needsAuthorization,
            "phase": phase(self), "recovery": recovery(self),
            "z": None if self.z is None else round(self.z, 3), "klippyState": self.klippyState, "klipperBusy": self.klipperBusy and not self.is_active,
            "x": None if self.x is None else round(self.x, 1), "y": None if self.y is None else round(self.y, 1),
            "klippyMessage": self.klippyMessage,
        }

    # --- Moonraker -------------------------------------------------------------------------------------------------
    def apply_moonraker(self, status: dict) -> PrinterStatus:
        # GoKlipper (Kobra S1 with Rinkhals) answers unknown objects with {} where Klipper leaves them out: an empty
        # object counts as absent (no phantom heads, ACE, purifier or light).
        status = {k: v for k, v in status.items() if v != {}} if isinstance(status, dict) else {}
        link = obj(obj(status, "mcu nozzle_mcu") or {}, "last_stats")
        if link is not None and num(link.get("bytes_invalid")) is not None:
            self.headLinkErrors = int(num(link.get("bytes_invalid")))
        ps = obj(status, "print_stats")
        if ps is not None:
            st = sval(ps, "state")
            if st is not None:
                self.state = st if st in JOB_STATES else "unknown"
            if (m := sval(ps, "message")) is not None:
                self.stateMessage = m or None
            if (f := sval(ps, "filename")) is not None:
                self.fileName = f or None
            if (d := num(ps.get("print_duration"))) is not None:
                self.printDuration = d
            if (d := num(ps.get("total_duration"))) is not None:
                self.totalDuration = d
            info = obj(ps, "info")
            if info is not None:
                if (cl := num(info.get("current_layer"))) is not None:
                    self.currentLayer = int(cl)
                if (tl := num(info.get("total_layer"))) is not None:
                    self.totalLayers = int(tl)
        ds = num((obj(status, "display_status") or {}).get("progress"))
        sd = num((obj(status, "virtual_sdcard") or {}).get("progress"))
        if ds is not None or sd is not None:
            self.progress = ds if ds is not None else sd
        if (b := obj(status, "heater_bed")) is not None:
            t, tg = num(b.get("temperature")), num(b.get("target"))
            self.bed = Heater(self.bed.temperature if t is None else t, self.bed.target if tg is None else tg)
        for i, name in enumerate(("extruder", "extruder1", "extruder2", "extruder3")):
            e = obj(status, name)
            if e is None:
                continue
            while len(self.tools) <= i:
                self.tools.append(Heater())
            t = num(e.get("temperature"))
            tg = num(e.get("target"))
            self.tools[i] = Heater(self.tools[i].temperature if t is None else t, self.tools[i].target if tg is None else tg)
        if (gm := obj(status, "gcode_move")) is not None:
            if (f := num(gm.get("speed_factor"))) is not None:
                self.speedPercent = float(round(f * 100))
            pos = arr(gm, "gcode_position")
            if len(pos) >= 3 and (z := num(pos[2])) is not None:
                self.z = z
            if len(pos) >= 2 and (x := num(pos[0])) is not None and (y := num(pos[1])) is not None:
                self.x, self.y = x, y            # nozzle position (live view marks it on the layer)
        if (eo := obj(status, "exclude_object")) is not None:
            if isinstance(eo.get("objects"), list):
                out = []
                for o in eo["objects"][:200]:
                    if not isinstance(o, dict) or not isinstance(o.get("name"), str):
                        continue
                    poly = [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in (o.get("polygon") or [])
                            if isinstance(p, (list, tuple)) and len(p) >= 2 and num(p[0]) is not None and num(p[1]) is not None]
                    step = max(1, len(poly) // 48)          # outlines thinned: the page only draws them small
                    c = o.get("center")
                    out.append({"name": o["name"][:120], "polygon": poly[::step],
                                "center": [round(float(c[0]), 1), round(float(c[1]), 1)]
                                if isinstance(c, (list, tuple)) and len(c) >= 2 and num(c[0]) is not None and num(c[1]) is not None else None})
                self.objects = out
            if isinstance(eo.get("excluded_objects"), list):
                self.excludedObjects = [str(x)[:120] for x in eo["excluded_objects"][:200]]
            if "current_object" in eo:
                self.currentObject = eo["current_object"] if isinstance(eo["current_object"], str) else None
        if (wh := obj(status, "webhooks")) is not None:
            if (st := sval(wh, "state")) is not None:
                self.klippyState = st if st in ("ready", "shutdown", "error", "startup") else None
            if (m := sval(wh, "state_message")) is not None:
                self.klippyMessage = m.strip() or None
        if (th := obj(status, "toolhead")) is not None and (mv := num(th.get("max_velocity"))) is not None:
            self.maxVelocity = float(mv)
        if (th := obj(status, "toolhead")) is not None and (ext := sval(th, "extruder")) is not None:
            if ext == "extruder":
                self.activeTool = 0
            elif ext.removeprefix("extruder").isdigit():
                self.activeTool = int(ext.removeprefix("extruder"))
        if (fan := obj(status, "fan")) is not None and (sp := num(fan.get("speed"))) is not None:
            self.fanPercent = float(round(sp * 100))
        if (it := obj(status, "idle_timeout")) is not None:
            self.klipperBusy = sval(it, "state") == "Printing" and (num(it.get("printing_time")) or 0.0) >= 3.0
        if (cfg := obj(status, "print_task_config")) is not None:
            exist, vendors = arr(cfg, "filament_exist"), arr(cfg, "filament_vendor")
            types, subs, colors = arr(cfg, "filament_type"), arr(cfg, "filament_sub_type"), arr(cfg, "filament_color_rgba")
            count = max(len(exist), len(types), len(colors))
            if count:
                def at(a: list, i: int) -> str | None:
                    return a[i] if i < len(a) and isinstance(a[i], str) else None
                fl = []
                for i in range(count):
                    present = True
                    if i < len(exist):
                        present = exist[i] if isinstance(exist[i], bool) else (num(exist[i]) or 0) != 0
                    rgba = at(colors, i)
                    fl.append(LoadedFilament(present, at(vendors, i), at(types, i), at(subs, i),
                                             ("#" + rgba[:6].upper()) if rgba else None))
                self.filaments = fl
            if isinstance(cfg.get("auto_replenish_filament"), bool):
                self.replenish = cfg["auto_replenish_filament"]
            if isinstance(cfg.get("replenish_ignore_color"), bool):
                self.replenishIgnoresColor = cfg["replenish_ignore_color"]
            for key, attr in (("extruder_map_table", "headMap"), ("extruders_replenished", "replenished")):
                vals = cfg.get(key)
                if isinstance(vals, list) and len(vals) >= 4 and all(
                        isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 4 for v in vals[:4]):
                    setattr(self, attr, list(vals[:4]))
        if (dd := obj(status, "defect_detection")) is not None and isinstance(dd.get("main_enable"), bool):
            self.defect = {"main": dd["main_enable"], **{k: {"enable": bool((dd.get(k) or {}).get("enable")),
                                                             "sensitivity": str((dd.get(k) or {}).get("sensitivity") or "low")}
                                                         for k in ("noodle", "clean_bed", "residue", "nozzle") if isinstance(dd.get(k), dict)}}
        if (ace := obj(status, "ace")) is not None:
            self._apply_multi_ace(ace)
        if (p := obj(status, "purifier")) is not None and p.get("power_detected") is True:
            def speed(key: str) -> float:
                return (num((obj(p, key) or {}).get("speed")) or 0.0) * 100
            mode = num(p.get("mode"))
            def base(key: str) -> float:
                return num((obj(p, key) or {}).get("speed_threshold")) or 0.0
            self.purifier = Purifier(PURIFIER_MODES.get(int(mode or 0), "?"), speed("exhaust_fan"), speed("inner_fan"),
                                     (num(p.get("inner_fan_work_time")) or 0.0) / 3600, int(mode or 0),
                                     base("exhaust_fan"), base("inner_fan"), num(p.get("desired_chamber_temp")) or 0.0,
                                     num(p.get("critical_chamber_temp")) or 0.0)
        if (led := obj(status, "led cavity_led")) is not None:
            data = arr(led, "color_data")
            if data and isinstance(data[0], list):
                self.lightOn = any((num(c) or 0) > 0 for c in data[0])
        return self

    def _apply_multi_ace(self, ace: dict) -> None:
        units: list[AceUnit] = []
        for u in arr(ace, "aces"):
            if not isinstance(u, dict):
                continue
            idx = num(u.get("idx"))
            unit = AceUnit(index=int(idx) if idx is not None else len(units), model=sval(u, "model") or "ACE",
                           kind=sval(u, "kind") or sval(u, "protocol"),
                           connected=u.get("connected") if isinstance(u.get("connected"), bool) else True)
            unit.humidity = num(u.get("humidity_effective"))
            if unit.humidity is None:
                unit.humidity = num(u.get("humidity"))
            unit.temperature = num(u.get("temp"))
            if (d := obj(u, "dryer_status")) is not None:
                unit.drying = (sval(d, "status") or "") in ("drying", "keeping", "heating", "running")
                unit.dryingTarget = num(d.get("target_temp"))
                rt = num(d.get("remain_time"))
                unit.dryingRemainingMinutes = None if rt is None else rt / 60
            gates = arr(u, "gate_status")
            for sl in arr(u, "slots"):
                if not isinstance(sl, dict):
                    continue
                index = int(num(sl.get("index")) or 0)
                material = nonempty(sval(sl, "material"))
                gate = (num(gates[index]) or 0) != 0 if 0 <= index < len(gates) else False
                unit.slots.append(AceSlot(index, gate or material is not None or sval(sl, "status") == "ready",
                                          material, hex_color(sl.get("color")) if material else None))
            units.append(unit)
        heads: list[AceSlot | None] = [None] * 4
        owners: list[int | None] = [None] * 4
        sources = obj(ace, "head_source") or {}
        for key, src in sources.items():
            if not str(key).isdigit() or not isinstance(src, dict):
                continue
            head = int(key)
            if not 0 <= head < 4:
                continue
            typ = nonempty(sval(src, "type"))
            sub = nonempty(sval(src, "subtype"))
            heads[head] = AceSlot(int(num(src.get("slot")) or 0), typ is not None,
                                  " ".join(x for x in (typ, sub) if x) or None, hex_color(src.get("color")))
            if (unit_no := num(src.get("ace_index"))) is not None:
                owners[head] = int(unit_no)
            if typ is not None:
                while len(self.filaments) <= head:
                    self.filaments.append(LoadedFilament(False))
                self.filaments[head] = LoadedFilament(True, nonempty(sval(src, "brand")), typ, sub, hex_color(src.get("color")))
        self.ace = MultiACE(sval(ace, "mode") or "normal", units, heads, ace.get("swap_in_progress") is True, owners)
        if units:
            f = units[0]
            self.filamentBox = FilamentBox(f.temperature, f.humidity, f.drying, f.dryingTarget, f.dryingRemainingMinutes, None)

    # --- Anycubic --------------------------------------------------------------------------------------------------
    @staticmethod
    def anycubic_state(s: str, pause: float | None) -> str:
        if pause in (1.0, 2.0):
            return "paused"
        if s in ("printing", "resumed", "resuming", "preheating", "auto_leveling", "vibrating", "flow_calibrating",
                 "updated", "busy"):
            return "printing"
        if s in ("paused", "pausing"):
            return "paused"
        if s in ("finished", "complete", "done"):
            return "complete"
        if s in ("stoped", "stopped", "canceled", "cancelled", "stopping"):
            return "cancelled"
        if s == "failed":
            return "error"
        if s == "free":
            return "standby"
        return "printing"

    def apply_anycubic(self, typ: str, data: dict) -> PrinterStatus:
        def temps(t: dict) -> None:
            if not self.tools:
                self.tools = [Heater()]
            if (v := num(t.get("curr_nozzle_temp"))) is not None:
                self.tools[0].temperature = v
            if (v := num(t.get("target_nozzle_temp"))) is not None:
                self.tools[0].target = v
            if (v := num(t.get("curr_hotbed_temp"))) is not None:
                self.bed.temperature = v
            if (v := num(t.get("target_hotbed_temp"))) is not None:
                self.bed.target = v
            if (v := num(t.get("curr_chamber_temp"))) is not None:
                tg = num(t.get("target_chamber_temp"))
                self.chamber = Heater(v, tg if tg is not None else (self.chamber.target if self.chamber else 0.0))

        def project(p: dict) -> None:
            if (v := num(p.get("progress"))) is not None:
                self.progress = v / 100
            if (v := num(p.get("curr_layer"))) is not None:
                self.currentLayer = int(v)
            if (v := num(p.get("total_layers"))) is not None:
                self.totalLayers = int(v)
            if (v := num(p.get("remain_time"))) is not None:
                self.reportedRemainingSeconds = v * 60
            if (v := num(p.get("print_time"))) is not None:
                self.printDuration = v * 60
            if (f := nonempty(sval(p, "filename"))) is not None:
                self.fileName = f
            t = p.get("taskid", p.get("task_id"))
            if t is not None:
                self.taskId = str(t)
            if (st := sval(p, "state")) is not None:
                self.state = self.anycubic_state(st, num(p.get("pause")))

        if typ == "info":
            if (t := obj(data, "temp")) is not None:
                temps(t)
            if (v := sval(data, "version")) is not None:
                self.firmware = v
            if (v := num(data.get("print_speed_mode"))) is not None:
                self.speedMode = int(v)
            if (v := num(data.get("fan_speed_pct"))) is not None:
                self.fanPercent = v
            if (v := num(data.get("aux_fan_speed_pct"))) is not None:
                self.auxFanPercent = v
            top = sval(data, "state")
            self.isIdle = top == "free"
            proj = obj(data, "project")
            if proj:
                project(proj)
                if proj.get("state") is None and top is not None:
                    self.state = self.anycubic_state(top, num(proj.get("pause")))
            elif top == "busy" and self.state != "paused":
                self.state = "printing"
            elif top == "free":
                if self.state in ("printing", "paused", "unknown"):
                    self.state = "standby"
                last = obj(data, "last_project")
                if last is not None and (st := sval(last, "state")) is not None:
                    js = self.anycubic_state(st, None)
                    if js in ("complete", "cancelled", "error"):
                        self.state = js
                    if (f := sval(last, "filename")) is not None:
                        self.fileName = f
            if (urls := obj(data, "urls")) is not None and (r := sval(urls, "rtspUrl")) is not None:
                self.cameraStreamUrl = r
        elif typ in ("tempature", "temperature"):
            temps(data)
        elif typ == "fan":
            if (v := num(data.get("fan_speed_pct"))) is not None:
                self.fanPercent = v
            if (v := num(data.get("aux_fan_speed_pct"))) is not None:
                self.auxFanPercent = v
        elif typ == "print":
            if "progress" in data:
                project(data)
        elif typ == "light":
            lights = arr(data, "lights")
            light = lights[0] if lights and isinstance(lights[0], dict) else data
            if (v := num(light.get("status"))) is not None:
                self.lightOn = v != 0
        elif typ == "multiColorBox":
            boxes = arr(data, "multi_color_box")
            if not boxes or not isinstance(boxes[0], dict):
                return self
            box = boxes[0]
            fb = self.filamentBox or FilamentBox()
            if (v := num(box.get("temp"))) is not None:
                fb.temperature = v
            dry = obj(box, "drying_status")
            h = num(box.get("humidity"))
            if h is None and dry is not None:
                h = num(dry.get("humidity"))
            if h is not None:
                fb.humidity = h
            if dry is not None:
                if (v := num(dry.get("status"))) is not None:
                    fb.drying = v != 0
                if (v := num(dry.get("target_temp"))) is not None:
                    fb.dryingTarget = v
                if (v := num(dry.get("remain_time"))) is not None:
                    fb.dryingRemainingMinutes = v
            if (v := num(box.get("loaded_slot"))) is not None:
                fb.activeSlot = int(v) if v >= 0 else None
            self.filamentBox = fb
            for slot in arr(box, "slots"):
                if not isinstance(slot, dict) or (i := num(slot.get("index"))) is None or not 0 <= i < 16:
                    continue
                idx = int(i)
                while len(self.filaments) <= idx:
                    self.filaments.append(LoadedFilament(False))
                t = sval(slot, "type") or ""
                color = hex_color(slot.get("color")) if isinstance(slot.get("color"), list) else None
                self.filaments[idx] = LoadedFilament(bool(t), "Anycubic" if nonempty(sval(slot, "sku")) else None,
                                                     t or None, None, color)
        return self

    # --- Bambu -----------------------------------------------------------------------------------------------------
    def apply_bambu(self, p: dict) -> PrinterStatus:
        gs = sval(p, "gcode_state")
        mapped = {"IDLE": "standby", "PREPARE": "printing", "RUNNING": "printing", "PAUSE": "paused",
                  "FINISH": "complete", "FAILED": "error"}.get(gs or "")
        if mapped:
            self.state = mapped
        if (code := num(p.get("print_error"))) is not None:
            code = int(code)
            if code == 0:
                if self.state == "error":
                    self.stateMessage = None
            elif code == 50348044:
                if self.state == "error":
                    self.state = "cancelled"
                self.stateMessage = "Druck wurde abgebrochen."
            else:
                self.stateMessage = bambu_error_text(code)
        if (v := num(p.get("mc_percent"))) is not None:
            self.progress = max(0.0, min(1.0, v / 100))
        if (v := num(p.get("mc_remaining_time"))) is not None:
            self.reportedRemainingSeconds = v * 60
        if (v := num(p.get("layer_num"))) is not None:
            self.currentLayer = int(v)
        if (v := num(p.get("total_layer_num"))) is not None:
            self.totalLayers = int(v)
        f = nonempty(sval(p, "gcode_file")) or nonempty(sval(p, "subtask_name"))
        if f:
            self.fileName = f
        if "nozzle_temper" in p or "nozzle_target_temper" in p:
            cur = self.tools[0] if self.tools else Heater()
            t, tg = num(p.get("nozzle_temper")), num(p.get("nozzle_target_temper"))
            self.tools = [Heater(cur.temperature if t is None else t, cur.target if tg is None else tg)]
        if "bed_temper" in p or "bed_target_temper" in p:
            t, tg = num(p.get("bed_temper")), num(p.get("bed_target_temper"))
            self.bed = Heater(self.bed.temperature if t is None else t, self.bed.target if tg is None else tg)
        if (v := num(p.get("chamber_temper"))) is not None:
            self.chamber = Heater(v, self.chamber.target if self.chamber else 0.0)
        if (v := num(p.get("cooling_fan_speed"))) is not None:
            self.fanPercent = float(round(v / 15 * 100))
        if (v := num(p.get("big_fan1_speed"))) is not None:
            self.auxFanPercent = float(round(v / 15 * 100))
        if (v := num(p.get("spd_lvl"))) is not None:
            self.speedMode = max(1, min(3, int(v)))
        for light in arr(p, "lights_report"):
            if isinstance(light, dict) and sval(light, "node") == "chamber_light":
                self.lightOn = sval(light, "mode") == "on"
        if (ams := obj(p, "ams")) is not None:
            self._apply_bambu_ams(ams)
        fn = nonempty(sval(p, "fun"))
        fn_val = None
        if fn:
            try:
                fn_val = int(fn, 16)
            except ValueError:
                fn_val = None
        if fn_val is not None:
            self.needsAuthorization = (fn_val & 0x20000000) != 0
        elif (v := num(p.get("flag3"))) is not None:
            self.needsAuthorization = (int(v) & 0x10) != 0
        return self

    def _apply_bambu_ams(self, ams: dict) -> None:
        units = arr(ams, "ams")
        if not units and "ams" not in ams:
            return
        slots: list[LoadedFilament] = []
        humidity = None
        levels = {1: 85.0, 2: 70.0, 3: 50.0, 4: 30.0, 5: 15.0}
        for unit in units:
            if not isinstance(unit, dict):
                continue
            percent = num(unit.get("humidity_raw"))
            if percent is None and (lv := num(unit.get("humidity"))) is not None:
                percent = levels.get(int(lv))
            if percent is not None:
                humidity = max(humidity or 0.0, percent)
            for tray in arr(unit, "tray"):
                if not isinstance(tray, dict):
                    continue
                typ = sval(tray, "tray_type") or ""
                uuid = sval(tray, "tray_uuid")
                color = sval(tray, "tray_color")
                slots.append(LoadedFilament(
                    present=bool(typ), vendor="Bambu Lab" if uuid and any(c != "0" for c in uuid) else None,
                    type=typ or None, subType=nonempty(sval(tray, "tray_sub_brands")),
                    color=("#" + color[:6].upper()) if typ and color and len(color) >= 6 else None))
        box = self.filamentBox or FilamentBox()
        if humidity is not None:
            box.humidity = humidity
        if (v := num(ams.get("tray_now"))) is not None:
            box.activeSlot = int(v) if v < 254 else None
        if slots:
            self.filaments = slots
        self.filamentBox = box


def bambu_error_text(code: int) -> str:
    """Bambu error codes as the printer's display shows them: "0300-4012"."""
    h = "%08X" % (code & 0xFFFFFFFF)
    formatted = f"{h[:4]}-{h[4:]}"
    return {
        "0700": f"AMS-Meldung {formatted}: Filament oder AMS-Slot prüfen.",
        "0300": f"Bewegungsfehler {formatted}: Achsen, Riemen und Druckkopf prüfen.",
        "0500": f"Systemmeldung {formatted}: Details am Drucker-Display.",
        "0C00": f"Kamera/Erste-Schicht-Prüfung {formatted}: Haftung am Bett prüfen.",
    }.get(h[:4], f"Druckermeldung {formatted}: Details am Drucker-Display.")
