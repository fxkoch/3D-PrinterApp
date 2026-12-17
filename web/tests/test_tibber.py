"""Tibber (API.md 26): quarter-hourly and hourly answers, the chain Tibber → formula → fixed price (price line, start
preview, print report, cost book), the token that stays in the vault, the poll schedule with its backoff and the price
file without the token. A fake fetch, a fake clock and a made-up token: no network, no real printer, no Tibber."""
from __future__ import annotations

import asyncio
import json
import shutil
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import support

from aiohttp.test_utils import TestClient, TestServer

from makerslice_web import printreport, tibber
from makerslice_web.outbound import API_HOSTS, Outbound, Reply
from makerslice_web.vault import Vault
from test_power_plans import PID, T0, Rig, at
from test_power_round2 import FILE, StartRig

# Obviously made up (never a real token)
FAKE_TOKEN = "TEST-TIBBER-TOKEN-0001-NOT-REAL"
UNAUTHENTICATED = {"data": None, "errors": [{"message": "Not authenticated", "extensions": {"code": "UNAUTHENTICATED"}}]}
NO_RESOLUTION = {"errors": [{"message": 'Unknown argument "resolution" on field "Subscription.priceInfo".',
                             "extensions": {"code": "GRAPHQL_VALIDATION_FAILED"}}]}


def iso(ts: float) -> str:
    """startsAt as Tibber writes it: local time with its offset, „2026-12-16T14:00:00.000+01:00“."""
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def rows(start: float, end: float, total_of, step: int = 900) -> list[dict]:
    """priceInfo rows from start to end: total_of(t) in euro per kWh."""
    return [{"total": total_of(t), "energy": round(total_of(t) * 0.4, 4), "tax": round(total_of(t) * 0.6, 4),
             "startsAt": iso(t)} for t in range(int(start), int(end), step)]


def answer(today: list, tomorrow: list | None = None, before: tuple = ()) -> dict:
    home = {"currentSubscription": {"priceInfo": {"today": today, "tomorrow": tomorrow or []}}}
    return {"data": {"viewer": {"homes": [*before, home]}}}


def day_night(t: float) -> float:
    """What the owner told on 16.12.2026: 30.2 ct now, 28.4 ct from 23:00 to 8:00, 33 ct after it (euro per kWh)."""
    return 0.302 if t < at(16, 23) else 0.284 if t < at(17, 8) else 0.33


def two_days(total_of=day_night, step: int = 900) -> dict:
    return answer(rows(at(16, 0), at(17, 0), total_of, step), rows(at(17, 0), at(18, 0), total_of, step))


def fetch_of(*answers, calls: list | None = None):
    """A fake fetch: the answers in turn (the last one again and again), an exception is raised."""
    left = list(answers)

    async def fetch(url, headers, body):
        if calls is not None:
            calls.append((url, headers, body))
        a = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(a, BaseException):
            raise a
        return a
    return fetch


def client(d: str, now: float = T0, token: str | None = FAKE_TOKEN) -> tuple[tibber.Tibber, list]:
    clock = [now]
    t = tibber.Tibber(Path(d), Vault(Path(d)), clock=lambda: clock[0])
    if token:
        t.store(token)
    return t, clock


# --- the answer --------------------------------------------------------------------------------------------------------

