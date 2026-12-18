import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

import meterbridge as mb


# --- a small SML writer for the tests (the reader under test is written independently of it) -------------------------

def octet(b: bytes) -> bytes:
    n = len(b) + 1
    if n <= 15:
        return bytes([n]) + b
    n += 1                                            # a second length byte
    return bytes([0x80 | (n >> 4), n & 0x0F]) + b


def sint(v: int, size: int) -> bytes:
    return bytes([0x50 | (size + 1)]) + v.to_bytes(size, "big", signed=True)


def uint(v: int, size: int) -> bytes:
    return bytes([0x60 | (size + 1)]) + v.to_bytes(size, "big", signed=False)


def lst(*items: bytes) -> bytes:
    return bytes([0x70 | len(items)]) + b"".join(items)


EMPTY = b"\x01"
UNIT_W, UNIT_WH = uint(0x1B, 1), uint(0x1E, 1)


def entry(obis: str, value: bytes, unit: bytes = EMPTY, scaler: bytes = EMPTY, status: bytes = EMPTY, time: bytes = EMPTY) -> bytes:
    return lst(octet(bytes.fromhex(obis)), status, time, unit, scaler, value, EMPTY)


def telegram(*entries: bytes) -> bytes:
    body = lst(octet(b"\x00\x01\x02\x03\x04\x05"), octet(bytes.fromhex("0a01454d480000aabbcc")), EMPTY, EMPTY,
               bytes([0x70 | len(entries)]) + b"".join(entries), EMPTY, EMPTY)
    msg = lst(octet(b"\x00\x00\x00\x01"), uint(0, 1), uint(0, 1), lst(uint(0x0701, 2), body), uint(0xABCD, 2), b"\x00")
    return bytes.fromhex("1b1b1b1b01010101") + msg + bytes.fromhex("1b1b1b1b1a00abcd")


MAKER = entry("010060320101", octet(b"EMH"))                       # manufacturer: a text, no number
SERVER = entry("0100600100ff", octet(bytes.fromhex("0a01454d480000aabbcc")))


class Telegrams(unittest.TestCase):
    def test_power_and_counters_of_an_sml_telegram(self):
        buf = telegram(MAKER, SERVER,
                       entry("0100010800ff", uint(123456789, 5), UNIT_WH, sint(-1, 1), status=uint(0x0182, 2)),
                       entry("0100020800ff", uint(2345678, 5), UNIT_WH, sint(-1, 1)),
                       entry("0100100700ff", sint(352, 4), UNIT_W, sint(0, 1)))
        power, wh_in, wh_out = mb.reading(buf)
        self.assertEqual(power, 352)
        self.assertAlmostEqual(wh_in, 12345678.9)
        self.assertAlmostEqual(wh_out, 234567.8)
        # by hand, as the specification writes an entry: 300 W
        self.assertEqual(mb.reading(bytes.fromhex("77070100100700ff0101621b520055000001 2c01".replace(" ", "")))[0], 300)

    def test_feeding_in_is_negative(self):
        self.assertEqual(mb.reading(telegram(entry("0100100700ff", sint(-415, 4), UNIT_W, sint(0, 1))))[0], -415)
        self.assertEqual(mb.reading(telegram(entry("0100100700ff", sint(-1234, 2), UNIT_W, sint(-1, 1))))[0], -123.4)
        # a meter that sends the negative number without a sign (4 bytes): read as −415, not as 4 gigawatts
        self.assertEqual(mb.reading(telegram(entry("0100100700ff", uint(2 ** 32 - 415, 4), UNIT_W, sint(0, 1))))[0], -415)
        # short unsigned values are what they say
        self.assertEqual(mb.reading(telegram(entry("0100100700ff", uint(200, 1), UNIT_W)))[0], 200)
        self.assertEqual(mb.reading(telegram(entry("0100100700ff", uint(40000, 2), UNIT_W)))[0], 40000)

    def test_fields_around_the_value_may_vary(self):
        # the time as a choice (a list), a long text entry before the power, no scaler
        stamp = lst(uint(1, 1), uint(1797542380, 4))
        long_text = entry("0100000009ff", octet(b"x" * 20))
        buf = telegram(long_text, entry("0100100700ff", sint(77, 2), UNIT_W, time=stamp))
        self.assertEqual(mb.reading(buf), (77, None, None))
        # no total power: draw minus feed-in
        buf = telegram(entry("0100010700ff", uint(0, 2), UNIT_W), entry("0100020700ff", uint(640, 2), UNIT_W))
        self.assertEqual(mb.reading(buf)[0], -640)

    def test_what_is_no_reading_gives_none(self):
        for buf in (b"", b"\x1b\x1b\x1b\x1b\x01\x01\x01\x01", os.urandom(64) * 0 + b"\x07\x01\x00\x10\x07\x00\xff",
                    telegram(MAKER, SERVER), telegram(entry("0100010800ff", uint(5, 4), UNIT_WH)),
                    telegram(entry("0100100700ff", sint(5_000_000, 4), UNIT_W)),          # 5 MW: a decoding error
                    b'{"error": "unauthorized"}'):
            self.assertIsNone(mb.reading(buf), buf[:24])

    def test_a_plain_text_telegram(self):
        buf = b"/EMH5----eHZ-E0018E\r\n\r\n1-0:1.8.0*255(012345.6789*kWh)\r\n1-0:2.8.0*255(000234.5678*kWh)\r\n1-0:16.7.0*255(-000415*W)\r\n!\r\n"
        power, wh_in, wh_out = mb.reading(buf)
        self.assertEqual(power, -415)
        self.assertAlmostEqual(wh_in, 12345678.9)
        self.assertAlmostEqual(wh_out, 234567.8)
        self.assertEqual(mb.reading(b"1-0:16.7.0(1.25*kW)")[0], 1250)


