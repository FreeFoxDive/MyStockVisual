"""盘中吊灯规则在实际轮询、交易所快照与 SQLite 持仓间的回归。"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import feed
import monitor
import trades


class IntradayTests(unittest.TestCase):
    symbol = "000001.SZ"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        trades.init_db(os.path.join(tmp.name, "trades.db"))
        fast_hash = mock.patch.object(trades, "PBKDF2_ITERATIONS", 1000)
        fast_hash.start()
        self.addCleanup(fast_hash.stop)
        uid = trades.create_user("monitor", "secret123", is_admin=True)
        model = trades.create_model("吊灯", "", 15, "chandelier")
        with mock.patch("market.get_daily_bar", return_value={
            "date": "2026-11-16", "open": 10, "high": 10, "low": 10,
            "close": 10, "volume": 1,
        }):
            self.pos = trades.create_trade(uid, {
                "symbol": self.symbol, "name": "平安银行", "status": "open",
                "entry_date": "2026-11-16", "entry_price": 10, "quantity": 100,
                "entry_reason": "其他", "model_id": model, "atr_n": 0.5,
            })
        self.feed = mock.Mock()
        self.feed.instruments.return_value = {self.symbol: {"limit_down": 9}}
        self.feed.seed_intraday.return_value = {}
        self.feed.depth.return_value = {}
        history = mock.patch.object(monitor, "_closed_raw_price", return_value=10)
        history.start()
        self.addCleanup(history.stop)
        trades.save_chandelier_snapshot(self.pos["id"], "2026-11-17", {
            "stop": 9.25, "armed": False, "close": 9.80, "reason": "吊灯回撤",
            "held": 1, "expire": False, "entry_scale": 1, "reference_close": 10,
            "basis_verified": True,
        })
        monitor.clear_buffers()
        self.addCleanup(monitor.clear_buffers)

    def poll(self, now_dt, **fields):
        quote = {"timestamp": now_dt.replace(tzinfo=monitor._CST).timestamp(),
                 "prev_close": 10, "last_price": 9.95, "open": 10, "high": 10,
                 "low": 9.90, "volume": 100, **fields}
        self.feed.quotes.return_value = {self.symbol: quote}
        return [i["alert"] for i in monitor._poll_once(self.feed, now_dt, notify=False)]

    def test_intraday_low_only_starts_after_entry_day(self):
        entry = datetime(2026, 11, 16, 10, 0)
        self.assertEqual(self.poll(entry, low=9.10, last_price=9.20), [])
        sellable = entry + timedelta(days=1)
        alert, = self.poll(sellable, low=9.10)
        self.assertEqual(alert["alert_type"], "ch_stop")
        self.assertIn("最低9.10", alert["detail"])
        self.assertEqual(self.poll(sellable + timedelta(minutes=1), low=9.10), [])

    def test_stale_missing_and_halted_quotes_cannot_trigger(self):
        now = datetime(2026, 11, 17, 14, 49)
        prior = now.replace(tzinfo=monitor._CST).timestamp() - 86400
        monitor.append_sample(self.symbol, prior, 9.10, 100)
        self.feed.quotes.return_value = {}
        self.assertEqual(monitor._poll_once(self.feed, now, notify=False), [])
        for ts in (prior, prior + 86400 - 600, None, float("nan")):
            with self.subTest(timestamp=ts):
                self.assertEqual(self.poll(now, timestamp=ts, low=9.10), [])
        self.assertEqual(self.poll(now, last_price=9.10, volume=0), [])
        self.assertEqual(self.poll(now, open=0), [])

    def test_fallback_preserves_exchange_timestamp(self):
        f = feed.RestFeed(lambda: None, fallback_quotes=lambda *a, **k: {
            self.symbol: {"last_price": 9.1, "timestamp": 12345678, "volume": 100},
        })
        self.assertEqual(f._fallback([self.symbol])[self.symbol]["timestamp"], 12345678)

    def test_limit_down_remembers_across_days_until_first_tradable_quote(self):
        now = datetime(2026, 11, 17, 14, 49)
        locked = dict(last_price=9, low=9, high=9, open=9)
        first, = self.poll(now, **locked)
        self.assertEqual(first["alert_type"], "ch_pending")
        self.assertEqual(self.poll(now + timedelta(minutes=5), **locked), [])
        # 行情缓存清空，次日仍能从 SQLite 恢复待卖；隔日现价已高于原止损。
        monitor.clear_buffers()
        reopen = now.replace(day=18, hour=9, minute=30)
        self.assertEqual(self.poll(reopen, volume=0), [])
        self.feed.instruments.return_value = {self.symbol: {"limit_down": 8.10}}
        hit, = self.poll(reopen, prev_close=9, last_price=9.60, low=9.60, open=9.60)
        self.assertEqual(hit["alert_type"], "ch_stop")
        self.assertIn(first["pending_reason"], hit["detail"])
        self.assertIsNone(trades.list_monitored_positions()[0]["ch_pending"])
        self.assertEqual(self.poll(reopen + timedelta(minutes=1), low=9.55), [])

    def test_limit_uses_official_board_and_falls_back_to_turtle_rate(self):
        one_price = dict(price=8, open=8, high=8, low=8, prev_close=10)
        self.assertTrue(monitor.chandelier_locked(one_price, symbol="300750.SZ"))
        self.assertFalse(monitor.chandelier_locked(one_price, symbol=self.symbol))
        self.assertTrue(monitor.chandelier_locked(one_price, {"limit_down": 8}, self.symbol))
        self.assertFalse(monitor.chandelier_locked(dict(one_price, high=8.4), symbol="300750.SZ"))

    def test_stale_position_cannot_overwrite_pending_or_send_second_exit(self):
        now = datetime(2026, 11, 17, 10, 0)
        pos, = trades.list_monitored_positions()
        self.poll(now, last_price=9, low=9, high=9, open=9)
        stop = {"alert_type": "ch_stop", "price": 9.55, "detail": "开板可卖"}
        self.assertFalse(trades.record_chandelier_alert(pos, "2026-11-17", stop))
        current, = trades.list_monitored_positions()
        self.assertTrue(trades.record_chandelier_alert(current, "2026-11-17", stop))
        current, = trades.list_monitored_positions()
        for kind in ("ch_stop", "ch_close_final", "ch_close_clear", "ch_close_1454"):
            alert = dict(stop, alert_type=kind)
            self.assertFalse(trades.record_chandelier_alert(current, "2026-11-17", alert))


class ChandelierReplayTests(unittest.TestCase):
    def fixture(self, day="2026-11-17"):
        def bar(clock, price, volume, low=None):
            when = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=monitor._CST)
            return {"ts": when.timestamp(), "price": price, "open": price,
                    "high": price, "low": low or price, "volume": volume}

        return {
            "position": {"symbol": "000001.SZ", "exit_mode": "chandelier", "atr_n": 0.5,
                         "entry_price": 10, "entry_date": "2026-11-16", "ch_asof": day,
                         "ch_close": 9.80, "ch_stop": 9.25, "ch_reason": "吊灯回撤",
                         "ch_basis_verified": True, "prev_close": 10},
            "bars": [bar("14:49", 9.65, 100), bar("14:54", 9.68, 200)],
            "final_bar": {"date": day, "open": 10, "high": 10, "low": 9.65,
                          "close": 9.70, "volume": 300, "prev_close": 10},
        }

    def run_fixture(self, fixture, overrides=None):
        symbol = "000001.SZ"
        spec = f"{symbol}:2026-11-17"
        with mock.patch.object(monitor, "_load_fixture", return_value=fixture), \
             mock.patch.object(monitor, "_load_env"), \
             mock.patch.dict(os.environ, {"AF_API_KEY": ""}), \
             mock.patch.object(trades, "get_conn", side_effect=AssertionError("回放读取了实盘数据库")):
            return [a["alert"]["alert_type"] for a in monitor.replay(
                [spec], persist_fixture=False, position_overrides=overrides)[spec]]

    def test_preview_final_clear_and_no_final_data(self):
        fixture = self.fixture()
        del fixture["position"]["ch_basis_verified"]  # 手工填写的 fixture 已是当日价位
        preview = ["ch_close_1449", "ch_close_1454"]
        self.assertEqual(self.run_fixture(fixture), preview + ["ch_close_final"])
        fixture["final_bar"]["close"] = 10
        self.assertEqual(self.run_fixture(fixture), preview + ["ch_close_clear"])
        del fixture["final_bar"]
        self.assertEqual(self.run_fixture(fixture), preview)
        self.assertEqual(self.run_fixture(fixture, {"000001.SZ": {"entry_date": "2026-11-17"}}), [])

    def test_unverified_imported_snapshot_is_not_mistaken_for_fixture_prices(self):
        fixture = self.fixture()
        fixture["position"]["ch_basis_verified"] = False
        self.assertEqual(self.run_fixture(fixture), [])

    def test_pending_close_exits_on_following_days_first_reopen(self):
        first, second = self.fixture(), self.fixture("2026-11-18")
        for bar in first["bars"]:
            bar.update(open=9, high=9, low=9, price=9)
        first["final_bar"].update(open=9, high=9, low=9, close=9)
        for bar in second["bars"]:
            bar.update(open=9.95, high=9.95, low=9.95, price=9.95)
        specs = [f"000001.SZ:{day}" for day in ("2026-11-17", "2026-11-18")]
        with mock.patch.object(monitor, "_load_fixture", side_effect=[first, second]), \
             mock.patch.object(monitor, "_load_env"), mock.patch.dict(os.environ, {"AF_API_KEY": ""}):
            hits = monitor.replay(specs, persist_fixture=False)
        self.assertEqual([i["alert"]["alert_type"] for i in hits[specs[0]]], ["ch_pending"])
        hit, = hits[specs[1]]
        self.assertEqual(hit["alert"]["alert_type"], "ch_stop")
        self.assertIn("开板", hit["alert"]["detail"])

    def test_minutes_retain_ohlc_and_hard_stop_precedes_close(self):
        import pandas as pd
        data = pd.DataFrame([
            {"trade_time": "2026-11-16 15:00", "open": 10, "high": 10, "low": 10,
             "close": 10, "volume": 999},
            {"trade_time": "2026-11-17 14:49", "open": 10, "high": 10, "low": 9.10,
             "close": 9.65, "volume": 100},
        ])
        af = mock.Mock()
        af.klines.batch.return_value = {"000001.SZ": data}
        with mock.patch("af_limits.shared_endpoint_budget") as budget:
            budget.return_value.try_acquire.return_value = False
            with self.assertRaises(monitor.feed_mod.RateLimited):
                monitor.fetch_replay_bars(af, "000001.SZ", "2026-11-17")
            af.klines.batch.assert_not_called()
            budget.return_value.try_acquire.return_value = True
            bars = monitor.fetch_replay_bars(af, "000001.SZ", "2026-11-17")
            budget.assert_called_with("kline_minute_batch")
        self.assertEqual((bars[0]["open"], bars[0]["low"], bars[0]["volume"]), (10, 9.10, 100))
        fixture = self.fixture()
        fixture["bars"] = bars
        self.assertEqual(self.run_fixture(fixture), ["ch_stop"])
