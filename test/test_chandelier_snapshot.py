"""吊灯快照价格口径、日K完整性与取数期间的并发编辑。"""
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import market
import monitor
import trades
import chandelier


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_db = trades._db_path
        self.addCleanup(setattr, trades, "_db_path", old_db)
        trades.init_db(os.path.join(tmp.name, "trades.db"))
        with mock.patch.object(trades, "PBKDF2_ITERATIONS", 1000):
            uid = trades.create_user("alice", "secret123", is_admin=True)
        mid = trades.create_model("吊灯", "", 15, "chandelier")
        with mock.patch.object(market, "get_daily_bar", return_value={
            "date": "2026-11-16", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100
        }):
            self.pos = trades.create_trade(uid, {
                "symbol": "000001.SZ", "name": "平安银行", "status": "open",
                "entry_price": 10, "quantity": 100, "entry_date": "2026-11-16",
                "entry_reason": "其他", "model_id": mid, "atr_n": 0.5,
            })
        self.now = datetime(2026, 11, 18, 9, 5)
        self.rows = pd.DataFrame(
            [[10, 8, 10, 100], [12, 9, 11, 100]],
            columns=["high", "low", "close", "volume"],
            index=pd.to_datetime(["2026-11-16", "2026-11-17"]),
        )

    def position(self):
        return trades.list_monitored_positions()[0]

    def morning(self, supply):
        with mock.patch.object(market, "fetch_kline_ex", side_effect=supply):
            return monitor.check_chandelier_morning(self.now, notify=False)

    def test_partial_history_is_retried_and_halted_previous_day_is_covered(self):
        self.assertEqual(self.morning(lambda *a, **kw: (self.rows.iloc[:1], "", "")), [])
        self.assertIsNone(self.position()["ch_asof"])
        self.assertEqual(len(self.morning(lambda *a, **kw: (self.rows, "", ""))), 1)
        pos = self.position()
        self.assertAlmostEqual(pos["ch_stop"], 10.30)
        self.assertAlmostEqual(pos["ch_close"], 10.60)
        halted = self.rows.copy()
        halted.loc[halted.index[-1], "volume"] = 0
        with mock.patch.object(market, "fetch_kline_ex", return_value=(halted, "", "")):
            levels = monitor.chandelier_levels_for_day(self.pos, "2026-11-18", require_target=False)
        self.assertEqual(levels["held"], 1)
        self.assertEqual(levels["stop"], 9.25)

    def test_no_mixed_raw_and_adjusted_price_units_on_split(self):
        raw = self.rows.copy()
        raw.loc[pd.Timestamp("2026-11-18")] = [5.8, 5.4, 5.5, 100]
        adj = raw.copy()
        adj.loc[self.rows.index, ["high", "low", "close"]] *= 0.5
        # 模拟历史回查时标的随后又送转一次，目标日 qfq/raw 本身也不再是 1。
        adj[["high", "low", "close"]] *= 0.8
        def history(sym, period, count, adjust, end_time):
            self.assertEqual(datetime.fromtimestamp(end_time/1000, monitor._CST).date().isoformat(),
                             "2026-11-18")
            return raw if adjust == "none" else adj
        with mock.patch.object(market, "fetch_af_history", side_effect=history):
            result = monitor.chandelier_levels_for_day(self.pos, "2026-11-18")
        self.assertAlmostEqual(result["stop"], 5.15)
        self.assertAlmostEqual(result["close"], 5.30)
        self.assertAlmostEqual(result["reference_close"], 5.50)
        self.assertAlmostEqual(result["entry_scale"], 0.5)
        self.assertTrue(result["basis_verified"])

    def test_opening_reference_rebases_cached_history_once_and_survives_restart(self):
        self.morning(lambda *args, **kw: (self.rows, "", ""))
        morning = self.position()
        self.assertFalse(morning["ch_basis_verified"])
        self.assertIsNone(monitor.align_chandelier_quote(morning, {}, "2026-11-18"))
        monitor.align_chandelier_quote(morning, {"prev_close": 5.5}, "2026-11-18")
        aligned = self.position()
        self.assertTrue(aligned["ch_basis_verified"])
        self.assertAlmostEqual(aligned["ch_close"], 5.30)
        self.assertAlmostEqual(aligned["ch_stop"], 5.15)
        self.assertAlmostEqual(aligned["ch_entry_scale"], 0.5)
        self.assertEqual(monitor.align_chandelier_quote(aligned, {"prev_close": 5.5}, "2026-11-18"), aligned)
        queued, = trades.due_chandelier_closes("2026-11-18")
        self.assertAlmostEqual(queued["ch_stop"], 5.15)

    def test_entry_day_snapshot_does_not_ratchet_before_first_sellable_day(self):
        bars = [{"date": "2026-11-13", "high": 13, "low": 12, "volume": 100}]
        entry = chandelier.compute_levels(10, 0.5, "000001.SZ", bars, "2026-11-16", "2026-11-16")
        self.assertEqual(entry["close"], 9.25)
        bars.append({"date": "2026-11-16", "high": 12, "low": 9.5, "volume": 100})
        first = chandelier.compute_levels(10, 0.5, "000001.SZ", bars, "2026-11-17", "2026-11-16")
        self.assertEqual(first["close"], 9.5)

    def test_history_failure_keeps_verified_old_protection_in_comparable_units(self):
        trades.save_chandelier_snapshot(self.pos["id"], "2026-11-17", {
            "stop": 10.30, "armed": True, "close": 10.60, "reason": "吊灯回撤",
            "held": 1, "expire": False, "entry_scale": 1, "basis_verified": True,
        })
        old = self.position()
        with mock.patch.object(monitor, "_closed_raw_price", return_value=11):
            aligned = monitor.align_chandelier_quote(old, {"prev_close": 5.50}, "2026-11-18")
        self.assertEqual(monitor._chandelier_today(aligned, "2026-11-18")[:3], (5.15, True, 5.30))
        self.assertEqual(self.position()["ch_asof"], "2026-11-17")
        with mock.patch.object(monitor, "_closed_raw_price", return_value=None):
            self.assertIsNone(monitor.align_chandelier_quote(old, {"prev_close": 5.50}, "2026-11-18"))

    def test_changed_n_during_fetch_rejects_stale_write_and_retries(self):
        def supply(*args, **kw):
            if kw["adjust"] == "none":
                with mock.patch.object(market, "get_daily_bar", return_value={
                    "date": "2026-11-16", "open": 10, "high": 11, "low": 9,
                    "close": 10, "volume": 100,
                }):
                    trades.update_trade(self.pos["user_id"], self.pos["id"], {"atr_n": 1.0})
            return self.rows, "", ""
        self.assertEqual(self.morning(supply), [])
        self.assertIsNone(self.position()["ch_asof"])
        self.morning(lambda *a, **kw: (self.rows, "", ""))
        self.assertEqual(self.position()["ch_stop"], 8.50)

    def test_same_day_legacy_snapshot_is_rebuilt_across_split(self):
        conn = trades.get_conn()
        with conn:
            conn.execute("UPDATE trades SET ch_asof='2026-11-18', ch_close=12, ch_stop=10.3, ch_armed=1")
        conn.close()
        forward = self.rows.copy()
        forward[["high", "low", "close"]] *= 0.5
        self.morning(lambda *args, **kw: (self.rows if kw["adjust"] == "none" else forward, "", ""))
        pos = self.position()
        self.assertAlmostEqual(pos["ch_stop"], 5.15)
        self.assertAlmostEqual(pos["ch_close"], 5.30)
        self.assertAlmostEqual(pos["ch_entry_scale"], 0.5)
