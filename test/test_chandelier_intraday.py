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
        self.assertIn("盘中最低价 9.10", alert["detail"])
        self.assertIn("止损信号仍有效", alert["detail"])
        self.assertIn("初始止损已触发", alert["summary"])
        self.assertIn("**9.10** ≤ 止损线 **9.25**", alert["highlight"])
        self.assertEqual(self.poll(sellable + timedelta(minutes=1), low=9.10), [])

    def test_pool_low_triggers_between_samples_without_seeding(self):
        worker = monitor.quote_snapshots.SnapshotWorker(mock.Mock())
        sub = monitor._IntradaySubscription(worker)
        now = datetime(2026, 11, 17, 10)
        for i, low in enumerate((9.9, 9.1)):
            instant = now + timedelta(seconds=3 * i)
            ts = instant.replace(tzinfo=monitor._CST).timestamp()
            worker._publish("CN_Stock", {self.symbol: dict(
                timestamp=ts, snapshot_received_at=ts, quote_trade_date="2026-11-17",
                quote_status="live", _revision=i + 1, last_price=10, volume=100,
                prev_close=10, open=10, high=10, low=low)})
            fired = monitor._poll_once(self.feed, instant, subscription=sub, sample=i == 0, notify=False)
            self.assertEqual([r["alert"]["alert_type"] for r in fired], ["ch_stop"] if i else [])
        self.feed.quotes.assert_not_called()
        self.feed.seed_intraday.assert_not_called()
        self.feed.depth.assert_not_called()

    def test_legacy_tail_window_can_open_with_unchanged_trade_time(self):
        now = datetime(2026, 11, 17, 14, 48, 40)
        sub = monitor._IntradaySubscription(None)
        self.feed.quotes.return_value = {self.symbol: dict(
            timestamp=now.replace(tzinfo=monitor._CST).timestamp(), volume=100, last_price=9.7,
            open=10, high=10, low=9.7, prev_close=10)}
        for offset in (0, 20, 40):
            fired = monitor._poll_once(self.feed, now + timedelta(seconds=offset),
                                       subscription=sub, notify=False)
            self.assertEqual([r["alert"]["alert_type"] for r in fired], ["ch_close_1449"] if offset == 20 else [])
        self.feed.seed_intraday.assert_not_called()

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

    def test_no_confirmation_for_entry_day_pending_exit_or_non_persisted_basis(self):
        now = datetime(2026, 11, 16, 10)
        levels = dict(stop=9.25, armed=False, close=9.80, reason="吊灯回撤", held=0,
                      expire=False, reference_close=10., basis_verified=False)
        with mock.patch.object(monitor.notify_mod, "notify") as send:
            for offset in (0, 1, 2):
                day = now + timedelta(days=offset)
                stamp = day.replace(tzinfo=monitor._CST).timestamp()
                self.feed.quotes.return_value = {self.symbol: dict(timestamp=stamp, volume=100,
                    prev_close=10., last_price=9.95, low=9.90, high=10., open=10.)}
                if offset == 0:
                    self.assertTrue(trades.save_chandelier_snapshot(self.pos["id"], "2026-11-16", levels))
                elif offset == 1:
                    # 前一日临时换算的保护线不是当日已核验快照，不单独推送。
                    self.assertTrue(trades.save_chandelier_snapshot(
                        self.pos["id"], "2026-11-16", dict(levels, basis_verified=True)))
                else:
                    self.assertTrue(trades.save_chandelier_snapshot(
                        self.pos["id"], "2026-11-18", dict(levels, held=2)))
                    pos, = trades.list_monitored_positions()
                    self.assertTrue(trades.record_chandelier_alert(pos, "2026-11-17", dict(
                        alert_type="ch_pending", price=9., detail="封板", pending_reason="初始止损")))
                    self.feed.quotes.return_value[self.symbol].update(
                        open=9., low=9., high=9., last_price=9.)
                self.assertEqual(monitor._poll_once(self.feed, day), [])
                send.assert_not_called()

    def test_monitor_permission_revoked_during_snapshot_read(self):
        uid = trades.create_user("guest", "secret123")
        with mock.patch("market.get_daily_bar", return_value={
            "date": "2026-11-16", "open": 10, "high": 10, "low": 10, "close": 10, "volume": 1
        }):
            trade = trades.create_trade(uid, {
                "symbol": self.symbol, "name": "平安银行", "status": "open",
                "entry_date": "2026-11-16", "entry_price": 10, "quantity": 100,
                "entry_reason": "其他", "model_id": self.pos["model_id"], "atr_n": 0.5,
            })
        self.assertTrue(trades.set_user_monitor(uid, True))
        morning = next(p for p in trades.list_chandelier_positions() if p["id"] == trade["id"])
        live, = trades.list_monitored_positions(uid)
        self.assertTrue(trades.set_user_monitor(uid, False))
        levels = dict(stop=9.25, armed=False, close=9.80, reason="吊灯回撤", held=1,
                      expire=False, reference_close=10., basis_verified=False)
        for position in (morning, live):
            self.assertFalse(trades.save_chandelier_snapshot(
                trade["id"], "2026-11-17", levels, expected=position))
        self.assertIsNone(trades.get_trade(uid, trade["id"])["ch_asof"])
        # 独立交易操作不要求开启账户监控。
        self.assertTrue(trades.save_chandelier_snapshot(trade["id"], "2026-11-17", levels, expected=trade))

    def test_pending_exit_recorded_while_fetching_quote_cancels_confirmation(self):
        now = datetime(2026, 11, 17, 10)
        levels = dict(stop=9.25, armed=False, close=9.80, reason="吊灯回撤", held=1,
                      expire=False, reference_close=10., basis_verified=False)
        self.assertTrue(trades.save_chandelier_snapshot(self.pos["id"], "2026-11-17", levels))
        stale, = trades.list_monitored_positions()
        self.assertTrue(trades.record_chandelier_alert(stale, "2026-11-17", dict(
            alert_type="ch_pending", price=9., detail="封板", pending_reason="初始止损")))
        self.feed.quotes.return_value = {self.symbol: dict(
            timestamp=now.replace(tzinfo=monitor._CST).timestamp(), volume=100,
            prev_close=10., last_price=9.95, low=9.90, high=10., open=10.)}
        with (mock.patch.object(trades, "list_monitored_positions", return_value=[stale]),
              mock.patch.object(monitor.notify_mod, "notify") as send):
            self.assertEqual(monitor._poll_once(self.feed, now), [])
            send.assert_not_called()
        fresh, = trades.list_monitored_positions()
        self.assertFalse(fresh["ch_basis_verified"])
        self.assertEqual(fresh["ch_pending"], "初始止损")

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

    def _pool_tick(self, sub, now, symbol, prev, down, *, sample=False, volume=100, price=None):
        ts = now.replace(tzinfo=monitor._CST).timestamp()
        sub.worker._publish("CN_Stock", {symbol: dict(
            timestamp=ts, snapshot_received_at=ts, quote_trade_date=now.date().isoformat(),
            quote_status="live", _revision=sub.worker.revision + 1, volume=volume,
            prev_close=prev, open=down, low=down, high=price or down, last_price=price or down)})
        fired = monitor._poll_once(self.feed, now, subscription=sub, sample=sample, notify=False)
        return [item["alert"] for item in fired]

    def test_first_trade_after_empty_sample_uses_official_limit_before_releasing_pending_exit(self):
        pending, = self.poll(datetime(2026, 11, 17, 14, 49), open=9, low=9, high=9, last_price=9)
        self.assertEqual(pending["alert_type"], "ch_pending")
        sub = monitor._IntradaySubscription(monitor.quote_snapshots.SnapshotWorker(mock.Mock()))
        now = datetime(2026, 11, 18, 9, 30)
        # 昨收 9 元，官方跌停价 8.55，与按代码推算的 8.10 不同。
        self.feed.instruments.reset_mock()
        self.feed.instruments.return_value = {self.symbol: {"limit_down": 8.55}}
        self.assertEqual(self._pool_tick(sub, now, self.symbol, 9, 8.55, sample=True, volume=0), [])
        self.assertEqual(self._pool_tick(sub, now + timedelta(seconds=3), self.symbol, 9, 8.55), [])
        pos, = trades.list_monitored_positions()
        self.assertEqual((pos["ch_pending"], pos["ch_pending_day"]), (pending["pending_reason"], "2026-11-17"))
        self.assertIsNone(trades.last_monitor_alert(pos["user_id"], self.symbol, "ch_stop", trade_id=pos["id"]))

        hit, = self._pool_tick(sub, now + timedelta(seconds=6), self.symbol, 9, 8.55, price=8.56)
        self.assertEqual(hit["alert_type"], "ch_stop")
        self.assertIn(pending["pending_reason"], hit["detail"])
        self.assertIsNone(trades.list_monitored_positions()[0]["ch_pending"])
        self.feed.instruments.assert_called_once_with([self.symbol])

    def test_missing_limits_retry_on_sample_only(self):
        sub = monitor._IntradaySubscription(monitor.quote_snapshots.SnapshotWorker(mock.Mock()))
        now = datetime(2026, 11, 17, 10)
        self.feed.instruments.side_effect = [{}, {self.symbol: {"limit_down": 8}}]
        for seconds in (0, 3, 6):
            self.assertEqual(self._pool_tick(sub, now + timedelta(seconds=seconds), self.symbol,
                                             10, 10, sample=seconds == 0), [])
        self.feed.instruments.assert_called_once_with([self.symbol])
        self.assertEqual(self._pool_tick(sub, now + timedelta(seconds=20), self.symbol, 10, 10, sample=True), [])
        self.assertEqual(self.feed.instruments.call_count, 2)
        self.assertEqual(sub.limits[self.symbol]["limit_down"], 8)
        self.feed.quotes.assert_not_called()
        self.feed.seed_intraday.assert_not_called()

    def test_position_added_between_samples_uses_its_own_limit_on_first_event(self):
        sub = monitor._IntradaySubscription(monitor.quote_snapshots.SnapshotWorker(mock.Mock()))
        now = datetime(2026, 11, 17, 10)
        symbol = "000002.SZ"
        limits = {self.symbol: 9, symbol: 8}
        self.feed.instruments.side_effect = lambda symbols: {s: {"limit_down": limits[s]} for s in symbols}
        self.assertEqual(self._pool_tick(sub, now, self.symbol, 10, 10, sample=True), [])
        with mock.patch("market.get_daily_bar", return_value={
            "date": "2026-11-16", "open": 10, "high": 10, "low": 10, "close": 10, "volume": 1,
        }):
            trade = trades.create_trade(self.pos["user_id"], {
                "symbol": symbol, "name": "测试持仓", "status": "open",
                "entry_date": "2026-11-16", "entry_price": 10, "quantity": 100,
                "entry_reason": "其他", "model_id": self.pos["model_id"], "atr_n": 0.5,
            })
        alert, = self._pool_tick(sub, now + timedelta(seconds=3), symbol, 10, 8)
        self.assertEqual(alert["alert_type"], "ch_pending")
        self.assertEqual(trades.get_trade(self.pos["user_id"], trade["id"])["ch_pending"], alert["pending_reason"])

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

    def batch_fixture(self, day="2026-11-17"):
        first = "2026-11-16"
        when = datetime.fromisoformat(f"{day}T10:00").replace(tzinfo=monitor._CST)
        return {
            "position": dict(type="batch", exit_mode="chandelier", atr_n=.5, entry_date=first,
                             entry_price=11, stop_loss=10.25, prev_close=10, legs=[
                                 dict(side="buy", date=first, price=10, quantity=100),
                                 dict(side="buy", date="2026-11-17", time="13:00", price=12, quantity=100),
                             ]),
            "prior_bars": [dict(date=first, volume=100, high=10, low=9, close=10)],
            "bars": [dict(ts=when.timestamp(), price=10.8, open=10.7, high=10.8, low=9.8, volume=100)],
            "final_bar": dict(date=day, open=10.7, high=12, low=9.80, close=11.5, volume=500),
        }

    def replay_days(self, *fixtures):
        specs = [f"{f['position'].get('symbol', '000001.SZ')}:{f['final_bar']['date']}" for f in fixtures]
        with mock.patch.object(monitor, "_load_fixture", side_effect=fixtures), \
             mock.patch.object(monitor, "_load_env"), mock.patch.dict(os.environ, {"AF_API_KEY": ""}), \
             mock.patch.object(monitor, "_fetch_chandelier_bars", side_effect=AssertionError("回放拉取了日K")), \
             mock.patch.object(monitor, "_closed_raw_price", side_effect=AssertionError("回放拉取了昨收")), \
             mock.patch.object(trades, "get_conn", side_effect=AssertionError("回放读取了实盘数据库")):
            hits = monitor.replay(specs, persist_fixture=False)
        return [[hit["alert"] for hit in hits[spec]] for spec in specs]

    def test_batch_intraday_buy_changes_stop_only_on_following_day(self):
        first, second = self.batch_fixture(), self.batch_fixture("2026-11-18")
        second["prior_bars"].append(first["final_bar"])
        # 13:00 加仓后账面均价 11。10:00 的最低 9.80 和正式日 K 均应按底仓 10 核对。
        before, after = self.replay_days(first, second)
        self.assertEqual(before, [])
        self.assertEqual([a["alert_type"] for a in after], ["ch_stop"])
        self.assertIn("10.25", after[0]["detail"])
        first["final_bar"]["low"] = 9.2
        alert, = self.replay_days(first)[0]
        self.assertIn("9.25", alert["detail"])
        self.assertIn("日K核对", alert["detail"])

    def test_batch_current_snapshot_without_legs_and_missing_basis(self):
        fixture = self.batch_fixture()
        del fixture["prior_bars"]
        pos = fixture["position"]
        with self.assertLogs(monitor.log, level="WARNING") as warnings:
            self.assertEqual(self.replay_days(fixture), [[]])
        self.assertIn("prior_bars", " ".join(warnings.output))
        fixture["prior_bars"] = []
        with self.assertLogs(monitor.log, level="WARNING"):
            self.assertEqual(self.replay_days(fixture), [[]])
        pos.update(ch_asof="2026-11-17", ch_stop=9.25, ch_close=9.25, ch_basis_entry=10)
        self.assertEqual(self.replay_days(fixture), [[]])
        pos.update(ch_stop=10.30, ch_armed=True)
        alert, = self.replay_days(fixture)[0]
        self.assertIn("保本止损", alert["detail"])
        del pos["legs"]
        self.assertEqual(self.replay_days(fixture)[0][0]["alert_type"], "ch_stop")
        pos.update(ch_basis_verified=False)
        self.assertEqual(self.replay_days(fixture), [[]])

    def test_batch_split_applies_each_fill_scale_before_weighting(self):
        fixture = self.batch_fixture("2026-11-18")
        pos = fixture["position"]
        # 20 元买 100 股，除权后减半，再按 12 元买 50 股。账面 16，监控均价 11，N 折为 0.5。
        pos.update(atr_n=1, entry_price=16, stop_loss=14.5)
        pos["legs"][0].update(price=20)
        pos["legs"][1].update(quantity=50)
        pos["legs"].append(dict(side="sell", date="2026-11-17", time="10:00", price=11, quantity=50))
        fixture["prior_bars"] = [
            dict(date="2026-11-16", volume=100, high=8.1, low=7, close=8, scale=.4),
            dict(date="2026-11-17", volume=100, high=9.6, low=8, close=9.6, scale=.8),
        ]
        fixture["final_bar"]["scale"] = .8
        alert, = self.replay_days(fixture)[0]
        self.assertIn("10.25", alert["detail"])
        self.assertEqual(pos["legs"][0]["price"], 20)
        fixture["bars"][0]["low"] = fixture["final_bar"]["low"] = 10.3
        self.assertEqual(self.replay_days(fixture), [[]])

    def test_incomplete_scaled_history_skips_one_symbol_only(self):
        missing, incomplete, complete = [self.batch_fixture("2026-11-18") for _ in range(3)]
        for fixture in (missing, incomplete, complete):
            fixture["prior_bars"][0]["scale"] = 1
            fixture["final_bar"]["scale"] = 1
        incomplete["position"]["symbol"] = "000002.SZ"
        incomplete["prior_bars"].append(dict(date="2026-11-17", high=12, low=9, volume=50))
        complete["position"]["symbol"] = "000003.SZ"
        complete["prior_bars"].append(dict(date="2026-11-17", high=12, low=9, volume=50, scale=1))
        with self.assertLogs(monitor.log, level="WARNING") as warnings:
            first, second, third = self.replay_days(missing, incomplete, complete)
        self.assertEqual((first, second), ([], []))
        self.assertEqual(sum("分批买入缺少日K" in line for line in warnings.output), 2)
        self.assertIn("10.25", third[0]["detail"])

    def test_batch_pending_survives_changed_cost_but_not_reopening(self):
        first, second = self.batch_fixture(), self.batch_fixture("2026-11-18")
        first["position"].update(entry_price=10, legs=first["position"]["legs"][:1])
        first["bars"][0].update(price=9, high=9, low=9, open=9)
        first["final_bar"].update(high=9, low=9, open=9, close=9)
        del second["prior_bars"]
        first_hits, second_hits = self.replay_days(first, second)
        self.assertEqual([a["alert_type"] for a in first_hits], ["ch_pending"])
        self.assertEqual([a["alert_type"] for a in second_hits], ["ch_stop"])
        self.assertIn("开板", second_hits[0]["detail"])
        # 原交易已清仓，持仓详情仍会保留历史首买日。新一轮首买日不接续上一轮待开板。
        second["position"].update(ch_entry_date="2026-11-18", ch_asof="2026-11-18", ch_stop=11.25)
        del second["position"]["legs"]
        self.assertEqual(self.replay_days(first, second)[1], [])

    def test_batch_reopened_cycle_and_t_plus_one_use_only_current_fills(self):
        first, second = self.batch_fixture(), self.batch_fixture("2026-11-18")
        for fixture in (first, second):
            pos = fixture["position"]
            pos["entry_price"] = 12
            pos["legs"].insert(1, dict(side="sell", date="2026-11-17", time="10:30", price=10, quantity=100))
            pos.update(ch_pending="旧仓已封板", ch_pending_day="2026-11-16")
        second["prior_bars"].append(first["final_bar"])
        before, after = self.replay_days(first, second)
        self.assertEqual(before, [])
        self.assertEqual([a["alert_type"] for a in after], ["ch_stop"])
        self.assertIn("11.25", after[0]["detail"])
        self.assertNotIn("开板", after[0]["detail"])

    def test_batch_latest_reopening_does_not_hide_earlier_cycle(self):
        legs = [
            dict(side="buy", date="2026-11-16", price=10, quantity=100),
            dict(side="sell", date="2026-11-18", price=11, quantity=100),
            dict(side="buy", date="2026-11-19", price=12, quantity=100),
        ]
        fixtures = [self.batch_fixture(f"2026-11-{d}") for d in (13, 17, 18, 19, 20)]
        for fixture in fixtures:
            fixture["position"].update(legs=legs, ch_entry_date="2026-11-19", entry_price=12,
                                       ch_pending="历史封板", ch_pending_day="2026-11-20")
            fixture["bars"][0]["low"] = 9.20
        fixtures[-1]["position"]["ch_pending_day"] = "2026-11-17"
        fixtures[-1]["prior_bars"].append(dict(date="2026-11-19", high=12, low=10, volume=500))
        before, first, closed, reopened, second = self.replay_days(*fixtures)
        self.assertEqual((before, closed, reopened), ([], [], []))
        for hits, stop in ((first, "9.25"), (second, "11.25")):
            self.assertEqual([a["alert_type"] for a in hits], ["ch_stop"])
            self.assertIn(stop, hits[0]["detail"])
            self.assertNotIn("开板", hits[0]["detail"])

    def test_verified_batch_snapshot_survives_unverified_history_rebuild(self):
        for intraday in (True, False):
            with self.subTest(intraday=intraday):
                fixture = self.batch_fixture()
                fixture["prior_bars"][0]["scale"] = 1
                del fixture["position"]["prev_close"]
                fixture["final_bar"]["low"] = 9.20
                if intraday:
                    fixture["bars"][0]["low"] = 9.20
                # 只有历史复权倍率，缺当天倍率和昨收，重算结果本身不能用于判定。
                self.assertEqual(self.replay_days(fixture), [[]])
                fixture["position"].update(ch_asof="2026-11-17", ch_stop=9.25, ch_close=9.25,
                                           ch_basis_verified=True, ch_basis_entry=10)
                alert, = self.replay_days(fixture)[0]
                self.assertEqual(alert["alert_type"], "ch_stop")
                self.assertIn("9.25", alert["detail"])
                self.assertEqual("日K核对" in alert["detail"], not intraday)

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