class ParseTests(unittest.TestCase):
    def test_quarter_hourly_totals_become_ct_per_slot(self):
        p = tibber.parse(two_days(), T0)
        self.assertEqual(len(p), 192, "today and tomorrow, 96 quarters each")
        self.assertEqual((p[int(T0)], p[int(at(16, 22, 45))], p[int(at(16, 23))]), (30.2, 30.2, 28.4))
        self.assertEqual((min(p), max(p)), (int(at(16, 0)), int(at(17, 23, 45))))
        self.assertEqual(p[int(at(17, 8))], 33.0)

    def test_hourly_answers_fill_their_four_quarters(self):
        p = tibber.parse(two_days(step=3600), T0, hourly=True)
        self.assertEqual(len(p), 192)
        self.assertEqual([p[int(at(16, 22, m))] for m in (0, 15, 30, 45)], [30.2] * 4)
        self.assertEqual(p[int(at(16, 23, 45))], 28.4)
        # the rows' spacing decides, not what was asked for: an API that ignores the argument
        self.assertEqual(tibber.parse(two_days(step=3600), T0), p)
        one = answer(rows(at(16, 14), at(16, 15), day_night, 3600))
        self.assertEqual(sorted(tibber.parse(one, T0, hourly=True)), [int(at(16, 14, m)) for m in (0, 15, 30, 45)])
        self.assertEqual(sorted(tibber.parse(one, T0)), [int(at(16, 14))], "a single row: what was asked for")

    def test_the_first_home_with_a_subscription_that_has_prices(self):
        others = ({"currentSubscription": None},                                   # a home without a contract
                  {"currentSubscription": {"priceInfo": {"today": [], "tomorrow": []}}},
                  None)
        cheap = {"currentSubscription": {"priceInfo": {"today": rows(at(16, 0), at(17, 0), lambda t: 0.1)}}}
        p = tibber.parse(answer(rows(at(16, 0), at(17, 0), day_night), before=others), T0)
        self.assertEqual(p[int(T0)], 30.2)
        self.assertEqual(tibber.parse(answer(rows(at(16, 0), at(17, 0), day_night), before=(cheap,)), T0)[int(T0)], 10.0,
                         "the first one counts")
        with self.assertRaisesRegex(ValueError, "kein Zuhause mit Preisen"):
            tibber.parse({"data": {"viewer": {"homes": list(others)}}}, T0)

    def test_errors_odd_rows_and_the_window(self):
        with self.assertRaisesRegex(ValueError, "lehnt den Schlüssel ab"):
            tibber.parse(UNAUTHENTICATED, T0)
        with self.assertRaisesRegex(ValueError, "Tibber meldet: Unknown argument"):
            tibber.parse(NO_RESOLUTION, T0)
        for junk in (None, [], {"data": {"viewer": None}}, {"data": {"viewer": {"homes": "x"}}}):
            with self.assertRaisesRegex(ValueError, "unerwartete Antwort"):
                tibber.parse(junk, T0)
        utc = datetime.fromtimestamp(at(16, 15), timezone.utc).isoformat().replace("+00:00", "Z")
        odd = [{"total": 0.31, "startsAt": utc}, {"total": None, "startsAt": iso(at(16, 16))},
               {"total": 0.3, "startsAt": "gestern"}, {"total": True, "startsAt": iso(at(16, 17))},
               {"total": 99.0, "startsAt": iso(at(16, 18))}, "x", {"total": 0.3}]
        self.assertEqual(tibber.parse(answer(odd), T0), {int(at(16, 15)): 31.0}, "only the row that is a price")
        # kept from now − 50 h to the end of tomorrow
        late = tibber.parse(two_days(), T0 + 3 * 86400)
        self.assertEqual(min(late), int(T0 + 3 * 86400 - 50 * 3600))
        with self.assertRaises(ValueError):
            tibber.parse(two_days(), T0 + 5 * 86400)
        self.assertEqual(max(tibber.parse(two_days(), T0 - 86400)), int(at(16, 23, 45)), "nothing beyond tomorrow")


# --- asking ------------------------------------------------------------------------------------------------------------

