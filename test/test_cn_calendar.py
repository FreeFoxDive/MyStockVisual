"""共享日历的公告对照、无声误判、备用表完整性与独立部署。"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

VISUAL = Path(__file__).resolve().parents[1]
if str(VISUAL) not in sys.path:
    sys.path.insert(0, str(VISUAL))

import cn_calendar as cal


def announced_days_2027():
    # 上证函〔2026〕4229号，按完整假期区间独立构造，不引用任何一份待测日历。
    holidays = ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609),
                (915, 915), (1001, 1007))
    for i in range(365):
        day = date(2027, 1, 1) + timedelta(days=i)
        if day.weekday() < 5 and not any(a <= day.month * 100 + day.day <= b for a, b in holidays):
            yield day.isoformat()


class CalendarTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(cal._cache, clear=True))

    def test_all_dates_match_announcement_in_both_sources(self):
        expected = tuple(announced_days_2027())
        self.assertEqual(len(expected), 243)
        self.assertEqual(cal._sse_days(2027), expected)
        self.assertEqual(cal._local_days(2027), expected)
        self.assertEqual(cal.days("2027-01-01", "2027-12-31"), expected)
        self.assertEqual(cal.days("2027-02-05", "2027-02-14"), ())
        for closed in ("01-31", "02-14", "05-08", "09-26", "10-09"):
            self.assertFalse(cal.is_trading_day("2027-" + closed))
        for before, after in zip(("2026-12-31", *expected), expected):
            self.assertEqual(cal.next_day(before), after)
            self.assertEqual(cal.previous_day(after), before)

    def test_all_verified_years(self):
        for year in range(1991, 2028):
            with self.subTest(year=year):
                self.assertEqual(cal.source(date(year, 1, 1)), "sse")
                self.assertEqual(cal.trading_days(year, year), cal._local_days(year))

    def test_calendar_drift_even_with_same_count(self):
        expected = tuple(announced_days_2027())
        wrong = ("2027-01-01", *expected[1:])
        with mock.patch.object(cal, "_sse_days", return_value=wrong) as provider:
            self.assertEqual(cal.next_day("2026-12-31"), "2027-01-04")
            self.assertFalse(cal.is_trading_day("2027-01-01"))
            self.assertEqual(cal.source("2027-01-01"), "local")
            self.assertEqual(provider.call_count, 1)

    def test_missing_or_damaged_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "holidays.txt")
            with mock.patch.object(cal, "_HOLIDAYS", path):
                self.assertEqual(cal.source("2026-01-01"), "sse")
                path.write_text("2027 01-01\n", encoding="utf-8")
                with mock.patch.object(cal, "_sse_days", side_effect=ImportError):
                    with self.assertRaisesRegex(cal.CalendarUnavailable, "2027"):
                        cal.days("2026-12-31", "2027-01-01")
                    self.assertEqual(cal.source("2027-01-01"), "unavailable")
                    self.assertTrue(cal.is_trading_day("2026-12-31"))

    def test_unknown_year_not_extrapolated(self):
        self.assertTrue(cal.is_trading_day("2027-12-31"))
        with self.assertRaisesRegex(cal.CalendarUnavailable, "2028"):
            cal.next_day("2027-12-31")
        with self.assertRaisesRegex(cal.CalendarUnavailable, "1990"):
            cal.previous_day("1991-01-01")
        self.assertEqual(cal.source("2028-01-01"), "unavailable")
        self.assertFalse(cal.is_trading_day(datetime(2026, 12, 31, 16, tzinfo=timezone.utc)))

    def test_standalone_without_root_or_site_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("cn_calendar.py", "cn_holidays.txt", "market_hours.py"):
                shutil.copyfile(VISUAL / name, Path(tmp, name))
            result = subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", """
import sys
sys.path.insert(0, '.')
import market_hours as m
print(m.calendar_source('2027-01-01'), m.is_trading_day('2027-01-01'), m.next_trading_day('2026-12-31'))
"""], cwd=tmp, capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "local False 2027-01-04 00:00:00")
