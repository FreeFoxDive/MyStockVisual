"""kline_source 数据源包装层测试: 默认路由 / env 切换 / 自动回退 / 新鲜度守卫 / 列映射。

契约 (README「K线数据源配置」):
- 默认链 = 券商/付费源优先 (分钟→alphafeed, 股票/指数→mairui, 基金→alphafeed)
- 图表默认前复权 (forward); get_daily_bar 等传 none
- KLINE_SOURCE_{MINUTE,STOCK,INDEX,FUND} 逗号分隔链, 主源失败自动回退
- 分钟线按交易时段检查新鲜度，跨天分钟图允许当前未收盘的柱
- akshare 兜底: 中文列名映射; 基金日K volume 与 AF/快照同为「手」
- market.fetch_kline_ex 返回 (df, name, source), 磁盘缓存记录 source
  (key 含 qfq/raw 与数据源链 chain_tag, 改 KLINE_SOURCE_* 即失效)

运行:
    venv/Scripts/python.exe -u visual/test/test_kline_source.py
"""

import contextlib
import json
import os
import sys
import time
import types
import unittest
from unittest import mock
from pathlib import Path

import pandas as pd

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import kline_source
import market

ENV_KEYS = ("KLINE_SOURCE_MINUTE", "KLINE_SOURCE_STOCK",
            "KLINE_SOURCE_INDEX", "KLINE_SOURCE_FUND")


@contextlib.contextmanager
def _no_kline_env(**overrides):
    """清掉 KLINE_SOURCE_* 后按 overrides 设置, 用例间互不串扰。"""
    env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    env.update({k: v for k, v in overrides.items() if v is not None})
    with mock.patch.dict(os.environ, env, clear=True):
        yield


def _norm_df(n=30, start="2026-08-01"):
    idx = pd.date_range(start, periods=n, freq="D")
    base = 10.0 + pd.Series(range(n), index=idx, dtype=float) * 0.01
    return pd.DataFrame({
        "open": base, "high": base + 0.2, "low": base - 0.2,
        "close": base + 0.1, "volume": 100000.0, "amount": 1_000_000.0,
    }, index=idx)


def _mr_rows(n=10):
    return [{"t": d, "o": 10.0, "h": 10.2, "l": 9.8, "c": 10.1,
             "v": 100, "a": 1000.0}
            for d in pd.date_range("2026-08-01", periods=n).strftime("%Y-%m-%d")]


def _cn_daily_df(n=25):
    idx = pd.date_range("2026-08-01", periods=n, freq="D")
    return pd.DataFrame({
        "日期": idx.strftime("%Y-%m-%d"),
        "开盘": 10.0, "最高": 10.2, "最低": 9.8, "收盘": 10.1,
        "成交量": 8414655.0, "成交额": 3.9e9,
    })


def _cn_minute_df(n=10):
    # 模拟可用的分钟数据, 避免固定日期超过新鲜度阈值后使路由测试失败。
    end = market.market_hours.now() - pd.Timedelta(minutes=15)
    idx = pd.date_range(end=end, periods=n, freq="5min")
    return pd.DataFrame({
        "时间": idx.strftime("%Y-%m-%d %H:%M:%S"),
        "开盘": 10.0, "收盘": 10.1, "最高": 10.2, "最低": 9.9,
        "成交量": 100.0, "成交额": 1e5,
    })


def _minute_df(n=30, end=None):
    if end is None:
        # 默认末根贴着当前时间, 避免测试随日期推移变"过旧"
        end = (market.market_hours.now() - pd.Timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M")
    idx = pd.date_range(end=end, periods=n, freq="5min")
    return pd.DataFrame({
        "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.1,
        "volume": 100.0, "amount": 1e5,
    }, index=idx)


class _FakeMr:
    def __init__(self, rows):
        self.rows = rows
        self.last_div = None

    def stock_history(self, symbol, period, div, lt=None):
        self.last_div = div
        return self.rows

    def index_history(self, symbol, period, lt=None):
        return self.rows


class _FakeDisk:
    def __init__(self):
        self.store = {}

    def get(self, symbol, period, count, ttl, adjust="forward", chain_tag=""):
        return self.store.get(
            (symbol, period, count, kline_source.adjust_tag(adjust), chain_tag))

    def set(self, symbol, period, count, data, adjust="forward", chain_tag=""):
        self.store[(symbol, period, count, kline_source.adjust_tag(adjust), chain_tag)] = data


class _FakeUrlopenResp:
    """urlopen 上下文管理器, 返回 fsjy 格式 JSON (带 zf/hs/ud 等冗余字段)。"""

    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self._rows).encode("utf-8")


def _fsjy_rows(n=8):
    return [{"d": f"2026-02-06 13:{5*i:02d}", "o": 1524.96, "h": 1526.0,
             "l": 1520.56, "c": 1520.56, "v": 1078, "e": 164359250.0,
             "zf": 0.36, "hs": 0.01, "zd": -0.28, "zde": -4.24,
             "ud": "2026-03-29 23:13:44"} for i in range(n)]


def _fake_akshare(stock_daily=None, fund_daily=None, index_daily=None,
                  stock_min=None, fund_min=None, index_min=None):
    mod = types.ModuleType("akshare")
    mod.stock_zh_a_hist_em = mock.Mock(return_value=stock_daily)
    mod.fund_etf_hist_em = mock.Mock(return_value=fund_daily)
    mod.index_zh_hist_em = mock.Mock(return_value=index_daily)
    mod.stock_zh_a_hist_min_em = mock.Mock(return_value=stock_min)
    mod.fund_etf_hist_min_em = mock.Mock(return_value=fund_min)
    mod.index_zh_hist_min_em = mock.Mock(return_value=index_min)
    return mod