class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_small_query_with_the_token_in_the_header(self):
        with tempfile.TemporaryDirectory() as d:
            t, _ = client(d)
            calls: list = []
            self.assertTrue(await t.refresh(fetch_of(two_days(), calls=calls)))
            (url, headers, body), = calls
            self.assertEqual((url, headers), (tibber.API, {"Authorization": f"Bearer {FAKE_TOKEN}"}))
            self.assertEqual(url, "https://api.tibber.com/v1-beta/gql")
            self.assertIn("priceInfo(resolution: QUARTER_HOURLY) { today { total energy tax startsAt } tomorrow {",
                          body["query"])
            self.assertEqual(list(body), ["query"])
            self.assertEqual(t.public(), {"configured": True, "token": "hinterlegt", "now": 30.2,
                                          "until": int(at(17, 23, 45)), "fetchedAt": T0, "error": None, "paused": False})
            self.assertEqual((t.price_now(), t.has_tomorrow(T0)), (30.2, True))
            self.assertAlmostEqual(t.average(at(16, 22), 2 * 3600), 29.3)
            self.assertIsNone(t.average(at(17, 23), 2 * 3600), "a slot without a price: no average")
            self.assertIsNone(t.series(at(16, 23), at(16, 23)))

    async def test_a_rejected_resolution_is_asked_once_more_hourly(self):
        with tempfile.TemporaryDirectory() as d:
            t, _ = client(d)
            calls: list = []
            self.assertTrue(await t.refresh(fetch_of(NO_RESOLUTION, two_days(step=3600), calls=calls)))
            self.assertEqual(len(calls), 2)
            self.assertIn("resolution", calls[0][2]["query"])
            self.assertNotIn("resolution", calls[1][2]["query"])
            self.assertIn("priceInfo { today {", calls[1][2]["query"])
            self.assertEqual((len(t.prices), t.prices[int(at(16, 14, 45))]), (192, 30.2))
            # still rejected: one retry, not a loop
            calls.clear()
            with self.assertLogs("makerslice.tibber", "WARNING"):
                self.assertFalse(await t.refresh(fetch_of(NO_RESOLUTION, calls=calls)))
            self.assertEqual((len(calls), t.error[:14]), (2, "Tibber meldet:"))

    async def test_a_refused_token_is_not_asked_twice_and_no_token_asks_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            t, _ = client(d)
            calls: list = []
            with self.assertLogs("makerslice.tibber", "WARNING"):
                self.assertFalse(await t.refresh(fetch_of(UNAUTHENTICATED, calls=calls)))
            self.assertEqual((len(calls), t.error), (1, "Tibber lehnt den Schlüssel ab – bitte den Access Token prüfen"))
            t.clear()
            calls.clear()
            self.assertFalse(await t.refresh(fetch_of(two_days(), calls=calls)))
            self.assertEqual((calls, t.failing, t.public()["configured"]), ([], False, False))

    async def test_the_fetch_posts_quietly_through_outbound_and_hands_error_answers_on(self):
        seen = []

        class FakeOutbound:
            def __init__(self, reply):
                self.reply = reply

            async def request(self, method, url, **kw):
                seen.append((method, url, kw))
                return self.reply
        ok = Reply(200, {}, json.dumps(two_days()).encode())
        body = {"query": "{ viewer { homes { id } } }"}
        out = await tibber.outbound_fetch(FakeOutbound(ok))(tibber.API, {"Authorization": "Bearer x"}, body)
        self.assertEqual(out, two_days())
        method, url, kw = seen[0]
        self.assertEqual((method, url, kw["kind"], kw["quiet"], kw["json_body"]), ("POST", tibber.API, "api", True, body))
        bad = Reply(400, {}, json.dumps(NO_RESOLUTION).encode())
        self.assertEqual(await tibber.outbound_fetch(FakeOutbound(bad))(tibber.API, {}, body), NO_RESOLUTION)
        with self.assertRaisesRegex(ValueError, "HTTP 502"):
            await tibber.outbound_fetch(FakeOutbound(Reply(502, {}, b"<html>")))(tibber.API, {}, body)
        with self.assertRaisesRegex(ValueError, "keine JSON-Antwort"):
            await tibber.outbound_fetch(FakeOutbound(Reply(200, {}, b"[]")))(tibber.API, {}, body)
        # the only way out knows the host (a check of the list – nothing is sent)
        self.assertIn("api.tibber.com", API_HOSTS)
        self.assertTrue(Outbound().allowed(tibber.API, "api"))


# --- when it asks ------------------------------------------------------------------------------------------------------

