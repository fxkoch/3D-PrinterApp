#!/usr/bin/env python3
"""MakerSlice meter bridge: pretends to be an everHome EcoTracker so that an EcoFlow STREAM system reads the house
meter locally, without EcoFlow's cloud link to Tibber (which broke on 2026-12-17: the Tibber Pulse worked in Tibber's
app and showed "nicht online" in EcoFlow's).

What EcoFlow sees (everHome's documented local API, emulated like sdeigm/uni-meter does):
    GET http://<ip>:80/v1/json → {"power": W, "powerAvg": W, "energyCounterIn": Wh, "energyCounterOut": Wh}
    power is positive while the house draws from the grid and negative while it feeds in; powerAvg is the mean of the
    last minute; everything else answers 404.
    mDNS: service _everhome._tcp, instance ecotracker-<12 hex>, TXT ip=…, serial=<12 hex>, productid=1137.
Measured on the real system (18.12.2026, STREAM Ultra + 3 STREAM AC): after "EcoTracker IR" was added in the EcoFlow
app, one unit ("ESP32 HTTP Client/1.0") polls /v1/json about 50 times a minute.

Where the values come from (MB_SOURCE):
    tibber-live    Tibber's live subscription (GraphQL over WebSocket, personal token): a value every 10–20 s, needs
                   the internet. Proven for a whole night.
    tibber-bridge  the Tibber Bridge on the LAN (its web server switched on for good, user admin + the password from
                   the label): the meter's telegram every few seconds, no internet. Written from the public
                   descriptions (marq24/ha-tibber-pulse-local) and NOT yet run against a real bridge.

Safety rule: without a value younger than MB_STALE seconds the answer is 503, never an old number – the batteries
must not regulate on a frozen reading. Nothing here writes to EcoFlow or to the meter.

Needs Python 3.9+, python3-aiohttp, and for the announcement avahi-publish-service (Linux) or dns-sd (macOS).
Secrets are read from files and never logged: $CREDENTIALS_DIRECTORY/tibber (plain token or {"token": …}) and
$CREDENTIALS_DIRECTORY/bridge (the bridge password); MB_TIBBER_FILE / MB_BRIDGE_FILE name other paths."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import os
import random
import re
import secrets
import signal
import socket
import sys
import time
from pathlib import Path

log = logging.getLogger("meterbridge")

TIBBER_API = "https://api.tibber.com/v1-beta/gql"
AGENT = {"User-Agent": "MakerSlice-meterbridge/1.0"}
# s without a value on an open Tibber connection: close it and connect again. Tibber sends one every 10–20 s, and the
# answer turns 503 after 60 s (MB_STALE): with 90 s here a silent connection cost EcoFlow a minute without a meter
# (2026-12-18, 07:02). 40 s plus the first short pause brings the values back before that.
QUIET = 40.0
FIRST_RETRY = 5.0       # s before connecting again after a connection that had worked
BRIDGE_POLL = 2.0       # s between two reads of the Tibber Bridge
MAX_WATTS = 200_000.0   # a house meter never shows more: such a number is a decoding error
RSS_LIMIT = 150         # MB – above it the service ends and systemd starts it again (netzpi's rule for services)


# --- the latest reading -----------------------------------------------------------------------------------------------

class Meter:
    """The newest value of the house meter and the last minute of them."""

    def __init__(self, stale: float = 60.0, window: float = 60.0, clock=time.monotonic) -> None:
        self.stale, self.window, self.clock = stale, window, clock
        self.at: float | None = None
        self.net = 0.0
        self.counter_in: float | None = None       # Wh
        self.counter_out: float | None = None
        self.count = 0
        self._hist: collections.deque = collections.deque()

    def put(self, net_w: float, in_wh: float | None = None, out_wh: float | None = None) -> bool:
        """A new reading: net watts (+ from the grid, − into it) and the meter's counters in Wh if it sent them."""
        if not isinstance(net_w, (int, float)) or isinstance(net_w, bool) or net_w != net_w or abs(net_w) > MAX_WATTS:
            return False
        now = self.clock()
        self.at, self.net = now, float(net_w)
        if in_wh is not None:
            self.counter_in = float(in_wh)
        if out_wh is not None:
            self.counter_out = float(out_wh)
        self._hist.append((now, float(net_w)))
        while self._hist and now - self._hist[0][0] > self.window:
            self._hist.popleft()
        self.count += 1
        return True

    def age(self) -> float | None:
        return None if self.at is None else self.clock() - self.at

    def snapshot(self) -> dict | None:
        """The body of /v1/json, or None without a fresh value."""
        age = self.age()
        if age is None or age > self.stale:
            return None
        now = self.clock()
        vals = [v for t, v in self._hist if now - t <= self.window] or [self.net]
        body = {"power": int(round(self.net)), "powerAvg": int(round(sum(vals) / len(vals)))}
        if self.counter_in is not None:
            body["energyCounterIn"] = round(self.counter_in, 1)
        if self.counter_out is not None:
            body["energyCounterOut"] = round(self.counter_out, 1)
        return body


