# -*- coding: utf-8 -*-
"""GET /api/intraday 路由测试: 鉴权 + 成交量面板提示框所需字段 (amount / VOL MA)。

契约核心: 分时成交量面板的提示框与日K 同口径 —— 成交量 + VOL MA5/10/20 + 成交额。
这些均线本就在 compute_all_indicators 里算好, 必须随 bar 一起吐给前端; 只留在
DataFrame 上不吐, 前端那一行就只能显示空白/「—」。任何把字段又收回去的改动都要
被这条测试拦住。

运行:
    venv/Scripts/python.exe -u visual/test/test_intraday_api.py
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
from stock_indicators_cn import atr, sma

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import market  # noqa: E402
import security  # noqa: E402
import trades  # noqa: E402

SYM = "002472.SZ"
DAY = "2026-09-18"
PREV_DAY = "2026-09-17"


def _reset_rate_limit():
    security._rate_limit_tokens = float(security.RATE_LIMIT_PER_MIN)
    security._rate_limit_last_refill = time.time()


def _mock_intraday_catalog(test):
    # 分钟行情和标的目录独立。为测试显式提供股票分类，避免依赖本机缓存。
    test.enterContext(mock.patch.object(market._index_cache, "get_snapshot", return_value=([], 0)))
    test.enterContext(mock.patch.object(market, "_index_symbols", None))
    test.enterContext(mock.patch.object(
        market._stock_cache, "_cached", return_value=([{"symbol": SYM, "type": "stock"}], 0)
    ))
    return test.enterContext(mock.patch.object(market, "peek_instrument_meta", return_value=None))


def _csrf(client):
    client.get("/login.html")
    headers = {}
    c = client.get_cookie("csrf_token")
    if c is not None:
        headers["X-CSRF-Token"] = c.value if hasattr(c, "value") else str(c)
    return headers


def _minute_df(n=40):
    """同一交易日的分钟线 (分时接口按 normalize().max() 截当日, 跨日会切掉前半段)。"""
    idx = pd.date_range(f"{DAY} 09:30", periods=n, freq="min")
    base = [34.0 + i * 0.01 for i in range(n)]
    return pd.DataFrame(
        {
            "open": base,
            "high": [c + 0.05 for c in base],
            "low": [c - 0.05 for c in base],
            "close": base,
            "volume": [1000.0 + i * 10 for i in range(n)],
            "amount": [1_000_000.0 + i * 1_000 for i in range(n)],
        },
        index=idx,
    )


def _avg_minute_df(closes, volumes, shares=False, day=DAY):
    """成交额与成交量**自洽**的分钟 df: amount = close × 股数。

    shares=False → volume 是「手」, 股数 = volume×100 (AlphaFeed/麦蕊 fsjy/东财 口径);
    shares=True  → volume 已经是股。两种口径的均价必须一模一样 —— 这正是要钉住的点:
    单位系数猜错会让均价整体差 100 倍, 而「差 100 倍」在图上就是把价格轴拉飞。
    """
    mult = 1.0 if shares else 100.0
    idx = pd.date_range(f"{day} 09:30", periods=len(closes), freq="min")
    close = [float(c) for c in closes]
    vol = [float(v) for v in volumes]
    return pd.DataFrame(
        {
            "open": close,
            "high": [c + 0.03 for c in close],
            "low": [c - 0.03 for c in close],
            "close": close,
            "volume": vol,
            "amount": [c * v * mult for c, v in zip(close, vol)],
        },
        index=idx,
    )


_AVG_CLOSES = [34.0, 34.4, 33.8, 34.1, 34.9]
_AVG_VOLS = [800.0, 1500.0, 2200.0, 600.0, 1900.0]


def _vwap(closes, volumes):
    """累计成交额/累计成交量 (单位系数在分子分母里约掉, 与源的口径无关)。"""
    out, num, den = [], 0.0, 0.0
    for c, v in zip(closes, volumes):
        num += c * v
        den += v
        out.append(num / den)
    return out


def _none_if_nan(v):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)


def _session_times(n, day=DAY):
    """末相位全天 240 个槽位时刻 (09:31-11:30 + 13:01-15:00) 的前 n 个。

    n=120 正好是午休半场 (09:31..11:30), n=121 多一根 13:01。
    """
    out = []
    for start, end in (((9, 31), (11, 30)), ((13, 1), (15, 0))):
        m, stop = start[0] * 60 + start[1], end[0] * 60 + end[1]
        while m <= stop:
            out.append(f"{day} {m // 60:02d}:{m % 60:02d}")
            m += 1
    return out[:n]


def _session_df(n, day=DAY, base=34.0):
    """某交易日"已走了 n 分钟"的分钟 df (分钟粒度、时间与真实分时口径一致)。"""
    idx = pd.to_datetime(_session_times(n, day))
    close = [base + i * 0.01 for i in range(n)]
    return pd.DataFrame(
        {
            "open": close,
            "high": [c + 0.05 for c in close],
            "low": [c - 0.05 for c in close],
            "close": close,
            "volume": [1000.0 + i for i in range(n)],
            "amount": [(1000.0 + i) * 100 * c for i, c in enumerate(close)],
        },
        index=idx,
    )


class FakeIntradaySource:
    """模拟上游按 count 返回最近的分钟线。"""

    def __init__(self, df):
        self.df = df
        self.calls = []

    def fetch_kline_df(self, category, symbol, period, count, adjust="forward"):
        self.calls.append(
            {"category": category, "symbol": symbol, "period": period,
             "count": count, "adjust": adjust}
        )
        return self.df.tail(count), "fake"


class IntradayRouteTest(unittest.TestCase):
    def test_preopen_returns_full_previous_session_then_switches_to_today(self):
        symbol = "000636.SZ"
        url = f"/api/intraday?symbol={symbol}&period=1m&count=241&format=rows"
        previous = pd.concat([_avg_minute_df([34], [1000], day=PREV_DAY), _session_df(240, day=PREV_DAY)])
        today = pd.concat([_avg_minute_df([35], [1000]), _session_df(1, base=35)])
        windows = pd.concat([previous, today])
        previous_close_ms = int(pd.Timestamp(f"{PREV_DAY} 15:00", tz="Asia/Shanghai").timestamp() * 1000)
        af = mock.Mock()
        af.klines.intraday.return_value = today

        def batch(symbols, *, count, end_time=None, **params):
            available = windows
            if end_time is not None:
                cutoff = pd.Timestamp(end_time, unit="ms", tz="UTC").tz_convert("Asia/Shanghai").tz_localize(None)
                available = windows.loc[windows.index <= cutoff]
            return {symbol: available.tail(count)}

        af.klines.batch.side_effect = batch
        with (
            mock.patch.object(market, "get_af", return_value=af),
            mock.patch.object(market, "_intraday_budget", mock.Mock()),
            mock.patch.object(market, "_take_af_minute_kline_token"),
            mock.patch.object(market.af_intraday, "available", return_value=True),
            mock.patch.object(market.market_hours, "now") as clock,
            mock.patch.dict("os.environ", {"KLINE_SOURCE_INTRADAY": "alphafeed_intraday"}),
        ):
            for time in ("09:10", "09:25"):
                with self.subTest(time=time):
                    clock.return_value = pd.Timestamp(f"{DAY} {time}")
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200, response.data)
                    body = response.get_json()
                    self.assertEqual(body["date"], PREV_DAY)
                    self.assertEqual(body["timestamp_phase"], "end_with_auction")
                    self.assertEqual([row[0] for row in body["rows"]], previous.index.strftime("%H:%M").tolist())
            af.klines.intraday.assert_not_called()
            expected_batch = mock.call([symbol], period="1m", count=241, adjust="forward",
                                       to_dataframe=True, end_time=previous_close_ms)
            self.assertEqual(af.klines.batch.call_args_list, [expected_batch, expected_batch])

            clock.return_value = pd.Timestamp(f"{DAY} 09:30:05")
            response = self.client.get(url + "&since=" + body["version"])
            self.assertEqual(response.status_code, 200, response.data)
            opened = response.get_json()
            self.assertEqual(opened["date"], DAY)
            self.assertFalse(opened["delta"])
            self.assertEqual([row[0] for row in opened["rows"]], ["09:30", "09:31"])
            af.klines.intraday.assert_called_once()
            self.assertEqual(af.klines.batch.call_count, 2)

    def test_preopen_batch_budget_exhaustion_uses_fresh_previous_session(self):
        symbol = "000636.SZ"
        url = f"/api/intraday?symbol={symbol}&period=1m&count=241&format=rows"
        af = mock.Mock()
        intraday_budget = mock.Mock()
        cases = (
            ("09:10", PREV_DAY, 200),
            ("09:25", PREV_DAY, 200),
            ("09:25", DAY, 404),
            ("09:25", "2026-09-16", 404),
        )
        with (
            mock.patch.object(market, "get_af", return_value=af),
            mock.patch.object(market, "_intraday_budget", intraday_budget),
            mock.patch.object(market, "_take_af_minute_kline_token",
                              side_effect=market.kline_source.SourceBusy("分钟K共享额度暂不可用")) as batch_token,
            mock.patch.object(market.af_intraday, "available", return_value=True),
            mock.patch.object(market.market_hours, "now") as clock,
            mock.patch.dict("os.environ", {"KLINE_SOURCE_INTRADAY": "alphafeed_intraday"}),
        ):
            for time, day, status in cases:
                with self.subTest(time=time, upstream_day=day):
                    clock.return_value = pd.Timestamp(f"{DAY} {time}")
                    af.klines.intraday.return_value = _session_df(240, day=day)
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, status, response.data)
                    if status == 200:
                        body = response.get_json()
                        self.assertEqual(body["date"], PREV_DAY)
                        self.assertEqual(len(body["rows"]), 240)
                        self.assertEqual(body["rows"][-1][0], "15:00")
        self.assertEqual(batch_token.call_count, len(cases))
        af.klines.batch.assert_not_called()
        self.assertEqual(intraday_budget.try_acquire.call_count, len(cases))
        self.assertEqual(af.klines.intraday.call_args_list, [
            mock.call(symbol, period="1m", count=241, to_dataframe=True)
        ] * len(cases))

    def test_real_source_chain_rejects_old_and_future_bars(self):
        frame = _minute_df()
        stamp = frame.index[-1]
        af = mock.Mock()
        af.klines.batch.return_value = {}
        with mock.patch.object(market, "get_af", return_value=af), \
             mock.patch.object(market, "_intraday_budget", mock.Mock()), \
             mock.patch.object(market, "_take_af_minute_kline_token"), \
             mock.patch.object(market.af_intraday, "available", return_value=True), \
             mock.patch.object(market.market_hours, "now", return_value=stamp.to_pydatetime()), \
             mock.patch.dict("os.environ", {"KLINE_SOURCE_INTRADAY": "alphafeed_intraday"}):
            for offset, status in ((-29, 404), (365, 404), (0, 200)):
                candidate = frame.copy()
                candidate.index += pd.Timedelta(days=offset)
                af.klines.intraday.return_value = candidate
                response = self.client.get(f"/api/intraday?symbol={SYM}&period=1m")
                self.assertEqual(response.status_code, status, response.data)
                if status == 200:
                    self.assertEqual(response.get_json()["timestamp_phase"], "end_with_auction")
                    url = f"/api/intraday?symbol={SYM}&period=1m&count=1&format=rows"
                    capped = self.client.get(url).get_json()
                    self.assertEqual(capped["timestamp_phase"], "end_with_auction")
                    self.assertNotEqual(capped["rows"][0][0], "09:30")
                    af.klines.intraday.return_value = candidate.iloc[1:]
                    revised = self.client.get(url + "&since=" + capped["version"]).get_json()
                    self.assertEqual(revised["timestamp_phase"], "end")
                    self.assertFalse(revised["delta"])

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_intraday.db"
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        trades.create_user("intraday_u", "password123")
        cls.uid = trades.list_users()[0]["id"]
        from app import create_app
        cls.app = create_app()

    @classmethod
    def tearDownClass(cls):
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def setUp(self):
        _reset_rate_limit()
        self.instrument_meta = _mock_intraday_catalog(self)
        from api import kline as kline_mod
        self.kline_mod = kline_mod
        self.client = self.app.test_client()
        token, _ = trades.create_session(self.uid)
        self.client.set_cookie("session", token)
        _csrf(self.client)

    def _mock_source(self, df=None):
        df = _minute_df() if df is None else df
        self.source = FakeIntradaySource(df)
        return mock.patch.object(self.kline_mod.kline_source, "fetch_kline_df", self.source.fetch_kline_df)

    def test_requires_login(self):
        anon = self.app.test_client()
        self.assertEqual(anon.get(f"/api/intraday?symbol={SYM}").status_code, 401)

    def test_full_session_includes_opening_bars_for_hk_and_us(self):
        for symbol, length in [("00700.HK", 330), ("AAPL.US", 390)]:
            with self.subTest(symbol=symbol), self._mock_source(_minute_df(length)):
                result = self.client.get(
                    f"/api/intraday?symbol={symbol}&period=1m&count=session&format=rows").get_json()
                self.assertEqual(len(result["rows"]), length)
                self.assertEqual(result["rows"][0][0], "09:30")
                self.assertEqual(self.source.calls[0]["count"], length)

    def test_missing_symbol(self):
        with self._mock_source():
            self.assertEqual(self.client.get("/api/intraday").status_code, 400)

    def test_fetch_uses_intraday_source_forward_adjusted(self):
        """分时的数据来源口径: intraday 分类 + 前复权 (与图表默认口径一致)。

        类别必须是 "intraday" 而不是 "minute": 后者是跨天分钟K历史视图, 分时要的是
        只回当日的日内走势源 (接口优先与当日熔断在 market._fetch_intraday_kline 里)。
        """
        with self._mock_source():
            self.client.get(f"/api/intraday?symbol={SYM}&period=1m&count=240")
        self.assertEqual(len(self.source.calls), 1)
        call = self.source.calls[0]
        self.assertEqual(call["category"], "intraday")
        self.assertEqual(call["adjust"], "forward")
        self.assertEqual(call["symbol"], SYM)
        self.assertEqual(call["period"], "1m")

    def test_bars_carry_volume_panel_fields(self):
        """成交量面板提示框要的三样东西必须都在 bar 上: 成交量 / VOL MA5-10-20 / 成交额。"""
        with self._mock_source():
            r = self.client.get(f"/api/intraday?symbol={SYM}&period=1m")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        bars = body["bars"]
        self.assertEqual(body["symbol"], SYM)
        self.assertEqual(body["period"], "1m")
        # 响应级日期: 图表左上角标题写「分时 · 2026-09-18」用 (bar 只有 HH:MM,
        # 客户端拿本地时钟推"今天"会在周末/节假日说错日子)
        self.assertEqual(body["date"], DAY, "分时响应缺当日日期")
        self.assertEqual(len(bars), 40, "当日 bar 一根不少")

        for i, bar in enumerate(bars):
            for key in ("amount", "avg_price", "vol_ma5", "vol_ma10", "vol_ma20"):
                self.assertIn(key, bar, f"第 {i} 根缺 {key}")
            self.assertEqual(bar["amount"], 1_000_000.0 + i * 1_000)

        # VOL MA 必须与后端对同一份 df 算出的 sma 一致 (暖机段 None, 不是 0)
        vol = _minute_df()["volume"]
        for n, key in ((5, "vol_ma5"), (10, "vol_ma10"), (20, "vol_ma20")):
            expect = sma(vol, n).tolist()
            self.assertEqual(
                [bar[key] for bar in bars], [_none_if_nan(v) for v in expect],
                f"{key} 口径漂移 (暖机段应为 null, 不是 0)",
            )
        self.assertIsNone(bars[0]["vol_ma5"], "第 1 根没有 5 根样本 → null")
        self.assertIsNone(bars[3]["vol_ma5"])
        self.assertAlmostEqual(bars[4]["vol_ma5"], (1000.0 + 1010 + 1020 + 1030 + 1040) / 5)
        self.assertIsNone(bars[18]["vol_ma20"])
        self.assertIsNotNone(bars[19]["vol_ma20"])

    def test_intraday_atr_windows_use_today_bars_in_both_formats_and_delta(self):
        today = _minute_df()
        today["high"] += np.arange(len(today)) * 0.001
        previous = _minute_df()
        previous.index -= pd.Timedelta(days=1)
        url = f"/api/intraday?symbol={SYM}&period=1m&count=240"
        with self._mock_source(pd.concat([previous, today])):
            legacy = self.client.get(url).get_json()["bars"]
            packed = self.client.get(url + "&format=rows").get_json()
        rows = [dict(zip(packed["fields"], row)) for row in packed["rows"]]
        self.assertEqual(len(legacy), len(today))
        self.assertEqual(len(rows), len(today))
        for n in (14, 20):
            key = f"atr{n}"
            expected = atr(today.high, today.low, today.close, n)
            for i, value in enumerate(expected):
                self.assertEqual(legacy[i][key], _none_if_nan(value))
                if i < n - 1:
                    self.assertIsNone(rows[i][key])
                else:
                    self.assertAlmostEqual(rows[i][key], value, places=6)
        today.loc[today.index[-1], "high"] += 1
        with self._mock_source(pd.concat([previous, today])):
            delta = self.client.get(url + "&format=rows&since=" + packed["version"]).get_json()
        self.assertTrue(delta["delta"])
        self.assertEqual(len(delta["rows"]), 1)
        last = dict(zip(delta["fields"], delta["rows"][0]))
        self.assertAlmostEqual(last["atr20"], rows[-1]["atr20"] + 1 / 20)

    def _avg_values(self, df):
        with self._mock_source(df):
            r = self.client.get(f"/api/intraday?symbol={SYM}&period=1m")
        self.assertEqual(r.status_code, 200)
        return [bar["avg_price"] for bar in r.get_json()["bars"]]

    def test_avg_price_is_cumulative_vwap_from_open(self):
        """分时均价 = 当日累计成交额/累计成交量 (东财分时那条黄线), 从开盘点起累计。"""
        got = self._avg_values(_avg_minute_df(_AVG_CLOSES, _AVG_VOLS))
        self.assertEqual(len(got), len(_AVG_CLOSES), "当日 bar 一根不少")
        for i, want in enumerate(_vwap(_AVG_CLOSES, _AVG_VOLS)):
            self.assertAlmostEqual(got[i], want, places=6, msg=f"第 {i} 根均价口径漂移")
        # 第 1 根就是自己的收盘价 (累计只剩它自己)
        self.assertAlmostEqual(got[0], _AVG_CLOSES[0], places=6)
        # 均价必然落在当日已出现过的价格区间内: 单位系数猜错 (差 100 倍) 时这条必红
        self.assertGreaterEqual(min(got), min(_AVG_CLOSES))
        self.assertLessEqual(max(got), max(_AVG_CLOSES))

    def test_avg_price_same_for_lots_and_shares(self):
        """volume 是「手」还是「股」都必须得到同一条均价线 (源口径差异不该改图)。"""
        lots = self._avg_values(_avg_minute_df(_AVG_CLOSES, _AVG_VOLS, shares=False))
        shares = self._avg_values(_avg_minute_df(_AVG_CLOSES, _AVG_VOLS, shares=True))
        for i, (a, b) in enumerate(zip(lots, shares)):
            self.assertAlmostEqual(a, b, places=6, msg=f"第 {i} 根均价随单位口径漂移")

    def test_index_line_averages_today_close_points(self):
        df = _session_df(240, base=3550.0)
        df["amount"] = df["volume"] * 100 * 16.0  # 成分股每股成交均价约 16 元
        history = pd.concat([_session_df(10, day=PREV_DAY, base=3400), df])
        with self._mock_source(history):
            response = self.client.get("/api/intraday?symbol=000001.SH&period=1m&count=240&format=rows")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["is_index"])
        bars = [dict(zip(body["fields"], row)) for row in body["rows"]]
        self.assertEqual([bar["time"] for bar in bars], df.index.strftime("%H:%M").tolist())
        for i, bar in enumerate(bars):
            self.assertAlmostEqual(bar["avg_price"], df["close"].iloc[:i + 1].mean(), places=6)
        self.assertEqual(bars[-1]["close"], df["close"].iloc[-1])
        self.assertEqual(bars[-1]["amount"], df["amount"].iloc[-1])

    def test_cold_catalog_distinguishes_index_stock_and_unknown(self):
        df = _avg_minute_df(_AVG_CLOSES, _AVG_VOLS)
        with self._mock_source(df):
            def get(symbol, params=""):
                return self.client.get(f"/api/intraday?symbol={symbol}&period=1m{params}").get_json()

            index = get("000001.SH")
            stock = get("000001.SZ")
            self.instrument_meta.return_value = {"type": "etf"}
            etf = get("512980.SH")
            packed_etf = get("512980.SH", "&format=rows")
            self.instrument_meta.return_value = None
            unknown = get("399006.SZ", "&format=rows")
            unknown_legacy = get("399006.SZ")
            self.instrument_meta.return_value = {"type": "index"}
            classified = get("399006.SZ", f"&format=rows&since={unknown['version']}")

        self.assertTrue(index["is_index"])
        self.assertAlmostEqual(index["bars"][-1]["avg_price"], df.close.mean())
        self.assertFalse(stock["is_index"])
        self.assertFalse(stock["is_etf"])
        self.assertFalse(etf["is_index"])
        self.assertTrue(etf["is_etf"])
        self.assertTrue(packed_etf["is_etf"])
        self.assertAlmostEqual(stock["bars"][-1]["avg_price"], _vwap(_AVG_CLOSES, _AVG_VOLS)[-1])
        self.assertIsNone(unknown["is_index"])
        self.assertIsNone(unknown_legacy["is_index"])
        self.assertTrue(all(row[unknown["fields"].index("avg_price")] is None for row in unknown["rows"]))
        self.assertTrue(classified["is_index"])
        self.assertFalse(classified["delta"])
        self.assertEqual(len(classified["rows"]), len(df))

    def test_index_short_window_matches_full_session_and_updates_revised_points(self):
        df = _session_df(240, base=3550.0)
        url = "/api/intraday?symbol=000001.SH&period=1m"
        with self._mock_source(df):
            full = self.client.get(url + "&count=240").get_json()["bars"]
            short = self.client.get(url + "&count=30&format=rows").get_json()
            self.assertEqual([call["count"] for call in self.source.calls], [241, 241])
            # 修订窗口外的开盘价，窗口内每个累计均点都应随之更新。
            df.loc[df.index[0], "close"] += 1
            revised = self.client.get(url + f"&count=30&format=rows&since={short['version']}").get_json()

        time_col = short["fields"].index("time")
        avg_col = short["fields"].index("avg_price")
        self.assertEqual(len(short["rows"]), 30)
        for row, bar in zip(short["rows"], full[-30:]):
            self.assertEqual(row[time_col], bar["time"])
            self.assertAlmostEqual(row[avg_col], bar["avg_price"], places=6)
        self.assertTrue(revised["delta"])
        self.assertEqual(len(revised["rows"]), 30)
        self.assertAlmostEqual(revised["rows"][-1][avg_col], df.close.mean(), places=6)

    def test_session_calculates_average_with_opening_auction_even_at_count_240(self):
        bars = pd.concat([_minute_df(1), _session_df(240)])
        bars.loc[bars.index[0], "close"] = 3500.0
        url = "/api/intraday?symbol=000001.SH&period=1m&format=rows"
        with self._mock_source(bars):
            capped = self.client.get(url + "&count=240").get_json()
            full = self.client.get(url + "&count=241").get_json()
        self.assertEqual(len(capped["rows"]), 240)
        self.assertEqual(len(full["rows"]), 241)
        self.assertEqual(full["rows"][0][0], "09:30")
        self.assertEqual(capped["rows"][0][0], "09:31")
        self.assertEqual(capped["rows"], full["rows"][1:])
        avg = capped["fields"].index("avg_price")
        self.assertAlmostEqual(capped["rows"][-1][avg], bars.close.mean(), places=6)

    def test_short_index_window_uses_latest_day_even_at_open(self):
        previous = _session_df(240, day=PREV_DAY, base=3400.0)
        today = _session_df(3, base=3550.0)
        url = "/api/intraday?symbol=000001.SH&period=1m&count=30"
        with self._mock_source(previous):
            before_open = self.client.get(url).get_json()
        with self._mock_source(pd.concat([previous, today])):
            after_open = self.client.get(url).get_json()
        self.assertEqual(before_open["date"], PREV_DAY)
        self.assertEqual(len(before_open["bars"]), 30)
        self.assertAlmostEqual(before_open["bars"][-1]["avg_price"], previous.close.mean())
        self.assertEqual(after_open["date"], DAY)
        self.assertEqual(len(after_open["bars"]), 3)
        self.assertAlmostEqual(after_open["bars"][-1]["avg_price"], today.close.mean())

    def test_avg_price_null_when_amount_missing(self):
        """源不带成交额 (market._normalize 会填 0.0) → 均价全 null, 前端据此不画线。"""
        df = _avg_minute_df(_AVG_CLOSES, _AVG_VOLS)
        df["amount"] = 0.0
        self.assertEqual(self._avg_values(df), [None] * len(_AVG_CLOSES))

    def test_avg_price_unbiased_when_one_bar_lacks_amount(self):
        """个别 bar 缺成交额时, 它的成交量不能进分母 (否则之后每根均价都偏低)。"""
        df = _avg_minute_df(_AVG_CLOSES, _AVG_VOLS)
        df.iloc[0, df.columns.get_loc("amount")] = 0.0   # 开盘那根没成交额
        got = self._avg_values(df)
        self.assertIsNone(got[0], "该根无有效成交额 → null (前端断线起点)")
        for i in range(1, len(_AVG_CLOSES)):
            want = _vwap(_AVG_CLOSES[1:], _AVG_VOLS[1:])[i - 1]
            self.assertAlmostEqual(got[i], want, places=6,
                                   msg=f"第 {i} 根被缺额那根的成交量带偏了")

    def test_avg_price_ignores_previous_day(self):
        """跨日数据先截当日再累计: 前一天的量不能进分母 (否则开盘那几根均价偏低)。"""
        prev = _avg_minute_df([10.0, 10.0], [99999.0, 99999.0], day=PREV_DAY)
        today = _avg_minute_df(_AVG_CLOSES, _AVG_VOLS)
        both = pd.concat([prev, today])
        with self._mock_source(both):
            r = self.client.get(f"/api/intraday?symbol={SYM}&period=1m")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["date"], DAY, "日期要取截出来的那一天, 不是数据里的第一天")
        got = [bar["avg_price"] for bar in body["bars"]]
        self.assertEqual(len(got), len(_AVG_CLOSES), "只回当日 bar")
        for i, want in enumerate(_vwap(_AVG_CLOSES, _AVG_VOLS)):
            self.assertAlmostEqual(got[i], want, places=6, msg="前一日成交量被算进了均价")


class IntradayPhaseContractTest(unittest.TestCase):
    """各时段/交易日的返回契约: 盘前 & 非交易日回上一交易日, 午休只回上午。

    路由本身不看时钟 —— 它只做"取回来 → 截到最后一个交易日"。所以这几条钉的是
    "各相位下前端会收到什么", 前端据此把标题写成数据那一天 (见 test_chart_period_label_js
    的 test_intraday_title_across_session_phases)。
    """

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_intraday_phase.db"
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        trades.create_user("phase_u", "password123")
        cls.uid = trades.list_users()[0]["id"]
        from app import create_app
        cls.app = create_app()

    @classmethod
    def tearDownClass(cls):
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def setUp(self):
        _reset_rate_limit()
        _mock_intraday_catalog(self)
        from api import kline as kline_mod
        self.kline_mod = kline_mod
        self.client = self.app.test_client()
        token, _ = trades.create_session(self.uid)
        self.client.set_cookie("session", token)
        _csrf(self.client)

    def _get(self, df):
        with mock.patch.object(self.kline_mod.kline_source, "fetch_kline_df", FakeIntradaySource(df).fetch_kline_df):
            return self.client.get(f"/api/intraday?symbol={SYM}&period=1m&count=240")

    def test_no_bars_today_returns_previous_trading_day(self):
        """盘前 (09:15-09:31) 与非交易日: 当日一根 bar 都没有 → 回上一交易日那批。

        非交易日服务端没有"今天"这个概念可借, 盘前则是源还没出当日 bar —— 两条路都落到
        "最后一个是上一交易日", 所以 date 必须是上一交易日, 前端标题才不会把昨天的分时
        说成今天。
        """
        r = self._get(_session_df(240, day=PREV_DAY))
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["date"], PREV_DAY, "没有当日数据时必须回上一交易日的日期")
        self.assertEqual(len(body["bars"]), 240)
        self.assertEqual(body["bars"][0]["time"], "09:31")
        self.assertEqual(body["bars"][-1]["time"], "15:00")

    def test_lunch_break_returns_morning_only(self):
        """午休: 只回上午 120 根 (下午那半段不许凭空补), 均价只按上午累计。"""
        r = self._get(_session_df(120))
        self.assertEqual(r.status_code, 200)
        bars = r.get_json()["bars"]
        self.assertEqual(len(bars), 120, "半场就是 120 根")
        self.assertEqual(bars[0]["time"], "09:31")
        self.assertEqual(bars[-1]["time"], "11:30", "上午最后一根是 11:30")
        closes = [b["close"] for b in bars]
        vols = [b["volume"] for b in bars]
        for i, want in enumerate(_vwap(closes, vols)):
            self.assertAlmostEqual(bars[i]["avg_price"], want, places=6,
                                   msg="午休的均价必须只累计上午")
        # 午休那半小时 (11:31-13:00) 不产生任何 bar; 下午的槽位由前端按固定窗口留空
        self.assertFalse([b["time"] for b in bars if "11:30" < b["time"] < "13:01"],
                         "午休区间不该有 bar")

    def test_afternoon_first_bar_follows_the_lunch_gap(self):
        """第 121 根是 13:01 (不是 11:31) —— 分时的时间轴靠这根接上下午。"""
        r = self._get(_session_df(121))
        bars = r.get_json()["bars"]
        self.assertEqual(len(bars), 121)
        self.assertEqual(bars[119]["time"], "11:30")
        self.assertEqual(bars[120]["time"], "13:01")

    def test_empty_source_returns_404(self):
        """源完全没数据 → 404 (而不是 200 + 空 bars, 后者会让前端画出空图又不提示)。"""
        r = self._get(pd.DataFrame())
        self.assertEqual(r.status_code, 404)

    def test_bars_never_mix_two_days(self):
        """跨日数据一律只留最后一天: 盘前拿到的"昨日尾巴 + 今日"里, 今日一根都不许漏进昨日那批。"""
        mixed = pd.concat([_session_df(240, day=PREV_DAY), _session_df(3)])
        r = self._get(mixed)
        bars = r.get_json()["bars"]
        self.assertEqual(len(bars), 3, "只留今天这 3 根")
        self.assertEqual([b["time"] for b in bars], ["09:31", "09:32", "09:33"])
        self.assertEqual(r.get_json()["date"], DAY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