class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_once_a_day_from_13_until_tomorrow_is_there(self):
        """17.12.2026: sparing – EcoFlow lost the Tibber Pulse the morning MakerSlice got its token („Anscheinend mag
        er es nicht wenn … mehrere Programme gleichzeitig auf den api zugreifen“)."""
        with tempfile.TemporaryDirectory() as d:
            t, clock = client(d, at(16, 10))
            self.assertTrue(t.due(), "no price yet")
            self.assertEqual(t.poll_delay(), 1800, "without a price for now: every 30 min")
            today = answer(rows(at(16, 0), at(17, 0), day_night))
            await t.refresh(fetch_of(today))
            self.assertFalse(t.has_tomorrow(clock[0]))
            for hour, minute, second, want, due in ((10, 0, 0, 10800, False), (12, 29, 0, 1860, False),
                                                    (12, 50, 0, 600, False), (12, 59, 30, 30, False),
                                                    (13, 0, 0, 1800, True), (14, 59, 0, 1800, True),
                                                    (15, 0, 0, 1800, True), (23, 50, 0, 1800, True)):
                clock[0] = at(16, hour, minute) + second
                self.assertEqual((t.poll_delay(), t.due()), (want, due), f"{hour}:{minute:02d}:{second:02d}")
            clock[0] = at(16, 13, 10)
            await t.refresh(fetch_of(two_days()))
            self.assertTrue(t.has_tomorrow(clock[0]))
            self.assertEqual((t.poll_delay(), t.due()), (at(17, 13) - at(16, 13, 10), False),
                             "tomorrow is there: nothing until 13:00 of the next day")
            clock[0] = at(17, 13, 5)
            self.assertEqual((t.poll_delay(), t.due()), (1800, True), "the next day: its tomorrow is missing")

    async def test_a_restart_with_all_prices_and_a_pause_ask_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            t, clock = client(d, at(16, 13, 10))
            await t.refresh(fetch_of(two_days()))
            calls: list = []
            again, _ = client(d, at(16, 18), token=None)             # MakerSlice restarts (a deploy)
            again.start(fetch_of(two_days(), calls=calls))
            await asyncio.sleep(0.05)
            self.assertEqual(calls, [], "tomorrow's prices are there: a restart asks nothing")
            self.assertEqual(again.price_now(), t.prices[int(at(16, 18))])
            await again.stop()
            # paused: not even a missing price is asked for; the pause survives a restart and the prices stay
            late, late_clock = client(d, at(17, 13, 5), token=None)
            self.assertTrue(late.due())
            late.set_paused(True)
            self.assertTrue(late.public()["paused"])
            late.start(fetch_of(two_days(), calls=calls))
            await asyncio.sleep(0.05)
            self.assertEqual(calls, [], "paused: not a single call")
            self.assertIsNotNone(late.price_now(), "the prices already there stay in use")
            self.assertTrue(client(d, at(17, 13, 5), token=None)[0].paused)
            late.set_paused(False)
            for _ in range(100):
                if calls:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(len(calls), 1, "resumed: the due call right away")
            await late.stop()
            late.set_paused(True)
            late.store(FAKE_TOKEN + "-2")
            self.assertFalse(late.paused, "a new token ends the pause")

    async def test_an_outage_backs_off_to_15_min_with_one_journal_line_and_keeps_the_prices(self):
        with tempfile.TemporaryDirectory() as d:
            t, _ = client(d)
            await t.refresh(fetch_of(two_days()))
            delays = []
            with self.assertLogs("makerslice.tibber", "INFO") as cm:
                for _ in range(7):
                    self.assertFalse(await t.refresh(fetch_of(OSError("keine Verbindung"))))
                    delays.append(t.poll_delay())
            self.assertEqual(delays, [60, 120, 240, 480, 900, 900, 900], "1 min, doubling, at most 15 min")
            self.assertEqual(cm.output, ["WARNING:makerslice.tibber:Tibber nicht abrufbar: keine Verbindung"])
            self.assertEqual((t.price_now(), len(t.prices), t.error), (30.2, 192, "keine Verbindung"))
            with self.assertLogs("makerslice.tibber", "INFO") as cm:
                self.assertTrue(await t.refresh(fetch_of(two_days())))
            self.assertEqual(cm.output, ["INFO:makerslice.tibber:Tibber wieder abrufbar"])
            self.assertEqual((t.poll_delay(), t.error), (tibber.day_start(t.clock(), 1) + 13 * 3600 - t.clock(), None))
            with self.assertLogs("makerslice.tibber", "WARNING"):
                await t.refresh(fetch_of(OSError("x")))
                await t.refresh(fetch_of(OSError("x")))
            self.assertEqual(t.poll_delay(), 120)
            t.store(FAKE_TOKEN + "-2")
            self.assertEqual((t.failing, t.error, len(t.prices), t._force), (False, None, 192, True),
                             "a new token: from the start, asked right away")

    async def test_the_loop_asks_only_with_a_token_and_right_after_a_new_one(self):
        with tempfile.TemporaryDirectory() as d:
            t, _ = client(d, token=None)
            calls: list = []
            t.start(fetch_of(two_days(), calls=calls))
            await asyncio.sleep(0.05)
            self.assertEqual(calls, [], "no token: nothing is asked")
            t.store(FAKE_TOKEN)
            for _ in range(100):                     # woken by the new token …
                if calls:
                    break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.05)
            self.assertEqual(len(calls), 1, "… asked once, then asleep for 30 min")
            self.assertEqual(t.price_now(), 30.2)
            await t.stop()