# --- decoding the meter's telegram (Tibber Bridge) ------------------------------------------------------------------

OBIS_POWER = bytes.fromhex("0100100700ff")        # 1-0:16.7.0*255 power, all phases, with sign
OBIS_POWER_IN = bytes.fromhex("0100010700ff")     # 1-0:1.7.0 power from the grid
OBIS_POWER_OUT = bytes.fromhex("0100020700ff")    # 1-0:2.7.0 power into the grid
OBIS_IN = bytes.fromhex("0100010800ff")           # 1-0:1.8.0 energy from the grid
OBIS_OUT = bytes.fromhex("0100020800ff")          # 1-0:2.8.0 energy into the grid
_PLAIN = re.compile(rb"1-0:(\d+)\.(\d+)\.(\d+)(?:\*255)?\(([-+]?[0-9.]+)\*(k?Wh?)\)")


def _sml_item(buf: bytes, i: int):
    """One SML element at i → (value, next index): int, bool, bytes, list or None (an empty, optional field)."""
    b = buf[i]
    if b == 0x00:                                   # end of an SML message
        return None, i + 1
    typ, length, n = (b >> 4) & 0x07, b & 0x0F, 1
    while b & 0x80:                                 # the length goes on in the next byte
        b = buf[i + n]
        length, n = (length << 4) | (b & 0x0F), n + 1
    i += n
    if typ == 7:                                    # a list: length counts its elements
        items = []
        for _ in range(length):
            v, i = _sml_item(buf, i)
            items.append(v)
        return items, i
    length -= n                                     # everything else: the length includes its own header
    if length < 0 or i + length > len(buf):
        raise ValueError("SML: Länge passt nicht")
    raw = bytes(buf[i:i + length])
    i += length
    if not raw:
        return None, i
    if typ == 5:
        return int.from_bytes(raw, "big", signed=True), i
    if typ == 6:
        return (int.from_bytes(raw, "big", signed=False), len(raw)), i     # with its size, see _number
    if typ == 4:
        return bool(raw[0]), i
    return raw, i


def _number(v, signed_hint: bool = False):
    """The int of an SML integer. An unsigned one comes as (value, bytes): some meters send a negative power as an
    unsigned number of 3 and more bytes – a value in its top half would be megawatts, so it is read with its sign.
    Short unsigned values (1 or 2 bytes) stay as they are."""
    if isinstance(v, tuple):
        value, size = v
        if signed_hint and size >= 3 and value >= 1 << (8 * size - 1):
            value -= 1 << (8 * size)
        return value
    return v if type(v) is int else None


def decode_sml(buf: bytes) -> dict:
    """{OBIS name (6 bytes): value in W or Wh} of every electricity entry in an SML telegram. Looks for the entries
    themselves (name, status, time, unit, scaler, value), so it does not depend on the frame around them."""
    out: dict = {}
    i = 0
    while True:
        i = buf.find(b"\x07\x01\x00", i)
        if i < 0:
            return out
        name = bytes(buf[i + 1:i + 7])
        j = i + 7
        i += 1
        if len(name) != 6 or name[5] != 0xFF:
            continue
        try:
            _status, j = _sml_item(buf, j)
            _time, j = _sml_item(buf, j)
            unit, j = _sml_item(buf, j)
            scaler, j = _sml_item(buf, j)
            value, j = _sml_item(buf, j)
        except (IndexError, ValueError, RecursionError):
            continue
        number = _number(value, signed_hint=name in (OBIS_POWER, OBIS_POWER_IN, OBIS_POWER_OUT))
        exp = _number(scaler)
        if number is None or isinstance(unit, (bytes, list)) or (scaler is not None and exp is None):
            continue
        out[name] = number * 10.0 ** (exp or 0)


