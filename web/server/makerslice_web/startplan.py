"""Stromgünstig starten (API.md 24.1): the start time of a print that costs the least electricity and still finishes by
the time the user chose in the start dialog („Stromgünstig – fertig bis ca. 7:30“).

Wish of 16.12.2026: „Baue eine Option ein mit stromkostenoptimiert drucken bei dem ich dann den groben Endzeit anpassen
kann und wenn Spielraum ist stromoptimiert drucke.“

Pure functions on epoch seconds (local time of the hub for the night window); the hub supplies the slicer estimate,
the learned pace and start-up, the printer's watts and the effective price per 15-min slot (spot price minus expected
solar, hub.effective_price).

- Duration: start-up (heating, bed mesh – learned, else 10 min) at full speed, then slicer estimate × learned pace.
  Time inside the quiet night window (22.2) runs QUIET_FACTOR slower – with a quiet mode „Ganz leise“ chosen by hand
  all of it does.
- Candidates: 15-min grid from now on whose start-up [s, s + start_up) does not touch the night window (start sequence
  and bed probing are loud), and finish + 20 min buffer before finishBy. Every slot of a candidate needs a price. No
  allowed candidate at all because of the night: reason "night".
- Cost: Σ over the slots it touches of watts × share of the slot × effective price.
- Only a saving of at least MIN_SAVING_CT against starting now makes a plan; else (or without prices, without an
  estimate, or when finishBy cannot be met) the print starts now, as without the option.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime, timedelta

# Quiet night: since 16.12.2026 quiet is a tempo limit of 120 mm/s (hub.QUIET_STRATEGY "limit", API.md 22.0). First
# layer, outer walls, top surfaces and ironing are slower than that anyway; only infill and travel are capped.
# Measured: the night of 16./17.12. took 8 h 21 min for a slicer estimate of 7 h 48 min including about 9 min of
# start-up – the printing itself ran about 1.05× the estimate (by day 0.99×). Before: 1.35 with speedlock (an
# estimate that made planned prints end hours early) and 1.62–1.77 with plain half speed.
QUIET_FACTOR = 1.05
BUFFER = 20 * 60                 # the finish must be this far before finishBy
STEP = 900                       # starts in 15-min steps (the price grid)
MIN_SAVING_CT = 5.0              # less saving than this: start now
LATE_AFTER_RESTART = 15 * 60     # a plan found after a restart more than this late: dropped
DEFAULT_FINISH = (7, 30)         # the dialog's default: the next 7:30 …
DEFAULT_SLACK = 3600             # … or, when that does not leave room, now + duration + 1 h
MAX_AHEAD = 48 * 3600            # finishBy at most this far ahead
DEFAULT_START_UP = 600.0         # start-up without a learned value

PriceOf = Callable[[int], "float | None"]


def _minutes(v) -> int | None:
    if not isinstance(v, str) or len(v) != 5 or v[2] != ":" or not (v[:2] + v[3:]).isdigit():
        return None
    h, m = int(v[:2]), int(v[3:])
    return h * 60 + m if h < 24 and m < 60 else None


def night_intervals(cfg: dict | None, t0: float, t1: float) -> list[tuple[float, float]]:
    """The night window {"from": "23:00", "to": "06:30"} as epoch intervals [a, b) touching t0…t1 (local time)."""
    if not cfg:
        return []
    a, b = _minutes(cfg.get("from")), _minutes(cfg.get("to"))
    if a is None or b is None or a == b:
        return []
    out = []
    day = datetime.fromtimestamp(t0).date() - timedelta(days=1)
    last = datetime.fromtimestamp(t1).date() + timedelta(days=1)
    while day <= last:
        start = datetime(day.year, day.month, day.day, a // 60, a % 60)
        end_day = day + timedelta(days=1) if b <= a else day
        end = datetime(end_day.year, end_day.month, end_day.day, b // 60, b % 60)
        s, e = start.timestamp(), end.timestamp()
        if e > t0 - 86400 and s < t1 + 86400:
            out.append((s, e))
        day += timedelta(days=1)
    return out


def inside(t: float, nights: list[tuple[float, float]]) -> bool:
    return any(a <= t < b for a, b in nights)


def night_blocked(start: float, start_up: float, nights: list[tuple[float, float]]) -> bool:
    """A start at `start` whose loud start-up [start, start + start_up) touches a night interval (or that begins inside
    one) – not allowed."""
    end = start + max(0.0, start_up)
    return any(a <= start < b or start < a < end for a, b in nights)


def finish_time(start: float, work: float, start_up: float, nights: list[tuple[float, float]],
                factor: float = QUIET_FACTOR, slow_all: bool = False) -> float:
    """Wall-clock end of a print started at `start`: start_up at full speed, then `work` seconds of printing at the
    normal pace, `factor` slower inside the night intervals (everywhere with slow_all)."""
    t = start + start_up
    if slow_all:
        return t + work * factor
    left = work
    for a, b in nights:
        if b <= t:
            continue
        if a > t:
            if left <= a - t:
                return t + left
            left -= a - t
            t = a
        night_work = (b - t) / factor
        if left <= night_work:
            return t + left * factor
        left -= night_work
        t = b
    return t + left


def energy_cost(start: float, end: float, watts: float, price_of: PriceOf) -> float | None:
    """ct for running `watts` from start to end at the price of each 15-min slot; None when a slot has no price."""
    total = 0.0
    s = int(start) // STEP * STEP
    while s < end:
        share = min(end, s + STEP) - max(start, s)
        if share > 0:
            price = price_of(s)
            if price is None:
                return None
            total += watts / 1000.0 * share / 3600.0 * price
        s += STEP
    return total


def next_clock(now: float, minute_of_day: int) -> float:
    """The next time (after now) the clock shows minute_of_day."""
    d = datetime.fromtimestamp(now)
    t = datetime(d.year, d.month, d.day, minute_of_day // 60, minute_of_day % 60)
    if t.timestamp() <= now:
        t += timedelta(days=1)
        t = datetime(t.year, t.month, t.day, minute_of_day // 60, minute_of_day % 60)
    return t.timestamp()


def parse_finish_by(value, now: float) -> float | None:
    """"07:30" → the next 7:30 after now; an epoch number as it is. None for anything else or beyond 48 h."""
    if isinstance(value, str):
        m = _minutes(value.strip().rjust(5, "0"))
        t = next_clock(now, m) if m is not None else None
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and -1e12 < value < 1e12:
        t = float(value)
    else:
        return None
    return t if t is not None and now < t <= now + MAX_AHEAD else None


def default_finish_by(now: float, end_now: float) -> float:
    """The next 7:30 when the print fits before it (with the buffer), else now + duration + 1 h (5-min steps)."""
    morning = next_clock(now, DEFAULT_FINISH[0] * 60 + DEFAULT_FINISH[1])
    if end_now + BUFFER <= morning:
        return morning
    t = end_now + DEFAULT_SLACK
    return math.ceil(t / 300) * 300


def latest_start(now: float, finish_by: float, end_of: Callable[[float], float]) -> float | None:
    """Latest start (whole seconds) whose finish + buffer is before finish_by; None when not even now works."""
    if end_of(now) + BUFFER > finish_by:
        return None
    lo, hi = math.ceil(now), int(finish_by)
    if end_of(lo) + BUFFER > finish_by:
        return now
    while lo < hi:                               # the end never comes earlier for a later start
        mid = (lo + hi + 1) // 2
        if end_of(mid) + BUFFER <= finish_by:
            lo = mid
        else:
            hi = mid - 1
    return float(lo)


def optimise(now: float, finish_by: float, work: float, start_up: float, watts: float, price_of: PriceOf,
             night: dict | None = None, slow_all: bool = False) -> dict:
    """{"mode": "plan" | "now", "at", "end", "endNow", "latest", "finishBy", "costCt", "costNowCt", "savingCt",
    "reason"} – at/end of the plan (mode "now": at None, end = endNow)."""
    nights = night_intervals(night, now, max(finish_by, now + start_up + work * QUIET_FACTOR) + 86400)

    def end_of(start: float) -> float:
        return finish_time(start, work, start_up, nights, QUIET_FACTOR, slow_all)
    end_now = end_of(now)
    out = {"mode": "now", "at": None, "end": end_now, "endNow": end_now, "latest": None, "finishBy": finish_by,
           "costCt": None, "costNowCt": None, "savingCt": 0.0, "reason": None}
    latest = latest_start(now, finish_by, end_of)
    if latest is None:
        out["reason"] = "late"
        return out
    out["latest"] = latest
    cost_now = energy_cost(now, end_now, watts, price_of)
    out["costNowCt"] = None if cost_now is None else round(cost_now, 2)
    if cost_now is None:
        out["reason"] = "prices"
        return out
    best: tuple[float, int, float] | None = None
    allowed = blocked = 0
    s = math.ceil(now / STEP) * STEP
    while s <= latest:
        if night_blocked(s, start_up, nights):
            blocked += 1                         # the start-up would reach into (or begin in) the quiet night
        else:
            allowed += 1
            end = end_of(s)
            c = energy_cost(s, end, watts, price_of)
            if c is not None and (best is None or c < best[0] - 1e-9):
                best = (c, s, end)
        s += STEP
    if best is None and blocked and not allowed:
        out["reason"] = "night"                  # every later start falls into the night: none to choose from
        return out
    if best is None or cost_now - best[0] < MIN_SAVING_CT:
        out["reason"] = "cheapest" if best is None or best[0] >= cost_now - 1e-9 else "small"
        return out
    out.update(mode="plan", at=best[1], end=best[2], costCt=round(best[0], 2),
               savingCt=round(cost_now - best[0], 2))
    return out


def saving_text(ct: float) -> str:
    return f"{round(ct)} ct" if ct < 99.5 else f"{ct / 100:.2f} €".replace(".", ",")