# --- what is kept ------------------------------------------------------------------------------------------------------

class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_price_file_holds_prices_only_and_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            t, clock = client(d)
            await t.refresh(fetch_of(two_days()))
            f = Path(d) / "tibber_prices.json"
            raw = json.loads(f.read_text())
            self.assertEqual(sorted(raw), ["fetchedAt", "prices"])
            self.assertEqual((len(raw["prices"]), raw["prices"][0]), (192, [int(at(16, 0)), 30.2]))
            secret = Path(d) / "secrets" / "tibber.json"
            self.assertEqual((json.loads(secret.read_text()), stat.S_IMODE(secret.stat().st_mode)),
                             ({"token": FAKE_TOKEN}, 0o600))
            for path in Path(d).rglob("*"):
                if path.is_file() and path != secret:
                    self.assertNotIn(FAKE_TOKEN, path.read_text(), f"{path.name} must not hold the token")
            again, _ = client(d, token=None)
            self.assertEqual((again.prices, again.fetched_at, again.public()["token"]), (t.prices, T0, "hinterlegt"))
            # two days later only what is not older than 50 h
            later, _ = client(d, T0 + 2 * 86400, token=None)
            self.assertEqual((min(later.prices), max(later.prices)), (int(T0 - 2 * 3600), int(at(17, 23, 45))))
            # the answer of the next day adds to it, the old slots stay for prints that are priced afterwards
            clock[0] = at(17, 14)
            await t.refresh(fetch_of(answer(rows(at(17, 0), at(18, 0), day_night), rows(at(18, 0), at(19, 0), day_night))))
            self.assertEqual((min(t.prices), max(t.prices)), (int(at(16, 0)), int(at(18, 23, 45))))

    async def test_without_the_token_the_prices_are_gone(self):
        with tempfile.TemporaryDirectory() as d:
            t, _ = client(d)
            await t.refresh(fetch_of(two_days()))
            (Path(d) / "secrets" / "tibber.json").unlink()                  # removed by hand
            orphan, _ = client(d, token=None)
            self.assertEqual((orphan.prices, orphan.public()["configured"]), ({}, False), "nobody's prices: not read")
            t.store(FAKE_TOKEN)
            t.clear()                                                       # „Entfernen“
            self.assertEqual((t.prices, t.price_now(), t.public()["until"]), ({}, None, None))
            self.assertFalse((Path(d) / "tibber_prices.json").exists())
            self.assertFalse((Path(d) / "secrets" / "tibber.json").exists())
            # a token that is not one (hand-edited vault) counts as none
            Vault(Path(d)).write_json("tibber.json", {"token": "mit leerzeichen und\nzeile"})
            self.assertFalse(t.configured())


# --- Tibber → formula → fixed price ------------------------------------------------------------------------------------

async def give(hub, ans: dict) -> None:
    hub.tibber.store(FAKE_TOKEN)
    assert await hub.tibber.refresh(fetch_of(ans))


