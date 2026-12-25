# -*- coding: utf-8 -*-
"""持仓监控纯离线单测: 指标 / 六类告警 / 到期平仓 / 节流 / 时段 / 令牌桶 / 钉钉 / 整轮覆盖。

运行:
    python -u visual/test/test_monitor.py
钉钉真连通 (会往群里发一条测试消息):
    set DINGTALK_LIVE=1
    python -u visual/test/test_monitor.py TestDingTalk.test_live_robot_reachable
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from contextlib import contextmanager

_VISUAL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _VISUAL_DIR not in sys.path:
    sys.path.insert(0, _VISUAL_DIR)

import dingtalk  # noqa: E402
import feed as feed_mod  # noqa: E402
import market_hours  # noqa: E402
import monitor  # noqa: E402
import notify  # noqa: E402
import trades  # noqa: E402

FIXTURE_DIR = Path(_VISUAL_DIR) / "test" / "fixtures"


_RAW_NOTIFY = notify.notify  # patch 之前的原函数 (同步消费用, 避免自递归)


def _sync_notify(title, text, **kwargs):
    """同步版 notify(): 入队后立即在调用线程消费, 保证断言时序确定。

    生产路径是异步队列 (见 notify.py, 保序/不阻塞由 test_notify.py 覆盖);
    这里只把「线程调度的不确定性」换成确定性, 入队与投递仍是真实实现。
    """
    _RAW_NOTIFY(title, text, **kwargs)
    while notify.drain_once(0):
        pass
    return True


@contextmanager
def _notify_mocks(dingtalk_return=True):
    """用真实队列同步消费，所有监控只应走 ActionCard。"""
    with mock.patch.object(dingtalk, "send_action_card", return_value=dingtalk_return) as ding, \
         mock.patch.object(dingtalk, "send_markdown") as markdown, \
         mock.patch.object(notify, "_configured", return_value=True), \
         mock.patch.object(notify, "_start_worker", lambda: None), \
         mock.patch.object(notify, "_report_failure"), \
         mock.patch.object(notify, "RETRY_BACKOFF_SEC", 0), \
         mock.patch.object(notify, "notify", _sync_notify):
        yield ding
        markdown.assert_not_called()


def _plain(body):
    return re.sub(r"</?font[^>]*>|\*\*", "", body)


def _load_fixture(name):
    with open(FIXTURE_DIR / name, "r", encoding="utf-8") as f:
        return json.load(f)


def _samples_until(bars, n):
    return [{"ts": b["ts"], "price": b["price"], "volume": b["volume"]} for b in bars[:n]]


class TestMarketHours(unittest.TestCase):
    def test_weekend_not_session(self):
        sat = datetime(2026, 8, 22, 10, 30)
        self.assertFalse(market_hours.in_session(sat))
        self.assertEqual(market_hours.session_elapsed_minutes(sat), 0.0)

    def test_weekday_morning_session(self):
        fri = datetime(2026, 8, 21, 10, 0)
        # 8-21 是已核验的交易日。
        self.assertTrue(market_hours.in_session(fri))
        elapsed = market_hours.session_elapsed_minutes(fri)
        self.assertGreater(elapsed, 20)
        self.assertLess(elapsed, 60)

    def test_lunch_frozen_at_120(self):
        lunch = datetime(2026, 8, 21, 12, 0)
        self.assertFalse(market_hours.in_session(lunch))
        self.assertEqual(market_hours.session_elapsed_minutes(lunch), 120.0)

    def test_after_close(self):
        after = datetime(2026, 8, 21, 15, 1)
        self.assertFalse(market_hours.in_session(after))


class TestNthTradingDay(unittest.TestCase):
    def test_inclusive_count_skips_weekend(self):
        # 2026-08-21 周五; 3 个交易日 = 21 / 24 / 25
        self.assertEqual(market_hours.nth_trading_day("2026-08-21", 1), "2026-08-21")
        self.assertEqual(market_hours.nth_trading_day("2026-08-21", 3), "2026-08-25")

    def test_non_trading_start_moves_forward(self):
        self.assertEqual(market_hours.nth_trading_day("2026-08-22", 1), "2026-08-24")

    def test_invalid(self):
        self.assertIsNone(market_hours.nth_trading_day("2026-08-21", 0))
        self.assertIsNone(market_hours.nth_trading_day("not-a-date", 3))


class TestHoldExit(unittest.TestCase):
    def _pos(self, **kw):
        p = {
            "hold_days": 3,
            "hold_anchor_date": "2026-08-21",
            "hold_end_date": "2026-08-25",
            "model_name": "A 60分钟超短",
            "symbol": "000001.SZ",
        }
        p.update(kw)
        return p

    def test_am_and_pm_windows(self):
        pos = self._pos()
        am = monitor.evaluate_hold_exit(pos, datetime(2026, 8, 25, 10, 0))
        self.assertEqual([a["alert_type"] for a in am], ["hold_exit_am"])
        self.assertIn("上午10:00", am[0]["detail"])
        pm = monitor.evaluate_hold_exit(pos, datetime(2026, 8, 25, 14, 0))
        self.assertEqual([a["alert_type"] for a in pm], ["hold_exit_pm"])
        self.assertIn("下午14:00", pm[0]["detail"])

    def test_outside_window_or_wrong_day(self):
        pos = self._pos()
        self.assertEqual(monitor.evaluate_hold_exit(pos, datetime(2026, 8, 25, 9, 45)), [])
        self.assertEqual(monitor.evaluate_hold_exit(pos, datetime(2026, 8, 25, 13, 0)), [])
        self.assertEqual(monitor.evaluate_hold_exit(pos, datetime(2026, 8, 24, 10, 0)), [])

    def test_computes_end_date_from_anchor(self):
        pos = self._pos(hold_end_date=None)
        alerts = monitor.evaluate_hold_exit(pos, datetime(2026, 8, 25, 10, 5))
        self.assertEqual([a["alert_type"] for a in alerts], ["hold_exit_am"])


class TestTokenBucket(unittest.TestCase):
    def test_exhaust_and_reject(self):
        b = feed_mod.TokenBucket(rate_per_min=6)
        for _ in range(6):
            self.assertTrue(b.try_acquire())
        self.assertFalse(b.try_acquire())

    def test_retry_after_ms(self):
        class E(Exception):
            retry_after_ms = 1500
        self.assertEqual(feed_mod._retry_after_ms(E("429")), 1500)

        class E2(Exception):
            pass
        self.assertEqual(feed_mod._retry_after_ms(E2("HTTP 429 rate limited")), 60_000)
        self.assertIsNone(feed_mod._retry_after_ms(E2("network down")))

    def test_needs_depth(self):
        self.assertTrue(feed_mod.needs_depth(10.0, stop_loss=9.95))
        self.assertTrue(feed_mod.needs_depth(10.9, limit_up=11.0))
        self.assertFalse(feed_mod.needs_depth(10.0, stop_loss=8.0, limit_up=12.0))

    def test_depth_get_batch_one_token_per_symbol(self):
        af = mock.Mock()
        af.depth.get.side_effect = lambda s: {"symbol": s, "ask_volumes": [1]}
        bucket = feed_mod.TokenBucket(rate_per_min=2)
        out = feed_mod.depth_get_batch(af, ["A.SH", "B.SH", "C.SH"], bucket, log_skip=False)
        self.assertEqual(set(out.keys()), {"A.SH", "B.SH"})
        self.assertEqual(af.depth.get.call_count, 2)


class TestMetricsAndAlerts(unittest.TestCase):
    def test_accel_down_open_crash_603698(self):
        data = _load_fixture("603698_SH_2026-08-19.json")
        bars = data["bars"]
        pos = {
            "symbol": "603698.SH", "name": "航天工程",
            "entry_price": 20.0, "stop_loss": 18.50,
            "take_profit": None, "breakeven": None,
        }
        fired = []
        for n in range(1, 8):
            samples = _samples_until(bars, n)
            bar = bars[n - 1]
            dt = datetime(2026, 8, 19, int(bar["clock"][:2]), int(bar["clock"][3:]))
            m = monitor.compute_metrics(
                samples, now_ts=bar["ts"],
                session_elapsed_min=market_hours.session_elapsed_minutes(dt),
                open_price=20.0,
            )
            alerts = monitor.evaluate_alerts(pos, m, now_dt=dt)
            types = [a["alert_type"] for a in alerts]
            if "accel_down" in types:
                fired.append(bar["clock"])
        self.assertTrue(fired, "开盘急跌应触发 accel_down")
        self.assertLessEqual(fired[0], "09:35")

    def test_accel_up_near_limit_603118(self):
        data = _load_fixture("603118_SH_2026-08-13.json")
        bars = data["bars"]
        pos = {
            "symbol": "603118.SH", "name": "共进股份",
            "entry_price": 10.0, "stop_loss": None,
            "take_profit": 10.90, "breakeven": None,
        }
        limits = {"limit_up": 11.00}
        fired = []
        for n in range(1, 8):
            samples = _samples_until(bars, n)
            bar = bars[n - 1]
            dt = datetime(2026, 8, 13, int(bar["clock"][:2]), int(bar["clock"][3:]))
            m = monitor.compute_metrics(
                samples, now_ts=bar["ts"],
                session_elapsed_min=market_hours.session_elapsed_minutes(dt),
                open_price=10.0,
            )
            alerts = monitor.evaluate_alerts(pos, m, limits=limits, now_dt=dt)
            if any(a["alert_type"] == "accel_up" for a in alerts):
                fired.append(bar["clock"])
        self.assertTrue(fired, "接近涨停应触发 accel_up")
        self.assertLessEqual(fired[0], "09:36")

    def test_sl_breached(self):
        samples = [
            {"ts": 1000, "price": 10.0, "volume": 100},
            {"ts": 1060, "price": 9.0, "volume": 200},
        ]
        pos = {"entry_price": 10.0, "stop_loss": 9.5}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        alerts = monitor.evaluate_alerts(pos, m, now_dt=datetime(2026, 8, 21, 10, 0))
        self.assertIn("sl_breached", [a["alert_type"] for a in alerts])

    def test_tp_reached(self):
        samples = [
            {"ts": 1000, "price": 10.0, "volume": 100},
            {"ts": 1060, "price": 12.0, "volume": 200},
        ]
        pos = {"entry_price": 10.0, "take_profit": 11.5}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        alerts = monitor.evaluate_alerts(pos, m, now_dt=datetime(2026, 8, 21, 10, 0))
        self.assertIn("tp_reached", [a["alert_type"] for a in alerts])

    def test_breakeven_cross(self):
        samples = [
            {"ts": 1000, "price": 9.8, "volume": 100},
            {"ts": 1060, "price": 10.2, "volume": 200},
        ]
        pos = {"entry_price": 10.0, "breakeven": 10.0}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        alerts = monitor.evaluate_alerts(pos, m, now_dt=datetime(2026, 8, 21, 10, 0))
        self.assertIn("breakeven_hit", [a["alert_type"] for a in alerts])

    def test_be_broken_on_downward_touch(self):
        samples = [
            {"ts": 1000, "price": 10.2, "volume": 100},
            {"ts": 1060, "price": 9.8, "volume": 200},
        ]
        pos = {"entry_price": 10.0, "breakeven": 10.0}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        alerts = monitor.evaluate_alerts(pos, m, now_dt=datetime(2026, 8, 21, 10, 0))
        types = [a["alert_type"] for a in alerts]
        self.assertIn("be_broken", types)
        self.assertNotIn("breakeven_hit", types)

    def test_be_broken_touch_exact_level(self):
        # 价格从上方恰好触到保本价也触发
        samples = [
            {"ts": 1000, "price": 10.05, "volume": 100},
            {"ts": 1060, "price": 10.00, "volume": 200},
        ]
        pos = {"entry_price": 10.0, "breakeven": 10.0}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        alerts = monitor.evaluate_alerts(pos, m, now_dt=datetime(2026, 8, 21, 10, 0))
        self.assertIn("be_broken", [a["alert_type"] for a in alerts])

    def test_be_broken_no_fire_whole_day_below(self):
        # 全天价格都在保本下方 (跳空低开): 无上方到达, 不触发
        samples = [
            {"ts": 1000, "price": 9.5, "volume": 100},
            {"ts": 1060, "price": 9.4, "volume": 200},
        ]
        pos = {"entry_price": 10.0, "breakeven": 10.0}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        alerts = monitor.evaluate_alerts(pos, m, now_dt=datetime(2026, 8, 21, 10, 0))
        self.assertNotIn("be_broken", [a["alert_type"] for a in alerts])

    def test_limit_up_sealed_uses_depth(self):
        samples = [
            {"ts": 1000, "price": 10.9, "volume": 100},
            {"ts": 1060, "price": 11.0, "volume": 500},
        ]
        pos = {"entry_price": 10.0, "take_profit": 11.0}
        m = monitor.compute_metrics(samples, now_ts=1060, session_elapsed_min=30)
        depth = {"ask_volumes": [0, 0, 0, 0, 0], "bid_volumes": [1000, 800, 600, 400, 200]}
        alerts = monitor.evaluate_alerts(
            pos, m, limits={"limit_up": 11.0}, depth=depth,
            now_dt=datetime(2026, 8, 21, 10, 0),
        )
        self.assertIn("limit_up_sealed", [a["alert_type"] for a in alerts])

    def test_seal_needs_matching_official_price_and_real_best_bid(self):
        # 同时报到厘的 ETF：末位浮点尾差可容许，相差一个报价档位必须拒绝。
        now = datetime(2026, 8, 21, 10)
        book = {"ask_volumes": [0], "bid_volumes": [100]}
        for label, last, limit, depth, expected in [
            ("完整盘口", 1.237, 1.237, {**book, "bid_prices": [1.237]}, True),
            ("买价字段省略", 1.237, 1.237, book, True),
            ("浮点末位", 0.1 + 0.2, 0.3, {**book, "bid_prices": [0.1 + 0.2]}, True),
            ("差一厘", 1.236, 1.237, book, False),
            ("高于板价", 1.238, 1.237, book, False),
            ("临近止损", 10, 11, book, False),
            ("无官方涨停价", 1.237, None, book, False),
            ("无效官方涨停价", 1.237, float("nan"), book, False),
            ("全零盘口", 1.237, 1.237, {**book, "bid_volumes": [0]}, False),
            ("买一价格不一致", 1.237, 1.237, {**book, "bid_prices": [1.236]}, False),
            ("买一价格无效", 1.237, 1.237, {**book, "bid_prices": [None]}, False),
            ("无卖量", 1.237, 1.237, {"bid_volumes": [100]}, False),
            ("卖量未知", 1.237, 1.237, {**book, "ask_volumes": [None]}, False),
            ("卖一有量", 1.237, 1.237, {**book, "ask_volumes": [1]}, False),
        ]:
            with self.subTest(label=label):
                alerts = monitor.evaluate_alerts({}, {"price": last}, {"limit_up": limit}, depth, now)
                sealed = [a for a in alerts if a["alert_type"] == "limit_up_sealed"]
                self.assertEqual(bool(sealed), expected)
                if expected:
                    shown = "1.237" if limit == 1.237 else "0.30"
                    self.assertIn(f"现价 {shown} ｜ 涨停价 {shown}", sealed[0]["detail"])
                    self.assertIn(f"现价 **{shown}** ｜ 涨停价 **{shown}**", sealed[0]["highlight"])

    def test_depth_gaps_do_not_change_price_stops_or_block_acceleration(self):
        now = datetime(2026, 8, 21, 10)
        pos = {"entry_price": 11, "stop_loss": 9.95}
        metrics = {"price": 10, "z": -3, "a": -0.001, "v60_pm": -0.01, "vol_ratio": 2}
        incomplete = [None, "missing", {"ask_volumes": [0]}, {"bid_volumes": [1] * 5},
                      {"ask_volumes": [0] * 4, "bid_volumes": [1] * 5}]
        for bad in (None, "bad", False, -1, float("nan"), float("inf")):
            incomplete.append({"ask_volumes": [0, 0, 0, 0, bad], "bid_volumes": [1] * 5})
        for depth in incomplete:
            with self.subTest(depth=depth):
                for price, expected in ((10, "accel_down"), (9, "sl_breached")):
                    alerts = monitor.evaluate_alerts(pos, {**metrics, "price": price}, depth=depth, now_dt=now)
                    self.assertEqual([a["alert_type"] for a in alerts], [expected])
                    self.assertNotIn("五档", alerts[0]["detail"])
        # 两边的五个显式零/非零档是有效数据，仍照常判断卖压。
        bids = [1] * 5
        for asks, sell_pressure_allows_alert in (([0] * 5, False), ([2] * 5, True)):
            alerts = monitor.evaluate_alerts(pos, metrics, depth={"ask_volumes": asks, "bid_volumes": bids}, now_dt=now)
            self.assertEqual(any(a["alert_type"] == "accel_down" for a in alerts), sell_pressure_allows_alert)
        self.assertEqual(monitor._ask_pressure({"ask_volumes": [1] * 5, "bid_volumes": [0] * 5}), 99)
        self.assertIsNone(monitor._ask_pressure({"ask_volumes": [0] * 5, "bid_volumes": [0] * 5}))

    def test_acceleration_beyond_the_daily_limit_has_no_misleading_eta(self):
        now = datetime(2026, 8, 21, 9, 32)
        pos = dict(entry_price=10., take_profit=11.20, stop_loss=8.95)
        limits = dict(limit_down=9., limit_up=11.)
        up, = monitor.evaluate_alerts(
            pos, dict(price=10.60, v60_pm=.024, vs_open=.06, monotone_up=True), limits, now_dt=now)
        down, = monitor.evaluate_alerts(
            pos, dict(price=9.01, v60_pm=-.024, vs_open=-.06, monotone_down=True), limits, now_dt=now)
        self.assertEqual((up["alert_type"], down["alert_type"]), ("accel_up", "accel_down"))
        self.assertIn("止盈价高于今日涨停价", up["highlight"])
        self.assertIn("止损价低于今日跌停价", down["highlight"])
        self.assertNotIn("分钟触及", up["detail"] + down["detail"])

    def test_calm_afternoon_no_accel(self):
        data = _load_fixture("603698_SH_2026-08-19.json")
        bars = data["bars"]
        # 只用下午三根, 价格几乎横盘
        samples = _samples_until(bars[-3:], 3)
        # 修正 ts 相对
        pos = {
            "entry_price": 20.0, "stop_loss": 18.50,
            "take_profit": None, "breakeven": None,
        }
        dt = datetime(2026, 8, 19, 14, 2)
        m = monitor.compute_metrics(
            samples, now_ts=samples[-1]["ts"],
            session_elapsed_min=market_hours.session_elapsed_minutes(dt),
            open_price=20.0,
        )
        alerts = monitor.evaluate_alerts(pos, m, now_dt=dt)
        self.assertNotIn("accel_down", [a["alert_type"] for a in alerts])


class TestThrottle(unittest.TestCase):
    def test_daily_once(self):
        now = datetime(2026, 8, 19, 10, 0)
        last = {"trade_date": "2026-08-19", "fired_at": "2026-08-19T09:40:00"}
        self.assertFalse(monitor.should_fire(1, "600000.SH", "breakeven_hit", now_dt=now, last=last))
        last["trade_date"] = "2026-08-18"
        self.assertTrue(monitor.should_fire(1, "600000.SH", "sl_breached", now_dt=now, last=last))

    def test_accel_30min(self):
        now = datetime(2026, 8, 19, 10, 0)
        last = {
            "trade_date": "2026-08-19",
            "fired_at": (now - timedelta(minutes=10)).isoformat(timespec="seconds"),
        }
        self.assertFalse(monitor.should_fire(1, "600000.SH", "accel_down", now_dt=now, last=last))
        last["fired_at"] = (now - timedelta(minutes=31)).isoformat(timespec="seconds")
        self.assertTrue(monitor.should_fire(1, "600000.SH", "accel_down", now_dt=now, last=last))
        self.assertTrue(monitor.should_fire(1, "600000.SH", "accel_up", now_dt=now, last=None))

    def test_hold_exit_daily_once(self):
        now = datetime(2026, 8, 21, 10, 5)
        last = {"trade_date": "2026-08-21", "fired_at": "2026-08-21T10:00:00"}
        self.assertFalse(monitor.should_fire(
            1, "000001.SZ", "hold_exit_am", now_dt=now, last=last))
        last["trade_date"] = "2026-08-20"
        self.assertTrue(monitor.should_fire(
            1, "000001.SZ", "hold_exit_am", now_dt=now, last=last))


class TestReplayFixtures(unittest.TestCase):
    def test_replay_prints_expected(self):
        monitor.clear_buffers()
        hits = monitor.replay(
            ["603698.SH:2026-08-19", "603118.SH:2026-08-13"],
            persist_fixture=False,
            position_overrides={
                "603698.SH": {
                    "name": "航天工程", "entry_price": 20.0, "stop_loss": 18.50,
                    "take_profit": 22.0, "breakeven": 20.0,
                },
                "603118.SH": {
                    "name": "共进股份", "entry_price": 10.0, "stop_loss": 9.0,
                    "take_profit": 11.20, "breakeven": 10.0, "limit_up": 11.0,
                },
            },
        )
        down = [h["alert"]["alert_type"] for h in hits.get("603698.SH:2026-08-19", [])]
        up = [h["alert"]["alert_type"] for h in hits.get("603118.SH:2026-08-13", [])]
        self.assertIn("accel_down", down)
        self.assertIn("accel_up", up)

    def test_zhejiang_bank_20260825_breakeven_touch(self):
        """真实回放 2026-08-25 浙商银行: 开盘2.95 涨到2.97(全天最高)后回落。

        对应真实持仓 止盈3.03/保本2.97/止损2.85, 应只在 09:31 上穿保本触发
        breakeven_hit, 不触发 tp_reached / sl_breached。
        """
        monitor.clear_buffers()
        hits = monitor.replay(
            ["601916.SH:2026-08-25"],
            persist_fixture=False,
            position_overrides={
                "601916.SH": {
                    "name": "浙商银行", "entry_price": 2.97,
                    "stop_loss": 2.85, "take_profit": 3.03, "breakeven": 2.97,
                },
            },
        )
        hit = hits.get("601916.SH:2026-08-25") or []
        types = [h["alert"]["alert_type"] for h in hit]
        self.assertIn("breakeven_hit", types)
        first = next(h for h in hit if h["alert"]["alert_type"] == "breakeven_hit")
        self.assertEqual(first["clock"], "09:31")
        self.assertNotIn("tp_reached", types)
        self.assertNotIn("sl_breached", types)
        self.assertNotIn("be_broken", types)   # 全天最高恰好=保本价, 无「从上方跌破」


class TestPriceBuffer(unittest.TestCase):
    def setUp(self):
        monitor.clear_buffers()

    def tearDown(self):
        monitor.clear_buffers()

    def test_skip_stale_or_duplicate_timestamp(self):
        self.assertTrue(monitor.append_sample("x", 100, 10.0, 1))
        self.assertFalse(monitor.append_sample("x", 100, 10.1, 1))
        self.assertFalse(monitor.append_sample("x", 99, 10.2, 1))
        self.assertTrue(monitor.append_sample("x", 101, 10.3, 1))
        buf = monitor.get_buffer("x")
        self.assertEqual([s["ts"] for s in buf], [100, 101])
        self.assertEqual(buf[-1]["price"], 10.3)

    def test_reject_invalid_price(self):
        self.assertFalse(monitor.append_sample("x", 100, None, 1))
        self.assertFalse(monitor.append_sample("x", 100, 0, 1))
        self.assertFalse(monitor.append_sample("x", None, 10.0, 1))

    def test_prune_drops_symbols_no_longer_monitored(self):
        monitor.append_sample("keep", 100, 10.0, 1)
        monitor.append_sample("gone", 100, 10.0, 1)
        monitor.prune_buffers(["keep"])
        self.assertEqual(len(monitor.get_buffer("keep")), 1)
        self.assertEqual(monitor.get_buffer("gone"), [])
        self.assertNotIn("gone", monitor._buffers, "已平仓标的的 key 不能留在进程里")

    def test_prune_empty_clears_all(self):
        monitor.append_sample("a", 100, 10.0, 1)
        monitor.prune_buffers([])
        self.assertEqual(monitor._buffers, {})


class _FakeUrlResp:
    def __init__(self, payload, status=200):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        self._payload = payload
        self.status = status

    def read(self):
        return self._payload

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestDingTalk(unittest.TestCase):
    def _sign(self, ts, secret):
        raw = hmac.new(
            secret.encode("utf-8"),
            "{}\n{}".format(ts, secret).encode("utf-8"),
            digestmod=hashlib.sha256,
        ).digest()
        return urllib.parse.quote_plus(base64.b64encode(raw))

    def test_skip_when_unconfigured(self):
        with mock.patch.object(dingtalk, "_load_env"):
            with mock.patch.dict(os.environ, {
                "DINGDING_WEB_HOOK_TOKEN": "",
                "DINGDING_BOT_SIGN": "",
            }, clear=False):
                with mock.patch("myappnotify.dingtalk.urllib.request.urlopen") as urlopen:
                    self.assertFalse(dingtalk.send_markdown("t", "body"))
                    urlopen.assert_not_called()

    def test_success_signs_and_posts_markdown(self):
        token, secret = "tok_abc", "SEC_xyz"
        frozen = 1_700_000_000.0
        ts = str(round(frozen * 1000))
        expected_sign = self._sign(ts, secret)
        with mock.patch.dict(os.environ, {
            "DINGDING_WEB_HOOK_TOKEN": token,
            "DINGDING_BOT_SIGN": secret,
        }, clear=False):
            with mock.patch("myappnotify.dingtalk.time.time", return_value=frozen):
                with mock.patch(
                    "myappnotify.dingtalk.urllib.request.urlopen",
                    return_value=_FakeUrlResp('{"errcode":0,"errmsg":"ok"}'),
                ) as urlopen:
                    ok = dingtalk.send_markdown("持仓监控", "## 正文\n- 一条")
        self.assertTrue(ok)
        req = urlopen.call_args[0][0]
        self.assertIn("access_token=" + token, req.full_url)
        self.assertIn("timestamp=" + ts, req.full_url)
        self.assertIn("sign=" + expected_sign, req.full_url)
        self.assertEqual(urlopen.call_args.kwargs.get("timeout"), 10)
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["msgtype"], "markdown")
        self.assertEqual(body["markdown"]["title"], "持仓监控")
        self.assertIn("正文", body["markdown"]["text"])

    def test_errcode_nonzero_returns_false(self):
        with mock.patch.dict(os.environ, {
            "DINGDING_WEB_HOOK_TOKEN": "tok",
            "DINGDING_BOT_SIGN": "sec",
        }, clear=False):
            with mock.patch(
                "myappnotify.dingtalk.urllib.request.urlopen",
                return_value=_FakeUrlResp('{"errcode":310000,"errmsg":"sign not match"}'),
            ):
                self.assertFalse(dingtalk.send_markdown("t", "x"))

    def test_network_error_returns_false(self):
        with mock.patch.dict(os.environ, {
            "DINGDING_WEB_HOOK_TOKEN": "tok",
            "DINGDING_BOT_SIGN": "sec",
        }, clear=False):
            with mock.patch(
                "myappnotify.dingtalk.urllib.request.urlopen",
                side_effect=OSError("timed out"),
            ):
                self.assertFalse(dingtalk.send_markdown("t", "x"))

    @unittest.skipUnless(
        os.environ.get("DINGTALK_LIVE") == "1",
        "set DINGTALK_LIVE=1 to ping the robot",
    )
    def test_live_robot_reachable(self):
        dingtalk._load_env()
        if not os.environ.get("DINGDING_WEB_HOOK_TOKEN", "").strip() or not os.environ.get("DINGDING_BOT_SIGN", "").strip():
            self.skipTest("visual/.env 未配置钉钉 token/sign")
        ok = dingtalk.send_markdown(
            "持仓监控连通性测试",
            "## visual 单测\n钉钉机器人连通性检查，可忽略。",
        )
        self.assertTrue(ok, "钉钉机器人返回失败，检查 token/sign 或网络")


class FakeFeed:
    """监控循环用的假行情: 不碰 AlphaFeed。"""
    backend = "rest"

    def __init__(self, quotes=None, instruments=None, depths=None, seeds=None,
                 quotes_exc=None, depth_exc=None):
        self.quotes_map = quotes or {}
        self.instruments_map = instruments or {}
        self.depths_map = depths or {}
        self.seeds_map = seeds or {}
        self.quotes_exc = quotes_exc
        self.depth_exc = depth_exc
        self.quotes_calls = []
        self.depth_calls = []
        self.seed_calls = []
        self.instruments_calls = []

    def quotes(self, symbols):
        self.quotes_calls.append(list(symbols))
        if self.quotes_exc:
            raise self.quotes_exc
        return {s: dict(self.quotes_map[s]) for s in symbols if s in self.quotes_map}

    def instruments(self, symbols):
        self.instruments_calls.append(list(symbols))
        return {s: dict(self.instruments_map[s]) for s in symbols if s in self.instruments_map}

    def depth(self, symbols):
        self.depth_calls.append(list(symbols))
        if self.depth_exc:
            raise self.depth_exc
        return {s: dict(self.depths_map[s]) for s in symbols if s in self.depths_map}

    def seed_intraday(self, symbols):
        self.seed_calls.append(list(symbols))
        return {s: list(self.seeds_map[s]) for s in symbols if s in self.seeds_map}


class TestMonitorPagination(unittest.TestCase):
    now = datetime(2026, 11, 18, 9, 5)

    def assert_pages(self, calls, title):
        self.assertGreater(len(calls), 1)
        for i, call in enumerate(calls, 1):
            self.assertEqual(call.kwargs["format"], "action_card")
            subject, body = call.args
            self.assertEqual(body.count("<font "), body.count("</font>"))
            suffix = f"（{i}/{len(calls)}）"
            self.assertEqual(subject, title + suffix)
            self.assertTrue(body.splitlines()[0].endswith(suffix))
            self.assertLessEqual(len(body.encode("utf-8")), 4096)

    def test_morning_25_batches_keep_each_position_together(self):
        day = "2026-11-17"
        positions = [dict(id=i, symbol=f"{i:06d}.SZ", name="模拟持仓", type="batch",
                          entry_date=day, entry_price=10, atr_n=.5, legs=[
                              dict(date=day, side="buy", price=9.9, quantity=100),
                              dict(date=day, side="buy", price=10.1, quantity=100)])
                     for i in range(1, 26)]
        bars = [dict(date=day, volume=100, high=10.5, low=9, close=10)]
        positions[0]["name"] = positions[0]["symbol"]
        positions[1]["name"] = "000002"
        with mock.patch.object(trades, "list_chandelier_positions", return_value=positions), \
             mock.patch("market._lookup_name", return_value="模拟持仓") as lookup, \
             mock.patch.object(notify, "notify") as send:
            result = monitor.check_chandelier_morning(self.now, lambda *_: bars, persist=False)
        self.assertEqual(lookup.call_args_list, [mock.call("000001.SZ"), mock.call("000002.SZ")])
        self.assertEqual(len(result), 25)
        self.assert_pages(send.call_args_list, "吊灯早盘 · 价位更新 2026-11-18 09:05")
        records = []
        for call in send.call_args_list:
            body = _plain(call.args[1])
            self.assertIn("2026-11-18 09:05", body)
            self.assertIn("本次不判断止损", body)
            for entry in re.split(r"\n\n(?=#\d+ · )", body)[1:]:
                self.assertIn("持仓成交均价 10.00", entry)
                self.assertIn("盘中最低价 ≤ 9.25", entry)
                self.assertIn("初始止损条件", entry)
                records.append(entry.splitlines()[0])
        self.assertEqual(records, [f"#{i:02d} · 模拟持仓（{i:06d}.SZ）" for i in range(1, 26)])

    def test_multi_account_renewal_and_two_digit_page_numbers(self):
        fired = [dict(username=user, position=dict(symbol=f"{i:06d}.SZ", name=user + "持仓"),
                      alert=dict(alert_type="risk_missing", summary="吊灯未启用",
                                 highlight=f"第 {i} 笔 ｜ **请在交易记录中填写 N（ATR）启用吊灯监控**"))
                 for user in ("alice", "bob") for i in range(175)]
        title = "持仓未设风控价"
        msg = monitor._build_risk_missing_message(fired, self.now)
        with mock.patch.object(notify, "notify") as send:
            monitor._notify_monitor(title, msg, has_intro=True)
        self.assertGreaterEqual(send.call_count, 10)
        self.assert_pages(send.call_args_list, title)
        records = []
        for call in send.call_args_list:
            body = call.args[1]
            self.assertIn("**350 笔**", body)
            self.assertFalse(body.rstrip().endswith(("账户 · alice", "账户 · bob")))
            for group in body.split("\n\n---\n\n")[1:]:
                header, *items = re.split(r"\n\n(?=\*\*#\d+ · )", group)
                self.assertRegex(header, r"^#### 账户 · (alice|bob)$")
                self.assertTrue(items)
                for entry in items:
                    self.assertIn(header.split()[-1] + "持仓", entry)
                    self.assertIn("填写 N（ATR）", entry)
                    records.append(entry.splitlines()[0])
        self.assertEqual(records, [s for s in msg.splitlines() if s.startswith("**#")])

    def test_stop_account_and_its_stop_position_lead_first_page(self):
        def signal(user, uid, tid, name, stop=False):
            pos = dict(username=user, user_id=uid, id=tid, symbol=f"{tid:06d}.SZ",
                       name=name, stop_loss=9.5, take_profit=11)
            alert, = monitor.evaluate_alerts(pos, dict(price=9 if stop else 11, v60=.01, vol_ratio=2),
                                             now_dt=self.now)
            return dict(position=pos, alert=alert)

        fired = [signal("Alice", 1, i, "止盈持仓") for i in range(1, 21)]
        fired += [signal("Zed", 2, 21, "同账户止盈"), signal("Zed", 2, 22, "优先止损", stop=True)]
        body = monitor._build_message(fired, self.now)
        pages = list(monitor.notification_pages(monitor._alert_title(fired), body))
        self.assertGreater(len(pages), 1)
        first = _plain(pages[0][1])
        self.assertIn("止损触发 1 笔", first)
        self.assertIn("#01 · 优先止损（000022.SZ）", first)
        self.assertIn("止损价 9.50", first)
        self.assertIn("#02 · 同账户止盈（000021.SZ）", first)
        self.assertLess(first.index("账户 · Zed"), first.index("优先止损"))
        self.assertLess(body.index("同账户止盈"), body.index("账户 · Alice"))
        self.assertEqual(body.count("账户 · Zed"), 1)
        self.assertEqual(sum(page.count("止盈持仓") for _, page in pages), 20)
        for _, page in pages[1:]:
            self.assertIn("账户 · Alice", page)
            self.assertNotIn("账户 · Zed", page)

    def test_exact_byte_boundary_and_long_unicode_entry(self):
        header = "## 持仓监控"
        title = "持仓监控"
        body = header + "\n\n" + "测" * 1000
        body += "a" * (4096 - len(body.encode("utf-8")))
        self.assertEqual(list(monitor.notification_pages(title, body)), [(title, body)])
        for entry in (body.split("\n\n")[1] + "a", "超长记录📈" * 1100):
            with mock.patch.object(notify, "notify") as send:
                monitor._notify_monitor(title, header + "\n\n" + entry)
            self.assert_pages(send.call_args_list, title)
            self.assertEqual("".join(c.args[1].split("\n\n", 1)[1] for c in send.call_args_list), entry)

    def test_oversized_position_continues_with_header_and_complete_numbers(self):
        pos = dict(username="测试", user_id=1, id=1, symbol="512010.SH", name="医药ETF")
        lines = [f'参考价格 <font color="#2563eb">**1,234.{i:06d} 元**</font>' for i in range(1, 121)]
        item = dict(position=pos, alert=dict(alert_type="risk_missing", card_lines=lines))
        msg = monitor._build_message([item], self.now)
        pages = list(monitor.notification_pages("持仓监控", msg))
        self.assertGreater(len(pages), 1)
        found = []
        for _, body in pages:
            self.assertLessEqual(len(body.encode()), 4096)
            self.assertIn("#### 账户 · 测试", body)
            self.assertIn("**#01 · 医药ETF（512010.SH）**", body)
            self.assertEqual(body.count("<font "), body.count("</font>"))
            found.extend(line[2:].rstrip() for line in body.splitlines() if "参考价格" in line)
        self.assertEqual(found, lines)


class TestBuildMessage(unittest.TestCase):
    def test_group_by_account_and_trade_keep_conditions_and_one_quote(self):
        now = datetime(2026, 12, 14, 10, 26)
        pos = dict(id=1, user_id=1, username="甲", symbol="510300.SH", name="沪深300ETF",
                   stop_loss=0.495, breakeven=0.502)
        metrics = dict(price=0.493, prev_price=0.51, v60=-0.01, vol_ratio=2.4)
        book = dict(ask_volumes=[100] * 5, bid_volumes=[50] * 5)
        events = monitor.evaluate_alerts(pos, metrics, depth=book, now_dt=now)
        self.assertEqual([e["alert_type"] for e in events], ["sl_breached", "be_broken"])
        items = [dict(position=pos, alert=a) for a in reversed(events)]
        # 同账户另一笔、同 ID 不同账户都要独立展示。
        items.extend([dict(position={**pos, "id": 2}, alert=events[1]),
                      dict(position={**pos, "user_id": 2, "username": "乙"}, alert=events[0])])
        body = monitor._build_message(items, now)
        self.assertEqual(body.count("#### 账户 · "), 2)
        self.assertEqual(body.count("沪深300ETF（510300.SH）"), 3)
        self.assertIn('color="#16a34a">**止损触发**', body)
        self.assertNotRegex(body, "[🔴🟣🟢🟠🔵]")
        plain = _plain(body)
        self.assertIn("止损触发 2 笔 ｜ 其他提醒 2 条", plain)
        group = plain.split("#### 账户 · 甲")[1]
        first = group.split("沪深300ETF（510300.SH）")[1]
        self.assertLess(first.index("止损触发"), first.index("跌破保本线"))
        for field in ("现价 0.493", "止损价 0.495", "保本价 0.502", "量比 2.4",
                      "近 1 分钟涨跌幅 -1.00%", "五档卖买量比 2.0"):
            self.assertEqual(first.count(field), 1, first)
        self.assertIn("\u2060\u3000止损触发", first)
        self.assertEqual([item["alert"]["alert_type"] for item in items[:2]], ["be_broken", "sl_breached"])

    def test_take_profit_breakeven_and_limit_up_separate_checks(self):
        now = datetime(2026, 12, 14, 11, 15)
        pos = dict(id=1, user_id=1, name="标的", symbol="600000.SH", take_profit=1200, breakeven=1199)
        alerts = monitor.evaluate_alerts(pos, dict(price=1201, prev_price=1198),
                                         limits={"limit_up": 1201},
                                         depth=dict(ask_volumes=[0], bid_volumes=[100]), now_dt=now)
        text = _plain(monitor._build_message([dict(position=pos, alert=a) for a in reversed(alerts)], now))
        self.assertLess(text.index("止盈触发"), text.index("上穿保本线"))
        self.assertLess(text.index("上穿保本线"), text.index("涨停封板"))
        self.assertIn("卖一量为零", text)
        self.assertEqual(text.count("现价 1,201.00"), 1)
        self.assertIn("止盈价 1,200.00", text)

    def test_accounts_sort_by_highest_priority_before_username(self):
        md = monitor._build_message(
            [
                {
                    "username": "bob",
                    "position": {"symbol": "000001.SZ", "name": "平安"},
                    "alert": {"alert_type": "sl_breached", "detail": "击穿止损"},
                },
                {
                    "username": "alice",
                    "position": {"symbol": "600000.SH", "name": "浦发"},
                    "alert": {"alert_type": "tp_reached", "detail": "到达止盈"},
                },
            ],
            datetime(2026, 8, 21, 10, 0),
        )
        self.assertIn("### 🚨 持仓监控 · 止损触发\n2026-08-21 10:00", md)
        self.assertLess(md.index("bob"), md.index("alice"))
        self.assertIn("**#01 · 平安（000001.SZ）**", md)
        self.assertIn("**#02 · 浦发（600000.SH）**", md)
        self.assertNotRegex(md, r"sl_breached|tp_reached|[🔴🟣🟢🟠🔵]")

    def test_exit_beats_clear_and_equal_priorities_keep_username_order(self):
        def item(user, kind):
            return dict(username=user, position=dict(symbol="600600.SH"),
                        alert=dict(alert_type=kind, detail="核对"))

        fired = [item("alice", "ch_close_clear"), item("zoe", "ch_close_final"),
                 item("bob", "ch_close_final")]
        with mock.patch("market._lookup_name", return_value="青岛啤酒"):
            md = monitor._build_message(fired, datetime(2026, 12, 14, 15, 25))
        self.assertEqual(md.count("青岛啤酒（600600.SH）"), 3)
        self.assertEqual(re.findall(r"#### 账户 · (\w+)", md), ["bob", "zoe", "alice"])

    def test_warning_trigger_and_recovery_remain_distinct(self):
        now = datetime(2026, 8, 21, 9, 32)
        pos = {"symbol": "510300.SH", "name": "示例ETF", "entry_price": .53, "stop_loss": .495}
        metrics = {"price": .497, "v60": -.025, "v60_pm": -.025,
                   "vs_open": -.03, "monotone_down": True}
        alert, = monitor.evaluate_alerts(pos, metrics, now_dt=now)
        item = dict(position=pos, username="alice", alert=alert)
        self.assertIn("开盘急跌预警", alert["detail"])
        self.assertNotIn("**", alert["detail"])
        md = monitor._build_message([item], now)
        self.assertIn("持仓监控 · 盘中预警", md)
        self.assertIn("现价 0.497", _plain(md))
        self.assertIn("止损价 0.495", _plain(md))
        self.assertIn("距止损 **0.002 元**", md)
        self.assertIn("近 1 分钟涨跌幅 -2.50%", _plain(md))
        self.assertNotIn("止损触发", md)
        stop, = monitor.evaluate_alerts(pos, {**metrics, "price": .495}, now_dt=now)
        both = [item, {**item, "alert": stop}]
        self.assertEqual(monitor._alert_title(both), "持仓监控 · 止损触发")
        self.assertIn("**止损触发**", monitor._build_message(both, now))
        cleared = [{"alert": {"alert_type": "ch_close_clear"}}]
        self.assertEqual(monitor._alert_title(cleared, "吊灯收盘核对"), "吊灯收盘核对 · 预警解除")

    def test_account_and_symbol_are_single_line_and_detail_is_not_repeated(self):
        self.enterContext(mock.patch("market._lookup_name", return_value="000001.SZ"))
        item = dict(username="abc\n## **伪造**", position={"symbol": "000001.SZ", "name": "A[标的](x)<b>"},
                    alert={"alert_type": "ch_stop", "summary": "盘中触发",
                           "detail": "站内详情", "highlight": "现价 **12.30**"})
        md = monitor._build_message([item], datetime(2026, 8, 21, 10))
        self.assertEqual(md.count("现价 **12.30**"), 1)
        self.assertNotRegex(md, r"站内详情|\n## |\*\*伪造|\[标的\]\(x\)|<b>|ch_stop")
        item["username"] = "https://example.invalid/?access_token=private-token"
        self.assertNotIn("private-token", monitor._build_message([item], datetime(2026, 8, 21, 10)))


class PollPipelineTestCase(unittest.TestCase):
    """临时 DB + FakeFeed + mock 钉钉, 覆盖一整轮: 持仓筛选 → 行情 → 判定 → 节流 → 推送。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._orig_db = trades._db_path
        self._orig_iter = trades.PBKDF2_ITERATIONS
        trades.PBKDF2_ITERATIONS = 1000
        trades.init_db(os.path.join(self._tmp.name, "test_monitor.db"))
        monitor.clear_buffers()
        self.now = datetime(2026, 8, 21, 10, 0)
        self.now_ts = self.now.replace(tzinfo=monitor._CST).timestamp()
        # create_trade 会校验日K; 离线单测用宽松 mock
        self._bar_patch = mock.patch(
            "market.get_daily_bar",
            side_effect=lambda symbol, date_str: {
                "date": str(date_str)[:10],
                "high": 99999.0,
                "low": 0.01,
                "volume": 1_000_000,
                "open": 10.0,
                "close": 10.0,
            },
        )
        self._bar_patch.start()
        self.addCleanup(self._bar_patch.stop)
        self._bars_patch = mock.patch(
            "market.get_daily_bars",
            side_effect=lambda symbol, dates: {
                str(d)[:10]: {
                    "date": str(d)[:10],
                    "high": 99999.0,
                    "low": 0.01,
                    "volume": 1_000_000,
                    "open": 10.0,
                    "close": 10.0,
                }
                for d in dates
            },
        )
        self._bars_patch.start()
        self.addCleanup(self._bars_patch.stop)

    def tearDown(self):
        monitor.clear_buffers()
        trades._db_path = self._orig_db
        trades.PBKDF2_ITERATIONS = self._orig_iter
        self._tmp.cleanup()

    def _open(self, user_id, symbol, name, entry=10.0, **risk):
        return trades.create_trade(user_id, {
            "symbol": symbol, "name": name, "status": "open",
            "entry_price": entry, "quantity": 100,
            "entry_date": "2026-08-20", "entry_reason": "突破买入",
            **risk,
        })

    def _quote(self, last, ts, volume=200, open_=10.0):
        return {"last_price": last, "volume": volume, "timestamp": ts, "open": open_}


