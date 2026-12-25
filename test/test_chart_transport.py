"""Verify compact chart responses and off-session snapshot behavior without network calls."""
import gzip
import json
import struct
import sys
import tempfile
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pandas as pd
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import market
import quote_snapshots
import trades
from api import kline, market as market_api
from daily_chart_store import resample_bars


class ChartTransportTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)

    def test_minute_label_phase_uses_exchange_days_before_pagination(self):
        for symbol, period, samples, expected in (
            ("600000.SH", "1m", {"2026-12-08": ["09:30", "09:31", "11:30", "15:00"],
                                 "2026-12-09": ["09:30", "13:00", "14:59"],
                                 "2026-12-10": ["10:03", "10:04"]},
             {"2026-12-08": "end_with_auction", "2026-12-09": "start"}),
            ("00700.HK", "5m", {"2026-02-16": ["09:35", "12:00"], "2026-02-20": ["09:30", "13:00", "15:55"]},
             {"2026-02-16": "end", "2026-02-20": "start"}),
            ("AAPL", "60m", {"2026-11-27": ["10:30", "13:00"], "2026-11-30": ["09:30", "15:30"]},
             {"2026-11-27": "end", "2026-11-30": "start"}),
        ):
            with self.subTest(symbol=symbol):
                index = pd.to_datetime([day + " " + stamp for day, stamps in samples.items() for stamp in stamps])
                self.assertEqual(kline._minute_timestamp_phases(symbol, period, index)["timestamp_phases"], expected)
        ambiguous = pd.to_datetime(["2026-12-08 09:30", "2026-12-08 09:31"])
        self.assertEqual(kline._minute_timestamp_phases("600000.SH", "1m", ambiguous),
                         {"timestamp_phase": "end_with_auction", "timestamp_phases": {}})

    def segment_request(self, source, period, start, end, symbol="600002.SH", *,
                        exact=False, include_next=False, adjust="forward"):
        with self.app.test_request_context("/api/kline", query_string={
            "symbol": symbol, "period": period, "source_period": source,
            "segment_start": start, "segment_end": end, "segment_exact": "1" if exact else "0",
            "segment_next": "1" if include_next else "0",
            "adjust": adjust,
        }):
            return kline.kline()

    def segment_page(self, period, side, cursor, close=11., **seam):
        with self.app.test_request_context("/api/kline", query_string={
            "symbol": "588200.SH", "period": period, f"segment_{side}": cursor, "anchor_close": close, **seam,
        }):
            return kline.kline()

    def test_segment_pages_on_both_sides_of_the_loaded_window(self):
        for period, dates in (
            # 700 根日线的两侧页尾都应落在已核验的交易日历内。
            ("1d", pd.bdate_range("2024-01-05", periods=700)),
            ("1w", pd.date_range("2010-01-08", periods=700, freq="W-FRI")),
            ("1M", pd.date_range("1950-01-31", periods=700, freq="ME")),
            ("30m", pd.date_range("2026-01-05 10:00", periods=700, freq="30min")),
            ("5m", pd.date_range("2026-01-05 09:35", periods=700, freq="5min")),
            ("1m", pd.date_range("2026-01-05 09:31", periods=700, freq="min")),
        ):
            with self.subTest(period=period), patch("error_notify.notify_alert", return_value=True) as notify_alert:
                frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.),
                                     index=dates)
                cursor = dates[350]
                fmt = "%Y-%m-%d %H:%M" if period in kline.MINUTE_PERIODS else "%Y-%m-%d"
                now = dates[-1].to_pydatetime().replace(hour=23)  # Complete the last fixture day.
                if period == "1m":
                    now += pd.Timedelta(days=10)

                def provider(symbol, target, count, adjust, end_time, **options):
                    self.assertEqual((symbol, target, adjust), ("588200.SH", period, "forward"))
                    self.assertEqual(options, {"minute_symbol": True} if period in kline.MINUTE_PERIODS else {})
                    self.assertLessEqual(count, kline.MINUTE_SYMBOL_MAX_BARS)
                    end = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").tz_localize(None)
                    return frame.loc[:end].tail(count)

                local = frame.tail(200) if period in ("1w", "1M") else frame
                with patch.object(kline.market_hours, "now", return_value=now), \
                     patch.object(kline, "fetch_kline_ex", return_value=(local, "ETF", "daily_chart")), \
                     patch.object(kline, "peek_instrument_meta", return_value=None), \
                     patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
                    before = self.segment_page(period, "before", cursor.strftime(fmt))
                    after = self.segment_page(period, "after", cursor.strftime(fmt))
                    self.assertEqual(self.segment_page(period, "after", cursor.strftime(fmt), 99.).status_code, 409)
                    self.assertFalse(self.segment_page(period, "after", dates[-1].strftime(fmt)).get_json()["has_more"])
                if period != "1d":
                    self.assertGreater(upstream.call_count, 0)
                if period == "1m":
                    after_end = pd.Timestamp(upstream.call_args_list[1].args[4], unit="ms", tz="Asia/Shanghai")
                    self.assertEqual(after_end.tz_localize(None), cursor + pd.Timedelta(days=9))
                self.assertEqual(before.status_code, 200, before.get_json())
                self.assertEqual(after.status_code, 200, after.get_json())
                self.assertEqual([row[0] for row in before.get_json()["rows"]], dates[50:350].strftime(fmt).tolist())
                self.assertEqual([row[0] for row in after.get_json()["rows"]], dates[351:651].strftime(fmt).tolist())
                self.assertTrue(before.get_json()["has_more"])
                self.assertTrue(after.get_json()["has_more"])
                notify_alert.assert_not_called()

    def test_segment_return_resolves_parent_dates_and_aggregate_buckets(self):
        cases = [
            ("1w", "1M", ["2026-08-31", "2026-09-30", "2026-10-30", "2026-11-30"],
             ["2026-09-15", "2026-10-15"]),
            ("1d", "1w", ["2026-10-02", "2026-10-09", "2026-10-16", "2026-10-23"],
             ["2026-10-05", "2026-10-18"]),
            ("30m", "1d", ["2026-10-07", "2026-10-08", "2026-10-09", "2026-10-12"], None),
            ("5m", "30m", ["2026-10-08 10:00", "2026-10-08 10:30", "2026-10-08 11:00", "2026-10-08 11:30"], None),
            ("1m", "5m", ["2026-10-08 10:00", "2026-10-08 10:05", "2026-10-08 10:10", "2026-10-08 10:15"], None),
        ]
        for child, parent, dates, saved in cases:
            with self.subTest(parent=parent):
                frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.),
                                     index=pd.to_datetime(dates))
                anchors = saved or dates[1:3]
                with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
                     patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "daily_chart")), \
                     patch.object(kline, "peek_instrument_meta", return_value={"listing_date": dates[0]}), \
                     patch.object(kline, "_segment_history", return_value=frame) as history:
                    response = self.segment_request(child, parent, *anchors, exact=True)
                    self.assertEqual(response.status_code, 200, response.get_json())
                    self.assertEqual(response.get_json()["segment_window"], {"first": dates[1], "last": dates[2]})
                    self.assertEqual(self.segment_request(child, parent, *anchors).status_code, 400)
                    if parent in kline.MINUTE_PERIODS:
                        history.assert_called_once()
                        history.return_value = frame.iloc[2:]
                        self.assertEqual(self.segment_request(child, parent, *anchors, exact=True).status_code, 404)
                    else:
                        history.assert_not_called()

    def test_segment_return_includes_next_actual_candle_after_long_break(self):
        dates = ["2026-09-22 15:00", "2026-09-30 14:55", "2026-09-30 15:00",
                 "2026-10-09 09:35", "2026-10-09 09:40"]
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.),
                             index=pd.to_datetime(dates))

        def provider(symbol, period, count, adjust, end_time, **options):
            self.assertEqual(period, "5m")
            self.assertEqual(options, {"minute_symbol": True})
            end = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").tz_localize(None)
            return frame.loc[:end].tail(count)

        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 10, 9, 16)), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
            ordinary = self.segment_request("1m", "5m", dates[1], dates[2], exact=True)
            self.assertEqual(ordinary.get_json()["segment_window"]["last"], dates[2])
            self.assertEqual(upstream.call_count, 1)

            fractional = self.segment_request("1m", "5m", dates[1], dates[2], exact=True, include_next=True)
            self.assertEqual(fractional.status_code, 200, fractional.get_json())
            self.assertEqual(fractional.get_json()["segment_window"], {"first": dates[1], "last": dates[3]})
            self.assertEqual([row[0] for row in fractional.get_json()["rows"]], dates)
            self.assertEqual(upstream.call_count, 3)

            latest = self.segment_request("1m", "5m", dates[3], dates[4], exact=True, include_next=True)
            self.assertEqual(latest.status_code, 404)
            self.assertIn("下一根 K 线", latest.get_json()["error"])

    def test_segment_minute_pages_stop_at_the_retention_boundary(self):
        dates = pd.to_datetime(["2025-12-01 15:00", "2025-12-02 09:35", "2025-12-02 09:40"])
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_af_history", return_value=frame) as upstream:
            boundary = self.segment_page("5m", "before", "2025-12-02 09:40").get_json()
            expired = self.segment_page("5m", "before", "2025-12-01 15:00").get_json()
        self.assertEqual([row[0] for row in boundary["rows"]], ["2025-12-02 09:35"])
        self.assertFalse(boundary["has_more"])
        self.assertFalse(expired["rows"])
        upstream.assert_called_once()

    def test_segment_minute_after_rejects_expired_cursor_and_accepts_retention_day(self):
        dates = pd.to_datetime(["2025-12-01 15:00", "2025-12-02 09:35", "2025-12-02 09:40"])
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_af_history", return_value=frame) as upstream:
            expired = self.segment_page("5m", "after", "2025-12-01 15:00")
            self.assertEqual(expired.status_code, 422)
            self.assertIn("365 天", expired.get_json()["error"])
            upstream.assert_not_called()
            boundary = self.segment_page("5m", "after", "2025-12-02 09:35")
        self.assertEqual(boundary.status_code, 200, boundary.get_json())
        self.assertEqual([row[0] for row in boundary.get_json()["rows"]], ["2025-12-02 09:40"])

    def test_segment_daily_pages_fetch_indicator_warmup_beyond_local_history(self):
        dates = pd.bdate_range("2020-01-01", periods=1600)
        prices = pd.Series(range(1, len(dates) + 1), index=dates, dtype=float)
        frame = pd.DataFrame(dict(open=prices, high=prices + 2, low=prices - 1, close=prices,
                                  volume=100, amount=1100.))
        local = frame.tail(kline.DAILY_COUNT)
        now = dates[-1].to_pydatetime().replace(hour=16)

        def provider(symbol, target, count, adjust, end_time):
            end = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").tz_localize(None)
            return frame.loc[:end].tail(count)

        with patch.object(kline.market_hours, "now", return_value=now), \
             patch.object(kline, "fetch_kline_ex", return_value=(local, "ETF", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
            for side, offset in (("before", 301), ("after", 0)):
                with self.subTest(side=side):
                    cursor = local.index[offset]
                    response = self.segment_page("1d", side, cursor.strftime("%Y-%m-%d"), float(prices[cursor]))
                    self.assertEqual(response.status_code, 200, response.get_json())
                    payload = response.get_json()
                    first = dict(zip(payload["fields"], payload["rows"][0]))
                    first_day = local.index[1]
                    self.assertEqual(first["date"], first_day.strftime("%Y-%m-%d"))
                    self.assertEqual(first["ma20"], prices.loc[:first_day].tail(20).mean())
                    if side == "before":
                        self.assertEqual(len(payload["warmup_closes"]), 249)
            self.assertEqual(upstream.call_count, 2)
            cursor = local.index[600]
            for side in ("before", "after"):
                self.assertEqual(self.segment_page("1d", side, cursor.strftime("%Y-%m-%d"),
                                                   float(prices[cursor])).status_code, 200)
            self.assertEqual(upstream.call_count, 2)

    def test_segment_month_covers_both_cross_month_weeks(self):
        dates = pd.bdate_range("2026-06-01", "2026-12-02").difference(pd.bdate_range("2026-10-01", "2026-10-07"))
        daily = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        frame = resample_bars(daily, "1w")
        self.assertIn(pd.Timestamp("2026-09-30"), frame.index)  # National Day shortens this week.
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history") as upstream:
            for start, end, first, last in (
                ("2026-07-31", "2026-08-31", "2026-07-03", "2026-09-04"),
                ("2026-08-31", "2026-09-30", "2026-08-07", "2026-09-30"),
                ("2026-09-30", "2026-10-30", "2026-09-04", "2026-10-30"),
                ("2026-11-30", "2026-12-02", "2026-11-06", "2026-12-02"),
            ):
                with self.subTest(start=start, end=end):
                    response = self.segment_request("1M", "1w", start, end)
                    self.assertEqual(response.status_code, 200, response.get_json())
                    data = response.get_json()
                    self.assertEqual(data["segment_window"], {"first": first, "last": last})
                    rows = [row[0] for row in data["rows"]]
                    self.assertEqual(rows, sorted(set(rows)))
            response = self.segment_request("1M", "1w", "2026-09-30", "2026-10-09", exact=True)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["segment_window"], {"first": "2026-09-30", "last": "2026-10-09"})
            self.assertEqual(self.segment_request("1M", "1w", "2026-11-30", "2027-01-31").status_code, 422)
            upstream.assert_not_called()

    def test_segment_month_reports_missing_week_and_shared_rate_limit(self):
        dates = pd.bdate_range("2026-07-01", "2026-09-04")
        daily = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        frame = resample_bars(daily, "1w")
        truncated = frame.drop(pd.Timestamp("2026-09-04"))
        busy = kline.kline_source.SourceBusy()
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "fetch_kline_ex", return_value=(truncated, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=[truncated, None, frame, None, busy]) as upstream:
            args = ("1M", "1w", "2026-07-31", "2026-08-31")
            missing = self.segment_request(*args)
            self.assertEqual(missing.status_code, 404)
            self.assertIn("未覆盖线段的两端", missing.get_json()["error"])
            loaded = self.segment_request(*args)
            self.assertEqual(loaded.status_code, 200, loaded.get_json())
            self.assertEqual(loaded.get_json()["segment_window"]["last"], "2026-09-04")
            throttled = self.segment_request(*args)
            self.assertEqual(throttled.status_code, 429)
            self.assertIn("额度暂忙", throttled.get_json()["error"])
            self.assertTrue(all(call.args[1] == "1w" and not call.kwargs for call in upstream.call_args_list))

    def test_segment_month_refetches_week_older_than_the_monthly_endpoint(self):
        dates = pd.bdate_range("2026-09-01", "2026-12-02")
        daily = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        daily.loc["2026-12-02", "high"] = 15.
        stale = resample_bars(daily.iloc[:-1], "1w")
        fresh = resample_bars(daily, "1w")
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(stale, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=[fresh, stale]) as upstream:
            args = ("1M", "1w", "2026-11-30", "2026-12-02")
            response = self.segment_request(*args)
            self.assertEqual(response.status_code, 200, response.get_json())
            data = response.get_json()
            self.assertEqual(data["segment_window"]["last"], "2026-12-02")
            self.assertEqual(data["rows"][-1][data["fields"].index("high")], 15.)
            self.assertEqual(self.segment_request(*args).status_code, 404)
            self.assertEqual(upstream.call_count, 2)

    def test_segment_week_exact_remaps_saved_dates_to_the_same_week(self):
        dates = pd.to_datetime(["2026-10-30", "2026-11-06", "2026-11-13", "2026-11-20", "2026-11-27", "2026-12-02"])
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history") as upstream:
            response = self.segment_request("1M", "1w", "2026-11-06", "2026-12-01", exact=True)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["segment_window"], {"first": "2026-11-06", "last": "2026-12-02"})
            upstream.assert_not_called()

    def test_segment_week_right_page_replaces_advanced_seam_and_checks_previous_close(self):
        dates = pd.to_datetime(["2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11"])
        closes = [10., 11., 13., 14.]
        frame = pd.DataFrame(dict(open=10., high=14., low=9., close=closes, volume=100, amount=1100.), index=dates)
        local = frame.copy()
        local.loc["2026-11-27", "close"] = 9.5
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 11, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(local, "ETF", "daily_chart")), \
             patch.object(kline, "fetch_af_history", side_effect=[frame, frame, frame.iloc[:-1]]) as upstream:
            seam = {"anchor_prev_date": "2026-11-27", "anchor_prev_close": 11.}
            response = self.segment_page("1w", "after", "2026-12-01", 12., **seam)
            self.assertEqual(response.status_code, 200, response.get_json())
            data = response.get_json()
            self.assertEqual(data["anchor_row"][0], "2026-12-04")
            self.assertEqual(data["anchor_row"][data["fields"].index("close")], 13.)
            self.assertEqual([row[0] for row in data["rows"]], ["2026-12-11"])
            self.assertIsNotNone(data["previous_obv"])
            self.assertEqual(self.segment_page("1w", "after", "2026-12-01", 12.,
                                               **{**seam, "anchor_prev_close": 99.}).status_code, 409)
            response = self.segment_page("1w", "after", "2026-12-01", 12., **seam)
            self.assertEqual(response.get_json()["anchor_row"][0], "2026-12-04")
            self.assertEqual(response.get_json()["rows"], [])
            self.assertFalse(response.get_json()["has_more"])
            self.assertEqual(upstream.call_count, 3)

    def test_client_verification_can_roll_over_a_single_week_without_uploading_prices(self):
        dates = pd.to_datetime(["2026-11-27", "2026-12-04", "2026-12-11"])
        frame = pd.DataFrame(dict(open=10., high=14., low=9., close=[11., 13., 14.],
                                  volume=100, amount=1100.), index=dates)
        old = pd.DataFrame({"close": [12.]}, index=pd.to_datetime(["2026-12-01"]))
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 11, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(frame, "ETF", "daily_chart")), \
             patch.object(kline, "fetch_af_history", return_value=old) as upstream, \
             self.app.test_request_context("/api/kline?segment_after=2026-12-01&verify=client&single=1"):
            page = kline._segment_page_response("588200.SH", "1w", "forward").get_json()
        self.assertEqual((page["anchor_time"], page["anchor_close"]), ("2026-12-01", 12.))
        self.assertEqual(page["anchor_row"][0], "2026-12-04")
        upstream.assert_called_once()

    def test_segment_month_refetches_a_week_truncated_by_the_daily_store(self):
        dates = pd.bdate_range("2026-05-25", "2026-09-11")
        daily = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        daily.loc["2026-06-29", "high"] = 99.
        local = resample_bars(daily.loc["2026-07-01":], "1w")
        full = resample_bars(daily, "1w")
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(local, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", return_value=full) as upstream:
            response = self.segment_request("1M", "1w", "2026-07-31", "2026-08-31")
            self.assertEqual(response.status_code, 200, response.get_json())
            data = response.get_json()
            first = next(row for row in data["rows"] if row[0] == data["segment_window"]["first"])
            self.assertEqual(first[0], "2026-07-03")
            self.assertEqual(first[data["fields"].index("high")], 99.)
            upstream.assert_called_once()

    def test_segment_month_allows_a_full_week_of_symbol_suspension(self):
        closed = pd.bdate_range("2026-07-13", "2026-07-17")
        dates = pd.bdate_range("2026-06-22", "2026-09-11").difference(closed)
        daily = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        frame = resample_bars(daily, "1w")
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 16)), \
             patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history") as upstream:
            response = self.segment_request("1M", "1w", "2026-07-31", "2026-08-31")
            self.assertEqual(response.status_code, 200, response.get_json())
            data = response.get_json()
            self.assertEqual(data["segment_window"], {"first": "2026-07-03", "last": "2026-09-04"})
            dates = [row[0] for row in data["rows"]]
            self.assertEqual(dates[dates.index("2026-07-10") + 1], "2026-07-24")
            upstream.assert_not_called()

    def test_segment_week_uses_actual_trading_days_in_both_endpoint_weeks(self):
        dates = pd.bdate_range("2026-09-25", "2026-10-26").difference(pd.bdate_range("2026-10-01", "2026-10-07"))
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value={"listing_date": "2026-09-25"}), \
             patch.object(kline, "fetch_af_history") as upstream:
            response = self.segment_request("1w", "1d", "2026-10-04", "2026-10-11")
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["segment_window"], {"first": "2026-09-28", "last": "2026-10-09"})
        self.assertFalse(response.get_json()["has_more"])
        self.assertEqual(response.get_json()["segment_more"], {"before": True, "after": True})
        rows = response.get_json()["rows"]
        self.assertEqual((rows[0][0], rows[-1][0]), ("2026-09-25", "2026-10-26"))
        upstream.assert_not_called()

    def test_segment_daily_preloads_ma250_before_the_local_window(self):
        dates = pd.bdate_range("2020-01-02", periods=1600)
        closes = pd.Series(range(1, len(dates) + 1), index=dates, dtype=float)
        frame = pd.DataFrame(dict(open=closes, high=closes + 1, low=closes - 1,
                                  close=closes, volume=100, amount=closes * 100))
        local = frame.tail(kline.DAILY_COUNT)
        target = local.index[100].date().isoformat()

        def provider(symbol, period, count, adjust, end_time):
            self.assertEqual((symbol, period, adjust), ("600002.SH", "1d", "hfq"))
            end = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").tz_localize(None)
            return frame.loc[:end].tail(min(count, 101))  # 模拟上游返回短页。

        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "fetch_kline_ex", return_value=(local, "stock", "alphafeed")), \
             patch.object(kline, "peek_instrument_meta", return_value={"listing_date": "2020-01-02"}), \
             patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
            response = self.segment_request("1w", "1d", target, target, exact=True, adjust="hfq")
            self.assertEqual(response.status_code, 200, response.get_json())
            data = response.get_json()
            self.assertEqual(data["segment_window"], {"first": target, "last": target}, data)
            self.assertEqual(data["rows"][0][0], local.index[0].date().isoformat())
            self.assertEqual(upstream.call_count, 3)
            seed = data["warmup_closes"]
            self.assertEqual(seed, closes.iloc[-len(local) - 249:-len(local)].tolist())
            index = data["fields"].index("close")
            through_target = seed + [row[index] for row in data["rows"] if row[0] <= target]
            self.assertEqual(sum(through_target[-250:]) / 250, closes.loc[:target].tail(250).mean())

            recent = local.index[600].date().isoformat()
            response = self.segment_request("1w", "1d", recent, recent, exact=True, adjust="hfq")
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(len(response.get_json()["warmup_closes"]), 249)
            self.assertEqual(upstream.call_count, 3)

            upstream.side_effect = None
            upstream.return_value = frame.loc[:local.index[0]].tail(250) * 2
            response = self.segment_request("1w", "1d", target, target, exact=True, adjust="hfq")
            self.assertEqual(response.status_code, 200, response.get_json())
            mismatched = response.get_json()
            self.assertEqual(mismatched["warmup_closes"], [])
            self.assertEqual([(row[0], row[index]) for row in mismatched["rows"]],
                             [(row[0], row[index]) for row in data["rows"]])

    def test_segment_week_with_truncated_daily_cache_fetches_missing_sessions(self):
        dates = pd.bdate_range("2026-11-09", "2026-11-30")
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        partial = frame.loc[:"2026-11-23"]
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "fetch_kline_ex", return_value=(partial, "ETF", "daily_chart")), \
             patch.object(kline, "peek_instrument_meta", return_value={"listing_date": "2026-11-09"}), \
             patch.object(kline, "fetch_af_history", side_effect=[partial, frame]) as upstream:
            args = ("1w", "1d", "2026-11-20", "2026-11-27", "510300.SH")
            self.assertEqual(self.segment_request(*args).status_code, 404)
            response = self.segment_request(*args)
        self.assertGreater(upstream.call_count, 0)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["segment_window"], {"first": "2026-11-16", "last": "2026-11-27"})
        self.assertEqual(response.get_json()["meta"]["deferred"], ["premium"])

    def test_segment_minute_paging_and_retention_boundary(self):
        now = datetime(2026, 12, 2, 16)
        index = pd.DatetimeIndex([
            day + pd.Timedelta(hours=h, minutes=m)
            for day in pd.bdate_range("2025-12-01", "2026-12-02")
            for h, minutes in ((9, [35, 40, 45, 50, 55]), (10, range(0, 60, 5)), (11, range(0, 31, 5)),
                               (13, range(5, 60, 5)), (14, range(0, 60, 5)), (15, [0]))
            for m in minutes
        ])
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=index)

        def provider(symbol, period, count, adjust, end_time, *, minute_symbol):
            self.assertEqual((symbol, period, count, adjust, minute_symbol), ("600002.SH", "5m", 5000, "forward", True))
            local_end = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").tz_localize(None)
            return frame.loc[:local_end].tail(count)

        with patch.object(kline.market_hours, "now", return_value=now), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
            too_old = self.segment_request("30m", "5m", "2025-12-01 10:00", "2026-12-02 13:30")
            self.assertEqual(too_old.status_code, 422)
            self.assertIn("365", too_old.get_json()["error"])
            upstream.assert_not_called()
            response = self.segment_request("30m", "5m", "2025-12-02 10:00", "2026-12-02 13:30")
        self.assertEqual(response.status_code, 200, response.get_json().get("error"))
        self.assertEqual(response.get_json()["segment_window"],
                         {"first": "2025-12-02 09:35", "last": "2026-12-02 13:30"})
        self.assertGreater(upstream.call_count, 1)
        dates = [row[0] for row in response.get_json()["rows"]]
        self.assertGreater(len(dates), 5000)
        self.assertEqual(dates, sorted(set(dates)))
        self.assertEqual(dates[dates.index("2026-12-02 11:30") + 1], "2026-12-02 13:05")

    def test_segment_daily_to_minute_requires_both_days_and_reports_rate_limit(self):
        dates = pd.to_datetime([f"{day} {hhmm}" for day in ("2026-10-08", "2026-10-09")
                                for hhmm in ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")])
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        missing_edges = frame.iloc[3:-3]
        missing_inside_day = frame.drop(pd.Timestamp("2026-10-09 11:00"))
        busy = kline.kline_source.SourceBusy()
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=[
                 frame, None, missing_edges, None, missing_inside_day, None, busy,
             ]):
            args = ("1d", "30m", "2026-10-08", "2026-10-09")
            response = self.segment_request(*args)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["segment_window"],
                             {"first": "2026-10-08 10:00", "last": "2026-10-09 15:00"})
            self.assertEqual(self.segment_request(*args).status_code, 404)
            self.assertEqual(self.segment_request(*args).status_code, 404)
            self.assertEqual(self.segment_request(*args).status_code, 429)

    def test_moved_rectangle_uses_exact_minute_endpoints(self):
        stamps = ["2026-10-08 " + time for time in ("10:00", "10:30", "11:00", "11:30", "13:30")]
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.),
                             index=pd.to_datetime(stamps))
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "_segment_history", side_effect=[frame, frame.iloc[:-2]]):
            response = self.segment_request("1d", "30m", stamps[1], stamps[3], exact=True)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["segment_window"], {"first": stamps[1], "last": stamps[3]})
            self.assertEqual(self.segment_request("1d", "30m", stamps[1], stamps[3], exact=True).status_code, 404)

    def test_segment_daily_to_minute_serializes_both_paging_flags_with_context(self):
        times = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")
        dates = pd.to_datetime([f"{day.date()} {close}" for day in pd.bdate_range("2026-06-01", "2026-11-30")
                                for close in times])
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)

        def provider(symbol, period, count, adjust, end_time, *, minute_symbol):
            local_end = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").tz_localize(None)
            return frame.loc[:local_end].tail(count)

        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=provider):
            response = self.segment_request("1d", "30m", "2026-07-06", "2026-10-12", "588200.SH")
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()
        self.assertEqual(data["segment_window"], {"first": "2026-07-06 10:00", "last": "2026-10-12 15:00"})
        self.assertIs(data["segment_more"]["before"], True)
        self.assertIs(data["segment_more"]["after"], True)
        self.assertLess(data["rows"][0][0], data["segment_window"]["first"])
        self.assertGreater(data["rows"][-1][0], data["segment_window"]["last"])

    def test_segment_minute_requires_all_sub_bars_in_both_endpoint_bars(self):
        dates = pd.date_range("2026-10-08 09:35", "2026-10-08 10:30", freq="5min")
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "fetch_af_history", side_effect=[frame.iloc[1:], None, frame.drop(dates[-2]), None]):
            args = ("30m", "5m", "2026-10-08 10:00", "2026-10-08 10:30")
            self.assertEqual(self.segment_request(*args).status_code, 404)
            self.assertEqual(self.segment_request(*args).status_code, 404)

    def test_segment_five_minute_to_one_minute_uses_complete_endpoint_bars(self):
        dates = pd.date_range("2026-10-08 11:25", "2026-10-08 11:30", freq="min").append(
            pd.date_range("2026-10-08 13:01", "2026-10-08 13:06", freq="min"))
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        args = ("5m", "1m", "2026-10-08 11:30", "2026-10-08 13:05")
        missing = frame.drop(pd.Timestamp("2026-10-08 13:03"))
        pages = [frame, None, missing, None, frame, None, kline.kline_source.SourceBusy()]
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=pages) as upstream:
            expired = self.segment_request("5m", "1m", "2025-12-01 11:30", args[3])
            self.assertEqual(expired.status_code, 422)
            self.assertIn("365 天", expired.get_json()["error"])
            upstream.assert_not_called()
            response = self.segment_request(*args)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["segment_window"],
                             {"first": "2026-10-08 11:26", "last": "2026-10-08 13:05"})
            stamps = [row[0] for row in response.get_json()["rows"]]
            self.assertEqual(stamps, dates.strftime("%Y-%m-%d %H:%M").tolist())
            incomplete = self.segment_request(*args)
            self.assertEqual(incomplete.status_code, 404)
            self.assertIn("未覆盖线段的两端", incomplete.get_json()["error"])
            response = self.segment_request("5m", "1m", "2026-10-08 11:27", "2026-10-08 13:03", exact=True)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["segment_window"],
                             {"first": "2026-10-08 11:27", "last": "2026-10-08 13:03"})
            busy = self.segment_request(*args)
            self.assertEqual(busy.status_code, 429)
            self.assertIn("额度暂忙", busy.get_json()["error"])
            for call in upstream.call_args_list:
                self.assertEqual(call.args[:4], ("600002.SH", "1m", 5000, "forward"))
                self.assertEqual(call.kwargs, {"minute_symbol": True})

    def test_segment_daily_to_minute_uses_us_early_close(self):
        dates = pd.date_range("2026-11-27 10:00", "2026-11-27 13:00", freq="30min")
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        args = ("1d", "30m", "2026-11-27", "2026-11-27", "AAPL")
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 11, 28, 1)), \
             patch.object(kline, "fetch_af_history") as upstream:
            self.assertEqual(self.segment_request(*args).status_code, 422)
            upstream.assert_not_called()
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2)), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "fetch_af_history", side_effect=[frame, None]):
            response = self.segment_request(*args)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["segment_window"],
                         {"first": "2026-11-27 10:00", "last": "2026-11-27 13:00"})

    def test_segment_etf_premium_uses_its_own_dated_unadjusted_prices(self):
        query = {"symbol": "510300.SH", "period": "1d", "count": 2, "from": "2020-01-02", "to": "2020-01-03"}
        dates = pd.to_datetime(["2020-01-02", "2020-01-03"])
        raw = pd.DataFrame({"close": [2.5, 2.0]}, index=dates)
        nav = pd.DataFrame({"nav": [2., 2.]}, index=dates)
        window = (date(2020, 1, 2), date(2020, 1, 3))
        with self.app.test_request_context("/api/kline/deferred", query_string=query), \
             patch.object(kline.premium, "get", return_value={"ready": False}) as get:
            self.assertEqual(kline.kline_deferred().status_code, 200)
        get.assert_called_once_with("510300.SH", "1d", 2, window=window)
        with patch.object(market, "fetch_af_history", return_value=raw) as history, \
             patch.object(market, "_fetch_etf_nav", return_value=nav), \
             patch.object(market, "_fetch_af_kline") as latest:
            data = kline.premium.compute_premium("510300.SH", "1d", 2, window=window)
        self.assertEqual(data["dates"], ["2020-01-02", "2020-01-03"])
        self.assertEqual(data["values"], [25., 0.])
        self.assertEqual(history.call_args.args[:4], ("510300.SH", "1d", 2, "none"))
        end_ms = history.call_args.args[4]
        self.assertEqual(pd.Timestamp(end_ms, unit="ms", tz="Asia/Shanghai").date(), window[1])
        latest.assert_not_called()

    def test_segment_minute_source_uses_shared_symbol_budget(self):
        sdk = Mock()
        sdk.klines.get.return_value = pd.DataFrame({
            "trade_time": ["2026-10-08 09:35"], "open": [10.], "high": [12.], "low": [9.], "close": [11.],
        })
        with patch.object(market, "get_af", return_value=sdk), \
             patch.object(market.af_limits, "shared_endpoint_budget") as budget:
            budget.return_value.try_acquire.return_value = True
            history = market.fetch_af_history("600002.SH", "5m", 5000, "forward", 1234, minute_symbol=True)
            budget.assert_called_once_with("kline_minute_symbol")
            budget.return_value.try_acquire.return_value = False
            with self.assertRaises(kline.kline_source.SourceBusy):
                market.fetch_af_history("600002.SH", "5m", 5000, "forward", 1234, minute_symbol=True)
        self.assertEqual(market.af_limits.bucket_rate("kline_minute_symbol"), 54)
        self.assertEqual(len(history), 1)
        sdk.klines.get.assert_called_once_with("600002.SH", period="5m", count=5000, adjust="forward",
                                               end_time=1234, to_dataframe=True)
        sdk.klines.batch.assert_not_called()

    def test_midday_snapshot_repairs_daily_and_aggregate_charts(self):
        day, symbol = "2026-12-02", "600900.SH"
        morning_end = datetime.fromisoformat(day + " 11:30:01").replace(tzinfo=quote_snapshots.CST)
        row = {"symbol": symbol, "timestamp": morning_end.timestamp(), "last_price": 11,
               "prev_close": 10, "open": 10, "high": 12, "low": 9, "volume": 500}
        client = Mock()
        client.quotes.get.return_value = [row]
        worker = quote_snapshots.SnapshotWorker(client)
        daily = pd.DataFrame({"open": 10., "high": 11., "low": 9., "close": 10.,
                              "volume": 100, "amount": 1000.},
                             index=pd.bdate_range(end="2026-12-01", periods=220))

        def full(period):
            with self.app.test_request_context(f"/api/kline?symbol={symbol}&period={period}&format=rows"):
                return kline.kline().get_json()

        with patch("market_hours.now", return_value=datetime.fromisoformat(day + " 12:00")), \
             patch.object(quote_snapshots, "current", return_value=worker), \
             patch.object(worker.budget, "acquire", return_value=True), \
             patch.object(market, "fetch_quotes", return_value={}), \
             patch.object(market, "_lookup_name", return_value="长江电力"), \
             patch("daily_chart_store.daily_frame", side_effect=lambda *a, **kw: daily.copy()), \
             patch("daily_chart_store.observe_alignment"), \
             patch.object(kline, "_is_etf", return_value=False), \
             patch.object(kline, "_is_index_symbol", return_value=False), \
             patch.object(kline, "kline_cache_long", market.TTLCache()), \
             patch.object(kline, "_tail_cache", market.TTLCache(ttl_seconds=60)):
            periods = (("1d", kline.DAILY_COUNT), ("1w", 200), ("1M", 200))
            for period, count in periods:
                self.assertEqual(full(period)["rows"][-1][0], "2026-12-01")
                self.assertEqual(kline.build_kline_tail(symbol, period, count, "forward")["bars"][-1]["date"],
                                 "2026-12-01")

            worker.morning_latest["CN_ETF"] = morning_end
            worker._recover_midday(day)
            worker._recover_midday(day)
            client.quotes.get.assert_called_once_with(universes="CN_Stock", to_dataframe=False)
            self.assertEqual(worker.midday_keys["CN_Stock"], day)
            for period, count in periods:
                with self.subTest(period=period):
                    chart = full(period)
                    tail = kline.build_kline_tail(symbol, period, count, "forward")["bars"][-1]
                    self.assertEqual(chart["rows"][-1][0], day)
                    self.assertEqual(tail["date"], day)
                    self.assertEqual(tail["close"], 11)

            # 同一天的周/月末柱已存在。收盘确认须覆盖午休时缓存的聚合价和量。
            with patch("market_hours.now", return_value=datetime.fromisoformat(day + " 15:05")):
                entry = worker.pools["CN_Stock"][symbol]
                worker.pools["CN_Stock"][symbol] = {
                    **entry, "quote_status": "close_confirmed", "_revision": entry["_revision"] + 1,
                    "timestamp": datetime.fromisoformat(day + " 15:00").replace(tzinfo=quote_snapshots.CST).timestamp(),
                    "last_price": 12, "volume": 900,
                }
                for period, count in periods:
                    with self.subTest(period=period):
                        result = kline.build_kline_tail(symbol, period, count, "forward")
                        tail = result["bars"][-1]
                        self.assertEqual(tail["date"], day)
                        self.assertEqual(tail["close"], 12)
                        self.assertEqual(result["meta"]["today_quote_revision"], entry["_revision"] + 1)

    def test_intraday_delta_revises_older_minutes_and_resets_across_days(self):
        def get(day, bars, since=""):
            with self.app.test_request_context(f"/?since={since}"):
                return kline._intraday_response("000792.SZ", "1m", 240, day, bars,
                                                is_index=False, is_etf=False).get_json()

        base = get("2026-11-23", [{"time": "09:31", "close": 10}, {"time": "09:32", "close": 11}])
        fixed = [{"time": "09:31", "close": 11}, {"time": "09:32", "close": 11}]
        result = get("2026-11-23", fixed, base["version"])
        self.assertTrue(result["delta"])
        self.assertEqual(result["rows"], [["09:31", 11]])
        self.assertEqual(get("2026-11-23", fixed, result["version"])["rows"], [])
        self.assertFalse(get("2026-11-23", fixed[1:], result["version"])["delta"])
        self.assertFalse(get("2026-11-24", fixed, result["version"])["delta"])

    def test_chart_rows_keep_precision_and_history_window(self):
        frame = pd.DataFrame({"open": 8., "high": 11., "low": 7., "close": 9.,
                              "volume": 10000, "amount": 90000.},
                             index=pd.date_range("2022-01-01", periods=1006))

        def request(query):
            with self.app.test_request_context("/?symbol=000792.SZ&count=1006" + query):
                return kline.kline()

        with patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "test")), \
             patch.object(kline, "_attach_quote"), patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline, "_is_index_symbol", return_value=False), \
             patch.object(kline.market_hours, "is_trading_day", return_value=True):
            old = request("")
            packed = request("&format=rows&limit=300&warmup=249")
            data = packed.get_json()
            older = request("&format=rows&warmup=249&before=" + data["rows"][0][0]).get_json()
        self.assertTrue(data["has_more"])
        self.assertFalse(older["has_more"])
        self.assertEqual(len(data["rows"]), 300)
        self.assertEqual(data["warmup_closes"], [9.] * 249)
        self.assertEqual(older["warmup_closes"], [])
        rows = [dict(zip(data["fields"], r)) for r in older["rows"] + data["rows"]]
        legacy = old.get_json()["klines"]
        self.assertEqual(len(rows), len(legacy))
        for bar, original in zip(rows, legacy):
            for field, value in original.items():
                if field in kline._CHART_INDICATORS and value is not None:
                    self.assertLessEqual(abs(value - bar[field]), 0.00000051, field)
                else:
                    self.assertEqual(bar[field], value, field)
        self.assertLess(len(gzip.compress(packed.data)), len(gzip.compress(old.data)) * .35)

    def test_long_chart_history_crosses_local_boundary_and_replaces_partial_period(self):
        daily = pd.DataFrame({"open": 8., "high": 11., "low": 7., "close": 9.,
                              "volume": 10000, "amount": 90000.},
                             index=pd.bdate_range("2019-01-01", periods=930))
        from daily_chart_store import resample_bars

        def get(period, query="", history="1"):
            with self.app.test_request_context(
                    f"/?symbol=300413.SZ&period={period}&format=rows&history={history}&warmup=249{query}"):
                return kline.kline()

        for period in ("1d", "1w", "1M"):
            with self.subTest(period=period):
                full = daily if period == "1d" else resample_bars(daily, period)
                local = daily.iloc[707:]
                if period != "1d":
                    local = resample_bars(local, period)
                cursor = local.index[0]

                def provider(symbol, period, count, adjust, end_time):
                    day = pd.Timestamp(end_time, unit="ms", tz="Asia/Shanghai").date()
                    return full.loc[:str(day)].tail(count)

                with patch.object(kline, "fetch_kline_ex", return_value=(local, "stock", "daily_chart")), \
                     patch.object(kline, "_attach_quote"), patch.object(kline, "peek_instrument_meta", return_value=None), \
                     patch.object(kline, "_is_index_symbol", return_value=False), \
                     patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
                    first = get(period, "&limit=300").get_json()
                    self.assertTrue(first["has_more"])
                    self.assertTrue(first["history_remote"])
                    upstream.assert_not_called()
                    query = f"&before={cursor.date()}&limit=1000&anchor_close=9"
                    page = get(period, query, history="remote").get_json()
                    self.assertEqual(page["rows"][-1][0], full.loc[:cursor].index[-2].date().isoformat())
                    self.assertLessEqual(len(page["rows"]), 300)
                    if period != "1d":
                        anchor = dict(zip(page["fields"], page["anchor_row"]))
                        self.assertEqual(anchor["date"], cursor.date().isoformat())
                        self.assertEqual(anchor["volume"], full.loc[cursor, "volume"])
                        self.assertGreater(anchor["volume"], local.loc[cursor, "volume"])
                    self.assertTrue(page["has_more"])
                    end = get(period, f"&before={full.index[0].date()}&anchor_close=9").get_json()
                    self.assertFalse(end["has_more"])
                    self.assertEqual(end["history_end"], full.index[0].date().isoformat())
                    self.assertEqual(len(end["rows"]), 0)

    def test_history_failed_requests_can_retry_and_success_is_cached(self):
        frame = pd.DataFrame({"open": 8., "high": 11., "low": 7., "close": 9.,
                              "volume": 10000, "amount": 90000.},
                             index=pd.bdate_range("2021-01-01", periods=3))
        with patch.object(kline, "fetch_af_history", side_effect=[None, frame, frame]) as upstream, \
             patch.object(kline, "_listing_day", return_value=None), \
             self.app.test_request_context("/"):
            args = ("TEST.SZ", "1d", "forward", frame.index[-1].date())
            self.assertEqual(kline._history_response(*args, 9., 41, 0).status_code, 503)
            self.assertEqual(kline._history_response(*args, 5., 41, 0).status_code, 503)
            for _ in range(2):
                result = kline._history_response(*args, 9., 41, 0)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(len(result.get_json()["rows"]), 2)
            self.assertEqual(upstream.call_count, 3)

    def test_minute_history_pages_through_retention_and_short_pages(self):
        now = datetime(2026, 12, 3, 8)
        sessions = pd.bdate_range("2025-11-24", "2026-12-02")
        floor = pd.Timestamp("2025-12-02")
        fmt = "%Y-%m-%d %H:%M"
        for period in kline.MINUTE_PERIODS:
            with self.subTest(period=period):
                step = int(period[:-1])
                days = sessions if step == 1 else sessions[-3:]
                dates = pd.DatetimeIndex([day + pd.Timedelta(minutes=570 + offset)
                                          for day in days for offset in range(step, 391, step)])
                frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100), index=dates)
                pages = []

                def provider(symbol, target, count, adjust, end_time, *, minute_symbol):
                    self.assertEqual((symbol, target, adjust, minute_symbol), ("AAPL", period, "forward", True))
                    self.assertEqual(count, 5000)
                    end = pd.Timestamp(end_time, unit="ms", tz="America/New_York").tz_localize(None)
                    return frame.loc[:end].tail(4000)

                def get(cursor, close=11):
                    with self.app.test_request_context("/api/kline", query_string={
                        "symbol": "AAPL", "period": period, "history": "remote", "format": "rows",
                        "before": cursor, "limit": 9999, "anchor_close": close,
                    }):
                        return kline.kline()

                with patch.object(kline.market_hours, "now", return_value=now), \
                     patch.object(kline, "_history_cache", market.TTLCache()), \
                     patch.object(kline, "fetch_af_history", side_effect=provider) as upstream:
                    cursor = dates[-1].strftime(fmt)
                    self.assertEqual(get(cursor, 99).status_code, 503)
                    while True:
                        response = get(cursor)
                        self.assertEqual(response.status_code, 200, response.get_json())
                        page = response.get_json()
                        if page["rows"]:
                            pages.append([row[0] for row in page["rows"]])
                            cursor = pages[-1][0]
                        if not page["has_more"]:
                            self.assertEqual(page["history_end"], cursor)
                            break
                    self.assertGreater(upstream.call_count, 2)
                expected = dates[(dates >= floor) & (dates < dates[-1])].strftime(fmt).tolist()
                self.assertEqual([stamp for page in reversed(pages) for stamp in page], expected)
                if step == 1:
                    self.assertGreater(len(expected), 80000)

    def test_raw_minute_history_preserves_warmup_and_exchange_metadata(self):
        days = pd.bdate_range(end="2026-10-21", periods=13)
        dates = pd.DatetimeIndex([day + pd.Timedelta(minutes=570 + i)
                                  for day in days for i in range(1, 391)])[-5000:]
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11.,
                                  volume=range(len(dates)), amount=1100.), index=dates)
        cursor = dates[-1].strftime("%Y-%m-%d %H:%M")
        query = dict(symbol="AAPL", period="1m", format="rows", history="full",
                     before=cursor, raw="1", verify="client")
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 10, 22, 8)), \
             patch.object(kline, "fetch_af_history", return_value=frame) as upstream, \
             patch.object(kline, "compute_all_indicators") as indicators, \
             self.app.test_request_context("/api/kline", query_string=query):
            response = kline.kline()
        self.assertEqual(response.status_code, 200, response.get_json())
        indicators.assert_not_called()
        upstream.assert_called_once_with("AAPL", "1m", 5000, "forward",
                                         int(dates[-1].tz_localize("America/New_York").timestamp() * 1000),
                                         minute_symbol=True)
        page = response.get_json()
        self.assertEqual(page["fields"], ["date", "open", "high", "low", "close", "volume", "amount"])
        self.assertEqual(len(page["rows"]), 4750)
        self.assertEqual(page["rows"][0], [dates[249].strftime("%Y-%m-%d %H:%M"), 10, 12, 9, 11, 249, 1100])
        self.assertEqual(page["rows"][-1][0], dates[-2].strftime("%Y-%m-%d %H:%M"))
        self.assertEqual(page["history_warmup"], [[10, 12, 9, 11, i] for i in range(249)])
        self.assertEqual(page["warmup_closes"], [11] * 249)
        self.assertEqual((page["anchor_time"], page["anchor_close"]), (cursor, 11))
        self.assertTrue(page["has_more"])
        self.assertEqual(page["timestamp_phase"], "end")
        self.assertEqual(page["timestamp_phases"]["2026-10-21"], "end")
        self.assertEqual(page["trading_sessions"]["2026-10-21"], [[570, 960]])
        timing = response.headers["Server-Timing"]
        for phase in ("fetch", "serialize", "json", "app"):
            self.assertIn(phase + ";dur=", timing)
        self.assertNotIn("indicators;dur=", timing)

        # 切回同一张分钟图复用常用的精简窗口。整段大页不留在进程内。
        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 10, 22, 8)), \
             patch.object(kline, "_history_cache", market.TTLCache()), \
             patch.object(kline, "fetch_af_history", return_value=frame) as upstream:
            for size in (900, 900, 4750, 4750):
                with self.app.test_request_context("/api/kline", query_string={**query, "limit": size}):
                    self.assertEqual(len(kline.kline().get_json()["rows"]), size)
            self.assertEqual(upstream.call_count, 3)

    def test_minute_history_coalesces_and_caches_only_same_fields(self):
        dates = pd.date_range("2026-12-02 09:31", periods=60, freq="min")
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.), index=dates)
        started, release = Event(), Event()

        def provider(*args, **kwargs):
            if not started.is_set():
                started.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("expected a second raw reader")
            return frame

        class ReleaseOnJoin(Future):
            def result(self, timeout=None):
                if not self.done():
                    release.set()
                return super().result(timeout)

        def get(**options):
            query = dict(symbol="588200.SH", period="1m", format="rows", history="remote",
                         before="2026-12-02 10:30", anchor_close=11, limit=40)
            with self.app.test_request_context("/api/kline", query_string={**query, **options}):
                return kline.kline()

        with patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 17)), \
             patch.object(kline, "_history_cache", market.TTLCache()), \
             patch.object(kline, "fetch_af_history", side_effect=provider) as upstream, \
             patch.object(kline, "Future", ReleaseOnJoin), ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(get, raw=1)
            try:
                self.assertTrue(started.wait(timeout=5))
                regular = get()
                joined = get(raw=1, history="1")
            finally:
                release.set()
            raw = first.result()
            cached = get(raw=1)
            self.assertEqual(get().get_json(), regular.get_json())
            self.assertEqual(upstream.call_count, 2)
        self.assertIn("macd_hist", regular.get_json()["fields"])
        self.assertNotIn("macd_hist", raw.get_json()["fields"])
        self.assertEqual(raw.get_json(), joined.get_json())
        self.assertEqual(raw.get_json(), cached.get_json())
        self.assertIn("indicators;dur=", regular.headers["Server-Timing"])
        self.assertIn("coalesced_wait;dur=", joined.headers["Server-Timing"])
        self.assertNotIn("fetch;dur=", joined.headers["Server-Timing"])
        self.assertNotIn("fetch;dur=", cached.headers["Server-Timing"])
        self.assertIn("json;dur=", cached.headers["Server-Timing"])

    def test_minute_history_busy_is_retryable(self):
        with patch.object(kline, "fetch_af_history", side_effect=market.kline_source.SourceBusy("test")), \
             patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 17)), \
             self.app.test_request_context("/api/kline?symbol=600002.SH&period=15m&format=rows"
                                           "&history=1&before=2026-12-02+15:00&anchor_close=9"):
            self.assertEqual(kline.kline().status_code, 429)

    def test_minute_overview_fills_only_the_recent_window(self):
        dates = pd.date_range("2026-12-02 09:35", periods=60, freq="5min")
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100), index=dates)
        cursor = dates[45].strftime("%Y-%m-%d %H:%M")
        with patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "test")), \
             patch.object(kline, "fetch_af_history") as upstream, patch.object(kline, "_attach_quote"), \
             patch.object(kline, "peek_instrument_meta", return_value=None), \
             patch.object(kline.market_hours, "now", return_value=datetime(2026, 12, 2, 17)), \
             self.app.test_request_context("/api/kline", query_string={
                 "symbol": "600003.SH", "period": "5m", "history": "local", "format": "rows",
                 "before": cursor, "limit": 1500, "anchor_close": 11,
             }):
            page = kline.kline().get_json()
        upstream.assert_not_called()
        self.assertTrue(page["history_extended"])
        self.assertTrue(page["has_more"])
        self.assertEqual(page["minute_recent_start"], dates[0].strftime("%Y-%m-%d %H:%M"))
        self.assertEqual([row[0] for row in page["rows"]], dates[:45].strftime("%Y-%m-%d %H:%M").tolist())

    def test_local_history_cache_validates_each_anchor_close(self):
        frame = pd.DataFrame({"open": 8., "high": 11., "low": 7., "close": 9.,
                              "volume": 10000, "amount": 90000.},
                             index=pd.date_range("2024-01-05", periods=12, freq="W-FRI"))

        def get(close):
            with self.app.test_request_context(
                    f"/?symbol=300413.SZ&period=1w&format=rows&history=1"
                    f"&before={frame.index[7].date()}&limit=4&warmup=3&anchor_close={close}"):
                return kline.kline()

        with patch.object(kline, "kline_cache_long", market.TTLCache()), \
             patch.object(kline, "fetch_kline_ex", return_value=(frame, "stock", "daily_chart")) as source, \
             patch.object(kline, "_is_index_symbol", return_value=False), \
             patch.object(kline, "_attach_quote"), patch.object(kline, "_is_etf", return_value=False), \
             patch.object(kline, "peek_instrument_meta", return_value=None):
            self.assertFalse(get(9).get_json()["meta"]["cached"])
            self.assertTrue(get(9).get_json()["meta"]["cached"])
            self.assertEqual(get(31).status_code, 503)
            self.assertEqual(source.call_count, 2)

            with self.app.test_request_context(
                    f"/?symbol=300413.SZ&period=1w&format=rows&history=1&verify=client"
                    f"&before={frame.index[7].date()}&limit=4&warmup=3"):
                page = kline.kline().get_json()
            self.assertEqual(page["anchor_time"], str(frame.index[7].date()))
            self.assertEqual(page["anchor_close"], 9)
            self.assertEqual(len(page["rows"]), 4)

    def test_chart_transport_shortens_values_and_preserves_crossings(self):
        bar = {"date": "2026-11-25", "open": 12.300000190734863, "close": 12.3000001,
               "volume": 100, "amount": 12.300000190734863, "impulse": -1,
               "rsi6": 52.123456789, "rsi12": None,
               "ma5": 12.30000049, "ma20": 12.30000041,
               "macd_dif": 0.01500041, "macd_dea": 0.01500049, "macd_hist": -0.00000016}
        sent = kline.compact_chart_tail({"bars": [bar]})["bars"][0]
        self.assertEqual(sent["open"], 12.3)
        self.assertEqual(struct.pack("<f", sent["open"]), struct.pack("<f", bar["open"]))
        self.assertEqual(sent["rsi6"], 52.123457)
        for field in ("close", "volume", "amount", "impulse", "rsi12"):
            self.assertEqual(sent[field], bar[field])
        self.assertGreater(sent["ma5"], sent["ma20"])
        self.assertLess(sent["macd_dif"], sent["macd_dea"])
        self.assertLess(sent["macd_hist"], 0)
        self.assertEqual(bar["open"], 12.300000190734863)
        self.assertEqual(bar["rsi6"], 52.123456789)

    def test_trade_chart_view_projects_batch_legs_and_preserves_user_scope(self):
        original_db = trades._db_path
        with tempfile.TemporaryDirectory() as path:
            try:
                trades.init_db(Path(path) / "trades.db")
                trades.create_user("chart_user", "pass12345")
                trades.create_user("another_user", "pass12345")
                ids = {user["username"]: user["id"] for user in trades.list_users()}
                with closing(trades.get_conn()) as conn, conn:
                    cursor = conn.execute(
                        "INSERT INTO trades(user_id,symbol,name,type,status,entry_date,entry_price,quantity,entry_reason,created_at,updated_at) "
                        "VALUES (?, '000792.SZ', 'stock', 'batch', 'open', '2026-11-23', 9, 100, '', 'now', 'now')",
                        (ids["chart_user"],),
                    )
                    trades._insert_legs(conn, cursor.lastrowid, [{"side": "buy", "price": 9,
                                                                 "quantity": 100, "date": "2026-11-23",
                                                                 "time": "10:03:27", "note": "private"}])
                filters = {"symbol": "000792.SZ"}
                with patch.object(trades, "_trade_metrics", side_effect=AssertionError("chart should skip fees")):
                    rows, total = trades.list_trades(ids["chart_user"], filters, chart=True)
                    self.assertEqual(trades.list_trades(ids["another_user"], filters, chart=True), ([], 0))
                self.assertEqual(total, 1)
                self.assertEqual(rows[0]["cost_price"], 9)
                self.assertEqual(rows[0]["legs"], [{"side": "buy", "price": 9, "quantity": 100,
                                                   "date": "2026-11-23", "time": "10:03:27"}])
            finally:
                trades._db_path = original_db

    def test_chart_pledge_cache_recovers_without_blocking_core(self):
        pledge = {"000792": {"ratio": 7.5}}
        request = "/?symbol=000792.SZ&core=1&view=chart"
        with self.app.test_request_context(request), \
             patch.object(market_api, "fetch_stock_info", return_value={}), \
             patch.multiple(market, _pledge_cache={}, _pledge_ts=0), \
             patch.object(market, "_refresh_pledge_async") as refresh:
            self.assertNotIn("pledge_ratio", market_api.stock_info().get_json())
            refresh.assert_called_once_with(on_read=True)
            market._pledge_cache = pledge
            self.assertEqual(market_api.stock_info().get_json()["pledge_ratio"], 7.5)
            self.assertEqual(refresh.call_count, 2)

    def test_trade_chart_sends_exchange_sessions_for_timed_fills_only(self):
        from api import trades as trade_api
        records = [{"type": "simple", "entry_date": "2026-11-27", "entry_time": "12:59:05"},
                   {"type": "batch", "legs": [{"date": "2026-11-25", "time": "10:05"},
                                               {"date": "2026-11-24", "time": None}]}]
        with self.app.test_request_context("/api/trades?symbol=AAPL&view=chart"), \
             patch.object(trade_api, "_require_user", return_value={"id": 2}), \
             patch.object(trades, "list_trades", return_value=(records, 2)):
            self.assertEqual(trade_api.trades_list().get_json()["trade_sessions"], {
                "2026-11-25": [["09:30", "16:00"]], "2026-11-27": [["09:30", "13:00"]],
            })

    def test_off_session_quote_recheck_reads_cache_only(self):
        symbol = "000792.SZ"
        with self.app.test_request_context(f"/?symbols={symbol}&cache_only=1"), \
             patch.object(quote_snapshots, "current", return_value=None), \
             patch.object(market, "_quote_cache_lookup", return_value={"last_price": 10}), \
             patch.object(market_api, "fetch_quotes") as fetch:
            self.assertEqual(market_api.quotes().get_json()[symbol]["last_price"], 10)
            fetch.assert_not_called()


