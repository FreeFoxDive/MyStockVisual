# -*- coding: utf-8 -*-
"""market_hours.session_phase 边界测试 (唯一时段口径)。

运行:
    venv/Scripts/python.exe -u visual/test/test_market_hours.py
"""
from __future__ import annotations

import queue
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import market_hours  # noqa: E402


class MarketClockTest(unittest.TestCase):
    def test_utc_previous_day_becomes_shanghai_today(self):
        instant = datetime(2026, 9, 14, 17, 14, tzinfo=timezone.utc)
        with mock.patch.object(market_hours, "datetime") as clock:
            clock.now.side_effect = lambda tz: instant.astimezone(tz)
            actual = market_hours.now()
        self.assertEqual(actual, datetime(2026, 9, 15, 1, 14))
        self.assertIsNone(actual.tzinfo)  # existing naive Shanghai wall-clock contract
        clock.now.assert_called_once_with(market_hours._CST)


class SessionPhaseTest(unittest.TestCase):
    def _phase(self, when: str, trading=True):
        dt = datetime.strptime(when, "%Y-%m-%d %H:%M")
        with mock.patch.object(market_hours, "is_trading_day", return_value=trading):
            return market_hours.session_phase(dt)

    def test_non_trading_day(self):
        self.assertEqual(self._phase("2026-09-13 10:00", trading=False), "non_trading")

    def test_pre_open(self):
        self.assertEqual(self._phase("2026-09-14 09:14"), "pre")
        self.assertEqual(self._phase("2026-09-14 00:05"), "pre")

    def test_call_auction(self):
        # 09:15-09:30 集合竞价: 快照已有效 (虚拟匹配价), 但当日 bar 未成型
        self.assertEqual(self._phase("2026-09-14 09:15"), "auction")
        self.assertEqual(self._phase("2026-09-14 09:25"), "auction")
        self.assertEqual(self._phase("2026-09-14 09:29"), "auction")

    def test_trading_morning_and_afternoon(self):
        self.assertEqual(self._phase("2026-09-14 09:30"), "trading")
        self.assertEqual(self._phase("2026-09-14 11:30"), "trading")
        self.assertEqual(self._phase("2026-09-14 13:00"), "trading")
        self.assertEqual(self._phase("2026-09-14 15:00"), "trading")

    def test_lunch_break(self):
        self.assertEqual(self._phase("2026-09-14 11:31"), "break")
        self.assertEqual(self._phase("2026-09-14 12:59"), "break")

    def test_closed(self):
        self.assertEqual(self._phase("2026-09-14 15:01"), "closed")
        self.assertEqual(self._phase("2026-09-14 23:00"), "closed")

    def test_bar_ready_phases_exclude_pre_and_auction(self):
        self.assertIn("trading", market_hours.BAR_READY_PHASES)
        self.assertIn("break", market_hours.BAR_READY_PHASES)
        self.assertIn("closed", market_hours.BAR_READY_PHASES)
        for phase in ("pre", "auction", "non_trading"):
            self.assertNotIn(phase, market_hours.BAR_READY_PHASES,
                             f"{phase} 的当日 bar 未成型, 拼出来是上一交易日的残留")


class LiveGateTest(unittest.TestCase):
    """is_live 是"要不要拉行情"的唯一口径; in_session 仍只表示连续竞价。"""

    def _gates(self, when: str, trading=True):
        dt = datetime.strptime(when, "%Y-%m-%d %H:%M")
        with mock.patch.object(market_hours, "is_trading_day", return_value=trading):
            return (market_hours.is_live(dt), market_hours.in_session(dt),
                    market_hours.can_connect_stream(dt), market_hours.is_auction(dt))

    def test_truth_table(self):
        cases = {
            "2026-09-14 08:59": (False, False, False, False),
            "2026-09-14 09:00": (False, False, True, False),   # 提前建流窗口
            "2026-09-14 09:15": (True, False, True, True),     # 竞价: 取数但不建当日 bar
            "2026-09-14 09:29": (True, False, True, True),
            "2026-09-14 09:30": (True, True, True, False),
            "2026-09-14 11:30": (True, True, True, False),
            "2026-09-14 11:31": (False, False, True, False),   # 午休: 连接保留, 不取数
            "2026-09-14 13:00": (True, True, True, False),
            "2026-09-14 15:00": (True, True, True, False),
            "2026-09-14 15:01": (False, False, False, False),  # 收盘: 连流也停, 不整夜占线程
            "2026-09-14 23:00": (False, False, False, False),
        }
        for when, expected in cases.items():
            with self.subTest(when=when):
                self.assertEqual(self._gates(when), expected)

    def test_non_trading_day_blocks_everything(self):
        self.assertEqual(self._gates("2026-09-13 10:00", trading=False),
                         (False, False, False, False))

    def test_in_session_semantics_unchanged(self):
        """in_session 仍是"连续竞价"—— 量比/停顿判定/监控告警都依赖它。"""
        self.assertFalse(self._gates("2026-09-14 09:20")[1], "竞价不算 in_session")
        self.assertTrue(self._gates("2026-09-14 10:00")[1])
        self.assertFalse(self._gates("2026-09-14 12:00")[1], "午休不算 in_session")


