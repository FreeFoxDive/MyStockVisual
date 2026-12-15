# -*- coding: utf-8 -*-
"""market.py 缓存健壮性回归测试 (离线, 全 mock)。

覆盖:
- _load_index_cache: 24h 磁盘缓存命中零联网; 失败不固化空集合并退避
- _lookup_name 跟随股票列表刷新重建 (新股/更名不再固化到进程退出)
- 名称列表刷新期间或冷启动无缓存时, K线请求不等待名称索引

运行:
    venv/Scripts/python.exe -u visual/test/test_market_caches.py
"""

import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

_VISUAL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _VISUAL_DIR not in sys.path:
    sys.path.insert(0, _VISUAL_DIR)

import market  # noqa: E402


class IndexCacheTest(unittest.TestCase):
    def setUp(self):
        self._orig = (
            market._index_symbols, market._index_names,
            market._index_derived_ts, market._index_cache,
        )
        market._index_symbols = None
        market._index_names = {}
        market._index_derived_ts = None
        # 缓存实例在构造时捕获 path, 故换文件必须重建实例 (隔离内存/磁盘状态)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._path = Path(self._tmp.name) / "index_list.json"
        self.addCleanup(self._restore)

    def _restore(self):
        (market._index_symbols, market._index_names,
         market._index_derived_ts, market._index_cache) = self._orig

    def _new_cache(self):
        market._index_cache = market._StaticListCache(
            "指数列表", self._path, lambda: market.get_mr().index_list())

    def test_partial_refresh_keeps_complete_cache_and_backs_off_on_either_failure(self):
        import akshare as ak

        old = [{"dm": "000001.SH", "mc": "上证指数"}, {"dm": "HSI.HK", "mc": "恒生指数"}]
        before = json.dumps({"rows": old, "ts": 1})
        self._path.write_text(before, encoding="utf-8")
        for failed in ("hk", "cn"):
            cache = market._StaticListCache("指数列表", self._path, market._fetch_index_list,
                                            is_complete=market._index_list_complete)
            with self.subTest(failed=failed), mock.patch.object(market, "get_mr") as mr, \
                 mock.patch.object(ak, "index_hk_spot_em") as hk:
                if failed == "hk":
                    hk.side_effect = ak.RateLimitError("限流")
                    mr.return_value.index_list.return_value = [{"dm": "399001.SZ", "mc": "深证成指"}]
                else:
                    hk.return_value = pd.DataFrame({"代码": ["HSCEI"], "名称": ["国企指数"]})
                    mr.return_value.index_list.side_effect = TimeoutError()
                self.assertEqual(cache._refresh(), old)
                self.assertEqual(cache.get_snapshot(), (old, 1))
                self.assertEqual(cache._refresh(), old)
                self.assertEqual(self._path.read_text(encoding="utf-8"), before)
                self.assertGreater(cache._fail_at, 0)
                hk.assert_called_once()
                mr.return_value.index_list.assert_called_once()

    def test_partial_cold_start_is_usable_until_successful_retry(self):
        cn = [{"dm": "000001.SH", "mc": "上证指数"}]
        full = cn + [{"dm": "HSI.HK", "mc": "恒生指数"}]
        fetch = mock.Mock(side_effect=[cn, full])
        market._index_cache = cache = market._StaticListCache(
            "指数列表", self._path, fetch, is_complete=market._index_list_complete)
        self.assertEqual(market._load_index_cache(), {"000001.SH"})
        self.assertEqual(market._load_index_cache(), {"000001.SH"})
        fetch.assert_called_once()
        self.assertFalse(self._path.exists())
        cache._fail_at -= cache.retry_delay + 1
        cache._refresh()
        self.assertEqual(market._load_index_cache(), {"000001.SH", "HSI.HK"})
        self.assertEqual(json.loads(self._path.read_text(encoding="utf-8"))["rows"], full)

    def test_legacy_partial_snapshot_does_not_block_repair_for_a_day(self):
        hk = [{"dm": "HSI.HK", "mc": "恒生指数"}]
        self._path.write_text(json.dumps({"rows": hk, "ts": time.time()}), encoding="utf-8")
        full = hk + [{"dm": "000001.SH", "mc": "上证指数"}]
        cache = market._StaticListCache("指数列表", self._path, lambda: full,
                                        is_complete=market._index_list_complete)
        self.assertEqual(cache._cached(), (hk, 0))
        self.assertEqual(cache._refresh(), full)

    def test_disk_hit_needs_no_network(self):
        rows = [{"dm": "000001.sh", "mc": "上证指数"}]
        self._path.write_text(json.dumps({"rows": rows, "ts": time.time()}),
                              encoding="utf-8")
        self._new_cache()
        with mock.patch.object(market, "get_mr") as get_mr:
            self.assertEqual(market._load_index_cache(), {"000001.SH"})
            self.assertEqual(market._index_names["000001.SH"], "上证指数")
        get_mr.assert_not_called()

    def test_stale_refreshes_and_persists(self):
        rows = [{"dm": "000001.sh", "mc": "上证指数"}]
        self._new_cache()
        fake = types.SimpleNamespace(index_list=lambda: rows)
        with mock.patch.object(market, "get_mr", return_value=fake):
            self.assertEqual(market._load_index_cache(), {"000001.SH"})
        saved = json.loads(self._path.read_text(encoding="utf-8"))
        self.assertEqual(saved["rows"], rows)
        self.assertGreater(saved["ts"], 0)

    def test_failure_returns_empty_and_backs_off(self):
        calls = []

        class _Api:
            def index_list(self):
                calls.append(1)
                raise RuntimeError("网络抖动")

        self._new_cache()
        with mock.patch.object(market, "get_mr", return_value=_Api()):
            # 失败: 返回空集合, 且不固化 (否则指数会被当股票路由)
            self.assertEqual(market._load_index_cache(), set())
            self.assertIsNone(market._index_symbols)
            # 退避期内不再重打接口 (此前失败不缓存 → 每个热路径都击穿一次)
            self.assertEqual(market._load_index_cache(), set())
        self.assertEqual(len(calls), 1)

    def test_reads_old_index_set_while_another_thread_builds_new_set(self):
        self._new_cache()
        market._index_symbols = {"000001.SH"}
        market._index_names = {"000001.SH": "上证指数"}
        market._index_derived_ts = 100.0
        results = []
        with mock.patch.object(market._index_cache, "get_snapshot", return_value=(
                [{"dm": "399001.sz", "mc": "深证成指"}], 200.0)):
            market._index_lock.acquire()
            reader = threading.Thread(target=lambda: results.append(market._load_index_cache(nonblocking=True)))
            reader.start()
            try:
                reader.join(1)
                self.assertFalse(reader.is_alive(), "指数目录构建不能阻塞旧版读取")
                self.assertEqual(results, [{"000001.SH"}])
                self.assertEqual(market._index_names, {"000001.SH": "上证指数"})
            finally:
                market._index_lock.release()
                reader.join(2)
            self.assertEqual(market._load_index_cache(nonblocking=True), {"399001.SZ"})
            self.assertEqual(market._index_names, {"399001.SZ": "深证成指"})

    def _assert_index_routes(self):
        self.assertEqual(market._kline_category("000001.SH", "1d"), "index")
        api = mock.Mock()
        api.index_history.return_value = [{"t": day, "o": 3000, "h": 3020,
                                          "l": 2990, "c": 3010, "v": 1000}
                                         for day in ("2026-09-14", "2026-09-15", "2026-09-16",
                                                     "2026-09-17", "2026-09-18")]
        api.index_real_time.return_value = {"p": 3010, "yc": 3000, "o": 3000,
                                           "h": 3020, "l": 2990, "v": 1000}
        with mock.patch.object(market, "get_mr", return_value=api), \
             mock.patch.object(market, "_fetch_af_quotes", return_value={}), \
             mock.patch.object(market, "_mr_quote_budget") as budget, \
             mock.patch.object(market.market_hours, "is_live", return_value=True), \
             mock.patch.object(market, "_live_info_for_quote", return_value={}), \
             mock.patch.object(market, "quote_cache", market.TTLCache(60)), \
             mock.patch.object(market, "quote_snapshot_cache", market.TTLCache(60)):
            budget.try_acquire.return_value = True
            self.assertIsNotNone(market._fetch_mr_kline("000001.SH", "1d", 5))
            out = market._fetch_quotes_locked(["000001.SH"], fresh=True)
        api.index_history.assert_called_once_with("000001.SH", "d", lt=5)
        api.stock_history.assert_not_called()
        api.index_real_time.assert_called_once_with("000001.SH")
        api.stock_ssjy_more.assert_not_called()
        self.assertEqual(out["000001.SH"]["last_price"], 3010)

    def _assert_routes_without_waiting(self, release):
        errors = []

        def request():
            try:
                self._assert_index_routes()
            except Exception as e:
                errors.append(e)

        reader = threading.Thread(target=request)
        reader.start()
        try:
            reader.join(1)
            self.assertFalse(reader.is_alive(), "指数取数不能等待名称预热完成")
            self.assertEqual(errors, [])
        finally:
            release.set()
            reader.join(2)

    def test_valid_disk_catalog_routes_index_during_first_disk_load(self):
        self._path.write_text(json.dumps({"rows": [{"dm": "000001.sh", "mc": "上证指数"}],
                                          "ts": time.time()}), encoding="utf-8")
        self._new_cache()
        entered, release = threading.Event(), threading.Event()
        cache = market._index_cache
        cache.fetcher = mock.Mock(return_value=[])
        read_disk = cache._read_disk

        def slow_warmup_read():
            if threading.current_thread() is loader:
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test warmup timed out")
            return read_disk()

        with mock.patch.object(cache, "_read_disk", side_effect=slow_warmup_read), \
             mock.patch.object(cache, "_schedule_refresh") as schedule:
            loader = threading.Thread(target=cache._cached)
            loader.start()
            try:
                self.assertTrue(entered.wait(1))
                self._assert_routes_without_waiting(release)
                schedule.assert_not_called()
            finally:
                release.set()
                loader.join(2)
        cache.fetcher.assert_not_called()

    def test_raw_catalog_routes_index_during_first_name_map_build(self):
        self._new_cache()
        market._index_cache._snapshot = ([{"dm": "000001.sh", "mc": "上证指数"}], time.time())
        entered, release = threading.Event(), threading.Event()
        derive = market._index_rows_to_cache

        def slow_warmup_derive(rows):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test derive timed out")
            return derive(rows)

        with mock.patch.object(market, "_index_rows_to_cache", side_effect=slow_warmup_derive):
            loader = threading.Thread(target=market._load_index_cache)
            loader.start()
            try:
                self.assertTrue(entered.wait(1))
                self._assert_routes_without_waiting(release)
            finally:
                release.set()
                loader.join(2)
        self.assertEqual(market._index_names, {"000001.SH": "上证指数"})