def decode_plain(buf: bytes) -> dict:
    """The same from a plain-text telegram (lines such as 1-0:16.7.0*255(000123*W))."""
    out: dict = {}
    for a, b, c, num, unit in _PLAIN.findall(buf):
        try:
            value = float(num) * (1000.0 if unit.startswith(b"k") else 1.0)
        except ValueError:
            continue
        out[bytes((1, 0, int(a) & 0xFF, int(b) & 0xFF, int(c) & 0xFF, 0xFF))] = value
    return out


def reading(buf: bytes) -> tuple | None:
    """(net watts, Wh from the grid | None, Wh into the grid | None) of a meter telegram, None without a power."""
    values = decode_sml(buf) or decode_plain(buf)
    power = values.get(OBIS_POWER)
    if power is None and OBIS_POWER_IN in values:
        power = values[OBIS_POWER_IN] - values.get(OBIS_POWER_OUT, 0.0)
    if power is None or abs(power) > MAX_WATTS:
        return None
    return power, values.get(OBIS_IN), values.get(OBIS_OUT)


# --- secrets ----------------------------------------------------------------------------------------------------------

def secret(name: str, env: str) -> str:
    """A secret from $<env> (a path) or systemd's credentials directory; a JSON file {"token": …} works too."""
    path = os.environ.get(env) or os.path.join(os.environ.get("CREDENTIALS_DIRECTORY", ""), name)
    text = Path(path).read_text().strip()
    if text.startswith("{"):
        data = json.loads(text)
        text = str(data.get("token") or data.get("password") or "")
    if not text:
        raise RuntimeError(f"{name}: die Datei ist leer")
    return text


# --- source: Tibber's live subscription -------------------------------------------------------------------------------

def tibber_net(m: dict) -> tuple | None:
    """A liveMeasurement → (net watts, Wh in, Wh out). Tibber gives the draw in `power`, the feed-in in
    `powerProduction` (both ≥ 0) and the counters in kWh."""
    if not isinstance(m, dict) or not isinstance(m.get("power"), (int, float)) or isinstance(m.get("power"), bool):
        return None
    prod = m.get("powerProduction")
    net = float(m["power"]) - (float(prod) if isinstance(prod, (int, float)) and not isinstance(prod, bool) else 0.0)
    kwh = [m.get(k) for k in ("lastMeterConsumption", "lastMeterProduction")]
    wh = [float(v) * 1000.0 if isinstance(v, (int, float)) and not isinstance(v, bool) else None for v in kwh]
    return net, wh[0], wh[1]