class Tibber(unittest.TestCase):
    def test_net_power_and_counters(self):
        self.assertEqual(mb.tibber_net({"power": 352, "powerProduction": 0, "lastMeterConsumption": 12345.0, "lastMeterProduction": 234.5}),
                         (352.0, 12345000.0, 234500.0))
        self.assertEqual(mb.tibber_net({"power": 0, "powerProduction": 640.5, "lastMeterConsumption": None}), (-640.5, None, None))
        self.assertEqual(mb.tibber_net({"power": 12, "powerProduction": None}), (12.0, None, None))
        for bad in (None, {}, {"power": None}, {"power": "12"}, {"power": True}, []):
            self.assertIsNone(mb.tibber_net(bad))


class MeterTests(unittest.TestCase):
    def test_no_old_number_is_ever_served(self):
        now = [1000.0]
        m = mb.Meter(stale=60, window=60, clock=lambda: now[0])
        self.assertIsNone(m.snapshot(), "nothing yet")
        self.assertTrue(m.put(352, 12345678.94, 234567.8))
        self.assertEqual(m.snapshot(), {"power": 352, "powerAvg": 352, "energyCounterIn": 12345678.9, "energyCounterOut": 234567.8})
        now[0] += 30
        m.put(100)
        self.assertEqual(m.snapshot()["powerAvg"], 226, "mean of the last minute; the counters stay")
        self.assertEqual(m.snapshot()["energyCounterIn"], 12345678.9)
        now[0] += 45
        m.put(-50.4)
        self.assertEqual((m.snapshot()["power"], m.snapshot()["powerAvg"]), (-50, 25), "the value of 75 s ago left the mean")
        now[0] += 60
        self.assertIsNotNone(m.snapshot(), "60 s old: still served")
        now[0] += 0.5
        self.assertIsNone(m.snapshot(), "older than a minute: an error, not a frozen number")
        for bad in (float("nan"), 500_000, "12", None, True):
            self.assertFalse(m.put(bad), bad)
        self.assertIsNone(m.snapshot())

    def test_a_meter_without_counters(self):
        m = mb.Meter(clock=lambda: 5.0)
        m.put(12.4)
        self.assertEqual(m.snapshot(), {"power": 12, "powerAvg": 12})