class KlineSourceTestBase(unittest.TestCase):
    def setUp(self):
        kline_source._warned_names.clear()
        # 隔离外部环境: 全套跑时 app 会加载真实 .env, 泄漏 KLINE_SOURCE_*,
        # 使依赖「默认链」的用例串扰。此处临时清空, 用例内可再用 _no_kline_env 覆盖。
        env_guard = mock.patch.dict(os.environ)
        env_guard.start()
        self.addCleanup(env_guard.stop)
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        # 适配器内部走 market 属性访问, 统一屏蔽分类判定与名称查询
        for p in (
            mock.patch.object(market, "_lookup_name", return_value="测试名"),
            mock.patch.object(market, "_is_etf", return_value=False),
            mock.patch.object(market, "_is_index_symbol", return_value=False),
            mock.patch.object(market.source_alert, "notify", return_value=True),
        ):
            p.start()
            self.addCleanup(p.stop)


class TestDefaultRouting(KlineSourceTestBase):
    """默认链: 分钟→alphafeed, 股票/指数→mairui, 基金→alphafeed。"""

    def test_stock_defaults_to_mairui(self):
        with _no_kline_env(), mock.patch.object(
                market, "_fetch_mr_kline", return_value=_norm_df()) as mr:
            df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 100)
        self.assertEqual(src, "mairui")
        self.assertEqual(len(df), 30)
        mr.assert_called_once_with("600519.SH", "1d", 100, adjust="forward")

    def test_minute_defaults_to_alphafeed(self):
        self.enterContext(mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp("2026-12-02 10:00")))
        with _no_kline_env(), mock.patch.object(
                market, "_fetch_minute_kline", return_value=_minute_df()) as af:
            _df, src = kline_source.fetch_kline_df("minute", "600519.SH", "1m", 100)
        self.assertEqual(src, "alphafeed")
        af.assert_called_once_with("600519.SH", "1m", 100, adjust="forward")

    def test_fund_defaults_to_alphafeed(self):
        with _no_kline_env(), \
             mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af, \
             mock.patch.object(market, "_fetch_fund_kline") as mr_fund:
            _df, src = kline_source.fetch_kline_df("fund", "510300.SH", "1d", 100)
        self.assertEqual(src, "alphafeed")
        af.assert_called_once_with("510300.SH", "1d", 100, adjust="forward")
        mr_fund.assert_not_called()

    def test_stock_weekly_defaults_to_alphafeed(self):
        # AlphaFeed 原生支持周K: 股票周K不应下沉到抖动的 akshare
        with _no_kline_env(), \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af, \
             mock.patch.object(kline_source.AkshareSource, "fetch") as ak:
            df, src = kline_source.fetch_kline_df("stock", "688617.SH", "1w", 200)
        self.assertEqual(src, "alphafeed")
        self.assertEqual(len(df), 30)
        af.assert_called_once_with("688617.SH", "1w", 200, adjust="forward")
        ak.assert_not_called()

    def test_index_defaults_to_mairui(self):
        with _no_kline_env(), \
             mock.patch.object(market, "_is_index_symbol", return_value=True), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()) as mr, \
             mock.patch.object(market, "_fetch_af_kline") as af:
            _df, src = kline_source.fetch_kline_df("index", "000300.SH", "1w", 100)
        self.assertEqual(src, "mairui")
        mr.assert_called_once_with("000300.SH", "1w", 100, adjust="forward")
        af.assert_not_called()

    def test_index_weekly_falls_back_to_alphafeed(self):
        # 麦蕊失败时指数周K应走 AF (原生 1w), 不再只剩抖动的 akshare
        with _no_kline_env(), \
             mock.patch.object(market, "_is_index_symbol", return_value=True), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=None), \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af, \
             mock.patch.object(kline_source.AkshareSource, "fetch") as ak:
            df, src = kline_source.fetch_kline_df("index", "000001.SH", "1w", 200)
        self.assertEqual(src, "alphafeed")
        self.assertEqual(len(df), 30)
        af.assert_called_once_with("000001.SH", "1w", 200, adjust="forward")
        ak.assert_not_called()

    def test_index_hfq_uses_alphafeed(self):
        # 麦蕊指数无 hfq → supports 跳过; AF 用 backward 承接
        with _no_kline_env(), \
             mock.patch.object(market, "_is_index_symbol", return_value=True), \
             mock.patch.object(market, "_fetch_mr_kline") as mr, \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af:
            _df, src = kline_source.fetch_kline_df(
                "index", "000001.SH", "1w", 100, adjust="hfq")
        self.assertEqual(src, "alphafeed")
        mr.assert_not_called()
        af.assert_called_once_with("000001.SH", "1w", 100, adjust="hfq")

    def test_all_sources_fail_returns_none(self):
        with _no_kline_env(), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=None), \
             mock.patch.object(market, "_fetch_af_kline", return_value=None), \
             mock.patch.object(kline_source.AkshareSource, "fetch", return_value=None):
            df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 100)
        self.assertIsNone(df)
        self.assertIsNone(src)