class NameMapRefreshTest(unittest.TestCase):
    def setUp(self):
        self._orig = (market._name_map, market._name_map_ts)
        market._name_map = None
        market._name_map_ts = 0.0
        self.addCleanup(self._restore)

    def _restore(self):
        market._name_map, market._name_map_ts = self._orig

    def test_follows_stock_list_refresh(self):
        with mock.patch.object(
            market._stock_cache, "get_snapshot", side_effect=[
                ([{"symbol": "600000.SH", "name": "浦发银行"}], 100.0),
                ([{"symbol": "600000.SH", "name": "浦发新名"}], 200.0),
            ],
        ), mock.patch.object(market, "_is_index_symbol", return_value=False):
            self.assertEqual(market._lookup_name("600000.SH"), "浦发银行")
            self.assertEqual(market._name_map_ts, 100.0)
            # 股票列表后台刷新 (时间戳前进) → 名称映射重建
            self.assertEqual(market._lookup_name("600000.SH"), "浦发新名")
            self.assertEqual(market._name_map_ts, 200.0)

    def test_reads_old_map_while_another_thread_builds_new_map(self):
        market._name_map = {"600000.SH": "浦发银行"}
        market._name_map_ts = 100.0
        results = []
        with mock.patch.object(market._stock_cache, "get_snapshot", return_value=(
                [{"symbol": "600000.SH", "name": "浦发新名"}], 200.0)), \
             mock.patch.object(market, "_is_index_symbol", return_value=False):
            market._name_map_lock.acquire()
            reader = threading.Thread(target=lambda: results.append(market._lookup_name("600000.SH")))
            reader.start()
            try:
                reader.join(1)
                self.assertFalse(reader.is_alive(), "名称映射构建不能阻塞旧版读取")
                self.assertEqual(results, ["浦发银行"])
            finally:
                market._name_map_lock.release()
                reader.join(2)
            self.assertEqual(market._lookup_name("600000.SH"), "浦发新名")
            self.assertEqual(market._name_map_ts, 200.0)

    def test_empty_list_does_not_cache(self):
        with mock.patch.object(
            market._stock_cache, "get_snapshot", side_effect=[
                ([], 0.0),
                ([{"symbol": "600000.SH", "name": "浦发银行"}], 100.0),
            ],
        ), mock.patch.object(market, "_is_index_symbol", return_value=False):
            # 首拉失败 (空列表): 不缓存, 后续调用重试直到成功
            self.assertEqual(market._lookup_name("600000.SH"), "600000.SH")
            self.assertIsNone(market._name_map)
            self.assertEqual(market._lookup_name("600000.SH"), "浦发银行")