class SnapshotWorkerTest(unittest.TestCase):
    def test_new_receipt_for_previous_day_still_needs_live_fallback(self):
        now = datetime(2026, 11, 25, 10)
        symbol = "000792.SZ"
        worker = quote_snapshots.SnapshotWorker(Mock())
        worker.pools["CN_Stock"][symbol] = {
            "quote_trade_date": "2026-11-24", "quote_status": "close_confirmed",
            "snapshot_received_at": now.replace(tzinfo=quote_snapshots.CST).timestamp(),
        }
        quote, refresh = worker.lookup(symbol, now)
        self.assertEqual(quote["quote_status"], "last_quote")
        self.assertTrue(refresh)

    def test_midday_recovers_only_pool_without_recent_morning_data(self):
        worker = quote_snapshots.SnapshotWorker(Mock())
        day = "2026-11-25"
        symbol = "000792.SZ"
        cst = quote_snapshots.CST
        worker.morning_latest["CN_Stock"] = datetime(2026, 11, 25, 11, tzinfo=cst)
        worker.morning_latest["CN_ETF"] = datetime(2026, 11, 25, 11, 30, tzinfo=cst)
        worker.pools["CN_Stock"][symbol] = {
            "quote_trade_date": day, "quote_status": "live",
            "timestamp": datetime(2026, 11, 25, 9, 20, tzinfo=cst).timestamp(),
            "snapshot_received_at": datetime(2026, 11, 25, 9, 20, tzinfo=cst).timestamp(),
        }
        with patch.object(worker, "_fetch", return_value=True) as fetch:
            worker._recover_midday(day)
            worker._recover_midday(day)
        fetch.assert_called_once_with("CN_Stock", day, require_today=True)
        for stamp, status in (("09:20:00", "last_quote"), ("11:30:59", "midday"), ("11:31:00", "last_quote")):
            with self.subTest(stamp=stamp):
                worker.pools["CN_Stock"][symbol]["timestamp"] = datetime.fromisoformat(
                    f"{day} {stamp}").replace(tzinfo=cst).timestamp()
                quote, _ = worker.lookup(symbol, datetime(2026, 11, 25, 12))
                self.assertEqual(quote["quote_status"], status)

    def test_confirmed_close_accepts_same_timestamp_correction_and_persists(self):
        day = "2026-11-25"
        symbol = "000792.SZ"
        cst = quote_snapshots.CST
        row = {"symbol": symbol, "timestamp": datetime(2026, 11, 25, 15, tzinfo=cst).timestamp(),
               "last_price": 10, "prev_close": 9, "open": 9, "high": 11, "low": 8, "volume": 100}
        client = Mock()
        client.quotes.get.side_effect = [[row], [], [{**row, "volume": 150}], []]
        with tempfile.TemporaryDirectory() as path:
            archive = Path(path) / "close.json.gz"
            worker = quote_snapshots.SnapshotWorker(client, archive)
            with patch.object(quote_snapshots.market_hours, "now", return_value=datetime(2026, 11, 25, 15, 5)), \
                 patch.object(worker.budget, "acquire", return_value=True), \
                 patch("daily_chart_store.current_as_of", return_value=day), \
                 patch("daily_chart_store.final_closes", return_value={symbol: (10, 9)}):
                worker._refresh_close(day, 1)
                first = worker.pools["CN_Stock"][symbol]
                self.assertEqual(first["quote_status"], "close_confirmed")
                worker.archive_dirty = False
                worker._refresh_close(day, 2)
            self.assertTrue(worker.archive_dirty)
            worker._save()
            restarted = quote_snapshots.SnapshotWorker(Mock(), archive)
            restarted._restore()
            quote = restarted.pools["CN_Stock"][symbol]
            self.assertEqual(quote["quote_status"], "close_confirmed")
            self.assertEqual(quote["timestamp"], first["timestamp"])
            self.assertGreater(quote["_revision"], first["_revision"])
            self.assertEqual(quote["volume"], 150)

    def test_truncated_archive_does_not_prevent_first_live_round(self):
        with tempfile.TemporaryDirectory() as path:
            archive = Path(path) / "close.json.gz"
            archive.write_bytes(gzip.compress(b'{"version": 2, "pools": {}, "close_keys": {}}')[:-4])
            worker = quote_snapshots.SnapshotWorker(Mock(), archive)
            now = datetime(2026, 11, 25, 10)
            with patch.object(quote_snapshots.market_hours, "now", return_value=now), \
                 patch.object(quote_snapshots.time, "sleep", side_effect=InterruptedError), \
                 patch.object(worker, "_fetch") as fetch, self.assertRaises(InterruptedError):
                worker.run()
            self.assertEqual([call.args[0] for call in fetch.call_args_list], list(quote_snapshots.POOLS))

    def test_partial_pool_failure_close_confirmation_and_restart(self):
        def clock(text):
            return datetime.fromisoformat(text)

        def row(symbol, when, price):
            return {"symbol": symbol, "timestamp": clock(when).replace(tzinfo=quote_snapshots.CST).timestamp(),
                    "last_price": price, "prev_close": 9, "open": 9, "high": 12, "low": 8, "volume": 100}

        symbol = "000792.SZ"
        data = row(symbol, "2026-11-20 15:00", 10)
        client = Mock()
        client.quotes.get.side_effect = [[data], RuntimeError("ETF unavailable"),
                                         [row(symbol, "2026-11-20 14:55", 8)]]
        with tempfile.TemporaryDirectory() as path:
            archive = Path(path) / "close.json.gz"
            worker = quote_snapshots.SnapshotWorker(client, archive)
            close = clock("2026-11-20 15:05")
            with patch.object(quote_snapshots.market_hours, "now", return_value=close), \
                 patch.object(worker.budget, "acquire", return_value=True):
                self.assertTrue(worker._fetch("CN_Stock", "2026-11-20"))
                self.assertFalse(worker._fetch("CN_ETF", "2026-11-20"))
                self.assertTrue(worker._fetch("CN_Stock", "2026-11-20"))
            quote, refresh = worker.lookup(symbol, close)
            self.assertFalse(refresh)
            self.assertEqual(quote["last_price"], 10)
            self.assertEqual(quote["quote_status"], "close_pending")
            with patch("daily_chart_store.current_as_of", return_value="2026-11-20"), \
                 patch("daily_chart_store.final_closes", return_value={symbol: (10, 9)}):
                self.assertTrue(worker._confirm_close("2026-11-20"))
            worker.close_keys["CN_Stock"] = ("2026-11-20", 3)
            worker._save()
            restarted = quote_snapshots.SnapshotWorker(client, archive)
            restarted._restore()
            quote, refresh = restarted.lookup(symbol, clock("2026-11-21 10:00"))
            self.assertFalse(refresh)
            self.assertEqual(quote["quote_trade_date"], "2026-11-20")
            self.assertEqual(quote["quote_status"], "close_confirmed")
            self.assertEqual(restarted.close_keys, {"CN_Stock": ("2026-11-20", 3)})
            self.assertTrue(restarted.lookup(symbol, clock("2026-11-23 09:20"))[1])

    def test_midday_and_close_recovery_retry_only_the_failed_pool(self):
        worker = quote_snapshots.SnapshotWorker(Mock())
        day = "2026-11-25"
        for check, kwargs in ((worker._recover_midday, {"require_today": True}),
                              (lambda day: worker._refresh_close(day, 3), {"after_close": True})):
            with patch.object(worker, "_fetch", side_effect=[True, False, True]) as fetch:
                check(day)
                check(day)
                check(day)
            self.assertEqual([call.args[0] for call in fetch.call_args_list], ["CN_Stock", "CN_ETF", "CN_ETF"])
            self.assertTrue(all(call.kwargs == kwargs for call in fetch.call_args_list))

    def test_yesterdays_close_and_intraday_prices_cannot_confirm_today(self):
        worker = quote_snapshots.SnapshotWorker(Mock())
        stock, etf = "000792.SZ", "510300.SH"
        day = "2026-11-25"
        for symbol, stamp, status in ((stock, "2026-11-24 15:00", "close_confirmed"),
                                      (etf, "2026-11-25 14:58", "live")):
            when = datetime.fromisoformat(stamp).replace(tzinfo=quote_snapshots.CST).timestamp()
            worker.pools["CN_Stock"][symbol] = {"last_price": 10, "prev_close": 9, "timestamp": when,
                                                "snapshot_received_at": when, "quote_trade_date": stamp[:10],
                                                "quote_status": status}
        with patch("daily_chart_store.current_as_of", return_value=day), \
             patch("daily_chart_store.final_closes", return_value={stock: (10, 9), etf: (10, 9)}):
            self.assertFalse(worker._confirm_close(day))
        for symbol in (stock, etf):
            self.assertEqual(worker.lookup(symbol, datetime.fromisoformat(day + " 15:06"))[0]["quote_status"],
                             "close_pending")
        self.assertEqual(worker.lookup(stock, datetime.fromisoformat(day + " 12:00"))[0]["quote_status"], "last_quote")

    def test_old_archive_retries_close_and_downgrades_early_snapshot(self):
        day = "2026-11-25"
        stamp = datetime.fromisoformat(day + " 14:58").replace(tzinfo=quote_snapshots.CST).timestamp()
        symbol = "000792.SZ"
        with tempfile.TemporaryDirectory() as path:
            archive = Path(path) / "close.json.gz"
            with gzip.open(archive, "wt", encoding="utf-8") as handle:
                json.dump({"version": 1, "close_key": [day, 3], "pools": {"CN_Stock": {
                    symbol: {"timestamp": stamp, "snapshot_received_at": stamp, "quote_trade_date": day,
                             "quote_status": "close_confirmed"}}}}, handle)
            worker = quote_snapshots.SnapshotWorker(Mock(), archive)
            worker._restore()
            self.assertEqual(worker.close_keys, {})
            self.assertEqual(worker.pools["CN_Stock"][symbol]["quote_status"], "close_pending")

    def test_pool_info_is_derived_on_read_and_fallback_is_scoped(self):
        worker = Mock()
        quote = {"quote_status": "live", "last_price": 10}
        worker.lookup.return_value = quote, False
        with patch.object(quote_snapshots, "current", return_value=worker), \
             patch.object(market, "_live_info_for_quote", return_value={"atr14": .5}):
            result, missing = market.display_quote_cache(["000792.SZ"])
        self.assertFalse(missing)
        self.assertEqual(result["000792.SZ"]["_live_info"], {"atr14": .5})
        self.assertNotIn("_live_info", quote)
        with patch.dict(market._quote_interests, {object(): {"600000.SH"}}, clear=True), \
             patch.object(market, "_fetch_quotes_locked", return_value={}) as fetch:
            market.fetch_quotes(["000001.SH"], only_requested=True)
        fetch.assert_called_once_with(["000001.SH"], fresh=False)