class TestAdjustRouting(KlineSourceTestBase):
    def test_mairui_stock_uses_fr_for_forward(self):
        fake = _FakeMr(_mr_rows())
        with _no_kline_env(), mock.patch.object(market, "get_mr", return_value=fake):
            df = market._fetch_mr_kline("600519.SH", "1d", 100, adjust="forward")
        self.assertIsNotNone(df)
        self.assertEqual(fake.last_div, "fr")

    def test_mairui_stock_uses_n_for_none(self):
        fake = _FakeMr(_mr_rows())
        with _no_kline_env(), mock.patch.object(market, "get_mr", return_value=fake):
            df = market._fetch_mr_kline("600519.SH", "1d", 100, adjust="none")
        self.assertIsNotNone(df)
        self.assertEqual(fake.last_div, "n")

    def test_mairui_fund_skipped_on_forward(self):
        with _no_kline_env(KLINE_SOURCE_FUND="mairui,alphafeed"), \
             mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.object(market, "_fetch_fund_kline") as mr_fund, \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af:
            _df, src = kline_source.fetch_kline_df(
                "fund", "588200.SH", "1d", 100, adjust="forward")
        self.assertEqual(src, "alphafeed")
        mr_fund.assert_not_called()
        af.assert_called_once()

    def test_mairui_fund_allowed_on_none(self):
        with _no_kline_env(KLINE_SOURCE_FUND="mairui,alphafeed"), \
             mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.object(market, "_fetch_fund_kline", return_value=_norm_df()) as mr_fund:
            _df, src = kline_source.fetch_kline_df(
                "fund", "510300.SH", "1d", 100, adjust="none")
        self.assertEqual(src, "mairui")
        mr_fund.assert_called_once()

    def test_akshare_passes_qfq(self):
        fake = _fake_akshare(stock_daily=_cn_daily_df())
        with _no_kline_env(KLINE_SOURCE_STOCK="akshare"), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10, adjust="forward")
        self.assertEqual(fake.stock_zh_a_hist_em.call_args.kwargs["adjust"], "qfq")

    def test_akshare_passes_empty_for_none(self):
        fake = _fake_akshare(stock_daily=_cn_daily_df())
        with _no_kline_env(KLINE_SOURCE_STOCK="akshare"), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10, adjust="none")
        self.assertEqual(fake.stock_zh_a_hist_em.call_args.kwargs["adjust"], "")


class TestEnvSwitch(KlineSourceTestBase):
    def test_stock_switch_to_akshare(self):
        fake = _fake_akshare(stock_daily=_cn_daily_df())
        with _no_kline_env(KLINE_SOURCE_STOCK="akshare"), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
        self.assertEqual(src, "akshare")
        self.assertIsInstance(df.index, pd.DatetimeIndex)
        for col in ("open", "high", "low", "close", "volume", "amount"):
            self.assertIn(col, df.columns)
        fake.stock_zh_a_hist_em.assert_called_once()
        self.assertEqual(fake.stock_zh_a_hist_em.call_args.kwargs["period"], "daily")
        # tail(count) 生效
        self.assertEqual(len(df), 10)

    def test_minute_period_converted_to_em_format(self):
        self.enterContext(mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp("2026-12-02 10:00")))
        fake = _fake_akshare(stock_min=_cn_minute_df())
        with _no_kline_env(KLINE_SOURCE_MINUTE="akshare"), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            df, src = kline_source.fetch_kline_df("minute", "600519.SH", "5m", 5)
        self.assertEqual(src, "akshare")
        self.assertEqual(fake.stock_zh_a_hist_min_em.call_args.kwargs["period"], "5")
        self.assertEqual(fake.stock_zh_a_hist_min_em.call_args.kwargs["adjust"], "qfq")
        self.assertEqual(len(df), 5)

    def test_describe_chains_reflect_env(self):
        with _no_kline_env(KLINE_SOURCE_STOCK="akshare,mairui"):
            chains = kline_source.describe_chains()
        self.assertEqual(chains["stock"], "akshare,mairui")
        self.assertEqual(chains["minute"], "alphafeed,akshare")
        self.assertEqual(chains["fund"], "alphafeed,akshare")


class TestChainTag(unittest.TestCase):
    """chain_tag: 磁盘缓存 key 的数据源链标识, 改链即变。"""

    def test_chain_tag_reflects_env_and_is_stable(self):
        with _no_kline_env():
            default_tag = kline_source.chain_tag("stock")
            self.assertEqual(default_tag, kline_source.chain_tag("stock"))
        with _no_kline_env(KLINE_SOURCE_STOCK="alphafeed,akshare"):
            new_tag = kline_source.chain_tag("stock")
        self.assertNotEqual(default_tag, new_tag)
        self.assertEqual(len(new_tag), 8)

    def test_disk_cache_key_includes_chain_tag(self):
        disk = market.DiskCache()
        a = disk._key("601058.SH", "1d", 1006, "forward", "t1")
        b = disk._key("601058.SH", "1d", 1006, "forward", "t2")
        raw = disk._key("601058.SH", "1d", 1006, "none", "t1")
        self.assertNotEqual(a, b)
        self.assertIn("t1", a.name)
        self.assertIn("raw", raw.name)
        self.assertNotEqual(a, raw)

    def test_disk_cache_isolates_across_chain_tag(self):
        disk = market.DiskCache()
        disk.set("ZZTEST.SH", "1d", 7, {"source": "a"}, adjust="forward",
                 chain_tag="t1")
        try:
            self.assertIsNotNone(
                disk.get("ZZTEST.SH", "1d", 7, 60, adjust="forward",
                         chain_tag="t1"))
            self.assertIsNone(
                disk.get("ZZTEST.SH", "1d", 7, 60, adjust="forward",
                         chain_tag="t2"))
        finally:
            disk._key("ZZTEST.SH", "1d", 7, "forward", "t1").unlink(
                missing_ok=True)


