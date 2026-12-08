# -*- coding: utf-8 -*-
"""基本信息 (fetch_stock_info) 数据层测试: N日涨幅/量比/交易状态/涨跌停回退/缓存。

麦蕊 get_mr 用假客户端 (SimpleNamespace), quote/日K monkeypatch, 不联网。
运行:
    venv/Scripts/python.exe -u visual/test/test_stock_info.py
"""
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pandas as pd

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import market  # noqa: E402

TODAY = datetime(2026, 6, 30, 10, 0)


def _daily_df(closes, volumes):
    dates = pd.bdate_range(end="2026-06-30", periods=len(closes))
    return pd.DataFrame(
        {
            "open": closes, "high": closes, "low": closes, "close": closes,
            "volume": volumes, "amount": [c * v for c, v in zip(closes, volumes)],
        },
        index=dates,
    )


def _reset_caches():
    market._stock_info_cache.clear()
    market._stock_info_enrichment_cache.clear()
    market._info_quote_bases.clear()
    market._mr_instrument_cache.clear()
    market._mr_valuation_cache.clear()
    market._mr_valuation_rank_cache.clear()
    market._mr_industry_cache.clear()
    market._mr_market_cache.clear()
    market._mr_company_cache.clear()
    market._instrument_meta_cache.clear()


