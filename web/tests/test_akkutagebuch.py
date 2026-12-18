"""Akku-Tagebuch (akkutagebuch.py): the EcoFlow answer's battery values and AI-mode switches land in one CSV line per
poll, next to the price; the main unit's answer counts; old days go. Invented numbers, fake clock, no network."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import support  # noqa: F401 – import path

from makerslice_web.akkutagebuch import COLUMNS, KEEP_DAYS, Diary
from makerslice_web.ecoflow import combine, parse_quota

MAIN = {"20_1.cmsBattSoc": 57.0, "20_1.powGetBpCms": -812.5, "20_1.powGetPvSum": 0, "20_1.powGetSysGrid": 140.0,
        "20_1.powGetSysLoad": 950.0, "gridConnectionPower": 138.0, "backupReverseSoc": 13,
        "cmsMinDsgSoc": 10, "cmsMaxChgSoc": "100",
        "energyStrategyOperateMode": {"operateIntelligentScheduleModeOpen": True, "operateSelfPoweredOpen": False},
        "feedGridMode": 1, "somethingElse": 5}
OTHER = {"20_1.cmsBattSoc": 0, "20_1.powGetBpCms": 0, "20_1.powGetSysGrid": 0, "20_1.powGetSysLoad": 0}


def at(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()


class Values(unittest.TestCase):
    def test_answer_keeps_battery_values_and_switches(self):
        d = parse_quota(MAIN)["diary"]
        self.assertEqual(d["powGetBpCms"], -812.5)
        self.assertEqual(d["cmsMaxChgSoc"], 100.0)
        self.assertIs(d["operateIntelligentScheduleModeOpen"], True)
        self.assertIs(d["operateSelfPoweredOpen"], False)
        self.assertNotIn("somethingElse", d)

    def test_the_main_unit_counts(self):
        both = combine([parse_quota(OTHER), parse_quota(MAIN)])
        self.assertEqual(both["diary"]["cmsBattSoc"], 57.0)
        self.assertEqual(both["diary"]["powGetBpCms"], -812.5)


class Book(unittest.TestCase):
    def test_one_line_per_poll_with_header_and_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [at("2026-12-18 22:15")]
            diary = Diary(Path(tmp), clock=lambda: now[0])
            values = combine([parse_quota(MAIN)])["diary"]
            diary.record(values, 31.72)
            now[0] += 300
            diary.record(values, None)
            lines = (Path(tmp) / "akku-tagebuch" / "2026-12-18.csv").read_text().splitlines()
            self.assertEqual(lines[0], ";".join(COLUMNS))
            row = dict(zip(COLUMNS, lines[1].split(";")))
            self.assertEqual(row["zeit"], "2026-12-18 22:15")
            self.assertEqual((row["soc"], row["akku_w"], row["netz_w"], row["reserve_soc"]), ("57", "-812.5", "140", "13"))
            self.assertEqual((row["ki"], row["eigen"], row["einspeisung"], row["preis_ct"]), ("1", "0", "1", "31.7"))
            self.assertEqual(lines[2].split(";")[-1], "")
            self.assertEqual(len(lines), 3)

    def test_nothing_without_values_and_old_days_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "akku-tagebuch"
            folder.mkdir()
            (folder / "2026-01-01.csv").write_text("alt\n")
            (folder / "2026-12-01.csv").write_text("neu\n")
            diary = Diary(Path(tmp), clock=lambda: at("2026-12-18 08:00"))
            diary.record({}, 30.0)
            self.assertEqual(diary.days(), ["2026-01-01", "2026-12-01"])
            diary.record({"cmsBattSoc": 50.0}, 30.0)
            self.assertGreater(KEEP_DAYS, 17)
            self.assertEqual(diary.days(), ["2026-12-01", "2026-12-18"])

    def test_unwritable_folder_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "akku-tagebuch").write_text("kein Ordner")
            Diary(Path(tmp), clock=lambda: at("2026-12-18 08:00")).record({"cmsBattSoc": 50.0}, None)


if __name__ == "__main__":
    unittest.main()