class TestFailover(KlineSourceTestBase):
    def test_mairui_failure_falls_to_alphafeed(self):
        with _no_kline_env(), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=None), \
             mock.patch.object(market, "_fetch_af_kline",
                               return_value=_norm_df()) as af, \
             mock.patch.object(kline_source.AkshareSource, "fetch", return_value=None) as ak:
            df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 100)
        self.assertEqual(src, "alphafeed")
        self.assertIsNotNone(df)
        af.assert_called_once()
        ak.assert_not_called()  # 首个成功源即止, 不再下沉

    def test_falls_through_to_akshare(self):
        fake = _fake_akshare(stock_daily=_cn_daily_df())
        with _no_kline_env(), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=None), \
             mock.patch.object(market, "_fetch_af_kline", return_value=None), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            _df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
        self.assertEqual(src, "akshare")

    def test_exception_in_source_counts_as_failure(self):
        fake = _fake_akshare(stock_daily=_cn_daily_df())
        with _no_kline_env(), \
             mock.patch.object(market, "_fetch_mr_kline",
                               side_effect=RuntimeError("boom")), \
             mock.patch.object(market, "_fetch_af_kline", return_value=None), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            _df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
        self.assertEqual(src, "akshare")

    def test_unsupported_source_skipped_without_request(self):
        # 麦蕊基金仅未复权; 图表默认 forward 时即使链上有 mairui 也不发起请求
        with _no_kline_env(KLINE_SOURCE_FUND="mairui,alphafeed"), \
             mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.object(market, "_fetch_fund_kline") as mr, \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af:
            _df, src = kline_source.fetch_kline_df("fund", "510300.SH", "1d", 100)
        self.assertEqual(src, "alphafeed")
        mr.assert_not_called()
        af.assert_called_once()

    def test_mairui_not_used_for_1m(self):
        # 麦蕊 fsjy 不支持 1m (实测 HTTP 422), 1m 应直接落到 alphafeed
        self.enterContext(mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp("2026-12-02 10:00")))
        with _no_kline_env(KLINE_SOURCE_MINUTE="mairui,alphafeed"), \
             mock.patch.object(market, "_fetch_mr_minute_kline") as mr, \
             mock.patch.object(market, "_fetch_minute_kline", return_value=_minute_df()):
            _df, src = kline_source.fetch_kline_df("minute", "600519.SH", "1m", 100)
        self.assertEqual(src, "alphafeed")
        mr.assert_not_called()

    def test_unknown_source_name_warns_and_skips(self):
        with _no_kline_env(KLINE_SOURCE_STOCK="bogus,mairui"), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()):
            with self.assertLogs("kline_source", level="WARNING") as logs:
                _df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 100)
        self.assertEqual(src, "mairui")
        self.assertTrue(any("bogus" in line for line in logs.output))


class TestSourceFailure(KlineSourceTestBase):

    def test_hanging_source_times_out_and_falls_through(self):
        """akshare 无内建超时: 挂起时应按超时判失败并下沉, 而非一直等。"""
        def _hang(*_a, **_k):
            time.sleep(0.6)
            return _cn_daily_df()

        with _no_kline_env(KLINE_SOURCE_STOCK="akshare,mairui"), \
             mock.patch.object(kline_source, "SOURCE_TIMEOUT_SEC", 0.1), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()) as mr, \
             mock.patch.object(kline_source.AkshareSource, "fetch", side_effect=_hang):
            t0 = time.monotonic()
            df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
            elapsed = time.monotonic() - t0
        self.assertEqual(src, "mairui")
        self.assertIsNotNone(df)
        self.assertLess(elapsed, 0.5, "超时未生效: 请求被挂起源拖住")
        mr.assert_called_once()

    def test_missing_symbol_does_not_disable_source_for_later_requests(self):
        primary = _norm_df()
        with _no_kline_env(KLINE_SOURCE_STOCK="alphafeed,mairui"), \
             mock.patch.object(market, "_fetch_af_kline",
                               side_effect=[None, None, None, primary, primary]) as af, \
             mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()) as mr:
            for _ in range(3):
                _df, src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
                self.assertEqual(src, "mairui")
            for symbol in ("300413.SZ", "600519.SH"):
                df, src = kline_source.fetch_kline_df("stock", symbol, "1d", 10)
                self.assertEqual(src, "alphafeed")
                pd.testing.assert_frame_equal(df, primary)
            self.assertEqual([c.args[0] for c in af.call_args_list],
                             ["600519.SH"] * 3 + ["300413.SZ", "600519.SH"])
            self.assertEqual(mr.call_count, 3)

    def test_source_skip_is_not_counted_as_failure(self):
        """能力缺口单独计数，并正常回退下一源。"""
        def _skip(*_a, **_k):
            raise kline_source.SourceSkip("本市场无此功能")

        with _no_kline_env(KLINE_SOURCE_STOCK="alphafeed,mairui"), \
             mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()), \
             mock.patch.object(kline_source.AlphaFeedSource, "fetch", side_effect=_skip), \
             mock.patch.object(kline_source.perf, "bump") as bump:
            _df, src = kline_source.fetch_kline_df("stock", "AAPL.US", "1d", 10)
        self.assertEqual(src, "mairui")
        bump.assert_any_call("src_skip_alphafeed")
        self.assertNotIn(mock.call("src_fail_alphafeed"), bump.call_args_list)


