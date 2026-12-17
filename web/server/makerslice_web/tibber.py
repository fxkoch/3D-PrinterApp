"""Tibber: what a kWh really costs the owner in each 15-min slot (API.md 26).

Until 17.12.2026 the hub estimated the owner's price from the spot price (costs.end_price: spot × (1 + VAT) +
surcharge). With the owner's personal access token Tibber says it exactly – VAT, grid fees and Tibber's fee included.

- Cloud only: POST https://api.tibber.com/v1-beta/gql (GraphQL) through outbound.py like every call into the internet,
  header `Authorization: Bearer <token>`. The owner creates the token at developer.tibber.com and enters it on the page
  „Energie“; it lives in the vault (secrets/tibber.json, 0600) and never goes to the browser, the journal or the event
  log.
- One small query: viewer.homes[].currentSubscription.priceInfo(resolution: QUARTER_HOURLY) { today, tomorrow { total
  energy tax startsAt } }. `total` (energy + tax, in the home's currency per kWh) × 100 = ct/kWh. Should the API reject
  the resolution argument, once more without it (hourly): an hour fills its four quarters. With several homes the first
  one with a subscription that has prices counts.
- An authentication error comes as HTTP 200 with errors[].extensions.code UNAUTHENTICATED: the errors count, not the
  status.
- Polled every 30 min, every 10 min between 13:00 and 15:00 local time until tomorrow's prices are there – only while a
  token is stored (and app.py started it: the power_prices switch, like EcoFlow). While it fails after 1, 2, 4, 8, at
  most 15 min; one journal line per outage; the last prices stay. Nothing here raises into the printers' poll loops.
- Kept from now − 50 h (a finished print is priced afterwards, API.md 25) to the end of tomorrow: in memory and in
  tibber_prices.json in the state dir – prices only, never the token.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path

from .store import write_atomic

log = logging.getLogger("makerslice.tibber")

API = "https://api.tibber.com/v1-beta/gql"
SECRET_FILE = "tibber.json"                   # vault: {"token"}
PRICE_FILE = "tibber_prices.json"             # state dir: {"fetchedAt", "prices": [[slot, ct], …]}
PAUSE_FILE = "tibber_pause.json"              # state dir: there = the owner paused the calls to Tibber
QUERY = ("{ viewer { homes { currentSubscription { priceInfo%s { today { total energy tax startsAt } "
         "tomorrow { total energy tax startsAt } } } } } }")
QUARTERS = "(resolution: QUARTER_HOURLY)"
SLOT = 900                                    # 15 min, the price grid
# Sparing (17.12.2026, the user's EcoFlow lost the Tibber Pulse the morning the token came: „Anscheinend mag er es
# nicht wenn beim Ecoflow mehrere Programme gleichzeitig auf den [Tibber-]api zugreifen“): the prices change once a
# day, so with tomorrow's prices nothing is asked until 13:00 of the next day, and with today's nothing before 13:00.
POLL = 1800.0                                 # every 30 min while a price is missing …
NEXT_DAY_POLL = 1800.0                        # … and
NEXT_DAY_WINDOW = (13 * 60, 15 * 60)          # … from 13:00 to 15:00 (minutes of the local day) until tomorrow is there
RETRY = 60.0                                  # while failing 1, 2, 4, 8 … min,
MAX_BACKOFF = 900.0                           # at most every 15 min
JITTER = 30.0                                 # never on the dot: Tibber asks clients to spread their calls
KEEP_BEFORE = 50 * 3600                       # kept from now − 50 h to the end of tomorrow
LIMIT = 256 * 1024                            # answer size (two days of quarters ≈ 20 KB per home)
MAX_TOTAL = 10.0                              # a total beyond ± 10 per kWh (currency units) is not a price
VALIDATION_CODES = ("GRAPHQL_VALIDATION_FAILED", "BAD_USER_INPUT")

# The token goes into a header: only characters a token is made of (Tibber: letters, digits, "-" and "_").
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{16,512}$")

Fetch = Callable[[str, dict, dict], Awaitable[dict]]      # (url, headers, JSON body) → the JSON answer


# --- the answer ------------------------------------------------------------------------------------------------------

def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def day_start(now: float, days: int = 0) -> float:
    """Local midnight `days` after the day of `now`."""
    return datetime.combine(datetime.fromtimestamp(now).date() + timedelta(days=days), datetime.min.time()).timestamp()


def _errors(answer) -> list[tuple[str, str]]:
    """errors[] of a GraphQL answer → [(message, extensions.code)]."""
    rows = answer.get("errors") if isinstance(answer, dict) else None
    out = []
    for e in rows if isinstance(rows, list) else []:
        if isinstance(e, dict):
            ext = e.get("extensions") if isinstance(e.get("extensions"), dict) else {}
            out.append((str(e.get("message") or ""), str(ext.get("code") or "")))
    return out


def rejects_resolution(answer) -> bool:
    """The API does not take priceInfo(resolution: QUARTER_HOURLY): a validation error – not an authentication one."""
    errs = _errors(answer)
    if not errs or any(code == "UNAUTHENTICATED" for _, code in errs):
        return False
    return any("resolution" in m.lower() or "quarter_hourly" in m.lower() or code in VALIDATION_CODES for m, code in errs)


def _starts(row: dict) -> float | None:
    try:
        return datetime.fromisoformat(row["startsAt"]).timestamp()       # "2026-12-17T00:00:00.000+01:00"
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def _slots(rows: list, hourly: bool) -> dict[int, float]:
    """priceInfo rows → {slot start (epoch, multiple of 15 min): total in ct/kWh}. The rows' own spacing says whether
    they are quarters or hours (a single row: what was asked for); an hour fills its four quarters."""
    good = sorted((t, r["total"]) for r in rows if isinstance(r, dict) and _finite(r.get("total"))
                  and abs(r["total"]) <= MAX_TOTAL and (t := _starts(r)) is not None)
    steps = [b[0] - a[0] for a, b in zip(good, good[1:]) if b[0] > a[0]]
    span = min(steps) if steps else (3600 if hourly else SLOT)
    n = max(1, min(4, round(span / SLOT)))
    out: dict[int, float] = {}
    for t, total in good:
        base = int(t) // SLOT * SLOT
        for k in range(n):
            out[base + k * SLOT] = round(total * 100, 3)
    return out


def parse(answer, now: float, hourly: bool = False) -> dict[int, float]:
    """The priceInfo answer → {slot start: ct/kWh the owner pays} from now − 50 h to the end of tomorrow, of the first
    home with a subscription that has prices. ValueError (a German reason for the page) on an error answer or without
    prices."""
    data = answer.get("data") if isinstance(answer, dict) else None
    viewer = data.get("viewer") if isinstance(data, dict) else None
    homes = viewer.get("homes") if isinstance(viewer, dict) else None
    lo, hi = now - KEEP_BEFORE - SLOT, day_start(now, 2)
    for home in homes if isinstance(homes, list) else []:
        sub = home.get("currentSubscription") if isinstance(home, dict) else None
        info = sub.get("priceInfo") if isinstance(sub, dict) else None
        if not isinstance(info, dict):
            continue
        rows = [r for day in ("today", "tomorrow") if isinstance(info.get(day), list) for r in info[day]]
        out = {s: p for s, p in _slots(rows, hourly).items() if lo < s < hi}
        if out:
            return out
    errs = _errors(answer)
    if any(code == "UNAUTHENTICATED" for _, code in errs):
        raise ValueError("Tibber lehnt den Schlüssel ab – bitte den Access Token prüfen")
    if errs:
        raise ValueError(f"Tibber meldet: {errs[0][0][:120] or 'Fehler'}")
    if not isinstance(homes, list):
        raise ValueError("unerwartete Antwort")
    raise ValueError("Tibber meldet kein Zuhause mit Preisen")


def outbound_fetch(outbound) -> Fetch:
    """POST through outbound.py (fixed host list, public addresses only, no cookies). quiet like EcoFlow: a failing
    call is logged by Tibber.refresh, one line per outage. A GraphQL error answer (errors[], also with HTTP 400) is
    returned for parse(), not raised."""
    async def fetch(url: str, headers: dict, body: dict) -> dict:
        r = await outbound.request("POST", url, kind="api", headers=headers, json_body=body, timeout=30.0, limit=LIMIT,
                                   quiet=True)
        data = r.json()
        if isinstance(data, dict) and (r.status == 200 or isinstance(data.get("errors"), list)):
            return data
        raise ValueError(f"HTTP {r.status}" if r.status != 200 else "keine JSON-Antwort")
    return fetch


# --- the client ------------------------------------------------------------------------------------------------------

class Tibber:
    def __init__(self, state_dir: Path, vault, clock: Callable[[], float] = time.time) -> None:
        self.path = state_dir / PRICE_FILE
        self.vault = vault
        self.clock = clock
        self.prices: dict[int, float] = {}         # slot start → ct/kWh the owner pays (Tibber's total)
        self.fetched_at = 0.0                      # last successful fetch
        self.failing = False
        self.error: str | None = None
        self.version = 0                           # changes with the prices
        self._fails = 0                            # failed calls in a row (the poll pause doubles)
        self._force = False                        # a new token: ask whatever is there
        self._pause_path = state_dir / PAUSE_FILE
        self.paused = self._pause_path.exists()    # the owner paused the calls: nothing is asked, the prices stay
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        if self.configured():                      # prices without a token are not used (the owner removed it)
            try:
                raw = json.loads(self.path.read_text())
                self.prices = {int(t): float(p) for t, p in raw.get("prices", [])
                               if isinstance(t, int) and _finite(p) and t % SLOT == 0}
                self.fetched_at = float(raw["fetchedAt"]) if _finite(raw.get("fetchedAt")) else 0.0
            except (OSError, ValueError, AttributeError, TypeError):
                pass
            self._prune(self.clock())

    # --- the token (vault) -----------------------------------------------------------------------------------------
    def token(self) -> str | None:
        d = self.vault.read_json(SECRET_FILE) if self.vault is not None else None
        t = d.get("token") if d else None
        return t if isinstance(t, str) and TOKEN_RE.match(t) else None

    def configured(self) -> bool:
        return self.token() is not None

    def store(self, token: str) -> None:
        """A (new) token, checked by the route. The prices stay until the next answer replaces them."""
        self.vault.write_json(SECRET_FILE, {"token": token})
        self._force = True
        self._reset()

    def clear(self) -> None:
        """No token, no Tibber prices: the hub estimates from the spot price again."""
        self.vault.delete(SECRET_FILE)
        self.prices, self.fetched_at = {}, 0.0
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)
        self._reset()

    def _reset(self) -> None:
        self.failing, self.error, self._fails = False, None, 0
        self._pause(False)                           # a new or removed token ends a pause
        self.version += 1
        if self._wake is not None:
            self._wake.set()                         # a new token: ask right away

    # --- pause (the owner's switch) --------------------------------------------------------------------------------
    def _pause(self, on: bool) -> None:
        if on:
            self._pause_path.write_text(json.dumps({"since": round(self.clock())}))
        else:
            with contextlib.suppress(OSError):
                self._pause_path.unlink()
        self.paused = on

    def set_paused(self, on: bool) -> None:
        """Paused: not a single call to Tibber; the prices already fetched stay in use until they run out (then the
        hub estimates from the spot price). Resumed: asked when a price is due (`due`)."""
        self._pause(on)
        self.failing, self.error, self._fails = False, None, 0
        self.version += 1
        if not on and self._wake is not None:
            self._wake.set()

    # --- prices ----------------------------------------------------------------------------------------------------
    def price_now(self) -> float | None:
        """Tibber's price of the current 15-min slot in ct/kWh, None without one."""
        return self.prices.get(int(self.clock()) // SLOT * SLOT)

    def series(self, start: float, end: float) -> list[float] | None:
        """The prices of every 15-min slot that [start, end) touches – None when one of them is missing."""
        s, out = int(start) // SLOT * SLOT, []
        while s < end:
            p = self.prices.get(s)
            if p is None:
                return None
            out.append(p)
            s += SLOT
        return out or None

    def average(self, start: float, seconds: float) -> float | None:
        """Mean ct/kWh over [start, start + seconds) – None unless every slot has a price."""
        vals = self.series(start, start + seconds)
        return sum(vals) / len(vals) if vals else None

    def has_tomorrow(self, now: float) -> bool:
        return bool(self.prices) and max(self.prices) >= day_start(now, 1) + 22 * 3600

    def public(self) -> dict:
        """GET /api/energy → "tibber": never the token – only whether it is there. until: the start of the last
        15-min slot with a price („Preise bis morgen 23:45 vorhanden“)."""
        on = self.configured()
        return {"configured": on, "token": "hinterlegt" if on else None, "now": self.price_now(),
                "until": max(self.prices) if self.prices else None, "fetchedAt": self.fetched_at or None,
                "error": self.error, "paused": self.paused}

    def _prune(self, now: float) -> None:
        lo, hi = now - KEEP_BEFORE - SLOT, day_start(now, 2)
        for t in [t for t in self.prices if not lo < t < hi]:
            del self.prices[t]

    def _save(self) -> None:
        try:
            write_atomic(self.path, json.dumps({"fetchedAt": self.fetched_at,
                                                "prices": sorted(self.prices.items())}).encode())
        except OSError as e:
            log.warning("tibber_prices.json nicht gespeichert: %s", e)

    # --- polling ---------------------------------------------------------------------------------------------------
    def due(self) -> bool:
        """Is there anything to ask for? Not while tomorrow's prices are there, and not before 13:00 while the current
        quarter hour has its price (a restart of MakerSlice then asks nothing)."""
        if self.failing or self.price_now() is None:
            return True
        now = self.clock()
        if self.has_tomorrow(now):
            return False
        d = datetime.fromtimestamp(now)
        return d.hour * 60 + d.minute >= NEXT_DAY_WINDOW[0]

    def poll_delay(self) -> float:
        """Pause before the next call. With tomorrow's prices: until 13:00 of the next day. With today's: until 13:00,
        then every 30 min until tomorrow's prices are there. Without a price for now: every 30 min. While failing 1,
        2, 4, 8 … at most 15 min."""
        if self.failing:
            return min(MAX_BACKOFF, RETRY * 2 ** min(max(self._fails, 1) - 1, 10))
        now = self.clock()
        first, last = NEXT_DAY_WINDOW
        if self.has_tomorrow(now):
            return max(POLL, day_start(now, 1) + first * 60 - now)
        d = datetime.fromtimestamp(now)
        minute = d.hour * 60 + d.minute + d.second / 60
        if first <= minute < last:
            return NEXT_DAY_POLL
        if minute < first:
            return (first - minute) * 60 if self.price_now() is not None else min(POLL, (first - minute) * 60)
        return POLL

    async def refresh(self, fetch: Fetch) -> bool:
        token = self.token()
        if token is None:
            return False
        headers = {"Authorization": f"Bearer {token}"}
        now = self.clock()
        try:
            answer, hourly = await fetch(API, headers, {"query": QUERY % QUARTERS}), False
            if rejects_resolution(answer):           # an API without 15-min prices: once more, hourly
                answer, hourly = await fetch(API, headers, {"query": QUERY % ""}), True
            new = parse(answer, now, hourly)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 – any network/API/parse error: keep the last prices
            text = (str(e).replace(token, "…")[:200] or type(e).__name__)     # never the token, whatever the answer says
            if not self.failing:
                log.warning("Tibber nicht abrufbar: %s", text)
            self.failing, self.error = True, text
            self._fails += 1
            return False
        if self.failing:
            log.info("Tibber wieder abrufbar")
        self.failing, self.error, self._fails = False, None, 0
        self.prices.update(new)
        self._prune(now)
        self.fetched_at = now
        self.version += 1
        self._save()
        return True

    async def run(self, fetch: Fetch) -> None:
        self._wake = asyncio.Event()
        while True:
            try:
                if self.configured() and not self.paused and (self._force or self.due()):
                    self._force = False
                    await self.refresh(fetch)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – the loop never ends on a bug
                log.exception("Tibber")
            self._wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.poll_delay() + random.uniform(0.0, JITTER))

    def start(self, fetch: Fetch) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(fetch))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None


