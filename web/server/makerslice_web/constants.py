"""Models, connection kinds, limits and presets – the single source for the server checks and `GET /api/session`."""
from __future__ import annotations

# PrinterModel (raw values as in the iPhone app): id -> (name, short name, default kind, allowed kinds, serial prefix)
MODELS: dict[str, dict] = {
    "snapmakerU1": {"name": "Snapmaker U1", "shortName": "U1", "defaultKind": "moonraker", "kinds": ["moonraker"]},
    "kobraS1": {"name": "Anycubic Kobra S1", "shortName": "Kobra S1", "defaultKind": "anycubicLAN",
                "kinds": ["anycubicLAN", "moonraker"]},
    "bambuP1S": {"name": "Bambu Lab P1S", "shortName": "P1S", "defaultKind": "bambuLAN", "kinds": ["bambuLAN"],
                 "serialPrefix": "01P"},
    "bambuA1": {"name": "Bambu Lab A1", "shortName": "A1", "defaultKind": "bambuLAN", "kinds": ["bambuLAN"],
                "serialPrefix": "039"},
}
DEFAULT_MODEL = "snapmakerU1"

KINDS: dict[str, dict] = {
    "moonraker": {"name": "Moonraker (Klipper)", "defaultPort": 7125},
    "anycubicLAN": {"name": "Anycubic LAN-Modus"},
    "bambuLAN": {"name": "Bambu LAN-Modus"},
}

# Bambu model ids in slice_info.config (C12 P1S, N2S A1).
BAMBU_MODEL_IDS = {"bambuP1S": "C12", "bambuA1": "N2S"}

JOB_STATES = {
    "standby": "Bereit",
    "printing": "Druckt",
    "paused": "Pausiert",
    "complete": "Fertig",
    "cancelled": "Abgebrochen",
    "error": "Fehler",
    "unknown": "Unbekannt",
}

# Temperatures (Android TemperatureDialog): while printing no switching off and these minimums.
TEMPERATURE_LIMITS = {
    "bed": {"min": 0, "max": 110, "minWhilePrinting": 30},
    "tool": {"min": 0, "max": 300, "minWhilePrinting": 150},
}

SPEED_PERCENT = {
    "min": 30, "max": 150, "step": 10, "warnAbove": 150,
    "presets": [{"name": "Leise", "percent": 50}, {"name": "Normal", "percent": 100}, {"name": "Schnell", "percent": 125}],
}
SPEED_MODES = [None, "Leise", "Standard", "Sport"]

PREHEAT = [
    {"material": "PLA", "tool": 215, "bed": 60},
    {"material": "PETG", "tool": 240, "bed": 80},
    {"material": "ABS", "tool": 260, "bed": 100},
]

FILES_SHOWN = 15
FILES_MAX_LISTED = 200

PRINT_EXTENSIONS = (".gcode", ".gco", ".g", ".3mf")

LOG_LIMIT = 500
BACKUPS_KEPT = 10
DAILY_BACKUPS_KEPT = 7
JSON_BODY_LIMIT = 64 * 1024
CAMERA_FRAME_LIMIT = 2 * 1024 * 1024
SSE_MAX_CLIENTS = 8
SSE_QUEUE = 64


def session_constants(max_upload_bytes: int) -> dict:
    """The constants part of `GET /api/session` (API.md 2)."""
    return {
        "limits": {
            "maxUploadBytes": max_upload_bytes,
            "temperature": TEMPERATURE_LIMITS,
            "speedPercent": SPEED_PERCENT,
            "speedModes": SPEED_MODES,
            "filesShown": FILES_SHOWN,
        },
        "preheat": PREHEAT,
        "models": [{"id": k, **v} for k, v in MODELS.items()],
        "kinds": [{"id": k, **v} for k, v in KINDS.items()],
    }
