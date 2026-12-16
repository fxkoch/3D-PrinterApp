"""Day-ahead spot prices for Germany (bidding zone DE-LU) from the Energy-Charts API of Fraunhofer ISE (API.md 23.1).

The user's Tibber tariff follows this price slot by slot (16.12.2026: „… auf meinen Stromtarif optimiert drucken“), so
the hub puts heating work it may plan itself – drying a new spool in the ACE – into the cheapest hours.

- Source: GET https://api.energy-charts.info/price?bzn=DE-LU&start=<day>&end=<day> – no key, the request carries only
  the zone and the days (through outbound.py, like every call into the internet). Answer: unix_seconds[] and price[] in
  EUR/MWh, 15-min slots since 1.10.2025 (hourly values are spread over their four quarters), nulls possible.
- Fetched about every 3 h, after a failure every 30 min, and from 13:20 local time every 15 min until the next day is
  there (EPEX publishes it around 13:00).
- Kept from 1 h ago to 36 h ahead: in memory (a few hundred numbers) and in power_prices.json in the state dir.
- A network or parse error is logged once (until the next success); the old prices stay. Nothing here raises into the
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
SLOT = 900                      # 15 min
KEEP_BEFORE = 3600              # kept from now − 1 h …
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


def parse(data, now: float) -> dict[int, float]:
    """The API answer → {slot start (epoch, multiple of 15 min): ct/kWh} from now − 1 h to now + 36 h."""
    if not isinstance(data, dict) or not isinstance(data.get("unix_seconds"), list) or not isinstance(data.get("price"), list):
        raise ValueError("unerwartete Antwort")
    stamps = [t for t in data["unix_seconds"] if isinstance(t, (int, float)) and not isinstance(t, bool)]
    # resolution of the answer: 15 min (since 1.10.2025) or 1 h (older data) – an hour fills its four quarters
    steps = [b - a for a, b in zip(stamps, stamps[1:]) if b > a]
    span = min(steps) if steps else SLOT
    span = SLOT * max(1, min(4, round(span / SLOT)))
    lo, hi = now - KEEP_BEFORE - SLOT, now + KEEP_AFTER
    out: dict[int, float] = {}
    for t, p in zip(data["unix_seconds"], data["price"]):
        if (not isinstance(t, (int, float)) or isinstance(t, bool) or not isinstance(p, (int, float))
                or isinstance(p, bool) or not math.isfinite(p)):
            continue
        base = int(t) // SLOT * SLOT
        for k in range(span // SLOT):
            s = base + k * SLOT
            if lo < s <= hi:
                out[s] = round(p / 10.0, 3)              # EUR/MWh → ct/kWh
    if not out:
        raise ValueError("keine Preise für die nächsten Stunden")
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
        self.fetched_at = 0.0                    # last successful fetch
        self.tried_at = 0.0                      # last try
        self.failing = False
        self.version = 0                         # changes with the prices (cache of summary())
        self._cache: tuple | None = None
        self._task: asyncio.Task | None = None
        try:
            raw = json.loads(path.read_text())
            self.prices = {int(t): float(p) for t, p in raw.get("prices", [])
                           if isinstance(t, int) and isinstance(p, (int, float)) and not isinstance(p, bool)
                           and math.isfinite(p) and t % SLOT == 0}
            fetched = raw.get("fetchedAt")
            self.fetched_at = self.tried_at = float(fetched) if isinstance(fetched, (int, float)) else 0.0
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        self._prune(self.clock())

    # --- data ------------------------------------------------------------------------------------------------------
    def _prune(self, now: float) -> None:
        lo, hi = now - KEEP_BEFORE - SLOT, now + KEEP_AFTER
        for t in [t for t in self.prices if not lo < t <= hi]:
            del self.prices[t]

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".power_prices.json.tmp")
            tmp.write_text(json.dumps({"fetchedAt": self.fetched_at, "prices": sorted(self.prices.items())}))
            tmp.replace(self.path)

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
    def url(self, now: float) -> str:
        a = datetime.fromtimestamp(now - KEEP_BEFORE).date()
        b = datetime.fromtimestamp(now + KEEP_AFTER).date()
        return f"{API}?{urlencode({'bzn': ZONE, 'start': a.isoformat(), 'end': b.isoformat()})}"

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
        now = self.clock()
        self.tried_at = now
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