class ChainTests(unittest.IsolatedAsyncioTestCase):
    async def test_price_line_tibber_first_then_the_formula_then_the_fixed_price(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            now, night, far = int(T0), int(at(16, 23)), int(at(19, 0))
            self.assertEqual(r.hub.slot_total(now), (35.0, "fixed"), "nothing known: the fixed 0.35 €")
            self.assertIsNone(r.hub.power_json())
            r.prices()                                   # spot: 25 ct until 23:00, 11.5 ct until 8:00
            formula = 25 * 1.19 + 15.3
            self.assertEqual(r.hub.slot_total(now), (formula, "spot"))
            p = r.hub.power_json()
            self.assertEqual((p["nowTotal"], p["nowSource"], p["cheapest"]["source"]), (round(formula, 2), "spot", "spot"))
            # Tibber has today only, until 23:00
            await give(r.hub, answer(rows(at(16, 0), at(16, 23), day_night)))
            self.assertEqual(r.hub.slot_total(now), (30.2, "tibber"))
            self.assertEqual(r.hub.slot_total(now + 899), (30.2, "tibber"), "any second of the slot")
            self.assertEqual(r.hub.slot_total(night), (11.5 * 1.19 + 15.3, "spot"), "a slot without: the formula")
            self.assertEqual(r.hub.slot_total(far), (35.0, "fixed"), "no spot price either: the fixed price")
            self.assertEqual((r.hub.slot_price(now), r.hub.slot_price(far)), ((30.2, True), (35.0, False)))
            p = r.rt.state_json()["power"]
            self.assertEqual((p["now"], p["nowTotal"], p["nowSource"]), (25.0, 30.2, "tibber"))
            self.assertEqual((p["cheapest"]["from"], p["cheapest"]["source"]), ("23:00", "spot"))
            self.assertAlmostEqual(p["cheapest"]["avgTotal"], 11.5 * 1.19 + 15.3, places=2)
            # tomorrow came: the block's average is Tibber's too
            await give(r.hub, two_days())
            p = r.hub.power_json()
            self.assertEqual((p["cheapest"]["avg"], p["cheapest"]["avgTotal"], p["cheapest"]["source"]),
                             (11.5, 28.4, "tibber"))
            json.dumps(p)
            # Tibber alone (Energy-Charts down since the start)
            r.hub.power.prices.clear()
            r.hub.power.version += 1
            self.assertEqual(r.hub.power_json(), {"now": None, "cheapest": None, "nowTotal": 30.2, "nowSource": "tibber"})
            # „Entfernen“: estimated again
            r.prices()
            r.hub.tibber.clear()
            p = r.hub.power_json()
            self.assertEqual((p["nowTotal"], p["nowSource"]), (round(formula, 2), "spot"))

    async def test_print_report_and_cost_book_use_the_tibber_price_of_each_slot(self):
        with tempfile.TemporaryDirectory() as d:
            r = Rig(d)
            r.prices()
            await give(r.hub, answer(rows(at(16, 0), at(16, 23), day_night)))
            # 14:00–18:00 at 150 W = 0.6 kWh, all of it at Tibber's 30.2 ct (the formula would say 45.05 ct)
            split = r.hub.energy_split(r.rt, None, 4 * 3600, at(16, 18))
            self.assertAlmostEqual(split["costCt"], 0.6 * 30.2)
            self.assertAlmostEqual(split["avgCt"], 30.2)
            self.assertEqual((split["tibber"], split["spot"]), (True, True))
            entry = r.hub.record_cost(r.rt, FILE, "complete", 4 * 3600, None, "k1", at(16, 18), split)
            self.assertEqual(entry["electricity"], 0.18, "the cost book: 18.12 ct, not 27 ct (formula) or 21 ct (fixed)")
            text = printreport.build(printer="U1", printer_id=PID, file=FILE, state="complete", start=at(16, 14),
                                     end=at(16, 18), seconds=4 * 3600, split=split, cost=entry)["text"]
            self.assertIn("Strom 0,18 € (Ø 30,2 ct/kWh, Tibber)", text)
            # 22:30–24:00: a third at Tibber's price, the rest estimated from the spot price – not called Tibber
            mixed = r.hub.energy_split(r.rt, None, 5400, at(17, 0))
            self.assertAlmostEqual(mixed["costCt"], 0.075 * 30.2 + 0.15 * (11.5 * 1.19 + 15.3))
            self.assertEqual((mixed["tibber"], mixed["spot"]), (False, True))
            entry = r.hub.record_cost(r.rt, FILE, "complete", 5400, None, "k2", at(17, 0), mixed)
            text = printreport.build(printer="U1", printer_id=PID, file=FILE, state="complete", start=at(16, 22, 30),
                                     end=at(17, 0), seconds=5400, split=mixed, cost=entry)["text"]
            self.assertIn(" ct/kWh)", text)
            self.assertNotIn("Tibber", text)
            # no price of any kind (two days later): the fixed kWh price, as before
            late = r.hub.energy_split(r.rt, None, 3600, at(19, 12))
            self.assertAlmostEqual(late["costCt"], 0.15 * 35.0)
            self.assertEqual((late["tibber"], late["spot"]), (False, False))

    async def test_start_preview_ranks_and_tells_with_tibber_when_it_covers_the_window(self):
        with tempfile.TemporaryDirectory() as d:
            r = StartRig(d)
            await r.tick()
            r.prices()                                   # by the spot price the night from 23:00 is cheapest
            prev = await r.hub.start_preview(r.rt, FILE)
            self.assertEqual((prev["at"], prev["priceSource"]), (int(at(16, 23)), "spot"))
            self.assertEqual(prev["text"], "Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 10 ct")

            # Tibber's totals (fees that change with the hour): 40 ct until 18:00, 22 ct until 23:00, then 30 ct
            def evening(t: float) -> float:
                return 0.40 if t < at(16, 18) else 0.22 if t < at(16, 23) else 0.30
            await give(r.hub, two_days(evening))
            prev = await r.hub.start_preview(r.rt, FILE)
            self.assertEqual((prev["available"], prev["mode"], prev["at"], prev["priceSource"]),
                             (True, "plan", int(at(16, 18)), "tibber"))
            # in real money, nothing added: now 4 h at 40 ct + 10 min at 22 ct, planned 4 h 10 min at 22 ct (150 W)
            self.assertAlmostEqual(prev["costNowCt"], 0.15 * (4 * 40 + 22 / 6), delta=0.01)
            self.assertAlmostEqual(prev["costCt"], 0.15 * (4 + 1 / 6) * 22, delta=0.01)
            self.assertAlmostEqual(prev["savingCt"], 0.15 * 4 * 18, delta=0.01)
            self.assertEqual(prev["text"], "Start 18:00 · fertig ca. 22:10 · spart ≈ 11 ct (Tibber)")
            json.dumps(prev)
            # the same start is planned (plan_start asks the preview again)
            await r.plan_start("07:30")
            self.assertEqual([p["at"] for p in r.start_plans()], [int(at(16, 18))])
            # Tibber alone covers it too
            r.hub.power.prices.clear()
            alone = await r.hub.start_preview(r.rt, FILE)
            self.assertEqual((alone["available"], alone["at"], alone["priceSource"]), (True, int(at(16, 18)), "tibber"))
            # one quarter before finishBy without a Tibber price: by the spot price as before
            r.prices()
            del r.hub.tibber.prices[int(at(17, 5))]
            prev = await r.hub.start_preview(r.rt, FILE)
            self.assertEqual((prev["at"], prev["priceSource"], prev["text"]),
                             (int(at(16, 23)), "spot", "Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 10 ct"))
            r.hub.power.prices.clear()
            none = await r.hub.start_preview(r.rt, FILE)
            self.assertEqual((none["available"], none["priceSource"], none["reason"]), (False, None, "noPrices"))


# --- /api/energy: the token never comes back ---------------------------------------------------------------------------

OWNER = {"Tailscale-User-Login": "felix@example", "Tailscale-User-Name": "Felix"}
MEMBER = {"Tailscale-User-Login": "lena@example", "Tailscale-User-Name": "Lena", "User-Agent": "iPhone Safari"}


class TokenRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from makerslice_web import users as users_mod
        from makerslice_web.app import create_app
        self.port = support.free_port()
        self.base = support.TMP / f"tibber-{self.port}"
        self.cfg = support.make_config(f"tibber-{self.port}", self.port, members=("lena@example",),
                                       guest_port=support.free_port(), viewer_port=support.free_port())
        self.app = create_app(self.cfg)
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()
        orig = users_mod._notify

        async def quiet(app, stufe, titel, text=""):
            pass
        users_mod._notify = quiet
        self.addCleanup(setattr, users_mod, "_notify", orig)

    async def asyncTearDown(self) -> None:
        await self.client.close()
        shutil.rmtree(self.base, ignore_errors=True)

    async def call(self, who: dict, method: str, path: str, body=None):
        h = {"Host": f"127.0.0.1:{self.port}", **who}
        if method != "GET":
            h.update({"Origin": self.cfg.public_origin, "X-MakerSlice": "1"})
        r = await self.client.request(method, path, json=body, headers=h)
        text = await r.text()
        return r.status, (json.loads(text) if text and r.content_type == "application/json" else None), text

    async def test_the_token_is_stored_like_a_secret_and_never_returned_or_logged(self):
        from makerslice_web.hub import HUB
        hub = self.app[HUB]
        self.assertIsNone(hub.tibber._task, "the power_prices switch is off in tests: Tibber is never asked")
        nothing = {"configured": False, "token": None, "now": None, "until": None, "fetchedAt": None, "error": None,
                   "paused": False}
        status, data, _ = await self.call(OWNER, "GET", "/api/energy")
        self.assertEqual((status, data["tibber"], data["ecoflow"]["configured"]), (200, nothing, False))
        for method in ("PUT", "DELETE"):
            status, _, _ = await self.call(MEMBER, method, "/api/energy/tibber", {"token": FAKE_TOKEN})
            self.assertEqual(status, 403, "owner only")
        for bad in ("zu kurz", "", None, 12345678901234567890, FAKE_TOKEN + "\r\nX-Evil: 1", "Bearer " + FAKE_TOKEN):
            status, data, _ = await self.call(OWNER, "PUT", "/api/energy/tibber", {"token": bad})
            self.assertEqual((status, data["error"]["field"]), (400, "token"), repr(bad))
        self.assertFalse(hub.tibber.configured())
        texts = []
        with self.assertLogs("makerslice", "DEBUG") as cm:
            status, data, text = await self.call(OWNER, "PUT", "/api/energy/tibber", {"token": f"  {FAKE_TOKEN} "})
            self.assertEqual((status, data["tibber"]["configured"], data["tibber"]["token"]), (200, True, "hinterlegt"))
            self.assertIn("ecoflow", data, "the whole /api/energy document, as the page keeps it")
            texts.append(text)
            f = self.cfg.state_dir / "secrets" / "tibber.json"
            self.assertEqual((json.loads(f.read_text()), stat.S_IMODE(f.stat().st_mode)), ({"token": FAKE_TOKEN}, 0o600))
            # prices come (a fake answer around the app's real clock), then an outage whose reason names the token
            day = tibber.day_start(hub.clock())
            await hub.tibber.refresh(fetch_of(answer(rows(day, day + 86400, lambda t: 0.302))))
            self.assertEqual(hub.tibber.price_now(), 30.2)
            await hub.tibber.refresh(fetch_of(ValueError(f"Bearer {FAKE_TOKEN} abgelehnt")))
            self.assertEqual(hub.tibber.error, "Bearer … abgelehnt")
            for who in (OWNER, MEMBER):
                status, data, text = await self.call(who, "GET", "/api/energy")
                self.assertEqual((status, data["tibber"]["token"], data["tibber"]["now"], data["tibber"]["error"]),
                                 (200, "hinterlegt", 30.2, "Bearer … abgelehnt"))
                texts.append(text)
            _, journal, text = await self.call(OWNER, "GET", "/api/log?limit=50")
            texts += [text, (self.cfg.state_dir / "tibber_prices.json").read_text()]
        self.assertIn("Tibber nicht abrufbar: Bearer … abgelehnt", "\n".join(cm.output))
        self.assertIn("Tibber: Schlüssel hinterlegt", [e["message"] for e in journal["entries"]])
        for text in (*texts, *cm.output, *(str(r.args) for r in cm.records)):
            self.assertNotIn(FAKE_TOKEN, text)
        # the pause switch (17.12.2026): owner only, kept in the state dir, in the event log
        status, _, _ = await self.call(MEMBER, "PUT", "/api/energy/tibber/pause", {"paused": True})
        self.assertEqual(status, 403, "owner only")
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy/tibber/pause", {"paused": 1})
        self.assertEqual((status, data["error"]["field"]), (400, "paused"))
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy/tibber/pause", {"paused": True})
        self.assertEqual((status, data["tibber"]["paused"], data["tibber"]["token"]), (200, True, "hinterlegt"))
        self.assertTrue((self.cfg.state_dir / "tibber_pause.json").exists())
        status, data, _ = await self.call(OWNER, "PUT", "/api/energy/tibber/pause", {"paused": False})
        self.assertEqual((status, data["tibber"]["paused"]), (200, False))
        _, journal, _ = await self.call(OWNER, "GET", "/api/log?limit=50")
        messages = [e["message"] for e in journal["entries"]]
        self.assertIn("Tibber: Abfrage pausiert", messages)
        self.assertIn("Tibber: Abfrage läuft wieder", messages)
        status, _, _ = await self.call(OWNER, "DELETE", "/api/energy/tibber")
        self.assertEqual(status, 204)
        self.assertFalse(f.exists())
        status, data, _ = await self.call(OWNER, "GET", "/api/energy")
        self.assertEqual((status, data["tibber"]), (200, nothing))
        _, journal, _ = await self.call(OWNER, "GET", "/api/log?limit=50")
        self.assertIn("Tibber: Schlüssel entfernt", [e["message"] for e in journal["entries"]])


if __name__ == "__main__":
    unittest.main()
