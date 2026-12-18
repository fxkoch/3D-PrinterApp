"""EcoFlow STREAM balance (API.md 24.3): solar power, battery charge and grid power of the user's EcoFlow STREAM Ultra
(with three STREAM AC batteries) from the EcoFlow IoT Open API, and a learned solar profile for the plans.

Wish of 16.12.2026: „Ich habe auch ein Ecoflow System bei mir mit solarplatten, die kannst du auch gerne in der
Berechnung mit bilanzieren.“

- Cloud only (EU host https://api-e.ecoflow.com), through outbound.py like every call into the internet. The owner
  enters the Access Key, the Secret Key (EcoFlow developer console) and the serial of the STREAM Ultra; they live in the
  vault (secrets/ecoflow.json, 0600) and never go to the browser, the journal or the event log.
- GET /iot-open/sign/device/quota/all?sn=<serial>, signed: HMAC-SHA256 (secret key) over the request parameters
  flattened and sorted by key ("a.b=1&c[0]=2&sn=…") followed by "accessKey=…&nonce=…&timestamp=…" (milliseconds); the
  hex digest goes into the header `sign` next to `accessKey`, `nonce` and `timestamp`. Checked against the worked example
  of the public developer documentation (test_power_round2).
- Polled sparingly: one call every 5 min, to the one device that reports the system's values (its main unit), only
  while configured and not paused. Until 17.12.2026 every online device was asked every minute (about 240 calls an
  hour); that day EcoFlow lost its smart meter (the Tibber Pulse) and the user found: „Anscheinend mag er es nicht wenn
  beim Ecoflow mehrere Programme gleichzeitig auf den api zugreifen.“ All devices are asked only to find the main unit
  (after new credentials, or when it stopped reporting), at most every 30 min; its serial is remembered in the vault.
  The owner can pause the polling altogether (PUT /api/energy/pause; ecoflow_pause.json in the state dir).
- While it fails, the pause doubles up to 30 min (back to 5 min after the next success or new credentials). One
  journal line per outage: the warning here (until the next success); outbound.py logs these calls only at debug
  level (quiet=True). The last values stay. Nothing here raises into the printers' poll loops.
- The answer's key names differ between devices and firmware versions: several candidates per value (SOLAR_KEYS …), the
  first one present wins. The key names (never the values) are logged once at INFO level (journal), before the
  answer is checked for known values. An answer without a single known value also lists them in GET /api/energy →
  error (owner only), so the right candidates can be added.
- Solar profile: the average watts per 15-min slot of the day over the last 14 days (solar_profile.json in the state
  dir, written at most once per slot; older days count for nothing even before they are pruned). Planning
  (hub.effective_price) expects the learned average for a slot and the live value for the current one.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

log = logging.getLogger("makerslice.ecoflow")

HOST = "https://api-e.ecoflow.com"            # EU
QUOTA_PATH = "/iot-open/sign/device/quota/all"
LIST_PATH = "/iot-open/sign/device/list"
LIST_TTL = 1800.0                             # the account's device list is asked at most every 30 min (with a sweep)
SWEEP_TTL = 1800.0                            # all devices are asked at most every 30 min, only to find the main unit
MAIN_MISSES = 3                               # answers of the main unit without a system value → look for it again
MAX_DEVICES = 8
SECRET_FILE = "ecoflow.json"                  # vault: {"accessKey", "secretKey", "serial", "main"?}
PAUSE_FILE = "ecoflow_pause.json"             # state dir: there = the owner paused the polling
POLL = 300.0                                  # one call every 5 min while configured …
MAX_BACKOFF = 1800.0                          # … while failing 10, 20 min, at most every 30 min
FRESH = 720.0                                 # a live value counts as "now" for two polls and a margin (12 min)
SHOWN = 1200.0                                # the printer page shows the last values for 20 min
SLOT = 900
SLOTS_PER_DAY = 96
PROFILE_DAYS = 14
LIMIT = 256 * 1024                            # answer size (quota/all ≈ a few KB)
MAX_WATTS = 100_000.0

# Candidate key names per value (first present wins). STREAM Ultra / STREAM AC names first (as seen in community
# integrations of the Open API), then generic ones. Totals before the sum of single inputs.
SOLAR_KEYS = ("powGetPvSum", "pvPowerSum", "totalPvPower", "pvPower", "solarPower", "solarWatts", "pvWatts")
SOLAR_PARTS = ("powGetPv", "powGetPv1", "powGetPv2", "powGetPv3", "powGetPv4")
SOC_KEYS = ("cmsBattSoc", "bmsBattSoc", "f32ShowSoc", "cmsBmsSoc", "batSoc", "bmsSoc", "soc")
GRID_KEYS = ("powGetSysGrid", "gridConnectionPower", "sysGridPwr", "powGetGrid", "gridPower", "gridWatts")
LOAD_KEYS = ("powGetSysLoad", "sysLoadPwr", "homeLoadPower", "loadPower", "sysLoad")

FIELD_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9]{6,40}$")
# keys without a serial, and the account's device list came back empty or not at all
NO_DEVICE = "EcoFlow nennt kein Gerät für diese Schlüssel – bitte die Seriennummer eines STREAM-Geräts eintragen"

Fetch = Callable[[str, dict], Awaitable[dict]]


# --- signing (pure) --------------------------------------------------------------------------------------------------

def _scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def flatten(params, prefix: str = "") -> list[tuple[str, str]]:
    """Nested request parameters → [(key, value)]: {"a": {"b": 1}} → a.b=1, {"a": [1, 2]} → a[0]=1, a[1]=2."""
    out: list[tuple[str, str]] = []
    if isinstance(params, dict):
        for k, v in params.items():
            out += flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(params, (list, tuple)):
        for i, v in enumerate(params):
            out += flatten(v, f"{prefix}[{i}]")
    elif params is not None:
        out.append((prefix, _scalar(params)))
    return out


def sign_string(params: dict | None, access_key: str, nonce: str, timestamp: str) -> str:
    """The text that is signed: the parameters sorted by key (ASCII), then accessKey, nonce and timestamp."""
    pairs = sorted(flatten(params or {}), key=lambda kv: kv[0])
    head = "&".join(f"{k}={v}" for k, v in pairs)
    tail = f"accessKey={access_key}&nonce={nonce}&timestamp={timestamp}"
    return f"{head}&{tail}" if head else tail


def sign(params: dict | None, access_key: str, secret_key: str, nonce: str, timestamp: str) -> str:
    """HMAC-SHA256 of sign_string with the secret key, lower-case hex."""
    return hmac.new(secret_key.encode(), sign_string(params, access_key, nonce, timestamp).encode(),
                    hashlib.sha256).hexdigest()


def signed_headers(params: dict | None, access_key: str, secret_key: str, nonce: str | None = None,
                   timestamp: str | None = None) -> dict:
    nonce = nonce or f"{secrets.randbelow(900000) + 100000}"           # 6 digits, new for every request
    timestamp = timestamp or str(int(time.time() * 1000))              # milliseconds
    return {"accessKey": access_key, "nonce": nonce, "timestamp": timestamp,
            "sign": sign(params, access_key, secret_key, nonce, timestamp)}


# --- the answer ------------------------------------------------------------------------------------------------------

def _flat_values(data, prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                out.update(_flat_values(v, key))
            else:
                out[key] = v
    return out


def _number(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return float(v)
    return None


def _pick(index: dict[str, float], names: tuple[str, ...]) -> float | None:
    for n in names:
        if n in index:
            return index[n]
    return None


def parse_quota(data) -> dict:
    """quota/all data → {"solarW", "socPercent", "gridW", "loadW", "keys"} (each value None when no candidate key is
    there). Keys may be nested ({"pd": {"soc": 80}}) or carry a prefix ("20_1.soc"): the last part counts too."""
    flat = _flat_values(data if isinstance(data, dict) else {})
    index: dict[str, float] = {}
    for key, raw in flat.items():
        v = _number(raw)
        if v is None:
            continue
        index.setdefault(key, v)
        index.setdefault(key.rsplit(".", 1)[-1], v)
    solar = _pick(index, SOLAR_KEYS)
    if solar is None:
        parts = [index[k] for k in SOLAR_PARTS if k in index]
        solar = sum(parts) if parts else None
    soc = _pick(index, SOC_KEYS)
    grid = _pick(index, GRID_KEYS)
    load = _pick(index, LOAD_KEYS)
    return {"solarW": None if solar is None else round(max(0.0, min(MAX_WATTS, solar)), 1),
            "socPercent": None if soc is None or not 0 <= soc <= 100 else round(soc, 1),
            "gridW": None if grid is None else round(max(-MAX_WATTS, min(MAX_WATTS, grid)), 1),
            "loadW": None if load is None else round(max(0.0, min(MAX_WATTS, load)), 1),
            "diary": diary_values(flat),
            "keys": sorted(flat)}


# What the Akku-Tagebuch keeps of an answer (akkutagebuch.FROM_ECOFLOW): numbers and the AI-mode switches, by the last
# part of the key name. Seen on the real main unit (journal, 18.12.2026).
DIARY_KEYS = ("cmsBattSoc", "powGetBpCms", "powGetPvSum", "powGetSysGrid", "powGetSysLoad", "gridConnectionPower",
              "backupReverseSoc", "cmsMinDsgSoc", "cmsMaxChgSoc", "operateIntelligentScheduleModeOpen",
              "operateSelfPoweredOpen", "feedGridMode")


def diary_values(flat: dict[str, object]) -> dict:
    out: dict = {}
    for key, raw in flat.items():
        name = key.rsplit(".", 1)[-1]
        if name not in DIARY_KEYS or name in out:
            continue
        if isinstance(raw, bool):
            out[name] = raw
        else:
            v = _number(raw)
            if v is not None and abs(v) <= MAX_WATTS:
                out[name] = v
    return out


SUN_LAT, SUN_LON = 51.0, 10.0   # the middle of Germany – only to tell day from night, sent nowhere


def sun_up(ts: float) -> bool:
    """Is the sun above the horizon (with 2° margin) in the middle of Germany? On the real STREAM system (17.12.2026,
    06:18, dark) the main unit reported powGetPvSum = 1590 W while the other units' batteries fed the house: the live
    „PV“ value also contains their discharge. At night it therefore counts as battery, never as sun."""
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    n = d.timetuple().tm_yday
    decl = math.radians(-23.44) * math.cos(2 * math.pi * (n + 10) / 365)
    hour = d.hour + d.minute / 60 + SUN_LON / 15            # local solar time (the equation of time is within the margin)
    lat = math.radians(SUN_LAT)
    elev = math.asin(math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(math.radians(15 * (hour - 12))))
    return math.degrees(elev) > -2.0


def combine(parts: list[dict]) -> dict:
    """The values of all devices of a STREAM system: only one device (the system's main unit, 16.12.2026 the STREAM AC
    „Bad links“, not the STREAM Ultra) reports the system's battery level, grid and load – the others report 0. So the
    largest value per field counts (grid: the largest by amount), which never adds a system total twice."""
    def top(k):
        vals = [p[k] for p in parts if p.get(k) is not None]
        return max(vals) if vals else None
    grids = [p["gridW"] for p in parts if p.get("gridW") is not None]
    # the diary takes the main unit's answer (the one reporting the system's values), the others report 0
    main = next((p for p in parts if reports_system(p)), parts[0] if parts else {})
    return {"solarW": top("solarW"), "socPercent": top("socPercent"), "gridW": max(grids, key=abs) if grids else None,
            "loadW": top("loadW"), "diary": dict(main.get("diary") or {}),
            "keys": sorted(set().union(*[set(p["keys"]) for p in parts])) if parts else []}


def reports_system(part: dict) -> bool:
    """Does this device report the system's values (battery level, grid or load)? The other units report 0."""
    return any(part.get(k) for k in ("socPercent", "gridW", "loadW"))


