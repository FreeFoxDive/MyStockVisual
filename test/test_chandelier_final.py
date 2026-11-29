"""收盘核对走正式日K、交易日快照与持久化提醒。"""
import os
import sys
import tempfile
import unittest
from datetime import datetime
from contextlib import closing
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import market
import monitor
import trades


SYMBOL = "000001.SZ"
DAY = "2026-11-18"


def bar(day=DAY, **updates):
    return {"date": day, "open": 10, "high": 10.1, "low": 9.70,
            "close": 9.70, "volume": 1234, "prev_close": 10, **updates}


class OfficialDailyBarTests(unittest.TestCase):
    def test_no_intraday_cache_or_partial_bar_can_confirm(self):
        af = mock.Mock()
        clock = datetime.fromisoformat(DAY + "T15:01")
        valid = bar()
        frame = pd.DataFrame([{**valid, "trade_date": DAY}])
        q = {**valid, "last_price": valid["close"]}
        with mock.patch.object(market.market_hours, "now", return_value=clock) as now, \
             mock.patch.object(market, "get_af", return_value=af), \
             mock.patch.object(market, "_take_af_daily_kline_token") as token, \
             mock.patch("daily_chart_store.current_as_of", return_value=None), \
             mock.patch.object(market, "fetch_quotes") as quotes:
            af.klines.batch.return_value = {SYMBOL: frame}
            def price_at(clock_str, **fields):
                ts = datetime.fromisoformat(DAY + "T" + clock_str).replace(tzinfo=monitor._CST).timestamp()
                quotes.return_value = {SYMBOL: {**q, "timestamp": ts, **fields}}
                return market.get_final_daily_bars([SYMBOL], DAY)
            self.assertEqual(price_at("14:59"), {})
            self.assertEqual(price_at("15:00", last_price=10), {})
            self.assertEqual(price_at("15:00")[SYMBOL]["close"], 9.70)
            self.assertEqual(token.call_count, 3)
            now.return_value = clock.replace(hour=14)
            self.assertEqual(price_at("15:00"), {})
            self.assertEqual(token.call_count, 3)
            now.return_value = datetime.fromisoformat("2026-11-19T08:00")
            for volume in (float("nan"), -1):
                af.klines.batch.return_value = {SYMBOL: frame.assign(volume=volume)}
                self.assertEqual(market.get_final_daily_bars([SYMBOL], DAY), {})
            af.klines.batch.return_value = {SYMBOL: frame.drop(columns=["volume"])}
            self.assertEqual(market.get_final_daily_bars([SYMBOL], DAY), {})
            af.klines.batch.return_value = {SYMBOL: frame.assign(volume=0, close=None, low=None)}
            self.assertEqual(market.get_final_daily_bars([SYMBOL], DAY)[SYMBOL]["volume"], 0)

    def test_absent_bar_requires_historical_coverage_before_and_after_suspension(self):
        prior = pd.DataFrame([bar()], index=pd.to_datetime(["2026-11-17"]))
        resumed = pd.DataFrame([bar(), bar()], index=pd.to_datetime(["2026-11-17", "2026-11-20"]))
        af = mock.Mock()
        af.klines.batch.return_value = {SYMBOL: prior}
        with mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 11, 21)), \
             mock.patch.object(market, "get_af", return_value=af), \
             mock.patch.object(market, "_take_af_daily_kline_token"), \
             mock.patch("daily_chart_store.current_as_of", return_value=None), \
             mock.patch.object(market, "fetch_af_history", side_effect=[prior, resumed]):
            self.assertEqual(market.get_final_daily_bars([SYMBOL], DAY), {})
            self.assertEqual(market.get_final_daily_bars([SYMBOL], DAY)[SYMBOL]["volume"], 0)


class FinalCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "monitor.db")
        trades.init_db(self.db)
        with mock.patch.object(trades, "PBKDF2_ITERATIONS", 1000):
            uid = trades.create_user("stock", "secret123", is_admin=True)
        model = trades.create_model("吊灯", "", 15, "chandelier")
        with mock.patch.object(market, "get_daily_bar", return_value=bar("2026-11-17")):
            self.pos = trades.create_trade(uid, {
                "symbol": SYMBOL, "name": "测试", "entry_date": "2026-11-17", "entry_price": 10,
                "entry_reason": "其他", "quantity": 100, "model_id": model, "atr_n": 0.5,
            })
        self.levels = {"stop": 9.25, "close": 9.8, "reason": "20日新低", "held": 1,
                       "armed": False, "expire": False, "basis_verified": True, "reference_close": 10}
        trades.save_chandelier_snapshot(self.pos["id"], DAY, self.levels)
        self.fetch = mock.Mock()

    def check(self, stamp=DAY + "T15:01", **bars):
        self.fetch.side_effect = lambda symbols, day: {SYMBOL: bars[day]} if day in bars else {}
        return [i["alert"] for i in monitor.check_chandelier_final(
            datetime.fromisoformat(stamp), self.fetch, notify=False)]

    def test_break_first_at_close_retry_after_restart_and_dedup(self):
        self.assertEqual(self.check(DAY + "T14:59", **{DAY: bar()}), [])
        self.fetch.assert_not_called()
        self.assertEqual(self.check(), [])
        trades.init_db(self.db)
        alert, = self.check(**{DAY: bar()})
        self.assertEqual((alert["alert_type"], alert["price"]), ("ch_close_final", 9.70))
        self.assertEqual(self.check(**{DAY: bar()}), [])
        self.assertEqual(self.fetch.call_count, 2)

    def test_recovers_to_line_after_preview(self):
        pos, = trades.list_monitored_positions()
        for minute in (49, 54):
            preview, = monitor.evaluate_chandelier_close(pos, 9.70, datetime(2026, 11, 18, 14, minute))
            self.assertIn("待最终收盘价确认", preview["detail"])
            self.assertTrue(trades.record_chandelier_alert(pos, DAY, preview))
        recovered, = self.check(**{DAY: bar(close=9.80)})
        self.assertEqual(recovered["alert_type"], "ch_close_clear")

    def test_earlier_missing_day_cannot_be_overtaken_by_later_close(self):
        tomorrow = "2026-11-19"
        trades.save_chandelier_snapshot(self.pos["id"], tomorrow, self.levels)
        stamp = tomorrow + "T15:05"
        self.assertEqual(self.check(stamp, **{tomorrow: bar(tomorrow)}), [])
        self.fetch.assert_called_once_with([SYMBOL], DAY)
        locked = bar(open=9, high=9, low=9, close=9)
        alert, = self.check(stamp, **{DAY: locked})
        self.assertEqual(alert["alert_type"], "ch_pending")
        opened, = self.check(stamp, **{tomorrow: bar(tomorrow, close=10)})
        self.assertIn("开板", opened["detail"])
        self.assertEqual(trades.due_chandelier_closes(tomorrow), [])

    def test_suspended_day_does_not_confirm_expiry(self):
        trades.save_chandelier_snapshot(self.pos["id"], DAY, {**self.levels, "held": 15, "expire": True})
        self.assertEqual(self.check(**{DAY: bar(volume=0)}), [])
        self.assertEqual(trades.due_chandelier_closes(DAY), [])

    def test_late_start_rebuilds_missing_snapshot(self):
        with closing(trades.get_conn()) as conn, conn:
            conn.execute("UPDATE trades SET ch_asof=NULL WHERE id=?", (self.pos["id"],))
        with mock.patch.object(monitor, "chandelier_levels_for_day", return_value=self.levels) as rebuild:
            alert, = self.check(**{DAY: bar()})
        self.assertEqual(alert["alert_type"], "ch_close_final")
        self.assertEqual(rebuild.call_count, 1)

    def test_restart_queues_each_missed_session_in_order(self):
        self.assertEqual(self.check(**{DAY: bar(close=10)}), [])
        monday = "2026-11-23"
        for day in ("2026-11-19", "2026-11-20", monday):
            job, = trades.due_chandelier_closes(monday)
            self.assertEqual(job["ch_asof"], day)
            trades.finish_chandelier_check(job)
        self.assertEqual(trades.due_chandelier_closes(monday), [])