class ClosingAuctionTest(unittest.TestCase):
    """盘口留档窗口: 除两个集合竞价窗口与盘前, 取到的完整盘口都留档。

    588200.SH 2026-09-18 的事故坏在 14:59 (收盘集合竞价) 也被当成"盘中最后一份", 覆盖了
    14:56 那份完整五档; 反过来盘后/午休/非交易日取到的正是"当天最后一份连续竞价盘口",
    实测 (000070.SZ 14:44 → 盘后 15:30 的对照) 比手里那份新, 所以也要留。
    """

    def _gates(self, when: str, trading=True):
        dt = datetime.strptime(when, "%Y-%m-%d %H:%M")
        with mock.patch.object(market_hours, "is_trading_day", return_value=trading):
            return (market_hours.in_closing_auction(dt),
                    market_hours.depth_book_replayable(dt))

    def test_boundaries(self):
        cases = {
            "2026-09-14 09:05": (False, False),   # 盘前: 上游手里还是上一个交易日的盘口
            "2026-09-14 09:20": (False, False),   # 开盘集合竞价 (虚拟撮合队列)
            "2026-09-14 09:30": (False, True),
            "2026-09-14 11:31": (False, True),    # 午休: 11:30 那份正是当天最后一份
            "2026-09-14 12:00": (False, True),
            "2026-09-14 14:56": (False, True),    # 最后一分钟真实五档
            "2026-09-14 14:57": (True, False),    # 收盘集合竞价开始
            "2026-09-14 14:59": (True, False),
            "2026-09-14 15:00": (True, False),    # 整点仍算竞价
            "2026-09-14 15:01": (False, True),    # 收盘后: 上游给的正是收盘那份, 要留档
            "2026-09-14 20:00": (False, True),
        }
        for when, expected in cases.items():
            with self.subTest(when=when):
                self.assertEqual(self._gates(when), expected)

    def test_non_trading_day_can_still_be_stored(self):
        # 周末/假期取到的还是上一个交易日那份, 留档能顶掉手里那份旧的 (快照 key 沿用原交易日)
        self.assertEqual(self._gates("2026-09-19 12:00", trading=False), (False, True))


class LastTradingDayTest(unittest.TestCase):
    """最近一个已收盘的交易日 —— 非交易日给"当天最后一份盘口"找归属交易日用。"""

    def test_inclusive_and_walks_back(self):
        # 当天是交易日 → 就是它自己 (含当天)
        self.assertEqual(market_hours.last_trading_day(datetime(2026, 9, 15, 10, 0)),
                         datetime(2026, 9, 15))
        # 周六/周日 → 退到周五 (跨周末)
        self.assertEqual(market_hours.last_trading_day(datetime(2026, 9, 12, 10, 0)),
                         datetime(2026, 9, 11))
        self.assertEqual(market_hours.last_trading_day("2026-09-13"), datetime(2026, 9, 11))
        # 假期 (日历里整天缺档) → 继续往前退
        self.assertEqual(market_hours.last_trading_day(datetime(2026, 9, 14, 7, 0)),
                         datetime(2026, 9, 14))

    def test_verified_backup_when_calendar_missing(self):
        with mock.patch.dict(market_hours.cn_calendar._cache, clear=True), \
                mock.patch.object(market_hours.cn_calendar, "_sse_days", side_effect=ImportError):
            self.assertEqual(market_hours.last_trading_day("2027-01-01"), datetime(2026, 12, 31))
            self.assertEqual(market_hours.next_trading_day("2026-12-31"), datetime(2027, 1, 4))
            self.assertEqual(market_hours.calendar_source("2027-01-01"), "local")