def mask(serial: str) -> str:
    return f"{serial[:4]}…{serial[-2:]}" if len(serial) > 8 else "…"


def key_names(keys: list[str], serial: str | None = None, limit: int = 120) -> str:
    """The key names of an answer for the journal and the owner's page – names only, never a value; the serial, should
    a key carry it, masked."""
    names = [k.replace(serial, mask(serial)) if serial else k for k in keys]
    if not names:
        return "keine"
    more = len(names) - limit
    return ", ".join(names[:limit]) + (f" … (+{more})" if more > 0 else "")


def outbound_fetch(outbound) -> Fetch:
    """GET through outbound.py (fixed host list, public addresses only, no cookies, generic User-Agent). quiet: a
    failing call is not logged by outbound.py at INFO every minute – EcoFlow.refresh logs one line per outage."""
    async def fetch(url: str, headers: dict) -> dict:
        r = await outbound.request("GET", url, kind="api", headers=headers, timeout=30.0, limit=LIMIT, quiet=True)
        if r.status != 200:
            raise ValueError(f"HTTP {r.status}")
        data = r.json()
        if not isinstance(data, dict):
            raise ValueError("keine JSON-Antwort")
        return data
    return fetch


# --- solar profile ---------------------------------------------------------------------------------------------------

class SolarProfile:
    """Average watts per 15-min slot of the local day over the last 14 days: {day: {slot: [sum, count]}}."""

    def __init__(self, path: Path, clock: Callable[[], float]) -> None:
        self.path = path
        self.clock = clock
        self.days: dict[str, dict[int, list[float]]] = {}
        self._saved_slot: int | None = None
        self.dirty = False                        # samples not on disk yet
        try:
            raw = json.loads(path.read_text())
            for day, slots in (raw.get("days") or {}).items():
                if not isinstance(day, str) or not isinstance(slots, dict):
                    continue
                good = {int(k): [float(v[0]), int(v[1])] for k, v in slots.items()
                        if str(k).isdigit() and 0 <= int(k) < SLOTS_PER_DAY and isinstance(v, list) and len(v) == 2
                        and _number(v[0]) is not None and isinstance(v[1], int) and v[1] > 0}
                if good:
                    self.days[day] = good
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        self._prune(self.clock())

    @staticmethod
    def slot_of(ts: float) -> tuple[str, int]:
        d = datetime.fromtimestamp(ts)
        return d.date().isoformat(), (d.hour * 60 + d.minute) // 15

    @staticmethod
    def _first_day(now: float) -> str:
        """The oldest day that still counts: today − 13 (14 days with today)."""
        return (datetime.fromtimestamp(now).date() - timedelta(days=PROFILE_DAYS - 1)).isoformat()

    def _recent(self) -> list[dict[int, list[float]]]:
        """The days that count now – also when no sample came for days and nothing was pruned since."""
        first = self._first_day(self.clock())
        return [s for d, s in self.days.items() if d >= first]

    def _prune(self, now: float) -> None:
        first = self._first_day(now)
        for day in [d for d in self.days if d < first]:
            del self.days[day]

    def add(self, ts: float, watts: float) -> None:
        day, slot = self.slot_of(ts)
        cell = self.days.setdefault(day, {}).setdefault(slot, [0.0, 0])
        cell[0] += max(0.0, watts)
        cell[1] += 1
        self.dirty = True
        key = int(ts) // SLOT
        if self._saved_slot is None:
            self._saved_slot = key
        elif key != self._saved_slot:            # a slot is complete: prune and write (at most every 15 min)
            self._saved_slot = key
            self._prune(ts)
            self.save()

    def save(self) -> None:
        self.dirty = False
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".solar_profile.json.tmp")
            tmp.write_text(json.dumps({"days": {d: {str(k): [round(v[0], 1), v[1]] for k, v in s.items()}
                                                for d, s in sorted(self.days.items())}}))
            tmp.replace(self.path)

    def expected(self, ts: float) -> float | None:
        """Learned watts for the slot of day of `ts`: the mean of each day's slot average, None without data."""
        _, slot = self.slot_of(ts)
        if not sun_up(ts):
            return 0.0                      # also for slots learned before the night guard (battery counted as sun)
        means = [s[slot][0] / s[slot][1] for s in self._recent() if slot in s and s[slot][1] > 0]
        return sum(means) / len(means) if means else None

    def day_count(self) -> int:
        return len(self._recent())