# --- routes ----------------------------------------------------------------------------------------------------------

def _check(body: dict) -> str:
    from .errors import invalid
    v = body.get("token")
    if not isinstance(v, str) or not TOKEN_RE.match(v.strip()):
        raise invalid("Bitte den Access Token von developer.tibber.com eintragen.", "token")
    return v.strip()


async def put_tibber(request):
    from aiohttp import web
    from .ecoflow import energy_json
    from .features import json_body
    from .hub import HUB
    hub = request.app[HUB]
    hub.tibber.store(_check(await json_body(request)))
    hub.eventlog.add("info", "Tibber: Schlüssel hinterlegt", "MakerSlice")
    return web.json_response(energy_json(hub, owner=True))                          # PUT: owner only (users.py)


async def put_tibber_pause(request):
    """PUT /api/energy/tibber/pause {"paused": true | false}: the owner pauses or resumes the calls to Tibber."""
    from aiohttp import web
    from .ecoflow import energy_json
    from .errors import invalid
    from .features import json_body
    from .hub import HUB
    hub = request.app[HUB]
    on = (await json_body(request)).get("paused")
    if not isinstance(on, bool):
        raise invalid("Bitte „paused“ mit true oder false senden.", "paused")
    if on != hub.tibber.paused:
        hub.tibber.set_paused(on)
        hub.eventlog.add("info", "Tibber: Abfrage pausiert" if on else "Tibber: Abfrage läuft wieder", "MakerSlice")
    return web.json_response(energy_json(hub, owner=True))                          # PUT: owner only (users.py)


async def delete_tibber(request):
    from aiohttp import web
    from .hub import HUB
    hub = request.app[HUB]
    hub.tibber.clear()
    hub.eventlog.add("info", "Tibber: Schlüssel entfernt", "MakerSlice")
    for rt in hub.runtimes.values():
        rt.emit()                                    # the price line is an estimate again
    return web.Response(status=204)


def setup(app) -> None:
    r = app.router
    r.add_put("/api/energy/tibber", put_tibber)
    r.add_delete("/api/energy/tibber", delete_tibber)
    r.add_put("/api/energy/tibber/pause", put_tibber_pause)