class TestSingleFlight(KlineSourceTestBase):
    """同参数并发取数合并为一次上游请求。

    回归点: 首屏 kline / tail / 延迟加载同时要同一份 K 线, 各自去抢会占满
    SOURCE_MAX_INFLIGHT; 单源链上被挤掉的那个直接 SourceBusy → 404 (线上月K 404 的根因)。
    """

    def test_concurrent_same_key_fetches_upstream_once(self):
        import threading

        calls = []

        def _slow(*_a, **_k):
            calls.append(1)
            time.sleep(0.2)
            return _norm_df()

        results = {}

        def _run(i):
            results[i] = kline_source.fetch_kline_df("stock", "600519.SH", "1M", 300)

        with _no_kline_env(KLINE_SOURCE_STOCK="alphafeed"), \
             mock.patch.object(kline_source, "SOURCE_MAX_INFLIGHT", 1), \
             mock.patch.object(market, "_fetch_af_kline", side_effect=_slow):
            threads = [threading.Thread(target=_run, args=(i,)) for i in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
        self.assertEqual(len(calls), 1, "同参数并发请求只该打一次上游")
        self.assertEqual(len(results), 3)
        dfs = [df for df, _src in results.values()]
        for df, src in results.values():
            self.assertEqual(src, "alphafeed")
            self.assertIsNotNone(df, "被合并的请求不该 404")
            self.assertEqual(len(df), 30)
        self.assertEqual(len({id(df) for df in dfs}), 3,
                         "跟随者要拿副本: 调用方会原地改 df (拼当日 bar / 算指标)")
        self.assertEqual(kline_source._flights, {}, "取数结束后不该残留在途记录")

    def test_different_keys_are_not_coalesced(self):
        with _no_kline_env(KLINE_SOURCE_STOCK="alphafeed"), \
             mock.patch.object(market, "_fetch_af_kline", return_value=_norm_df()) as af:
            kline_source.fetch_kline_df("stock", "600519.SH", "1M", 300)
            kline_source.fetch_kline_df("stock", "600519.SH", "1M", 12)
        self.assertEqual(af.call_count, 2, "count 不同是不同的数据, 不能合并")


class TestMinuteStalenessGuard(KlineSourceTestBase):
    def test_future_stamp_allowed_only_at_current_cn_minute_bar_end(self):
        cases = (
            ("2026-12-02 09:35", "2026-12-02 10:00", "30m", False, True),
            ("2026-12-02 09:35", "2026-12-02 10:00", "60m", False, False),
            ("2026-12-02 09:35", "2026-12-02 10:01", "30m", False, False),
            ("2026-12-02 09:35", "2026-12-02 10:30", "30m", False, False),
            ("2026-12-02 09:35", "2026-12-02 10:00", "30m", True, True),
            ("2026-12-02 09:35", "2026-12-02 10:30", "30m", True, False),
            ("2026-12-02 09:25", "2026-12-02 10:00", "30m", False, False),
            ("2026-12-02 11:30", "2026-12-02 12:00", "30m", False, False),
            ("2026-12-02 12:55", "2026-12-02 13:30", "30m", False, False),
            ("2026-12-02 13:15", "2026-12-02 14:00", "60m", False, True),
            ("2026-12-05 09:35", "2026-12-05 10:00", "30m", False, False),
        )
        for now, stamp, period, intraday, expected in cases:
            with self.subTest(now=now, stamp=stamp, period=period, intraday=intraday), \
                 mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp(now)):
                self.assertEqual(kline_source._minute_fresh(
                    _minute_df(end=stamp), symbol="512980.SH", period=period, intraday=intraday),
                    expected)

    def test_last_close_valid_across_holiday_but_not_after_next_open(self):
        from datetime import datetime
        df = _minute_df(end="2026-09-30 15:00")
        with mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 10, 2, 11)):
            self.assertTrue(kline_source._minute_fresh(df, symbol="600519.SH", intraday=True))
        with mock.patch.object(market.market_hours, "now", return_value=datetime(2026, 10, 12, 11)):
            self.assertFalse(kline_source._minute_fresh(df, symbol="600519.SH", intraday=True))

    def test_cn_minute_chart_session_dates_and_opening_grace(self):
        cases = (
            ("2026-12-02 09:25", "2026-12-01 15:00", False, True),
            ("2026-12-02 09:25", "2026-12-02 09:24", False, False),
            ("2026-12-02 09:30:05", "2026-12-01 15:00", True, True),
            ("2026-12-02 09:30:05", "2026-12-02 09:31", True, True),
            ("2026-12-02 09:31", "2026-12-01 15:00", True, False),
            ("2026-12-02 11:31", "2026-12-02 11:30", True, True),
            ("2026-12-02 12:00", "2026-12-02 11:45", False, False),
            ("2026-12-02 10:00", "2026-12-02 09:12", False, False),
            ("2026-12-02 14:00", "2026-12-02 12:36", False, False),
            ("2026-12-02 15:30", "2026-12-02 15:10", False, False),
            ("2026-12-05 12:00", "2026-12-04 12:30", False, False),
            ("2026-12-02 13:01", "2026-12-02 13:01", True, True),
            ("2026-12-02 15:01", "2026-12-02 15:00", True, True),
            ("2026-12-05 12:00", "2026-12-04 15:00", True, True),
            ("2026-12-05 12:00", "2026-12-05 10:00", False, False),
            ("2026-10-02 12:00", "2026-09-30 15:00", True, True),
            ("2026-10-02 12:00", "2026-10-01 15:00", False, False),
        )
        for now, stamp, intraday, expected in cases:
            with self.subTest(now=now, stamp=stamp, intraday=intraday), \
                 mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp(now)):
                self.assertEqual(kline_source._minute_fresh(
                    _minute_df(end=stamp), symbol="600900.SH", intraday=intraday), expected)

    def test_normalize_rejects_missing_prices_and_deduplicates_before_count(self):
        df = _minute_df(end="2026-09-30 15:00")
        self.assertIsNone(market._normalize(df[["close"]], prefer_time=True))
        repeated = pd.concat([df.iloc[-1:]] * 5)
        self.assertIsNone(market._normalize(repeated, prefer_time=True))
        updated = df.iloc[-1:].copy()
        updated["volume"] = 123.0
        result = market._normalize(pd.concat([df.iloc[::-1], updated]), prefer_time=True)
        self.assertTrue(result.index.is_monotonic_increasing)
        self.assertTrue(result.index.is_unique)
        self.assertEqual(result["volume"].iloc[-1], 123.0)

    def test_lunch_clips_each_source_before_checking_freshness(self):
        # 主源裁掉提前柱后空白或过旧，备用源带 UTC 索引和非交易时段柱。
        def bars(*times):
            index = pd.DatetimeIndex(times, tz="Asia/Shanghai").tz_convert("UTC")
            return _norm_df(len(index)).set_axis(index)

        fallback = bars("2026-12-14 11:00", "2026-12-14 11:30", "2026-12-14 12:00")
        with (
            mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp("2026-12-14 11:30")),
            mock.patch.object(market, "_fetch_minute_kline") as primary,
            mock.patch.object(kline_source.AkshareSource, "fetch", return_value=fallback),
        ):
            for history in ((), ("2026-12-10 15:00",)):
                with self.subTest(history=history):
                    primary.return_value = bars(*history, "2026-12-14 13:30")
                    df, source = kline_source.fetch_kline_df("minute", "601288.SH", "30m", 560)
                    self.assertEqual(source, "akshare")
                    pd.testing.assert_frame_equal(df, fallback.iloc[:2])

    def test_out_of_session_minute_bar_uses_fallback_source(self):
        with (
            _no_kline_env(),
            mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp("2026-12-02 14:00")),
            mock.patch.object(market, "_fetch_minute_kline", return_value=_minute_df(end="2026-12-02 12:36")),
            mock.patch.object(kline_source.AkshareSource, "fetch", return_value=_minute_df(end="2026-12-02 14:00")),
        ):
            df, source = kline_source.fetch_kline_df("minute", "600900.SH", "5m", 100)
        self.assertEqual(source, "akshare")
        self.assertEqual(df.index[-1], pd.Timestamp("2026-12-02 14:00"))

    def test_normalize_repairs_ohlc_float_noise_but_rejects_real_inversions(self):
        times = pd.date_range("2026-12-02 09:32", periods=5, freq="min")
        df = pd.DataFrame([
            (42.34, 42.46, 42.34000000000001, 42.389999999999986, 5517, 23350000),
            (42.510000000000005, 42.509999999999984, 42.46000000000003, 42.49999999999998, 1008, 4280000),
            (42.51, 42.50, 42.46, 42.49, 200, 850000),
            (42.34, 42.46, 42.35, 42.39, 300, 1270000),
            (42.34, float("inf"), 42.34, 42.39, 400, 1690000),
        ], index=times, columns=["open", "high", "low", "close", "volume", "amount"])

        result = market._normalize(df, prefer_time=True, min_bars=1)

        self.assertIsNotNone(result)
        self.assertEqual(list(result.index), list(times[:2]))
        self.assertEqual(result.loc[times[0], "low"], df.loc[times[0], "open"])
        self.assertEqual(result.loc[times[1], "high"], df.loc[times[1], "open"])
        unchanged = ["open", "close", "volume", "amount"]
        pd.testing.assert_frame_equal(result[unchanged], df.loc[times[:2], unchanged])

    def test_stale_minute_data_rejected(self):
        stale_end = (market.market_hours.now() - pd.Timedelta(days=40)).strftime("%Y-%m-%d %H:%M")
        # 必须 mock 兜底源: 否则过旧的 alphafeed 被拒后链路会真实访问 akshare,
        # CI 有网时取到新鲜数据 → 断言失败 (用例本意是验证新鲜度守卫)。
        with _no_kline_env(), \
             mock.patch.object(market, "_fetch_minute_kline",
                               return_value=_minute_df(end=stale_end)), \
             mock.patch.object(kline_source.AkshareSource, "fetch", return_value=None):
            with self.assertLogs("kline_source", level="WARNING") as logs:
                df, src = kline_source.fetch_kline_df("minute", "600519.SH", "5m", 100)
        self.assertIsNone(df)
        self.assertIsNone(src)
        self.assertTrue(any("过旧" in line for line in logs.output))

    def test_fresh_minute_data_accepted(self):
        fresh_end = "2026-12-01 15:00"
        with _no_kline_env(), \
             mock.patch.object(market.market_hours, "now", return_value=pd.Timestamp("2026-12-02 10:00")), \
             mock.patch.object(market, "_fetch_minute_kline",
                               return_value=_minute_df(end=fresh_end)) as af, \
             mock.patch.object(kline_source.AkshareSource, "fetch", return_value=None) as ak:
            df, src = kline_source.fetch_kline_df("minute", "600519.SH", "5m", 100)
        self.assertEqual(src, "alphafeed")
        self.assertIsNotNone(df)
        ak.assert_not_called()