class KlineNameLatencyTest(unittest.TestCase):
    def _check_kline_without_waiting_for_names(self, cached):
        with tempfile.TemporaryDirectory() as d:
            stock_cache = market._StaticListCache("股票列表", Path(d) / "stock.json", mock.Mock())
            index_cache = market._StaticListCache("指数列表", Path(d) / "index.json", mock.Mock())
            if cached:
                stock_cache._snapshot = ([
                    {"symbol": "600000.SH", "name": "浦发银行", "code": "600000"},
                    {"symbol": "510300.SH", "name": "沪深300ETF", "code": "510300"},
                ], 0.0)
                index_cache._snapshot = ([{"dm": "000001.sh", "mc": "上证指数"}], 0.0)
            df = pd.DataFrame({"open": [10.0], "high": [11.0], "low": [9.0],
                               "close": [10.5], "volume": [1000]},
                              index=pd.to_datetime(["2026-09-18"]))
            disk = mock.Mock()
            disk.get.return_value = None
            returned = threading.Event()
            results, errors = [], []

            def request():
                try:
                    for symbol in ("600000.SH", "510300.SH", "000001.SH"):
                        results.append(market.fetch_kline_ex(symbol, "1d", 1)[1])
                except Exception as e:
                    errors.append(e)
                finally:
                    returned.set()

            # 模拟两个名称列表都在联网刷新并持锁, 不触碰真实上游。
            stock_cache._refresh_lock.acquire()
            index_cache._refresh_lock.acquire()
            with mock.patch.multiple(market, _stock_cache=stock_cache, _index_cache=index_cache,
                                     _name_map=None, _name_map_ts=0.0,
                                     _stock_list=None, _stock_list_time=0.0,
                                     _index_symbols=None, _index_names={}, _index_derived_ts=None,
                                     _disk_cache=disk), \
                 mock.patch.object(market.kline_source, "fetch_kline_df", return_value=(df, "test")) as fetch, \
                 mock.patch.object(market.market_hours, "is_live", return_value=False), \
                 mock.patch.object(market, "_maybe_append_today_bar", return_value=df), \
                 mock.patch.object(market, "_strip_today_bar_df", return_value=df):
                reader = threading.Thread(target=request)
                reader.start()
                try:
                    self.assertTrue(returned.wait(1), "K线不能等待全市场名称刷新")
                    self.assertEqual(errors, [])
                    self.assertEqual(results, ["浦发银行", "沪深300ETF", "上证指数"] if cached else
                                     ["600000.SH", "510300.SH", "000001.SH"])
                    self.assertEqual([c.args[0] for c in fetch.call_args_list],
                                     ["stock", "fund", "index" if cached else "stock"])
                    stock_cache.fetcher.assert_not_called()
                    index_cache.fetcher.assert_not_called()
                finally:
                    stock_cache._refresh_lock.release()
                    index_cache._refresh_lock.release()
                    reader.join(2)

    def test_kline_uses_old_stock_etf_and_index_names_during_refresh(self):
        self._check_kline_without_waiting_for_names(cached=True)

    def test_kline_returns_codes_when_no_name_cache_exists(self):
        self._check_kline_without_waiting_for_names(cached=False)