# --- the client ------------------------------------------------------------------------------------------------------

class EcoFlow:
    def __init__(self, state_dir: Path, vault, clock: Callable[[], float] = time.time) -> None:
        self.vault = vault
        self.clock = clock
        self.profile = SolarProfile(state_dir / "solar_profile.json", clock)
        self.live: dict | None = None              # {"solarW", "socPercent", "gridW", "loadW", "at"}
        self.diary: dict = {}                      # the last answer's DIARY_KEYS (akkutagebuch.py), never public
        self.failing = False
        self.error: str | None = None
        self.unknown_keys: str | None = None       # key names of an answer without a known value (owner's page)
        self.version = 0                           # changes with every new value (caches)
        # fn(live) after every successful refresh (hub: the battery's sun/grid mix, API.md 25.2); must not wait
        self.listeners: list[Callable[[dict], None]] = []
        self._keys_logged = False
        self._fails = 0                            # failed calls in a row (the poll pause doubles)
        self._devices: list[str] = []              # serials of the account (device list), asked with a sweep
        self._devices_at = 0.0
        self._sweep_at: float | None = None        # when all devices were last asked (to find the main unit)
        self._main_misses = 0                      # answers of the main unit in a row without a system value
        self._pause_path = state_dir / PAUSE_FILE
        self.paused = self._pause_path.exists()    # the owner paused the polling: nothing is asked
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None

    # --- credentials (vault) ---------------------------------------------------------------------------------------
    def credentials(self) -> dict | None:
        """The two keys are enough: the devices come from the account's device list. A serial is optional – it is
        asked first and still works when the list does not (18.12.2026: the owner stored the keys alone and the page
        said nothing but „nicht eingerichtet“)."""
        d = self.vault.read_json(SECRET_FILE) if self.vault is not None else None
        if not d or not all(isinstance(d.get(k), str) and d[k] for k in ("accessKey", "secretKey")):
            return None
        if not (isinstance(d.get("serial"), str) and d["serial"]):
            d = {k: v for k, v in d.items() if k != "serial"}
        return d

    def configured(self) -> bool:
        return self.credentials() is not None

    def stored(self) -> dict:
        return (self.vault.read_json(SECRET_FILE) or {}) if self.vault is not None else {}

    def store(self, values: dict) -> None:
        """Sets any of accessKey / secretKey / serial (checked by the route); the others stay."""
        d = {k: v for k, v in self.stored().items() if k in ("accessKey", "secretKey", "serial") and isinstance(v, str)}
        d.update(values)
        self.vault.write_json(SECRET_FILE, d)
        self._reset()

    def clear(self) -> None:
        self.vault.delete(SECRET_FILE)
        self._reset()

    def _reset(self) -> None:
        self.live, self.failing, self.error, self._keys_logged = None, False, None, False
        self.unknown_keys, self._fails = None, 0
        self._sweep_at, self._main_misses = None, 0  # (the main unit went with the old vault file: look for it again)
        self._devices, self._devices_at = [], 0.0    # they may belong to another account
        self._pause(False)                           # new or deleted credentials end a pause
        self.version += 1
        if self._wake is not None:
            self._wake.set()                         # new credentials: ask right away

    # --- pause (the owner's switch) --------------------------------------------------------------------------------
    def _pause(self, on: bool) -> None:
        if on:
            self._pause_path.write_text(json.dumps({"since": round(self.clock())}))
        else:
            with contextlib.suppress(OSError):
                self._pause_path.unlink()
        self.paused = on

    def set_paused(self, on: bool) -> None:
        """Paused: not a single call to EcoFlow (the last values age out). Resumed: the next call right away."""
        self._pause(on)
        self.failing, self.error, self.unknown_keys, self._fails = False, None, None, 0
        self.version += 1
        if not on and self._wake is not None:
            self._wake.set()

    # --- values ----------------------------------------------------------------------------------------------------
    def fresh(self, max_age: float = FRESH) -> dict | None:
        if self.live is None or self.clock() - self.live["at"] > max_age:
            return None
        return self.live

    def solar_now(self) -> float | None:
        live = self.fresh()
        return live["solarW"] if live else None

    def surplus_now(self) -> float | None:
        """Solar power left over right now: solar − house load (when the device reports a load), else solar."""
        live = self.fresh()
        if not live or live["solarW"] is None:
            return None
        return live["solarW"] - (live["loadW"] or 0.0)

    def expected_fn(self) -> Callable[[float], float]:
        """slot start → watts the planning expects in that 15-min slot: the live value for the current slot, else the
        learned average of that slot of the day; 0 without data or credentials. Built once per planning run (the
        vault is read once, the profile once per slot of day)."""
        if not self.configured():
            return lambda slot_start: 0.0
        now_slot, live = int(self.clock()) // SLOT, self.solar_now()
        cache: dict[int, float] = {}

        def expected(slot_start: float) -> float:
            if live is not None and int(slot_start) // SLOT == now_slot:
                return live
            _, day_slot = SolarProfile.slot_of(slot_start + SLOT / 2)
            if day_slot not in cache:
                cache[day_slot] = self.profile.expected(slot_start + SLOT / 2) or 0.0
            return cache[day_slot]
        return expected

    def expected_solar(self, slot_start: float) -> float:
        return self.expected_fn()(slot_start)

    def summary(self) -> dict | None:
        """PrinterState.power.solar: {"watts", "soc"} from a value at most 20 min old (SHOWN), None otherwise."""
        live = self.fresh(SHOWN)
        if live is None or (live["solarW"] is None and live["socPercent"] is None):
            return None
        return {"watts": None if live["solarW"] is None else round(live["solarW"]),
                "soc": None if live["socPercent"] is None else round(live["socPercent"])}

    def public(self, owner: bool = False) -> dict:
        """GET /api/energy: never a key – only whether it is there. The owner also reads the key names of an answer
        without a known value in `error`."""
        d = self.stored()
        serial = d.get("serial") if isinstance(d.get("serial"), str) else None
        live = self.fresh(SHOWN)
        error = self.error
        if error and owner and self.unknown_keys:
            error = f"{error} – erhaltene Schlüssel: {self.unknown_keys}"
        return {"configured": self.configured(),
                "accessKey": "hinterlegt" if d.get("accessKey") else None,
                "secretKey": "hinterlegt" if d.get("secretKey") else None,
                "serial": mask(serial) if serial else None,
                "live": ({k: live[k] for k in ("solarW", "socPercent", "gridW", "loadW", "at")} if live else None),
                "error": error, "profileDays": self.profile.day_count(), "paused": self.paused,
                "pollSeconds": round(POLL)}

    def poll_delay(self) -> float:
        """Pause before the next call: 5 min, while failing 5, 10, 20 min … at most 30 min."""
        if not self.failing or self._fails <= 1:
            return POLL
        return min(MAX_BACKOFF, POLL * 2 ** min(self._fails - 1, 10))

    # --- polling ---------------------------------------------------------------------------------------------------
    def url(self, serial: str) -> str:
        return f"{HOST}{QUOTA_PATH}?{urlencode({'sn': serial})}"

    async def _serials(self, fetch: Fetch, cred: dict) -> list[str]:
        """The entered serial first (if there is one), then every other online device of the account (a STREAM system
        has several and only its main unit reports battery, grid and load). Falls back to the entered serial; without
        one and without a list there is nobody to ask."""
        now = self.clock()
        if not self._devices or now - self._devices_at >= LIST_TTL:
            try:
                ans = await fetch(f"{HOST}{LIST_PATH}", signed_headers({}, cred["accessKey"], cred["secretKey"]))
                rows = ans.get("data") if isinstance(ans, dict) and str(ans.get("code")) == "0" else None
                if isinstance(rows, list):
                    sns = [d["sn"] for d in rows if isinstance(d, dict) and isinstance(d.get("sn"), str)
                           and SERIAL_RE.match(d["sn"]) and d.get("online", 1) in (1, True, "1")]
                    self._devices = sns[:MAX_DEVICES]
                    self._devices_at = now
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – the list is optional: the entered serial still works
                self._devices_at = now
        own = cred.get("serial")
        return [*([own] if own else []), *(sn for sn in self._devices if sn != own)]

    def _set_main(self, serial: str | None) -> None:
        """Remembers (or forgets) the main unit next to the credentials – the live values stay."""
        d = dict(self.stored())
        if d.get("main") == serial:
            return
        if serial is None:
            d.pop("main", None)
        else:
            d["main"] = serial
        self.vault.write_json(SECRET_FILE, d)

    async def _ask(self, fetch: Fetch, cred: dict, sn: str) -> tuple[dict | None, str | None]:
        """One device's values → (parsed, None) or (None, EcoFlow's error text)."""
        answer = await fetch(self.url(sn), signed_headers({"sn": sn}, cred["accessKey"], cred["secretKey"]))
        code = answer.get("code") if isinstance(answer, dict) else None
        if str(code) != "0":
            msg = answer.get("message") if isinstance(answer, dict) and isinstance(answer.get("message"), str) else ""
            return None, f"EcoFlow meldet: {msg[:120] or 'Fehler'} (Code {str(code)[:12]})"
        return parse_quota(answer.get("data")), None

    async def _collect(self, fetch: Fetch, cred: dict) -> tuple[list[dict], str | None]:
        """The values of this poll: one call to the main unit. Without a known main unit all devices are asked (a
        sweep, at most every SWEEP_TTL) and the one that reports the system's values is remembered; between two sweeps
        only one device is asked: the entered serial, or without one the first of the list."""
        now = self.clock()
        main = cred.get("main") if isinstance(cred.get("main"), str) and SERIAL_RE.match(cred["main"]) else None
        single = main or cred.get("serial") or (self._devices[0] if self._devices else None)
        sweep = main is None and (single is None or self._sweep_at is None or not 0 <= now - self._sweep_at < SWEEP_TTL)
        serials = await self._serials(fetch, cred) if sweep else [single]
        if not serials:
            return [], NO_DEVICE
        parts: dict[str, dict] = {}
        first_error = None
        for sn in serials:
            part, error = await self._ask(fetch, cred, sn)
            if part is None:
                first_error = first_error or error
            else:
                parts[sn] = part
        if sweep and parts:
            self._sweep_at = now
            found = [sn for sn, p in parts.items() if reports_system(p)]
            if found:
                self._main_misses = 0
                self._set_main(max(found, key=lambda sn: parts[sn].get("socPercent") or 0.0))
        elif main is not None:
            self._main_misses = 0 if main in parts and reports_system(parts[main]) else self._main_misses + 1
            if self._main_misses >= MAIN_MISSES:        # it stopped reporting: the next sweep looks for it again
                self._main_misses = 0
                self._set_main(None)
        return list(parts.values()), first_error

    async def refresh(self, fetch: Fetch) -> bool:
        cred = self.credentials()
        if cred is None:
            return False
        unknown = None
        try:
            parts, first_error = await self._collect(fetch, cred)
            if not parts:
                raise ValueError(first_error or "EcoFlow meldet keine Werte")
            values = combine(parts)
            if values["solarW"] and not sun_up(self.clock()):
                values["solarW"] = 0.0      # night: what the main unit calls PV is the other units' battery (sun_up)
            names = key_names(values["keys"], cred.get("serial"))
            if not self._keys_logged:
                # once (per set of credentials), before anything is decided about the values: which names came –
                # names only, never a value – in the journal (INFO), so the candidates can be checked on the real device
                log.info("EcoFlow-Schlüssel in der Antwort: %s", names)
                self._keys_logged = True
            if values["solarW"] is None and values["socPercent"] is None and values["gridW"] is None:
                unknown = names
                raise ValueError("keine bekannten Werte in der Antwort")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 – any network/API/parse error: keep the last values
            text = str(e)[:200] or type(e).__name__
            if not self.failing:
                log.warning("EcoFlow nicht abrufbar: %s", text)
            self.failing, self.error, self.unknown_keys = True, text, unknown
            self._fails += 1
            return False
        if self.failing:
            log.info("EcoFlow wieder abrufbar")
        self.failing, self.error, self.unknown_keys, self._fails = False, None, None, 0
        now = self.clock()
        self.live = {**{k: values[k] for k in ("solarW", "socPercent", "gridW", "loadW")}, "at": now}
        self.diary = values.get("diary") or {}     # raw values and AI-mode switches for the Akku-Tagebuch (hub)
        if values["solarW"] is not None:
            self.profile.add(now, values["solarW"])
        self.version += 1
        for fn in list(self.listeners):
            try:
                fn(self.live)
            except Exception:  # noqa: BLE001 – a listener never stops the polling
                log.exception("EcoFlow-Beobachter fehlgeschlagen")
        return True

    async def run(self, fetch: Fetch) -> None:
        self._wake = asyncio.Event()
        while True:
            try:
                if self.configured() and not self.paused:
                    await self.refresh(fetch)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – the loop never ends on a bug
                log.exception("EcoFlow")
            self._wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.poll_delay())

    def start(self, fetch: Fetch) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(fetch))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        if self.profile.dirty:                     # the samples of the current slot
            self.profile.save()


