"""日历故障时保留只读行情与存活探针，暂停取数、推送和日期写入。"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import market
import market_hours as hours
import monitor
import quote_snapshots
import trades
from api import analysis, api_bp, kline, market as routes, stream, trades as trade_routes


class CalendarLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.register_blueprint(api_bp)

    def setUp(self):
        self.client = self.app.test_client()
        self.now = datetime(2028, 1, 3, 10)
        known = {y: value for y, value in hours.cn_calendar._VERIFIED.items() if y <= 2027}
        self.enterContext(patch.object(hours.cn_calendar, "_VERIFIED", known))
        self.enterContext(patch.object(hours, "now", side_effect=lambda: self.now))
        self.enterContext(patch.object(hours, "_paused_years", set()))
        self.enterContext(patch.object(hours, "_notified_pauses", set()))
        self.notify_alert = self.enterContext(patch("error_notify.notify_alert", return_value=True))
        self.enterContext(patch.object(quote_snapshots, "current", return_value=None))
        self.enterContext(patch.object(stream, "_require_user", return_value={"id": 1}))

    def test_paused_is_visible_but_does_not_mark_the_thread_stalled(self):
        with patch.object(routes, "_db_ok_cached", return_value=True), \
                patch.object(monitor, "get_status", return_value={"running": True, "last_poll_ts": 1}):
            response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        for path in ("/api/health", "/api/ping", "/api/stream/status"):
            body = response.get_json() if path == "/api/health" else self.client.get(path).get_json()
            self.assertTrue(body["calendar_paused"])
            self.assertEqual(body["calendar_source"], "unavailable")
        self.assertFalse(self.client.get("/api/stream/status").get_json()["sse_allowed"])
        with patch.object(stream, "_sse_slots") as slots:
            unavailable = self.client.get("/api/stream/quotes?symbols=600000.SH")
            slots.acquire.assert_not_called()
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.get_json()["code"], "CALENDAR_UNAVAILABLE")

    def test_calendar_failure_during_stream_sends_pause_then_releases_slot(self):
        self.now = datetime(2027, 1, 4, 10)
        with patch.object(stream, "_sse_slots") as slots, patch.object(market, "fetch_quotes") as fetch:
            response = self.client.get("/api/stream/quotes?symbols=600000.SH", buffered=False)
            frames = iter(response.response)
            self.assertTrue(next(frames).startswith(b"retry:"))
            self.assertIn(b'"trading"', next(frames))
            self.now = datetime(2028, 1, 3, 10)
            event = next(frames).decode()
            self.assertTrue(json.loads(event.split("data: ")[1])["calendar_paused"])
            self.assertEqual(list(frames), [])
            response.close()
        slots.release.assert_called_once()
        fetch.assert_not_called()

    def test_paused_quotes_do_not_fetch_or_mutate_cache(self):
        cached = {"last_price": 10., "quote_status": "live"}
        with patch.object(market, "_quote_cache_lookup", return_value=cached) as lookup, \
                patch.object(routes, "fetch_quote") as one, patch.object(routes, "fetch_quotes") as batch, \
                patch.object(kline.kline_source, "fetch_kline_df") as intraday:
            row = self.client.get("/api/quote?symbol=600000.SH").get_json()
            self.assertEqual(row["quote_status"], "last_quote")
            self.assertEqual(row["session_phase"], "unavailable")
            self.assertIsNone(row["is_trading_day"])
            self.assertEqual(cached, {"last_price": 10., "quote_status": "live"})
            rows = self.client.get("/api/quotes?symbols=600000.SH&fresh=1").get_json()
            self.assertEqual(rows["600000.SH"], row)
            lookup.return_value = None
            for path in ("/api/quote", "/api/intraday", "/api/kline/tail"):
                self.assertEqual(self.client.get(path + "?symbol=600000.SH").status_code, 503)
        one.assert_not_called()
        batch.assert_not_called()
        intraday.assert_not_called()

    def test_paused_chart_uses_history_only(self):
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.),
                             index=pd.bdate_range("2026-04-01", periods=100))
        with patch("daily_chart_store.daily_frame", return_value=frame), \
                patch.object(kline.kline_cache, "get", return_value=None), \
                patch.object(kline, "fetch_kline_ex") as fetch, \
                patch.object(kline, "fetch_quote") as quote:
            response = self.client.get("/api/kline?symbol=600000.SH&period=1d")
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertTrue(body["meta"]["calendar_paused"])
        self.assertEqual(body["meta"]["source"], "daily_chart")
        self.assertEqual(body["count"], len(frame))
        self.assertNotIn("quote", body)
        fetch.assert_not_called()
        quote.assert_not_called()

    def test_segment_after_unverified_year_keeps_bars_and_alerts_once(self):
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=11., volume=100, amount=1100.),
                             index=pd.to_datetime(["2027-12-31", "2028-01-03"]))
        url = "/api/kline?symbol=588200.SH&period=1d&segment_after=2027-12-31&anchor_close=11"
        with patch.object(kline, "_segment_page_frame", return_value=(frame, False)):
            for _ in range(2):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, response.get_json())
                page = response.get_json()
                self.assertEqual([row[0] for row in page["rows"]], ["2028-01-03"])
                self.assertTrue(page["meta"]["calendar_paused"])
                self.assertIsNone(page["meta"]["period_close"])
        self.notify_alert.assert_called_once()
        self.assertEqual(self.notify_alert.call_args.args[0], "calendar-paused")

    def test_weekly_chart_does_not_need_next_years_weekend(self):
        self.assertEqual(kline._period_close("cn", "1w", "2027-12-31"), "2027-12-31 15:00")
        self.assertEqual(kline._period_close("cn", "1w", "2026-12-31"), "2026-12-31 15:00")

    def test_overseas_quotes_are_not_blocked_by_a_share_calendar(self):
        with patch.object(market, "_quote_cache_lookup", return_value=None), \
                patch.object(market, "_fetch_quotes_locked", return_value={"AAPL": {"last_price": 123}}) as fetch:
            response = self.client.get("/api/quotes?symbols=600000.SH,AAPL")
            self.assertEqual(response.get_json(), {"AAPL": {"last_price": 123}})
            self.assertEqual(fetch.call_args.args[0], ["AAPL"])

    def test_historical_mtm_ignores_todays_calendar_on_cache_hit_and_miss(self):
        symbol = "600000.SH"
        dates = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05"]
        frame = pd.DataFrame(dict(trade_date=dates, open=10., high=12., low=9.,
                                  close=[10., 10., 10., 11., 12.], volume=1000))
        trade = dict(id=1, symbol=symbol, name="test", type="simple", status="open",
                     entry_date=dates[-2], entry_price=10., quantity=100, entry_reason="test")
        self.enterContext(patch.object(analysis, "_require_user", return_value={"id": 1}))
        self.enterContext(patch.object(trades, "get_user_fees", return_value=None))
        self.enterContext(patch.object(analysis.quant_analysis, "_load_trades", return_value=([trade], {})))
        self.enterContext(patch.object(market, "_is_index_symbol", return_value=False))
        self.enterContext(patch.object(market, "_wait_daily_kline_token", return_value=True))
        disk = self.enterContext(patch.object(market, "_disk_cache"))
        af = self.enterContext(patch.object(market, "get_af")).return_value
        af.klines.batch.return_value = {symbol: frame}
        quotes = self.enterContext(patch.object(market, "fetch_quotes"))
        fallback = self.enterContext(patch.object(market, "get_daily_bars"))
        url = "/api/analysis/quant?mode=mtm&from=2027-01-04&to=2027-01-05&deduct_fees=0"
        for hit in (True, False):
            with self.subTest(hit=hit):
                disk.get.return_value = {"data": frame.to_dict("records")} if hit else None
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertEqual(response.get_json()["curve"]["equity"], [100100., 100200.])
                self.assertEqual(disk.get.call_args.args[3], market.KLINE_DISK_TTL_SEC)
                if hit:
                    af.klines.batch.assert_not_called()
                else:
                    af.klines.batch.assert_called_once()
                    self.assertEqual(af.klines.batch.call_args.kwargs["adjust"], "none")
                    end_ms = af.klines.batch.call_args.kwargs["end_time"]
                    self.assertEqual(pd.Timestamp(end_ms, unit="ms", tz="Asia/Shanghai"),
                                     pd.Timestamp("2027-01-05 15:00", tz="Asia/Shanghai"))
        # 已核验的历史仍可查询，但不能把同一持仓的曲线静默截到已核验年份。
        response = self.client.get(url.replace("2027-01-05", "2028-01-03"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["code"], "CALENDAR_UNAVAILABLE")
        af.klines.batch.assert_called_once()
        disk.set.assert_not_called()
        quotes.assert_not_called()
        fallback.assert_not_called()

    def test_overseas_trades_require_matching_unadjusted_daily_bar_during_pause(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.object(trades, "_db_path", Path(tmp, "trades.db")))
        trades.init_db()
        uid = trades.create_user("calendar_test", "password123")
        self.enterContext(patch.object(trade_routes, "_require_user", return_value={"id": uid}))
        day = self.now.date().isoformat()
        self.enterContext(patch.object(trades, "_today_iso", return_value=day))
        self.enterContext(patch.object(market, "_lookup_name", return_value="test"))
        self.enterContext(patch.object(market, "_disk_cache")).get.return_value = None
        quotes = self.enterContext(patch.object(market, "fetch_trade_quote"))
        fetch = self.enterContext(patch.object(kline.kline_source, "fetch_kline_df"))
        frame = pd.DataFrame(dict(open=10., close=10., high=11., low=9., volume=1000),
                             index=pd.to_datetime(["2027-12-31", day]))
        for kind, symbol, category in (("simple", "00700.HK", "hk"), ("batch", "00700.HK", "hk"),
                                       ("simple", "AAPL", "us"), ("batch", "AAPL", "us")):
            with self.subTest(kind=kind, symbol=symbol):
                self.now = self.now.replace(hour=10 if category == "hk" else 23)
                data = dict(type=kind, symbol=symbol, name="test")
                if kind == "simple":
                    data.update(entry_date=day, entry_price=10., quantity=100, entry_reason="test")
                else:
                    data.update(legs=[dict(date=day, side="buy", price=10., quantity=100)])
                fetch.return_value = (frame, "test")
                response = self.client.post("/api/trades", json=data)
                self.assertEqual(response.status_code, 201, response.get_json())
                self.assertEqual(fetch.call_args.args[:3], (category, symbol, "1d"))
                self.assertEqual(fetch.call_args.kwargs["adjust"], "none")
                for invalid in (frame.iloc[:-1], frame.assign(volume=0), frame.assign(high=9.5)):
                    fetch.return_value = (invalid, "test")
                    self.assertEqual(self.client.post("/api/trades", json=data).status_code, 400)
                fetch.reset_mock()
                data["symbol"] = "600000.SH"
                self.assertEqual(self.client.post("/api/trades", json=data).status_code, 503)
                fetch.assert_not_called()
        quotes.assert_not_called()

    def test_snapshot_worker_waits_then_recovers_with_local_table(self):
        worker = quote_snapshots.SnapshotWorker(Mock())
        fetch = Mock()

        def wake(_seconds):
            if self.now.year == 2028:
                fetch.assert_not_called()
                self.now = datetime(2027, 1, 4, 10)
                return
            raise InterruptedError

        with patch.dict(hours.cn_calendar._cache, clear=True), \
                patch.object(hours.cn_calendar, "_sse_days", side_effect=ImportError), \
                patch.object(worker, "_restore"), patch.object(worker, "_fetch", fetch), \
                patch.object(quote_snapshots.time, "sleep", side_effect=wake), \
                self.assertRaises(InterruptedError):
            worker.run()
        self.assertEqual([c.args for c in fetch.call_args_list],
                         [(pool, "2027-01-04") for pool in quote_snapshots.POOLS])

    def test_paused_monitor_skips_all_fetches(self):
        with patch.object(monitor, "_load_env"), patch.object(monitor, "_feed"), \
                patch.object(monitor.feed_mod, "RestFeed"), patch.object(monitor, "_set_status"), \
                patch.object(monitor, "check_chandelier_morning") as morning, \
                patch.object(monitor, "check_chandelier_final") as final, \
                patch.object(monitor, "_poll_once") as poll, \
                patch.object(monitor.time, "sleep", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            monitor._loop(Mock(), Mock())
        morning.assert_not_called()
        final.assert_not_called()
        poll.assert_not_called()

    def test_out_of_bounds_expiry_only_skips_affected_position(self):
        self.now = datetime(2027, 12, 31, 10)
        common = dict(user_id=1, symbol="600000.SH", entry_date="2027-12-31")
        positions = [dict(common, id=1, hold_days=2), dict(common, id=2, hold_days=1)]
        with patch.object(trades, "list_hold_expire_positions", return_value=positions), \
                patch.object(monitor, "should_fire", return_value=True):
            fired = monitor._check_hold_expire(persist=False, notify=False)
        self.assertEqual([a["position"]["id"] for a in fired], [2])
        self.assertEqual(trades._repo_maturity("2026-12-31", 1), "2027-01-04")
        with self.assertRaises(hours.CalendarUnavailable):
            trades._repo_maturity("2027-12-31", 1)