async def tibber_session(meter: Meter, token: str) -> None:
    import aiohttp
    async with aiohttp.ClientSession() as s:
        q = "{ viewer { websocketSubscriptionUrl homes { id features { realTimeConsumptionEnabled } } } }"
        async with s.post(TIBBER_API, json={"query": q}, headers={"Authorization": "Bearer " + token, **AGENT},
                          timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status != 200:
                raise RuntimeError(f"Tibber antwortet mit HTTP {r.status}")
            d = await r.json()
        if d.get("errors"):
            raise RuntimeError("Tibber: " + "; ".join(str(e.get("message"))[:100] for e in d["errors"]))
        v = d["data"]["viewer"]
        homes = [h for h in v["homes"] if (h.get("features") or {}).get("realTimeConsumptionEnabled")]
        if not homes:
            raise RuntimeError("Tibber meldet keinen Haushalt mit aktivem Pulse")
        sub = ('subscription { liveMeasurement(homeId: "%s") { timestamp power powerProduction '
               'lastMeterConsumption lastMeterProduction } }' % homes[0]["id"])
        async with s.ws_connect(v["websocketSubscriptionUrl"], protocols=("graphql-transport-ws",), headers=AGENT,
                                heartbeat=None) as ws:
            await ws.send_json({"type": "connection_init", "payload": {"token": token}})
            while True:
                msg = await ws.receive(timeout=QUIET)
                if msg.type != aiohttp.WSMsgType.TEXT:
                    log.info("Tibber hat die Verbindung beendet (%s)", msg.type.name)
                    return
                m = json.loads(msg.data)
                kind = m.get("type")
                if kind == "connection_ack":
                    log.info("bei Tibber angemeldet, Live-Werte abonniert")
                    await ws.send_json({"id": "1", "type": "subscribe", "payload": {"query": sub}})
                elif kind == "next":
                    p = m.get("payload") or {}
                    if p.get("errors"):
                        raise RuntimeError("Datenstrom: " + "; ".join(str(e.get("message"))[:100] for e in p["errors"]))
                    got = tibber_net((p.get("data") or {}).get("liveMeasurement"))
                    if got is not None:
                        meter.put(*got)
                elif kind == "ping":
                    await ws.send_json({"type": "pong"})
                elif kind == "error":
                    raise RuntimeError("Abo abgelehnt: " + "; ".join(str(e.get("message"))[:100] for e in (m.get("payload") or [])))
                elif kind == "complete":
                    log.info("Tibber hat den Datenstrom beendet")
                    return


def retry_wait(last: float, values: int) -> float:
    """Pause before the next connection: short after one that delivered values, else growing from 10 s to 10 min."""
    return FIRST_RETRY if values >= 5 else min(600.0, max(10.0, last * 2))


async def run_tibber(meter: Meter) -> None:
    """Keeps one subscription open. After a break of a connection that had worked: 5 s. While it keeps failing: 10 s,
    then doubling up to 10 min. Always plus a random part – Tibber asks clients not to reconnect in a tight loop."""
    wait = FIRST_RETRY
    while True:
        before = meter.count
        try:
            await tibber_session(meter, secret("tibber", "MB_TIBBER_FILE"))
        except asyncio.CancelledError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            log.warning("%.0f s kein Wert von Tibber, verbinde neu", QUIET)
        except Exception as e:  # noqa: BLE001 – the bridge keeps trying
            log.warning("Tibber: %s: %s", type(e).__name__, str(e)[:140])
        wait = retry_wait(wait, meter.count - before)
        await asyncio.sleep(wait + random.uniform(0, wait / 2))


# --- source: the Tibber Bridge on the LAN -----------------------------------------------------------------------------

async def run_bridge(meter: Meter, url: str, node: str) -> None:
    """Reads the meter's telegram from the bridge's web server every BRIDGE_POLL seconds (newer firmware:
    /node_data.json, older: /data.json). Errors: wait longer, up to 30 s, and say so once per kind."""
    import aiohttp
    paths, k, wait, said = ("/node_data.json", "/data.json"), 0, BRIDGE_POLL, None
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as s:
        while True:
            try:
                auth = aiohttp.BasicAuth("admin", secret("bridge", "MB_BRIDGE_FILE"))
                async with s.get(url.rstrip("/") + paths[k], params={"node_id": node}, auth=auth) as r:
                    if r.status == 404:
                        k = 1 - k
                        raise RuntimeError(f"die Bridge kennt {paths[1 - k]} nicht, versuche {paths[k]}")
                    if r.status == 401:
                        raise RuntimeError("die Bridge lehnt das Passwort ab")
                    if r.status != 200:
                        raise RuntimeError(f"die Bridge antwortet mit HTTP {r.status}")
                    raw = await r.read()
                got = reading(raw)
                if got is None:
                    raise RuntimeError(f"kein Leistungswert im Zählertelegramm ({len(raw)} Bytes)")
                meter.put(*got)
                if said is not None:
                    log.info("Tibber-Bridge liefert wieder Werte")
                wait, said = BRIDGE_POLL, None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 – the bridge keeps trying
                text = f"{type(e).__name__}: {str(e)[:140]}"
                if text != said:
                    log.warning("Tibber-Bridge: %s", text)
                wait, said = min(30.0, max(wait, BRIDGE_POLL) * 2), text
            await asyncio.sleep(wait)


# --- what EcoFlow asks ------------------------------------------------------------------------------------------------

class Stats:
    """Who asks how often – one line for a new kind of client, a summary every few minutes (the journal stays small)."""

    def __init__(self) -> None:
        self.hits: collections.Counter = collections.Counter()
        self.seen: set = set()

    def hit(self, ip: str | None, what: str, status: int, agent: str | None) -> None:
        if len(self.hits) < 500:
            self.hits[(ip or "?", what, status)] += 1
        key = (ip, what, (agent or "ohne Angabe")[:70])
        if key not in self.seen and len(self.seen) < 200:
            self.seen.add(key)
            log.info("erste Anfrage von %s: %s → %s (Programm: %s)", ip, what, status, key[2])

    def summary(self, meter: Meter, minutes: float, got: int) -> str:
        who = ", ".join(f"{ip} {what} → {code}: {n}×" for (ip, what, code), n in sorted(self.hits.items())) or "keine Anfragen"
        self.hits.clear()
        age = meter.age()
        return (f"{got / minutes:.1f} Werte/min, letzter {round(meter.net)} W vor "
                f"{'–' if age is None else round(age)} s | {who}")


def make_app(meter: Meter, stats: Stats):
    from aiohttp import web

    @web.middleware
    async def count(request, handler):
        what = f"{request.method} {request.path[:60]}"
        try:
            response = await handler(request)
        except web.HTTPException as e:
            stats.hit(request.remote, what, e.status, request.headers.get("User-Agent"))
            raise
        stats.hit(request.remote, what, response.status, request.headers.get("User-Agent"))
        return response

    async def v1_json(_request):
        body = meter.snapshot()
        if body is None:
            return web.json_response({"error": "no fresh meter value"}, status=503)
        return web.json_response(body)

    app = web.Application(middlewares=[count])
    app.router.add_get("/v1/json", v1_json)
    return app


# --- the announcement in the network ---------------------------------------------------------------------------------

def identity(state_dir: Path) -> dict:
    """Name and serial of this EcoTracker, made once and kept (EcoFlow binds the meter to its serial; a serial shared
    with other installations gets unlinked, uni-meter issue 383). MB_MAC / MB_SERIAL set them by hand."""
    path = state_dir / "identity.json"
    ident: dict = {}
    with contextlib.suppress(OSError, ValueError):
        ident = json.loads(path.read_text())
    if not (isinstance(ident.get("mac"), str) and isinstance(ident.get("serial"), str)):
        raw = bytearray(secrets.token_bytes(6))
        raw[0] = (raw[0] | 0x02) & 0xFE            # locally administered, unicast: collides with no real device
        ident = {"mac": raw.hex().upper(), "serial": secrets.token_hex(6)}
        with contextlib.suppress(OSError):
            state_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(ident))
    for key, env in (("mac", "MB_MAC"), ("serial", "MB_SERIAL")):
        if re.fullmatch(r"[0-9A-Fa-f]{12}", os.environ.get(env, "")):
            ident[key] = os.environ[env].upper() if key == "mac" else os.environ[env].lower()
    return ident


