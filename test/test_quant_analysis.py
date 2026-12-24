# -*- coding: utf-8 -*-
"""量化分析引擎与 /api/analysis/quant。

覆盖平仓结算 / 逐日盯市、批次逐腿、费用对齐、跨起始日、用户隔离、
夏普与回撤, 以及接口鉴权和参数校验。

运行:
    venv/Scripts/python.exe -u visual/test/test_quant_analysis.py
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from unittest import mock

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import quant_analysis  # noqa: E402
import trades  # noqa: E402

trades.PBKDF2_ITERATIONS = 1000

_BAR = {"high": 99999.0, "low": 0.01, "volume": 1_000_000, "open": 10.0, "close": 10.0}


def _bar(symbol, date_str):
    return dict(_BAR, date=str(date_str)[:10])


def _bars(symbol, dates):
    return {str(d)[:10]: dict(_BAR, date=str(d)[:10]) for d in dates}


def _ui_legs(*legs):
    """笔数序第 1…第 N, 转成入库接口要求的「最新在上」。"""
    return list(reversed(legs))


class AnalysisTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self._tmp.name, "analysis.db")
        trades.init_db(self.db_path)
        trades.PBKDF2_ITERATIONS = 1000
        self._bar_patch = mock.patch("market.get_daily_bar", side_effect=_bar)
        self._bar_patch.start()
        self.addCleanup(self._bar_patch.stop)
        self._bars_patch = mock.patch("market.get_daily_bars", side_effect=_bars)
        self._bars_patch.start()
        self.addCleanup(self._bars_patch.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def _user(self, name="alice"):
        return trades.create_user(name, "secret123")

    def _closed(self, uid, **overrides):
        body = {
            "symbol": "000001.SZ", "name": "平安银行", "status": "closed",
            "entry_price": 10.0, "exit_price": 11.0, "quantity": 100,
            "entry_date": "2026-01-05", "exit_date": "2026-01-07",
            "entry_reason": "突破买入", "exit_reason": "止盈(达到目标价)",
        }
        body.update(overrides)
        return trades.create_trade(uid, body)

    def _batch(self, uid, legs, **overrides):
        body = {"type": "batch", "symbol": "000001.SZ", "name": "平安银行", "legs": _ui_legs(*legs)}
        body.update(overrides)
        return trades.create_trade(uid, body)

    def _run(self, uid, **kwargs):
        kwargs.setdefault("today", "2026-01-09")
        kwargs.setdefault("deduct_fees", False)
        return quant_analysis.compute_quant_analysis(uid, **kwargs)


class TestModelPositionStats(AnalysisTestCase):
    def test_only_selected_closed_trades_and_same_fee_basis_as_quant(self):
        uid = self._user()
        other_uid = self._user("bob")
        mid, other_mid = [m["id"] for m in trades.list_models(active_only=True)[:2]]
        self._closed(uid, model_id=mid, exit_price=12)
        self._batch(uid, [
            {"side": "buy", "price": 10, "quantity": 100, "date": "2026-01-05"},
            {"side": "sell", "price": 9, "quantity": 100, "date": "2026-01-07"},
        ], model_id=mid)
        self._batch(uid, [
            {"side": "buy", "price": 10, "quantity": 200, "date": "2026-01-05"},
            {"side": "sell", "price": 15, "quantity": 100, "date": "2026-01-07"},
        ], model_id=mid)
        self._closed(uid, model_id=other_mid, exit_price=9)
        self._closed(uid, exit_price=9)
        self._closed(other_uid, model_id=mid, exit_price=9)
        full = self._run(uid, model_id=mid, deduct_fees=True)["summary"]
        with mock.patch.object(quant_analysis, "_analyze", side_effect=AssertionError("full report")):
            light = quant_analysis.compute_model_position_stats(uid, str(mid))
            unassigned = quant_analysis.compute_model_position_stats(uid, "none")
        self.assertEqual(light["closed_count"], 2)
        self.assertEqual(light["win_rate"], 50)
        self.assertEqual(light["closed_count"], full["closed_count"])
        self.assertEqual(round(light["win_rate"], 2), full["win_rate"])
        self.assertEqual(round(light["payoff_ratio"], 2), full["payoff_ratio"])
        self.assertEqual(unassigned, {"closed_count": 1, "win_rate": 0, "payoff_ratio": None})

    def test_position_stats_keep_precision_near_break_even(self):
        uid = self._user()
        with mock.patch.object(trades, "get_user_fees", return_value=None):
            for _ in range(22):
                self._closed(uid, exit_price=10.136)
            for _ in range(3):
                self._closed(uid, exit_price=9)
            summary = quant_analysis.compute_model_position_stats(uid, "none")
        self.assertEqual(summary["closed_count"], 25)
        self.assertAlmostEqual(summary["win_rate"], 88)
        self.assertAlmostEqual(summary["payoff_ratio"], 0.136)
        p = summary["win_rate"] / 100
        self.assertLess(p - (1 - p) / summary["payoff_ratio"], 0)

    def test_position_stats_do_not_round_fractional_win_rate(self):
        uid = self._user()
        with mock.patch.object(trades, "get_user_fees", return_value=None):
            self._closed(uid, exit_price=10.5)
            self._closed(uid, exit_price=10.5)
            self._closed(uid, exit_price=9)
            summary = quant_analysis.compute_model_position_stats(uid, "none")
        self.assertAlmostEqual(summary["win_rate"], 200 / 3)
        self.assertEqual(summary["payoff_ratio"], 0.5)


class TestRealizedCurve(AnalysisTestCase):
    def test_new_year_axis_and_missing_calendar(self):
        uid = self._user()
        window = dict(start="2026-12-31", end="2027-01-04", today="2027-01-04")
        out = self._run(uid, **window)
        self.assertEqual(out["curve"]["dates"], ["2026-12-31", "2027-01-04"])
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None)
        calendar = quant_analysis.cn_calendar
        fetch = mock.Mock()
        for function in ("days", "previous_day"):
            with self.subTest(function=function), mock.patch.object(
                calendar, function, side_effect=calendar.CalendarUnavailable("missing year"),
            ), self.assertRaises(calendar.CalendarUnavailable):
                self._run(uid, mode="mtm", bar_fetcher=fetch, **window)
            fetch.assert_not_called()

    def test_mtm_previous_day_only_needed_for_existing_positions(self):
        uid = self._user()
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None)
        calendar = quant_analysis.cn_calendar
        with mock.patch.object(calendar, "previous_day", side_effect=calendar.CalendarUnavailable("missing year")):
            self._run(uid, start="2026-01-05", end="2026-01-06", mode="mtm", bar_fetcher=_bars)
        fetch = mock.Mock(return_value={})
        self._run(uid, start="2027-01-01", end="2027-01-04", today="2027-01-04",
                  mode="mtm", bar_fetcher=fetch)
        fetch.assert_called_once_with("000001.SZ", ["2026-12-31", "2027-01-04"])

    def test_later_sales_are_excluded_from_historical_summary_curve_and_details(self):
        uid = self._user()
        self._batch(uid, [
            {"side": "buy", "price": 10, "quantity": 200, "date": "2026-01-05"},
            {"side": "sell", "price": 11, "quantity": 100, "date": "2026-01-06"},
            {"side": "sell", "price": 12, "quantity": 100, "date": "2026-01-09"},
        ])
        self._closed(uid, exit_date="2026-01-09")
        early = self._run(uid, start="2026-01-05", end="2026-01-07")
        self.assertEqual(early["summary"]["open_count"], 2)
        self.assertEqual(early["summary"]["open_cost"], 2000)
        self.assertEqual(early["summary"]["open_partial_pnl"], 100)
        self.assertEqual(early["summary"]["total_pnl"], 100)
        self.assertTrue(all(row["status"] == "open" and row["exit_date"] is None for row in early["trades"]))
        batch = next(row for row in early["trades"] if row["type"] == "batch")
        self.assertEqual((batch["leg_count"], batch["quantity"], batch["pnl"]), (2, 100, 100))
        final = self._run(uid, start="2026-01-05", end="2026-01-09")
        self.assertEqual(final["summary"]["closed_count"], 2)
        self.assertEqual(final["summary"]["total_pnl"], 400)

    def test_simple_pnl_lands_on_exit_day_and_position_clears(self):
        uid = self._user()
        self._closed(uid, entry_price=10, exit_price=12, quantity=1000,
                     entry_date="2026-01-05", exit_date="2026-01-07")
        out = self._run(uid, start="2026-01-05", end="2026-01-07", capital=100000)
        curve = {day: eq for day, eq in zip(out["curve"]["dates"], out["curve"]["equity"])}
        pos = {day: pct for day, pct in zip(out["curve"]["dates"], out["curve"]["pos_pct"])}
        self.assertEqual(curve["2026-01-05"], 100000)
        self.assertEqual(curve["2026-01-06"], 100000)
        self.assertEqual(curve["2026-01-07"], 102000)
        self.assertEqual(out["summary"]["total_pnl"], 2000)
        self.assertEqual(out["summary"]["end_nav"], 1.02)
        self.assertAlmostEqual(pos["2026-01-05"], 10.0, places=2)
        self.assertAlmostEqual(pos["2026-01-06"], 10.0, places=2)
        self.assertEqual(pos["2026-01-07"], 0)
        self.assertEqual(out["curve"]["hold_count"][0], 1)
        self.assertEqual(out["summary"]["closed_count"], 1)
        self.assertEqual(out["summary"]["win_rate"], 100)

    def test_batch_sell_legs_sum_to_official_pnl(self):
        uid = self._user()
        legs = [
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-01-05", "time": "09:30"},
            {"side": "buy", "price": 12.0, "quantity": 500, "date": "2026-01-06", "time": "09:30"},
            {"side": "sell", "price": 15.0, "quantity": 800, "date": "2026-01-07", "time": "14:00", "reason": "减仓"},
            {"side": "sell", "price": 16.0, "quantity": 700, "date": "2026-01-08", "time": "14:00", "reason": "清仓"},
        ]
        created = self._batch(uid, legs)
        stored = trades.get_trade(uid, created["id"])
        official = trades._trade_metrics(
            stored, fee_config=trades.get_user_fees(uid), deduct_fees=True,
        )["pnl"]
        out = self._run(uid, start="2026-01-05", end="2026-01-08", capital=100000, deduct_fees=True)
        self.assertEqual(out["summary"]["total_pnl"], official)
        self.assertEqual(out["summary"]["closed_count"], 1)
        self.assertEqual(out["summary"]["by_exit_reason"] if False else out["by_exit_reason"][0]["reason"], "清仓")
        self.assertEqual(out["trades"][0]["leg_count"], 4)
        self.assertEqual(out["trades"][0]["type"], "batch")

    def test_batch_without_fees_splits_across_sell_days(self):
        uid = self._user()
        legs = [
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-01-05", "time": "09:30"},
            {"side": "buy", "price": 12.0, "quantity": 500, "date": "2026-01-06", "time": "09:30"},
            {"side": "sell", "price": 15.0, "quantity": 800, "date": "2026-01-07", "time": "14:00"},
            {"side": "sell", "price": 16.0, "quantity": 700, "date": "2026-01-08", "time": "14:00"},
        ]
        self._batch(uid, legs)
        out = self._run(uid, start="2026-01-05", end="2026-01-08")
        curve = dict(zip(out["curve"]["dates"], out["curve"]["equity"]))
        self.assertEqual(out["summary"]["total_pnl"], 7200)
        self.assertAlmostEqual(curve["2026-01-07"] - curve["2026-01-06"], 3466.67, places=2)
        self.assertAlmostEqual(curve["2026-01-08"] - curve["2026-01-07"], 3733.33, places=2)

    def test_open_batch_partial_sell_is_in_nav_not_win_rate(self):
        uid = self._user()
        legs = [
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-01-05", "time": "09:30"},
            {"side": "buy", "price": 12.0, "quantity": 500, "date": "2026-01-06", "time": "09:30"},
            {"side": "sell", "price": 15.0, "quantity": 800, "date": "2026-01-07", "time": "14:00"},
        ]
        created = self._batch(uid, legs)
        self.assertEqual(created["status"], "open")
        out = self._run(uid, start="2026-01-05", end="2026-01-08")
        self.assertEqual(out["summary"]["total_pnl"], created["pnl"])
        self.assertEqual(out["summary"]["closed_count"], 0)
        self.assertEqual(out["summary"]["open_count"], 1)
        self.assertIsNone(out["summary"]["win_rate"])
        self.assertGreater(out["summary"]["open_partial_pnl"], 0)
        self.assertTrue(any("未计入胜率" in note for note in out["notes"]))
        # 减仓后还剩 700 股, 均价约 10.6667
        pos = dict(zip(out["curve"]["dates"], out["curve"]["pos_pct"]))
        self.assertGreater(pos["2026-01-08"], 0)
        self.assertLess(pos["2026-01-08"], pos["2026-01-06"])

    def test_open_batch_does_not_book_later_buy_fees_on_earlier_sell(self):
        uid = self._user()
        legs = [
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-01-05", "time": "09:30"},
            {"side": "sell", "price": 12.0, "quantity": 1000, "date": "2026-01-06", "time": "14:00"},
            {"side": "buy", "price": 11.0, "quantity": 1000, "date": "2026-01-08", "time": "09:30"},
        ]
        self._batch(uid, legs)
        fees = trades.get_user_fees(uid)
        buy1 = trades._calc_side_fees("000001.SZ", "buy", 10.0, 1000, fees)["total"]
        sell = trades._calc_side_fees("000001.SZ", "sell", 12.0, 1000, fees)["total"]
        out = self._run(uid, start="2026-01-05", end="2026-01-06", deduct_fees=True)
        self.assertAlmostEqual(out["summary"]["total_pnl"], round(2000 - buy1 - sell, 2), places=2)

    def test_window_starts_after_first_sell_keeps_only_later_leg(self):
        uid = self._user()
        legs = [
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-01-05", "time": "09:30"},
            {"side": "buy", "price": 12.0, "quantity": 500, "date": "2026-01-06", "time": "09:30"},
            {"side": "sell", "price": 15.0, "quantity": 800, "date": "2026-01-07", "time": "14:00"},
            {"side": "sell", "price": 16.0, "quantity": 700, "date": "2026-01-08", "time": "14:00"},
        ]
        self._batch(uid, legs)
        out = self._run(uid, start="2026-01-08", end="2026-01-08")
        self.assertEqual(out["summary"]["total_pnl"], 3733.33)
        self.assertEqual(out["summary"]["closed_count"], 1)

    def test_same_day_round_trip_counts_as_t(self):
        uid = self._user()
        legs = [
            {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-01-05", "time": "09:30"},
            {"side": "sell", "price": 10.5, "quantity": 500, "date": "2026-01-05", "time": "14:00"},
        ]
        self._batch(uid, legs)
        out = self._run(uid, start="2026-01-05", end="2026-01-05")
        self.assertEqual(out["summary"]["total_pnl"], 250)
        self.assertEqual(out["summary"]["t_stats"]["count"], 1)
        self.assertEqual(out["summary"]["t_stats"]["positive"], 1)
        self.assertEqual(out["summary"]["t_stats"]["success"], 1)
        self.assertEqual(out["curve"]["pos_pct"][-1], 0)

    def test_partial_times_use_recorded_order_when_needed_in_replay_and_t_stats(self):
        uid = self._user()
        self._batch(uid, [
            {"side": "buy", "price": 10, "quantity": 200, "date": "2026-01-05", "time": "10:03:27"},
            {"side": "sell", "price": 12, "quantity": 100, "date": "2026-01-05"},
            {"side": "buy", "price": 10, "quantity": 100, "date": "2026-01-06", "time": "10:03:27"},
            {"side": "sell", "price": 11, "quantity": 100, "date": "2026-01-06"},
        ])
        first = self._run(uid, start="2026-01-05", end="2026-01-05")["summary"]
        self.assertEqual(first["total_pnl"], 200)
        self.assertEqual(first["t_stats"]["positive"], 1)
        # 6 日开盘还有 100 股，仍可沿用旧顺序，先卖出再买回。
        second = self._run(uid, start="2026-01-06", end="2026-01-06")["summary"]
        self.assertEqual(second["total_pnl"], 100)
        self.assertEqual(second["t_stats"]["reverse"], 1)
        self.assertEqual(second["t_stats"]["count"], 1)


class TestFinancing(AnalysisTestCase):
    def _partial_sales(self, uid):
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 3600, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 1200},
            {"side": "sell", "date": "2025-12-10", "price": 10, "quantity": 2400},
        ])

    @staticmethod
    def _flat(symbol, dates):
        return {day: {"close": 10.0} for day in dates}

    def test_simple_weekend_fee_and_toggle(self):
        uid = self._user()
        self._closed(uid, entry_date="2025-12-05", exit_date="2025-12-08",
                     quantity=3600, exit_price=10, financing_rate=0.0699)
        trades.update_user_fees(uid, {"financing_rate": 0.05})
        for mode in ("realized", "mtm"):
            net = self._run(uid, mode=mode, deduct_fees=True, end="2025-12-08", bar_fetcher=self._flat)
            self.assertEqual(net["summary"]["total_financing_interest"], 20.97)
            self.assertEqual(net["summary"]["total_fees"], 49.69)
            self.assertEqual(net["summary"]["total_pnl"], -49.69)
            self.assertEqual(net["trades"][0]["financing_rate"], 0.0699)
            self.assertEqual(net["trades"][0]["financing_interest"], 20.97)
            gross = self._run(uid, mode=mode, deduct_fees=False, end="2025-12-08", bar_fetcher=self._flat)
            self.assertEqual(gross["summary"]["total_financing_interest"], 0)
            self.assertEqual(gross["summary"]["total_fees"], 0)
            self.assertEqual(gross["summary"]["total_pnl"], 0)
            self.assertEqual(gross["trades"][0]["financing_interest"], 0)
        # 截止周日的明细计两天，平仓曲线只能看到买入，尚未结息。
        early = self._run(uid, end="2025-12-07", deduct_fees=True)
        self.assertEqual(early["summary"]["total_financing_interest"], 0)
        self.assertEqual(early["trades"][0]["financing_interest"], 13.98)
        self.assertEqual(early["trades"][0]["fees"], 19.34)

    def test_realized_books_only_settled_interest_on_each_sale(self):
        uid = self._user()
        self._partial_sales(uid)
        # 只扣融资利息，分开检查周一减仓和周三清仓。
        opts = dict(deduct_fees=True, fee_config={"commission_rate_stock": 0.0})
        early = self._run(uid, end="2025-12-09", **opts)
        self.assertEqual(early["summary"]["total_fees"], 6.99)
        self.assertEqual(early["summary"]["open_partial_pnl"], -6.99)
        trade = early["trades"][0]
        self.assertEqual(trade["financing_interest"], 25.63)
        self.assertEqual(trade["fees"], 25.63)
        self.assertEqual(trade["legs"][0]["financing_rate"], 0.0699)
        self.assertEqual(trade["legs"][1]["fee"], 6.99)
        self.assertEqual(trade["legs"][1]["financing_interest"], 6.99)
        full = self._run(uid, end="2025-12-10", **opts)
        self.assertEqual(full["curve"]["equity"], [100000, 99993.01, 99993.01, 99969.71])
        self.assertEqual(full["summary"]["total_financing_interest"], 30.29)
        self.assertEqual(full["trades"][0]["legs"][2]["financing_interest"], 23.30)
        last = self._run(uid, start="2025-12-10", end="2025-12-10", **opts)
        self.assertEqual(last["summary"]["total_financing_interest"], 23.30)
        self.assertEqual(last["summary"]["total_pnl"], -23.30)

    def test_mtm_accrues_only_after_previous_close_and_does_not_charge_sale_twice(self):
        uid = self._user()
        self._partial_sales(uid)
        opts = dict(mode="mtm", deduct_fees=True, fee_config={"commission_rate_stock": 0.0},
                    end="2025-12-10", bar_fetcher=self._flat)
        full = self._run(uid, compare=True, **opts)
        self.assertEqual(full["curve"]["equity"], [100000, 99979.03, 99974.37, 99969.71])
        self.assertEqual(full["summary"]["total_financing_interest"], 30.29)
        self.assertEqual(full["model_comparison"][0]["summary"]["total_pnl"], -30.29)
        monday = self._run(uid, start="2025-12-08", **opts)
        self.assertEqual(monday["curve"]["equity"][0], 99979.03)
        last = self._run(uid, start="2025-12-10", **opts)
        self.assertEqual(last["summary"]["total_fees"], 4.66)
        self.assertEqual(last["summary"]["total_financing_interest"], 4.66)
        self.assertEqual(last["summary"]["total_pnl"], -4.66)
        self.assertEqual(last["trades"][0]["financing_interest"], 30.29)

    def test_model_stats_and_full_report_count_net_losses_after_interest(self):
        uid = self._user()
        self._closed(uid, entry_date="2025-12-05", exit_date="2025-12-08",
                     quantity=3600, exit_price=10.01, financing_rate=0.0699)
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 3600, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-08", "price": 10.01, "quantity": 3600},
        ])
        self.assertEqual(self._run(uid, deduct_fees=False)["summary"]["win_rate"], 100)
        self.assertEqual(self._run(uid, deduct_fees=True)["summary"]["win_rate"], 0)
        self.assertEqual(quant_analysis.compute_model_position_stats(uid, "none")["win_rate"], 0)

    def test_reopening_cannot_move_the_first_close_rounding_to_a_later_sale(self):
        for rate in (None, 0.0699):
            uid = self._user("reopen_cash" if rate is None else "reopen_financed")
            self._batch(uid, [
                {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 2400, "financing_rate": 0.0699},
                {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 100},
                {"side": "sell", "date": "2025-12-09", "price": 10, "quantity": 2300},
                {"side": "buy", "date": "2025-12-16", "price": 10, "quantity": 500, "financing_rate": rate},
                {"side": "sell", "date": "2025-12-17", "price": 10, "quantity": 500},
            ])
            for end in ("2025-12-09", "2025-12-16", "2025-12-17"):
                with self.subTest(rate=rate, end=end):
                    out = self._run(uid, end=end, deduct_fees=True)
                    curve = dict(zip(out["curve"]["dates"], out["curve"]["equity"]))
                    self.assertAlmostEqual(curve["2025-12-09"] - curve["2025-12-08"], -39.62)
                    self.assertEqual(curve["2025-12-09"], 99954.07)
                    expected = -45.93 if end < "2025-12-17" else (-59.50 if rate else -58.53)
                    self.assertEqual(out["summary"]["total_pnl"], expected)
                    self.assertEqual(out["trades"][0]["window_pnl"], expected)

    def test_same_day_reopen_and_partial_sale_preserve_each_cycle(self):
        uid = self._user()
        # 首轮逐日舍入会得 -12.06 和 -7.55，官方合计 -19.60，尾差须补在 9 日。
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 400, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 300},
            {"side": "sell", "date": "2025-12-09", "price": 10, "quantity": 100},
            {"side": "buy", "date": "2025-12-09", "price": 10, "quantity": 500, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-09", "price": 10, "quantity": 100},
            {"side": "sell", "date": "2025-12-10", "price": 10, "quantity": 400},
        ])
        for end in ("2025-12-09", "2025-12-10"):
            # 9 日首轮结清 -7.54，第二轮减仓 -6.52，尚未卖出的 400 股暂不分摊买入费用。
            out = self._run(uid, start="2025-12-09", end=end, deduct_fees=True)
            self.assertEqual(out["curve"]["equity"][0], 99985.94)
            self.assertEqual(out["trades"][0]["window_pnl"], -14.06 if end == "2025-12-09" else -25.92)

    def test_first_financing_after_cash_cycles_preserves_older_closes(self):
        uid = self._user()
        # 自有资金前两轮各 -0.5251，原有整批净盈亏 -1.05。
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-01", "price": 10, "quantity": 100},
            {"side": "sell", "date": "2025-12-02", "price": 10.1, "quantity": 100},
            {"side": "buy", "date": "2025-12-03", "price": 10, "quantity": 100},
            {"side": "sell", "date": "2025-12-04", "price": 10.1, "quantity": 100},
            {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 3600, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 3600},
        ])
        for mode in ("realized", "mtm"):
            opts = dict(mode=mode, deduct_fees=True, bar_fetcher=self._flat)
            cash = self._run(uid, end="2025-12-04", **opts)
            full = self._run(uid, end="2025-12-08", **opts)
            self.assertEqual(cash["summary"]["total_pnl"], -1.05)
            self.assertEqual(full["curve"]["equity"][:4], cash["curve"]["equity"])
            self.assertEqual(full["summary"]["total_pnl"], -50.74)

    def _assert_closed_totals(self, uid, end, interest, pnl):
        stats = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
        self.assertEqual((stats["total_financing_interest"], stats["total_pnl"]), (interest, pnl))
        for mode in ("realized", "mtm"):
            out = self._run(uid, mode=mode, end=end, deduct_fees=True, bar_fetcher=self._flat)
            for key in ("total_financing_interest", "total_fees", "total_pnl"):
                self.assertEqual(out["summary"][key], stats[key], (mode, key))
            self.assertEqual(out["trades"][0]["financing_interest"], interest)
            self.assertEqual(out["trades"][0]["window_pnl"], pnl)

    def test_two_financed_buys_use_buy_time_for_later_repayments(self):
        uid = self._user()
        # 第二笔先录入，成交时刻决定 8 日先还 10 元那笔，12 日再还 10.50 元那笔。
        buy = dict(side="buy", date="2025-12-05", quantity=3600, financing_rate=0.0699)
        sell = dict(side="sell", price=10, quantity=3600)
        self._batch(uid, [dict(buy, time="14:00", price=10.50), dict(buy, time="09:35", price=10),
                          dict(sell, date="2025-12-08"), dict(sell, date="2025-12-12")])
        self._assert_closed_totals(uid, "2025-12-12", 72.35, -1929.80)

    def test_intraday_funding_and_sale_permutations_reconcile_across_reports(self):
        friday, monday = "2025-12-05", "2025-12-08"
        actions = {
            "finance": dict(side="buy", quantity=600, financing_rate=0.0699),
            "cash": dict(side="buy", quantity=300),
            "sale": dict(side="sell", quantity=700),
        }
        for i, order in enumerate(permutations(actions)):
            with self.subTest(order=order):
                uid = self._user(f"order{i}")
                intraday = [dict(actions[key], date=friday, price=10, time=time)
                            for key, time in zip(order, ("09:35", "10:35", "13:20"))]
                self._batch(uid, [
                    dict(side="buy", date="2025-12-04", time="09:40", quantity=300,
                         price=9, financing_rate=0.036),
                    dict(side="buy", date="2025-12-04", time="10:00", quantity=600, price=10),
                    intraday[2], intraday[0], intraday[1],  # 故意错序录入
                    dict(side="sell", date=monday, time="10:05", quantity=1100, price=10),
                ])
                # 周五先还旧融资 300 股，利息 0.27。若新融资早于卖出，还会多还 400 股。
                repaid_new = order.index("finance") < order.index("sale")
                records, _ = trades.list_trades(uid, fee_config=trades.DEFAULT_FEES)
                self.assertEqual(records[0]["fee_breakdown"]["financing_interest"], 1.435 if repaid_new else 3.765)
                interest, pnl = (1.44, 259.21) if repaid_new else (3.77, 256.88)
                self._assert_closed_totals(uid, monday, interest, pnl)
                friday_out = self._run(uid, end=friday, deduct_fees=True)
                self.assertEqual(friday_out["summary"]["total_financing_interest"], 0.27)
                legs = friday_out["trades"][0]["legs"]
                self.assertEqual([leg["time"] for leg in legs[2:]], ["09:35", "10:35", "13:20"])
                self.assertEqual([leg["financing_interest"] for leg in legs if leg["side"] == "sell"], [0.27])
                # 周一按前收 10 元结算，仅计 200 或 600 股的周末利息和卖出费用。
                monday_out = self._run(uid, start=monday, end=monday, mode="mtm",
                                       deduct_fees=True, bar_fetcher=self._flat)
                self.assertEqual(monday_out["summary"]["total_financing_interest"], 1.17 if repaid_new else 3.50)
                self.assertEqual(monday_out["summary"]["total_pnl"], -11.78 if repaid_new else -14.11)

    def test_swapping_two_partial_sales_preserves_all_closed_totals(self):
        for first, second in ((400, 100), (100, 400)):
            uid = self._user(f"sell{first}")
            sale = dict(side="sell", price=10.20, date="2025-12-08")
            self._batch(uid, [
                dict(side="buy", date="2025-12-05", price=10.20, quantity=1600, financing_rate=0.0699),
                dict(sale, quantity=first), dict(sale, quantity=second),
                dict(sale, date="2025-12-09", quantity=1100),
            ])
            self._assert_closed_totals(uid, "2025-12-09", 11.69, -40.17)

    def test_cash_reentry_after_financing_does_not_inherit_first_sale_rounding(self):
        for price, expected in ((10.15, 398.20), (10.21, 578.10)):
            uid = self._user(f"reentry{int(price * 100)}")
            self._batch(uid, [
                dict(side="buy", date="2025-12-05", price=10, quantity=3000, financing_rate=0.0699),
                dict(side="sell", date="2025-12-08", time="09:40", price=price, quantity=3000),
                dict(side="buy", date="2025-12-08", time="10:05", price=9.50, quantity=100),
                dict(side="sell", date="2025-12-09", price=9.52, quantity=100),
            ])
            self._assert_closed_totals(uid, "2025-12-09", 17.48, expected)
            last = self._run(uid, start="2025-12-09", end="2025-12-09", deduct_fees=True)
            self.assertEqual(last["summary"]["total_pnl"], -8.50)
            self.assertEqual(last["summary"]["total_financing_interest"], 0)

    def test_zero_interest_same_day_cycles_use_closed_amount_regardless_of_capital(self):
        day = "2025-12-05"
        for rate in (0.0699, 0.0):
            uid = self._user("intraday" if rate else "zero_rate")
            orders = [("buy", 200), ("sell", 100), ("sell", 100), ("buy", 100), ("sell", 100)]
            self._batch(uid, [
                {"side": side, "date": day, "time": f"10:0{i}", "price": 2.475, "quantity": qty,
                 "financing_rate": rate if side == "buy" else None}
                for i, (side, qty) in enumerate(orders)
            ], symbol="513100.SH")
            official = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
            self.assertEqual(official["total_pnl"], -25.02)
            self.assertEqual(official["total_financing_interest"], 0.0)
            for capital in (100_000, 1_000_000):
                for mode in ("realized", "mtm"):
                    with self.subTest(rate=rate, capital=capital, mode=mode):
                        out = self._run(uid, mode=mode, end=day, capital=capital,
                                        deduct_fees=True, bar_fetcher=self._flat)
                        self.assertEqual(out["summary"]["total_pnl"], official["total_pnl"])
                        self.assertEqual(out["summary"]["total_fees"], official["total_fees"])
                        self.assertEqual(out["trades"][0]["window_pnl"], -25.02)
                        self.assertEqual(out["curve"]["equity"], [capital - 25.02])

    def test_mixed_partial_sale_uses_unrounded_remaining_cost_across_reports(self):
        uid = self._user()
        self._batch(uid, [
            dict(side="buy", date="2025-12-04", price=10, quantity=1000),
            dict(side="buy", date="2025-12-05", time="09:35", price=10.50, quantity=1000, financing_rate=0.0699),
            dict(side="buy", date="2025-12-05", time="10:05", price=10.11, quantity=1000),
            dict(side="sell", date="2025-12-05", time="10:15", price=10.30, quantity=500),
        ])
        end = "2025-12-08"
        # 精确毛盈亏 10.30 × 3000 - 30610 = 290 元，剩余成本 25508.333… 元。
        for deduct, expected in ((True, 264.01), (False, 290)):
            fees = trades.DEFAULT_FEES if deduct else None
            with mock.patch.object(trades, "_today_iso", return_value=end):
                row = trades.list_trades(uid, fee_config=fees)[0][0]
                position = trades.compute_stats(uid, deduct_fees=deduct, fee_config=fees)["open_positions"][0]
            for item in (position, row):
                self.assertEqual((item["entry_price"], item["quantity"]), (10.2033, 2500))
                self.assertAlmostEqual(item["position_cost"], 30610 * 2500 / 3000)
            self.assertAlmostEqual(row["gross_pnl"] + 10.30 * row["quantity"] - row["position_cost"], 290)
            self.assertEqual(row["fee_breakdown"]["financing_interest"], 3.0581 if deduct else 0)
            basis = row["valuation"]
            self.assertEqual(basis["settled_pnl"], 0)
            self.assertEqual(basis["net_outlay"], 25485.9907 if deduct else 25460)
            out = self._run(uid, mode="mtm", end=end, deduct_fees=deduct,
                            bar_fetcher=lambda symbol, days: {d: {"close": 10.30} for d in days})
            self.assertEqual(out["summary"]["total_pnl"], expected)
            self.assertEqual(trades.fee_cents(10.30 * row["quantity"] - basis["net_outlay"]), expected)

    def test_cash_reentry_open_fee_after_financing_rounds_before_adding_capital(self):
        uid = self._user()
        day = "2025-12-05"
        self._batch(uid, [
            dict(side="buy", date=day, time="09:35", price=2.50, quantity=400, financing_rate=0.0699),
            dict(side="sell", date=day, time="10:00", price=2.50, quantity=400),
            dict(side="buy", date=day, time="11:00", price=2.50, quantity=200),
        ], symbol="513100.SH")
        opts = dict(mode="mtm", deduct_fees=True,
                    bar_fetcher=lambda symbol, days: {d: {"close": 2.50} for d in days})
        row = trades.list_trades(uid, fee_config=trades.DEFAULT_FEES)[0][0]
        self.assertEqual(row["valuation"], {"settled_pnl": -10.02, "net_outlay": 505.005})
        self.assertEqual(row["position_cost"], 500)
        for capital in (10_000, 100_000, 1_000_000):
            with self.subTest(capital=capital):
                out = self._run(uid, end=day, capital=capital, **opts)
                # 首轮平仓扣 10.02 元，未平仓的普通买入费 5.005 元只计入盯市和整笔明细。
                trade = out["trades"][0]
                self.assertEqual(trade["window_pnl"], -10.02)
                self.assertEqual(trade["legs"][-1]["fee"], 5.01)
                self.assertEqual(trade["fees"], 15.03)
                self.assertEqual(trade["pnl"], -15.03)
                self.assertEqual(out["summary"]["total_fees"], 15.03)
                self.assertEqual(out["summary"]["total_pnl"], -15.03)
                self.assertEqual(out["curve"]["equity"], [capital - 15.03])
        # 周一仅有自有资金底仓，盯市不再扣周五的费用。
        carry = self._run(uid, start="2025-12-08", end="2025-12-08", **opts)
        self.assertEqual(carry["summary"]["total_pnl"], 0)
        self.assertEqual(carry["summary"]["total_fees"], 0)
        self.assertEqual(carry["trades"][0]["pnl"], -15.03)

        # 另一笔普通仓位也有半分费用，不能让它与期初资金在浮点数中一起取整。
        self._batch(uid, [dict(side="buy", date=day, price=2.50, quantity=200)], symbol="513200.SH")
        for capital in (10_000, 100_000, 1_000_000):
            with self.subTest(portfolio_capital=capital):
                combined = self._run(uid, end=day, capital=capital, **opts)
                self.assertCountEqual([t["pnl"] for t in combined["trades"]], [-15.03, -5.01])
                self.assertEqual(combined["summary"]["total_pnl"], -20.04)
                self.assertEqual(combined["curve"]["equity"], [capital - 20.04])

    def test_zero_rate_carry_uses_previous_close_then_settles_new_intraday_cycle(self):
        uid = self._user()
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-04", "time": "10:00", "quantity": 200,
             "price": 2.375, "financing_rate": 0.0},
            {"side": "sell", "date": "2025-12-05", "time": "10:00", "quantity": 200, "price": 2.475},
            {"side": "buy", "date": "2025-12-05", "time": "10:01", "quantity": 100,
             "price": 2.475, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-05", "time": "10:02", "quantity": 100, "price": 2.475},
        ], symbol="513100.SH")
        # 前收和卖价相同，底仓只扣卖出费 5.005 元，新一轮往返费用 10.005 元。
        out = self._run(uid, start="2025-12-05", end="2025-12-05", mode="mtm", deduct_fees=True,
                        bar_fetcher=lambda symbol, days: {day: {"close": 2.475} for day in days})
        self.assertEqual(out["summary"]["total_pnl"], -15.02)
        self.assertEqual(out["summary"]["total_financing_interest"], 0)
        self.assertEqual(out["trades"][0]["pnl"], -0.02)

    def test_zero_rate_partial_sale_rounds_only_the_allocated_cost(self):
        uid = self._user()
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-04", "quantity": 400, "price": 2.475, "financing_rate": 0.0},
            {"side": "sell", "date": "2025-12-05", "quantity": 100, "price": 2.475},
        ], symbol="513100.SH")
        out = self._run(uid, end="2025-12-05", deduct_fees=True)
        # 当天只分摊买入费的 1/4，加卖出费为 6.254975，先按四位费用精度再取到分。
        self.assertEqual(out["summary"]["total_pnl"], -6.26)
        self.assertEqual(out["trades"][0]["window_pnl"], -6.26)

    def test_two_half_cent_cycles_settle_separately_even_on_same_day_reopen(self):
        uid = self._user()
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 500, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 200},
            {"side": "sell", "date": "2025-12-09", "price": 10, "quantity": 300},
            {"side": "buy", "date": "2025-12-09", "price": 10, "quantity": 1400, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-12", "price": 10, "quantity": 1400},
        ])
        for mode in ("realized", "mtm"):
            out = self._run(uid, mode=mode, end="2025-12-12", deduct_fees=True, bar_fetcher=self._flat)
            # 两次净盈亏分别按 -21.095 和 -25.435 入账。费用汇总仍保留原始精度求和。
            self.assertEqual(out["summary"]["total_pnl"], -46.54)
            self.assertEqual(out["summary"]["total_fees"], 46.53)
            self.assertEqual(out["trades"][0]["window_pnl"], -46.54)
            self.assertEqual(out["trades"][0]["legs"][-1]["financing_interest"], 8.16)
            self.assertEqual(out["trades"][0]["legs"][-1]["fee"], 20.30)

    def test_cash_rounding_remainder_does_not_change_a_later_financed_cycle(self):
        uid = self._user()
        self._batch(uid, [
            {"side": "buy", "date": "2025-12-03", "price": 10, "quantity": 100},
            {"side": "sell", "date": "2025-12-04", "price": 9.118, "quantity": 100},
            {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": 3600, "financing_rate": 0.0699},
            {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 3600},
        ])
        opts = dict(mode="mtm", deduct_fees=True, bar_fetcher=self._flat)
        before = self._run(uid, end="2025-12-04", **opts)
        after = self._run(uid, end="2025-12-08", **opts)
        self.assertEqual(before["curve"]["equity"], after["curve"]["equity"][:2])
        self.assertEqual(after["summary"]["total_pnl"], round(before["trades"][0]["pnl"] - 49.69, 2))

    def test_simple_interest_and_net_pnl_round_half_up(self):
        uid = self._user()
        self._closed(uid, entry_date="2025-12-05", exit_date="2025-12-08",
                     quantity=1400, exit_price=10, financing_rate=0.0699)
        for mode in ("realized", "mtm"):
            out = self._run(uid, mode=mode, end="2025-12-08", deduct_fees=True, bar_fetcher=self._flat)
            for source, key in ((out["summary"], "total_"), (out["trades"][0], "")):
                self.assertEqual(source[key + "financing_interest"], 8.16)
                self.assertEqual(source[key + "fees"], 25.44)
                self.assertEqual(source[key + "pnl"], -25.44)

    def test_simple_round_trip_preserves_four_decimal_fee_total(self):
        # 买卖费各自保留四位会比单笔往返总费用多或少 0.0001，恰好跨过半分。
        for qty, price, expected in ((100, 13.65, 11.50), (3600, 16.64, 78.03)):
            uid = self._user(f"single{qty}")
            self._closed(uid, entry_date="2025-12-05", exit_date="2025-12-08",
                         quantity=qty, entry_price=price, exit_price=price, financing_rate=0.0699)
            official = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
            self.assertEqual(official["total_fees"], expected)
            for mode in ("realized", "mtm"):
                out = self._run(uid, mode=mode, end="2025-12-08", deduct_fees=True, bar_fetcher=self._flat)
                self.assertEqual(out["summary"]["total_fees"], expected)
                self.assertEqual(out["trades"][0]["fees"], expected)
                self.assertEqual(out["summary"]["total_pnl"], -expected)

    def test_half_cent_across_trades_keeps_same_interest_total(self):
        uid = self._user()
        # 0.5825 + 5.2425 浮点相加会略小于 5.825，需先恢复四位费用精度。
        for qty in (100, 900):
            self._closed(uid, entry_date="2025-12-05", exit_date="2025-12-08",
                         quantity=qty, exit_price=10, financing_rate=0.0699)
        official = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
        self.assertEqual(official["total_financing_interest"], 5.83)
        for mode in ("realized", "mtm"):
            out = self._run(uid, mode=mode, end="2025-12-08", deduct_fees=True, bar_fetcher=self._flat)
            self.assertEqual(out["summary"]["total_financing_interest"], 5.83)
            self.assertEqual(out["summary"]["total_fees"], official["total_fees"])

    def test_half_cent_rounding_matches_trade_summary_in_both_modes(self):
        # 500 股对应合计费用 21.095 元，1100 股对应合计利息 8.155 元。
        for qty in (500, 1100):
            uid = self._user(f"round{qty}")
            self._batch(uid, [
                {"side": "buy", "date": "2025-12-05", "price": 10, "quantity": qty, "financing_rate": 0.0699},
                {"side": "sell", "date": "2025-12-08", "price": 10, "quantity": 200},
                {"side": "sell", "date": "2025-12-09", "price": 10, "quantity": qty - 200},
            ])
            official = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
            for mode in ("realized", "mtm"):
                out = self._run(uid, mode=mode, end="2025-12-09", deduct_fees=True, bar_fetcher=self._flat)
                trade = out["trades"][0]
                self.assertEqual(trade["fees"], 21.10 if qty == 500 else 28.88)
                self.assertEqual(trade["financing_interest"], 3.50 if qty == 500 else 8.16)
                self.assertEqual(trade["legs"][1]["financing_interest"], 1.17)
                self.assertEqual(trade["legs"][1]["fee"], 7.19)
                for key in ("total_financing_interest", "total_fees", "total_pnl"):
                    self.assertEqual(out["summary"][key], official[key], (qty, mode, key))


class TestMarkToMarket(AnalysisTestCase):
    def test_legacy_symbol_alias_uses_normalized_price_book(self):
        for symbol in ("600000", "600000.SH"):
            uid = self._user("alias_" + symbol.replace(".", "_"))
            self._closed(uid, status="open", symbol=symbol, exit_date=None, exit_price=None,
                         exit_reason=None, entry_price=10, quantity=100)

            def many(request, *, deadline):
                self.assertEqual(list(request), ["600000.SH"])
                return {"600000.SH": {day: {"close": 12} for day in request["600000.SH"]}}

            with mock.patch("market.get_daily_bars_many", side_effect=many):
                result = self._run(uid, start="2026-01-05", end="2026-01-06", mode="mtm")
            self.assertEqual(result["summary"]["total_pnl"], 200)

    def test_compare_reuses_each_symbol_date_and_one_absolute_deadline(self):
        uid = self._user()
        first, second = [model["id"] for model in trades.list_models(active_only=True)[:2]]
        for mid, symbol in ((first, "600000.SH"), (second, "600000.SH"), (second, "000001.SZ")):
            self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None,
                         symbol=symbol, model_id=mid, entry_price=10, quantity=100, entry_date="2026-01-05")
        lookups = set()
        deadlines = []
        def many(wanted, *, deadline):
            deadlines.append(deadline)
            dates = {(symbol, day) for symbol, days in wanted.items() for day in days}
            self.assertFalse(lookups.intersection(dates))
            lookups.update(dates)
            if "000001.SZ" in wanted:
                raise RuntimeError("source unavailable")
            return {s: {day: {"close": 12.0} for day in days} for s, days in wanted.items()}
        with mock.patch("market.get_daily_bars_many", side_effect=many), \
             mock.patch("market.get_daily_bars") as single:
            result = self._run(uid, model_id=first, start="2026-01-05", end="2026-01-06",
                               mode="mtm", compare=True, capital=100000)
        self.assertEqual(len(deadlines), 2)
        self.assertEqual(deadlines[0], deadlines[1])
        self.assertEqual({s for s, _ in lookups}, {"600000.SH", "000001.SZ"})
        self.assertEqual(result["summary"]["total_pnl"], 200)
        single.assert_not_called()

    def _closes(self, mapping):
        def fetcher(symbol, dates):
            return {day: {"close": mapping[day]} for day in dates if day in mapping}
        return fetcher

    def test_prewindow_position_uses_previous_close_as_baseline(self):
        uid = self._user()
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None,
                     entry_price=10, quantity=100, entry_date="2026-01-05")
        fetcher = self._closes({
            "2026-01-06": 12, "2026-01-07": 13, "2026-01-08": 11, "2026-01-09": 14,
        })
        out = self._run(
            uid, start="2026-01-07", end="2026-01-09", mode="mtm",
            capital=100000, bar_fetcher=fetcher,
        )
        curve = dict(zip(out["curve"]["dates"], out["curve"]["equity"]))
        self.assertEqual(out["curve"]["dates"][0], "2026-01-07")
        self.assertEqual(curve["2026-01-07"], 100100)
        self.assertEqual(curve["2026-01-09"], 100200)
        self.assertEqual(out["summary"]["total_pnl"], 200)
        self.assertFalse(out["warnings"])

    def test_missing_close_locf_and_cost_fallback_warn(self):
        uid = self._user()
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None,
                     symbol="600000.SH", name="浦发银行",
                     entry_price=10, quantity=100, entry_date="2026-01-05")
        fetcher = self._closes({"2026-01-06": 12, "2026-01-08": 12})
        out = self._run(
            uid, start="2026-01-07", end="2026-01-08", mode="mtm",
            bar_fetcher=fetcher, capital=100000,
        )
        curve = dict(zip(out["curve"]["dates"], out["curve"]["equity"]))
        self.assertEqual(curve["2026-01-07"], 100000)
        self.assertTrue(any("600000.SH" in item for item in out["warnings"]))

        bare = self._run(
            uid, start="2026-01-07", end="2026-01-07", mode="mtm",
            bar_fetcher=lambda symbol, dates: {}, capital=100000,
        )
        self.assertEqual(bare["summary"]["total_pnl"], 0)
        self.assertTrue(bare["warnings"])

    def test_mtm_without_fetcher_uses_one_batch(self):
        uid = self._user()
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None,
                     entry_price=10, quantity=100, entry_date="2026-01-05")
        seen = {}

        def many(symbol_dates, *, deadline):
            seen.update(symbol_dates)
            return {
                symbol: {day: {"date": day, "close": 12.0, "high": 13.0, "low": 11.0} for day in days}
                for symbol, days in symbol_dates.items()
            }

        with mock.patch("market.get_daily_bars_many", side_effect=many) as batched:
            out = self._run(uid, start="2026-01-05", end="2026-01-06", mode="mtm", capital=100000)
        batched.assert_called_once()
        self.assertIn("000001.SZ", seen)
        self.assertEqual(out["summary"]["total_pnl"], 200)

    def test_mtm_only_fetches_days_each_symbol_is_held(self):
        uid = self._user()
        self._closed(uid, entry_date="2026-01-05", exit_date="2026-01-06")
        asked = {}

        def fetcher(symbol, dates):
            asked[symbol] = list(dates)
            return {day: dict(_BAR, date=day, close=10.5) for day in dates}

        out = self._run(uid, start="2026-01-05", end="2026-01-09", mode="mtm", bar_fetcher=fetcher)
        self.assertEqual(asked["000001.SZ"], ["2026-01-05", "2026-01-06"])
        self.assertFalse(out["warnings"])
        self.assertEqual(out["summary"]["total_pnl"], 100)


class TestStats(AnalysisTestCase):
    def test_drawdown_sharpe_and_streaks(self):
        uid = self._user()
        self._closed(uid, symbol="000001.SZ", name="平安银行",
                     entry_price=10, exit_price=20, quantity=1000,
                     entry_date="2026-01-05", exit_date="2026-01-06",
                     exit_reason="止盈(达到目标价)")
        self._closed(uid, symbol="000002.SZ", name="万科A",
                     entry_price=20, exit_price=9, quantity=1000,
                     entry_date="2026-01-07", exit_date="2026-01-08",
                     exit_reason="止损(跌破止损位)")
        out = self._run(uid, start="2026-01-05", end="2026-01-09", capital=100000)
        self.assertEqual(out["summary"]["max_dd_pct"], 10)
        self.assertEqual(out["summary"]["max_dd_date"], "2026-01-08")
        self.assertEqual(out["summary"]["max_dd_peak"], "2026-01-07")
        self.assertEqual(out["summary"]["max_dd_days"], 2)
        self.assertEqual(out["summary"]["dd_start"], "2026-01-08")
        self.assertEqual(out["summary"]["dd_end"], "2026-01-09")
        self.assertEqual(out["summary"]["max_win_streak"], 1)
        self.assertEqual(out["summary"]["max_loss_streak"], 1)
        self.assertAlmostEqual(out["summary"]["profit_factor"], round(10000 / 11000, 2))
        self.assertIsNotNone(out["summary"]["sharpe"])
        self.assertIsNotNone(out["summary"]["sortino"])
        self.assertIsNotNone(out["summary"]["calmar"])
        nav = out["curve"]["nav"]
        rets = [nav[0] - 1.0]
        for i in range(1, len(nav)):
            rets.append(nav[i] / nav[i - 1] - 1.0)
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
        sharpe = mean / math.sqrt(var) * math.sqrt(252)
        self.assertEqual(out["summary"]["sharpe"], round(sharpe, 2))
        # 3% 不会出现; 这两笔一个大赢一个大亏, 直方图两端有数
        hist = dict(zip(out["return_hist"]["bins"], out["return_hist"]["counts"]))
        self.assertEqual(sum(hist.values()), 2)

    def test_monthly_return_matches_equity_change(self):
        uid = self._user()
        self._closed(uid, entry_price=10, exit_price=11, quantity=1000,
                     entry_date="2026-01-05", exit_date="2026-01-06")
        self._closed(uid, symbol="000002.SZ", name="万科A",
                     entry_price=10, exit_price=9, quantity=1000,
                     entry_date="2026-02-02", exit_date="2026-02-03")
        out = self._run(uid, start="2026-01-05", end="2026-02-03", capital=100000, today="2026-02-03")
        months = {row["month"]: row for row in out["monthly"]}
        self.assertEqual(months["2026-01"]["pnl"], 1000)
        self.assertEqual(months["2026-02"]["pnl"], -1000)
        self.assertEqual(months["2026-01"]["count"], 1)
        self.assertAlmostEqual(months["2026-01"]["return_pct"], 1.0, places=2)

    def test_model_filter_isolation_and_repo_skipped(self):
        uid = self._user()
        other = self._user("bob")
        models = trades.list_models(active_only=True)
        a_id, b_id = models[0]["id"], models[1]["id"]
        self._closed(uid, model_id=a_id, exit_price=12, quantity=100)
        self._closed(uid, symbol="000002.SZ", name="万科A", model_id=b_id, exit_price=9, quantity=100)
        self._closed(other, exit_price=50, quantity=1000)
        trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "204001.SH", "name": "GC001",
            "entry_price": 3.0, "quantity": 100000, "entry_date": "2026-01-05",
            "entry_reason": "其他",
        })
        only_a = self._run(uid, model_id=a_id, start="2026-01-05", end="2026-01-09")
        self.assertEqual(only_a["summary"]["closed_count"], 1)
        self.assertEqual(only_a["summary"]["total_pnl"], 200)
        everything = self._run(uid, start="2026-01-05", end="2026-01-09")
        self.assertEqual(everything["summary"]["closed_count"], 2)
        self.assertNotEqual(everything["summary"]["total_pnl"], only_a["summary"]["total_pnl"])
        compared = self._run(uid, start="2026-01-05", end="2026-01-09", compare=True)
        names = {row["name"] for row in compared["model_comparison"]}
        self.assertIn(models[0]["name"], names)
        self.assertIn(models[1]["name"], names)
        self.assertTrue(all(len(row["nav"]) == len(compared["curve"]["nav"]) for row in compared["model_comparison"]))

    def test_position_over_100_is_kept_and_noted(self):
        uid = self._user()
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None,
                     entry_price=10, quantity=1000, entry_date="2026-01-05")
        out = self._run(uid, start="2026-01-05", end="2026-01-06", capital=1000)
        self.assertGreater(out["summary"]["max_position_pct"], 100)
        self.assertTrue(any(v > 100 for v in out["curve"]["pos_pct"]))
        self.assertTrue(any("峰值仓位超过 100%" in note for note in out["notes"]))
        self.assertTrue(any("持仓成本相对初始资金" in note for note in out["notes"]))

    def test_mtm_position_over_100_when_cost_exceeds_capital(self):
        uid = self._user()
        self._closed(uid, status="open", exit_price=None, exit_date=None, exit_reason=None,
                     entry_price=10, quantity=1000, entry_date="2026-01-05")
        closes = {"2026-01-05": 10.0, "2026-01-06": 5.0}

        def fetcher(symbol, dates):
            return {day: dict(_BAR, date=day, close=closes[day]) for day in dates if day in closes}

        # 成本 1 万 <= 资金 1.2 万: 跌一半后 市值 5000 / 权益 7000, 不超
        out = self._run(uid, start="2026-01-05", end="2026-01-06", mode="mtm",
                        capital=12000, bar_fetcher=fetcher)
        self.assertLessEqual(out["summary"]["max_position_pct"], 100)
        self.assertFalse(any("峰值仓位超过 100%" in note for note in out["notes"]))

        # 成本 1 万 > 资金 8000: 1/5 市值 10000 / 权益 8000, 1/6 市值 5000 / 权益 3000
        out = self._run(uid, start="2026-01-05", end="2026-01-06", mode="mtm",
                        capital=8000, bar_fetcher=fetcher)
        pos = dict(zip(out["curve"]["dates"], out["curve"]["pos_pct"]))
        self.assertEqual(pos["2026-01-05"], 125.0)
        self.assertEqual(pos["2026-01-06"], round(5000 / 3000 * 100, 2))
        self.assertTrue(any("持仓市值相对当日权益" in note for note in out["notes"]))

    def test_empty_and_invalid_inputs(self):
        uid = self._user()
        out = self._run(uid, start="2026-01-05", end="2026-01-06", capital=100000)
        self.assertEqual(out["summary"]["total_pnl"], 0)
        self.assertEqual(out["summary"]["end_nav"], 1)
        self.assertIsNone(out["summary"]["sharpe"])
        with self.assertRaises(quant_analysis.AnalysisError) as ctx:
            self._run(uid, capital=10)
        self.assertIn("初始资金", ctx.exception.message)
        with self.assertRaises(quant_analysis.AnalysisError):
            self._run(uid, start="2026-02-01", end="2026-01-01")
        with self.assertRaises(quant_analysis.AnalysisError):
            self._run(uid, mode="mark")
        with self.assertRaises(quant_analysis.AnalysisError) as ctx:
            self._run(uid, start="2026-01-05", end="2026-01-12")
        self.assertIn("今天", ctx.exception.message)
        with self.assertRaises(quant_analysis.AnalysisError):
            self._run(uid, start="0001-01-01", end="2026-01-09")


class TestAnalysisApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "analysis_api.db"
        cls._orig_db = trades._db_path
        cls._orig_iter = trades.PBKDF2_ITERATIONS
        trades.PBKDF2_ITERATIONS = 1000
        trades.init_db(cls._db)
        trades.create_user("analysis_user", "password123")
        from app import create_app
        cls.app = create_app()
        cls.client = cls.app.test_client()
        cls.client.get("/login.html")
        token = cls.client.get_cookie("csrf_token")
        headers = {"X-CSRF-Token": token.value if hasattr(token, "value") else str(token)}
        logged = cls.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "analysis_user", "password": "password123"}),
            content_type="application/json", headers=headers,
        )
        assert logged.status_code == 200, logged.data
        cls._bar = mock.patch("market.get_daily_bar", side_effect=_bar)
        cls._bar.start()

    @classmethod
    def tearDownClass(cls):
        cls._bar.stop()
        trades._db_path = cls._orig_db
        trades.PBKDF2_ITERATIONS = cls._orig_iter
        cls._tmpdir.cleanup()

    def test_requires_login(self):
        anon = self.app.test_client()
        response = anon.get("/api/analysis/quant")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(anon.get("/api/analysis/model-position-stats?model_id=none").status_code, 401)

    def test_position_stats_route_checks_model_and_returns_only_stats(self):
        url = "/api/analysis/model-position-stats?model_id="
        self.assertEqual(self.client.get(url + "all").status_code, 400)
        response = self.client.get(url + "2147483647")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.get_json(), {
            "summary": {"closed_count": 0, "win_rate": None, "payoff_ratio": None},
        })

    def test_position_stats_cache_reuses_only_same_account_and_model_until_expiry(self):
        cache = self.app.extensions["model_position_stats_cache"]
        cache.clear()
        self.addCleanup(cache.clear)
        url = "/api/analysis/model-position-stats?model_id="
        user = {"id": 1001}
        from market import time
        with mock.patch("app.current_user_from_request", return_value=user), \
             mock.patch.object(trades, "get_user_fees", wraps=trades.get_user_fees) as fees, \
             mock.patch.object(time, "time", return_value=time.time()) as clock:
            self.assertEqual(self.client.get(url + "42").status_code, 200)
            self.assertEqual(self.client.get(url + "042").status_code, 200)
            self.assertEqual(fees.call_count, 1)
            self.assertEqual(self.client.get(url + "none").status_code, 200)
            self.assertEqual(fees.call_count, 2)
            user["id"] = 1002
            self.assertEqual(self.client.get(url + "42").status_code, 200)
            self.assertEqual(fees.call_count, 3)
            clock.return_value += 16
            self.assertEqual(self.client.get(url + "42").status_code, 200)
            self.assertEqual(fees.call_count, 4)

    def test_rejects_bad_params(self):
        for query, message in (
            ("capital=10", "初始资金"),
            ("from=2026-02-01&to=2026-01-01", "起始日期不能晚于结束日期"),
            ("mode=mark", "净值口径无效"),
            ("model_id=abc", "模型参数无效"),
        ):
            response = self.client.get("/api/analysis/quant?" + query)
            self.assertEqual(response.status_code, 400, query)
            self.assertIn(message, response.get_json()["error"])

    def test_analysis_validation_exception_details_stay_out_of_response(self):
        for path, compute in (
            ("/api/analysis/quant", "compute_quant_analysis"),
            ("/api/analysis/model-position-stats", "compute_model_position_stats"),
        ):
            with self.subTest(path=path), mock.patch.object(
                quant_analysis, compute, side_effect=quant_analysis.AnalysisError("internal-db-path"),
            ):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json(), {"error": "分析参数无效"})

    def test_unavailable_calendar_reports_service_error(self):
        calendar = quant_analysis.cn_calendar
        with mock.patch.object(calendar, "days", side_effect=calendar.CalendarUnavailable("internal-db-path")):
            response = self.client.get("/api/analysis/quant?from=2026-01-05&to=2026-01-09")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["code"], "CALENDAR_UNAVAILABLE")
        self.assertIn("交易日历", response.get_json()["error"])
        self.assertNotIn("internal-db-path", response.get_json()["error"])

    def test_returns_curve_for_account(self):
        created = self.client.post(
            "/api/trades",
            data=json.dumps({
                "symbol": "600000.SH", "name": "浦发银行", "status": "closed",
                "entry_price": 10, "exit_price": 11, "quantity": 100,
                "entry_date": "2026-01-05", "exit_date": "2026-01-07",
                "entry_reason": "突破买入", "exit_reason": "止盈(达到目标价)",
            }),
            content_type="application/json",
            headers=self._csrf(),
        )
        self.assertEqual(created.status_code, 201, created.data)
        response = self.client.get(
            "/api/analysis/quant?from=2026-01-05&to=2026-01-09&capital=100000&mode=realized&deduct_fees=0"
        )
        self.assertEqual(response.status_code, 200, response.data)
        body = response.get_json()
        for key in ("summary", "curve", "monthly", "return_hist", "by_exit_reason", "trades"):
            self.assertIn(key, body)
        self.assertGreaterEqual(body["summary"]["total_pnl"], 100)
        self.assertEqual(body["curve"]["dates"][0][:4], "2026")

    def _csrf(self):
        self.client.get("/login.html")
        token = self.client.get_cookie("csrf_token")
        return {"X-CSRF-Token": token.value if hasattr(token, "value") else str(token)}


if __name__ == "__main__":
    unittest.main()