class TestAkshareAdapter(KlineSourceTestBase):
    def test_akshare_history_signatures(self):
        import akshare as ak

        source = kline_source.AkshareSource()
        rows = [{"symbol": "MSFT", "em_secid": "105.MSFT"}]
        self.enterContext(mock.patch.object(market._us_cache, "_cached", return_value=(rows, 0)))
        market._is_index_symbol.side_effect = lambda symbol: symbol == "000001.SH"
        for symbol, period, method in (
            ("600519.SH", "1d", "stock_zh_a_hist_em"),
            ("00700.HK", "1d", "stock_hk_hist_em"),
            ("MSFT", "1d", "stock_us_hist_em"),
            ("000001.SH", "1d", "index_zh_hist_em"),
            ("000001.SH", "5m", "index_zh_hist_min_em"),
        ):
            frame = _cn_daily_df() if period == "1d" else _cn_minute_df()
            with self.subTest(method=method), \
                 mock.patch.object(ak, method, autospec=True, return_value=frame) as fetch:
                self.assertEqual(len(source.fetch(symbol, period, 5)), 5)
                fetch.assert_called_once()
                if symbol == "MSFT":
                    self.assertEqual(fetch.call_args.kwargs["symbol"], "105.MSFT")

    def test_us_secid_reaches_real_akshare_http_parameters(self):
        from akshare.utils import http

        source = kline_source.AkshareSource()
        rows = [{"symbol": "IBM", "em_secid": "106.IBM"}, {"symbol": "MSFT", "em_secid": "105.MSFT"}]
        with mock.patch.object(market._us_cache, "_cached", return_value=(rows, 0)), \
             mock.patch("requests.get") as lookup, mock.patch.object(http, "get") as get:
            get.return_value.json.return_value = {"data": {"klines": [], "trends": []}}
            for ticker, prefix in (("IBM.US", "106.IBM"), ("MSFT", "105.MSFT")):
                for period in ("1d", "1m"):
                    get.reset_mock()
                    source.fetch(ticker, period, 10)
                    get.assert_called_once()
                    self.assertEqual(get.call_args.kwargs["params"]["secid"], prefix)
                    self.assertIn("/trends2/" if period == "1m" else "/kline/", get.call_args.args[0])
            lookup.assert_not_called()

    def test_us_unsupported_intervals_and_unresolved_market_skip_akshare(self):
        import akshare as ak

        source = kline_source.AkshareSource()
        with mock.patch.object(market, "_resolve_us_secid", return_value=None) as resolve, \
             mock.patch.object(ak, "stock_us_hist_em") as daily, \
             mock.patch.object(ak, "stock_us_hist_min_em") as minute:
            for period in ("5m", "15m", "30m", "60m"):
                self.assertIsNone(source.fetch("MSFT", period, 10))
            resolve.assert_not_called()
            for period in ("1m", "1d"):
                self.assertIsNone(source.fetch("MSFT", period, 10))
            resolve.return_value = "106.BRK.B"
            self.assertIsNone(source.fetch("BRK.B", "1m", 10))
            minute.assert_not_called()
            daily.assert_not_called()

    def test_fund_daily_volume_stays_shou(self):
        # 基金默认 AF/东财同为「手」, 不再 ×100
        fake = _fake_akshare(fund_daily=_cn_daily_df())
        with _no_kline_env(KLINE_SOURCE_FUND="akshare"), \
             mock.patch.object(market, "_is_etf", return_value=True), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            df, _src = kline_source.fetch_kline_df("fund", "510300.SH", "1d", 10)
        self.assertAlmostEqual(df["volume"].iloc[-1], 8414655.0)
        fake.fund_etf_hist_em.assert_called_once()
        self.assertEqual(fake.fund_etf_hist_em.call_args.kwargs["adjust"], "qfq")

    def test_stock_daily_volume_unchanged(self):
        fake = _fake_akshare(stock_daily=_cn_daily_df())
        with _no_kline_env(KLINE_SOURCE_STOCK="akshare"), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            df, _src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
        self.assertAlmostEqual(df["volume"].iloc[-1], 8414655.0)

    def test_akshare_failure_returns_none(self):
        fake = _fake_akshare()
        fake.stock_zh_a_hist_em.side_effect = RuntimeError("限流")
        with _no_kline_env(KLINE_SOURCE_STOCK="akshare"), \
             mock.patch.dict(sys.modules, {"akshare": fake}):
            df, _src = kline_source.fetch_kline_df("stock", "600519.SH", "1d", 10)
        self.assertIsNone(df)