class DiskCacheAtomicWriteTest(unittest.TestCase):
    """DiskCache.set 原子写: 成功无 .tmp 残留; 写失败不破坏旧文件且清理临时文件。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_cache_dir = market.CACHE_DIR
        market.CACHE_DIR = Path(self._tmp.name)
        self.addCleanup(self._restore)

    def _restore(self):
        market.CACHE_DIR = self._orig_cache_dir

    def test_set_get_roundtrip_no_tmp_leftover(self):
        cache = market.DiskCache()
        cache.set("600519.SH", "1d", 100, {"rows": [1, 2, 3]})
        out = cache.get("600519.SH", "1d", 100, ttl_seconds=300)
        self.assertEqual(out, {"rows": [1, 2, 3]})
        self.assertEqual(list(Path(self._tmp.name).glob("*.tmp-*")), [])

    def test_set_failure_keeps_old_file_and_no_tmp(self):
        cache = market.DiskCache()
        cache.set("600519.SH", "1d", 100, {"good": True})
        fp = list(Path(self._tmp.name).glob("600519*.json.gz"))[0]
        before = fp.read_bytes()
        with mock.patch.object(market, "json") as j:
            j.dump.side_effect = OSError("disk full")
            cache.set("600519.SH", "1d", 100, {"bad": True})
        self.assertEqual(fp.read_bytes(), before)
        self.assertEqual(list(Path(self._tmp.name).glob("*.tmp-*")), [])


class CleanupTmpDirsTest(unittest.TestCase):
    """cleanup_cache_tmp_dirs: 只删 .cache 根下超龄的空 tmp 目录, 其他一律不碰。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_script_dir = market.SCRIPT_DIR
        market.SCRIPT_DIR = Path(self._tmp.name)
        self.addCleanup(self._restore)

    def _restore(self):
        market.SCRIPT_DIR = self._orig_script_dir

    def _mk(self, name, age_sec=0, empty=True):
        p = Path(self._tmp.name) / ".cache" / name
        p.mkdir(parents=True, exist_ok=True)
        if not empty:
            (p / "x.txt").write_text("x", encoding="utf-8")
        old = time.time() - age_sec
        os.utime(p, (old, old))
        return p

    def test_removes_old_empty_tmp_dir(self):
        old = self._mk("tmpabc", age_sec=90000)
        self.assertEqual(market.cleanup_cache_tmp_dirs(), 1)
        self.assertFalse(old.exists())

    def test_keeps_fresh_or_nonempty_or_nontmp(self):
        fresh = self._mk("tmpfresh", age_sec=100)
        nonempty = self._mk("tmpfull", age_sec=90000, empty=False)
        nontmp = self._mk("keepme", age_sec=90000)
        self.assertEqual(market.cleanup_cache_tmp_dirs(), 0)
        self.assertTrue(fresh.exists() and nonempty.exists() and nontmp.exists())