# --- routes ----------------------------------------------------------------------------------------------------------

def _check(body: dict) -> dict:
    from .errors import invalid
    out = {}
    for key, rx, text in (("accessKey", FIELD_RE, "Bitte den Access Key aus der EcoFlow-Entwicklerkonsole eintragen."),
                          ("secretKey", FIELD_RE, "Bitte den Secret Key aus der EcoFlow-Entwicklerkonsole eintragen."),
                          ("serial", SERIAL_RE, "Die Seriennummer besteht aus 6 bis 40 Buchstaben und Ziffern.")):
        v = body.get(key)
        if v is None or (isinstance(v, str) and not v.strip()):
            continue                                  # empty: keep what is stored
        if not isinstance(v, str) or not rx.match(v.strip()):
            raise invalid(text, key)
        out[key] = v.strip().upper() if key == "serial" else v.strip()
    if not out:
        raise invalid("Bitte die Zugangsdaten eintragen.", "accessKey")
    return out


def _is_owner(request) -> bool:
    """The owner (or a request without user management: tests, local tools) – members read the page too."""
    from .users import ROLE
    return request.get(ROLE, "owner") == "owner"


def energy_json(hub, owner: bool) -> dict:
    """GET /api/energy: the EcoFlow STREAM and Tibber (API.md 26) – never a key or a token."""
    return {"ecoflow": hub.solar.public(owner=owner), "tibber": hub.tibber.public()}


