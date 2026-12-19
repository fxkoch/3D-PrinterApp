"""Kopfkabel (Kobra S1 on Rinkhals): the corrupt bytes on the serial line to the tool head board ("mcu nozzle_mcu"
last_stats.bytes_invalid) are booked per print – info when few, a warning from HEAD_LINK_WARN on, and a firmware restart
in between (counter back at 0) still counts. A real Runtime poll on a fake clock, no printer."""
from __future__ import annotations

import tempfile
import unittest

import support  # noqa: F401 – import path

from makerslice_web.hub import HEAD_LINK_WARN
from makerslice_web.status import PrinterStatus
from test_power_plans import Rig


class HeadLinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = Rig(self.tmp.name)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def booked(self) -> list[tuple[str, str]]:
        return [(a[0], a[1]) for a in self.r.log if len(a) > 1 and str(a[1]).startswith("Kopfkabel")]

    def test_parsed_from_the_nozzle_mcu(self):
        s = PrinterStatus().apply_moonraker({"mcu nozzle_mcu": {"last_stats": {"bytes_invalid": 1094, "bytes_retransmit": 1049}}})
        self.assertEqual(s.headLinkErrors, 1094)
        self.assertIsNone(PrinterStatus().apply_moonraker({"mcu nozzle_mcu": {}}).headLinkErrors, "GoKlipper's {} = absent")
        self.assertNotIn("headLinkErrors", s.to_json())

    async def test_booked_per_print(self):
        r = self.r
        await r.tick(0, headLinkErrors=1000)                                   # idle: errors before the print do not count
        await r.tick(30, state="printing", fileName="Platte.gcode", progress=0.1, headLinkErrors=1003)
        await r.tick(30, headLinkErrors=1010)
        await r.tick(30, state="complete", progress=1.0, headLinkErrors=1012)
        self.assertEqual(self.booked(), [("info", "Kopfkabel: 9 fehlerhafte Bytes zum Druckkopf in diesem Druck")])
        r.log.clear()
        await r.tick(30, state="printing", fileName="Turm.gcode", progress=0.1, headLinkErrors=1012)
        await r.tick(30, headLinkErrors=1050)
        await r.tick(30, headLinkErrors=30)                                     # firmware restart: from 0 again
        await r.tick(30, state="cancelled", headLinkErrors=30 + HEAD_LINK_WARN)
        level, text = self.booked()[0]
        self.assertEqual(level, "warning")
        self.assertIn(f"{38 + 30 + HEAD_LINK_WARN} fehlerhafte Bytes", text)
        self.assertTrue(text.endswith("Kabel zum Druckkopf prüfen"))

    async def test_nothing_without_the_counter(self):
        r = self.r
        await r.tick(30, state="printing", fileName="Platte.gcode", progress=0.1)
        await r.tick(30, state="complete", progress=1.0)
        self.assertEqual(self.booked(), [], "the U1 has no nozzle_mcu")


if __name__ == "__main__":
    unittest.main()
