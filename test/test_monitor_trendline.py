# -*- coding: utf-8 -*-
"""趋势线跌破监控测试: 纯评估函数 / 监控线加载与缓存 / 整轮接入 / feed 指数回退。

覆盖:
- monitor.evaluate_trendline_break: hline / trend / ray 线性外推 / 阈值边界 /
  未来锚点 off 回退 / 非法参数
- monitor._load_line_monitors: monitor 字段过滤 + updated_at 缓存
- monitor._evaluate_trendline_monitors / _poll_once: 触发 / 每日一次 / 落库 / 推送
- feed.RestFeed.quotes: AF 缺失标的 (典型: 指数) 回退 fallback_quotes

运行:
    venv/Scripts/python.exe -u visual/test/test_monitor_trendline.py
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import trades  # noqa: E402
import notify  # noqa: E402


def _quote(now, price, **fields):
    return {"last_price": price, "volume": 1, "timestamp": now.replace(tzinfo=timezone(timedelta(hours=8))).timestamp(), **fields}


def _dates(n):
    return [f"d{i:03d}" for i in range(n)]


def _mock_card(test):
    """用钉钉桩验证实际队列投递，测试结束前等待排空。"""
    test.enterContext(mock.patch.object(notify, "_configured", return_value=True))
    test.enterContext(mock.patch.dict("os.environ", {"NOTIFY_DISABLED": ""}))
    card = test.enterContext(mock.patch("dingtalk.send_action_card", return_value=True))
    markdown = test.enterContext(mock.patch("dingtalk.send_markdown", return_value=True))
    notify.flush(5)
    card.reset_mock()
    markdown.reset_mock()
    test.addCleanup(markdown.assert_not_called)
    test.addCleanup(notify.flush, 5)
    return card


class EvaluateTrendlineBreakTest(unittest.TestCase):
    """monitor.evaluate_trendline_break 纯函数。"""

    def setUp(self):
        import monitor
        self.mon = monitor
        self.dates = _dates(120)  # idx 0..119

    def test_hline_triggers_below_threshold(self):
        pts = [{"t": "d005", "p": 100.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(pts, "hline", 2, self.dates, 97.9)
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r["value"], 100.0)
        self.assertAlmostEqual(r["threshold"], 98.0)

    def test_hline_no_trigger_above_threshold(self):
        pts = [{"t": "d005", "p": 100.0, "off": 0}]
        self.assertIsNone(
            self.mon.evaluate_trendline_break(pts, "hline", 2, self.dates, 98.1))

    def test_hline_up_triggers_at_threshold(self):
        pts = [{"t": "d005", "p": 100.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(
            pts, "hline", 2, self.dates, 102, "up")
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r["value"], 100.0)
        self.assertAlmostEqual(r["threshold"], 102.0)

    def test_hline_up_no_trigger_below_threshold(self):
        pts = [{"t": "d005", "p": 100.0, "off": 0}]
        self.assertIsNone(self.mon.evaluate_trendline_break(
            pts, "hline", 2, self.dates, 101.9, "up"))

    def test_unknown_direction_stays_down(self):
        pts = [{"t": "d005", "p": 100.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(
            pts, "hline", 2, self.dates, 97.9, "sideways")
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r["threshold"], 98.0)
        self.assertIsNone(self.mon.evaluate_trendline_break(
            pts, "hline", 2, self.dates, 102, "sideways"))

    def test_trend_extrapolates_to_last_bar(self):
        # 锚点 (idx10, 10) → (idx110, 20); 最后一根 idx119 处线值 20.9
        pts = [{"t": "d010", "p": 10.0, "off": 0}, {"t": "d110", "p": 20.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(pts, "trend", 2, self.dates, 20.4)
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r["value"], 20.9, places=6)
        self.assertAlmostEqual(r["threshold"], 20.9 * 0.98, places=6)
        self.assertIsNone(
            self.mon.evaluate_trendline_break(pts, "trend", 2, self.dates, 20.5))

    def test_ray_uses_same_extrapolation(self):
        pts = [{"t": "d010", "p": 10.0, "off": 0}, {"t": "d110", "p": 20.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(pts, "ray", 2, self.dates, 20.4)
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r["value"], 20.9, places=6)

    def test_unknown_date_falls_back_to_off(self):
        # t 未命中日期表 → off 兜底: idx = 119 - 110 = 9
        pts = [{"t": "1999-01-01", "p": 10.0, "off": -110}, {"t": "d110", "p": 20.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(pts, "trend", 2, self.dates, 20.4)
        self.assertIsNotNone(r)
        # value = 10 + 10*(119-9)/(110-9) = 20.891
        self.assertAlmostEqual(r["value"], 10 + 10 * 110 / 101, places=6)

    def test_weekly_anchor_matches_across_source_labels(self):
        # 麦蕊周K标周日, AF 标周五: 换源后锚点按「所在周」仍命中同一根 bar
        af_dates = ["2026-10-30", "2026-11-06", "2026-11-13", "2026-11-20"]
        mr_pts = [{"t": "2026-11-01", "p": 10.0, "off": -3},
                  {"t": "2026-11-15", "p": 12.0, "off": -1}]
        r = self.mon.evaluate_trendline_break(
            mr_pts, "trend", 2, af_dates, 1.0, period="1w")
        self.assertAlmostEqual(r["value"], 13.0)  # idx0→10, idx2→12, idx3 外推 13
        mr_dates = ["2026-11-01", "2026-11-08", "2026-11-15", "2026-11-22"]
        af_pts = [{"t": "2026-10-30", "p": 10.0, "off": -3},
                  {"t": "2026-11-13", "p": 12.0, "off": -1}]
        r = self.mon.evaluate_trendline_break(
            af_pts, "trend", 2, mr_dates, 1.0, period="1w")
        self.assertAlmostEqual(r["value"], 13.0)

    def test_monthly_anchor_matches_by_month(self):
        dates = ["2026-08-31", "2026-09-30", "2026-10-30", "2026-11-23"]
        pts = [{"t": "2026-08-29", "p": 10.0, "off": 0},
               {"t": "2026-10-31", "p": 12.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(pts, "trend", 2, dates, 1.0, period="1M")
        self.assertAlmostEqual(r["value"], 13.0)

    def test_daily_does_not_bucket_match(self):
        dates = ["2026-11-16", "2026-11-17", "2026-11-18"]
        pts = [{"t": "2026-11-15", "p": 10.0, "off": -2},
               {"t": "2026-11-17", "p": 12.0, "off": 0}]
        r = self.mon.evaluate_trendline_break(pts, "trend", 2, dates, 1.0, period="1d")
        self.assertAlmostEqual(r["value"], 14.0)  # 日K不按周桶: 走 off → idx0

    def test_rejects_invalid_inputs(self):
        pts = [{"t": "d010", "p": 10.0, "off": 0}, {"t": "d110", "p": 20.0, "off": 0}]
        self.assertIsNone(self.mon.evaluate_trendline_break(pts, "poly", 2, self.dates, 1.0))
        self.assertIsNone(self.mon.evaluate_trendline_break(pts, "trend", 0.05, self.dates, 1.0))
        self.assertIsNone(self.mon.evaluate_trendline_break(pts, "trend", 25, self.dates, 1.0))
        self.assertIsNone(self.mon.evaluate_trendline_break(pts, "trend", 2, self.dates[:1], 1.0))
        self.assertIsNone(self.mon.evaluate_trendline_break(pts, "trend", 2, self.dates, None))
        self.assertIsNone(self.mon.evaluate_trendline_break(
            [{"t": "d010", "p": 10.0, "off": 0}], "trend", 2, self.dates, 1.0))
        self.assertIsNone(self.mon.evaluate_trendline_break(
            [{"t": "d010", "p": "x", "off": 0}, {"t": "d110", "p": 20.0, "off": 0}],
            "trend", 2, self.dates, 1.0))


def _drawing(did="dtest1", name="支撑线", dtype="trend", pct=2, enabled=True,
             points=None, period="1d", adjust=None, direction=None):
    mon = {"enabled": enabled, "pct": pct}
    if adjust is not None:
        mon["adjust"] = adjust
    if direction is not None:
        mon["dir"] = direction
    return {
        "id": did, "type": dtype,
        "points": points or [{"t": "d010", "p": 10.0, "off": 0},
                             {"t": "d110", "p": 20.0, "off": 0}],
        "style": {"color": "#e6a23c", "width": 1, "dash": False},
        "extendRight": False, "name": name,
        "monitor": mon, "createdAt": 0,
    }


class _FakeDF:
    def __init__(self, dates):
        self.index = dates

    def __len__(self):
        return len(self.index)


class LineMonitorEvalTest(unittest.TestCase):
    """_load_line_monitors + _evaluate_trendline_monitors: 加载/触发/每日一次/落库/推送。"""

    SYM = "600519.SH"

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_line_monitor.db"
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        trades.create_user("line_mon_u", "password123")
        cls.uid = trades.list_users()[0]["id"]
        import monitor
        cls.mon = monitor

    @classmethod
    def tearDownClass(cls):
        cls.mon.invalidate_line_monitors()
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def setUp(self):
        self.mon._line_mon_cache.clear()
        self.mon._bar_dates_cache.clear()
        conn = trades.get_conn()
        try:
            conn.execute("DELETE FROM chart_drawings")
            conn.execute("DELETE FROM trendline_monitor_state")
            conn.commit()
        finally:
            conn.close()
        # 直接 SQL 删表不经过 trades 的失效钩子, 60s 快照要手动清
        self.mon.invalidate_line_monitors()
        self.card = _mock_card(self)
        self.lookup = self.enterContext(mock.patch("market._lookup_name", side_effect=lambda symbol: symbol))

    def test_line_monitors_cached_for_60s(self):
        self._save([_drawing("d1")])
        self.assertEqual(len(self.mon._load_line_monitors()), 1)
        with mock.patch.object(trades, "list_chart_drawing_rows",
                               side_effect=AssertionError("60s 内不应重读全表")):
            self.assertEqual(len(self.mon._load_line_monitors()), 1)
        snap_ts = self.mon._line_mon_snap["ts"]
        with mock.patch.object(self.mon.time, "time", return_value=snap_ts + 61), \
             mock.patch.object(trades, "list_chart_drawing_rows", return_value=[]) as rows:
            self.assertEqual(self.mon._load_line_monitors(), [])
        rows.assert_called_once()

    def test_save_and_delete_invalidate_snapshot(self):
        self._save([_drawing("d1")])
        self.assertEqual(len(self.mon._load_line_monitors()), 1)
        self._save([_drawing("d1"), _drawing("d2")])
        self.assertEqual(len(self.mon._load_line_monitors()), 2, "保存画线后立刻生效")
        trades.delete_chart_drawings(self.uid, self.SYM, "1d")
        self.assertEqual(self.mon._load_line_monitors(), [], "删除画线后立刻生效")

    def test_invalidate_during_load_not_overwritten(self):
        self._save([_drawing("d1")])
        real = trades.list_chart_drawing_rows

        def rows_then_invalidate():
            out = real()
            self.mon.invalidate_line_monitors()
            return out

        with mock.patch.object(trades, "list_chart_drawing_rows", side_effect=rows_then_invalidate):
            self.mon._load_line_monitors()
        self.assertIsNone(self.mon._line_mon_snap["rows"], "读的过程中被失效, 不能把旧结果存回去")

    def test_bar_dates_cached_when_today_bar_present(self):
        import market
        import market_hours
        today = market_hours.now().date().isoformat()
        fake = _FakeDF(["2026-09-01", today])
        with mock.patch.object(market, "fetch_kline", return_value=(fake, "x")) as fk:
            self.mon._load_bar_dates("000001.SZ", "1d")
            self.mon._load_bar_dates("000001.SZ", "1d")
        self.assertEqual(fk.call_count, 1, "当日 bar 已在序列里, 30 分钟内不重读")

    def test_bar_dates_pending_today_bar_uses_short_ttl(self):
        import market
        fake = _FakeDF(["2026-09-01", "2026-09-02"])      # 末根不是今天 (开盘前)
        t0 = 1_000_000.0
        with mock.patch.object(market, "fetch_kline", return_value=(fake, "x")) as fk, \
             mock.patch.object(self.mon.time, "time", return_value=t0):
            self.mon._load_bar_dates("000001.SZ", "1d")
            self.mon._load_bar_dates("000001.SZ", "1d")
        self.assertEqual(fk.call_count, 1)
        with mock.patch.object(market, "fetch_kline", return_value=(fake, "x")) as fk, \
             mock.patch.object(self.mon.time, "time",
                               return_value=t0 + self.mon._BAR_DATES_TTL_PENDING + 1):
            self.mon._load_bar_dates("000001.SZ", "1d")
        self.assertEqual(fk.call_count, 1, "末根不是今天时 60s 后就要重读, 等当日 bar 进来")

    def test_bar_dates_cache_bounded(self):
        import market
        fake = _FakeDF(["2026-09-01", "2026-09-02"])
        with mock.patch.object(market, "fetch_kline", return_value=(fake, "x")), \
             mock.patch.object(self.mon, "_BAR_DATES_MAX", 3):
            for i in range(5):
                self.mon._load_bar_dates(f"00000{i}.SZ", "1d")
        self.assertEqual(len(self.mon._bar_dates_cache), 3)

    def _save(self, drawings, symbol=None, period="1d"):
        trades.save_chart_drawings(self.uid, symbol or self.SYM, period, drawings)

    def test_load_filters_disabled_and_types(self):
        self._save([_drawing("d1"), _drawing("d2", enabled=False),
                    _drawing("d3", dtype="poly"), _drawing("d4", pct=99)])
        mons = self.mon._load_line_monitors()
        self.assertEqual([m["drawing_id"] for m in mons], ["d1"])
        m = mons[0]
        self.assertEqual(m["user_id"], self.uid)
        self.assertEqual(m["symbol"], self.SYM)
        self.assertEqual(m["line_type"], "trend")
        self.assertEqual(m["pct"], 2)

    def test_load_skips_non_monitorable_period(self):
        self._save([_drawing("d1")], period="15m")
        self.assertEqual(self.mon._load_line_monitors(), [])

    def test_load_cache_hits_until_updated(self):
        self._save([_drawing("d1")])
        self.assertEqual(len(self.mon._load_line_monitors()), 1)
        mons = self.mon._load_line_monitors()
        self.assertEqual(len(mons), 1)
        # 同 updated_at 下缓存命中 (即使底层数据被篡改也不重读)
        self.assertEqual(len(self.mon._load_line_monitors()), 1)

    def test_disable_preserves_fields_and_invalidates_cache(self):
        self._save([_drawing("d1", name="支撑线", pct=3, adjust="none")])
        # 预热缓存 (模拟监控循环已读过该线)
        self.assertEqual([m["drawing_id"] for m in self.mon._load_line_monitors()], ["d1"])
        ok, symbol, period = trades.set_trendline_monitor_enabled(self.uid, "d1", False)
        self.assertTrue(ok)
        self.assertEqual((symbol, period), (self.SYM, "1d"))
        self.assertEqual(self.mon._load_line_monitors(), [],
                         "同秒停用也必须让监控缓存失效")
        saved = trades.get_chart_drawings(self.uid, self.SYM, "1d")
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["name"], "支撑线", "只翻转 enabled, 其余字段保留")
        self.assertEqual(saved[0]["monitor"]["pct"], 3)
        self.assertEqual(saved[0]["monitor"]["adjust"], "none")
        self.assertFalse(saved[0]["monitor"]["enabled"])

    def test_disable_missing_drawing(self):
        self._save([_drawing("d1")])
        self.assertEqual(trades.set_trendline_monitor_enabled(self.uid, "nope", False),
                         (False, None, None))
        # 有 id 但没有 monitor 配置的画线同样不可停用
        self._save([{"id": "d2", "type": "trend", "points": []}], symbol="000001.SZ")
        self.assertEqual(trades.set_trendline_monitor_enabled(self.uid, "d2", False),
                         (False, None, None))

    def test_disable_same_second_still_bumps_updated_at(self):
        # 同秒写入 (_now_iso 精度到秒) 必须仍推进 updated_at, 否则缓存不失效
        self._save([_drawing("d1")])
        self.assertEqual([m["drawing_id"] for m in self.mon._load_line_monitors()], ["d1"])
        stored = trades.list_chart_drawing_rows()[0]["updated_at"]
        with mock.patch.object(trades, "_now_iso", return_value=stored):
            ok, _, _ = trades.set_trendline_monitor_enabled(self.uid, "d1", False)
        self.assertTrue(ok)
        after = trades.list_chart_drawing_rows()[0]["updated_at"]
        self.assertGreater(after, stored, "updated_at 必须严格递增")
        self.assertEqual(self.mon._load_line_monitors(), [])

    def test_disable_isolated_per_user(self):
        self._save([_drawing("d1")])
        other = trades.create_user("line_mon_u2", "password123")
        self.assertEqual(trades.set_trendline_monitor_enabled(other, "d1", False),
                         (False, None, None), "不能停用他人画线上的监控")
        self.assertEqual([m["drawing_id"] for m in self.mon._load_line_monitors()], ["d1"])

    def test_load_defaults_adjust_forward(self):
        self._save([_drawing("d1"), _drawing("d2", adjust="none")])
        mons = {m["drawing_id"]: m for m in self.mon._load_line_monitors()}
        self.assertEqual(mons["d1"]["adjust"], "forward")
        self.assertEqual(mons["d2"]["adjust"], "none")

    def test_load_dir_defaults_down_and_keeps_up(self):
        self._save([_drawing("d1"), _drawing("d2", direction="up"),
                    _drawing("d3", direction="sideways")])
        mons = {m["drawing_id"]: m for m in self.mon._load_line_monitors()}
        self.assertEqual(mons["d1"]["dir"], "down")
        self.assertEqual(mons["d2"]["dir"], "up")
        self.assertEqual(mons["d3"]["dir"], "down")

    def test_load_bar_dates_passes_adjust(self):
        import market
        fake = _FakeDF(["2026-09-01", "2026-09-02", "2026-09-03"])
        with mock.patch.object(market, "fetch_kline", return_value=(fake, "平安银行")) as fk:
            out = self.mon._load_bar_dates("000001.SZ", "1d", "none")
        fk.assert_called_once_with("000001.SZ", "1d", 1006, adjust="none")
        self.assertEqual(out, (["2026-09-01", "2026-09-02", "2026-09-03"], 3))

    def test_evaluate_uses_monitor_adjust(self):
        self._save([_drawing("dadj", adjust="none")])
        mons = self.mon._load_line_monitors()
        self.assertEqual(mons[0]["adjust"], "none")
        now = datetime(2026, 9, 14, 10, 0, 0)
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)) as lbd:
            self.mon._evaluate_trendline_monitors(
                mons, {self.SYM: _quote(now, 20.4)}, now, notify=False)
        lbd.assert_called_once_with(self.SYM, "1d", "none")

    def test_hfq_threshold_uses_same_day_open_across_ex_date(self):
        import pandas as pd
        now = datetime(2026, 9, 14, 10)
        self._save([_drawing("adj", dtype="hline", adjust="hfq", pct=2,
                             points=[{"t": "2026-09-11", "p": 100, "off": 0}])])
        monitors = self.mon._load_line_monitors()
        bars = pd.DataFrame({"open": [80, 100]}, index=["2026-09-11", "2026-09-14"])
        with mock.patch("market_hours.now", return_value=now), mock.patch("market.fetch_kline", return_value=(bars, "")):
            for last, direction, expected in ((10, "down", False), (9.7, "down", True),
                                               (10.3, "up", True), (10, "up", False)):
                fired = self.mon._evaluate_trendline_monitors(
                    [dict(monitors[0], dir=direction)], {self.SYM: _quote(now, last, open=10)},
                    now, persist=False, notify=False)
                self.assertEqual(bool(fired), expected)
                if fired:
                    self.assertEqual(fired[0]["price"], last)
                    self.assertIn("后复权比较价", fired[0]["detail"])
                    lines = fired[0]["card_lines"]
                    self.assertIn("日线 · 后复权", "\n".join(lines))
                    if direction == "down":
                        self.assertIn('现价 <font color="#2563eb">**9.70**</font>', lines)
                        self.assertIn('后复权比较价 <font color="#2563eb">**97.00**</font>', lines)
                        self.assertIn('触发阈值 <font color="#16a34a">**98.00**</font>', lines)
            self.mon._bar_dates_cache.clear()
            bars.index = ["2026-09-10", "2026-09-11"]
            self.assertFalse(self.mon._evaluate_trendline_monitors(
                monitors, {self.SYM: _quote(now, 1, open=10)}, now, persist=False, notify=False))
            self.assertEqual(self.mon.get_status()["n_missing_hfq_basis"], 1)

    def test_evaluate_fires_once_per_day(self):
        self._save([_drawing("d1", name="主升浪支撑")])
        mons = self.mon._load_line_monitors()
        now = datetime(2026, 9, 14, 10, 0, 0)
        quotes = {self.SYM: _quote(now, 20.4, name="贵州茅台")}
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            fired = self.mon._evaluate_trendline_monitors(mons, quotes, now)
            notify.flush(5.0)
            self.assertEqual(len(fired), 1)
            self.assertAlmostEqual(fired[0]["price"], 20.4)
            self.card.assert_called_once()
            title, text = self.card.call_args.args
            self.assertEqual(title, "趋势线跌破预警 2026-09-14 10:00")
            self.assertTrue(text.startswith("### 📉 趋势线跌破预警\n2026-09-14 10:00\n"))
            self.assertIn(f"**#01 · 贵州茅台（{self.SYM}）**", text)
            self.lookup.assert_not_called()
            self.assertIn('<font color="#16a34a">**趋势线向下跌破**</font>', text)
            self.assertIn("日线 · 前复权 ｜ 向下跌破 2%", text)
            self.assertIn('现价 <font color="#2563eb">**20.40**</font>', text)
            self.assertIn('线值 <font color="#2563eb">**20.90**</font>', text)
            self.assertIn('触发阈值 <font color="#16a34a">**20.482**</font>', text)
            self.assertNotIn("主升浪支撑", text)  # 用户自定义线名只出现在站内
            # 当日第二轮不重触
            self.assertEqual(self.mon._evaluate_trendline_monitors(mons, quotes, now), [])
            notify.flush(5.0)
            self.card.assert_called_once()
        # 落库: monitor_alerts + 触发状态
        alerts = trades.list_monitor_alerts(self.uid)
        self.assertEqual(alerts[0]["alert_type"], "trendline_break")
        self.assertEqual(alerts[0]["symbol"], self.SYM)
        self.assertIn("主升浪支撑", alerts[0]["detail"])
        self.assertIsNotNone(
            trades.get_trendline_fired(self.uid, "d1"))

    def test_evaluate_skips_missing_quote(self):
        self._save([_drawing("d1")])
        mons = self.mon._load_line_monitors()
        now = datetime(2026, 9, 14, 10, 0, 0)
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            self.assertEqual(self.mon._evaluate_trendline_monitors(mons, {}, now), [])
            self.assertEqual(self.mon._evaluate_trendline_monitors(
                mons, {self.SYM: {"last_price": None}}, now), [])
            notify.flush(5.0)
        self.card.assert_not_called()

    def test_next_day_fires_again(self):
        self._save([_drawing("d1")])
        mons = self.mon._load_line_monitors()
        day1 = datetime(2026, 9, 14, 10, 0, 0)
        day2 = datetime(2026, 9, 15, 10, 0, 0)
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            self.assertEqual(
                len(self.mon._evaluate_trendline_monitors(mons, {self.SYM: _quote(day1, 20.4)}, day1)), 1)
            self.assertEqual(
                len(self.mon._evaluate_trendline_monitors(mons, {self.SYM: _quote(day2, 20.4)}, day2)), 1)
            notify.flush(5.0)
        self.assertEqual([a.args[0] for a in self.card.call_args_list],
                         ["趋势线跌破预警 2026-09-14 10:00", "趋势线跌破预警 2026-09-15 10:00"])

    def test_no_persist_no_notify(self):
        self._save([_drawing("d1")])
        mons = self.mon._load_line_monitors()
        now = datetime(2026, 9, 14, 10, 0, 0)
        quotes = {self.SYM: _quote(now, 20.4)}
        before = len(trades.list_monitor_alerts(self.uid))
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            fired = self.mon._evaluate_trendline_monitors(
                mons, quotes, now, persist=False, notify=False)
            notify.flush(5.0)
        self.assertEqual(len(fired), 1)
        self.assertEqual(len(trades.list_monitor_alerts(self.uid)), before)
        self.assertIsNone(trades.get_trendline_fired(self.uid, "d1"))
        self.card.assert_not_called()

    def test_evaluate_upward_break(self):
        self.lookup.side_effect = lambda symbol: "贵州茅台"
        self._save([_drawing(
            "dup", name="压力线", dtype="hline", pct=2, direction="up",
            points=[{"t": "d005", "p": 100.0, "off": 0}])])
        mons = self.mon._load_line_monitors()
        self.assertEqual(mons[0]["dir"], "up")
        now = datetime(2026, 9, 14, 10, 0, 0)
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            self.assertEqual(self.mon._evaluate_trendline_monitors(
                mons, {self.SYM: _quote(now, 101.9)}, now), [])
            notify.flush(5.0)
            self.card.assert_not_called()
            fired = self.mon._evaluate_trendline_monitors(
                mons, {self.SYM: _quote(now, 102.0, name=self.SYM)}, now)
            notify.flush(5.0)
            self.assertEqual(len(fired), 1)
            self.assertIn("往上突破", fired[0]["detail"])
            self.card.assert_called_once()
            title, text = self.card.call_args.args
            self.assertEqual(title, "趋势线向上突破预警 2026-09-14 10:00")
            self.lookup.assert_called_once_with(self.SYM)
            self.assertIn(f"**#01 · 贵州茅台（{self.SYM}）**", text)
            self.assertTrue(text.startswith("### 📈 趋势线向上突破预警\n2026-09-14 10:00\n"))
            self.assertIn('<font color="#dc2626">**水平线往上突破**</font>', text)
            self.assertNotIn("压力线", text)
        alerts = trades.list_monitor_alerts(self.uid)
        self.assertEqual(alerts[0]["alert_type"], "trendline_break_up")
        self.assertIn("压力线", alerts[0]["detail"])

    def test_mixed_directions_notify_separately(self):
        other = "000001.SZ"
        self._save([_drawing(
            "dd", name="支撑", dtype="hline", pct=2,
            points=[{"t": "d005", "p": 100.0, "off": 0}])])
        self._save([_drawing(
            "du", name="压力", dtype="hline", pct=2, direction="up",
            points=[{"t": "d005", "p": 100.0, "off": 0}])], symbol=other)
        mons = self.mon._load_line_monitors()
        now = datetime(2026, 9, 14, 10, 0, 0)
        quotes = {self.SYM: _quote(now, 97.0, name=float("nan")), other: _quote(now, 103.0, name="平安银行")}
        self.lookup.side_effect = RuntimeError("名称映射暂不可用")
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            fired = self.mon._evaluate_trendline_monitors(mons, quotes, now)
            notify.flush(5.0)
            self.assertEqual(len(fired), 2)
            titles = [c.args[0] for c in self.card.call_args_list]
            self.assertEqual(titles, ["趋势线跌破预警 2026-09-14 10:00", "趋势线向上突破预警 2026-09-14 10:00"])
            down, up = [c.args[1] for c in self.card.call_args_list]
            self.assertIn(f"**#01 · {self.SYM}**", down)
            self.assertIn(f"**#01 · 平安银行（{other}）**", up)
            self.assertNotRegex(down + up, r"支撑|压力|nan")
        types = {a["alert_type"] for a in trades.list_monitor_alerts(self.uid)}
        self.assertEqual(types, {"trendline_break", "trendline_break_up"})


class PollOnceIntegrationTest(unittest.TestCase):
    """_poll_once 整轮: 趋势线监控标的并入行情拉取并触发。"""

    SYM = "000001.SH"  # 指数, 验证指数也能被监控

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_line_poll.db"
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        trades.create_user("poll_u", "password123")
        cls.uid = trades.list_users()[0]["id"]
        import monitor
        cls.mon = monitor

    @classmethod
    def tearDownClass(cls):
        cls.mon.invalidate_line_monitors()
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def setUp(self):
        self.mon._line_mon_cache.clear()
        self.mon.clear_buffers()
        conn = trades.get_conn()
        try:
            conn.execute("DELETE FROM chart_drawings")
            conn.execute("DELETE FROM trendline_monitor_state")
            conn.execute("DELETE FROM monitor_alerts")
            conn.commit()
        finally:
            conn.close()

    def test_poll_once_evaluates_line_monitors(self):
        card = _mock_card(self)
        trades.save_chart_drawings(
            self.uid, self.SYM, "1d",
            [_drawing("dp1", name="上证支撑", dtype="hline", pct=3,
                      points=[{"t": "d005", "p": 3000.0, "off": 0}])])
        feed_obj = mock.MagicMock()
        feed_obj.instruments.return_value = {self.SYM: {"name": "上证指数"}}
        feed_obj.seed_intraday.return_value = {}
        now = datetime(2026, 9, 14, 10, 0, 0)
        feed_obj.quotes.return_value = {self.SYM: _quote(now, 2900.0)}
        with mock.patch.object(self.mon, "_load_bar_dates",
                               return_value=(_dates(120), 120)):
            self.mon._poll_once(feed_obj, now_dt=now)
            notify.flush(5.0)
        # _poll_once 返回值只含持仓告警 (与价格预警同约定), 趋势线触发看落库与推送
        alerts = trades.list_monitor_alerts(self.uid)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["alert_type"], "trendline_break")
        self.assertEqual(alerts[0]["symbol"], self.SYM)
        self.assertEqual(alerts[0]["price"], 2900.0)
        self.assertIsNotNone(trades.get_trendline_fired(self.uid, "dp1"))
        # 监控标的并入了行情拉取 universe (指数也可被监控)
        fetched = feed_obj.quotes.call_args.args[0]
        self.assertIn(self.SYM, fetched)
        card.assert_called_once()
        self.assertIn("**#01 · 上证指数（000001.SH）**", card.call_args.args[1])
        self.assertNotIn("上证支撑", card.call_args.args[1])


class FeedFallbackTest(unittest.TestCase):
    """RestFeed.quotes: AF 缺失标的 (指数) 回退 fallback_quotes。"""

    def setUp(self):
        # 快照入缓存时会补全证券名称；这些测试的行情源只返回固定的贵州茅台。
        self.enterContext(mock.patch("market._lookup_name", return_value="贵州茅台"))

    def test_missing_symbol_falls_back(self):
        import pandas as pd
        from feed import RestFeed

        class _Quotes:
            @staticmethod
            def get(symbols, to_dataframe=True):
                return pd.DataFrame([{
                    "symbol": "600519.SH", "last_price": 100.0, "prev_close": 99.0,
                    "open": 99.5, "high": 101.0, "low": 99.0, "volume": 1000,
                    "amount": 1e5, "timestamp": 1700000000000, "name": "贵州茅台",
                }])

        class _AF:
            quotes = _Quotes()

        def fallback(symbols, fresh=False):
            assert "000001.SH" in symbols, f"回退应只收缺失标的, 实收 {symbols}"
            return {"000001.SH": {"last_price": 3000.0, "prev_close": 2990.0,
                                  "open": 2995.0, "high": 3010.0, "low": 2985.0,
                                  "volume": 2, "amount": 3.0, "name": "上证指数",
                                  "change_pct": 0.33}}

        f = RestFeed(lambda: _AF(), fallback_quotes=fallback)
        out = f.quotes(["600519.SH", "000001.SH"])
        self.assertAlmostEqual(out["600519.SH"]["last_price"], 100.0)
        self.assertEqual(out["600519.SH"]["name"], "贵州茅台")
        self.assertAlmostEqual(out["000001.SH"]["last_price"], 3000.0)
        # 回退源 market.fetch_quotes 输出已是百分数, 直接透传 (预警依赖该值)
        self.assertAlmostEqual(out["000001.SH"]["change_pct"], 0.33)
        self.assertEqual(out["000001.SH"]["name"], "上证指数")

    def test_no_fallback_when_all_present(self):
        import pandas as pd
        from feed import RestFeed

        class _Quotes:
            @staticmethod
            def get(symbols, to_dataframe=True):
                return pd.DataFrame([{
                    "symbol": "600519.SH", "last_price": 100.0, "volume": 1,
                }])

        class _AF:
            quotes = _Quotes()

        called = []

        def fallback(symbols, fresh=False):
            called.append(symbols)
            return {}

        f = RestFeed(lambda: _AF(), fallback_quotes=fallback)
        out = f.quotes(["600519.SH"])
        self.assertIn("600519.SH", out)
        self.assertEqual(called, [], "AF 全量命中时不应触发回退")


if __name__ == "__main__":
    unittest.main(verbosity=2)