class TestIntradaySubscription(PollPipelineTestCase):
    """真实的快照发布/读取、临时 SQLite，行情和时钟使用离线样本。"""

    stock = "600000.SH"
    etf = "510300.SH"
    index = "000001.SH"

    def setUp(self):
        super().setUp()
        self.uid = trades.create_user("admin", "secret123", is_admin=True)
        self.worker = monitor.quote_snapshots.SnapshotWorker(mock.Mock())
        self.sub = monitor._IntradaySubscription(self.worker)
        self.feed = FakeFeed()
        self.feed.poll_interval = mock.Mock(return_value=20)
        self.enterContext(mock.patch.dict(monitor._status))
        self.enterContext(mock.patch.object(trades, "_now", side_effect=lambda: self.now))
        self.enterContext(mock.patch.object(market_hours, "now", side_effect=lambda: self.now))
        self.enterContext(mock.patch.object(monitor, "_bar_dates_cache", {}))
        self.kline = self.enterContext(mock.patch("market.fetch_kline", return_value=(None, "")))
        monitor.invalidate_line_monitors()
        self.addCleanup(monitor.invalidate_line_monitors)

    def publish(self, symbol, price, **fields):
        stamp = self.now.replace(tzinfo=monitor._CST).timestamp()
        pool = "CN_ETF" if symbol == self.etf else "CN_Stock"
        quote = dict(self._quote(price, stamp), name="行情名称", change_pct=1.25,
                     quote_status="live", quote_trade_date=self.now.date().isoformat(),
                     _revision=self.worker.revision + 1, snapshot_received_at=stamp)
        quote.update(fields)
        self.worker._publish(pool, {**self.worker.pools[pool], symbol: quote})

    def alert(self, symbol):
        trades.create_price_alert(self.uid, symbol, "", [
            {"metric": "price", "op": "<=", "value": 9.5},
            {"metric": "change_pct", "op": "<=", "value": 1.5}])

    def poll(self, sample=True):
        return monitor._poll_once(self.feed, subscription=self.sub, sample=sample, notify=False)

    def test_price_and_horizontal_lines_use_only_published_rows(self):
        self.alert(self.stock)
        self.alert(self.etf)
        for symbol, adjust in ((self.stock, "forward"), (self.etf, "none")):
            trades.save_chart_drawings(self.uid, symbol, "1w", [{
                "type": "hline", "id": symbol, "points": [{"p": 10}],
                "monitor": {"enabled": True, "pct": 2, "adjust": adjust}}])
            self.publish(symbol, 10.5)
        self.poll()
        self.assertFalse(trades.list_monitor_alerts(self.uid))
        with mock.patch.object(monitor, "_evaluate_price_alerts", wraps=monitor._evaluate_price_alerts) as evaluate:
            for symbol in (self.stock, self.etf):
                self.now += timedelta(seconds=1)
                self.publish(symbol, 9)
                self.poll(sample=False)
                self.poll(sample=False)
                self.assertEqual(list(evaluate.call_args.args[1]), [symbol])
                self.assertEqual(monitor.get_status()["n_fresh_quotes"], 2)
            self.assertEqual(evaluate.call_count, 2)
        self.sub = monitor._IntradaySubscription(self.worker)  # 线程重启也遵守持久化冷却
        self.poll()
        self.assertCountEqual([a["alert_type"] for a in trades.list_monitor_alerts(self.uid)],
                              ["price_alert", "trendline_break"] * 2)
        self.assertFalse(self.feed.quotes_calls or self.feed.seed_calls or self.feed.instruments_calls)
        self.kline.assert_not_called()
        self.assertFalse(monitor.get_buffer(self.stock))

    def test_published_stop_does_not_resample_or_request_depth(self):
        self._open(self.uid, self.stock, "浦发", take_profit=12, breakeven=10.5, stop_loss=9.5)
        self.publish(self.stock, 10)
        self.feed.seeds_map[self.stock] = [
            {"ts": self.now_ts + offset, "price": 20, "volume": 100} for offset in (0, 10)]
        self.poll()
        self.assertEqual([p["price"] for p in monitor.get_buffer(self.stock)], [10])
        self.now += timedelta(seconds=3)
        self.publish(self.stock, 9)
        fired = self.poll(sample=False)
        self.assertEqual([r["alert"]["alert_type"] for r in fired], ["sl_breached"])
        self.assertEqual([p["price"] for p in monitor.get_buffer(self.stock)], [10])
        self.assertFalse(self.feed.depth_calls)
        self.now += timedelta(seconds=17)
        self.publish(self.stock, 9)
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.feed.depth_calls, [[self.stock]])
        self.assertEqual(self.feed.seed_calls, [[self.stock]])
        self.assertEqual([p["price"] for p in monitor.get_buffer(self.stock)], [10, 9])
        self.assertFalse(self.feed.quotes_calls)

    def test_fast_target_keeps_quote_context_and_breakeven_waits_for_sample(self):
        self._open(self.uid, self.stock, "浦发", take_profit=12, breakeven=10.5, stop_loss=9.5)
        self.feed.seeds_map[self.stock] = [dict(ts=self.now_ts - 60, price=10, volume=100)]
        self.publish(self.stock, 10)
        self.poll()
        self.now += timedelta(seconds=3)
        self.publish(self.stock, 12, volume=300)
        target, = self.poll(sample=False)
        self.assertEqual(target["alert"]["alert_type"], "tp_reached")
        self.assertIn("+20.00%", target["alert"]["detail"])
        self.now += timedelta(seconds=17)
        self.publish(self.stock, 11)
        crossed, = self.poll()
        self.assertEqual(crossed["alert"]["alert_type"], "breakeven_hit")
        self.assertEqual([p["price"] for p in monitor.get_buffer(self.stock)], [10, 10, 11])

    def test_rest_is_scoped_to_gaps_and_cannot_roll_back(self):
        self.alert(self.stock)
        self.alert(self.index)
        self.publish(self.stock, 10)
        self.feed.quotes_map[self.index] = self._quote(10, self.now_ts)
        self.poll()
        self.assertEqual(self.feed.quotes_calls, [[self.index]])
        self.now += timedelta(seconds=3)
        self.publish(self.stock, 10)
        self.poll(sample=False)
        self.assertEqual(monitor.get_status()["n_fresh_quotes"], 2)
        self.assertEqual(len(self.feed.quotes_calls), 1)
        self.now += timedelta(seconds=monitor.quote_snapshots.MAX_LIVE_AGE + 1)
        self.feed.quotes_map[self.stock] = self._quote(10, self.now_ts + 10)
        self.poll()
        self.assertCountEqual(self.feed.quotes_calls[-1], [self.stock, self.index])
        self.publish(self.stock, 9, timestamp=self.now_ts + 8)
        self.poll(sample=False)
        self.assertFalse(trades.list_monitor_alerts(self.uid))
        self.publish(self.stock, 9)
        self.poll(sample=False)
        self.assertEqual(len(trades.list_monitor_alerts(self.uid)), 1)
        self.assertEqual(len(self.feed.quotes_calls), 2)

    def test_pool_hit_survives_rebound_during_rate_limited_gap_fetch(self):
        self.alert(self.stock)
        self.alert(self.index)
        self.publish(self.stock, 9)
        first_revision = self.worker.revision

        def delayed_429(symbols):
            self.now += timedelta(seconds=3)
            self.publish(self.stock, 10)
            raise feed_mod.RateLimited("429")

        with (mock.patch.object(self.feed, "quotes", side_effect=delayed_429) as fetch,
              mock.patch.object(self.worker, "wait") as wait,
              mock.patch.object(monitor, "_notify_monitor") as push,
              mock.patch.object(monitor, "_evaluate_price_alerts", wraps=monitor._evaluate_price_alerts) as evaluate):
            monitor._poll_once(self.feed, subscription=self.sub)
            self.assertEqual([(a["symbol"], a["price"]) for a in trades.list_monitor_alerts(self.uid)],
                             [(self.stock, 9)])
            monitor._wait_for_updates(self.feed, self.sub)
            self.poll(sample=False)
            fetch.assert_called_once_with([self.index])
            push.assert_called_once()
            self.assertEqual([c.args[0] for c in wait.call_args_list], [first_revision, self.worker.revision])
            self.assertEqual([c.args[1][self.stock]["last_price"] for c in evaluate.call_args_list], [9, 10])
        self.assertEqual(len(trades.list_monitor_alerts(self.uid)), 1)

    def test_gap_recovery_keeps_first_hit_and_uses_fresher_quote_for_gap(self):
        for symbol in (self.stock, self.etf):
            self.alert(symbol)
        self.publish(self.stock, 9)

        def delayed_quotes(symbols):
            self.now += timedelta(seconds=3)
            self.publish(self.stock, 10)
            self.publish(self.etf, 9.1)
            return {self.etf: dict(self._quote(10, self.now_ts), change_pct=1)}

        with mock.patch.object(self.feed, "quotes", side_effect=delayed_quotes) as fetch:
            self.poll()
            fetch.assert_called_once_with([self.etf])
        self.assertCountEqual([(a["symbol"], a["price"]) for a in trades.list_monitor_alerts(self.uid)],
                              [(self.stock, 9), (self.etf, 9.1)])
        with mock.patch.object(monitor, "_evaluate_price_alerts") as evaluate:
            self.poll(sample=False)
            self.poll(sample=False)
            evaluate.assert_called_once()
            self.assertEqual(list(evaluate.call_args.args[1]), [self.stock])

    def test_429_leaves_pool_live_and_recovery_clears_error(self):
        self.alert(self.stock)
        self.alert(self.index)
        self.publish(self.stock, 9)
        self.feed.quotes_exc = feed_mod.RateLimited("429")
        self.poll()
        self.assertEqual(self.feed.quotes_calls, [[self.index]])
        self.assertEqual(monitor.get_status()["last_error"], "429")
        self.assertEqual(monitor.get_status()["n_fresh_quotes"], 1)
        self.assertEqual([r["symbol"] for r in trades.list_monitor_alerts(self.uid)], [self.stock])
        self.feed.quotes_exc = None
        self.feed.quotes_map[self.index] = self._quote(9, self.now_ts)
        self.poll()
        self.assertIsNone(monitor.get_status()["last_error"])
        self.assertEqual(monitor.get_status()["n_fresh_quotes"], 2)

    def test_worker_wait_drives_events_without_slow_poll(self):
        self.alert(self.stock)
        self.publish(self.stock, 10)
        self.poll()
        def wait(revision, timeout):
            self.assertGreater(timeout, 0)
            if revision == 1:
                self.now += timedelta(seconds=3)
                self.publish(self.stock, 9)
        with mock.patch.object(self.worker, "wait", side_effect=wait) as waits, \
                mock.patch.object(monitor, "_notify_monitor") as push:
            monitor._wait_for_updates(self.feed, self.sub)
            self.assertEqual([call.args[0] for call in waits.call_args_list], [1, 2])
            push.assert_called_once()
        self.assertFalse(self.feed.quotes_calls)
        self.assertEqual(len(trades.list_monitor_alerts(self.uid)), 1)

    def test_non_session_publications_and_halted_quotes_are_ignored(self):
        self.alert(self.stock)
        for hour, minute in ((9, 25), (11, 30), (12, 50), (15, 0), (15, 5)):
            self.now = self.now.replace(hour=hour, minute=minute, second=1)
            self.publish(self.stock, 9)
            self.poll()
        self.now = self.now.replace(hour=13, minute=0, second=1)
        self.publish(self.stock, 9, volume=0)
        self.poll()
        self.assertFalse(self.feed.quotes_calls)
        self.assertFalse(trades.list_monitor_alerts(self.uid))
        self.publish(self.stock, 9)
        self.poll(sample=False)
        self.assertEqual(len(trades.list_monitor_alerts(self.uid)), 1)

    def test_slow_seed_crossing_close_cannot_fire(self):
        self._open(self.uid, self.stock, "浦发", take_profit=12, breakeven=10.5, stop_loss=9.5)
        self.now = self.now.replace(hour=14, minute=59, second=59)
        self.publish(self.stock, 9)
        def slow_seed(symbols):
            self.now += timedelta(seconds=2)
            return {}
        self.feed.seed_intraday = slow_seed
        self.assertFalse(self.poll())
        self.assertFalse(self.feed.depth_calls)
        self.assertFalse(trades.list_monitor_alerts(self.uid))

    def test_failed_bar_history_is_not_retried_on_every_publication(self):
        trades.save_chart_drawings(self.uid, self.stock, "1w", [{
            "type": "hline", "id": "hfq", "points": [{"p": 10}],
            "monitor": {"enabled": True, "pct": 2, "adjust": "hfq"}}])
        self.alert(self.etf)
        self.publish(self.stock, 9)
        self.publish(self.etf, 10)
        self.poll()
        for symbol in (self.stock, self.etf):
            self.now += timedelta(seconds=1)
            self.publish(symbol, 9)
            self.poll(sample=False)
            self.assertEqual(monitor.get_status()["n_missing_hfq_basis"], 1)
        self.kline.assert_called_once_with(self.stock, "1d", 1006, adjust="hfq")
        self.assertFalse(self.feed.seed_calls or self.feed.quotes_calls)