def lan_ip() -> str:
    """This machine's address towards the home network (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    finally:
        s.close()


def announce_command(name: str, port: int, ip: str, serial: str) -> list:
    txt = [f"ip={ip}", f"serial={serial}", "productid=1137"]
    if sys.platform == "darwin":
        return ["dns-sd", "-R", name, "_everhome._tcp", "local", str(port), *txt]
    return ["avahi-publish-service", name, "_everhome._tcp", str(port), *txt]


async def announce(cmd: list, meter: Meter | None = None) -> None:
    """Keeps the mDNS announcement alive as a child process; it ends with this program. With a meter: only once it
    had a first value – a bridge without its secret yet (a new Pi) stays silent, so it never competes with the one
    EcoFlow uses now under the same name."""
    while meter is not None and meter.count == 0:
        await asyncio.sleep(5)
    while True:
        try:
            p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        except FileNotFoundError:
            log.error("%s fehlt – ohne Ankündigung findet die EcoFlow-App den Zähler nicht", cmd[0])
            return
        try:
            code = await p.wait()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                p.terminate()
            raise
        log.warning("Ankündigung im Netz beendet (Code %s), neuer Versuch in 15 s", code)
        await asyncio.sleep(15)


# --- the record -------------------------------------------------------------------------------------------------------

RECORD_DAYS = 90
RECORD_HEAD = "zeit;werte;min_w;mittel_w;max_w;bezug_wh;einspeisung_wh\n"


def record_line(meter: Meter, now_wall: float) -> str | None:
    """One line for the minute that just ended: values received, min/mean/max watts, the meter's counters; None
    without a value in that minute."""
    now = meter.clock()
    vals = [v for t, v in meter._hist if now - t <= 60.0]
    if not vals:
        return None
    def wh(v):
        return "" if v is None else f"{v:.1f}"
    return (f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(now_wall))};{len(vals)};{min(vals):.0f};"
            f"{sum(vals) / len(vals):.0f};{max(vals):.0f};{wh(meter.counter_in)};{wh(meter.counter_out)}\n")


async def recorder(meter: Meter, folder: Path, days: int = RECORD_DAYS) -> None:
    """A line per minute to <folder>/YYYY-MM-DD.csv (what the house drew and fed in – to see later whether the
    batteries regulate well); files older than `days` go. Never stops the bridge."""
    with contextlib.suppress(OSError):
        folder.mkdir(parents=True, exist_ok=True)
    while True:
        await asyncio.sleep(60 - time.time() % 60 + 0.5)
        line = record_line(meter, time.time() - 1)
        if line is None:
            continue
        path = folder / (line[:10] + ".csv")
        try:
            new = not path.exists()
            with open(path, "a", encoding="utf-8") as f:
                f.write((RECORD_HEAD if new else "") + line)
            if new:
                for old in sorted(folder.glob("*.csv"))[:-days]:
                    old.unlink()
        except OSError as e:
            log.warning("Verlauf nicht geschrieben: %s", e)


# --- running ----------------------------------------------------------------------------------------------------------

def rss_mb() -> float:
    with contextlib.suppress(OSError, ValueError, IndexError):
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e6
    return 0.0


async def housekeeping(meter: Meter, stats: Stats, every: float = 600.0) -> None:
    last, t0, was_fresh = meter.count, time.monotonic(), None
    while True:
        await asyncio.sleep(15)
        fresh = meter.snapshot() is not None
        if was_fresh is not None and fresh != was_fresh:
            log.warning("Zählerwert ist wieder frisch" if fresh else
                        "kein frischer Zählerwert mehr – EcoFlow bekommt Fehler 503, bis wieder einer kommt")
        was_fresh = fresh
        if rss_mb() > RSS_LIMIT:
            log.error("Speichergrenze überschritten (%.0f MB) – Neustart durch systemd", rss_mb())
            os._exit(3)
        if time.monotonic() - t0 >= every:
            log.info("Stand: %s", stats.summary(meter, (time.monotonic() - t0) / 60, meter.count - last))
            last, t0 = meter.count, time.monotonic()


async def main() -> None:
    from aiohttp import web
    env = os.environ
    source = env.get("MB_SOURCE", "tibber-live")
    port = int(env.get("MB_PORT", "80"))
    state = Path(env.get("MB_STATE") or env.get("STATE_DIRECTORY") or Path(__file__).resolve().parent)
    meter, stats = Meter(stale=float(env.get("MB_STALE", "60"))), Stats()
    ident, ip = identity(state), env.get("MB_ANNOUNCE_IP") or lan_ip()
    name = "ecotracker-" + ident["mac"]
    runner = web.AppRunner(make_app(meter, stats), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, env.get("MB_BIND", "0.0.0.0"), port).start()
    if source == "tibber-bridge":
        feed = run_bridge(meter, env.get("MB_BRIDGE_URL", "http://tibber-bridge.local"), env.get("MB_BRIDGE_NODE", "1"))
    elif source == "tibber-live":
        feed = run_tibber(meter)
    else:
        raise SystemExit(f"MB_SOURCE={source}: bekannt sind tibber-live und tibber-bridge")
    tasks = [asyncio.ensure_future(t) for t in (feed, housekeeping(meter, stats))]
    if env.get("MB_RECORD", "1") != "0":            # a line per minute in <state>/verlauf/
        tasks.append(asyncio.ensure_future(recorder(meter, state / "verlauf")))
    if env.get("MB_ANNOUNCE", "1") != "0":          # 0: serve only (tests, or the announcement is made elsewhere)
        tasks.append(asyncio.ensure_future(announce(announce_command(name, port, ip, ident["serial"]), meter)))
    log.info("EcoTracker-Nachbau läuft: http://%s:%s/v1/json, angekündigt als %s (Seriennummer %s), Quelle %s",
             ip, port, name, ident["serial"], source)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    waiter = asyncio.ensure_future(stop.wait())
    done, _ = await asyncio.wait([waiter, tasks[0]], return_when=asyncio.FIRST_COMPLETED)
    for t in tasks + [waiter]:
        t.cancel()
    await asyncio.gather(*tasks, waiter, return_exceptions=True)
    await runner.cleanup()
    if tasks[0] in done and not tasks[0].cancelled() and tasks[0].exception() is not None:
        raise tasks[0].exception()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    asyncio.run(main())