class StockInfoTest(unittest.TestCase):
    def setUp(self):
        _reset_caches()
        self.addCleanup(_reset_caches)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self._patches = [
            mock.patch.object(market, "_MR_VALUATION_DIR", Path(tmp.name)),
            mock.patch.object(market, "_MR_VALUATION_RANK_DIR", Path(tmp.name) / "rankings"),
            mock.patch.object(market, "MAIRUI_API_KEY", "TESTKEY"),
            mock.patch.object(market, "_is_etf", return_value=False),
            mock.patch.object(market, "_is_index_symbol", return_value=False),
            mock.patch.object(market, "_mr_quote_budget"),
            # 涨跌停价首选 AlphaFeed 元数据; 默认置空, 让各用例显式选择要走的分支。
            mock.patch.object(market, "_fetch_instrument_meta", return_value=None),
            mock.patch.object(market.market_hours, "is_trading_day", return_value=True),
            mock.patch.object(market.market_hours, "now", return_value=TODAY),
            mock.patch.object(market.market_hours, "session_elapsed_minutes", return_value=120.0),
            mock.patch.object(market.market_hours, "in_session", return_value=True),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        market._mr_quote_budget.interval = 3.0

    def _quote(self, **kw):
        q = {"name": "测试股", "volume": 1000, "amount": 1e7, "turnover_rate": 1.5,
             "prev_close": 11.85, "last_price": 12.0}
        q.update(kw)
        return q

    def _fake_mr(self, **kw):
        kw.setdefault("stock_ssjy_more", lambda codes: [])
        kw.setdefault("hsdc_himk_syl", lambda: [])
        kw.setdefault("hsdc_himk_sjl", lambda: [])
        return types.SimpleNamespace(**kw)

    def test_cn_full_fields(self):
        # 11 根日K, 末根为今日; 前5日均量 100, 今日 1000 → 量比 20
        closes = [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20]
        volumes = [100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 1000]
        df = _daily_df(closes, volumes)
        mr = self._fake_mr(
            hsdc_himk_roe=lambda: [{"dm": "000001", "mc": "平安银行", "hym": "银行Ⅱ",
                                    "syld": 4.43, "sjl": 0.49}],
            concepts_of_stock=lambda code: [{"code": "sw_yx", "name": "A股-申万行业-银行"}],
            stock_instrument=lambda s: {"up": 13.04, "dp": 10.67, "pc": 11.85, "fv": 1, "tv": 2},
            stock_ssjy_more=lambda codes: [{"dm": "000001", "pe": 4.43, "pb_ratio": 0.49}],
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "平安银行", "mairui")):
            info = market.fetch_stock_info("000001.SZ")

        self.assertEqual(info["industry"], "银行", "行业取申万条目 (覆盖 hym)")
        self.assertEqual(info["pe"], 4.43)
        self.assertEqual(info["pb"], 0.49)
        self.assertEqual(info["limit_up"], 13.04)
        self.assertEqual(info["limit_down"], 10.67)
        self.assertFalse(info["limit_estimated"])
        self.assertAlmostEqual(info["vol_ratio"], 20.0, places=4)
        # N 日涨幅 = 末收 vs N 根之前 (closes[-1-n])
        self.assertAlmostEqual(info["chg_3d"], (20 - 16) / 16 * 100, places=4)
        self.assertAlmostEqual(info["chg_5d"], (20 - 14) / 14 * 100, places=4)
        self.assertAlmostEqual(info["chg_10d"], (20 - 9) / 9 * 100, places=4)
        self.assertEqual(info["volume"], 1000)
        self.assertEqual(info["amount"], 1e7)
        self.assertEqual(info["turnover_rate"], 1.5)
        self.assertEqual((info["trade_status"], info["trade_status_text"]), ("trading", "交易中"))

    def test_shuanghuan_valuation_falls_back_when_roe_empty(self):
        mr = self._fake_mr(
            hsdc_himk_roe=lambda: [],
            concepts_of_stock=lambda code: [],
            stock_instrument=lambda symbol: {},
            stock_ssjy_more=mock.Mock(return_value=[
                {"dm": "002472", "pe": 25.36, "pb_ratio": 2.89}]),
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(None, None, None)):
            info = market.fetch_stock_info("002472.SZ")
            # 强刷信息包仍复用估值缓存, 不重复消耗上游额度。
            again = market.fetch_stock_info("002472.SZ", force=True)
        self.assertEqual((info["pe"], info["pb"]), (25.36, 2.89))
        self.assertEqual((again["pe"], again["pb"]), (25.36, 2.89))
        mr.stock_ssjy_more.assert_called_once_with(["002472"])
        market._mr_quote_budget.acquire.assert_called_once_with(timeout=3.5)

    def test_valuation_uses_snapshot_instead_of_roe(self):
        mr = self._fake_mr(
            hsdc_himk_roe=mock.Mock(return_value=[{"dm": "002472", "syld": 24.0, "sjl": 1.0}]),
            concepts_of_stock=lambda code: [],
            stock_instrument=lambda symbol: {},
            stock_ssjy_more=mock.Mock(return_value=[
                {"dm": "002472", "pe": 25.36, "pb_ratio": "2.89"}]),
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(None, None, None)):
            info = market.fetch_stock_info("002472.SZ")
        self.assertEqual((info["pe"], info["pb"]), (25.36, 2.89))
        mr.hsdc_himk_roe.assert_not_called()

    def test_info_exposes_ranking_metadata_in_full_and_cached_core(self):
        mr = self._fake_mr(
            concepts_of_stock=lambda code: [], stock_instrument=lambda symbol: {},
            hsdc_himk_syl=mock.Mock(return_value=[
                {"dm": "sz000975", "t": "2026-06-29", "dpe": 17.053, "jpe": 999}]),
            hsdc_himk_sjl=mock.Mock(return_value=[
                {"dm": "sz000975", "t": "2026-06-29", "sjl": 4.058}]),
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(None, None, None)):
            info = market.fetch_stock_info("000975.SZ")
            core = market.fetch_stock_info("000975.SZ", force=True, include_enrichment=False)
        for data in (info, core):
            self.assertEqual((data["pe"], data["pb"]), (17.053, 4.058))
            self.assertEqual((data["pe_source"], data["pb_source"]), ("pe_ranking", "pb_ranking"))
            self.assertEqual((data["pe_date"], data["pb_date"]), ("2026-06-29", "2026-06-29"))
        mr.hsdc_himk_syl.assert_called_once()
        mr.hsdc_himk_sjl.assert_called_once()

    def test_000975_off_session_initial_snapshot_populates_info_once(self):
        mr = self._fake_mr(
            concepts_of_stock=lambda code: [], stock_instrument=lambda symbol: {},
            stock_ssjy_more=mock.Mock(return_value=[
                {"dm": "000975", "pe": 13.65, "pb_ratio": 4.14}]),
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 10, 13, 15, 13)), \
             mock.patch.object(market.market_hours, "in_session", return_value=False), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(None, None, None)):
            core = market.fetch_stock_info("000975.SZ", include_enrichment=False)
            self.assertEqual((core["pe"], core["pb"]), (None, None))
            mr.stock_ssjy_more.assert_not_called()
            info = market.fetch_stock_info("000975.SZ")
            again = market.fetch_stock_info("000975.SZ", force=True)
        self.assertEqual((info["pe"], info["pb"]), (13.65, 4.14))
        self.assertEqual((again["pe"], again["pb"]), (13.65, 4.14))
        mr.stock_ssjy_more.assert_called_once_with(["000975"])

    def test_live_quote_does_not_bypass_valuation_cache(self):
        mr = self._fake_mr(
            hsdc_himk_roe=lambda: [], concepts_of_stock=lambda code: [],
            stock_instrument=lambda symbol: {}, stock_ssjy_more=mock.Mock(return_value=[
                {"dm": "002472", "pe": 25.36, "pb_ratio": 2.89}]),
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(pe=99, pb=99)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(None, None, None)):
            core = market.fetch_stock_info("002472.SZ", include_enrichment=False)
            info = market.fetch_stock_info("002472.SZ")
            again = market.fetch_stock_info("002472.SZ", force=True, include_enrichment=False)
        self.assertEqual((core["pe"], core["pb"]), (None, None))
        self.assertEqual((info["pe"], info["pb"]), (25.36, 2.89))
        self.assertEqual((again["pe"], again["pb"]), (25.36, 2.89))
        mr.stock_ssjy_more.assert_called_once()

    def test_valuation_failures_are_cached_and_do_not_break_info(self):
        for response in ([], {"error": "unavailable"},
                         [{"dm": "600000", "pe": 10, "pb_ratio": 1}],
                         [{"dm": "002472", "pe": "--", "pb_ratio": None}]):
            with self.subTest(response=response):
                market._mr_valuation_cache.clear()
                mr = self._fake_mr(stock_ssjy_more=mock.Mock(return_value=response))
                with mock.patch.object(market, "get_mr", return_value=mr):
                    self.assertIsNone(market._mr_stock_valuation("002472"))
                    self.assertIsNone(market._mr_stock_valuation("002472"))
                mr.stock_ssjy_more.assert_called_once()
        market._mr_valuation_cache.clear()
        mr = self._fake_mr(stock_ssjy_more=mock.Mock(side_effect=RuntimeError("unavailable")))
        with mock.patch.object(market, "get_mr", return_value=mr):
            self.assertIsNone(market._mr_stock_valuation("002472"))
            self.assertIsNone(market._mr_stock_valuation("002472"))
        mr.stock_ssjy_more.assert_called_once()

    def test_valuation_budget_exhausted_skips_upstream(self):
        mr = self._fake_mr(stock_ssjy_more=mock.Mock())
        market._mr_quote_budget.acquire.return_value = False
        with mock.patch.object(market, "get_mr", return_value=mr):
            self.assertIsNone(market._mr_stock_valuation("002472"))
        mr.stock_ssjy_more.assert_not_called()

    def test_quote_updates_derived_fields_without_refetching_history(self):
        market._info_quote_bases["000001.SZ"] = {
            "day": TODAY.date(), "closes": {3: 10, 5: 8, 10: 5}, "avg_volume": 100,
        }
        quote = {"last_price": 12, "volume": 1000}
        with mock.patch.object(market.market_hours, "session_elapsed_minutes", return_value=120):
            live = market._live_info_for_quote("000001.SZ", quote)
        self.assertAlmostEqual(live["vol_ratio"], 20)
        self.assertAlmostEqual(live["chg_3d"], 20)
        self.assertAlmostEqual(live["chg_5d"], 50)
        self.assertAlmostEqual(live["chg_10d"], 140)
        self.assertEqual(quote, {"last_price": 12, "volume": 1000})

    def test_core_info_does_not_wait_for_enrichment(self):
        """量比和 N 日涨幅首包不能被 ROE/行业/涨跌停查询拖慢。"""
        df = _daily_df([10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20], [100] * 11)
        mr = mock.Mock()
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")) as kline:
            info = market.fetch_stock_info("002714.SZ", include_enrichment=False)
        self.assertIsNotNone(info["vol_ratio"])
        self.assertIsNotNone(info["chg_3d"])
        self.assertIsNotNone(info["chg_5d"])
        self.assertIsNotNone(info["chg_10d"])
        kline.assert_called_once_with("002714.SZ", "1d", 25, quote_fresh=False)
        mr.hsdc_himk_roe.assert_not_called()
        mr.concepts_of_stock.assert_not_called()
        mr.stock_instrument.assert_not_called()

    def test_volume_ratio_last_session_when_not_today(self):
        # 收盘后/休市: 末根非今日 → 最近一个交易日全天口径 = 当日量 / 前5日均量
        closes = [10] * 8
        df = _daily_df(closes, [100] * 8)
        df.index = pd.to_datetime(["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04",
                                   "2026-06-05", "2026-06-08", "2026-06-09", "2026-06-10"])
        self.assertAlmostEqual(market._volume_ratio_from_df(df), 1.0, places=6)

        # 末根放量 300 → 全天量比 3.0
        df2 = _daily_df(closes, [100, 100, 100, 100, 100, 100, 100, 300])
        df2.index = df.index
        self.assertAlmostEqual(market._volume_ratio_from_df(df2), 3.0, places=6)

    def test_volume_ratio_none_pre_open_or_no_volume(self):
        # 今日已有 bar 但未开盘 (已过分钟=0) → 盘中量比无意义
        df = _daily_df([10] * 8, [100] * 7 + [500])  # 末根为 TODAY
        with mock.patch.object(market.market_hours, "session_elapsed_minutes", return_value=0.0):
            self.assertIsNone(market._volume_ratio_from_df(df))
        # 今日 bar 无成交 (volume=0) → None
        df0 = _daily_df([10] * 8, [100] * 7 + [0])
        self.assertIsNone(market._volume_ratio_from_df(df0))

    def test_limit_fallback_estimated(self):
        df = _daily_df([10] * 8, [100] * 8)
        mr = self._fake_mr(
            hsdc_himk_roe=lambda: [],
            stock_instrument=mock.Mock(side_effect=RuntimeError("boom")),
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(prev_close=10.0)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")):
            info = market.fetch_stock_info("600000.SH")
        self.assertEqual(info["limit_up"], 11.0)
        self.assertEqual(info["limit_down"], 9.0)
        self.assertTrue(info["limit_estimated"])
        self.assertIsNone(info["pe"])
        self.assertIsNone(info["industry"])

    def test_etf_limits_come_from_alphafeed_not_mairui(self):
        """ETF 涨跌停价走 AlphaFeed 元数据; 麦蕊 /hsstock/ 是股票接口, 不应被调用。

        回归: ETF 曾因 plain 门禁整段跳过涨跌停查询, 侧栏一直显示「—」。
        """
        df = _daily_df([10] * 8, [100] * 8)
        mr = mock.Mock()
        meta = {"type": "etf", "limit_up": 5.007, "limit_down": 4.097,
                "float_shares": 3.2e10, "total_shares": 3.2e10}
        with mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "_fetch_instrument_meta", return_value=meta), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(prev_close=4.552)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "沪深300ETF", "alphafeed")):
            info = market.fetch_stock_info("510300.SH")
        self.assertEqual(info["limit_up"], 5.007)
        self.assertEqual(info["limit_down"], 4.097)
        # /api/kline 不再同步等 instruments, 份额改由 stock-info 带回
        self.assertEqual(info["float_shares"], 3.2e10)
        self.assertFalse(info["limit_estimated"], "AlphaFeed 真实值不应标记为估算")
        # 行业/PE/PB 仍只对个股有意义
        self.assertIsNone(info["industry"])
        self.assertIsNone(info["pe"])
        mr.stock_instrument.assert_not_called()
        mr.hsdc_himk_roe.assert_not_called()
        mr.stock_ssjy_more.assert_not_called()

    def test_etf_without_limits_stays_none_not_estimated(self):
        """ETF 取不到涨跌停时保持 None (前端显示「—」), 不用前收估算冒充限制。"""
        df = _daily_df([10] * 8, [100] * 8)
        mr = mock.Mock()
        meta = {"type": "etf", "limit_up": None, "limit_down": None}
        with mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "_fetch_instrument_meta", return_value=meta), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(prev_close=4.552)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "alphafeed")):
            info = market.fetch_stock_info("510300.SH")
        self.assertIsNone(info["limit_up"])
        self.assertIsNone(info["limit_down"])
        self.assertFalse(info["limit_estimated"], "ETF 永不回退 ±10% 估算")
        mr.stock_instrument.assert_not_called()

    def test_stock_alphafeed_limits_win_over_mairui(self):
        """个股: AlphaFeed 真实涨跌停优先于麦蕊, 麦蕊仅在缺失时兜底。"""
        df = _daily_df([10] * 8, [100] * 8)
        meta = {"type": "stock", "limit_up": 12.34, "limit_down": 8.06}
        mr = self._fake_mr(
            hsdc_himk_roe=lambda: [{"dm": "000001", "syld": 4.43, "sjl": 0.49}],
            concepts_of_stock=lambda code: [],
            stock_instrument=lambda s: {"up": 13.04, "dp": 10.67, "pc": 10.2},
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "_fetch_instrument_meta", return_value=meta), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(prev_close=10.2)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")):
            info = market.fetch_stock_info("000001.SZ")
        self.assertEqual(info["limit_up"], 12.34)
        self.assertEqual(info["limit_down"], 8.06)
        self.assertFalse(info["limit_estimated"])

    def test_stock_alphafeed_partial_limits_fall_back_to_mairui(self):
        """个股: AlphaFeed 只给出一边时, 另一边由麦蕊补齐 (不整体丢弃)。"""
        df = _daily_df([10] * 8, [100] * 8)
        meta = {"type": "stock", "limit_up": None, "limit_down": 10.67}
        mr = self._fake_mr(
            hsdc_himk_roe=lambda: [],
            concepts_of_stock=lambda code: [],
            stock_instrument=lambda s: {"up": 13.04, "dp": 10.67, "pc": 11.85},
        )
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "_fetch_instrument_meta", return_value=meta), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(prev_close=11.85)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")):
            info = market.fetch_stock_info("000001.SZ")
        self.assertEqual(info["limit_up"], 13.04, "缺失的一边由麦蕊补齐")
        self.assertEqual(info["limit_down"], 10.67, "AlphaFeed 值不被麦蕊覆盖")
        self.assertFalse(info["limit_estimated"])

    def test_index_skips_limit_sources(self):
        """指数无涨跌停, 也不该为此发起 AlphaFeed 或麦蕊请求。"""
        df = _daily_df([10] * 8, [100] * 8)
        mr = mock.Mock()
        meta = mock.Mock(return_value={"limit_up": 1.0, "limit_down": 0.9})
        with mock.patch.object(market, "_is_index_symbol", return_value=True), \
             mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "_fetch_instrument_meta", meta), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")):
            info = market.fetch_stock_info("000001.SH")
        self.assertIsNone(info["limit_up"])
        self.assertIsNone(info["limit_down"])
        self.assertFalse(info["limit_estimated"])
        self.assertTrue(info["is_index"])
        self.assertIsNone(info["atr14"], "指数不算仓位 ATR")
        self.assertIsNone(info["atr20"])
        basis = market._info_quote_bases.get("000001.SH") or {}
        self.assertNotIn("tr_sum_13", basis)
        meta.assert_not_called()
        mr.stock_instrument.assert_not_called()

    def test_cached_stock_info_rechecks_unknown_index_without_refetching(self):
        symbol = "399006.SZ"
        with mock.patch.object(market._stock_cache, "_cached", return_value=([], 0)), \
             mock.patch.object(market, "peek_instrument_meta", return_value=None) as meta, \
             mock.patch.object(market, "fetch_quote", return_value=self._quote()) as quote, \
             mock.patch.object(market, "fetch_kline_ex", return_value=(None, None, None)) as kline:
            unknown = market.fetch_stock_info(symbol, include_enrichment=False)
            meta.return_value = {"type": "index"}
            classified = market.fetch_stock_info(symbol, include_enrichment=False)
        self.assertIsNone(unknown["is_index"])
        self.assertIs(classified["is_index"], True)
        quote.assert_called_once()
        kline.assert_called_once()

    def test_enrichment_clears_stock_fields_when_metadata_identifies_index(self):
        symbol = "399006.SZ"
        df = _daily_df([3000 + i * 3 for i in range(25)], [100] * 25)
        quote = self._quote(prev_close=3069., last_price=3072., high=3074., low=3065.)
        with mock.patch.object(market._stock_cache, "_cached", return_value=([], 0)), \
             mock.patch.object(market, "peek_instrument_meta", return_value=None) as peek, \
             mock.patch.object(market, "fetch_quote", return_value=quote), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "指数", "mock")), \
             mock.patch.object(market, "_mr_stock_valuation", return_value={"pe": 20}), \
             mock.patch.object(market, "_mr_industry", return_value="行业"), \
             mock.patch.object(market, "_mr_instrument", return_value=None):
            def load_meta(_symbol):
                peek.return_value = {"type": "index"}
                return peek.return_value

            core = market.fetch_stock_info(symbol, include_enrichment=False)
            self.assertIsNone(core["is_index"])
            self.assertIn("atr14", market._live_info_for_quote(symbol, quote))
            with mock.patch.object(market, "_fetch_instrument_meta", side_effect=load_meta) as fetch_meta:
                first = market.fetch_stock_info(symbol)
                cached = market.fetch_stock_info(symbol, enrichment_only=True)
                fetch_meta.assert_called_once()
            for info in (first, cached):
                self.assertIs(info["is_index"], True)
                self.assertFalse(info["limit_estimated"])
                for key in ("limit_up", "limit_down", "industry", "pe", "atr14", "atr20"):
                    self.assertIsNone(info[key], key)
            live = market._live_info_for_quote(symbol, quote)
            self.assertNotIn("atr14", live)
            self.assertNotIn("atr20", live)
            self.assertIn("chg_3d", live)

    def test_daily_atr_matches_library_and_live_quote_widens_it(self):
        """仓位 ATR 用前复权日线 MA(TR); 盘中只换今日 TR, 与整段重算一致。"""
        from stock_indicators_cn import atr as cn_atr
        n = 30
        dates = pd.bdate_range(end="2026-06-30", periods=n)
        close = pd.Series([10 + i * 0.1 for i in range(n)], index=dates, dtype=float)
        high = close + 0.4
        low = close - 0.3
        df = pd.DataFrame({
            "open": close, "high": high, "low": low, "close": close,
            "volume": [100.0] * n, "amount": (close * 100).to_numpy(),
        })
        with mock.patch.object(market, "get_mr", return_value=self._fake_mr()), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(
                 last_price=float(close.iloc[-1]))), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")) as kline:
            info = market.fetch_stock_info("000001.SZ", include_enrichment=False)
        self.assertEqual(kline.call_args[0][2], 25)
        self.assertIs(kline.call_args.kwargs.get("quote_fresh"), False)
        self.assertAlmostEqual(info["atr14"], float(cn_atr(high, low, close, 14).iloc[-1]), places=6)
        self.assertAlmostEqual(info["atr20"], float(cn_atr(high, low, close, 20).iloc[-1]), places=6)
        self.assertFalse(info["is_index"])
        basis = market._info_quote_bases["000001.SZ"]
        self.assertEqual(basis["day"], TODAY.date())
        self.assertGreater(basis["tr_sum_13"], 0)
        self.assertGreater(basis["tr_sum_19"], 0)
        live_high = float(high.iloc[-1]) + 1.5
        live = market._live_info_for_quote("000001.SZ", {
            "last_price": float(close.iloc[-1]), "high": live_high,
            "low": float(low.iloc[-1]), "volume": 1000,
        })
        widened_h = high.copy()
        widened_h.iloc[-1] = live_high
        self.assertAlmostEqual(
            live["atr14"], float(cn_atr(widened_h, low, close, 14).iloc[-1]), places=6)
        self.assertAlmostEqual(
            live["atr20"], float(cn_atr(widened_h, low, close, 20).iloc[-1]), places=6)
        self.assertGreater(live["atr14"], info["atr14"])

    def test_live_atr_counts_a_flat_bar(self):
        """平盘 TR=0 仍计入当日 ATR, 不能因为没有波动就停更。"""
        val = market._live_atr({"high": 10.0, "low": 10.0}, 10.0, 13.0, 14)
        self.assertAlmostEqual(val, 13.0 / 14)

    def test_non_cn_skips_mairui(self):
        df = _daily_df([10] * 8, [100] * 8)
        mr = mock.Mock()
        meta = mock.Mock(return_value={"limit_up": 1.0, "limit_down": 0.9})
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "_fetch_instrument_meta", meta), \
             mock.patch.object(market, "fetch_quote", return_value=self._quote(prev_close=20.0)), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "alphafeed")):
            info = market.fetch_stock_info("AAPL")
        self.assertIsNone(info["industry"])
        self.assertIsNone(info["pe"])
        self.assertIsNone(info["pb"])
        self.assertIsNone(info["limit_up"], "港股/美股无涨跌停, 甚至不回退")
        self.assertEqual(info["trade_status_text"], "—")
        meta.assert_not_called()
        mr.hsdc_himk_roe.assert_not_called()
        mr.stock_instrument.assert_not_called()

    def test_cache_avoids_refetch(self):
        df = _daily_df([10] * 8, [100] * 8)
        mr = self._fake_mr(hsdc_himk_roe=lambda: [])
        fetch = mock.Mock(return_value=self._quote())
        with mock.patch.object(market, "get_mr", return_value=mr), \
             mock.patch.object(market, "fetch_quote", fetch), \
             mock.patch.object(market, "fetch_kline_ex", return_value=(df, "x", "mairui")):
            market.fetch_stock_info("000001.SZ")
            n1 = fetch.call_count
            market.fetch_stock_info("000001.SZ")
            self.assertEqual(fetch.call_count, n1, "60s 内应命中缓存")
            market.fetch_stock_info("000001.SZ", force=True)
            self.assertGreater(fetch.call_count, n1, "force=True 应重取")

    def test_trade_status_branches(self):
        now = market.market_hours.now
        with mock.patch.object(market.market_hours, "is_trading_day", return_value=False):
            self.assertEqual(market._trade_status(None), ("closed", "休市"))
        with mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 6, 30, 9, 0)), \
             mock.patch.object(market.market_hours, "session_elapsed_minutes", return_value=0.0):
            self.assertEqual(market._trade_status(self._quote()), ("pre", "未开盘"))
        with mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 6, 30, 11, 45)), \
             mock.patch.object(market.market_hours, "in_session", return_value=False):
            self.assertEqual(market._trade_status(self._quote()), ("break", "午间休市"))
        with mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 6, 30, 15, 30)), \
             mock.patch.object(market.market_hours, "in_session", return_value=False), \
             mock.patch.object(market.market_hours, "session_elapsed_minutes", return_value=240.0):
            self.assertEqual(market._trade_status(self._quote()), ("closed", "已收盘"))
        self.assertEqual(market._trade_status(self._quote(volume=0))[0], "halt")
        self.assertEqual(now(), TODAY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