class NextOpenTest(unittest.TestCase):
    """下一次开盘/开始取数的时刻 (长假与跨日都算准)。"""

    def test_intraday_targets(self):
        # 盘前 → 今日 09:15 起有数据, 09:30 开盘
        pre = datetime(2026, 9, 14, 8, 0)
        self.assertEqual(market_hours.next_live_at(pre), datetime(2026, 9, 14, 9, 15))
        self.assertEqual(market_hours.next_session_open(pre), datetime(2026, 9, 14, 9, 30))
        # 午休 → 今日 13:00
        brk = datetime(2026, 9, 14, 12, 0)
        self.assertEqual(market_hours.next_live_at(brk), datetime(2026, 9, 14, 13, 0))
        self.assertEqual(market_hours.next_session_open(brk), datetime(2026, 9, 14, 13, 0))
        # 盘中 → 没有"下一个"
        trading = datetime(2026, 9, 14, 10, 0)
        self.assertIsNone(market_hours.next_live_at(trading))
        self.assertIsNone(market_hours.next_session_open(trading))

    def test_after_close_rolls_to_next_trading_day(self):
        # 2026-09-18 是周五 → 下一交易日是 09-21 周一
        fri = datetime(2026, 9, 18, 16, 0)
        self.assertEqual(market_hours.next_live_at(fri), datetime(2026, 9, 21, 9, 15))
        self.assertEqual(market_hours.next_session_open(fri), datetime(2026, 9, 21, 9, 30))
        self.assertEqual(market_hours.next_stream_at(fri), datetime(2026, 9, 21, 9, 0))

    def test_weekend(self):
        sat = datetime(2026, 9, 19, 10, 0)
        self.assertEqual(market_hours.next_session_open(sat), datetime(2026, 9, 21, 9, 30))
        self.assertEqual(market_hours.next_stream_at(sat), datetime(2026, 9, 21, 9, 0))
        self.assertFalse(market_hours.can_connect_stream(sat), "周末不建流")

    def test_long_holiday_beyond_old_ten_day_scan(self):
        """春节长假 (含前后周末 10 天) 曾让旧实现的 10 天扫描静默放弃。"""
        before = datetime(2026, 2, 13, 16, 0)
        nxt = market_hours.next_session_open(before)
        self.assertEqual(nxt, datetime(2026, 2, 24, 9, 30))
        secs = market_hours.seconds_until_session(before)
        self.assertAlmostEqual(secs, (nxt - before).total_seconds(), delta=1.0)
        self.assertGreater(secs, 10 * 86400, "旧实现到 10 天就放弃并回落成 60s")

    def test_next_trading_day_helper(self):
        self.assertEqual(market_hours.next_trading_day("2026-09-17"), datetime(2026, 9, 18))
        self.assertEqual(market_hours.next_trading_day("2026-09-18", inclusive=True),
                         datetime(2026, 9, 18))
        self.assertEqual(market_hours.next_trading_day(datetime(2026, 9, 19, 10, 0)),
                         datetime(2026, 9, 21))

    def test_invalid_date_falls_back_to_today(self):
        """脏日期不抛异常 (从今天起算), 免得一个参数把接口打成 500。"""
        with mock.patch.object(market_hours, "now", return_value=datetime(2026, 9, 17, 16, 0)):
            self.assertEqual(market_hours.next_trading_day("not-a-date"), datetime(2026, 9, 18))

    def test_seconds_until_live_counts_auction(self):
        # 08:00 → 距 09:15 还有 4500s (不是距 09:30 的 5400s)
        self.assertAlmostEqual(
            market_hours.seconds_until_live(datetime(2026, 9, 14, 8, 0)), 4500.0, delta=1.0)
        self.assertEqual(market_hours.seconds_until_live(datetime(2026, 9, 14, 10, 0)), 0.0)

    def test_seconds_until_session_keeps_continuous_auction_semantics(self):
        """监控线程仍在 09:30 起轮询, 竞价期不触发价格预警。"""
        self.assertAlmostEqual(
            market_hours.seconds_until_session(datetime(2026, 9, 14, 8, 0)), 5400.0, delta=1.0)
        self.assertAlmostEqual(
            market_hours.seconds_until_session(datetime(2026, 9, 14, 9, 20)), 600.0, delta=1.0)