class TestMairuiMinuteFetch(KlineSourceTestBase):
    """_fetch_mr_minute_kline: BJ/1m 直接拒绝; fsjy 字段映射 + tail。"""

    def test_bj_and_1m_rejected_without_http(self):
        self.assertIsNone(market._fetch_mr_minute_kline("833533.BJ", "5m", 100))
        self.assertIsNone(market._fetch_mr_minute_kline("600519.SH", "1m", 100))

    def test_fsjy_rows_mapped_and_tailed(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            return _FakeUrlopenResp(_fsjy_rows())

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            df = market._fetch_mr_minute_kline("600519.SH", "5m", 3)
        self.assertIn("/hszbl/fsjy/600519.SH/5m/", captured["url"])
        self.assertEqual(len(df), 3)  # tail(count)
        self.assertEqual(df.index.name, "trade_time")
        for col in ("open", "high", "low", "close", "volume", "amount"):
            self.assertIn(col, df.columns)
        for extra in ("zf", "hs", "zd", "zde", "ud"):
            self.assertNotIn(extra, df.columns)
        self.assertAlmostEqual(df["amount"].iloc[-1], 164359250.0)

    def test_error_response_returns_none(self):
        with mock.patch("urllib.request.urlopen",
                        return_value=_FakeUrlopenResp({"error": "数据不存在"})):
            df = market._fetch_mr_minute_kline("600519.SH", "5m", 100)
        self.assertIsNone(df)


class TestFetchKlineEx(KlineSourceTestBase):
    """market.fetch_kline_ex: 三元组返回 + 磁盘缓存记录/复用 source。"""

    def setUp(self):
        super().setUp()
        self.disk = _FakeDisk()
        disk_p = mock.patch.object(market, "_disk_cache", self.disk)
        disk_p.start()
        self.addCleanup(disk_p.stop)
        # chain_tag 固定为 "t1", 便于断言磁盘缓存 key
        ct_p = mock.patch.object(kline_source, "chain_tag", return_value="t1")
        ct_p.start()
        self.addCleanup(ct_p.stop)
        # 本机若已有图表日K仓，不能让它抢走这些「应走磁盘/源链」的用例。
        chart_p = mock.patch("daily_chart_store.daily_frame", return_value=None)
        chart_p.start()
        self.addCleanup(chart_p.stop)

    def test_returns_source_and_records_cache(self):
        with mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()):
            df, name, src = market.fetch_kline_ex("600519.SH", "1w", 100)
        self.assertEqual(src, "mairui")
        self.assertEqual(name, "测试名")
        cached = self.disk.store[("600519.SH", "1w", 100, "qfq", "t1")]
        self.assertEqual(cached["source"], "mairui")
        self.assertEqual(cached["name"], "测试名")

    def test_cache_hit_returns_cached_source(self):
        self.disk.store[("600519.SH", "1w", 100, "qfq", "t1")] = {
            "name": "测试名", "source": "akshare",
            "data": json.loads(_norm_df(10).reset_index()
                               .rename(columns={"index": "trade_date"})
                               .to_json(orient="records", date_format="iso")),
        }
        with mock.patch.object(market, "_fetch_mr_kline") as mr:
            df, name, src = market.fetch_kline_ex("600519.SH", "1w", 100)
        self.assertEqual(src, "akshare")
        self.assertEqual(len(df), 10)
        mr.assert_not_called()  # 缓存命中不发起请求

    def test_open_30m_bar_survives_source_and_disk_cache(self):
        symbol, period = "512980.SH", "30m"
        count = market.MINUTE_COUNTS[period]
        now = pd.Timestamp("2026-12-02 09:35")
        last = pd.Timestamp("2026-12-02 10:00")
        index = pd.date_range("2026-12-01 13:30", periods=4, freq="30min")
        bars = _norm_df(5).set_axis(index.insert(len(index), last))
        with _no_kline_env(KLINE_SOURCE_MINUTE="alphafeed"), \
             mock.patch.object(market.market_hours, "now", return_value=now), \
             mock.patch.object(market, "_fetch_minute_kline", return_value=bars) as fetch:
            for _ in range(2):
                frame, _, source = market.fetch_kline_ex(symbol, period, count)
                self.assertEqual(source, "alphafeed")
                self.assertEqual(frame.index[-1], last)
        fetch.assert_called_once_with(symbol, period, count, adjust="forward")

    def test_overseas_chart_and_history_use_single_symbol_endpoint(self):
        now = pd.Timestamp("2026-12-02 10:00")
        sdk = mock.Mock()
        sdk.klines.get.return_value = _norm_df(5, start="2026-11-28")
        with mock.patch.object(market, "get_af", return_value=sdk), \
             mock.patch.object(market.market_hours, "now", return_value=now), \
             mock.patch.object(market.af_limits, "try_hkus_kline_token") as overseas, \
             mock.patch.object(market.af_limits, "shared_endpoint_budget") as budget, \
             mock.patch.object(market, "_take_af_daily_kline_token") as daily_batch, \
             mock.patch.object(market, "_maybe_append_today_bar") as append_today:
            frame, _, source = market.fetch_kline_ex("00700.HK", "1d", 5)
            self.assertEqual(source, "alphafeed")
            self.assertEqual(frame.index[-1].date(), now.date())
            sdk.klines.get.assert_called_once_with("00700.HK", period="1d", count=5,
                                                    adjust="forward", to_dataframe=True)
            cached, _, _ = market.fetch_kline_ex("00700.HK", "1d", 5)
            self.assertEqual(cached.index[-1].date(), now.date())
            self.assertEqual(sdk.klines.get.call_count, 1)

            history = market.fetch_af_history("AAPL", "1w", 200, "hfq", 1234)
            self.assertEqual(len(history), 5)
            sdk.klines.get.assert_called_with("AAPL.US", period="1w", count=200,
                                              adjust="backward", end_time=1234, to_dataframe=True)
        self.assertEqual(overseas.call_count, 2)
        self.assertEqual(budget.call_args_list, [mock.call("kline_daily_symbol")] * 2)
        sdk.klines.batch.assert_not_called()
        daily_batch.assert_not_called()
        append_today.assert_not_called()

    def test_raw_and_qfq_cache_separated(self):
        with mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()) as mr:
            market.fetch_kline_ex("600519.SH", "1w", 100, adjust="forward")
            market.fetch_kline_ex("600519.SH", "1w", 100, adjust="none")
        self.assertIn(("600519.SH", "1w", 100, "qfq", "t1"), self.disk.store)
        self.assertIn(("600519.SH", "1w", 100, "raw", "t1"), self.disk.store)
        self.assertEqual(mr.call_count, 2)

    def test_chain_tag_change_invalidates_cache(self):
        """切数据源链 (chain_tag 变) 后旧缓存不再命中, 重新发起 fetch。"""
        with mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()) as mr:
            market.fetch_kline_ex("600519.SH", "1w", 100)  # 写入 t1
            with mock.patch.object(kline_source, "chain_tag", return_value="t2"):
                df, name, src = market.fetch_kline_ex("600519.SH", "1w", 100)
        self.assertIsNotNone(df)
        self.assertEqual(mr.call_count, 2)  # t2 未命中 t1 缓存
        self.assertIn(("600519.SH", "1w", 100, "qfq", "t1"), self.disk.store)
        self.assertIn(("600519.SH", "1w", 100, "qfq", "t2"), self.disk.store)

    def test_fetch_kline_wrapper_drops_source(self):
        with mock.patch.object(market, "_fetch_mr_kline", return_value=_norm_df()):
            result = market.fetch_kline("600519.SH", "1w", 100)
        self.assertEqual(len(result), 2)
        self.assertIsNotNone(result[0])

    def test_mairui_kline_error_rows_return_none(self):
        # dict = 麦蕊错误响应 (如 {"error": "数据不存在"}) -> None -> 回退
        with mock.patch.object(market, "get_mr", return_value=_FakeMr([{"error": "数据不存在"}])):
            df = market._fetch_mr_kline("600519.SH", "1d", 100)
        self.assertIsNone(df)

    def test_mairui_rows_normalized(self):
        with mock.patch.object(market, "get_mr", return_value=_FakeMr(_mr_rows())):
            df = market._fetch_mr_kline("600519.SH", "1d", 100)
        self.assertEqual(len(df), 10)
        self.assertAlmostEqual(df["volume"].iloc[-1], 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