class Announcement(unittest.TestCase):
    def test_identity_is_made_once_and_kept(self):
        with tempfile.TemporaryDirectory() as d:
            a = mb.identity(Path(d))
            self.assertRegex(a["mac"], r"^[0-9A-F]{12}$")
            self.assertRegex(a["serial"], r"^[0-9a-f]{12}$")
            self.assertEqual(int(a["mac"][:2], 16) & 0x03, 0x02, "locally administered, unicast")
            self.assertNotEqual(a["serial"], "293d45273261", "not the serial every uni-meter installation announces")
            self.assertEqual(mb.identity(Path(d)), a, "kept across restarts")
            self.assertNotEqual(mb.identity(Path(d) / "other"), a)
            os.environ["MB_SERIAL"], os.environ["MB_MAC"] = "9584CC35D758", "ba36c4e91088"
            try:
                self.assertEqual(mb.identity(Path(d)), {"mac": "BA36C4E91088", "serial": "9584cc35d758"})
            finally:
                del os.environ["MB_SERIAL"], os.environ["MB_MAC"]

    def test_the_command_that_announces_it(self):
        cmd = mb.announce_command("ecotracker-BA36C4E91088", 80, "192.168.68.72", "9584cc35d758")
        self.assertIn("_everhome._tcp", cmd)
        self.assertEqual(cmd[-3:], ["ip=192.168.68.72", "serial=9584cc35d758", "productid=1137"])
        self.assertIn(cmd[0], ("dns-sd", "avahi-publish-service"))

    def test_secrets_come_from_files(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tibber").write_text(json.dumps({"token": "abc123"}))
            (Path(d) / "bridge").write_text("ABCD-1234\n")
            os.environ["CREDENTIALS_DIRECTORY"] = d
            try:
                self.assertEqual((mb.secret("tibber", "MB_TIBBER_FILE"), mb.secret("bridge", "MB_BRIDGE_FILE")), ("abc123", "ABCD-1234"))
                (Path(d) / "bridge").write_text("")
                with self.assertRaises(RuntimeError):
                    mb.secret("bridge", "MB_BRIDGE_FILE")
            finally:
                del os.environ["CREDENTIALS_DIRECTORY"]


class Http(unittest.IsolatedAsyncioTestCase):
    async def test_what_ecoflow_gets(self):
        from aiohttp.test_utils import TestClient, TestServer
        now = [10.0]
        meter, stats = mb.Meter(clock=lambda: now[0]), mb.Stats()
        client = TestClient(TestServer(mb.make_app(meter, stats)))
        await client.start_server()
        try:
            r = await client.get("/v1/json")
            self.assertEqual((r.status, await r.json()), (503, {"error": "no fresh meter value"}))
            meter.put(352, 12345678.9, 234567.8)
            r = await client.get("/v1/json", headers={"User-Agent": "ESP32 HTTP Client/1.0"})
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers["Content-Type"].split(";")[0], "application/json")
            self.assertEqual(await r.json(), {"power": 352, "powerAvg": 352, "energyCounterIn": 12345678.9, "energyCounterOut": 234567.8})
            for method, path in (("GET", "/"), ("GET", "/v1"), ("GET", "/favicon.ico"), ("POST", "/v1/json")):
                r = await client.request(method, path)
                self.assertIn(r.status, (404, 405), (method, path))
            now[0] += 61
            self.assertEqual((await client.get("/v1/json")).status, 503)
            text = stats.summary(meter, 1.0, 1)
            self.assertIn("GET /v1/json → 200: 1×", text)
            self.assertIn("GET /v1/json → 503: 2×", text)
            self.assertIn("keine Anfragen", stats.summary(meter, 1.0, 0), "counted once")
        finally:
            await client.close()

    async def test_the_bridge_is_read_and_decoded(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        asked, answer = [], {"body": telegram(entry("0100100700ff", sint(-415, 4), UNIT_W, sint(0, 1))), "status": 200}

        async def node(request):
            asked.append((request.path, request.query.get("node_id"), request.headers.get("Authorization")))
            return web.Response(status=answer["status"], body=answer["body"])
        app = web.Application()
        app.router.add_get("/node_data.json", node)
        server = TestServer(app)
        await server.start_server()
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "pw").write_text("ABCD-1234")
            os.environ["MB_BRIDGE_FILE"] = str(Path(d) / "pw")
            meter = mb.Meter()
            task = asyncio.ensure_future(mb.run_bridge(meter, str(server.make_url("")), "1"))
            try:
                for _ in range(100):
                    if meter.count:
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(meter.snapshot(), {"power": -415, "powerAvg": -415})
                import base64
                self.assertEqual(asked[0], ("/node_data.json", "1", "Basic " + base64.b64encode(b"admin:ABCD-1234").decode()))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                del os.environ["MB_BRIDGE_FILE"]
                await server.close()


class RetryTest(unittest.TestCase):
    def test_short_after_a_working_connection_growing_while_it_fails(self):
        self.assertEqual(mb.retry_wait(600.0, 5), mb.FIRST_RETRY)            # it had delivered values: back quickly
        waits, wait = [], mb.FIRST_RETRY
        for _ in range(9):
            wait = mb.retry_wait(wait, 0)
            waits.append(wait)
        self.assertEqual(waits, [10.0, 20.0, 40.0, 80.0, 160.0, 320.0, 600.0, 600.0, 600.0])
        # a silent connection is noticed, and the values are back, before the answer turns stale (503)
        self.assertLess(mb.QUIET + mb.FIRST_RETRY * 1.5 + 5, 60.0)


class RecordTest(unittest.TestCase):
    def test_a_line_per_minute_with_min_mean_max_and_counters(self):
        clock = [1000.0]
        m = mb.Meter(clock=lambda: clock[0])
        self.assertIsNone(mb.record_line(m, 0), "no value in the minute: no line")
        for w in (100, -300, 500):
            m.put(w, 12345678.9, 234567.8)
            clock[0] += 15
        line = mb.record_line(m, 1797600000.0)
        self.assertTrue(line.endswith(";3;-300;100;500;12345678.9;234567.8\n"), line)
        clock[0] += 120
        self.assertIsNone(mb.record_line(m, 0), "values older than a minute do not count again")


class AnnounceTest(unittest.IsolatedAsyncioTestCase):
    async def test_waits_for_a_first_value(self):
        m = mb.Meter()
        task = asyncio.ensure_future(mb.announce(["/nicht/da/avahi-publish-service"], m))
        await asyncio.sleep(0.05)
        self.assertFalse(task.done(), "no value yet: no announcement")
        task.cancel()


if __name__ == "__main__":
    unittest.main()