class TTLCacheBoundTest(unittest.TestCase):
    def test_max_entries_evicts_oldest(self):
        cache = market.TTLCache(ttl_seconds=60, max_entries=2)
        cache.set("a", 1)
        cache.set("b", 2)
        cache.set("c", 3)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("b"), 2)
        self.assertEqual(cache.get("c"), 3)
        self.assertEqual(len(cache), 2)

    def test_purge_expired_removes_untouched(self):
        cache = market.TTLCache(ttl_seconds=10, max_entries=10)
        cache.set("old", 1, fetched_at=time.time() - 30)
        cache.set("new", 2)
        cache.purge_expired()
        self.assertIsNone(cache.get("old"))
        self.assertEqual(cache.get("new"), 2)

    def test_set_purges_expired_before_counting(self):
        cache = market.TTLCache(ttl_seconds=10, max_entries=1)
        cache.set("old", 1, fetched_at=time.time() - 30)
        cache.set("new", 2)
        self.assertEqual(cache.get("new"), 2)
        self.assertEqual(len(cache), 1)

    def test_kline_caches_use_small_bound(self):
        for cache in (market.kline_cache, market.kline_cache_minute, market.kline_cache_long):
            self.assertLessEqual(cache._max_entries, 50, "K线响应缓存条目很大, 上限必须小")
        self.assertEqual(market.quote_cache._max_entries, 500)


