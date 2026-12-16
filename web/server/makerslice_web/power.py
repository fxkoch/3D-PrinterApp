"""Day-ahead spot prices for Germany (bidding zone DE-LU) from the Energy-Charts API of Fraunhofer ISE (API.md 23.1).

The user's Tibber tariff follows this price slot by slot (16.12.2026: „… auf meinen Stromtarif optimiert drucken“), so
the hub puts heating work it may plan itself – drying a new spool in the ACE – into the cheapest hours.

- Source: GET https://api.energy-charts.info/price?bzn=DE-LU&start=<day>&end=<day> – no key, the request carries only
  the zone and the days (through outbound.py, like every call into the internet). Answer: unix_seconds[] and price[] in
  EUR/MWh, 15-min slots since 1.10.2025 (hourly values are spread over their four quarters), nulls possible.
- Fetched about every 3 h, after a failure every 30 min, and from 13:20 local time every 15 min until the next day is
  there (EPEX publishes it around 13:00).
- Kept from 50 h ago to 36 h ahead (a finished print of up to two days is priced slot by slot afterwards, API.md 25):
  in memory (under a thousand numbers) and in power_prices.json in the state dir.
- With every price fetch also the CO₂ intensity of the German grid (API.md 25.3): GET
  https://api.energy-charts.info/co2eq?country=de&start=<day>&end=<day> – unix_seconds[], co2eq[] (actual) and
  co2eq_forecast[] in g CO₂e/kWh, 15-min slots. Per slot the actual value, else the forecast; a slot without either
  counts CO2_FALLBACK. Same window, file and outbound host as the prices; its own once-per-outage log line.
- A network or parse error is logged once (until the next success); the old values stay. Nothing here raises into the
  printers' poll loops.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

log = logging.getLogger("makerslice.power")

API = "https://api.energy-charts.info/price"
ZONE = "DE-LU"
CO2_API = "https://api.energy-charts.info/co2eq"
CO2_COUNTRY = "de"
# g CO₂e per kWh for a slot without a value from Energy-Charts: a rough average of the German grid mix (UBA: 380 g in
# 2023, 363 g in 2024) – an estimate, the report says so („Richtwert“).
CO2_FALLBACK = 380.0
SLOT = 900                      # 15 min
FETCH_BEFORE = 3600             # asked from the day of now − 1 h …
KEEP_BEFORE = 50 * 3600         # … kept from now − 50 h (≥ 48 h: a finished print is priced afterwards) …
KEEP_AFTER = 36 * 3600          # … to now + 36 h
REFRESH = 3 * 3600              # about every 3 h
RETRY = 30 * 60                 # after a failed fetch
PUBLISHED = 13 * 60 + 20        # minutes after midnight: the next day should be there (published ~13:00, asked 13:15+)
NEXT_DAY_RETRY = 15 * 60        # from then on until it is
TICK = 60.0                     # the fetch loop checks this often whether a fetch is due
BLOCK_MINUTES = 240             # "am günstigsten" on the printer page: the cheapest 4 h block of the next 24 h
LIMIT = 512 * 1024              # answer size (two days ≈ 10 KB)

Fetch = Callable[[str], Awaitable[dict]]


def hhmm(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.hour:02d}:{d.minute:02d}"


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _slots(stamps: list, values: list, now: float, divisor: float) -> dict[int, float]:
    """unix_seconds[] and values[] → {slot start (epoch, multiple of 15 min): value / divisor} from now − 50 h to
    now + 36 h. 15-min answers (since 1.10.2025) or hourly ones (older data): an hour fills its four quarters."""
    good = [t for t in stamps if _finite(t)]
    steps = [b - a for a, b in zip(good, good[1:]) if b > a]
    span = min(steps) if steps else SLOT
    span = SLOT * max(1, min(4, round(span / SLOT)))
    lo, hi = now - KEEP_BEFORE - SLOT, now + KEEP_AFTER
    out: dict[int, float] = {}
    for t, v in zip(stamps, values):
        if not _finite(t) or not _finite(v):
            continue
        base = int(t) // SLOT * SLOT
        for k in range(span // SLOT):
            s = base + k * SLOT
            if lo < s <= hi:
                out[s] = round(v / divisor, 3)
    return out


def parse(data, now: float) -> dict[int, float]:
    """The price answer → {slot start: ct/kWh} from now − 50 h to now + 36 h."""
    if not isinstance(data, dict) or not isinstance(data.get("unix_seconds"), list) or not isinstance(data.get("price"), list):
        raise ValueError("unerwartete Antwort")
    out = _slots(data["unix_seconds"], data["price"], now, 10.0)         # EUR/MWh → ct/kWh
    if not out:
        raise ValueError("keine Preise für die nächsten Stunden")
    return out


def parse_co2(data, now: float) -> dict[int, float]:
    """The co2eq answer → {slot start: g CO₂e/kWh}: the actual value of a slot, else its forecast (API.md 25.3)."""
    if not isinstance(data, dict) or not isinstance(data.get("unix_seconds"), list):
        raise ValueError("unerwartete Antwort")
    stamps = data["unix_seconds"]
    actual = data.get("co2eq") if isinstance(data.get("co2eq"), list) else []
    forecast = data.get("co2eq_forecast") if isinstance(data.get("co2eq_forecast"), list) else []
    if not actual and not forecast:
        raise ValueError("keine CO₂-Werte in der Antwort")
    values = []
    for i in range(len(stamps)):
        a = actual[i] if i < len(actual) else None
        f = forecast[i] if i < len(forecast) else None
        v = a if _finite(a) and a >= 0 else f if _finite(f) and f >= 0 else None
        values.append(v)
    out = _slots(stamps, values, now, 1.0)
    if not out:
        raise ValueError("keine CO₂-Werte für diese Tage")
    return out


def outbound_fetch(outbound) -> Fetch:
    """GET through outbound.py (fixed host list, public addresses only, no cookies, generic User-Agent)."""
    async def fetch(url: str) -> dict:
        r = await outbound.request("GET", url, kind="api", timeout=30.0, limit=LIMIT)
        if r.status != 200:
            raise ValueError(f"HTTP {r.status}")
        data = r.json()
        if not isinstance(data, dict):
            raise ValueError("keine JSON-Antwort")
        return data
    return fetch


class PowerPrices:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock                       # epoch seconds; the hub passes its own (tests: a fake clock)
        self.prices: dict[int, float] = {}       # slot start → ct/kWh
        self.co2: dict[int, float] = {}          # slot start → g CO₂e/kWh of the German grid (API.md 25.3)
        self.fetched_at = 0.0                    # last successful fetch
        self.tried_at = 0.0                      # last try
        self.failing = False
        self.co2_failing = False
        self.version = 0                         # changes with the prices (cache of summary())
        self._cache: tuple | None = None
        self._task: asyncio.Task | None = None
        try:
            raw = json.loads(path.read_text())
            self.prices = self._load_slots(raw.get("prices", []))
            self.co2 = self._load_slots(raw.get("co2") or [])
            fetched = raw.get("fetchedAt")
            self.fetched_at = self.tried_at = float(fetched) if isinstance(fetched, (int, float)) else 0.0
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        self._prune(self.clock())

    @staticmethod
    def _load_slots(rows) -> dict[int, float]:
        return {int(t): float(p) for t, p in rows
                if isinstance(t, int) and isinstance(p, (int, float)) and not isinstance(p, bool)
                and math.isfinite(p) and t % SLOT == 0}

    # --- data ------------------------------------------------------------------------------------------------------
    def _prune(self, now: float) -> None:
        lo, hi = now - KEEP_BEFORE - SLOT, now + KEEP_AFTER
        for table in (self.prices, self.co2):
            for t in [t for t in table if not lo < t <= hi]:
                del table[t]

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".power_prices.json.tmp")
            tmp.write_text(json.dumps({"fetchedAt": self.fetched_at, "prices": sorted(self.prices.items()),
                                       "co2": sorted(self.co2.items())}))
            tmp.replace(self.path)

    def co2_of(self, slot: int) -> tuple[float, bool]:
        """(g CO₂e/kWh, measured) of the German grid in this 15-min slot: Energy-Charts' value (actual, else its
        forecast), else (CO2_FALLBACK, False)."""
        v = self.co2.get(int(slot) // SLOT * SLOT)
        return (v, True) if v is not None else (CO2_FALLBACK, False)

    def price_now(self) -> float | None:
        """Spot price of the current 15-min slot in ct/kWh, None without data."""
        return self.prices.get(int(self.clock()) // SLOT * SLOT)

    def cheapest_window(self, minutes: int, earliest: float, latest: float,
                        price_of: Callable[[int], float | None] | None = None) -> tuple[int, float] | None:
        """Cheapest start for `minutes` of work that starts at or after `earliest` and ends by `latest`:
        (start epoch, average ct/kWh) – starts in 15-min steps, only over slots that all have a price; None without
        such a window. price_of(slot): the price to plan with (hub.effective_price: spot minus expected solar),
        default the spot price."""
        if minutes <= 0 or not self.prices:
            return None
        price = price_of or self.prices.get
        dur = int(minutes * 60)
        n = -(-dur // SLOT)                                      # slots touched
        last = (dur - (n - 1) * SLOT) / SLOT                     # share of the last one
        s = -(-int(earliest) // SLOT) * SLOT
        stop = min(latest - dur, max(self.prices))
        best: tuple[int, float] | None = None
        while s <= stop:
            vals = [price(s + i * SLOT) for i in range(n)]
            if None not in vals:
                avg = (sum(vals[:-1]) + vals[-1] * last) / (n - 1 + last)
                if best is None or avg < best[1] - 1e-9:
                    best = (s, avg)
            s += SLOT
        return (best[0], round(best[1], 2)) if best else None

    def summary(self) -> dict | None:
        """PrinterState.power: {"now": ct | null, "cheapest": {"from", "to", "start", "avg"} | null}, null without
        prices – the cheapest 4 h block of the next 24 h."""
        now = self.clock()
        key = (int(now) // SLOT, self.version)
        if self._cache is not None and self._cache[0] == key:
            return self._cache[1]
        cur = self.price_now()
        w = self.cheapest_window(BLOCK_MINUTES, now, now + 24 * 3600)
        cheapest = ({"from": hhmm(w[0]), "to": hhmm(w[0] + BLOCK_MINUTES * 60), "start": w[0], "avg": w[1]}
                    if w else None)
        out = None if cur is None and cheapest is None else {"now": cur, "cheapest": cheapest}
        self._cache = (key, out)
        return out

    # --- fetching --------------------------------------------------------------------------------------------------
    @staticmethod
    def _days(now: float) -> tuple[str, str]:
        a = datetime.fromtimestamp(now - FETCH_BEFORE).date()
        b = datetime.fromtimestamp(now + KEEP_AFTER).date()
        return a.isoformat(), b.isoformat()

    def url(self, now: float) -> str:
        a, b = self._days(now)
        return f"{API}?{urlencode({'bzn': ZONE, 'start': a, 'end': b})}"

    def co2_url(self, now: float) -> str:
        """Only the country and the days – no user data (like the prices)."""
        a, b = self._days(now)
        return f"{CO2_API}?{urlencode({'country': CO2_COUNTRY, 'start': a, 'end': b})}"

    def has_next_day(self, now: float) -> bool:
        tomorrow = datetime.combine(datetime.fromtimestamp(now).date() + timedelta(days=1), datetime.min.time())
        return bool(self.prices) and max(self.prices) >= tomorrow.timestamp() + 22 * 3600

    def due(self) -> bool:
        now = self.clock()
        since = now - self.tried_at
        if since >= (RETRY if self.failing else REFRESH):
            return True
        local = datetime.fromtimestamp(now)
        return (local.hour * 60 + local.minute >= PUBLISHED and since >= NEXT_DAY_RETRY
                and not self.has_next_day(now))

    async def refresh(self, fetch: Fetch) -> bool:
        """The prices, then the CO₂ intensity (its own try: one failing never stops the other). True when the prices
        came."""
        now = self.clock()
        self.tried_at = now
        ok = await self._refresh_prices(fetch, now)
        await self._refresh_co2(fetch, now)
        return ok

    async def _refresh_prices(self, fetch: Fetch, now: float) -> bool:
        try:
            new = parse(await fetch(self.url(now)), now)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 – any network/parse error: keep the old prices
            if not self.failing:
                log.warning("Strompreise nicht abrufbar: %s", e)
            self.failing = True
            return False
        if self.failing:
            log.info("Strompreise wieder abrufbar")
        self.failing = False
        self.prices.update(new)
        self._prune(now)
        self.fetched_at = now
        self.version += 1
        self._save()
        return True

    async def _refresh_co2(self, fetch: Fetch, now: float) -> bool:
        try:
            new = parse_co2(await fetch(self.co2_url(now)), now)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 – keep the old values; a missing slot counts CO2_FALLBACK
            if not self.co2_failing:
                log.warning("CO₂-Werte des Stromnetzes nicht abrufbar: %s", e)
            self.co2_failing = True
            return False
        if self.co2_failing:
            log.info("CO₂-Werte des Stromnetzes wieder abrufbar")
        self.co2_failing = False
        self.co2.update(new)
        self._prune(now)
        self._save()
        return True

    async def run(self, fetch: Fetch) -> None:
        while True:
            try:
                if self.due():
                    await self.refresh(fetch)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – the loop never ends on a bug
                log.exception("Strompreise")
            await asyncio.sleep(TICK)

    def start(self, fetch: Fetch) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(fetch))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