async def get_energy(request):
    from aiohttp import web
    from .hub import HUB
    return web.json_response(energy_json(request.app[HUB], _is_owner(request)))


async def put_energy(request):
    from aiohttp import web
    from .features import json_body
    from .hub import HUB
    hub = request.app[HUB]
    values = _check(await json_body(request))
    hub.solar.store(values)
    serial = hub.solar.stored().get("serial")
    names = {"accessKey": "Access Key", "secretKey": "Secret Key", "serial": "Seriennummer"}
    hub.eventlog.add("info", "EcoFlow: " + ", ".join(names[k] for k in values) + " hinterlegt"
                     + (f" (STREAM {mask(serial)})" if serial else ""), "MakerSlice")
    return web.json_response(energy_json(hub, owner=True))                          # PUT: owner only (users.py)


async def put_pause(request):
    """PUT /api/energy/pause {"paused": true | false}: the owner pauses or resumes the calls to EcoFlow."""
    from aiohttp import web
    from .errors import invalid
    from .features import json_body
    from .hub import HUB
    hub = request.app[HUB]
    on = (await json_body(request)).get("paused")
    if not isinstance(on, bool):
        raise invalid("Bitte „paused“ mit true oder false senden.", "paused")
    if on != hub.solar.paused:
        hub.solar.set_paused(on)
        hub.eventlog.add("info", "EcoFlow: Abfrage pausiert" if on else "EcoFlow: Abfrage läuft wieder", "MakerSlice")
        for rt in hub.runtimes.values():
            rt.emit()
    return web.json_response(energy_json(hub, owner=True))                          # PUT: owner only (users.py)


async def delete_energy(request):
    from aiohttp import web
    from .hub import HUB
    hub = request.app[HUB]
    hub.solar.clear()
    hub.eventlog.add("info", "EcoFlow: Zugangsdaten gelöscht", "MakerSlice")
    for rt in hub.runtimes.values():
        rt.emit()
    return web.Response(status=204)


def setup(app) -> None:
    r = app.router
    r.add_get("/api/energy", get_energy)
    r.add_put("/api/energy", put_energy)
    r.add_delete("/api/energy", delete_energy)
    r.add_put("/api/energy/pause", put_pause)