class BoundedMemoTest(unittest.TestCase):
    def setUp(self):
        import threading
        self.store = {}
        self.lock = threading.Lock()

    def test_expired_keys_dropped_on_write(self):
        self.store["stale"] = {"ts": time.time() - 100, "data": 1, "ok": True}
        market._memo("fresh", self.store, self.lock, 10, lambda: 2)
        self.assertNotIn("stale", self.store)
        self.assertEqual(self.store["fresh"]["data"], 2)

    def test_store_capped_oldest_first(self):
        with mock.patch.object(market, "_MEMO_MAX", 3):
            for i in range(5):
                market._memo(f"k{i}", self.store, self.lock, 3600, lambda i=i: i)
        self.assertEqual(list(self.store), ["k2", "k3", "k4"])

    def test_hit_does_not_refetch(self):
        calls = []
        market._memo("a", self.store, self.lock, 3600, lambda: calls.append(1) or "x")
        self.assertEqual(market._memo("a", self.store, self.lock, 3600,
                                      lambda: calls.append(1) or "y"), "x")
        self.assertEqual(len(calls), 1)


class BoundedSymbolCachesTest(unittest.TestCase):
    def test_etf_nav_trim(self):
        saved = dict(market._etf_nav_cache)
        self.addCleanup(lambda: (market._etf_nav_cache.clear(), market._etf_nav_cache.update(saved)))
        market._etf_nav_cache.clear()
        now = time.time()
        market._etf_nav_cache["old"] = (now - market._ETF_NAV_TTL - 1, None)
        for i in range(5):
            market._etf_nav_cache[f"s{i}"] = (now + i, None)
        with mock.patch.object(market, "_ETF_NAV_MAX", 3):
            market._etf_nav_trim_locked(now)
        self.assertEqual(sorted(market._etf_nav_cache), ["s2", "s3", "s4"])

    def test_chips_cache_trim(self):
        import chips
        saved = dict(chips._cache)
        self.addCleanup(lambda: (chips._cache.clear(), chips._cache.update(saved)))
        chips._cache.clear()
        now = time.time()
        chips._cache[("old", "1d")] = (now - 1000, {"x": 1})
        for i in range(4):
            chips._cache[(f"s{i}", "1d")] = (now + i, {"x": 1})
        with mock.patch.object(chips, "_CACHE_MAX", 2):
            chips._trim_locked(now)
        self.assertEqual(sorted(chips._cache), [("s2", "1d"), ("s3", "1d")])

    def test_premium_trim(self):
        import premium
        premium.clear()
        self.addCleanup(premium.clear)
        mono = time.monotonic()
        premium._fail_at["gone"] = mono - premium.PREMIUM_FAIL_TTL - 1
        premium._fail_kind["gone"] = "failed"
        for i in range(4):
            premium._cache[f"p{i}"] = (time.time() + i, {})
        with mock.patch.object(premium, "PREMIUM_CACHE_MAX", 2), premium._lock:
            premium._trim_locked()
        self.assertEqual(sorted(premium._cache), ["p2", "p3"])
        self.assertNotIn("gone", premium._fail_at)
        self.assertNotIn("gone", premium._fail_kind)

    def test_search_passes_candidate_limit(self):
        with mock.patch.object(market.search_index, "search", return_value=[]) as search, \
             mock.patch.object(market, "_load_stock_list", return_value=[]), \
             mock.patch.object(market, "_load_index_cache", return_value=None), \
             mock.patch.object(market, "_load_universe", return_value=[]):
            market._search_stocks("中")
        for call in search.call_args_list:
            self.assertEqual(call.kwargs["limit"], market.SEARCH_MAX_RESULTS)
            self.assertTrue(callable(call.kwargs["rank"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