class TestPollPipeline(PollPipelineTestCase):
    def test_placeholder_position_name_uses_quote_for_notification_only(self):
        uid = trades.create_user("admin", "secret123", is_admin=True)
        symbol = "600000.SH"
        self._open(uid, symbol, symbol, take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        feed = FakeFeed(quotes={symbol: dict(self._quote(9.0, self.now_ts), name="浦发银行")})
        with _notify_mocks() as send, mock.patch("market._lookup_name") as lookup:
            fired = monitor._poll_once(feed, now_dt=self.now)
        lookup.assert_not_called()
        self.assertIn("**#01 · 浦发银行（600000.SH）**", send.call_args.args[1])
        self.assertEqual(fired[0]["position"]["name"], symbol)

    def test_unsafe_position_name_falls_through_to_quote_or_directory(self):
        symbol = "600000.SH"
        pos = dict(symbol=symbol, name="https://private.invalid/token")
        with mock.patch("market._lookup_name", return_value="浦发银行") as lookup:
            self.assertEqual(monitor.with_symbol_name(pos, {symbol: {"name": "浦发"}})["name"], "浦发")
            self.assertEqual(monitor.with_symbol_name(pos, {symbol: {"name": "NaN"}})["name"], "浦发银行")
            lookup.assert_called_once_with(symbol)
        self.assertEqual(pos["name"], "https://private.invalid/token")

    def test_empty_watchlist_skips_feed_and_dingtalk(self):
        feed = FakeFeed()
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertEqual(fired, [])
        self.assertEqual(feed.quotes_calls, [])
        send.assert_not_called()

    def test_only_authorized_open_with_risk_prices(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        bob = trades.create_user("bob", "secret123")
        closed_uid = trades.create_user("carol", "secret123", is_admin=True)
        self._open(admin, "600000.SH", "浦发", take_profit=12.0, breakeven=10.0, stop_loss=8.0)
        self._open(bob, "000001.SZ", "平安", take_profit=13.0, breakeven=11.0, stop_loss=9.0)
        self._open(admin, "300750.SZ", "宁德")  # 无风控价
        trades.create_trade(closed_uid, {
            "symbol": "601398.SH", "name": "工行", "status": "closed",
            "entry_price": 5.0, "exit_price": 5.5, "quantity": 100,
            "entry_date": "2026-08-01", "exit_date": "2026-08-10",
            "entry_reason": "突破买入", "exit_reason": "止盈(达到目标价)",
            "take_profit": 6.0, "breakeven": 5.0, "stop_loss": 4.5,
        })
        pos = trades.list_monitored_positions()
        self.assertEqual({p["symbol"] for p in pos}, {"600000.SH"})
        trades.set_user_monitor(bob, True)
        pos = trades.list_monitored_positions()
        self.assertEqual({p["symbol"] for p in pos}, {"600000.SH", "000001.SZ"})

    def test_sl_breach_persists_and_notifies(self):
        uid = trades.create_user("admin", "secret123", is_admin=True)
        t = self._open(uid, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        feed = FakeFeed(quotes={"600000.SH": self._quote(9.0, self.now_ts)})
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        types = [x["alert"]["alert_type"] for x in fired]
        self.assertIn("sl_breached", types)
        send.assert_called_once()
        title, text = send.call_args[0]
        self.assertEqual(title, f"持仓监控 · 止损触发 {self.now:%Y-%m-%d %H:%M}")
        self.assertIn("admin", text)
        self.assertIn("600000.SH", text)
        self.assertIn("**#01 · 浦发（600000.SH）**", text)
        self.assertIn("现价 9.00", _plain(text))
        self.assertIn("止损价 9.50", _plain(text))
        self.assertNotRegex(text, "sl_breached|已成交|已卖出")
        last = trades.last_monitor_alert(uid, "600000.SH", "sl_breached")
        self.assertIsNotNone(last)
        self.assertEqual(last["trade_date"], "2026-08-21")
        self.assertEqual(last["price"], 9.0)
        rows = trades.list_monitor_alerts(uid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["trade_id"], t["id"])

    def test_batch_open_with_risk_monitored_and_sl_breach(self):
        """批次 open + 风控价进入监控; 现价击穿止损触发告警(规则同单笔)。"""
        uid = trades.create_user("admin", "secret123", is_admin=True)
        t = trades.create_trade(uid, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "take_profit": 12.0, "stop_loss": 9.5, "breakeven": 10.5,
            "legs": [
                {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-08-10"},
                {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-08-15"},
            ],
        })
        self.assertEqual(t["status"], "open")
        pos = trades.list_monitored_positions()
        self.assertEqual([p["id"] for p in pos], [t["id"]])
        feed = FakeFeed(quotes={"000001.SZ": self._quote(9.0, self.now_ts)})
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        types = [x["alert"]["alert_type"] for x in fired]
        self.assertIn("sl_breached", types)
        send.assert_called_once()
        self.assertIn("000001.SZ", send.call_args[0][1])
        rows = trades.list_monitor_alerts(uid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["trade_id"], t["id"])
        self.assertEqual(rows[0]["alert_type"], "sl_breached")

    def test_batch_without_risk_not_polled(self):
        uid = trades.create_user("admin", "secret123", is_admin=True)
        trades.create_trade(uid, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "legs": [
                {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-08-10"},
            ],
        })
        feed = FakeFeed(quotes={"000001.SZ": self._quote(9.0, self.now_ts)})
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertEqual(fired, [])
        self.assertEqual(feed.quotes_calls, [])
        send.assert_not_called()

    def test_second_poll_same_day_throttled(self):
        trades.create_user("admin", "secret123", is_admin=True)
        uid = 1
        self._open(uid, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        feed = FakeFeed(quotes={"600000.SH": self._quote(9.0, self.now_ts)})
        with _notify_mocks() as send:
            first = monitor._poll_once(feed, now_dt=self.now)
            feed.quotes_map["600000.SH"] = self._quote(8.8, self.now_ts + 300)
            second = monitor._poll_once(feed, now_dt=self.now + timedelta(minutes=5))
        self.assertTrue(first)
        self.assertEqual(second, [])
        self.assertEqual(send.call_count, 1)

    def test_two_users_merged_one_push(self):
        a = trades.create_user("alice", "secret123", is_admin=True)
        b = trades.create_user("bob", "secret123")
        trades.set_user_monitor(b, True)
        self._open(a, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        self._open(b, "000001.SZ", "平安", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        feed = FakeFeed(quotes={
            "600000.SH": self._quote(9.0, self.now_ts),
            "000001.SZ": self._quote(12.0, self.now_ts),
        })
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        kinds = {(x["username"], x["alert"]["alert_type"]) for x in fired}
        self.assertIn(("alice", "sl_breached"), kinds)
        self.assertIn(("bob", "tp_reached"), kinds)
        send.assert_called_once()
        text = send.call_args[0][1]
        self.assertIn("alice", text)
        self.assertIn("bob", text)

    def test_new_trade_picked_up_next_poll(self):
        uid = trades.create_user("admin", "secret123", is_admin=True)
        feed = FakeFeed()
        with _notify_mocks() as send:
            self.assertEqual(monitor._poll_once(feed, now_dt=self.now), [])
            send.assert_not_called()
            self._open(uid, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
            feed.quotes_map["600000.SH"] = self._quote(9.0, self.now_ts)
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertIn("sl_breached", [x["alert"]["alert_type"] for x in fired])
        send.assert_called_once()

    def test_quotes_rate_limited_no_crash_no_push(self):
        trades.create_user("admin", "secret123", is_admin=True)
        self._open(1, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        feed = FakeFeed(quotes_exc=feed_mod.RateLimited("429", retry_after_ms=1500))
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertEqual(fired, [])
        send.assert_not_called()
        self.assertIn("429", monitor.get_status().get("last_error") or "")

    def test_seed_then_quote_and_near_limit_fetches_depth(self):
        trades.create_user("admin", "secret123", is_admin=True)
        self._open(1, "603118.SH", "共进", entry=10.0, take_profit=10.90, breakeven=10.20, stop_loss=9.50)
        seed = [
            {"ts": self.now_ts - 120, "price": 10.00, "volume": 100},
            {"ts": self.now_ts - 60, "price": 10.50, "volume": 200},
        ]
        feed = FakeFeed(
            quotes={"603118.SH": self._quote(11.00, self.now_ts, open_=10.0)},
            instruments={"603118.SH": {"limit_up": 11.00, "limit_down": 9.00}},
            depths={"603118.SH": {
                "timestamp": self.now_ts * 1000,
                "ask_volumes": [0, 0, 0, 0, 0],
                "bid_volumes": [1000, 800, 600, 400, 200],
            }},
            seeds={"603118.SH": seed},
        )
        book = feed.depths_map["603118.SH"]
        book["timestamp"] = (self.now_ts - 3600) * 1000
        stale = monitor._poll_once(feed, now_dt=self.now, persist=False, notify=False)
        stale_types = {x["alert"]["alert_type"] for x in stale}
        self.assertIn("tp_reached", stale_types)
        self.assertNotIn("limit_up_sealed", stale_types)
        book["timestamp"] = self.now_ts * 1000
        feed.depth_calls.clear()
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertEqual(feed.seed_calls, [["603118.SH"]])
        self.assertTrue(feed.depth_calls, "逼近涨停应拉五档")
        types = {x["alert"]["alert_type"] for x in fired}
        self.assertIn("tp_reached", types)
        self.assertIn("limit_up_sealed", types)
        send.assert_called_once()

    def test_dingtalk_false_still_persists_alert(self):
        trades.create_user("admin", "secret123", is_admin=True)
        self._open(1, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        feed = FakeFeed(quotes={"600000.SH": self._quote(9.0, self.now_ts)})
        with _notify_mocks(dingtalk_return=False) as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertTrue(fired)
        send.assert_called_once()
        self.assertIsNotNone(trades.last_monitor_alert(1, "600000.SH", "sl_breached"))

    def test_hold_expire_am_notifies_without_quotes(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        # A 模型 3 日: 8-19 / 8-20 / 8-21 → 到期日即 self.now
        self._open(admin, "000001.SZ", "平安", model_id=1, entry_date="2026-08-19")
        with _notify_mocks() as send:
            fired = monitor._check_hold_expire(now_dt=self.now)
        self.assertEqual([x["alert"]["alert_type"] for x in fired], ["hold_exit_am"])
        send.assert_called_once()
        title, text = send.call_args[0]
        self.assertTrue(title.startswith("持仓到期提醒 2026-08-21"))
        self.assertIn("平安（000001.SZ）", text)
        self.assertIn("**今日到期**", text)
        self.assertIn("推荐持仓 3 个交易日", _plain(text))
        self.assertIn("起算日期 2026-08-19", _plain(text))
        self.assertIn("到期日期 2026-08-21", _plain(text))
        self.assertIn("核对平仓安排", text)
        with _notify_mocks() as send2:
            again = monitor._check_hold_expire(now_dt=self.now + timedelta(minutes=10))
        self.assertEqual(again, [])
        send2.assert_not_called()
        with _notify_mocks() as send3:
            pm = monitor._check_hold_expire(now_dt=datetime(2026, 8, 21, 14, 0))
        self.assertEqual([x["alert"]["alert_type"] for x in pm], ["hold_exit_pm"])
        send3.assert_called_once()

    def test_expiry_and_missing_risk_lookup_do_not_change_position(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        self._open(admin, "000001.SZ", "000001", model_id=1, entry_date="2026-08-19")
        with _notify_mocks() as send, mock.patch("market._lookup_name", return_value="平安银行"):
            monitor._check_hold_expire(now_dt=self.now)
            monitor.check_risk_missing(now_dt=self.now)
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            self.assertIn("平安银行（000001.SZ）", call.args[1])
        self.assertEqual(trades.list_positions_missing_risk_prices()[0]["name"], "000001")

    def test_hold_expire_batch_uses_latest_buy(self):
        """批次按最晚买入日起算: A 模型 3 日, 08-19→08-21 上午应提醒。"""
        admin = trades.create_user("admin", "secret123", is_admin=True)
        trades.create_trade(admin, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "model_id": 1,
            "legs": list(reversed([
                {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-08-03"},
                {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-08-19"},
            ])),
        })
        with _notify_mocks():
            fired = monitor._check_hold_expire(now_dt=self.now)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["alert"]["alert_type"], "hold_exit_am")
        self.assertIn("2026-08-19", fired[0]["alert"]["detail"])

    def test_hold_expire_batch_ignores_seq_when_dates_inverted(self):
        """笔数末买早于笔数首买时, 仍按日历最晚买入日到期 (非笔数末腿)。"""
        admin = trades.create_user("admin", "secret123", is_admin=True)
        # 笔数第1=08-19, 第2=08-03; 若误用笔数末腿会起算 08-03, 08-21 不应提醒
        trades.create_trade(admin, {
            "type": "batch", "symbol": "000002.SZ", "name": "万科A",
            "model_id": 1,
            "legs": list(reversed([
                {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-08-19"},
                {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-08-03"},
            ])),
        })
        with _notify_mocks() as send:
            fired = monitor._check_hold_expire(now_dt=self.now)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["position"]["symbol"], "000002.SZ")
        self.assertEqual(fired[0]["alert"]["alert_type"], "hold_exit_am")
        self.assertIn("起算 2026-08-19", fired[0]["alert"]["detail"])
        send.assert_called_once()


class TestRiskMissing(PollPipelineTestCase):
    """未设止盈/保本/止损的持仓: 每日提醒一次, 授权口径与监控一致。"""

    def test_selects_only_open_without_risk_prices(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        bob = trades.create_user("bob", "secret123")
        self._open(admin, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        self._open(admin, "300750.SZ", "宁德")           # 未设风控 → 命中
        self._open(bob, "000001.SZ", "平安")             # 未授权 → 不命中
        trades.create_trade(admin, {
            "type": "reverse_repo", "symbol": "204001.SH", "name": "GC001",
            "entry_price": 100.0, "quantity": "1000", "entry_date": "2026-08-20",
            "entry_reason": "逆回购", "repo_days": 1, "repo_rate": 1.8,
        })
        rows = trades.list_positions_missing_risk_prices()
        self.assertEqual({r["symbol"] for r in rows}, {"300750.SZ"})
        trades.set_user_monitor(bob, True)
        rows = trades.list_positions_missing_risk_prices()
        self.assertEqual({r["symbol"] for r in rows}, {"300750.SZ", "000001.SZ"})
        # 只看自己
        rows = trades.list_positions_missing_risk_prices(user_id=bob)
        self.assertEqual({r["symbol"] for r in rows}, {"000001.SZ"})

    def test_fires_once_per_day_then_again_next_day(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        self._open(admin, "300750.SZ", "宁德")
        with _notify_mocks() as send:
            first = monitor.check_risk_missing(now_dt=self.now)
            second = monitor.check_risk_missing(now_dt=self.now)
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [], "同一天不重复提醒")
        send.assert_called_once()
        self.assertIn("持仓未设风控价", send.call_args.args[0])
        self.assertIn("300750.SZ", send.call_args.args[1])
        self.assertIn("**待补风控价**", send.call_args.args[1])
        self.assertIn("**#01 · 宁德（300750.SZ）**", send.call_args.args[1])
        self.assertIn("「交易记录」", send.call_args.args[1])
        alerts = trades.list_monitor_alerts(admin)
        self.assertEqual(alerts[0]["alert_type"], "risk_missing")
        self.assertEqual(alerts[0]["symbol"], "300750.SZ")
        self.assertIn("未设置止盈/保本/止损", alerts[0]["detail"])
        # 次日再来一条
        tmrw = datetime(2026, 8, 24, 9, 40)
        with _notify_mocks() as send2:
            again = monitor.check_risk_missing(now_dt=tmrw)
        self.assertEqual(len(again), 1)
        send2.assert_called_once()

    def test_two_positions_same_symbol_each_reminded(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        self._open(admin, "300750.SZ", "宁德", entry=100.0)
        self._open(admin, "300750.SZ", "宁德", entry=110.0)
        with _notify_mocks():
            fired = monitor.check_risk_missing(now_dt=self.now)
        self.assertEqual(len(fired), 2, "同标的两笔持仓各自提醒, 互不遮挡")
        self.assertEqual(len(trades.list_monitor_alerts(admin)), 2)

    def test_nothing_to_remind_no_push(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        self._open(admin, "600000.SH", "浦发", take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        with _notify_mocks() as send:
            self.assertEqual(monitor.check_risk_missing(now_dt=self.now), [])
        send.assert_not_called()

    def test_notify_off_still_persists(self):
        admin = trades.create_user("admin", "secret123", is_admin=True)
        self._open(admin, "300750.SZ", "宁德")
        with _notify_mocks() as send:
            fired = monitor.check_risk_missing(now_dt=self.now, notify=False)
        self.assertEqual(len(fired), 1)
        send.assert_not_called()
        self.assertEqual(len(trades.list_monitor_alerts(admin)), 1)


class _StopLoop(Exception):
    """在 sleep 处打断调度循环。"""


class TestRiskReminderScheduler(unittest.TestCase):
    """交易日到点触发一次; 非交易日/未到点不触发。"""

    def _run_loop(self, now, trading=True, at=(9, 35)):
        calls = []

        def fake_sleep(_sec):
            raise _StopLoop()

        with mock.patch.object(monitor.market_hours, "now", lambda: now), \
             mock.patch.object(monitor.market_hours, "is_trading_day", lambda v=None: trading), \
             mock.patch.object(monitor, "_risk_reminder_at", lambda: at), \
             mock.patch.object(monitor, "check_risk_missing",
                               lambda now_dt=None: calls.append(now_dt) or []), \
             mock.patch.object(monitor.time, "sleep", side_effect=fake_sleep):
            with self.assertRaises(_StopLoop):
                monitor._risk_reminder_loop()
        return calls

    def test_fires_after_configured_time(self):
        calls = self._run_loop(datetime(2026, 8, 21, 9, 40))
        self.assertEqual(len(calls), 1)

    def test_skips_before_time_and_non_trading_day(self):
        self.assertEqual(self._run_loop(datetime(2026, 8, 21, 9, 0)), [])
        self.assertEqual(self._run_loop(datetime(2026, 8, 22, 10, 0), trading=False), [])

    def test_invalid_env_falls_back_to_default(self):
        with mock.patch.dict(os.environ, {"RISK_REMINDER_AT": "25:99"}):
            self.assertEqual(monitor._risk_reminder_at(), monitor.RISK_REMINDER_DEFAULT_AT)
        with mock.patch.dict(os.environ, {"RISK_REMINDER_AT": "07:05"}):
            self.assertEqual(monitor._risk_reminder_at(), (7, 5))

    def test_window_blocks_late_evening_restart(self):
        """回归: 只判"不早于 09:35"会让晚间重启在 20:00 推一条提醒。"""
        self.assertTrue(monitor._risk_reminder_due(datetime(2026, 8, 21, 9, 40)))
        self.assertTrue(monitor._risk_reminder_due(datetime(2026, 8, 21, 11, 30)))
        self.assertFalse(monitor._risk_reminder_due(datetime(2026, 8, 21, 9, 0)))
        self.assertFalse(monitor._risk_reminder_due(datetime(2026, 8, 21, 20, 0)))
        self.assertFalse(monitor._risk_reminder_due(datetime(2026, 8, 21, 15, 10)))

    def test_window_end_follows_env(self):
        with mock.patch.dict(os.environ, {"RISK_REMINDER_WINDOW_MIN": "60"}):
            self.assertTrue(monitor._risk_reminder_due(datetime(2026, 8, 21, 10, 20)))
            self.assertFalse(monitor._risk_reminder_due(datetime(2026, 8, 21, 10, 40)))


class TestRestFeedMock(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(feed_mod.af_limits, "BUDGET_DIR", Path(directory)))

    def test_large_monitor_set_rotates_under_existing_six_request_allowance(self):
        symbols = [f"{600000 + i}.SH" for i in range(301)]
        af = mock.Mock()
        af.quotes.get.return_value = None
        backend = feed_mod.RestFeed(lambda: af)
        with mock.patch("shared_budget.time.time", return_value=1000) as clock:
            backend.quotes(symbols)
            self.assertEqual(af.quotes.get.call_count, 6)
            backend.quotes(symbols)
            self.assertEqual(af.quotes.get.call_count, 6)
            clock.return_value += 60
            backend.quotes(symbols)
        sent = [call.kwargs["symbols"] for call in af.quotes.get.call_args_list]
        self.assertEqual(sent[6][0], symbols[-1])
        self.assertEqual(set().union(*sent), set(symbols))
        self.assertTrue(all(len(batch) <= 50 for batch in sent))

    def test_poll_interval(self):
        f = feed_mod.RestFeed(lambda: None)
        self.assertEqual(f.poll_interval(10), 20.0)
        self.assertEqual(f.poll_interval(101), 30.0)

    def test_quotes_fallback_when_af_down(self):
        af = mock.Mock()
        af.quotes.get.side_effect = RuntimeError("af down")
        got = {}

        def fallback(symbols, fresh=True):
            got["symbols"] = list(symbols)
            got["fresh"] = fresh
            return {"600000.SH": {"last_price": 10.5, "volume": 123, "name": "浦发"}}

        f = feed_mod.RestFeed(lambda: af, fallback_quotes=fallback)
        out = f.quotes(["600000.SH"])
        self.assertEqual(got["symbols"], ["600000.SH"])
        self.assertTrue(got["fresh"])
        self.assertEqual(out["600000.SH"]["last_price"], 10.5)
        self.assertEqual(out["600000.SH"]["volume"], 123)

    def test_quotes_429_sets_backoff(self):
        af = mock.Mock()

        class E(Exception):
            retry_after_ms = 2500

        af.quotes.get.side_effect = E("HTTP 429")
        f = feed_mod.RestFeed(lambda: af)
        with self.assertRaises(feed_mod.RateLimited) as cm:
            f.quotes(["600000.SH"])
        self.assertEqual(cm.exception.retry_after_ms, 2500)
        self.assertTrue(f.in_backoff())
        self.assertEqual(f.quotes(["600000.SH"]), {})

    def test_instruments_cached_same_day(self):
        af = mock.Mock()
        af.instruments.batch.return_value = [{
            "symbol": "600000.SH",
            "ext": {"limit_up": 11.0, "limit_down": 9.0, "name": "浦发"},
        }]
        f = feed_mod.RestFeed(lambda: af)
        a = f.instruments(["600000.SH"])
        b = f.instruments(["600000.SH"])
        self.assertEqual(a["600000.SH"]["name"], "浦发")
        self.assertEqual(a["600000.SH"]["limit_up"], 11.0)
        self.assertEqual(b["600000.SH"]["limit_down"], 9.0)
        af.instruments.batch.assert_called_once_with(["600000.SH"])

    def test_instruments_retry_only_bad_limits_and_keep_placeholders_out_of_alerts(self):
        etf, stock = "588200.SH", "600000.SH"
        af = mock.Mock()
        af.instruments.batch.side_effect = [
            [{"symbol": etf, "ext": {"limit_up": 99999, "limit_down": "0.677", "name": "科创芯片"}},
             {"symbol": stock, "ext": {"limit_up": 11, "limit_down": 9}}],
            [{"symbol": etf, "ext": {"limit_up": 1.015, "limit_down": 0.677}}],
        ]
        f = feed_mod.RestFeed(lambda: af)
        now = datetime(2026, 8, 21, 9, 32)
        with mock.patch.object(feed_mod.market_hours, "now", return_value=now) as clock:
            limits = f.instruments([etf, stock])[etf]
            self.assertEqual(limits, {"limit_up": None, "limit_down": 0.677, "name": "科创芯片"})
            alert, = monitor.evaluate_alerts(
                dict(entry_price=0.8, take_profit=0.91),
                dict(price=0.9, v60_pm=.024, vs_open=.06, monotone_up=True), limits, now_dt=now)
            self.assertEqual(alert["alert_type"], "accel_up")
            self.assertNotIn("涨停", alert["highlight"])
            clock.return_value = now + timedelta(seconds=299)
            self.assertIsNone(f.instruments([etf, stock])[etf]["limit_up"])
            af.instruments.batch.assert_called_once_with([etf, stock])
            clock.return_value = now + timedelta(minutes=5)
            self.assertEqual(f.instruments([etf, stock])[etf]["limit_up"], 1.015)
            af.instruments.batch.assert_called_with([etf])

    def _check_instrument_retry(self, second_batch):
        etf = "588200.SH"
        partial = {"limit_up": None, "limit_down": 0.677, "name": "科创芯片"}
        recovered = {**partial, "limit_up": 1.015}
        af = mock.Mock()
        af.instruments.batch.side_effect = [
            [{"symbol": etf, "ext": {**partial, "limit_up": 99999}}],
            second_batch,
            [{"symbol": etf, "ext": recovered}],
        ]
        f = feed_mod.RestFeed(lambda: af)
        start = datetime(2026, 8, 21, 10, 0)
        with mock.patch.object(market_hours, "now", return_value=start) as clock:
            self.assertEqual(f.instruments([etf]).get(etf), partial)
            clock.return_value = start + timedelta(minutes=5)
            self.assertEqual(f.instruments([etf]).get(etf), partial)
            self.assertEqual(af.instruments.batch.call_count, 2)
            clock.return_value = start + timedelta(minutes=9, seconds=59)
            self.assertEqual(f.instruments([etf]).get(etf), partial)
            self.assertEqual(af.instruments.batch.call_count, 2)
            clock.return_value = start + timedelta(minutes=10)
            self.assertEqual(f.instruments([etf]).get(etf), recovered)
            self.assertEqual(af.instruments.batch.call_count, 3)

    def test_instruments_retry_continues_after_null_or_missing_limit(self):
        for fields in ({"limit_up": None}, {}):
            with self.subTest(fields=fields):
                ext = {"limit_down": 0.677, "name": "科创芯片", **fields}
                self._check_instrument_retry([{"symbol": "588200.SH", "ext": ext}])

    def test_instruments_failed_retry_keeps_partial_limits_and_backs_off(self):
        for response in (RuntimeError("af down"), []):
            with self.subTest(response=response):
                self._check_instrument_retry(response)

    def test_instruments_failed_retry_never_reuses_prior_day_or_preopen_limits(self):
        etf = "588200.SH"
        opening = datetime(2026, 8, 21, 9, 30)
        for start in (datetime(2026, 8, 20, 14, 59), opening - timedelta(minutes=2)):
            with self.subTest(start=start), mock.patch.object(market_hours, "now", return_value=start) as clock:
                af = mock.Mock()
                af.instruments.batch.side_effect = [
                    [{"symbol": etf, "ext": {"limit_up": 99999, "limit_down": 0.677}}],
                    [],
                ]
                f = feed_mod.RestFeed(lambda: af)
                self.assertEqual(f.instruments([etf])[etf]["limit_down"], 0.677)
                clock.return_value = opening
                self.assertIsNone(f.instruments([etf]).get(etf, {}).get("limit_down"))
                self.assertEqual(af.instruments.batch.call_count, 2)

    def test_instrument_limits_reject_invalid_values_independently(self):
        for value in (0, -1, "nan", float("inf"), "99999", "99999.999", True, "—"):
            with self.subTest(value=value):
                af = mock.Mock()
                af.instruments.batch.return_value = [
                    {"symbol": "588200.SH", "ext": {"limit_up": "1.015", "limit_down": value}}]
                limits = feed_mod.RestFeed(lambda: af).instruments(["588200.SH"])["588200.SH"]
                self.assertEqual(limits["limit_up"], 1.015)
                self.assertIsNone(limits["limit_down"])

    def test_quote_name_skips_missing_dataframe_cells_and_codes(self):
        import pandas as pd
        row = {"symbol": "600000.SH", "name": "浦发银行", "ext": {"name": "浦发"}}
        for value in (pd.NA, float("nan"), " ", "600000", "600000.sh"):
            with self.subTest(value=value):
                quote = feed_mod._row_to_quote({**row, "ext.name": value})
                self.assertEqual(quote["name"], "浦发")

    def test_quotes_parses_dataframe(self):
        import pandas as pd
        af = mock.Mock()
        af.quotes.get.return_value = pd.DataFrame([{
            "symbol": "600000.SH",
            "last_price": 10.5,
            "prev_close": 10.0,
            "open": 10.1,
            "high": 10.6,
            "low": 10.0,
            "volume": 1000,
            "amount": 10500.0,
            "timestamp": 1_700_000_000_000,  # ms
            "ext.name": "浦发",
            "ext.change_pct": 0.05,
        }])
        f = feed_mod.RestFeed(lambda: af)
        out = f.quotes(["600000.SH"])
        q = out["600000.SH"]
        self.assertEqual(q["last_price"], 10.5)
        self.assertAlmostEqual(q["timestamp"], 1_700_000_000.0)
        self.assertEqual(q["name"], "浦发")
        # 单位契约: AF 官方小数 0.05 → 百分数 5.0 (monitor 涨跌幅预警依赖此口径)
        self.assertAlmostEqual(q["change_pct"], 5.0)

    def test_depth_batch_native_permission(self):
        af = mock.Mock()
        af.depth.batch.side_effect = PermissionError("batch not available")
        with self.assertRaises(PermissionError):
            feed_mod.depth_batch_native(af, ["A.SH"])


class TestRestFeedDepth(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(feed_mod.af_limits, "BUDGET_DIR", Path(directory)))
        self.clock = self.enterContext(mock.patch.object(
            market_hours, "now", return_value=datetime(2026, 12, 1, 14, 53)))
        self.af = mock.Mock()
        self.backend = feed_mod.RestFeed(lambda: self.af)
        self.af.depth.get.side_effect = self.book

    @staticmethod
    def book(symbol):
        return {"symbol": symbol, "ask_volumes": [0] * 5, "bid_volumes": [100] * 5}

    @staticmethod
    def denied():
        from alphafeed import PermissionError as AFPermissionError
        return AFPermissionError("not available on your current plan",
                                 code="PLAN_REQUIRED", status_code=403)

    def test_native_splits_at_100_within_market_and_deduplicates(self):
        from alphafeed.resources.depth import Depth

        mainland = [f"{600000 + i}.SH" for i in range(100)] + ["000001.SZ"]
        hk, us = "00700.HK", "AAPL.US"
        batches = []

        def respond(endpoint, *, params):
            self.assertEqual(endpoint, "/v1/depth/batch")
            symbols = params["symbols"].split(",")
            batches.append(tuple(symbols))
            return {"data": {s: self.book(s) for s in symbols}}

        transport = mock.Mock()
        transport.get.side_effect = respond
        self.af.depth = Depth(transport)
        symbols = [mainland[0], hk, us, *mainland, hk]
        self.assertEqual(self.backend.depth(symbols), {s: self.book(s) for s in symbols})
        self.assertCountEqual(batches, [tuple(mainland[:100]), (mainland[100],), (hk,), (us,)])
        self.assertEqual(transport.get.call_count, 4)

    def test_explicit_denial_only_falls_back_for_that_market_until_next_day(self):
        cn, hk1, hk2 = "600000.SH", "00700.HK", "00941.HK"
        asked = []

        def native(symbols, **kwargs):
            asked.append(tuple(symbols))
            if hk1 in symbols and self.clock.return_value.day == 1:
                raise self.denied()
            return {s: self.book(s) for s in symbols}

        self.af.depth.batch.side_effect = native
        for _ in range(2):
            self.assertEqual(self.backend.depth([hk1, cn, hk2, hk1]),
                             {s: self.book(s) for s in (cn, hk1, hk2)})
        self.assertCountEqual(asked, [(hk1, hk2), (cn,), (cn,)])
        self.assertEqual(self.af.depth.get.call_args_list,
                         [mock.call(hk1), mock.call(hk2)] * 2)
        self.clock.return_value += timedelta(days=1)
        self.assertEqual(self.backend.depth([hk1]), {hk1: self.book(hk1)})
        self.assertEqual(asked[-1], (hk1,))
        self.assertEqual(self.af.depth.get.call_count, 4)

    def test_sdk_entitlement_messages_confirm_denial_even_with_generic_code(self):
        from alphafeed import PermissionError as AFPermissionError

        cases = [
            ("600000.SH", "FORBIDDEN", "Access mode 'batch' not available for 盘口数据查询"),
            ("600000.SH", 403, "Feature not enabled: depth_batch"),
            ("00700.HK", 403, "No permission for 盘口数据查询 (markets: HK)"),
        ]
        for symbol, code, message in cases:
            with self.subTest(message=message):
                self.af.depth.reset_mock()
                self.af.depth.batch.side_effect = AFPermissionError(message, code=code, status_code=403)
                backend = feed_mod.RestFeed(lambda: self.af)
                for _ in range(2):
                    self.assertEqual(backend.depth([symbol]), {symbol: self.book(symbol)})
                self.assertEqual(self.af.depth.batch.call_count, 1)
                self.assertEqual(self.af.depth.get.call_count, 2)

    def test_transient_or_credential_errors_do_not_switch_to_single_symbol(self):
        from alphafeed import APIError, AuthenticationError, PermissionError as AFPermissionError
        from alphafeed import TimeoutError as AFTimeoutError

        symbol = "600000.SH"
        errors = [
            AFPermissionError("Forbidden", code="FORBIDDEN", status_code=403),
            AFPermissionError("No permission", code=403, status_code=403),
            AFPermissionError("IP address is not allowed", code="IP_DENIED", status_code=403),
            AFPermissionError("Plan quota exhausted", code="QUOTA_EXCEEDED", status_code=403),
            APIError("Plan quota exhausted", code="QUOTA_EXCEEDED", status_code=402),
            AuthenticationError("Invalid API key", code="UNAUTHORIZED", status_code=401),
            AFTimeoutError("Request timed out"),
        ]
        for error in errors:
            with self.subTest(error=repr(error)):
                self.af.depth.batch.side_effect = [error, {symbol: self.book(symbol)}]
                self.assertEqual(self.backend.depth([symbol]), {})
                self.assertEqual(self.backend.depth([symbol]), {symbol: self.book(symbol)})
                self.af.depth.get.assert_not_called()

    def test_empty_and_partial_native_results_do_not_request_missing_symbols(self):
        a, b = "600000.SH", "000001.SZ"
        self.af.depth.batch.side_effect = [{}, {a: self.book(a)}, {b: self.book(b)}]
        self.assertEqual(self.backend.depth([a, b]), {})
        self.assertEqual(self.backend.depth([a, b]), {a: self.book(a)})
        self.assertEqual(self.backend.depth([b]), {b: self.book(b)})
        self.af.depth.get.assert_not_called()

    def test_native_budget_exhaustion_returns_completed_batch_until_window_reopens(self):
        budget = feed_mod.af_limits.shared_endpoint_budget("depth_batch")
        self.assertEqual(budget.capacity, 27)
        self.af.depth.batch.side_effect = lambda symbols: {s: self.book(s) for s in symbols}
        symbols = [f"{600000 + i}.SH" for i in range(101)]
        with mock.patch("shared_budget.time.time", return_value=1000) as clock:
            self.assertTrue(budget.try_acquire(26))
            self.assertEqual(set(self.backend.depth(symbols)), set(symbols[:100]))
            self.assertEqual(self.backend.depth([symbols[-1]]), {})
            self.assertEqual(self.af.depth.batch.call_count, 1)
            clock.return_value += 60
            self.assertEqual(self.backend.depth([symbols[-1]]), {symbols[-1]: self.book(symbols[-1])})
        self.af.depth.get.assert_not_called()

    def test_single_symbol_fallback_obeys_existing_30_per_minute_allocation(self):
        symbols = [f"{600000 + i}.SH" for i in range(32)]
        self.af.depth.batch.side_effect = self.denied()
        self.assertEqual(set(self.backend.depth(symbols)), set(symbols[:30]))
        self.assertEqual(self.backend.depth(symbols[30:]), {})
        self.assertEqual(self.af.depth.batch.call_count, 1)
        self.assertEqual(self.af.depth.get.call_count, 30)

    def test_native_429_backs_off_without_single_symbol_calls(self):
        from alphafeed import RateLimitError
        import pandas as pd

        self.af.depth.batch.side_effect = RateLimitError(
            "Too many requests", code="TOO_MANY_REQUESTS", status_code=429)
        with self.assertRaises(feed_mod.RateLimited):
            self.backend.depth(["600000.SH"])
        self.assertFalse(self.backend.in_backoff())
        self.assertEqual(self.backend.depth(["600000.SH"]), {})
        self.af.depth.batch.assert_called_once()
        self.af.quotes.get.return_value = pd.DataFrame([{"symbol": "600000.SH", "last_price": 10}])
        self.assertIn("600000.SH", self.backend.quotes(["600000.SH"]))
        self.af.depth.get.assert_not_called()

    def test_later_batch_429_preserves_preceding_batch(self):
        from alphafeed import RateLimitError

        symbols = [f"{600000 + i}.SH" for i in range(101)]
        first = {s: self.book(s) for s in symbols[:100]}
        self.af.depth.batch.side_effect = [
            first, RateLimitError("Too many requests", code="TOO_MANY_REQUESTS", status_code=429)]
        self.assertEqual(self.backend.depth(symbols), first)
        self.assertEqual(self.backend.depth(symbols), {})
        self.assertEqual(self.af.depth.batch.call_count, 2)
        self.af.depth.get.assert_not_called()

    def test_single_symbol_fallback_stops_on_429_and_preserves_completed_books(self):
        from alphafeed import RateLimitError

        a, b, c = "600000.SH", "000001.SZ", "000002.SZ"
        self.af.depth.batch.side_effect = self.denied()
        self.af.depth.get.side_effect = [
            self.book(a), RateLimitError("Too many requests", code="TOO_MANY_REQUESTS", status_code=429)]
        self.assertEqual(self.backend.depth([a, b, c]), {a: self.book(a)})
        self.assertEqual(self.af.depth.get.call_args_list, [mock.call(a), mock.call(b)])
        self.assertEqual(self.backend.depth([a, b, c]), {})
        self.assertEqual(self.af.depth.get.call_count, 2)

    def test_reopens_single_budget_at_the_unserved_symbol(self):
        symbols = [f"{600000 + i}.SH" for i in range(31)]
        self.af.depth.batch.side_effect = self.denied()
        with mock.patch("shared_budget.time.time", return_value=1000) as clock:
            self.assertNotIn(symbols[-1], self.backend.depth(symbols))
            clock.return_value += 20
            self.assertEqual(self.backend.depth(symbols), {})
            clock.return_value += 40
            self.assertIn(symbols[-1], self.backend.depth(symbols))
        self.assertEqual(self.af.depth.get.call_count, 60)

    def test_quote_429_preserves_first_batch_and_resumes_at_failed_batch(self):
        from alphafeed import RateLimitError
        import pandas as pd

        symbols = [f"{600000 + i}.SH" for i in range(51)]
        quotes = pd.DataFrame([{"symbol": sym, "last_price": 10} for sym in symbols[:50]])
        limited = RateLimitError("Too many requests", code=429, status_code=429)
        retry = pd.DataFrame([{"symbol": symbols[-1], "last_price": 11}])
        self.af.quotes.get.side_effect = [quotes, limited, retry, quotes.iloc[:0]]
        with mock.patch.object(self.backend, "_publish_snapshot") as publish:
            self.assertEqual(set(self.backend.quotes(symbols)), set(symbols[:50]))
            self.assertEqual(set(publish.call_args.args[0]), set(symbols[:50]))
        self.assertTrue(self.backend.in_backoff())
        self.backend.backoff_until = 0
        self.assertIn(symbols[-1], self.backend.quotes(symbols))
        self.assertEqual(self.af.quotes.get.call_args_list[2].kwargs["symbols"][0], symbols[-1])


class TestPollTimestampFallback(PollPipelineTestCase):
    """缺交易所时间的快照不能用本地收包时间补成有效成交。"""

    def test_missing_timestamp_does_not_seed_live_buffer(self):
        uid = trades.create_user("admin", "secret123", is_admin=True)
        self._open(uid, "600000.SH", "浦发",
                   take_profit=12.0, breakeven=10.5, stop_loss=9.5)
        q = {"last_price": 10.0, "volume": 200, "open": 10.0}  # 无 timestamp
        feed = FakeFeed(quotes={"600000.SH": q})
        with _notify_mocks() as send:
            fired = monitor._poll_once(feed, now_dt=self.now)
        self.assertEqual(fired, [])
        send.assert_not_called()
        self.assertFalse(monitor.get_buffer("600000.SH"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