class MarketStatusTest(unittest.TestCase):
    """接口透传的统一快照: 字段口径与 server_ms 时区。"""

    def setUp(self):
        self.enterContext(mock.patch.object(market_hours, "_paused_years", set()))
        self.enterContext(mock.patch.object(market_hours, "_notified_pauses", set()))

    def _status(self, when: str):
        dt = datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
        with mock.patch.object(market_hours, "is_trading_day", return_value=True):
            return market_hours.market_status(dt)

    def test_payload_during_auction(self):
        st = self._status("2026-09-17 09:23:11")
        self.assertEqual(st["session_phase"], "auction")
        self.assertTrue(st["is_auction"])
        self.assertTrue(st["quote_live"], "竞价期要拉行情")
        self.assertFalse(st["in_session"], "in_session 语义不变: 仍只表示连续竞价")
        self.assertTrue(st["stream_allowed"])
        self.assertEqual(st["next_open_at"], "2026-09-17 09:30:00")
        self.assertEqual(st["next_open_in_sec"], 409.0)
        self.assertIsNone(st["next_live_at"], "已在活跃时段就没有'下一次开始取数'")

    def test_payload_after_close(self):
        st = self._status("2026-09-17 15:30:00")
        self.assertEqual(st["session_phase"], "closed")
        self.assertFalse(st["quote_live"])
        self.assertEqual(st["next_live_at"], "2026-09-18 09:15:00")
        self.assertEqual(st["next_live_in_sec"], 63900.0)
        self.assertIn(st["calendar_source"], ("sse", "local"))

    def test_server_ms_is_beijing_epoch(self):
        """now 是 naive 北京时间: 直接 .timestamp() 会在 UTC 容器里差 8 小时。"""
        st = self._status("2026-09-17 09:23:11")
        expected = int(datetime(2026, 9, 17, 1, 23, 11,
                                tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(st["server_ms"], expected)

    def test_new_year_transitions(self):
        self.assertFalse(market_hours.is_trading_day("2027-01-01"))
        self.assertEqual(market_hours.next_trading_day("2026-12-31"), datetime(2027, 1, 4))
        self.assertEqual(market_hours.nth_trading_day("2026-12-31", 2), "2027-01-04")
        holiday = market_hours.market_status(datetime(2027, 1, 1, 10))
        self.assertEqual(holiday["session_phase"], "non_trading")
        for key in ("is_trading_day", "in_session", "quote_live", "stream_allowed", "calendar_paused"):
            self.assertFalse(holiday[key])
        self.assertEqual(holiday["next_stream_at"], "2027-01-04 09:00:00")
        self.assertEqual(holiday["next_live_at"], "2027-01-04 09:15:00")
        self.assertEqual(holiday["next_open_at"], "2027-01-04 09:30:00")
        for hour, minute, expected in [(9, 0, (True, False, False)), (9, 15, (True, True, False)),
                                        (9, 30, (True, True, True)), (12, 0, (True, False, False)),
                                        (15, 1, (False, False, False))]:
            st = market_hours.market_status(datetime(2027, 1, 4, hour, minute))
            self.assertEqual((st["stream_allowed"], st["quote_live"], st["in_session"]), expected)

    def test_unavailable_is_not_closed_and_recovers_without_restart(self):
        cal = market_hours.cn_calendar
        day = datetime(2027, 1, 4, 10)
        with mock.patch.dict(cal._cache, clear=True), \
                mock.patch("error_notify.notify_alert", return_value=True) as notify, \
                mock.patch.object(cal, "monotonic", return_value=1) as clock:
            with mock.patch.object(cal, "_sse_days", side_effect=ImportError), \
                    mock.patch.object(cal, "_local_days", return_value=()):
                self.assertFalse(market_hours.calendar_available(day))
                with self.assertRaises(market_hours.CalendarUnavailable):
                    market_hours.nth_trading_day("2027-01-04", 1)
                st = market_hours.market_status(day)
                self.assertEqual(st["session_phase"], "unavailable")
                self.assertTrue(st["calendar_paused"])
                self.assertIsNone(st["is_trading_day"])
                self.assertFalse(st["stream_allowed"] or st["quote_live"] or st["in_session"])
                self.assertIsNone(st["next_open_at"])
                self.assertEqual(notify.call_count, 1)
            clock.return_value = 32
            self.assertTrue(market_hours.market_status(day)["quote_live"])
            self.assertEqual([call.args[0] for call in notify.call_args_list],
                             ["calendar-paused", "calendar-restored"])

    def test_full_queue_retries_pause_and_recovery_without_duplicates(self):
        import error_notify

        cal = market_hours.cn_calendar
        day = "2027-01-04"
        alerts = queue.Queue(maxsize=1)
        alerts.put_nowait("busy")
        with mock.patch.dict(cal._cache, {2027: (float("inf"), "unavailable", ())}, clear=True), \
                mock.patch.object(error_notify, "_q", alerts), \
                mock.patch.object(error_notify, "_dropped", 0), \
                mock.patch.object(error_notify, "_start_worker"), \
                mock.patch.object(error_notify, "_disabled", return_value=False):
            self.assertFalse(market_hours.calendar_available(day))
            self.assertEqual(alerts.get_nowait(), "busy")
            with self.assertRaises(market_hours.CalendarUnavailable):
                market_hours.is_trading_day(day)
            self.assertEqual(alerts.get_nowait()["source"], "calendar-paused")
            self.assertFalse(market_hours.calendar_available(day))
            self.assertTrue(alerts.empty())

            alerts.put_nowait("busy")
            cal._cache.clear()
            self.assertTrue(market_hours.is_trading_day(day))
            self.assertEqual(alerts.get_nowait(), "busy")
            self.assertTrue(market_hours.calendar_available(day))
            self.assertEqual(alerts.get_nowait()["source"], "calendar-restored")
            self.assertTrue(market_hours.is_trading_day(day))
            self.assertTrue(alerts.empty())
            self.assertEqual(error_notify.stats()["dropped"], 2)

    def test_alert_exception_does_not_hide_calendar_state_or_consume_transition(self):
        cal = market_hours.cn_calendar
        with mock.patch.dict(cal._cache, {2027: (float("inf"), "unavailable", ())}, clear=True), \
                mock.patch("error_notify.notify_alert", side_effect=[RuntimeError("busy"), True]) as send:
            for _ in range(3):
                self.assertTrue(market_hours.market_status(datetime(2027, 1, 4, 10))["calendar_paused"])
            self.assertEqual([c.args[0] for c in send.call_args_list], ["calendar-paused"] * 2)

    def test_no_orphan_recovery_if_pause_was_never_queued(self):
        cal = market_hours.cn_calendar
        with mock.patch.dict(cal._cache, {2027: (float("inf"), "unavailable", ())}, clear=True), \
                mock.patch("error_notify.notify_alert", return_value=False) as send:
            self.assertFalse(market_hours.calendar_available("2027-01-04"))
            cal._cache.clear()
            self.assertTrue(market_hours.is_trading_day("2027-01-04"))
            send.assert_called_once()

    def test_recovery_stays_visible_to_other_checks_during_enqueue(self):
        cal = market_hours.cn_calendar
        seen = []

        def enqueue(source, *_):
            if source == "calendar-paused":
                return True
            # 与另一线程调用 calendar_source 时的无锁检查相同。
            seen.append(market_hours._needs_recovery_check(2027))
            return len(seen) > 1

        with mock.patch("error_notify.notify_alert", side_effect=enqueue):
            with mock.patch.dict(cal._cache, {2027: (float("inf"), "unavailable", ())}):
                self.assertFalse(market_hours.calendar_available("2027-01-04"))
            for _ in range(3):
                self.assertTrue(market_hours.calendar_available("2027-01-04"))
            self.assertEqual(seen, [True, True])
            self.assertFalse(market_hours._needs_recovery_check(2027))

    def test_unknown_next_year_does_not_cancel_today(self):
        with mock.patch("error_notify.notify_alert", return_value=True):
            st = market_hours.market_status(datetime(2027, 12, 31, 16))
            self.assertEqual(st["session_phase"], "closed")
            self.assertTrue(st["is_trading_day"])
            self.assertIsNone(st["next_live_at"])
            self.assertTrue(st["calendar_warnings"])
            with self.assertRaises(market_hours.CalendarUnavailable):
                market_hours.nth_trading_day("2027-12-31", 2)

    def test_cross_year_recovery_checks_each_year(self):
        cal = market_hours.cn_calendar
        market_hours._paused_years.update((2026, 2027))
        market_hours._notified_pauses.update((2026, 2027))
        with mock.patch.dict(cal._cache, {2026: (float("inf"), "unavailable", ())}, clear=True), \
                mock.patch("error_notify.notify_alert", return_value=True) as notify:
            self.assertEqual(market_hours.next_trading_day("2026-12-31"), datetime(2027, 1, 4))
            self.assertEqual(market_hours._paused_years, {2026})
            notify.assert_called_once()
            self.assertIn("2027", notify.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
