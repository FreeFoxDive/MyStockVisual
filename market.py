"""行情/缓存/质押等数据层 (从 server 拆出, 无 HTTP 依赖)。"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent

log = logging.getLogger("market")

from logger import redact_message, sanitize_error as _sanitize_error  # noqa: E402
import af_intraday  # noqa: E402  (日内走势接口的当日可用性, 分时/监控共用)
import af_limits  # noqa: E402  (AlphaFeed Pro 限额单一来源, 新增取数路径按 90% 折算)
import datetime as dt_mod
import decimal as dec_mod
import feed
import kline_source  # noqa: E402  (K线数据源注册/回退路由; kline_source 惰性反向引用本模块)
import market_hours  # noqa: E402
import perf  # noqa: E402
import search_index  # noqa: E402
import source_alert  # noqa: E402  (429 退避告警, 每源每天一条)
from shared_budget import FOREGROUND_LOCK_WAIT_S

# ── AlphaFeed ──
AF_API_KEY = os.environ.get("AF_API_KEY", "")
if not AF_API_KEY:
    log.warning("未设置 AF_API_KEY 环境变量")
else:
    log.info("AF_API_KEY 已加载")

# SDK 超时显式化(默认值与各 SDK 默认一致, 零行为变更; 可用环境变量收紧)。
# alphafeed 默认 30s; mairui 默认 (connect 5s, read 60s)。
AF_TIMEOUT_SEC = float(os.environ.get("AF_TIMEOUT_SEC", "30"))
MAIRUI_TIMEOUT = (5.0, float(os.environ.get("MAIRUI_READ_TIMEOUT_SEC", "60")))

_af = None
_af_lock = threading.Lock()


def get_af():
    global _af
    if _af is None:
        with _af_lock:
            if _af is None:
                from alphafeed import AlphaFeed
                _af = AlphaFeed(api_key=AF_API_KEY, timeout=AF_TIMEOUT_SEC, max_retries=0)
    return _af


# ── 麦蕊智数 (Mairui) ──
# 优先付费版 token, 未配置才回退免费试用版
MAIRUI_API_KEY = os.environ.get("MAIRUI_PAID_API_KEY", "") or os.environ.get("MAIRUI_FREE_API_KEY", "")
if os.environ.get("MAIRUI_PAID_API_KEY"):
    log.info("MAIRUI_PAID_API_KEY 已加载 (付费版)")
elif MAIRUI_API_KEY:
    log.info("MAIRUI_FREE_API_KEY 已加载 (免费试用版)")
else:
    log.warning("未设置 MAIRUI_PAID_API_KEY / MAIRUI_FREE_API_KEY 环境变量")

_mr = None
_mr_lock = threading.Lock()


# ── 麦蕊 429 熔断退避 ──
# 官方限流: 同一证书在 60s 滑动窗口内最多允许 2 个不同来源 IP, 超出返回 429
# (错误码 103, 与日额度无关 —— 白金版日额度"无限")。本机同时存在 Xray 隧道与
# WLAN 两条默认路由, 同一证书的请求会从不同出口 IP 发出, 因此极易命中。
# 命中后进程内全局退避, 窗口内不再发 HTTP, 直接走既有回退链。
MAIRUI_BACKOFF_SEC = float(os.environ.get("MAIRUI_BACKOFF_SEC", "60"))
_mr_backoff_until = 0.0
_mr_backoff_lock = threading.Lock()


class MairuiBackoff(RuntimeError):
    """429 退避窗口内主动跳过 (未发 HTTP)。"""


def _mr_backoff_remaining():
    """退避剩余秒数; 0 表示可正常请求。"""
    return max(0.0, _mr_backoff_until - time.time())


def _mr_retry_after_sec(e):
    """尽力取 Retry-After: requests 异常在 .response.headers, urllib 在 .headers。"""
    headers = getattr(getattr(e, "response", None), "headers", None) or getattr(e, "headers", None)
    try:
        ra = str(headers.get("Retry-After", "")).strip() if headers else ""
    except Exception:
        return None
    return float(ra) if ra.isdigit() else None


def _mr_is_429(e):
    """只认状态码, 不用子串匹配 (000429.SZ 这类代码会误伤)。"""
    code = getattr(e, "status_code", None)
    if code is None:
        code = getattr(e, "code", None)          # urllib.error.HTTPError
    return code == 429


def _mr_note_429(e, detail=""):
    """记录 429 并开启进程级退避窗口。

    detail 是"这次请求打的哪只票/哪个接口", 只用于告警文案 —— 由调用方保证不含证书
    key (SDK 路径给方法名+标的, 直连路径给去掉末段的 URL)。
    """
    global _mr_backoff_until
    sec = max(1.0, _mr_retry_after_sec(e) or MAIRUI_BACKOFF_SEC)
    with _mr_backoff_lock:
        _mr_backoff_until = max(_mr_backoff_until, time.time() + sec)
    perf.bump("mr_429")
    payload = getattr(e, "payload", None)
    detail_txt = f" payload={redact_message(payload)}" if payload is not None else ""
    log.warning(f"麦蕊触发 429 限流, 退避 {sec:.0f}s (窗口内不再请求, 走回退){detail_txt}")
    # 退避窗口内的后续 429 会被当日闸门挡下 (每源每天最多一条); 别占着退避锁推送
    source_alert.notify("mairui", "429 限流退避", detail=detail, cooldown_sec=sec)


_MR_SYMBOL_RE = re.compile(r"^[0-9A-Za-z.]{2,12}$")


def _mr_call_detail(name, args):
    """SDK 调用的告警上下文: 方法名 + (看起来像标的的)第一个位置参数。

    只认"纯代码"形态的字符串, 避免把 URL/dict/带 key 的串照抄进通知。
    """
    label = f"{name}()" if name else "SDK 调用"
    if args and isinstance(args[0], str) and _MR_SYMBOL_RE.match(args[0]):
        label += f" {args[0]}"
    return label


def _mr_url_detail(url):
    """直连 URL 的告警上下文: 去掉最后一段(证书 key), 例如 .../hszbl/fsjy/600519.SH。"""
    base = str(url).split("?", 1)[0].rstrip("/")
    return base.rsplit("/", 1)[0] if "/" in base else base


class _MairuiClient:
    """mairui Client 代理: 所有 SDK 调用统一受 429 熔断退避约束。

    __getattr__ 透传 Client 的公开方法; 调用前检查退避窗口 (命中则抛
    MairuiBackoff, 不发 HTTP), 调用后识别 429 开启退避并原样抛出,
    使各调用点既有的 except → 回退语义保持不变。
    """

    def __init__(self, client):
        self._client = client

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def _guarded(*args, **kwargs):
            left = _mr_backoff_remaining()
            if left > 0:
                # 退避窗口内主动跳过 (未发 HTTP): 单独计数, 与 429 本身区分
                perf.bump("mr_backoff_skip")
                raise MairuiBackoff(f"麦蕊 429 退避中, 剩余 {left:.0f}s")
            try:
                return attr(*args, **kwargs)
            except Exception as e:
                if _mr_is_429(e):
                    _mr_note_429(e, detail=_mr_call_detail(name, args))
                raise

        return _guarded


def _mr_urlopen_json(url, timeout=8):
    """直接 HTTP 调麦蕊 (SDK 未封装接口), 同样受 429 熔断退避约束。"""
    left = _mr_backoff_remaining()
    if left > 0:
        raise MairuiBackoff(f"麦蕊 429 退避中, 剩余 {left:.0f}s")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            _mr_note_429(e, detail=_mr_url_detail(url))
        raise


def get_mr():
    global _mr
    if _mr is None:
        with _mr_lock:
            if _mr is None:
                from mairui import Client
                _mr = _MairuiClient(Client(licence=MAIRUI_API_KEY, timeout=MAIRUI_TIMEOUT))
    return _mr


# ── 静态列表缓存 (指数/股票/港美股: 内存 + 磁盘, 24h TTL, 用到时刷新) ──
# 静态信息变化缓慢, 一天一更新即可。内存/磁盘有旧版就立即返回, 过期后台刷新。
# 请求路径用 nonblocking=True: 无旧版也只启动后台刷新, 不等待全市场名称列表。
# 刷新失败保留旧数据并退避 STATIC_LIST_RETRY_DELAY, 避免每个请求都阻塞重试。
STATIC_LIST_TTL = 24 * 3600
STATIC_LIST_RETRY_DELAY = 300.0


class _StaticListCache:
    """静态列表的 内存+磁盘 缓存 (24h TTL, 旧版可用时后台刷新)。

    fetcher() 返回非空 list 且通过可选完整性检查才落盘；部分结果仅供冷启动临时使用。
    磁盘格式 {"rows": [...], "ts": ...}, 原子写 (临时文件 + replace)。
    读侧直接读取快照引用; 写侧独立串行刷新, 完成后一次替换快照。
    """

    def __init__(self, name, path, fetcher, ttl=STATIC_LIST_TTL,
                 retry_delay=STATIC_LIST_RETRY_DELAY, *, is_complete=None):
        self.name = name
        self.path = path
        self.fetcher = fetcher
        self.is_complete = is_complete
        self.ttl = ttl
        self.retry_delay = retry_delay
        self._lock = threading.Lock()          # 仅发布快照; 不做网络/磁盘 I/O
        self._refresh_lock = threading.Lock()  # 写侧 single-flight; 读侧不等待
        self._snapshot = (None, 0.0)           # rows + ts 一次替换, 读取同一版本
        self._fail_at = 0.0

    @property
    def ts(self):
        """当前内存数据的时间戳 (0 = 无可用数据)。"""
        return self._snapshot[1]

    def _read_disk(self):
        """读磁盘缓存, 返回 (rows, ts); 失败/无则 (None, 0)。"""
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("rows"):
                    if self.is_complete and not self.is_complete(raw["rows"]):
                        return raw["rows"], 0  # 旧版可能把部分目录作为 24 小时完整缓存落盘
                    return raw["rows"], raw.get("ts", 0)
        except Exception as e:
            log.warning(f"读取{self.name}缓存失败: {redact_message(e)}")
        return None, 0

    def _write_disk(self, rows, ts):
        """原子写磁盘 (临时文件 + replace)。"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"rows": rows, "ts": ts}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self.path)
        except Exception as e:
            log.warning(f"写入{self.name}缓存失败: {redact_message(e)}")

    def _cached(self):
        """内存/磁盘里的旧值 (不联网): 内存优先, 其次磁盘。"""
        snapshot = self._snapshot
        if snapshot[0] is not None:
            return snapshot
        # 冷启动可独立读取原子落盘的旧目录, 不等另一个读盘线程, 也不能把
        # “正在加载”当成“没有目录”; 后者会让指数被误路由成股票并触发多余联网。
        rows, ts = self._read_disk()
        if rows:
            with self._lock:
                # 慢读盘不能覆盖已经发布的新版本。
                if self._snapshot[0] is None:
                    self._snapshot = (rows, ts)
        return self._snapshot

    def get(self, nonblocking=False):
        """取静态列表; 有旧版时立即返回, nonblocking 时冷启动也不等待。"""
        return self.get_snapshot(nonblocking=nonblocking)[0] or []

    def get_snapshot(self, nonblocking=False):
        """读侧不获取刷新锁; rows 与版本时间戳来自同一个快照。"""
        rows, ts = self._cached()
        if rows and ts and time.time() - ts < self.ttl:
            return rows, ts

        # 旧目录仍可用于搜索；刷新决不能卡在用户请求上。
        if rows or nonblocking:
            self._schedule_refresh()
            return rows, ts

        self._refresh()
        return self._snapshot

    def _schedule_refresh(self):
        rows, ts = self._snapshot
        now = time.time()
        if (rows and ts and now - ts < self.ttl) or (self._fail_at and now - self._fail_at < self.retry_delay):
            return
        if not self._refresh_lock.acquire(blocking=False):
            return
        try:
            threading.Thread(target=self._refresh_in_background, daemon=True).start()
        except Exception as e:
            self._refresh_lock.release()
            log.warning(f"启动{self.name}后台刷新失败: {redact_message(e)}")

    def _refresh_in_background(self):
        try:
            self._refresh_locked()
        finally:
            self._refresh_lock.release()

    def _refresh(self):
        """Refresh synchronously only when no usable cache exists."""
        with self._refresh_lock:
            return self._refresh_locked()

    def _refresh_locked(self):
        """写侧串行取数/落盘; 网络与磁盘慢操作不持快照发布锁。"""
        rows, ts = self._cached()
        now = time.time()
        if rows and ts and now - ts < self.ttl:
            return rows
        if self._fail_at and now - self._fail_at < self.retry_delay:
            return rows or []
        try:
            fresh = self.fetcher()
        except Exception as e:
            log.warning(f"刷新{self.name}失败: {redact_message(e)}")
            fresh = None
        if not fresh or (self.is_complete and not self.is_complete(fresh)):
            self._fail_at = time.time()
            if fresh and not rows:
                # 一侧上游不可用时，冷启动仍能搜索另一侧。版本 0 使退避后可立即刷新。
                with self._lock:
                    self._snapshot = (fresh, 0.0)
            return self._snapshot[0] or []
        ts = time.time()
        self._write_disk(fresh, ts)
        with self._lock:
            self._snapshot = (fresh, ts)
            self._fail_at = 0.0
        log.info(f"已加载{self.name}: {len(fresh)} 条")
        return fresh


# ── 麦蕊额度查询 (抓官方证书查询页, 麦蕊无额度 API) ──
_quota_cache = {"data": None, "ts": 0.0}
_quota_cache_lock = threading.Lock()
_QUOTA_CACHE_TTL = 120.0


def _fetch_mairui_quota():
    """抓取 mairui.club/licenceinfo 证书查询页并解析今日额度。

    麦蕊无查询额度的 API/SDK 方法, 只能抓官网页面 (服务端渲染, 额度内联在 HTML)。
    返回 {ok, version, today_used, today_remaining, total_used, total_remaining, expiry},
    失败返回 {"ok": False, "error": ...}。成功结果带 120s 内存缓存, 避免每次页面刷新都打官网。
    """
    now = time.time()
    with _quota_cache_lock:
        if _quota_cache["data"] is not None and now - _quota_cache["ts"] < _QUOTA_CACHE_TTL:
            return _quota_cache["data"]

    if not MAIRUI_API_KEY:
        return {"ok": False, "error": "未配置 MAIRUI_PAID_API_KEY / MAIRUI_FREE_API_KEY"}

    url = "https://mairui.club/licenceinfo?lid=" + MAIRUI_API_KEY
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", "ignore")
    except Exception as e:
        log.warning("查询额度失败: %s", _sanitize_error(e))
        return {"ok": False, "error": "查询额度失败，请稍后重试"}

    # 表格结构: <td>版本</td><td class="licence-code">KEY</td><td>今日已用|剩余</td><td>总已用|剩余</td><td>有效期</td>
    m = re.search(
        r'<td>([^<]*)</td>\s*<td class="licence-code">[^<]*</td>\s*<td>([^<]*)</td>\s*<td>([^<]*)</td>\s*<td>([^<]*)</td>',
        html,
        re.S,
    )
    if not m:
        return {"ok": False, "error": "额度页结构解析失败"}

    version = m.group(1).strip()
    expiry = m.group(4).strip()

    def _split(s):
        parts = [x.strip() for x in s.split("|")]
        return parts[0] if len(parts) > 0 else "", parts[1] if len(parts) > 1 else ""

    def _int_or_none(s):
        try:
            return int(s)
        except (ValueError, TypeError):
            return None

    today_used, today_remaining = _split(m.group(2).strip())
    total_used, total_remaining = _split(m.group(3).strip())

    data = {
        "ok": True,
        "version": version,
        "today_used": _int_or_none(today_used),
        "today_remaining": _int_or_none(today_remaining),
        "total_used": _int_or_none(total_used),
        "total_remaining": total_remaining,   # 可能为 "无限"
        "expiry": expiry,
    }
    with _quota_cache_lock:
        _quota_cache["data"] = data
        _quota_cache["ts"] = now
    return data


# ── 指数集合 + 名称映射 (派生缓存, 底层为 24h 磁盘缓存) ──
_index_symbols = None      # 派生: 指数 symbol 集合 (None = 尚未派生)
_index_names = {}          # 派生: symbol → 指数名称
_index_derived_ts = None   # 派生自哪一版列表 (_index_cache.ts)
_index_lock = threading.Lock()
_name_map = None
_name_map_ts = 0.0     # _name_map 构建时的股票列表时间戳, 跟随列表刷新重建
_name_map_lock = threading.Lock()

INDEX_LIST_FILE = SCRIPT_DIR / ".cache" / "index_list.json"


def _fetch_index_list():
    rows = []
    try:
        rows.extend(get_mr().index_list() or [])
    except Exception as e:
        log.warning("麦蕊指数列表失败，继续尝试 akshare 港股指数: %s", _sanitize_error(e))
    try:
        import akshare as ak
        df = _fetch_akshare_with_retry("港股指数", ak.index_hk_spot_em)
        for code, name in df[["代码", "名称"]].dropna().itertuples(index=False, name=None):
            code = str(code).strip()
            name = str(name).strip()
            if code and name:
                rows.append({"dm": f"{code}.HK", "mc": name})
    except Exception as e:
        log.warning("akshare 港股指数列表失败: %s", _sanitize_error(e))
    return rows


def _index_list_complete(rows):
    """沪深和港股目录独立返回；任一侧缺失都不能覆盖旧的完整快照。"""
    markets = {str(row.get("dm", "")).upper().rpartition(".")[2]
               for row in rows if isinstance(row, dict) and row.get("mc")}
    return "HK" in markets and bool(markets & {"SH", "SZ"})


_index_cache = _StaticListCache("指数列表", INDEX_LIST_FILE, _fetch_index_list,
                                is_complete=_index_list_complete)


def _index_rows_to_cache(rows):
    """rows → (symbols, names); 无有效行返回 (None, None)。"""
    symbols, names = set(), {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("dm", "")).strip().upper()
        name = str(r.get("mc", "")).strip()
        if sym:
            symbols.add(sym)
            if name:
                names[sym] = name
    return (symbols, names) if symbols else (None, None)


def _index_rows_to_symbols(rows):
    """名称映射尚未派生时, 仅凭原始目录判断类别, 不等待名称构建锁。"""
    symbols = set()
    for row in rows or []:
        if isinstance(row, dict):
            symbol = str(row.get("dm", "")).strip().upper()
            if symbol:
                symbols.add(symbol)
    return symbols


def _load_index_cache(nonblocking=False):
    """沪深指数列表 (symbol 集合 + symbol→名称)。

    底层 _index_cache 是 24h 磁盘缓存: 正常重启零联网, 过期返回旧版并后台刷新。
    派生结果按缓存版本 (_index_cache.ts) 记忆, _is_index_symbol 热路径零开销。
    返回空集合 = 未知 (既不能确认是指数, 也不能确认不是); 空集合不固化 ——
    固化会让进程内所有指数都被当股票路由 (index_history → stock_history)。
    """
    global _index_symbols, _index_names, _index_derived_ts
    # 请求路径只需要一个尽力而为的指数判断；冷启动无磁盘缓存时不要同步等待
    # AkShare 港股指数重试（可能几十秒），改为后台刷新。
    rows, ts = _index_cache.get_snapshot(nonblocking=nonblocking)
    if rows and (_index_derived_ts is None or ts > _index_derived_ts):
        if _index_lock.acquire(blocking=False):
            try:
                if _index_derived_ts is not None and ts <= _index_derived_ts:
                    return _index_symbols if _index_symbols is not None else set()
                symbols, names = _index_rows_to_cache(rows)
                if symbols:
                    _index_symbols, _index_names = symbols, names
                _index_derived_ts = ts
            finally:
                _index_lock.release()
    if _index_symbols is None and rows:
        # 已有目录但首次名称派生正在进行: 类别判断可直接用代码集合, 名称先回落代码。
        return _index_rows_to_symbols(rows)
    return _index_symbols if _index_symbols is not None else set()


def _is_index_symbol(symbol):
    """判断 symbol 是否为沪深指数 (如 000001.SH 上证指数)"""
    return symbol in _load_index_cache(nonblocking=True)


def _lookup_name(symbol):
    """查标的名称: 指数 → 股票/ETF 列表。找不到返回 symbol 本身。

    名称映射跟随股票列表的 24h 刷新重建 (比较时间戳), 否则新股上市、
    更名、ST 戴帽/摘帽永远反映不到 quote 与 kline 的 name。
    """
    if _is_index_symbol(symbol):
        return _index_names.get(symbol, symbol)
    global _name_map, _name_map_ts
    # 名称只是行情的附加信息: 冷启动也不能在名称映射锁内同步拉全市场列表。
    # 每次读缓存版本, 使后台刷新完成后无需等搜索/预热便能显示新名称。
    stocks, ts = _stock_cache.get_snapshot(nonblocking=True)
    if stocks and (_name_map is None or ts > _name_map_ts):
        if _name_map_lock.acquire(blocking=False):
            try:
                if _name_map is None or ts > _name_map_ts:
                    _name_map = {s["symbol"]: s["name"] for s in stocks}
                    _name_map_ts = ts
            finally:
                _name_map_lock.release()
    return (_name_map or {}).get(symbol, symbol)


# ── 指标计算 ──
from indicators import compute_all_indicators, _safe_list, force_index

import market_hours

# ── 交易记录 ──
import trades


# ── 磁盘缓存 ──
CACHE_DIR = SCRIPT_DIR / ".cache" / "klines"
CACHE_MAX_MB = 50


class DiskCache:
    """K线数据磁盘缓存 (JSON.gz, TTL + 总大小限制)"""

    def __init__(self):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _key(self, symbol, period, count, adjust="forward", chain_tag=""):
        tag = kline_source.adjust_tag(adjust)
        suffix = f"_{chain_tag}" if chain_tag else ""
        name = f"{symbol}_{period}_{count}_{tag}{suffix}.json.gz"
        base = os.path.realpath(CACHE_DIR)
        fp = os.path.realpath(os.path.join(base, name))
        if not fp.startswith(base + os.sep):
            raise ValueError("invalid cache key")
        return Path(fp)

    def mtime(self, symbol, period, count, adjust="forward", chain_tag=""):
        """缓存文件的写入时间 (epoch 秒); 没有文件时返回 None。"""
        fp = self._key(symbol, period, count, adjust, chain_tag)
        try:
            return fp.stat().st_mtime
        except OSError:
            return None

    def get(self, symbol, period, count, ttl_seconds, adjust="forward", chain_tag=""):
        fp = self._key(symbol, period, count, adjust, chain_tag)
        try:
            mtime = fp.stat().st_mtime
        except OSError:
            return None
        if time.time() - mtime > ttl_seconds:
            return None
        try:
            with gzip.open(fp, "rt", encoding="utf-8") as f:
                payload = json.load(f)
            if adjust == kline_source.ADJUST_HFQ and "bars_asof" not in payload:
                # 旧缓存没有记录取样时刻，只能用文件写入时间近似。
                written = dt_mod.datetime.fromtimestamp(mtime, tz=dt_mod.timezone(dt_mod.timedelta(hours=8)))
                payload["bars_asof"] = str(written.replace(tzinfo=None))
            if period == "1d":
                # 旧缓存也按实际写入日期校验，防止跨日遗漏被剥离的昨日 bar。
                written_day = payload.get("generated_date") or dt_mod.datetime.fromtimestamp(
                    mtime, tz=dt_mod.timezone(dt_mod.timedelta(hours=8))).date().isoformat()
                if written_day != market_hours.now().date().isoformat():
                    return None
            elif period in MINUTE_PERIODS and _symbol_market(symbol) == "cn":
                # 午休/收盘后的第一次读取要拿到完成柱，开盘也不能复用盘前结果。
                now = market_hours.now()
                written = dt_mod.datetime.fromtimestamp(mtime, tz=dt_mod.timezone(dt_mod.timedelta(hours=8)))
                written_day = payload.get("generated_date") or written.date().isoformat()
                written_phase = payload.get("generated_phase") or market_hours.minute_chart_phase(written)
                if written_day != now.date().isoformat() or written_phase != market_hours.minute_chart_phase(now):
                    return None
            return payload
        except Exception:
            return None

    def set(self, symbol, period, count, data, adjust="forward", chain_tag=""):
        fp = self._key(symbol, period, count, adjust, chain_tag)
        # 原子写: 先写唯一临时文件再 replace, 避免并发写/崩溃留下截断的 .json.gz
        tmp = fp.with_name(fp.name + f".tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
        try:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, cls=NumpyEncoder)
            os.replace(tmp, fp)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def cleanup(self):
        """删除过期文件和超出配额的最旧文件; 顺带清理原子写残留的 .tmp-* 文件"""
        now = time.time()
        files = sorted(CACHE_DIR.glob("*.json.gz"), key=lambda f: f.stat().st_mtime)
        total_size = 0
        kept = []
        for fp in files:
            size = fp.stat().st_size
            age = now - fp.stat().st_mtime
            if age > 86400:  # 超过24小时直接删
                fp.unlink(missing_ok=True)
                continue
            kept.append((fp, size))
            total_size += size
        # 超配额删最旧
        max_bytes = CACHE_MAX_MB * 1024 * 1024
        for fp, size in kept:
            if total_size <= max_bytes:
                break
            fp.unlink(missing_ok=True)
            total_size -= size
        # 原子写中断留下的 .tmp-* 文件: 超过 1h 视为残留
        for fp in CACHE_DIR.glob("*.tmp-*"):
            try:
                if now - fp.stat().st_mtime > 3600:
                    fp.unlink(missing_ok=True)
            except OSError:
                pass


def cleanup_cache_tmp_dirs(max_age_sec=86400):
    """清理 .cache 根下历史遗留的空 tmp 目录 (>max_age_sec), 不触碰其他文件。"""
    root = SCRIPT_DIR / ".cache"
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    now = time.time()
    removed = 0
    for p in entries:
        if not p.name.startswith("tmp") or not p.is_dir():
            continue
        try:
            if now - p.stat().st_mtime < max_age_sec or any(p.iterdir()):
                continue
            p.rmdir()
            removed += 1
        except OSError:
            continue
    if removed:
        log.info(f"清理 .cache 临时目录残留 {removed} 项")
    return removed


_disk_cache = DiskCache()


# ── 内存缓存 ──
class TTLCache:
    """简单的 TTL 内存缓存 (基于 OrderedDict 的 LRU 淘汰)"""

    def __init__(self, ttl_seconds=60, max_entries=500):
        from collections import OrderedDict
        self._cache = OrderedDict()
        self._ttl = ttl_seconds
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()

    def __len__(self):
        with self._lock:
            return len(self._cache)

    def _purge_expired_locked(self, now):
        stale = [k for k, entry in self._cache.items() if now - entry["time"] >= self._ttl]
        for k in stale:
            del self._cache[k]

    def purge_expired(self, now=None):
        """删掉已过期、但还没被 get 碰到的条目。"""
        now = time.time() if now is None else now
        with self._lock:
            self._purge_expired_locked(now)

    def get(self, key):
        with self._lock:
            entry = self._cache.get(key)
            if entry and time.time() - entry["time"] < self._ttl:
                # 移到末尾 (LRU)
                self._cache.move_to_end(key)
                return entry["data"]
            if entry:
                # 过期删除
                del self._cache[key]
        return None

    def set(self, key, data, fetched_at=None):
        at = time.time() if fetched_at is None else fetched_at
        with self._lock:
            self._purge_expired_locked(at)
            # 如果已存在, 更新并移到末尾
            if key in self._cache:
                self._cache[key] = {"data": data, "time": at}
                self._cache.move_to_end(key)
                return
            # 超过上限: 淘汰最旧的 (OrderedDict popitem(last=False))
            while len(self._cache) >= self._max_entries:
                try:
                    self._cache.popitem(last=False)
                except KeyError:
                    break
            self._cache[key] = {"data": data, "time": at}

    def clear(self):
        with self._lock:
            self._cache.clear()


# 分钟 K 线 (AlphaFeed 原生周期; 不做 3m 合成)
MINUTE_PERIODS = frozenset({"1m", "5m", "15m", "30m", "60m"})
# 与主页同步：30 分钟取 70 个 A 股交易日，每天 8 根。
MINUTE_COUNTS = {"1m": 1200, "5m": 480, "15m": 320, "30m": 560, "60m": 1000}

# 日K 磁盘缓存 TTL (秒, 盘中/盘后)。历史序列盘中不变, 且当日 bar 每次都由实时
# 快照重新拼 (_strip_today_bar_df → _maybe_append_today_bar), 故可远长于分钟线:
# 冷命中才需要走完整数据源链 (含不可靠的 akshare 兜底), 是切换标的忽快忽慢的主因。
# 唯一残留窗口: 除权日 qfq 历史会整体重算, TTL 内可能短暂不连续 —— 这也是不取更
# 长值的原因。市值: 冷命中率 vs 除权日误差窗口。
KLINE_DISK_TTL_SEC = float(os.environ.get("KLINE_DISK_TTL_SEC", "300"))
KLINE_DISK_TTL_OFF_SEC = float(os.environ.get("KLINE_DISK_TTL_OFF_SEC", "1800"))

# 缓存: 日K 120s, 分钟K 60s, 周/月K 300s。条目是完整 API 响应 (约千根 bar),
# 上限必须小 —— 500 条在 1GB 机器上就能到几百 MB。快照缓存条目很小, 仍用 500。
_KLINE_MEM_MAX = max(1, int(os.environ.get("KLINE_MEM_CACHE_MAX", "30")))
kline_cache = TTLCache(ttl_seconds=120, max_entries=_KLINE_MEM_MAX)
kline_cache_minute = TTLCache(ttl_seconds=60, max_entries=_KLINE_MEM_MAX)
kline_cache_long = TTLCache(ttl_seconds=300, max_entries=_KLINE_MEM_MAX)
# Shared across page connections; 60/min package, reserve 1/5 for other work.
from live_budget import PacedBudget
QUOTE_RATE_PER_MIN = 48
_quote_budget = PacedBudget(QUOTE_RATE_PER_MIN, shared=af_limits.shared_endpoint_budget(
    "quotes_symbol", allocation="web", rate=QUOTE_RATE_PER_MIN))
# 麦蕊快照回退预算: AF 未配置/故障时兜底路径也要限速, 否则 1.25s 轮询会把
# 免费/低套餐额度 (甚至 500/day) 在几分钟内打光, 只剩被动的 429 退避。
# 计数粒度 = 麦蕊 HTTP 调用次数 (指数/ETF 单只 1 次, 股票批量 20 只 1 次)。
MR_QUOTE_RATE_PER_MIN = max(1, int(os.environ.get("MR_QUOTE_RATE_PER_MIN", "20")))
_mr_quote_budget = PacedBudget(MR_QUOTE_RATE_PER_MIN)
# 日内走势接口 (分时取数) 预算: 60/min 按 90% 折算 = 54/min, 与「分钟K批量 30/min」
# 互相独立。按 af_limits 折算而不是吃满额度, 留 10% 给网页/监控链路; 桶空时本次
# 直接走原接口 (分钟K批量), 不熔断。
_intraday_budget = PacedBudget(af_limits.bucket_rate("intraday_symbol"),
                              shared=af_limits.shared_endpoint_budget("intraday_symbol"))
_quote_fetch_lock = threading.Lock()
_quote_fetch_condition = threading.Condition()
_quote_fetch_inflight = False
_quote_fetch_symbols: set[str] = set()
_quote_interest_lock = threading.Lock()
_quote_interests = {}
_quote_cursor = 0
quote_cache = TTLCache(ttl_seconds=1.25)
# 盘后"最后快照": quote_cache 只有 1.25s, 页面跳转必然过期, 且盘后撞上预算/抓取锁
# 时只回退已过期缓存会返回 {}。这里另存一份长 TTL 快照, 盘后页面加载直接命中,
# 不再发上游、也不再忽快忽慢。TTL 必须覆盖整个非交易时段 (过期即删), 故默认 12h;
# 盘中会被持续覆盖, 长 TTL 无副作用。读取一律由 is_live() 门控 —— 集合竞价期
# 必须走实时路径, 否则这份 12h 快照会命中并顶掉竞价撮合价。
QUOTE_SNAPSHOT_TTL_SEC = int(float(os.environ.get("QUOTE_SNAPSHOT_TTL_SEC", "43200")))
quote_snapshot_cache = TTLCache(ttl_seconds=QUOTE_SNAPSHOT_TTL_SEC)


def register_quote_interest(token, symbols):
    with _quote_interest_lock:
        _quote_interests[token] = tuple(symbols)


def unregister_quote_interest(token):
    with _quote_interest_lock:
        _quote_interests.pop(token, None)


class _QuoteResult(dict):
    """Budget deferral is not an upstream failure: do not fan out to backup APIs."""
    def __init__(self):
        super().__init__()
        self.deferred = set()


# ── 质押数据缓存 ──
# 全市场质押数据由 akshare.stock_gpzy_pledge_ratio_em 一次性批量返回, 无需逐股拉取。
# 磁盘缓存命名: .cache/pledge_ratio_YYYYMMDD.json.gz (日期=数据对应交易日, 一眼可辨)。
PLEDGE_FILE_PREFIX = "pledge_ratio_"
PLEDGE_TTL = 24 * 3600      # 每日收盘后更新一次, 24h 作为保鲜兜底
PLEDGE_KEEP_FILES = 7       # 磁盘只保留最近 7 个质押缓存文件

_pledge_cache = None        # {code: {ratio, shares, market_value, count}}
_pledge_ts = 0              # 内存缓存最近成功校验时间 (epoch)
_pledge_date = None         # 内存缓存对应的数据交易日 YYYYMMDD
_pledge_lock = threading.Lock()
_refreshing_pledge = False  # 后台刷新是否进行中 (stale-while-revalidate)
_pledge_last_attempt = None


def _pledge_file_path(date_str):
    return SCRIPT_DIR / ".cache" / f"{PLEDGE_FILE_PREFIX}{date_str}.json.gz"


def _fetch_pledge():
    """从 akshare 拉取全市场质押数据, 返回 (date_str, pledge); 失败返回 (None, None)"""
    import akshare as ak
    from datetime import timedelta
    # 必须用北京墙钟: date.today() 在 UTC 容器上北京时间 0-8 点仍是"昨天",
    # 会晚 8 小时发现新数据、兜底日期也标错。
    today = market_hours.now().date()
    df = None
    got_date = None
    # 收盘后数据有延迟, 回溯最近 5 天找最新有数据的交易日
    for offset in range(5):
        d = (today - timedelta(days=offset)).strftime("%Y%m%d")
        try:
            df = ak.stock_gpzy_pledge_ratio_em(date=d)
            if df is not None and len(df) > 0:
                got_date = d
                break
        except Exception:
            continue
    if df is None:
        try:
            df = ak.stock_gpzy_pledge_ratio_em()
            got_date = today.strftime("%Y%m%d")
        except Exception:
            pass
    if df is None or len(df) == 0:
        return None, None
    pledge = {}
    for _, r in df.iterrows():
        code = str(r["股票代码"]).strip()
        if not code:
            continue
        pledge[code] = {
            "ratio": float(r.get("质押比例", 0) or 0),
            "shares": float(r.get("质押股数", 0) or 0),
            "market_value": float(r.get("质押市值", 0) or 0),
            "count": int(r.get("质押笔数", 0) or 0),
        }
    return got_date, pledge


def _pledge_from_disk():
    """读最新磁盘质押缓存, 返回 (date, pledge, ts); 无/失败返回 (None, None, 0)"""
    try:
        files = sorted(SCRIPT_DIR.joinpath(".cache").glob(f"{PLEDGE_FILE_PREFIX}*.json.gz"),
                       reverse=True)
        if not files:
            return None, None, 0
        fp = files[0]
        with gzip.open(fp, "rt", encoding="utf-8") as f:
            data = json.load(f)
        pledge = data.get("pledge")
        if not pledge:
            return None, None, 0
        return data.get("date"), pledge, data.get("ts", fp.stat().st_mtime)
    except Exception as e:
        log.warning(f"读取质押缓存失败: {e}")
    return None, None, 0


def _pledge_to_disk(date_str, pledge):
    """原子写入质押缓存 (gzip 临时文件 + replace), 并清理过期历史文件"""
    try:
        fp = _pledge_file_path(date_str)
        fp.parent.mkdir(parents=True, exist_ok=True)
        tmp = fp.with_name(fp.name + ".tmp")
        payload = {"date": date_str, "ts": time.time(), "count": len(pledge),
                   "pledge": pledge}
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        tmp.replace(fp)
        # 仅保留最近 N 个 (按文件名日期倒序), 更早的删除
        all_files = sorted(fp.parent.glob(f"{PLEDGE_FILE_PREFIX}*.json.gz"), reverse=True)
        for old in all_files[PLEDGE_KEEP_FILES:]:
            try:
                old.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception as e:
        log.warning(f"写入质押缓存失败: {e}")


def _refresh_pledge_async(*, on_read=False):
    """后台异步刷新质押数据 (stale-while-revalidate), 同一时刻只跑一个

    拉取失败时保留旧缓存；日期未更新时只推进最近校验时间。
    """
    global _refreshing_pledge, _pledge_last_attempt, _pledge_cache, _pledge_ts, _pledge_date
    with _pledge_lock:
        now = time.monotonic()
        if _refreshing_pledge or (on_read and _pledge_last_attempt is not None and now - _pledge_last_attempt < 60):
            return
        _pledge_last_attempt = now
        _refreshing_pledge = True

    def _worker():
        global _refreshing_pledge, _pledge_cache, _pledge_ts, _pledge_date
        try:
            import memguard
            memguard.log_rss(log, "质押刷新开始")
        except Exception:
            pass
        try:
            if not _pledge_cache:
                cached_date, cached, cached_ts = _pledge_from_disk()
                if cached:
                    with _pledge_lock:
                        if not _pledge_cache:
                            _pledge_cache, _pledge_ts, _pledge_date = cached, cached_ts, cached_date
                    if on_read and time.time() - cached_ts < PLEDGE_TTL:
                        return
            date_str, pledge = _fetch_pledge()
            if not pledge:
                log.warning("质押数据刷新失败: 未获取到数据, 保留旧缓存")
                return
            # 非交易日或当天数据尚未更新: 拉到的仍是旧日期, 跳过重复写入
            if _pledge_date and date_str == _pledge_date:
                with _pledge_lock:
                    _pledge_ts = time.time()
                log.info(f"质押数据已是 {date_str} 最新, 跳过写入")
                return
            _pledge_to_disk(date_str, pledge)
            with _pledge_lock:
                _pledge_cache = pledge
                _pledge_ts = time.time()
                _pledge_date = date_str
            log.info(f"质押数据刷新完成: {date_str} 共 {len(pledge)} 条")
            try:
                import memguard
                memguard.log_rss(log, "质押刷新结束")
            except Exception:
                pass
        except Exception as e:
            log.warning(f"质押数据刷新失败: {e}, 保留旧缓存")
        finally:
            with _pledge_lock:
                _refreshing_pledge = False

    threading.Thread(target=_worker, daemon=True).start()


def _load_pledge(*, background_only=False):
    """加载全市场质押数据 (内存+磁盘双层缓存, stale-while-revalidate)

    有缓存绝不阻塞: 内存新鲜直接用, 过期返回旧值并后台刷新; 磁盘兜底。
    仅在无任何缓存 (首次运行) 时才同步拉取。每日 15:30 定时刷新保证新鲜。
    """
    global _pledge_cache, _pledge_ts, _pledge_date
    now = time.time()

    # 1) 内存缓存新鲜 → 直接返回
    if _pledge_cache is not None and now - _pledge_ts < PLEDGE_TTL:
        return _pledge_cache

    # 2) 内存有但过期 → 返回旧数据 + 后台刷新 (不阻塞)
    if _pledge_cache is not None:
        _refresh_pledge_async(on_read=True)
        return _pledge_cache

    if background_only:
        _refresh_pledge_async(on_read=True)
        return None

    # 3) 磁盘缓存 → 加载返回; 过期则后台刷新 (不阻塞)
    date_str, pledge, ts = _pledge_from_disk()
    if pledge:
        with _pledge_lock:
            if _pledge_cache is None:
                _pledge_cache = pledge
                _pledge_ts = ts or now
                _pledge_date = date_str
        if now - (ts or 0) < PLEDGE_TTL:
            return pledge
        _refresh_pledge_async(on_read=True)
        return pledge

    # 4) 无任何缓存 (首次运行) → 同步拉取, 加锁避免并发重复拉取
    with _pledge_lock:
        if _pledge_cache is not None:
            return _pledge_cache
        log.info("首次加载全市场质押数据...")
        date_str, pledge = _fetch_pledge()
        if pledge:
            _pledge_cache = pledge
            _pledge_ts = time.time()
            _pledge_date = date_str
            _pledge_to_disk(date_str, pledge)
            log.info(f"已加载 {date_str} {len(pledge)} 条质押数据")
        else:
            _pledge_cache = {}
            log.warning("质押数据加载失败 (无缓存可用), 等待定时重试")
        return _pledge_cache


def _next_schedule_delay(now=None):
    """计算距离下一个 15:30 的秒数 (now 可注入便于测试, 默认当前时间)"""
    from datetime import timedelta
    now = now or market_hours.now()
    target = now.replace(hour=15, minute=30, second=0, microsecond=0)
    if now >= target:
        target += timedelta(days=1)
    return max(1.0, (target - now).total_seconds())


def _pledge_scheduler():
    """每日 15:30 定时刷新全市场质押数据 (A股收盘 15:00 后 30 分钟)"""
    while True:
        try:
            time.sleep(_next_schedule_delay())
            _refresh_pledge_async()
        except Exception as e:
            log.warning(f"质押定时任务异常: {e}")
            time.sleep(60)


# ── ETF 溢价 ──

def _is_etf(symbol):
    """判断是否为场内基金 (ETF/LOF/封闭式; 代码前缀: 51, 58, 15, 16, 56, 11, 18等)"""
    if _symbol_market(symbol) != "cn":
        return False  # 港/美股不走 A 股代码前缀判定 (港股 11/15 开头会误判)
    code = symbol.split(".")[0]
    return code[:2] in ("51", "58", "15", "16", "56", "11", "18") or code.startswith("5")


# ETF 历史净值: akshare 调用原本无缓存无超时, 是 ETF 溢价慢的主因。净值日频
# 变化, 长 TTL 内存缓存即可; 失败不写缓存 (由 premium 的负缓存兜底)。
_ETF_NAV_TTL = float(os.environ.get("ETF_NAV_TTL", "21600"))
_ETF_NAV_MAX = max(1, int(os.environ.get("ETF_NAV_CACHE_MAX", "50")))
_etf_nav_cache = {}   # symbol -> (ts, df)
_etf_nav_lock = threading.Lock()
_etf_nav_inflight = {}  # symbol -> Event; 由调用线程持有，不另建无界工作线程


def _etf_nav_trim_locked(now):
    stale = [k for k, ent in _etf_nav_cache.items() if now - ent[0] >= _ETF_NAV_TTL]
    for k in stale:
        _etf_nav_cache.pop(k, None)
    while len(_etf_nav_cache) > _ETF_NAV_MAX:
        oldest = min(_etf_nav_cache, key=lambda k: _etf_nav_cache[k][0])
        _etf_nav_cache.pop(oldest, None)


def _fetch_etf_nav(symbol):
    """从 akshare 获取 ETF 历史净值 (单位净值), 长 TTL 内存缓存。"""
    now = time.time()
    with _etf_nav_lock:
        ent = _etf_nav_cache.get(symbol)
        if ent and now - ent[0] < _ETF_NAV_TTL:
            return ent[1]
        event = _etf_nav_inflight.get(symbol)
        owner = event is None
        if owner:
            event = threading.Event()
            _etf_nav_inflight[symbol] = event
    if not owner:
        if not event.wait(kline_source.SOURCE_TIMEOUT_SEC):
            raise TimeoutError("NAV fetch pending")
        with _etf_nav_lock:
            ent = _etf_nav_cache.get(symbol)
            return ent[1] if ent else None
    try:
        df = _fetch_etf_nav_uncached(symbol)
        if df is not None and len(df) > 0:
            with _etf_nav_lock:
                _etf_nav_cache[symbol] = (time.time(), df)
                _etf_nav_trim_locked(time.time())
        return df
    finally:
        with _etf_nav_lock:
            _etf_nav_inflight.pop(symbol, None)
            event.set()


def _fetch_etf_nav_uncached(symbol):
    """从 akshare 获取 ETF 历史净值 (单位净值)"""
    code = symbol.split(".")[0]
    try:
        import akshare as ak
        df = ak.fund_open_fund_info_em(symbol=code, indicator="单位净值走势")
        if df is None or len(df) == 0:
            return None
        df = df.rename(columns={"净值日期": "date", "单位净值": "nav"})
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.dropna(subset=["date"]).set_index("date").sort_index()
        return df[["nav"]]
    except Exception as e:
        log.warning(f"获取 {symbol} 净值失败: {e}")
        return None


# ── 数据获取 ──
def _fetch_fund_kline(symbol, period, count):
    """从麦蕊基金历史K线接口拉取 ETF K线 (SDK v1.2.0 无此方法, 直接 HTTP)。

    接口: GET /jj/lskx/{code}/{period}/{licence}  (jjhqdata#api-179)
    code 为 6 位数字(无 sh/sz 前缀), period=d/w/m, 字段 {t,d,o,h,l,c,v,a}。
    a 为成交额(基金接口固定 0)。接口不支持 lt 分页, 返回全量历史, 本地 tail 截取。
    返回标准化 DataFrame 或 None。
    """
    code = symbol.split(".")[0]
    mr_period = {"1d": "d", "1w": "w", "1M": "m"}.get(period, "d")
    url = f"https://api.mairuiapi.com/jj/lskx/{code}/{mr_period}/{MAIRUI_API_KEY}"
    try:
        rows = _mr_urlopen_json(url)
    except Exception as e:
        log.warning(f"麦蕊获取ETF K线失败 {symbol}: {redact_message(e)}")
        return None

    # dict = 错误响应, 空列表 = 无数据
    if not rows or isinstance(rows, dict):
        return None

    df = pd.DataFrame(rows)
    df = df.drop(columns=["d"], errors="ignore")  # d 与 t 同为日期, 保留 t
    df = df.rename(columns={
        "o": "open", "h": "high", "l": "low", "c": "close",
        "a": "amount", "v": "volume", "t": "trade_date",
    })
    df = _normalize(df)
    if df is not None and count:
        df = df.tail(count)
    if df is not None:
        # 基金接口不提供成交额 (a 恒为 0), 置 NaN → 前端显示 "—"
        df["amount"] = float("nan")
    return df


def _af_adjust(adj):
    """内部复权口径 → AlphaFeed API 词汇: hfq 即后复权 = backward。"""
    adj = kline_source.normalize_adjust(adj)
    return "backward" if adj == kline_source.ADJUST_HFQ else adj


def _prepare_intraday_frame(df, market, now):
    """按响应时刻裁掉午休期间提前出现的下午柱，保留同一时刻供外层校验。"""
    if market != "cn" or df is None or df.empty:
        return df
    df = kline_source.clip_cn_lunch(df, now)
    df.attrs["_intraday_asof"] = now
    return df


def _fetch_intraday_kline(symbol, period, count, adjust="forward"):
    """A 股开盘前优先取截至昨收的批量分钟 K，失败时尝试日内走势，其余时段反向回退。

    两个接口的差异 (2026-09-18 实测, 见 docs/alphafeed-limits.md 的日内走势实测一节;
    复跑: probe_feed.py --only-intraday):
      * intraday 只回当日、无 adjust 参数; 当日 qfq 与 raw 本就相同, 实测与
        `klines.batch(period, adjust=forward)` 重叠 240 根逐列差 0 —— 所以分时图
        口径不变, 换的是额度账本: intraday 60/min 与「分钟K批量 30/min」互相独立,
        盘中日内走势请求与分钟 K 线视图各用一份额度。
      * 权限被拒 (403 等) 记**该市场**当日熔断, 之后同一市场一律走原接口, 不反复重试;
        其余异常/空数据只本次回退 —— 开盘前、偶发超时不该把一整天都降级。
        (权限按市场分级: 实测本套餐 A股可日内走势、港/美股 403, 所以熔断按市场记,
        免得自选表里一只美股把 A股 的这条路径一起关掉。)

    **能力缺口要抛 SourceSkip, 不能返回 None**: 分时默认链只有这一个源, 返回 None 会被
    路由记成"源故障", 连记 3 次整源冷却 60s —— 而冷却与市场无关, 于是港/美股(403 是常态)
    或某个当日没数据的代码, 就能把 A股 的分时一起打成 404。判据: 上游**答了**(HTTP 200,
    哪怕 0 根) 或**明确没权限**, 都算能力缺口; 只有真出错/超时才返回 None 记故障。
    """
    market = _symbol_market(symbol)
    now = market_hours.now()
    previous_close = None
    if market == "cn" and market_hours.session_phase(now) in ("pre", "auction"):
        previous_close = market_hours.minute_chart_target(now)

    # 「上游答了」的两个标记: 只有答了(而不是抛错/超时)才说明"是没这个市场/没这根数据"
    answered = [False, False]
    batch_busy = None
    if previous_close is not None:
        # 上游可能提前返回今日首柱。限定到昨收，保留上一交易日完整分时。
        end_time = int(pd.Timestamp(previous_close, tz="Asia/Shanghai").timestamp() * 1000)
        try:
            out, answered[1] = _fetch_af_minute(
                symbol, period, count, adjust=adjust, min_bars=1, end_time=end_time)
            if kline_source._minute_fresh(out, symbol=symbol, period=period, intraday=True, now=now):
                return out
        except kline_source.SourceBusy as e:
            batch_busy = e

    denied = not af_intraday.available(symbol)
    if not denied:
        _take_af_market_kline_token(market)
        # 新增取数路径按 af_limits 折算取令牌 (90% × 60 = 54/min), 桶空则本次用原接口
        if _intraday_budget.try_acquire():
            try:
                af = get_af()
                df = af.klines.intraday(symbol, period=period, count=count,
                                        to_dataframe=True)
                answered[0] = True          # 上游答了 (可能是 0 根)
            except Exception as e:
                if af_intraday.is_permission_error(e):
                    af_intraday.note_denied(e, symbol)
                else:
                    log.warning(f"AlphaFeed 日内走势失败 {symbol} {period}: "
                                f"{redact_message(e)}")
                df = None
            if df is not None and len(df) > 0:
                out = _normalize(df, prefer_time=True, min_bars=1)
                # 请求可能跨过午休或复市，裁剪和新鲜度校验共用响应时刻。
                # 盘前限定昨收的查询仍按原请求时刻判断。
                checked_at = now if previous_close is not None else market_hours.now()
                if previous_close is None:
                    out = _prepare_intraday_frame(out, market, checked_at)
                if out is not None and kline_source._minute_fresh(
                        out, symbol=symbol, period=period, intraday=True, now=checked_at):
                    return out
                log.info("日内走势数据不足或已滞后 %s %s", symbol, period)
            else:
                log.info("日内走势无数据 %s %s", symbol, period)
        else:
            perf.bump("intraday_budget_skip")
    if previous_close is None:
        out, answered[1] = _fetch_af_minute(symbol, period, count, adjust=adjust, min_bars=1)
        if out is not None:
            return _prepare_intraday_frame(out, market, market_hours.now())
    elif batch_busy is not None:
        raise batch_busy
    elif answered[1]:
        raise kline_source.SourceSkip(f"上一交易日无可用分时数据 (symbol={symbol} {period})")
    if denied or all(answered):
        raise kline_source.SourceSkip(
            f"{'本市场当日无日内走势权限' if denied else '上游答复但该标的无数据'}"
            f" (symbol={symbol} {period})")
    return None


def _take_af_market_kline_token(market):
    if market != "cn" and not af_limits.try_hkus_kline_token():
        raise kline_source.SourceBusy("港美股 K 线额度暂不可用")


def _take_af_minute_kline_token():
    budget = af_limits.shared_endpoint_budget("kline_minute_batch")
    if not budget.try_acquire(lock_wait_s=FOREGROUND_LOCK_WAIT_S):
        raise kline_source.SourceBusy("分钟K共享额度暂不可用")


def _fetch_af_minute(symbol, period, count, adjust="forward", *, min_bars=5, end_time=None):
    """分钟K批量取数, 返回 (标准 df 或 None, 上游是否答复)。

    第二个返回值给分时源用来区分"能力缺口"与"上游故障": 异常/超时 → False (要记故障),
    HTTP 200 但 0 根 → True (这个标的没数据, 不该惩罚源)。分钟K视图只要取到没取到。
    """
    try:
        df = _fetch_af_kline_frame(symbol, period, count, adjust, end_time=end_time)
    except kline_source.SourceBusy:
        raise
    except Exception as e:
        log.warning(f"AlphaFeed 获取分钟K线失败 {symbol} {period}: "
                    f"{redact_message(e)}")
        return None, False
    if df is None or len(df) == 0:
        return None, True
    return _normalize(df, prefer_time=True, min_bars=min_bars), True


def _fetch_minute_kline(symbol, period, count, adjust="forward"):
    """从 AlphaFeed 拉取分钟 K 线, 返回标准化 DataFrame 或 None。"""
    return _fetch_af_minute(symbol, period, count, adjust=adjust)[0]


def _take_af_daily_kline_token(symbol):
    import factors
    try:
        permitted = factors.daily_kline_bucket().try_acquire(lock_wait_s=FOREGROUND_LOCK_WAIT_S)
    except Exception as e:
        log.warning("日K共享配额不可用 %s: %s", symbol, _sanitize_error(e))
        permitted = False
    if not permitted:
        raise kline_source.SourceBusy("日K共享额度暂不可用")


def _fetch_af_kline_frame(symbol, period, count, adjust, *, end_time=None, minute_symbol=False):
    market = _symbol_market(symbol)
    params = {"period": period, "count": count, "adjust": _af_adjust(adjust),
              "to_dataframe": True}
    if end_time is not None:
        params["end_time"] = end_time
    _take_af_market_kline_token(market)
    if minute_symbol or (market in ("hk", "us") and period not in MINUTE_PERIODS):
        # 定向分钟历史和港美股日/周/月 K 走按标的接口，美股 API 要求交易所后缀。
        endpoint = "kline_minute_symbol" if minute_symbol else "kline_daily_symbol"
        budget = af_limits.shared_endpoint_budget(endpoint)
        if not budget.try_acquire(lock_wait_s=FOREGROUND_LOCK_WAIT_S):
            raise kline_source.SourceBusy("按标的 K 线共享额度暂不可用")
        af_symbol = f"{symbol}.US" if market == "us" and not symbol.endswith(".US") else symbol
        return get_af().klines.get(af_symbol, **params)
    if period in MINUTE_PERIODS:
        _take_af_minute_kline_token()
    else:
        _take_af_daily_kline_token(symbol)
    frames = get_af().klines.batch([symbol], **params)
    return frames.get(symbol) if frames is not None else None


def fetch_af_history(symbol, period, count, adjust, end_time, *, minute_symbol=False):
    """按历史游标取已结束的 K 线，保留明确的空响应和不足五根的末页。"""
    frame = _fetch_af_kline_frame(symbol, period, count, adjust, end_time=end_time,
                                  minute_symbol=minute_symbol)
    if frame is None or frame.empty:
        return frame
    out = _normalize(frame, prefer_time=period in MINUTE_PERIODS, min_bars=1)
    if out is None:
        raise ValueError("历史行情格式无效")
    if period in MINUTE_PERIODS:
        out = local_minute_frame(out, symbol)
    return out[~out.index.duplicated(keep="last")].sort_index()


def local_minute_frame(df, symbol):
    """分钟 API 用交易所当地墙钟作游标与标签；SDK 的无时区当地时间可直接复用。"""
    if df.index.tz is None:
        return df
    return df.tz_convert(kline_source.exchange_zone(_symbol_market(symbol))).tz_localize(None)


def _fetch_af_kline(symbol, period, count, adjust="forward"):
    """从 AlphaFeed 拉取日/周/月K，返回标准化 DataFrame 或 None。

    AlphaFeed 原生支持 1d/1w/1M (指数如 000001.SH 已实测); 股票/ETF/指数
    周月K可走本源, 不依赖抖动的 akshare。

    A 股日 K 与因子库共用「日K批量 60/min」额度，港美股使用按标的额度。
    """
    try:
        df = _fetch_af_kline_frame(symbol, period, count, adjust)
    except kline_source.SourceBusy:
        raise
    except Exception as e:
        log.warning(f"AlphaFeed 获取K线失败 {symbol} {period}: {redact_message(e)}")
        return None
    if df is None or len(df) == 0:
        return None
    return _normalize(df)


MR_FSJY_PERIODS = {"5m", "15m", "30m", "60m"}


def _fetch_mr_minute_kline(symbol, period, count):
    """从麦蕊分时交易接口 (hszbl/fsjy, SDK 未封装) 拉取分钟K。

    实测 (2026-09-05): 5m/15m/30m/60m 可用 (PAID 证书),
    1m 不支持 (HTTP 422), 北交所 404; st/et/lt 查询参数无效, 返回固定窗口
    (5m 上限 1488 根), 本地 tail 截取。字段 {d:"YYYY-MM-DD HH:MM",
    o,h,l,c, v:手, e:成交额元}。数据窗口可能滞后 (当时冻结在 2026-04-30),
    路由层分钟新鲜度守卫会把末根过旧的返回视为失败继续回退。
    """
    if symbol.endswith(".BJ") or period not in MR_FSJY_PERIODS:
        return None
    # fsjy 路径用带交易所后缀的代码 (probe 实测 600519.SH 可用, 同 stock_history 风格)
    url = f"https://api.mairuiapi.com/hszbl/fsjy/{symbol}/{period}/{MAIRUI_API_KEY}"
    try:
        rows = _mr_urlopen_json(url)
    except Exception as e:
        log.warning(f"麦蕊获取分钟K线失败 {symbol} {period}: {redact_message(e)}")
        return None

    # dict = 错误响应, 空列表 = 无数据
    if not rows or isinstance(rows, dict):
        return None

    df = pd.DataFrame(rows)
    df = df.drop(columns=["zf", "hs", "zd", "zde", "ud"], errors="ignore")
    df = df.rename(columns={
        "o": "open", "h": "high", "l": "low", "c": "close",
        "e": "amount", "v": "volume", "d": "trade_time",
    })
    df = _normalize(df, prefer_time=True)
    if df is not None and count:
        df = df.tail(count)
    return df


def _fetch_mr_kline(symbol, period, count, adjust="forward"):
    """从麦蕊 SDK 拉取指数/股票 日/周/月K, 返回标准化 DataFrame 或 None。

    股票复权: forward→等比前复权 fr, none→不复权 n (与 AlphaFeed forward 对齐)。
    指数无复权参数。
    """
    api = get_mr()
    mr_period = {"1d": "d", "1w": "w", "1M": "m"}.get(period, "d")
    adj = kline_source.normalize_adjust(adjust)
    mr_div = "fr" if adj == kline_source.ADJUST_FORWARD else "n"
    try:
        if _is_index_symbol(symbol):
            rows = api.index_history(symbol, mr_period, lt=count)
        else:
            rows = api.stock_history(symbol, mr_period, mr_div, lt=count)
    except Exception as e:
        log.warning(f"麦蕊获取K线失败 {symbol}: {e}")
        return None

    # dict = 错误响应 (如 {"error": "数据不存在"}), 空列表 = 无数据
    if not rows or isinstance(rows, dict):
        return None

    df = pd.DataFrame(rows)
    df = df.rename(columns={
        "o": "open", "h": "high", "l": "low", "c": "close",
        "a": "amount", "v": "volume", "t": "trade_date",
    })
    return _normalize(df)


def _kline_category(symbol, period):
    """K线类别路由 (kline_source 按类别选源): minute / fund(ETF) / index / stock / hk / us。"""
    if _symbol_market(symbol) in ("hk", "us"):
        return _symbol_market(symbol)
    if period in MINUTE_PERIODS:
        return "minute"
    if _is_etf(symbol):
        return "fund"
    if _is_index_symbol(symbol):
        return "index"
    return "stock"


def fetch_kline(symbol, period, count, adjust="forward"):
    """获取 K 线数据（优先磁盘缓存），返回标准化 DataFrame。

    数据源路由由 kline_source 注册表承担 (见 fetch_kline_ex):
    图表默认前复权; 成交校验等传 adjust="none"。
    """
    df, name, _source = fetch_kline_ex(symbol, period, count, adjust=adjust)
    return df, name


# 后复权日K的末根来自同源 bar。这些时段写下的当日 bar 还不是收盘价。
_HFQ_PARTIAL_PHASES = ("auction", "trading", "break")


def _hfq_daily_ttl(symbol, count, adj, chain_tag, now, live):
    """后复权日K磁盘 TTL。

    盘中直接按 60 秒。休市后再看写入时刻：交易日里、收盘前写下的缓存
    （含午休）仍可能是未完成的当日 bar，不能改用 1800 秒，否则 14:59 的
    价格会在收盘后被当成收盘价保留最多 30 分钟。收盘后写下的完整 bar 才用长 TTL。
    """
    short = min(KLINE_DISK_TTL_SEC, 60)
    if live:
        return short
    mtime = _disk_cache.mtime(symbol, "1d", count, adjust=adj, chain_tag=chain_tag)
    if mtime is None:
        return KLINE_DISK_TTL_OFF_SEC
    written = dt_mod.datetime.fromtimestamp(
        mtime, tz=dt_mod.timezone(dt_mod.timedelta(hours=8))).replace(tzinfo=None)
    if (written.date() == now.date()
            and market_hours.is_trading_day(written)
            and market_hours.session_phase(written) in _HFQ_PARTIAL_PHASES):
        return short
    return KLINE_DISK_TTL_OFF_SEC


def _serve_chart_store(symbol, period, count, adj, timing, quote_fresh, append_today,
                       quote_wait_budget, *, read_only=False):
    """前复权日/周/月优先读 visual 自管日K仓。未命中返回 None，调用方走原缓存/源链。

    当日 bar 仍由快照拼。周/月由日K重采样，采样前先并入当日 bar。
    仓里的历史在全量构建换指针前保持旧 mmap，这里只读已发布的世代。
    仓落后于上一交易日（构建失败/停机）时不用，否则中间几天快照补不回来。
    日K若仓容量截断且凑不够 count，回退源链。周/月仓内大约只有
    200 周 / 50 月，前端常要 300 根——仍用仓内重采样结果（偏短但本地毫秒级），
    否则几乎永远 miss，白做一遍再去 AlphaFeed，体感和没预热一样。
    """
    if adj != kline_source.ADJUST_FORWARD or period not in ("1d", "1w", "1M"):
        return None
    if count < 5:
        return None
    try:
        import daily_chart_store as chart_store
        with perf.Span(timing, "chart_read_ms"):
            # 日历暂停时仅网页可展示已发布的历史仓，不拼行情，不向上游回源。
            min_day = None if read_only else chart_store.required_as_of()
            daily = chart_store.daily_frame(symbol, min_as_of=min_day)
    except Exception as exc:
        log.warning("图表日K仓读取失败 %s: %s", symbol, _sanitize_error(exc))
        return None
    if daily is None:
        return None
    capacity = int(daily.attrs.get("chart_capacity") or 0)
    truncated = capacity > 0 and len(daily) >= capacity
    daily = _normalize(daily)
    if daily is None:
        return None
    if not read_only and period == "1d" and truncated and len(daily) < count:
        return None
    try:
        anchor = chart_store.anchor_close(daily, market_hours.now().date())
    except Exception:
        anchor = None

    def _with_today(frame):
        if read_only or not append_today:
            return frame
        # 收盘后全量仓已含当日终值 bar：再去抢快照只会让首屏多等一次网络，
        # 体感跟没预热差不多。盘中/午休仍要快照刷新未完成的当日 bar。
        if (market_hours.session_phase() == "closed"
                and _last_bar_date(frame) == market_hours.now().date()):
            return frame
        frame = _strip_today_bar_df(frame)
        with perf.Span(timing, "append_bar_ms"):
            frame = _maybe_append_today_bar(symbol, frame, timing=timing,
                                            fresh=quote_fresh,
                                            wait_for_budget=quote_wait_budget)
        # 只有当日 bar 真的由快照拼上时，快照的昨收才是对齐的上一交易日收盘。
        if frame is not None and frame.attrs.get("today_quote_meta"):
            try:
                chart_store.observe_alignment(symbol, anchor)
            except Exception:
                pass
        return frame

    if period == "1d":
        out = _with_today(daily.iloc[-count:].copy() if len(daily) > count else daily)
        if out is None or len(out) < 5:
            return None
    else:
        base = _with_today(daily)
        if base is None or len(base) < 5:
            return None
        try:
            bars = chart_store.resample_bars(base, period)
        except Exception as exc:
            log.warning("图表日K重采样失败 %s %s: %s", symbol, period, _sanitize_error(exc))
            return None
        if bars is None or len(bars) < 5:
            return None
        out = bars.tail(count)
        out.attrs.update(base.attrs)
    if timing is not None:
        timing["disk"] = "chart"
        timing["source"] = "daily_chart"
    return out, symbol if read_only else _lookup_name(symbol), "daily_chart"


def fetch_kline_ex(symbol, period, count, adjust="forward", timing=None,
                   quote_fresh=True, append_today=True, quote_wait_budget=False):
    """fetch_kline 完整版, 额外返回实际服务的数据源名 (观测/透传 meta 用)。

    返回 (标准化 DataFrame, 名称, 数据源名); 失败 (None, None, None)。
    timing: 可选 dict, 填入 disk/fetch_ms/append_bar_ms/quote_ms 观测字段。
    quote_fresh: 当日 bar 的快照新鲜度, False 时复用 quote_cache (见
        _daily_bar_from_quote)。默认 True = 每次强制拉新快照 (旧行为)。
    quote_wait_budget: 仅图表 /api/kline 使用。缓存未命中时在拿锁期限内等下一枚
        令牌, 避免撞上 SSE 节拍就缺今日 bar。SSE tail 复用缓存时保持 False,
        不在报价流里阻塞等桶。
    append_today: False 时不拼当日快照 (成交校验只要历史 OHLC, 避免每条腿抢快照锁)。
    """
    adj = kline_source.normalize_adjust(adjust)
    chart_hit = _serve_chart_store(
        symbol, period, count, adj, timing, quote_fresh, append_today, quote_wait_budget)
    if chart_hit is not None:
        return chart_hit
    category = _kline_category(symbol, period)
    ct = kline_source.chain_tag(category)  # 缓存按数据源链隔离, 改链即失效
    # 未复权快照不能拼入后复权序列；旧版本写过混合价格的缓存也不能继续读。
    overseas_daily = period == "1d" and category in ("hk", "us")
    quote_patch = period == "1d" and not overseas_daily and adj != kline_source.ADJUST_HFQ
    if overseas_daily:
        ct += "-market-day"  # 旧缓存可能按北京时间删掉了港美股的末根日 K。
    if adj == kline_source.ADJUST_HFQ:
        ct += "-hfq2"
    # 检查磁盘缓存 (周月K 600s; 分钟 活跃时段 60s/其余 300s; 日K 见 KLINE_DISK_TTL_*)
    now = market_hours.now()
    # 港美股有独立日历，A 股日历失效时仍可按短 TTL 读取。
    live = (category in ("hk", "us") and not market_hours.calendar_available(now)) or market_hours.is_live(now)
    if period in MINUTE_PERIODS:
        # 分钟 bar 不拼快照, TTL 必须短, 否则图表会滞后于实时行情
        ttl = 60 if live else 300
    elif overseas_daily:
        ttl = 60  # 港美股的交易时段与 A 股不同，按短 TTL 刷新源日 K。
    elif period == "1d":
        if quote_patch:
            ttl = KLINE_DISK_TTL_SEC if live else KLINE_DISK_TTL_OFF_SEC
        else:
            ttl = _hfq_daily_ttl(symbol, count, adj, ct, now, live)
    else:
        ttl = 600
    with perf.Span(timing, "disk_read_ms"):
        cached = _disk_cache.get(symbol, period, count, ttl, adjust=adj, chain_tag=ct)
    if cached:
        if timing is not None:
            timing["disk"] = "hit"
            timing["source"] = cached.get("source")
        df = pd.DataFrame(cached["data"])
        if adj == kline_source.ADJUST_HFQ and cached.get("bars_asof"):
            df.attrs["bars_asof"] = cached["bars_asof"]
        if period == "1d":
            # concat 后索引名可能丢失，落盘列名为 index；统一走 _normalize
            df = _normalize(df, prefer_time=False)
            if df is None:
                cached = None
            else:
                if quote_patch and append_today:
                    df = _strip_today_bar_df(df)
                    with perf.Span(timing, "append_bar_ms"):
                        df = _maybe_append_today_bar(symbol, df, timing=timing,
                                                     fresh=quote_fresh,
                                                     wait_for_budget=quote_wait_budget)
                return df, cached.get("name", symbol), cached.get("source")
        else:
            # 分钟线优先 trade_time: JSON 常同时带 trade_date(日) 与 trade_time,
            # 若先按 date 建索引, 同日多根重复 → RSI get_loc 返回 slice
            df = _normalize(df, prefer_time=period in MINUTE_PERIODS)
            if df is not None and (period not in MINUTE_PERIODS or
                                   kline_source._minute_fresh(df, symbol=symbol, period=period)):
                return df, cached.get("name", symbol), cached.get("source")

    if timing is not None:
        timing["disk"] = "miss"
    with perf.Span(timing, "fetch_ms"):
        df, source = kline_source.fetch_kline_df(
            category, symbol, period, count, adjust=adj, timing=timing
        )
    if timing is not None:
        timing["source"] = source
    name = _lookup_name(symbol) if df is not None else None

    if df is None:
        return None, None, None

    if quote_patch and append_today:
        with perf.Span(timing, "append_bar_ms"):
            df = _maybe_append_today_bar(symbol, df, timing=timing,
                                         fresh=quote_fresh,
                                         wait_for_budget=quote_wait_budget)

    # 存入磁盘缓存 (日K 当日 bar 不写入，默认 dirty)
    cache_df = _strip_today_bar_df(df) if quote_patch else df
    if category == "minute":
        target = market_hours.minute_chart_target(now)
        last = df.index[-1]
        if last.tzinfo is not None:
            last = last.tz_convert("Asia/Shanghai").tz_localize(None)
        if target and last < target:
            # 开盘/复市的首柱或午休/盘后的尾柱还没到。允许图表显示上次行情，下一次再补取。
            cache_df = None
    if cache_df is not None and len(cache_df) > 0:
        out = cache_df.reset_index()
        if period in MINUTE_PERIODS:
            # 分钟线索引是 trade_time，读缓存也优先 trade_time。
            # 勿把 index 列强行改成 trade_date：AF 数据常同时带日列 trade_date，会重复列名
            # → to_json(orient="records") 报 ValueError。
            if out.columns[0] != "trade_time":
                out = out.rename(columns={out.columns[0]: "trade_time"})
        elif out.columns[0] != "trade_date":
            out = out.rename(columns={out.columns[0]: "trade_date"})
        cache_data = {
            "generated_date": now.date().isoformat(),
            "name": name or symbol,
            "source": source,
            "data": json.loads(out.to_json(orient="records", date_format="iso")),
        }
        # 盘后读取盘中写入的后复权柱时，仍须按原取样时刻判断是否收盘。
        if adj == kline_source.ADJUST_HFQ:
            cache_data["bars_asof"] = str(now)
        if period in MINUTE_PERIODS and category == "minute":
            cache_data["generated_phase"] = market_hours.minute_chart_phase(now)
        try:
            _disk_cache.set(symbol, period, count, cache_data, adjust=adj, chain_tag=ct)
        except Exception:
            pass

    return df, name or symbol, source


def _mr_quote_to_std(q, symbol):
    """把麦蕊实时行情 dict 转成标准 quote dict"""
    return {
        "symbol": symbol,
        "last_price": _safe_float(q.get("p")),
        "prev_close": _safe_float(q.get("yc")),
        "open": _safe_float(q.get("o")),
        "high": _safe_float(q.get("h")),
        "low": _safe_float(q.get("l")),
        "volume": _safe_int(q.get("v")),
        "amount": _safe_float(q.get("cje")),
        "change_pct": _safe_float(q.get("pc")),    # 麦蕊实时 pc = 涨跌幅%
        "amplitude": _safe_float(q.get("zf")),     # zf = 振幅%
        # 基金/股票实时接口通常用 hs，部分接口才提供 tr；两者均为百分数。
        "turnover_rate": _safe_float(q.get("tr") if q.get("tr") is not None else q.get("hs")),
        "vol_ratio": _safe_float(q.get("lb")),  # 量比 (实时接口)
        "pe": _safe_float(q.get("pe")),
        "pb": _safe_float(q.get("pb_ratio")),
        "timestamp": _safe_epoch(q.get("t")),  # 快照更新时间 (epoch 秒, 无则 None)
        "name": _lookup_name(symbol),
    }


MR_QUOTE_BATCH = 20        # 麦蕊 stock_ssjy_more 单次最多 20 只


def _af_quote_valid(q):
    if not q:
        return False
    if _safe_float(q.get("last_price")) is None:
        return False
    if _safe_float(q.get("high")) is None or _safe_float(q.get("low")) is None:
        return False
    return True


def _af_pct(v):
    """AlphaFeed ext 比率(小数) → 百分数; None 原样返回。"""
    f = _safe_float(v)
    return None if f is None else f * 100.0


def _af_quote_to_std(q, symbol):
    """把 AlphaFeed quote dict 转成标准 quote dict（与 _mr_quote_to_std 字段一致）。"""
    return {
        "symbol": symbol,
        "last_price": _safe_float(q.get("last_price")),
        "prev_close": _safe_float(q.get("prev_close")),
        "open": _safe_float(q.get("open")),
        "high": _safe_float(q.get("high")),
        "low": _safe_float(q.get("low")),
        "volume": _safe_int(q.get("volume")),
        "amount": _safe_float(q.get("amount")),
        # change_pct: _row_to_quote 已统一为百分数 (官方小数 ×100), 直通
        "change_pct": _safe_float(q.get("change_pct")),
        "amplitude": _af_pct(q.get("amplitude")),        # 小数 → %
        "turnover_rate": _af_pct(q.get("turnover_rate")),  # 小数 → %
        "vol_ratio": _safe_float(q.get("vol_ratio")),
        "timestamp": _safe_epoch(q.get("timestamp")),  # epoch 秒 (交易所时间)
        "name": q.get("name") or _lookup_name(symbol),
    }


# ── 标的元数据 (AlphaFeed instruments): 流通/总股本/类型/涨跌停 ──
class _InstrumentMetaEntry(NamedTuple):
    refresh_at: dt_mod.datetime
    session_end: dt_mod.datetime
    data: dict | None


_instrument_meta_cache: dict[str, _InstrumentMetaEntry] = {}
_mr_instrument_cache: dict[str, _InstrumentMetaEntry] = {}
_instrument_meta_lock = threading.Lock()


def peek_instrument_meta(symbol):
    """只读内存里的标的元数据, 不发网络。过期或没有返回 None。"""
    symbol = normalize_symbol(symbol)
    now = market_hours.now()
    with _instrument_meta_lock:
        ent = _instrument_meta_cache.get(symbol)
        if ent and now < ent.refresh_at:
            return ent.data
    return None


def _cached_instrument(symbol, cache, fetch, *, cache_failures=False, max_entries=None):
    """两家标的资料独立缓存。缺一侧时保留有效字段，五分钟后允许补取。"""
    symbol = normalize_symbol(symbol)
    now = market_hours.now()
    with _instrument_meta_lock:
        cached = cache.get(symbol)
    if cached and now < cached.refresh_at:
        return cached.data
    session_end = feed.limit_session_end(now)
    try:
        data = fetch(symbol)
    except Exception as e:
        log.warning("获取标的资料失败 %s %s: %s", fetch.__name__, symbol, _sanitize_error(e))
        data = None
    limits, refresh_at = feed.instrument_limits(data or {}, now, session_end=session_end)
    if data:
        data.update(limits)
    with _instrument_meta_lock:
        # 请求期间另一客户端可能已经补齐。迟到响应只能补缺，不能覆盖新时段或已恢复的价格。
        latest = cache.get(symbol)
        if latest and latest.session_end > session_end:
            return latest.data
        previous = latest.data if latest and latest.session_end == session_end else None
        if latest is not cached and previous:
            if not any(previous.get(k) is None and price is not None for k, price in limits.items()):
                return previous
            data = feed.merge_instrument_fields(previous, data)
        elif data:
            data = feed.merge_instrument_fields(data, previous)
        else:
            data = previous
        if not data and not cache_failures:
            return None
        if max_entries:
            cache.pop(symbol, None)
            while len(cache) >= max_entries:
                cache.pop(next(iter(cache)))
        cache[symbol] = _InstrumentMetaEntry(refresh_at, session_end, data)
        return data


def _read_af_instrument(symbol):
    inst = get_af().instruments.get(symbol)
    if not isinstance(inst, dict) or not inst:
        return None
    ext = inst.get("ext") if isinstance(inst.get("ext"), dict) else {}
    return {
        "type": inst.get("type") or ext.get("type"),
        "name": inst.get("name"),
        "float_shares": _safe_float(ext.get("float_shares")),
        "total_shares": _safe_float(ext.get("total_shares")),
        "listing_date": ext.get("listing_date"),
        "limit_up": ext.get("limit_up"),
        "limit_down": ext.get("limit_down"),
    }


def _fetch_instrument_meta(symbol):
    """AlphaFeed 标的元数据。"""
    if not AF_API_KEY:
        return None
    return _cached_instrument(symbol, _instrument_meta_cache, _read_af_instrument)


def _fetch_af_quotes(symbols, budget_deadline=None):
    """批量拉 AlphaFeed 快照；失败或缺 OHLCV 的 symbol 不出现在返回中。"""
    global _quote_cursor
    if not AF_API_KEY:
        return {}
    symbols = list(dict.fromkeys(s for s in symbols if s))
    if not symbols:
        return {}
    from feed import QUOTES_BATCH, _chunks, _row_to_quote

    try:
        af = get_af()
        out = _QuoteResult()
        batches = list(_chunks(symbols, QUOTES_BATCH))
        for bi, batch in enumerate(batches):
            acquired = (_quote_budget.try_acquire() if budget_deadline is None
                        else _quote_budget.acquire(
                            timeout=max(0.0, budget_deadline - time.monotonic())))
            if not acquired:
                if budget_deadline is not None:
                    log.warning("成交快照额度等待超时 symbols=%s", ",".join(batch))
                # 只 defer 尚未请求的批次; 此前批次 AF 已请求但未返回的标的
                # (典型: 指数) 不算 deferred, 让本轮麦蕊回退正常接管
                out.deferred.update(
                    s for b in batches[bi:] for s in b if s not in out)
                break
            _quote_cursor += len(batch)
            df = af.quotes.get(symbols=batch, to_dataframe=True)
            if df is None or getattr(df, "empty", True):
                continue
            for _, row in df.iterrows():
                q = _row_to_quote(row)
                if not q or not q.get("symbol"):
                    continue
                # SDK responses may omit the exchange suffix or vary casing;
                # map back to the normalized request symbol before caching.
                sym_raw = q["symbol"]
                sym = normalize_symbol(sym_raw)
                if sym not in symbols:
                    code = str(sym_raw).split(".", 1)[0]
                    sym = next((x for x in symbols if x.split(".", 1)[0] == code), sym)
                q["symbol"] = sym
                if _af_quote_valid(q):
                    out[sym] = q
        return out
    except Exception as e:
        log.warning(f"AF 快照失败: {e}")
        return {}


def _quote_cache_lookup(symbol, off_session):
    """快照读取: 盘中只认 1.25s 实时缓存; 盘后 miss 时回退长 TTL 最后快照。"""
    q = quote_cache.get(symbol)
    if q is None and off_session:
        q = quote_snapshot_cache.get(symbol)
    return q


def publish_quote_snapshot(symbol, quote):
    """把外部源 (monitor 的 RestFeed) 快照写入盘后长 TTL 缓存。

    quote 为 ``feed._row_to_quote`` 口径 (与 ``_af_quote_to_std`` 入参一致)。
    仅写长 TTL 快照, 不碰 1.25s 实时缓存 (后者由页面/SSE 链路维护), 保证盘后
    即使没有页面打开, 监控线程最后一次轮询也能把收盘价留在快照里。
    """
    sym = normalize_symbol(symbol)
    std = _af_quote_to_std(quote, sym)
    if not _af_quote_valid(std):
        return
    std["_revision"] = time.time_ns() // 1000
    quote_snapshot_cache.set(sym, std)


def _quote_off_session(symbols):
    try:
        return not market_hours.is_live()
    except market_hours.CalendarUnavailable:
        if any(_symbol_market(symbol) == "cn" for symbol in symbols):
            raise
        return False  # 仅港美股请求，使用短 TTL


def fetch_quotes(symbols, fresh=False, wait_for_lock=0.0, for_trade=False,
                  wait_for_budget=False, only_requested=False):
    """批量获取实时快照。

    ``wait_for_lock`` 仅供成交校验等强一致性调用使用：常规 UI 轮询继续
    非阻塞地复用缓存；但提交交易时，不能因另一条快照请求恰好在飞行中而
    把当天交易日误判为「无日 K」。

    ``for_trade`` 只刷新提交交易的标的，并在同一等待期限内等原快照桶放行。
    页面轮询仍非阻塞，限额不变。

    ``wait_for_budget`` 仅供图表拼当日 bar：缓存未命中且令牌桶刚被 SSE 用完时，
    在 ``wait_for_lock`` 期限内等下一枚令牌（不放大 48/min），并把本次标的排到
    首批。SSE / HTTP 轮询不传此参数，保持非阻塞。
    """
    global _quote_cursor
    symbols = list(dict.fromkeys(normalize_symbol(s) for s in symbols if s))
    budget_deadline = time.monotonic() + max(float(wait_for_lock), 0.0)
    # 非活跃时段 (盘前/午休/盘后) 读长 TTL 最后快照, 避免撞上预算/抓取锁时返回 {}
    # (页面跳转忽快忽慢)。集合竞价必须走实时路径 —— 否则 12h 快照会命中并短路
    # 掉上游抓取, 页面看到的是昨收而不是竞价撮合价。
    off_session = _quote_off_session(symbols)
    # A concurrent HTTP fallback cannot start a second fetch or overwrite its result.
    if wait_for_lock:
        acquired = _quote_fetch_lock.acquire(timeout=float(wait_for_lock))
    else:
        acquired = _quote_fetch_lock.acquire(blocking=False)
    if not acquired:
        if for_trade:
            log.warning("成交快照抓取锁等待超时 symbols=%s", ",".join(symbols))
        return {s: q for s in symbols
                if (q := _quote_cache_lookup(s, off_session)) is not None}
    combined = []
    try:
        if for_trade or only_requested:
            # 成交校验和全池回退只查询本次需要的标的。
            combined = symbols
        else:
            with _quote_interest_lock:
                watched = {s for group in _quote_interests.values() for s in group}
            # One symbol query can serve every connected page (never a universes query).
            combined = sorted(watched.union(symbols))
            if combined and wait_for_budget and wait_for_lock:
                # 图表要的标的排到首批, 不被多页面轮转挤到没令牌的后续批次。
                wanted = set(symbols)
                rest = [s for s in combined if s not in wanted]
                combined = list(symbols) + rest
            elif combined:
                offset = _quote_cursor % len(combined)
                combined = combined[offset:] + combined[:offset]
        with _quote_fetch_condition:
            global _quote_fetch_inflight, _quote_fetch_symbols
            _quote_fetch_inflight = True
            _quote_fetch_symbols = set(combined)
        if for_trade or (wait_for_budget and wait_for_lock):
            result = _fetch_quotes_locked(
                combined, fresh=fresh, budget_deadline=budget_deadline)
        else:
            result = _fetch_quotes_locked(combined, fresh=fresh)
        return {s: result[s] for s in symbols if s in result}
    finally:
        with _quote_fetch_condition:
            _quote_fetch_inflight = False
            _quote_fetch_symbols = set()
            _quote_fetch_condition.notify_all()
        _quote_fetch_lock.release()


def fetch_trade_quote(symbol, timeout=5.0):
    """供成交校验使用的强一致实时快照。

    与 SSE 共用上游与缓存，但不把其锁竞争当成空数据：若有在飞行快照且
    包含标的，等待并消费结果；若不包含，完成后为该标的单独强刷。
    """
    symbol = normalize_symbol(symbol)
    deadline = time.monotonic() + max(float(timeout), 0.0)
    with _quote_fetch_condition:
        inflight_for_symbol = _quote_fetch_inflight and symbol in _quote_fetch_symbols
        if _quote_fetch_inflight:
            remaining = max(0.0, deadline - time.monotonic())
            _quote_fetch_condition.wait_for(lambda: not _quote_fetch_inflight, timeout=remaining)
        if inflight_for_symbol:
            quote = quote_cache.get(symbol)
            if quote:
                return quote

    remaining = max(0.0, deadline - time.monotonic())
    return fetch_quotes(
        [symbol], fresh=True, wait_for_lock=remaining, for_trade=True,
    ).get(symbol)


def _fetch_quotes_locked(symbols, fresh=False, budget_deadline=None):
    """批量获取实时快照：AlphaFeed quotes.get 优先，未命中按类型回退麦蕊。

    麦蕊回退：指数 index_real_time、ETF fund_real_time、股票 ssjy_more 批量。
    fresh=True 时跳过缓存强刷，失败/空数据回退到缓存（缓存到期的 get() 返回 None）。
    返回 {symbol: quote}；未取到的 symbol 不出现在返回字典中。
    """
    symbols = [normalize_symbol(s) for s in symbols if s]
    symbols = list(dict.fromkeys(symbols))  # 去重保序
    if not symbols:
        return {}

    # 非活跃时段 miss 回退长 TTL 最后快照 (活跃时段 off_session=False, 行为不变)
    off_session = _quote_off_session(symbols)
    result = {}
    if not fresh:
        # 缓存优先：命中直接返回，只抓缺失的
        for s in symbols:
            cached = _quote_cache_lookup(s, off_session)
            if cached:
                result[s] = cached
    to_fetch = [s for s in symbols if s not in result]
    if not to_fetch:
        return result

    api = get_mr()

    def _emit_mr(s, q):
        result[s] = _mr_quote_to_std(q, s)
        result[s]["_live_info"] = _live_info_for_quote(s, result[s])
        result[s]["_revision"] = time.time_ns() // 1000
        # emit 时取当前时间: TTL 从数据可用起算, 慢上游不吃掉缓存有效期
        quote_cache.set(s, result[s])
        quote_snapshot_cache.set(s, result[s])  # 盘后长 TTL 最后快照

    def _emit_af(s, q):
        result[s] = _af_quote_to_std(q, s)
        result[s]["_live_info"] = _live_info_for_quote(s, result[s])
        result[s]["_revision"] = time.time_ns() // 1000
        quote_cache.set(s, result[s])  # emit 时取当前时间 (同 _emit_mr)
        quote_snapshot_cache.set(s, result[s])

    # AlphaFeed 优先（指数 / ETF / 股票统一）
    af_set = list(to_fetch)
    # 港/美股走 AF 专用令牌桶 (额度 10/min 的 4/5); 桶空则本轮跳过沿用缓存
    if any(_symbol_market(s) in ("hk", "us") for s in af_set):
        with _hkus_lock:
            if not _hkus_quote_bucket.try_acquire():
                af_set = []
    af_result = (_fetch_af_quotes(af_set) if budget_deadline is None
                 else _fetch_af_quotes(af_set, budget_deadline=budget_deadline))
    for s, q in af_result.items():
        if s in to_fetch:
            _emit_af(s, q)

    deferred = getattr(af_result, "deferred", set())
    remaining = [s for s in to_fetch if s not in result and s not in deferred]
    if not remaining:
        for s in to_fetch:
            if s not in result:
                cached = _quote_cache_lookup(s, off_session)
                if cached:
                    result[s] = cached
        return result

    # 按类型分组麦蕊回退 (预算受限, 计数粒度 = 麦蕊 HTTP 调用次数;
    # 桶空则跳过本轮沿用缓存, 与 AF 路径的 48/min 预算对称)
    index_codes, stock_codes, etf_codes = [], [], []
    for s in remaining:
        if _is_index_symbol(s):
            index_codes.append(s)
        elif _is_etf(s):
            etf_codes.append(s)
        else:
            stock_codes.append(s)

    # 1) 指数 (单只 index_real_time)
    for s in index_codes:
        if not _mr_quote_budget.try_acquire():
            break
        try:
            q = api.index_real_time(s)
            if isinstance(q, dict) and not q.get("error"):
                _emit_mr(s, q)
        except Exception as e:
            log.warning(f"指数快照失败 {s}: {e}")

    # 2) ETF/基金 (单只 fund_real_time, code 6 位无后缀)
    for s in etf_codes:
        if not _mr_quote_budget.try_acquire():
            break
        try:
            q = api.fund_real_time(s.split(".")[0])
            if isinstance(q, dict) and not q.get("error"):
                _emit_mr(s, q)
        except Exception as e:
            log.warning(f"ETF快照失败 {s}: {e}")

    # 3) 股票 (批量 ssjy_more, 最多 20/次)
    for i in range(0, len(stock_codes), MR_QUOTE_BATCH):
        if not _mr_quote_budget.try_acquire():
            break
        batch = stock_codes[i:i + MR_QUOTE_BATCH]
        try:
            rows = api.stock_ssjy_more([c.split(".")[0] for c in batch])
            if isinstance(rows, list):
                for q in rows:
                    if not isinstance(q, dict) or q.get("error"):
                        continue
                    code = str(q.get("dm", "")).strip()
                    s = next((x for x in batch if x.split(".")[0] == code), None)
                    if s is not None:
                        _emit_mr(s, q)
        except Exception as e:
            log.warning(f"批量快照失败 {batch}: {e}")

    # 未取到的回退缓存 (fresh 模式此前跳过了缓存优先读取)
    for s in to_fetch:
        if s not in result:
            cached = _quote_cache_lookup(s, off_session)
            if cached:
                result[s] = cached

    return result


def fetch_quote(symbol):
    """获取实时快照（单只，AF 优先 + 麦蕊回退，缓存优先）"""
    return fetch_quotes([symbol]).get(normalize_symbol(symbol))


def display_quote_cache(symbols, *, live_info=True):
    """Pool lookups are local. Report which symbols still need the legacy source."""
    import quote_snapshots

    worker = quote_snapshots.current()
    now = market_hours.now()
    result, missing = {}, []
    for symbol in dict.fromkeys(normalize_symbol(s) for s in symbols):
        quote, refresh = worker.lookup(symbol, now) if worker else (None, True)
        if quote:
            if live_info and quote["quote_status"] in ("live", "midday"):
                quote = {**quote, "_live_info": _live_info_for_quote(symbol, quote)}
            result[symbol] = quote
        if refresh:
            missing.append(symbol)
    return result, missing


def merge_display_quotes(result, legacy):
    """Use a newer legacy quote during a pool outage without regressing its exchange time."""
    phase = market_hours.session_phase() if market_hours.calendar_available() else "unavailable"
    day = market_hours.now().date().isoformat()
    for symbol, quote in legacy.items():
        previous = result.get(symbol)
        ts = _safe_epoch(quote.get("timestamp"))
        if previous and (ts or 0) <= previous["timestamp"]:
            continue
        quote_day = (dt_mod.datetime.fromtimestamp(ts, dt_mod.timezone(dt_mod.timedelta(hours=8))).date().isoformat()
                     if ts else None)
        if previous and quote_day == previous.get("quote_trade_date") and previous.get("quote_status") == "close_confirmed":
            continue
        status = "last_quote"
        if quote_day == day and phase in market_hours.LIVE_PHASES:
            status = "live"
        elif quote_day == day and phase == "break":
            status = "midday"
        elif phase == "closed":
            status = "close_pending"
        result[symbol] = {**quote, "quote_trade_date": quote_day, "quote_status": status}
    return result


def fetch_display_quotes(symbols, *, live_info=True, **kwargs):
    result, missing = display_quote_cache(symbols, live_info=live_info)
    if missing:
        merge_display_quotes(result, fetch_quotes(missing, only_requested=True, **kwargs))
    return result


def _normalize(df, prefer_time=False, *, preserve_ohlc=False, min_bars=5):
    """Normalize timestamps and keep a single, complete OHLC bar at each timestamp."""
    if df is None or len(df) < min_bars:
        return None
    # 选择正确的日期列 (分钟线优先用 trade_time，避免同日 bar 索引重复)
    if prefer_time:
        cols = ["trade_time", "trade_date", "index"]
    else:
        cols = ["trade_date", "trade_time", "index"]
    date_col = None
    for col in cols:
        if col in df.columns:
            date_col = col
            break
    prices = ["open", "high", "low", "close"]
    if not preserve_ohlc and not set(prices).issubset(df.columns):
        return None
    df = df.copy()
    stamps = df.pop(date_col) if date_col else df.index
    if pd.api.types.is_numeric_dtype(stamps.dtype):
        return None
    df.index = pd.DatetimeIndex(pd.to_datetime(stamps, errors="coerce"), name=date_col or df.index.name)
    df = df.loc[~df.index.isna()].sort_index(kind="stable")
    for c in [*prices, "volume", "amount"]:
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df[c] = np.nan if c in prices else 0.0
    if not preserve_ohlc:
        # AlphaFeed 的同价字段可能有浮点尾差，仅在相对误差足够小时修正最高价和最低价。
        ohlc = df[prices]
        high = ohlc.max(axis=1)
        low = ohlc.min(axis=1)
        valid = (np.isfinite(ohlc).all(axis=1)
                 & np.isclose(df["high"], high, rtol=1e-12, atol=0.0)
                 & np.isclose(df["low"], low, rtol=1e-12, atol=0.0))
        df["high"] = high
        df["low"] = low
        df = df.loc[valid]
    df = df.loc[~df.index.duplicated(keep="last")]
    return df if len(df) >= min_bars else None


# ── 五档盘口 (分时用) ──
# AF depth 限额 30/min (实测 429: "Rate limit exceeded (30/min)");
# 取 4/5 = 24/min，滚动窗口无突发限速，给其它调用留余量。
AF_DEPTH_LIMIT_PER_MIN = float(os.environ.get("AF_DEPTH_RATE_PER_MIN", "30") or "30")
DEPTH_RATE_PER_MIN = max(1.0, min(30.0, AF_DEPTH_LIMIT_PER_MIN) * 4.0 / 5.0)
_depth_cache = TTLCache(ttl_seconds=60.0 / DEPTH_RATE_PER_MIN)
_depth_fetch_lock = threading.Lock()
_depth_bucket = None
_depth_bucket_lock = threading.Lock()
_mr_depth_bucket = PacedBudget(int(DEPTH_RATE_PER_MIN))
_depth_day_cache = {}
_depth_day_cache_date = None
_depth_day_cache_lock = threading.Lock()
_DEPTH_DAY_CACHE_FILE = SCRIPT_DIR / ".cache" / "depth_day.json"


def _depth_trade_date():
    """用交易日历的北京时间取得当天日期；周末/假期返回 None。"""
    now = market_hours.now()
    return now.strftime("%Y-%m-%d") if market_hours.is_trading_day(now) else None


_DEPTH_LEVEL_KEYS = ("bid_prices", "bid_volumes", "ask_prices", "ask_volumes")


def _depth_array(payload, key):
    """取上游/落档给的档位数组; 非序列 (脏数据、老格式) 一律当空。

    读路径上的一行脏数据 (例如手改或截断后的 `"bid_prices": 1.0`) 不能让 /api/depth 打 500:
    它只是"这份盘口没有档位"。
    """
    value = payload.get(key) if isinstance(payload, dict) else None
    return list(value) if isinstance(value, (list, tuple)) else []


def _copy_depth_entry(entry):
    """存一份副本 (含四个档位列表)。TTL 缓存与 /api/depth 的响应持有的是同一个 dict,
    就地改一下就会顺带改掉落档的那份 —— 日缓存必须跟它们解耦。"""
    out = dict(entry)
    for key in _DEPTH_LEVEL_KEYS:
        if isinstance(out.get(key), list):
            out[key] = list(out[key])
    return out


def _clean_depth_levels(prices, volumes):
    """规整一档价量: 价格 <= 0 的档位视为不存在, 价与量一起置 None。

    上游缺档位时不是少给几项, 而是补 0.0 —— 588200.SH 2026-09-18 14:59 (收盘集合
    竞价) 拿到 bid_prices=[1.184, 0, 0, 0, 0] / bid_volumes=[174867, 656, 0, 0, 0]。
    原样下发时前端 `VisualLive.price(0)` 会画出一个并不存在的 "0" 报价 (那 656 手
    则是无主的量)。长度沿用上游给的档数, 不做补齐/截断 —— API 契约仍是"映射上游字段"。
    """
    if not isinstance(prices, (list, tuple)):
        return [], []
    out_prices, out_volumes = [], []
    for i in range(len(prices)):
        p = _safe_float(prices[i])
        if p is None or p <= 0:
            out_prices.append(None)
            out_volumes.append(None)
            continue
        v = _safe_float(volumes[i]) if isinstance(volumes, (list, tuple)) and i < len(volumes) else None
        out_prices.append(p)
        out_volumes.append(v)
    return out_prices, out_volumes


def _clean_depth_payload(d):
    """上游盘口 → 清洗后的 {bid_prices, bid_volumes, ask_prices, ask_volumes}; 全无效返回 None。

    None 表示"这份盘口一档有效价都没有"(停牌/未开盘时上游给全 0 占位), 调用方要当
    "没拿到数据"处理 —— 既不该 set 进缓存, 也不该当成"五档是空的"答给前端。
    """
    if not isinstance(d, dict):
        return None
    bids, bid_volumes = _clean_depth_levels(d.get("bid_prices"), d.get("bid_volumes"))
    asks, ask_volumes = _clean_depth_levels(d.get("ask_prices"), d.get("ask_volumes"))
    if not any(p is not None for p in bids + asks):
        return None
    return {"bid_prices": bids, "bid_volumes": bid_volumes,
            "ask_prices": asks, "ask_volumes": ask_volumes}


# 塌陷盘口的形态判据: 买1 == 卖1 是集合竞价虚拟撮合价的签名 (真实盘口同价挂两侧会立即
# 撮合), 有效档位 <= 1 的快照也没有"当天最后一份"的回放价值。容差 1e-6: 上游浮点会带
# 17.650000000000002 这种噪声, 而最小 tick 是 0.001, 不会误伤相邻档。
_DEPTH_COLLAPSED_MAX_LEVELS = 1
_DEPTH_PRICE_EPS = 1e-6


def _depth_level_count(payload):
    """有效档位总数 (价非空即有效)。"""
    levels = _depth_array(payload, "bid_prices") + _depth_array(payload, "ask_prices")
    return sum(1 for p in levels if p is not None)


def _is_collapsed_depth(payload):
    """这份盘口是不是"塌陷"的 —— 与时段无关的第二道判据 (第一道是 depth_book_replayable)。

    时段判据只覆盖已知的集合竞价窗口; 这条按盘口**形态**兜底, 覆盖上游偶发的单档快照、
    临停复牌瞬间等任何"这不是一份五档"的情形。涨停/跌停的单边空不算塌陷 (一侧 5 档、
    另一侧全空, 有效档数正常) —— 否则封板票永远进不了当日快照。全 0 的盘口在
    _clean_depth_payload 那层已返回 None, 到不了这里。
    """
    if not isinstance(payload, dict):
        return True
    bids = _depth_array(payload, "bid_prices")
    asks = _depth_array(payload, "ask_prices")
    if _depth_level_count(payload) <= _DEPTH_COLLAPSED_MAX_LEVELS:
        return True
    bid1 = bids[0] if bids else None
    ask1 = asks[0] if asks else None
    if bid1 is None or ask1 is None:
        return False
    return abs(float(bid1) - float(ask1)) < _DEPTH_PRICE_EPS


# 「手里这份是不是收盘后抓的」判据: 用条目自己的 _revision (抓取时刻, time_ns()//1000 微秒)
# 而不是上游 timestamp, 也不用"离收盘几分钟"的容差 —— 实测差距与钟点无关:
#   10:33 那份只差 1 tick, 14:52 那份差 17 tick (41.52→41.35), 而七只票的五档**量全都变了**。
# 差多少取决于"这之后价格动没动过", 所以唯一说得通的门槛是"当天连续竞价结束了没有"(15:00)。
_DEPTH_CLOSE_MIN = 15 * 60
_DEPTH_CST = dt_mod.timezone(dt_mod.timedelta(hours=8))


def _depth_fetch_time(payload):
    """条目的抓取时刻 (CST, naive); 认不出返回 None。"""
    try:
        usec = float((payload or {}).get("_revision"))
    except (TypeError, ValueError):
        return None
    if usec <= 0:
        return None
    secs = usec / 1e6 if usec > 1e14 else usec      # 兼容按"秒"写盘的老条目
    if not (1e9 <= secs <= 4e9):
        return None
    return dt_mod.datetime.fromtimestamp(secs, _DEPTH_CST)


def _depth_snapshot_stale(payload, trade_date=None):
    """这份快照是不是「当天收盘前抓的」 (=> 盘后读到它就该花一个令牌换一份收盘后的)。

    判据 = 抓取时刻落在**它所属交易日**的 15:00 之前。**必须带上日期维度**: 周末/假期
    15:00 之前回源换来的那份, 抓取日期晚于所属交易日 (= 上一个交易日收盘之后), 属于
    "收盘后那份", 不能再判陈旧 —— 否则周末上午每看一次就回源一次, 永不收敛 (实测: 连看
    3 次 = 3 次上游调用, 而设计上"每个标的每天最多回源一次")。

    用我们自己记的抓取时刻 (`_revision`) 而不是上游 timestamp: 盘后上游给的是它自己的
    刷新时刻, 那是供应商行为, 不该当协议依赖 (按上游时间戳判会在它改成给"最后一笔"的
    时刻后变成每次视图都回源)。老条目没有可用的 `_revision` 时退回上游 timestamp。
    """
    if not isinstance(payload, dict):
        return True
    moment = _depth_fetch_time(payload)
    if moment is None:
        secs = _safe_epoch(payload.get("timestamp"))
        if secs is None:
            return True
        moment = dt_mod.datetime.fromtimestamp(secs, _DEPTH_CST)
    if trade_date and moment.strftime("%Y-%m-%d") > str(trade_date):
        return False
    return moment.hour * 60 + moment.minute < _DEPTH_CLOSE_MIN


def _is_older_depth(value, prev):
    """新盘口是否比已存的那份更旧 (按上游 timestamp)。只新不旧 —— 一次滞后的响应不该把
    更好的那份顶掉; 任一时间戳认不出就不拦 (交给形态判据)。"""
    if not isinstance(prev, dict):
        return False
    new_secs, old_secs = _safe_epoch(value.get("timestamp")), _safe_epoch(prev.get("timestamp"))
    if new_secs is None or old_secs is None:
        return False
    return new_secs < old_secs


def _depth_day_get(symbol):
    """盘后/周末读最后交易日五档；进入下一交易日即失效。

    读出时再过一遍清洗: 磁盘上可能留着修复前写入的补零盘口 (脏数据不该靠"等它自己
    过期"来治), 内存缓存回写清洗后的副本, 不然每次读都要重算。
    """
    global _depth_day_cache_date
    with _depth_day_cache_lock:
        today = _depth_trade_date()
        if _depth_day_cache_date is not None:
            if today and _depth_day_cache_date != today:
                _depth_day_cache.clear()
                _depth_day_cache_date = None
                return None
            return _clean_depth_entry(symbol, _depth_day_cache.get(symbol))
        try:
            raw = json.loads(_DEPTH_DAY_CACHE_FILE.read_text(encoding="utf-8"))
            cache_date = raw.get("trade_date")
            if isinstance(cache_date, str) and isinstance(raw.get("rows"), dict):
                if today and cache_date != today:
                    return None
                _depth_day_cache_date = cache_date
                _depth_day_cache.update(raw["rows"])
                return _clean_depth_entry(symbol, _depth_day_cache.get(symbol))
        except Exception:
            pass
    return None


def _clean_depth_entry(symbol, entry):
    """当日快照出库清洗 (调用方持 _depth_day_cache_lock); 无有效档位则丢弃。"""
    if not isinstance(entry, dict):
        return None
    levels = _clean_depth_payload(entry)
    if levels is None:
        return None
    cleaned = {**entry, **levels}
    _depth_day_cache[symbol] = cleaned
    return cleaned


def _depth_day_set(symbol, trade_date, value):
    """写当日快照 (时段门槛由调用点把关)。

    形态判据放在这里而不是调用点: AF / 麦蕊 / 将来新增的取数路径共用一道门, 不靠调用点
    自觉。被拒时打一条 warning + 计数 —— 这是"上游又在某个时刻给了不是五档的东西"唯一
    的留痕 (不接 source_alert: 集合竞价塌陷是预期内的市场状态, 每天推一条会变噪音)。
    """
    if not trade_date or not isinstance(value, dict):
        return
    if _is_collapsed_depth(value):
        bids = value.get("bid_prices") or []
        asks = value.get("ask_prices") or []
        perf.bump("depth_day_reject")
        log.warning("五档快照不入库 (盘口塌陷) %s: bid1=%s ask1=%s 有效档=%d ts=%s",
                    symbol, bids[0] if bids else None, asks[0] if asks else None,
                    _depth_level_count(value), value.get("timestamp"))
        return
    global _depth_day_cache_date
    with _depth_day_cache_lock:
        if _depth_day_cache_date != trade_date:
            _depth_day_cache.clear()
            _depth_day_cache_date = trade_date
        elif _is_older_depth(value, _depth_day_cache.get(symbol)):
            # 只新不旧 (仅在同一天内比较: 跨日的旧条目马上会被上面清掉, 不该挡住新一天)
            perf.bump("depth_day_stale_skip")
            return
        _depth_day_cache[symbol] = _copy_depth_entry(value)
        try:
            _DEPTH_DAY_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = _DEPTH_DAY_CACHE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"trade_date": trade_date, "rows": _depth_day_cache}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_DEPTH_DAY_CACHE_FILE)
        except Exception as e:
            log.warning("写入当日五档缓存失败: %s", _sanitize_error(e))
            return
    perf.bump("depth_day_write")


def _depth_token_bucket():
    global _depth_bucket
    if _depth_bucket is None:
        with _depth_bucket_lock:
            if _depth_bucket is None:
                _depth_bucket = PacedBudget(int(DEPTH_RATE_PER_MIN), shared=af_limits.shared_endpoint_budget(
                    "depth_symbol", allocation="web", rate=int(DEPTH_RATE_PER_MIN)))
    return _depth_bucket


def fetch_depth(symbol):
    if not _depth_fetch_lock.acquire(blocking=False):
        return _depth_cache.get(normalize_symbol(symbol))
    try:
        return _fetch_depth_locked(symbol)
    finally:
        _depth_fetch_lock.release()


def _fetch_depth_locked(symbol):
    """获取五档盘口 (独立滚动预算 4/5 限额 + 请求起点计时缓存); 失败/限流返回 None。

    返回 {symbol, timestamp, bid_prices, bid_volumes, ask_prices, ask_volumes}。
    """
    symbol = normalize_symbol(symbol)
    cached = _depth_cache.get(symbol)
    if cached is not None:
        return cached
    # 无法确定 A 股归档日时，仍可展示港美股实时请求，但不写 A 股日档。
    can_archive = _symbol_market(symbol) == "cn" or market_hours.calendar_available()
    trade_date = _depth_trade_date() if can_archive else None
    day_cached = None
    refresh = False
    # 非活跃时段 (盘前/午休/收盘) 不再请求供应商，展示当天最后一份五档;
    # 集合竞价期五档仍有意义 (虚拟撮合队列), 要走实时拉取。
    if can_archive and not market_hours.is_live():
        day_cached = _depth_day_get(symbol)
        # 手里那份可能只是"你早上看它时"的盘口 (写入是请求驱动的)。实测盘后上游给的正是
        # 当天最后一份连续竞价盘口, 而"差多少"跟钟点无关 (14:52 那份差 17 tick、10:33 那份
        # 只差 1 tick, 但七只票的五档量全变了) —— 所以只要手里这份是**收盘前抓的**, 就花
        # 一个令牌换一份收盘后的: 拿到了顶掉内存与磁盘上那份 (之后不用再花令牌), 桶空/上游
        # 拿不到就退回手里这份, 不能变空。
        # 塌陷的旧条目 (修复前写盘的补零/单档盘口, 例如线上那条 14:59 的) 同样要换: 留着它
        # 只是把竞价那一刻一直摆到晚上。
        # 只在 A股 判: 港美股不适用 A股 时段口径, 且它们的盘中在本口径里本就落在非 live。
        refresh = (day_cached is not None
                   and _symbol_market(symbol) == "cn"
                   and (_depth_snapshot_stale(day_cached, _depth_day_cache_date)
                        or _is_collapsed_depth(day_cached)))
        if day_cached is not None and not refresh:
            return day_cached
    # AlphaFeed 优先；无 AF key、AF 限流或返回空时回退麦蕊五档。
    if AF_API_KEY and _depth_token_bucket().try_acquire(1):
        fetched_at = time.time()
        try:
            d = get_af().depth.get(symbol)
            # 兼容旧版 SDK 可能返回 {data: {...}} 的包装格式。
            if isinstance(d, dict) and isinstance(d.get("data"), dict):
                d = d["data"]
            levels = _clean_depth_payload(d)
            if levels is not None:
                out = {"symbol": symbol, "timestamp": d.get("timestamp"), **levels}
                out["_revision"] = time.time_ns() // 1000
                _depth_cache.set(symbol, out, fetched_at=fetched_at)
                # 留档口径见 market_hours.depth_book_replayable: 盘中 + 午休/盘后/非交易日
                # 都留 (盘后那份正是回放要的), 只有两个集合竞价窗口与盘前不留 —— 那三段给的
                # 不是五档 (盘前那份甚至还是上一个交易日的)。
                if can_archive and market_hours.depth_book_replayable():
                    _depth_day_set(symbol, _depth_snapshot_key(trade_date), out)
                return out
        except Exception as e:
            log.warning(f"AlphaFeed 获取五档失败 {symbol}: {_sanitize_error(e)}")

    if not MAIRUI_API_KEY or not _mr_depth_bucket.try_acquire(1):
        return day_cached
    try:
        raw = get_mr().stock_real_five(symbol.split(".")[0])
    except Exception as e:
        log.warning(f"麦蕊获取五档失败 {symbol}: {_sanitize_error(e)}")
        return day_cached
    row = raw[0] if isinstance(raw, list) and raw else raw if isinstance(raw, dict) else None
    if not isinstance(row, dict):
        return day_cached
    bids, bid_volumes = _clean_depth_levels(
        [row.get(f"pb{i}") if row.get(f"pb{i}") is not None else row.get("pb") for i in range(1, 6)],
        [row.get(f"vb{i}") if row.get(f"vb{i}") is not None else row.get("vb") for i in range(1, 6)],
    )
    asks, ask_volumes = _clean_depth_levels(
        [row.get(f"ps{i}") if row.get(f"ps{i}") is not None else row.get("ps") for i in range(1, 6)],
        [row.get(f"vs{i}") if row.get(f"vs{i}") is not None else row.get("vs") for i in range(1, 6)],
    )
    if not any(p is not None for p in bids + asks):
        return day_cached
    out = {
        "symbol": symbol,
        "timestamp": _safe_epoch(row.get("t")) or time.time(),
        "bid_prices": bids,
        "bid_volumes": bid_volumes,
        "ask_prices": asks,
        "ask_volumes": ask_volumes,
        "_revision": time.time_ns() // 1000,
    }
    _depth_cache.set(symbol, out)
    # 同上: 留档口径见 market_hours.depth_book_replayable
    if can_archive and market_hours.depth_book_replayable():
        _depth_day_set(symbol, _depth_snapshot_key(trade_date), out)
    return out


def _depth_snapshot_key(trade_date):
    """当日快照落盘用的交易日 key。

    当天是交易日就用当天; 非交易日用**最近一个已收盘的交易日** (周末/假期回源取到的还是
    那一天那份) —— 不能用 `_depth_day_cache_date` 兜底: 缓存文件缺失/不可读时它是 `None`,
    `_depth_day_set` 会直接 early-return, 那份刷新结果既不落盘也不进内存, 于是每次查看都要
    重新回源 (实测: 全新进程 + 无缓存文件 + 周六 16:00, 连看 3 次 = 3 次上游调用)。
    文件里那个日期只作为最后的兜底 (日历都查不到时)。
    """
    if trade_date:
        return trade_date
    day = market_hours.last_trading_day()
    return day.strftime("%Y-%m-%d") if day else _depth_day_cache_date


# ── 全量股票搜索缓存 (内存 + 磁盘, 24h TTL, 用到时刷新) ──
_stock_list = None
_stock_list_time = 0
STOCK_LIST_FILE = SCRIPT_DIR / ".cache" / "stock_list.json"


def _fetch_stock_list():
    """从麦蕊拉取 symbol+name 列表 (沪深A股 + 北交所 + 场内基金)。

    任一来源抛异常即整体视为失败 (异常向上抛 → 缓存保留旧数据): 列表要缓存
    24h, 不能把"少了一截"的结果落盘, 否则搜索会长时间静默缺票。HTTP 200 但
    返回空只告警跳过 (多为该市场确实无数据, 不该因此整份列表不可用)。
    """
    api = get_mr()
    stocks = []

    def _append(rows):
        for r in rows or []:
            sym = str(r.get("dm", "")).strip()
            # 麦蕊部分简称含空格(如 "五 粮 液"), 去掉全部空白以免搜索/显示异常
            name = re.sub(r"\s+", "", str(r.get("mc", "")))
            if not sym or not name:
                continue
            code = sym.split(".")[0] if "." in sym else sym
            stocks.append({"symbol": sym, "name": name, "code": code})

    # stock_list 已含科创(688), 故无需再拉 star_stock_list
    # fund_list(沪深基金) 是 etf_list 的超集, 额外含 LOF/封闭式基金, 故用 fund_list
    for fn, label in ((api.stock_list, "沪深A股"),
                      (api.bj_stock_list, "北交所"),
                      (api.fund_list, "场内基金")):
        try:
            rows = fn()
        except Exception as e:
            log.warning(f"{label} 列表加载失败: {redact_message(e)}")
            raise RuntimeError(f"{label} 列表加载失败") from e
        if not rows:
            log.warning(f"{label} 列表返回空, 跳过")
            continue
        _append(rows)
    return stocks


# fetcher 用 lambda 延迟取全局名: 便于测试 patch, 也避免绑定旧函数对象
_stock_cache = _StaticListCache("股票列表", STOCK_LIST_FILE, lambda: _fetch_stock_list())


def _load_stock_list(nonblocking=False):
    """全量A股+ETF列表 (内存 + 磁盘, 24h TTL, 过期后台刷新)。

    正常重启零联网 (磁盘缓存直接命中); 过期才刷新一次, 失败保留旧数据并退避
    STATIC_LIST_RETRY_DELAY。app.py 启动时会另起线程调用本函数预热。
    """
    global _stock_list, _stock_list_time
    rows, ts = _stock_cache.get_snapshot(nonblocking=nonblocking)
    _stock_list, _stock_list_time = rows or [], ts
    return rows or []


_HK_LIST_FILE = SCRIPT_DIR / ".cache" / "hk_list.json"
_US_LIST_FILE = SCRIPT_DIR / ".cache" / "us_list.json"
# AF universes 文档确认仅 4 池: CN_Stock / US_Stock / HK_Stock / CN_ETF (无指数池)
AF_UNIVERSE_HK = os.environ.get("AF_UNIVERSE_HK", "HK_Stock")
AF_UNIVERSE_US = os.environ.get("AF_UNIVERSE_US", "US_Stock")
AF_UNIVERSE_ENABLED = os.environ.get("AF_UNIVERSE_ENABLED", "0").lower() in ("1", "true", "yes")
AKSHARE_HKUS_LIST_ENABLED = os.environ.get("AKSHARE_HKUS_LIST_ENABLED", "0").lower() in ("1", "true", "yes")


def _fetch_akshare_with_retry(label, fetcher, attempts=3):
    """Fetch a full-market list with bounded retry and source-specific logging."""
    import akshare as ak

    last = None
    for attempt in range(1, attempts + 1):
        try:
            result = fetcher()
            if result is None or len(result) == 0:
                raise RuntimeError("返回空数据")
            log.info("akshare %s 列表加载成功: %s 条", label, len(result))
            return result
        except ak.RateLimitError:
            # push2 限流期间连续请求会延长封禁，交给列表缓存退避。
            raise
        except Exception as e:
            last = e
            log.warning("akshare %s 列表失败 (%d/%d): %s", label, attempt, attempts, _sanitize_error(e))
            if attempt < attempts:
                time.sleep(min(2 ** (attempt - 1), 4))
    raise RuntimeError(f"akshare {label} 列表连续失败") from last


def _fetch_hk_list():
    """港股列表: AlphaFeed 股票池 (一次调用全市场), 回退 akshare 东财。"""
    if not AKSHARE_HKUS_LIST_ENABLED:
        log.info("港股列表数据源默认关闭，使用已有快照")
        return []
    rows = _fetch_universe_rows(AF_UNIVERSE_HK, "hk", "stock")
    if rows:
        return rows
    import akshare as ak
    df = _fetch_akshare_with_retry("港股", ak.stock_hk_spot_em)
    out = []
    for _, row in df.iterrows():
        code = str(row.get("代码", "")).strip().zfill(5)
        name = str(row.get("名称", "")).strip()
        if code and name:
            out.append({"symbol": f"{code}.HK", "name": name, "code": code, "type": "hk"})
    return out


def _fetch_us_list():
    """美股列表: AlphaFeed 股票池 (一次调用全市场), 回退 akshare 东财。"""
    if not AKSHARE_HKUS_LIST_ENABLED:
        log.info("美股列表数据源默认关闭，使用已有快照")
        return []
    rows = _fetch_universe_rows(AF_UNIVERSE_US, "us", "stock")
    if rows:
        # AF 股票池不带东财市场号。已有匹配项随新目录一起保留，不额外拉全市场。
        known = _cached_us_secids()
        for row in rows:
            ticker = row["symbol"].removesuffix(".US")
            if ticker in known:
                row["em_secid"] = known[ticker]
        return rows
    import akshare as ak
    df = _fetch_akshare_with_retry("美股", ak.stock_us_spot_em)
    out = []
    for _, row in df.iterrows():
        raw = str(row.get("代码", "")).strip().upper()
        prefix, _, ticker = raw.partition(".")
        name = str(row.get("名称", "")).strip()
        if prefix in _US_EM_MARKETS and ticker and name:
            out.append({"symbol": ticker, "name": name, "code": ticker, "type": "us",
                        "em_secid": raw})
    return out


_hkus_universe_perm_denied = not AF_UNIVERSE_ENABLED  # 当前套餐默认无 universe 权限


def _fetch_universe_rows(universe, market_tag, default_type):
    """AF quotes.get(universes=...) 拉一个池的全市场快照 (代码/名称/类型)。

    行类型优先取 AF 的 ext.type (stock/etf/index...), 缺失用 default_type。
    返回 [] 表示该池不可用 (无权限/ID 不对/额度不足), 由调用方回退。
    """
    global _hkus_universe_perm_denied
    if _hkus_universe_perm_denied:
        return []  # 套餐无 universe 权限 (403 永久性), 本进程内不再尝试
    if not af_limits.shared_endpoint_budget("quotes_universe").try_acquire():
        return []
    af = get_af()
    try:
        df = af.quotes.get(universes=[universe], to_dataframe=True)
    except Exception as e:
        msg = str(e)
        if "not available" in msg or "403" in msg or "Permission" in type(e).__name__:
            _hkus_universe_perm_denied = True
            log.warning("AlphaFeed %s universe 无权限, 改用 akshare", market_tag)
        else:
            log.warning("AlphaFeed %s universe 请求失败: %s", market_tag, _sanitize_error(e))
        return []
    if df is None or len(df) == 0:
        log.warning(f"AF universe {universe} 返回空")
        return []
    has_ext_type = "ext.type" in df.columns
    out = []
    for sym, row in df.iterrows():
        s = str(sym).strip().upper()
        name = str(row.get("name") or "").strip()
        if not s or not name:
            continue
        itype = str(row.get("ext.type") or "").strip().lower() if has_ext_type else ""
        out.append({"symbol": s, "name": name, "code": s.split(".")[0],
                    "type": itype if itype in ("stock", "etf", "index", "fund") else default_type})
    log.info(f"AF universe {universe} 列表加载成功: {len(out)} 只")
    return out


_hk_cache = _StaticListCache("港股列表", _HK_LIST_FILE, lambda: _fetch_hk_list())
_us_cache = _StaticListCache("美股列表", _US_LIST_FILE, lambda: _fetch_us_list())


_US_EM_MARKETS = {"105", "106", "107"}  # 与 stock_us_spot_em 的市场范围相同
_us_secid_snapshot = (None, {})
_us_secid_cache = TTLCache(ttl_seconds=STATIC_LIST_TTL)
_us_secid_failures = TTLCache(ttl_seconds=STATIC_LIST_RETRY_DELAY)


def _cached_us_secids():
    """只读已存在的美股目录，绝不从 K 线请求触发全市场刷新。"""
    global _us_secid_snapshot
    rows, _ = _us_cache._cached()
    cached_rows, mapping = _us_secid_snapshot
    if cached_rows is rows:
        return mapping
    known = {}
    for row in rows or ():
        secid = str(row.get("em_secid") or "")
        prefix, _, ticker = secid.partition(".")
        if prefix in _US_EM_MARKETS and ticker == str(row.get("symbol") or "").removesuffix(".US"):
            known[ticker] = secid
    _us_secid_snapshot = (rows, known)
    return known


def _resolve_us_secid(symbol):
    """AKShare 美股历史接口要求东财市场号。旧目录或 AF 裸代码按需查单票。"""
    ticker = symbol.strip().upper().removesuffix(".US")
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,19}", ticker):
        return None
    known = _cached_us_secids().get(ticker) or _us_secid_cache.get(ticker)
    if known:
        return known
    if _us_secid_failures.get(ticker) or _us_secid_failures.get("*"):
        return None
    import requests
    try:
        response = requests.get("https://searchapi.eastmoney.com/api/suggest/get",
                                params={"input": ticker, "type": "14", "count": "10"},
                                timeout=(2, 3), allow_redirects=False)
        if response.status_code in (403, 429):
            _us_secid_failures.set("*", True)
        response.raise_for_status()
        # 同名英股、德股等也可能排在前面，必须精确核对美股市场与完整代码。
        candidates = response.json()["QuotationCodeTable"]["Data"] or []
        valid = {f"{n}.{ticker}" for n in _US_EM_MARKETS}
        matches = {item.get("QuoteID") for item in candidates
                   if item.get("Classify") == "UsStock" and item.get("Code") == ticker
                   and item.get("QuoteID") in valid}
        if len(matches) == 1:
            secid = matches.pop()
            _us_secid_cache.set(ticker, secid)
            return secid
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        log.warning("美股 %s 东财市场号查询失败: %s", ticker, _sanitize_error(e))
    _us_secid_failures.set(ticker, True)
    return None


def _load_universe(attr, nonblocking=False):
    """港/美股列表 (内存 + 磁盘, 24h TTL, 过期后台刷新); 取不到返回 []。"""
    cache = _hk_cache if attr == "hk" else _us_cache
    if not AKSHARE_HKUS_LIST_ENABLED and _hkus_universe_perm_denied:
        # 当前账号未开通 AlphaFeed universe，且 akshare 列表默认关闭：只读已有快照。
        rows, _ = cache._cached()
        return rows or []
    return cache.get(nonblocking=nonblocking)


SEARCH_MAX_RESULTS = 50           # 下拉返回上限 (前端一屏约 18 条, 可滚动)
SEARCH_INDEX_FILE = SCRIPT_DIR / ".cache" / "search_catalog.sqlite3"


def _build_search_index():
    """Build and atomically publish the local FTS5 catalogue from cached lists."""
    try:
        import factors
        if not factors.heavy_lock.acquire(blocking=False):
            log.info("搜索索引跳过: 重任务占用中")
            return 0
    except Exception:
        factors = None
    try:
        try:
            import memguard
            memguard.log_rss(log, "搜索索引开始")
        except Exception:
            pass
        stocks = _load_stock_list()
        _load_index_cache()
        rows = [{"symbol": s["symbol"], "name": s["name"], "code": s["code"],
                 "type": "etf" if _is_etf(s["symbol"]) else "stock"} for s in stocks]
        rows.extend({"symbol": sym, "name": name, "code": sym.split(".")[0], "type": "index"}
                    for sym, name in _index_names.items())
        rows.extend(_load_universe("hk"))
        rows.extend(_load_universe("us"))
        if not rows:
            return 0
        count = search_index.build_index(rows, SEARCH_INDEX_FILE)
        log.info("已发布本地搜索索引: %s 条", count)
        try:
            import memguard
            memguard.log_rss(log, "搜索索引结束")
        except Exception:
            pass
        return count
    finally:
        if factors is not None:
            factors.heavy_lock.release()


def _search_catalog_status():
    """Report actual source freshness without fetching or refreshing any source."""
    now = time.time()
    sources = []
    for key, label, cache in (("cn", "A股/基金", _stock_cache),
                              ("index", "沪深指数", _index_cache),
                              ("hk", "港股", _hk_cache),
                              ("us", "美股", _us_cache)):
        rows, ts = cache._snapshot
        available = bool(rows)
        sources.append({"key": key, "label": label,
                        "updated_at": ts if available else None,
                        "state": "unavailable" if not available else
                                 "stale" if now - ts >= cache.ttl else "ready",
                        "refresh_failed": bool(cache._fail_at)})
    index_ts = search_index.index_timestamp(SEARCH_INDEX_FILE)
    return {"sources": sources,
            "complete": all(s["state"] == "ready" for s in sources),
            "index_ready": bool(index_ts),
            "index_updated_at": index_ts,
            "coverage_note": "指数目录目前覆盖沪深指数，尚未包含完整港美指数。"}


# 结果分组顺序: 股票(含港/美) > ETF > 指数; 组内再按匹配分, 同分 A股 > 港 > 美
_SEARCH_TYPE_RANK = {"etf": 1, "fund": 1, "index": 2}
_SEARCH_MARKET_RANK = {"cn": 0, "hk": 1, "us": 2}

# 完整代码的书写形式: 000070.SZ / sz000070 / sh.600000 / 00700.HK / AAPL.US / 600000
# 分组: 交易所前缀 / 前缀后的分隔符 / 主体 / 后缀
_SEARCH_CODE_RE = re.compile(
    r"^(?:(SH|SZ|BJ|HK|US)([.\-]?))?([0-9]{4,6}|[A-Z]{1,6})(?:[.\-](SH|SZ|BJ|HK|US))?$")


def _search_query_keys(query):
    """用户输入 → 比对键, 按优先级: 完整 symbol / 裸代码 / 原串。

    只识别带交易所标记的输入 (后缀 000070.SZ、前缀 sz000070/sh.600000);
    裸代码与中文名原样返回, 不改变既有命中口径。全角字符按 NFKC 归一
    (中文输入法下打出的 ００００７０.ＳＺ 也能命中)。
    """
    raw = unicodedata.normalize("NFKC", str(query or "")).strip()
    keys = [raw.lower()]
    m = _SEARCH_CODE_RE.match(raw.upper().replace(" ", ""))
    if not m:
        return keys
    pre, sep, code, suf = m.group(1), m.group(2), m.group(3).lower(), m.group(4)
    if suf:
        keys.insert(0, f"{code}.{suf.lower()}")
    elif pre:
        # 无后缀时不做交易所推断: 裸代码/字母代码交给原串键, 免得改变既有命中口径。
        # 前缀无分隔符且主体是字母时也不拆 (SHOP/SHEL 这类美股字母代码会被吃掉);
        # 带 '.'/'-' 分隔符视为用户显式表达前缀意图 (US.AAPL)。
        if not (code.isdigit() or sep):
            return keys
        keys.insert(0, code if pre == "US" else f"{code}.{pre.lower()}")
    else:
        return keys
    # 裸代码兜底 (索引的 code 列不带后缀): 只对 6 位数字或字母代码加 —— 4/5 位代码
    # 当子串会误命中 6 位 A 股代码 (00700 ⊂ 000700), 港美股分别靠完整 symbol / 字母键命中。
    if code.isalpha() or len(code) == 6:
        keys.insert(1, code)
    return list(dict.fromkeys(keys))


def _search_norm(value):
    """候选字段与查询键同一口径归一 (NFKC + 小写)。

    归一必须两边都做: 只归查询会把 "万科Ａ" 变成 "万科a", 而库里的名称是全角 "万科Ａ",
    于是索引精确命中的行反被打成 0 分丢掉 (同时全角/半角两种写法也才能互相命中)。
    """
    text = str(value or "")
    if text.isascii():        # ASCII 是 NFKC 的不动点, 兜底扫描要过全量列表, 省掉这次归一
        return text.lower()
    return unicodedata.normalize("NFKC", text).lower()


def _search_score(name, code, symbol, q):
    """单词评分: 名称/代码/symbol 精确 > 名称前缀 > 代码前缀 > 名称包含 > 代码包含。

    symbol 也要参与比对: 索引里的 code 是裸代码 (000070), 但用户常输入完整代码
    (000070.SZ), 只比 name/code 会把精确命中完整代码的行判成 0 分丢掉。
    """
    if name == q or code == q or symbol == q:
        return 200
    if name.startswith(q):
        return 150
    if code.startswith(q) or symbol.startswith(q):
        return 100
    if q in name:
        return 50
    if q in code or q in symbol:
        return 30
    return 0


def _search_stocks(query):
    """模糊搜索: 名称/代码精确 > 名称前缀 > 代码前缀 > 名称包含 > 代码包含。

    覆盖 A股/基金/指数/港股/美股; 结果带 type (stock/etf/index/hk/us)。
    排序为 股票(含港/美) > ETF > 指数, 组内按匹配分, 同分 A股 > 港 > 美。
    """
    keys = _search_query_keys(query)

    def rank(row):
        fields = [_search_norm(row[field]) for field in ("name", "code", "symbol")]
        score = max(_search_score(*fields, key) for key in keys)
        return (_SEARCH_TYPE_RANK.get(row.get("type"), 0), -score,
                _SEARCH_MARKET_RANK.get(_symbol_market(row["symbol"]), 0), row["symbol"])

    indexed_by_symbol = {}
    for key in keys:
        for row in search_index.search(SEARCH_INDEX_FILE, key, limit=SEARCH_MAX_RESULTS, rank=rank):
            indexed_by_symbol.setdefault(row["symbol"], row)
    indexed = list(indexed_by_symbol.values())
    stocks = indexed if indexed else _load_stock_list(nonblocking=True)
    universe = [{"symbol": s["symbol"], "name": s["name"], "code": s["code"],
                 "type": s.get("type") if indexed and s.get("type") else
                         ("etf" if _is_etf(s["symbol"]) else "stock")} for s in stocks]
    if not indexed:
        _load_index_cache(nonblocking=True)
    if not indexed and _index_names:
        for sym, name in _index_names.items():
            universe.append({"symbol": sym, "name": name,
                             "code": sym.split(".")[0], "type": "index"})
    hk_rows = [] if indexed else _load_universe("hk", nonblocking=True)
    us_rows = [] if indexed else _load_universe("us", nonblocking=True)
    universe.extend(hk_rows)
    universe.extend(us_rows)

    scored = []
    for row in universe:
        key = rank(row)
        if key[1] < 0:
            scored.append((key, row))
    scored.sort(key=lambda item: item[0])
    results = [row for _, row in scored[:SEARCH_MAX_RESULTS]]
    return [{"symbol": r["symbol"], "name": r["name"], "code": r["code"], "type": r.get("type", "stock")}
            for r in results]


# ── JSON 编码 ──
class NumpyEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, (np.integer,)):
            return int(obj)
        if isinstance(obj, (np.floating,)):
            if np.isnan(obj) or np.isinf(obj):
                return None
            return float(obj)
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        if isinstance(obj, pd.Timestamp):
            return str(obj)
        if isinstance(obj, dt_mod.datetime):
            return obj.isoformat(sep=" ", timespec="seconds")
        if isinstance(obj, dt_mod.date):
            return obj.isoformat()
        if isinstance(obj, dec_mod.Decimal):
            return float(obj)
        return super().default(obj)


def _safe_float(v):
    if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _safe_int(v):
    if v is None:
        return None
    try:
        return int(v)
    except (ValueError, TypeError):
        return None


def _safe_epoch(v):
    """快照时间戳规整为 epoch 秒; 毫秒自动降级, 无法解析/不在合理区间返回 None。

    防住 14 位紧凑日期串 (如 20260911150000) 被误当毫秒: 归一后若不在
    [2001, 2096] 的 epoch 区间则视为无效, 避免误判快照日期。
    """
    f = _safe_float(v)
    if f is None or f <= 0:
        return None
    if f > 1e12:            # 毫秒
        f /= 1000.0
    if not (1e9 <= f <= 4e9):
        return None
    return f


# ── 股票代码标准化 ──
def _symbol_market(symbol):
    """市场归类: cn (A股/ETF/指数, 默认) / hk (港股, 5位数字代码) / us (美股字母代码)。"""
    s = str(symbol).upper().strip()
    if s.endswith(".HK"):
        return "hk"
    if s.endswith(".US"):
        return "us"
    code = s.split(".")[0]
    if code.isalpha() and 1 <= len(code) <= 6:
        return "us"
    if code.isdigit() and len(code) == 5:
        return "hk"
    return "cn"


def _instrument_is_index(symbol, market=None):
    """True 为指数，False 为已确认的普通标的，None 为目录与元数据均未确认。"""
    if symbol == "000001.SH":
        return True
    if symbol == "000001.SZ":
        return False
    if _is_index_symbol(symbol):
        return True
    instrument_type = (peek_instrument_meta(symbol) or {}).get("type")
    if instrument_type == "index":
        return True
    if instrument_type in ("stock", "etf", "fund"):
        return False
    cache = {"cn": _stock_cache, "hk": _hk_cache, "us": _us_cache}[market or _symbol_market(symbol)]
    rows, _ = cache._cached()
    for row in rows or ():
        if row["symbol"] == symbol:
            return row.get("type") == "index"
    return None


# 港/美股 AF 快照预算 (env 可调)
_hkus_quote_bucket = feed.TokenBucket(rate_per_min=int(os.environ.get("HKUS_AF_QUOTE_PER_MIN", "8")))
_hkus_lock = threading.Lock()


def normalize_symbol(raw):
    """将用户输入标准化为带交易所后缀的 symbol 格式 (如 000001.SZ)。

    除裸代码外还接受带交易所标记的写法: 后缀式 000070.sz / 600000.SH,
    前缀式 SH600000 / sz000070 / sh.600000 / HK00700 / US.AAPL。
    """
    raw = raw.strip().upper()
    if raw.endswith((".SH", ".SZ", ".BJ", ".HK")):
        return raw
    if raw.endswith(".US"):
        return raw[:-3]
    # 交易所前缀: 无分隔符时只认纯数字主体 (否则 SHOP/SHEL 这类美股字母代码会被吃掉),
    # 带 '.'/'-' 分隔符则视为用户显式表达前缀意图 (US.AAPL)。
    m = re.match(r"^(SH|SZ|BJ|HK|US)([.\-]?)([A-Z0-9]+)$", raw)
    if m and (m.group(2) or m.group(3).isdigit()):
        ex, body = m.group(1), m.group(3)
        if ex == "US":
            return body
        return body if body.endswith("." + ex) else f"{body}.{ex}"
    if re.fullmatch(r"[A-Z]{1,6}\.[A-Z]", raw):
        return raw  # 美股类别股的后缀是代码的一部分，例如 BRK.B
    code0 = raw.split(".")[0]
    if code0.isalpha() and 1 <= len(code0) <= 6:
        return code0  # 美股字母代码
    if code0.isdigit() and len(code0) == 5:
        return code0 + ".HK"  # 港股 5 位数字
    if raw.startswith(("60", "68")):
        return f"{raw}.SH"
    if raw.startswith(("00", "30", "20")):
        return f"{raw}.SZ"
    if raw.startswith(("4", "8", "9")):
        return f"{raw}.BJ"
    if raw.startswith("5"):                    # 上交所基金 (50/51/52/53/55/56/58/59...)
        return f"{raw}.SH"
    if raw.startswith(("15", "16", "18")):     # 深交所基金 (LOF/ETF/封闭式)
        return f"{raw}.SZ"
    # 默认尝试 SH
    return f"{raw}.SH"


def _row_to_daily_bar(d, row):
    """把 K 线行转成 get_daily_bar 返回 dict；无效返回 None。"""
    vol = row.get("volume")
    try:
        volume = int(vol) if vol is not None and not (isinstance(vol, float) and (np.isnan(vol) or np.isinf(vol))) else 0
    except (TypeError, ValueError):
        volume = 0
    high = _safe_float(row.get("high"))
    low = _safe_float(row.get("low"))
    if high is None or low is None:
        return None
    return {
        "date": d.isoformat(),
        "open": _safe_float(row.get("open")),
        "high": high,
        "low": low,
        "close": _safe_float(row.get("close")),
        "volume": volume,
    }


def _last_bar_date(df):
    """取日K DataFrame 最后一根 bar 的 date; 无效返回 None。"""
    from datetime import date as _date

    if df is None or len(df) == 0:
        return None
    last_idx = df.index[-1]
    try:
        if hasattr(last_idx, "date"):
            return last_idx.date()
        return _date.fromisoformat(str(last_idx)[:10])
    except (ValueError, TypeError):
        return None


def _strip_today_bar_df(df):
    """日K: 去掉末根「今天」bar，避免当日 OHLCV 写入缓存 (默认 dirty)。"""
    if df is None or len(df) == 0:
        return df
    today = market_hours.now().date()
    last = _last_bar_date(df)
    if last is not None and last == today:
        # 仅收盘后视为终值可落盘; 盘中/午休(BAR_READY 但非 closed)都剥掉,
        # 避免把不完整的当日 bar 当终值写进磁盘缓存 (午休 in_session=False 曾是陷阱)
        if market_hours.session_phase() == "closed" and not df.attrs.get("unconfirmed_close"):
            return df
        return df.iloc[:-1].copy()
    return df


def _apply_quote_bar_to_df(df, quote_bar):
    """把 quote_bar dict 写入 df 末行 (已有今天) 或 append 新行。"""
    ts = pd.Timestamp(str(quote_bar["date"])[:10])
    row = {
        "open": quote_bar["open"],
        "high": quote_bar["high"],
        "low": quote_bar["low"],
        "close": quote_bar["close"],
        "volume": quote_bar["volume"],
    }
    if "amount" in df.columns:
        amt = quote_bar.get("amount")
        row["amount"] = float(amt) if amt is not None else float("nan")
    meta = {
        "timestamp": quote_bar.get("_quote_timestamp"),
        "revision": quote_bar.get("_quote_revision"),
    }
    last_date = _last_bar_date(df)
    if last_date is not None and last_date == ts.date():
        for col, val in row.items():
            if col in df.columns:
                df.iloc[-1, df.columns.get_loc(col)] = val
        df.attrs["today_quote_meta"] = meta
        df.attrs["unconfirmed_close"] = quote_bar.get("_unconfirmed_close", False)
        return df
    new_row = pd.DataFrame([row], index=[ts])
    for col in df.columns:
        if col not in new_row.columns:
            new_row[col] = float("nan") if col == "amount" else 0.0
    out = pd.concat([df, new_row]).sort_index()
    out.index.name = df.index.name or "trade_date"
    out.attrs["today_quote_meta"] = meta
    out.attrs["unconfirmed_close"] = quote_bar.get("_unconfirmed_close", False)
    return out


def _maybe_append_today_bar(symbol, df, timing=None, fresh=True, wait_for_budget=False):
    """日K: 用实时快照补/刷新当日 bar。

    交易日只要快照可用就覆盖末根「今天」OHLCV (盘中/收盘后一致);
    快照不可用 (非交易日/停牌 volume=0/网络/高低缺) 时原样返回源 bar。
    fresh 透传给 _daily_bar_from_quote (见其 docstring)。
    """
    if df is None or len(df) == 0:
        return df
    today = market_hours.now().date()
    if not market_hours.is_trading_day(today.strftime("%Y-%m-%d")):
        return df
    if market_hours.session_phase() not in market_hours.BAR_READY_PHASES:
        # 盘前/集合竞价的快照是上一交易日残留 (volume 可能 >0), 拼出来会凭空
        # 多一根"今日"bar。必须用 not in 判定: 写成 == "pre" 会漏掉 auction。
        return df
    last_date = _last_bar_date(df)
    if last_date is None:
        return df
    if last_date > today:
        return df
    quote_bar = _daily_bar_from_quote(symbol, today, timing=timing, fresh=fresh,
                                      wait_for_budget=wait_for_budget)
    if not quote_bar:
        # 盘中本该有今日 bar 但快照没拿到: 标上, 让 tail 不要把这份残缺结果缓存住。
        if last_date < today:
            df.attrs["today_bar_missing"] = True
        return df
    if quote_bar.get("_unconfirmed_close") and last_date == today:
        return df
    return _apply_quote_bar_to_df(df, quote_bar)


# 图表拼当日 bar 时, 快照锁被 SSE/tail 占着就等这么久再读缓存。
_CHART_QUOTE_WAIT_SEC = 1.5


_NO_QUOTE = object()


def _daily_bar_from_quote(symbol, target, timing=None, fresh=True, for_trade=False,
                          quote=_NO_QUOTE, wait_for_budget=False):
    """历史日K尚无当天 bar 时, 用实时快照拼一根 (仅今天 + 交易日 + 成交量>0)。

    fresh=False 复用 quote_cache (TTL 1.25s), 不再每次强制走网络: 图表路径用,
    因为实测该强制往返在 0~700ms 抖动, 是热路径上仅剩的耗时来源。当日 bar 仍
    完全由后端快照产出, 只是允许最多旧 1.25s。

    图表路径拿锁最多等 _CHART_QUOTE_WAIT_SEC: 首屏 kline/tail/SSE 会同时抢
    同一把非阻塞锁, 抢不到且缓存是冷的就会缺当日 bar。等到在飞请求把快照写入
    缓存后再读, 不必为此再打一次上游。

    成交校验等对「当天终值」敏感的调用方 (market.get_daily_bar) 必须保持
    fresh=True —— 当日 bar 不准曾导致买入价被误拒 (见 docs/known-issues.md #1)。
    """
    def unavailable(reason):
        if for_trade:
            log.warning("成交当日快照不可用 symbol=%s date=%s reason=%s",
                        symbol, target.isoformat(), reason)
        return None

    today = market_hours.now().date()
    if target != today:
        return None
    if _symbol_market(symbol) != "cn" and not market_hours.calendar_available(today):
        # 港美股成交校验仍可按交易所日期匹配未复权日 K，不能用残留快照作凭据。
        return None
    if not market_hours.is_trading_day(today.strftime("%Y-%m-%d")):
        return unavailable("非交易日")
    phase = market_hours.session_phase()
    if phase not in market_hours.BAR_READY_PHASES:
        # 盘前/集合竞价不拼当日 bar (快照为上一交易日残留)
        return unavailable("当日bar未成型")
    # 观测: 该往返的耗时即 quote_ms, 是 /api/kline 关键路径上的网络成本
    if quote is not _NO_QUOTE:
        q = quote
    else:
        import quote_snapshots
        with perf.Span(timing, "quote_ms"):
            if for_trade:
                q = fetch_trade_quote(symbol)
            elif quote_snapshots.current():
                q = fetch_display_quotes([symbol], live_info=False).get(normalize_symbol(symbol))
            else:
                q = fetch_quotes([symbol], fresh=fresh, wait_for_lock=_CHART_QUOTE_WAIT_SEC,
                                 wait_for_budget=bool(wait_for_budget) and not fresh).get(normalize_symbol(symbol))
    if not q:
        return unavailable("未取到快照")
    # 快照自带交易所时间戳时校验日期: 挡住盘前/停牌等陈旧快照被当今日
    ts = q.get("timestamp")
    if ts is None and not for_trade:
        import quote_snapshots
        if quote_snapshots.current():
            return unavailable("缺少行情时间")
    if q.get("quote_trade_date") and q["quote_trade_date"] != target.isoformat():
        return unavailable("快照交易日不匹配")
    if phase == "break" and q.get("quote_status") == "last_quote":
        return unavailable("无上午连续竞价快照")
    if ts is not None:
        try:
            exchange_time = dt_mod.datetime.fromtimestamp(
                float(ts), dt_mod.timezone(dt_mod.timedelta(hours=8))
            )
        except (TypeError, ValueError, OSError, OverflowError):
            return unavailable("快照时间无效")
        if exchange_time.date() != today:
            return unavailable(f"快照日期为{exchange_time.date().isoformat()}")
        if not for_trade and market_hours.session_phase(exchange_time) not in market_hours.BAR_READY_PHASES:
            return unavailable("快照早于连续竞价开盘")
    high = _safe_float(q.get("high"))
    low = _safe_float(q.get("low"))
    if high is None or low is None:
        return unavailable("快照缺少有效最高/最低价")
    vol = q.get("volume")
    try:
        volume = int(vol) if vol is not None else 0
    except (TypeError, ValueError):
        volume = 0
    if volume <= 0:
        return unavailable("快照成交量为0或无效")
    close = _safe_float(q.get("last_price"))
    if close is None:
        close = _safe_float(q.get("open"))
    raw_ts = q.get("timestamp")
    try:
        quote_ts = float(raw_ts) if raw_ts is not None else None
    except (TypeError, ValueError):
        quote_ts = None
    raw_rev = q.get("_revision")
    try:
        quote_rev = int(raw_rev) if raw_rev is not None else None
    except (TypeError, ValueError):
        quote_rev = None
    return {
        "date": target.isoformat(),
        "open": _safe_float(q.get("open")),
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "amount": _safe_float(q.get("amount")),
        "_quote_timestamp": quote_ts,
        "_quote_revision": quote_rev,
        "_unconfirmed_close": phase == "closed" and "quote_status" in q,
    }


def _daily_lookback_count(today, target):
    """回溯交易日约 = 自然日*1.6 + 缓冲；下限 30、上限 1500。"""
    natural = max((today - target).days + 10, 30)
    return min(max(int(natural * 1.6) + 20, 30), 1500)


def _index_daily_bars(df, wanted):
    """从日K DataFrame 抽出 wanted (datetime.date) 对应的 bar。"""
    from datetime import date as _date

    found = {}
    if df is None or len(df) == 0 or not wanted:
        return found
    for idx, row in df.iterrows():
        try:
            if hasattr(idx, "date"):
                d = idx.date()
            else:
                d = _date.fromisoformat(str(idx)[:10])
        except (ValueError, TypeError):
            continue
        iso = d.isoformat()
        if d not in wanted or iso in found:
            continue
        bar = _row_to_daily_bar(d, row)
        if bar is not None:
            found[iso] = bar
        if len(found) == len(wanted):
            break
    return found


def get_daily_bar(symbol, date_str):
    """取指定交易日日K: {date, open, high, low, close, volume}；无该日 bar 返回 None。

    历史接口 (麦蕊 stock_history / 基金日K) 盘中往往尚无当天完整 bar;
    若 date 为今天且为交易日, 回退到实时快照 open/high/low/last_price/volume。
    """
    from datetime import date as _date

    symbol = normalize_symbol(symbol)
    try:
        target = _date.fromisoformat(str(date_str)[:10])
    except (ValueError, TypeError):
        return None

    today = market_hours.now().date()
    # 当日: 历史源(如麦蕊)当日 bar 可能是盘中滞后/部分成交快照; 收盘后
    # in_session()=False, _maybe_append_today_bar 不再用实时快照覆盖, 会残留
    # 滞后 low/high (曾致 601058.SH 买入价 14.20 被 [14.30, 14.64] 误拒)。
    # 故当日一律以实时快照为准, 快照失败再退回历史 bar。
    if target == today:
        quote_bar = _daily_bar_from_quote(symbol, target, for_trade=True)
        if quote_bar is not None:
            return quote_bar

    count = _daily_lookback_count(today, target)

    df = None
    try:
        # 成交校验必须未复权真实价 (拆分前 OHLC 不能被 ÷N)
        df, _ = fetch_kline(symbol, "1d", count, adjust="none")
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning(f"get_daily_bar 失败 {symbol} {date_str}: {e}")

    bar = _index_daily_bars(df, {target}).get(target.isoformat())
    if bar is not None:
        return bar

    quote_bar = _daily_bar_from_quote(symbol, target)
    if quote_bar is not None:
        return quote_bar

    return None


def get_daily_bars(symbol, dates):
    """一次取多日未复权日K。返回 {YYYY-MM-DD: bar 或 None}，缺档为 None。

    含今天时最多取一次成交快照。其余日期按最旧日拉一根日K，且不拼当日快照，
    避免批次校验对每条腿各刷一次行情。
    """
    from datetime import date as _date

    symbol = normalize_symbol(symbol)
    ordered = []
    seen = set()
    for raw in dates:
        try:
            d = _date.fromisoformat(str(raw)[:10])
        except (ValueError, TypeError):
            continue
        if d not in seen:
            seen.add(d)
            ordered.append(d)
    out = {d.isoformat(): None for d in ordered}
    if not ordered:
        return out

    today = market_hours.now().date()
    if today in seen:
        quote_bar = _daily_bar_from_quote(symbol, today, for_trade=True)
        if quote_bar is not None:
            out[today.isoformat()] = quote_bar
            if seen == {today}:
                return out

    missing = [d for d in ordered if out[d.isoformat()] is None]
    count = _daily_lookback_count(today, min(missing))
    df = None
    try:
        df, _, _ = fetch_kline_ex(
            symbol, "1d", count, adjust="none", append_today=False,
        )
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning(f"get_daily_bars 失败 {symbol}: {e}")
    for iso, bar in _index_daily_bars(df, set(missing)).items():
        if out.get(iso) is None:
            out[iso] = bar
    return out


_DAILY_BARS_BATCH = 100


def get_final_daily_bars(symbols, day):
    """按交易日取未复权日 K。当日源可能滞后，须用收市后的交易所行情或盘后仓核对。"""
    import daily_chart_store

    target = dt_mod.date.fromisoformat(day)
    now = market_hours.now()
    end = dt_mod.datetime.combine(target, dt_mod.time(15))
    if now < end or not market_hours.is_trading_day(day):
        return {}
    cst = dt_mod.timezone(dt_mod.timedelta(hours=8))
    close_ts = end.replace(tzinfo=cst).timestamp()
    now_ts = now.replace(tzinfo=cst).timestamp()
    end_ms = int(close_ts * 1000)
    bars = {}
    published = daily_chart_store.current_as_of()
    store = daily_chart_store.open_store() if published and published >= day else None
    for market, batch in feed.market_batches(symbols):
        try:
            _take_af_market_kline_token(market)
            _take_af_daily_kline_token(batch[0])
            frames = get_af().klines.batch(batch, period="1d", count=20, adjust=_af_adjust("none"),
                                         end_time=end_ms, to_dataframe=True) or {}
        except Exception as exc:
            log.warning("收盘日K未就绪 %s %s: %s", day, batch[0], _sanitize_error(exc))
            continue
        for symbol in batch:
            frame = frames.get(symbol)
            if frame is None or not {"open", "high", "low", "close", "volume"}.issubset(frame):
                continue
            df = _normalize(frame, min_bars=1, preserve_ohlc=True)
            if df is None or not isinstance(df.index, pd.DatetimeIndex):
                continue
            df = df[~df.index.duplicated(keep="last")].sort_index()
            matched = df[df.index.strftime("%Y-%m-%d") == day]
            if matched.empty:
                # 停牌常常没有占位 K。两个历史源都覆盖该段且都没有成交，
                # 才能结清这个交易日，让复牌后的检查继续。
                if target >= now.date() or df.index.min().date() >= target:
                    continue
                history = store.frame(symbol) if store and published > day else None
                if history is None:
                    # 独立运行监控时可能没有本地图表仓。只在缺少未复权日K时
                    # 取另一口径，区分真实停牌缺档和暂时落后的历史数据。
                    try:
                        count = _daily_lookback_count(now.date(), target)
                        history = fetch_af_history(symbol, "1d", count, "forward", int(now_ts * 1000))
                    except Exception as exc:
                        log.warning("收盘缺档尚待核对 %s %s: %s", symbol, day, _sanitize_error(exc))
                        continue
                target_stamp = pd.Timestamp(day)
                if history is not None and not history.empty:
                    covers = history.index.min() < target_stamp < history.index.max()
                    if covers and (target_stamp not in history.index or history.at[target_stamp, "volume"] == 0):
                        bars[symbol] = {"date": day, "volume": 0}
                continue
            row = matched.iloc[-1]
            if pd.isna(row["volume"]) or not np.isfinite(row["volume"]) or row["volume"] < 0:
                continue
            if row["volume"] == 0:
                bars[symbol] = {"date": day, "volume": 0}
                continue
            bar = _row_to_daily_bar(target, row)
            if bar is None:
                continue
            bar["prev_close"] = _safe_float(row.get("prev_close", row.get("pre_close")))
            bar["limit_down"] = _safe_float(row.get("limit_down"))
            prior = df[(df.index < matched.index[-1]) & (df["volume"] > 0)]
            bar["prior_raw_close"] = _safe_float(prior["close"].iloc[-1]) if not prior.empty else None
            bars[symbol] = bar
    if target != now.date() or not bars:
        return bars
    # 只有发布的当日仓可以作证，图表路径拼接的当日快照可能仍是盘中价。
    confirmed = {}
    for symbol, bar in bars.items():
        frame = store.frame(symbol) if store else None
        if frame is not None and pd.Timestamp(day) in frame.index:
            final = frame.loc[pd.Timestamp(day)]
            same_volume_status = (bar["volume"] == 0) == (final["volume"] == 0)
            if same_volume_status and (not bar["volume"] or all(
                    bar[k] is not None and np.isclose(bar[k], final[k], atol=.0005, rtol=0)
                    for k in ("open", "high", "low", "close"))):
                confirmed[symbol] = bar
    missing = [s for s in bars if s not in confirmed]
    if missing:
        quotes = fetch_quotes(missing, fresh=True, only_requested=True)
        for symbol, quote in quotes.items():
            ts = _safe_epoch(quote.get("timestamp"))
            if symbol not in missing or not ts or not close_ts <= ts <= now_ts:
                continue
            bar = bars[symbol]
            if not bar["volume"] and quote.get("volume") == 0:
                confirmed[symbol] = bar
            elif bar["volume"] and (quote.get("volume") or 0) > 0 and all(
                   bar[k] is not None and quote.get(q) is not None
                   and np.isclose(bar[k], quote[q], atol=.0005, rtol=0)
                   for k, q in (("open", "open"), ("high", "high"), ("low", "low"), ("close", "last_price"))):
                confirmed[symbol] = {**bar, "prev_close": quote.get("prev_close") or bar["prev_close"]}
    return confirmed


def _daily_none_cache_key(symbol):
    """未复权日K磁盘缓存的复权口径与数据源链, 与 fetch_kline_ex 一致。"""
    adj = kline_source.normalize_adjust("none")
    tag = kline_source.chain_tag(_kline_category(symbol, "1d"))
    return adj, tag


def _daily_none_ttl():
    now = market_hours.now()
    # 盯市的历史日期已经过核验。今日时段未知时保守使用短 TTL。
    if not market_hours.calendar_available(now) or market_hours.is_live(now):
        return KLINE_DISK_TTL_SEC
    return KLINE_DISK_TTL_OFF_SEC


def _read_daily_none_cache(symbol, count):
    adj, tag = _daily_none_cache_key(symbol)
    cached = _disk_cache.get(symbol, "1d", count, _daily_none_ttl(), adjust=adj, chain_tag=tag)
    if not cached:
        return None
    df = _normalize(pd.DataFrame(cached.get("data") or []), prefer_time=False)
    return df


def _write_daily_none_cache(symbol, count, df):
    if df is None or len(df) == 0:
        return
    cache_df = _strip_today_bar_df(df)
    if cache_df is None or len(cache_df) == 0:
        return
    if count and len(cache_df) > count:
        cache_df = cache_df.tail(count)
    out = cache_df.reset_index()
    if out.columns[0] != "trade_date":
        out = out.rename(columns={out.columns[0]: "trade_date"})
    payload = {
        "generated_date": market_hours.now().date().isoformat(),
        "name": symbol,
        "source": "alphafeed",
        "data": json.loads(out.to_json(orient="records", date_format="iso")),
    }
    adj, tag = _daily_none_cache_key(symbol)
    try:
        _disk_cache.set(symbol, "1d", count, payload, adjust=adj, chain_tag=tag)
    except Exception:
        pass


MTM_QUOTE_WAIT_SEC = 2.0
_mtm_upstream_slots = threading.BoundedSemaphore(2)


def _mtm_read_before(deadline, fn, *args, **kwargs):
    """Bound each provider call by the same request deadline and cap detached work."""
    if time.monotonic() >= deadline or not _mtm_upstream_slots.acquire(blocking=False):
        raise TimeoutError("盯市行情繁忙或等待已截止")
    result = Future()

    def read():
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError("盯市行情等待已截止")
            result.set_result(fn(*args, **kwargs))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _mtm_upstream_slots.release()

    try:
        threading.Thread(target=read, daemon=True, name="mtm-price").start()
    except BaseException:
        _mtm_upstream_slots.release()
        raise
    return result.result(timeout=max(0.0, deadline - time.monotonic()))


def _wait_daily_kline_token(deadline):
    """Multiple batches share one request deadline, including SQLite lock waits."""
    import factors
    bucket = factors.daily_kline_bucket()
    while (remaining := deadline - time.monotonic()) > 0:
        if bucket.try_acquire(lock_wait_s=min(remaining, FOREGROUND_LOCK_WAIT_S)):
            return True
        rate = getattr(bucket, "rate", None)
        wait = 1.0 / rate if isinstance(rate, (int, float)) and rate > 0 else 1.0
        time.sleep(max(0.0, min(wait, deadline - time.monotonic())))
    return False


def _mtm_daily_batch(chunk, count, deadline):
    params = {}
    now = market_hours.now()
    if not market_hours.calendar_available(now):
        # 仅回源至请求的历史末日，不获取或缓存未经核验的今日行情。
        last = max(day for _, _, dates in chunk for day in dates)
        if last >= now.date():
            raise market_hours.CalendarUnavailable("交易日历不可用，已暂停当日盯市")
        end = dt_mod.datetime.combine(last, dt_mod.time(15), tzinfo=kline_source.exchange_zone("cn"))
        params["end_time"] = int(end.timestamp() * 1000)
    if not _wait_daily_kline_token(deadline):
        raise TimeoutError("盯市日K额度等待已截止")
    symbols = [symbol for _, symbol, _ in chunk]
    frames = get_af().klines.batch(symbols, period="1d", count=count,
                                  adjust=_af_adjust("none"), to_dataframe=True, **params) or {}
    result = {}
    for own_count, symbol, _ in chunk:
        df = _normalize(frames.get(symbol), prefer_time=False)
        if df is not None:
            if "end_time" not in params:  # 截短的历史不能覆盖同一 count 的最新行情缓存。
                _write_daily_none_cache(symbol, own_count, df)
            result[symbol] = df
    return result


def get_daily_bars_many(symbol_dates, *, deadline=None):
    """一次取多标的未复权日K。``symbol_dates`` 为 ``{symbol: [YYYY-MM-DD, ...]}``。

    返回 ``{symbol: {date: bar 或 None}}``。历史日K按最多 100 只一批走
    ``af.klines.batch`` (与因子库共用日K批量额度, 分析页会等待令牌)。
    含今天时各标的单独取成交快照; 仅今天的标的不再拉历史。
    """
    from datetime import date as _date

    if deadline is None:
        deadline = time.monotonic() + MTM_QUOTE_WAIT_SEC
    wanted = {}
    for raw_symbol, raw_dates in (symbol_dates or {}).items():
        symbol = normalize_symbol(raw_symbol)
        days = []
        seen = set()
        for raw in raw_dates or []:
            try:
                day = _date.fromisoformat(str(raw)[:10])
            except (ValueError, TypeError):
                continue
            if day not in seen:
                seen.add(day)
                days.append(day)
        if days:
            wanted.setdefault(symbol, [])
            for day in days:
                if day not in wanted[symbol]:
                    wanted[symbol].append(day)
    if not wanted:
        return {}

    today = market_hours.now().date()
    out = {symbol: {day.isoformat(): None for day in days} for symbol, days in wanted.items()}
    need_today = [symbol for symbol, days in wanted.items() if today in days]
    quotes = {}
    if need_today and market_hours.is_trading_day(today.strftime("%Y-%m-%d")):
        try:
            quotes = _mtm_read_before(deadline, fetch_quotes, need_today, fresh=True,
                                      wait_for_lock=max(0.0, deadline - time.monotonic()), for_trade=True)
        except Exception as exc:
            log.warning("盯市当日快照失败 n=%s: %s", len(need_today), type(exc).__name__)
    for symbol in need_today:
        quote_bar = _daily_bar_from_quote(symbol, today, quote=quotes.get(symbol))
        if quote_bar is not None:
            out[symbol][today.isoformat()] = quote_bar

    pending = []
    fallback = []
    for symbol, days in wanted.items():
        missing = [day for day in days if out[symbol][day.isoformat()] is None]
        if not missing:
            continue
        count = _daily_lookback_count(today, min(missing))
        cached = _read_daily_none_cache(symbol, count)
        if cached is not None:
            for iso, bar in _index_daily_bars(cached, set(missing)).items():
                out[symbol][iso] = bar
            continue
        # 港/美股另有限频且混批会被整批拒, 走单只数据源链
        if _symbol_market(symbol) != "cn":
            fallback.append((symbol, missing))
        else:
            pending.append((count, symbol, missing))

    pending.sort()
    for start in range(0, len(pending), _DAILY_BARS_BATCH):
        chunk = pending[start:start + _DAILY_BARS_BATCH]
        count = max(item[0] for item in chunk)
        symbols = [item[1] for item in chunk]
        frames = {}
        try:
            frames = _mtm_read_before(deadline, _mtm_daily_batch, chunk, count, deadline) or {}
        except market_hours.CalendarUnavailable:
            raise
        except TimeoutError:
            log.warning("盯市日K额度或上游等待结束，保留已取得的价格")
            break
        except Exception as exc:
            log.warning("批量日K失败 n=%s: %s", len(symbols), type(exc).__name__)
        for own_count, symbol, missing in chunk:
            df = frames.get(symbol)
            if df is None:
                fallback.append((symbol, missing))
                continue
            for iso, bar in _index_daily_bars(df, set(missing)).items():
                if out[symbol].get(iso) is None:
                    out[symbol][iso] = bar

    # 批量没拿到的 (源故障/无权限/数据不足) 退回单只数据源链, 与旧路径一致
    for symbol, missing in fallback:
        if time.monotonic() >= deadline:
            break
        try:
            single = _mtm_read_before(deadline, get_daily_bars, symbol,
                                      [day.isoformat() for day in missing if day != today])
        except Exception as exc:
            log.warning("单只日K回退失败 %s: %s", symbol, type(exc).__name__)
            continue
        for iso, bar in single.items():
            if bar is not None and out[symbol].get(iso) is None:
                out[symbol][iso] = bar
    return out


# ═══════════════════════════════════════════════════════════════
# 麦蕊特色数据 (基本信息侧栏 / 市场数据抽屉)
# ═══════════════════════════════════════════════════════════════
# 全市场榜单 (/higg/zljlr) 一次返回几 MB, 必须长缓存进程内共享;
# 逐股接口 (instrument/concepts/hscp) 按 symbol 缓存, 免费版 500 次/日额度可控。

_MR_FAIL_TTL = 300.0  # 上游失败/无数据的短负缓存, 避免反复打接口


def _mr_rows(rows):
    """麦蕊返回归一: 非空 list 正常; dict=错误响应 / 空=无数据 → None。"""
    if isinstance(rows, list) and rows:
        return rows
    return None


_MEMO_MAX = max(1, int(os.environ.get("MR_MEMO_MAX", "2000")))


def _memo(key, store, lock, ttl, fetcher):
    """进程内 TTL 记忆 (成功 ttl / 失败 _MR_FAIL_TTL); 抛异常 → None。

    写入时清掉过期项, 并按插入顺序把 store 压到 _MEMO_MAX。
    过期项以前只在被 get 到时才删, 没人再访问的 key 会一直占着。
    """
    now = time.time()
    with lock:
        ent = store.get(key)
        if ent and now - ent["ts"] < (ttl if ent["ok"] else _MR_FAIL_TTL):
            return ent["data"]
    try:
        data = fetcher()
        ok = data is not None
    except Exception as e:
        log.warning(f"麦蕊数据获取失败 {key}: {_sanitize_error(e)}")
        data, ok = None, False
    with lock:
        expired = [
            k for k, e in store.items()
            if now - e.get("ts", 0) >= (ttl if e.get("ok") else _MR_FAIL_TTL)
        ]
        for k in expired:
            store.pop(k, None)
        store.pop(key, None)
        store[key] = {"ts": now, "data": data, "ok": ok}
        while len(store) > _MEMO_MAX:
            store.pop(next(iter(store)))
    return data


# 信息栏估值以麦蕊快照为主, 日榜补缺; 盘外只为无缓存的查询个股补取一次。
_MR_VALUATION_TTL = 30 * 60.0
_MR_VALUATION_DIR = SCRIPT_DIR / ".cache" / "stock_valuation"
_MR_VALUATION_RANK_TTL = 12 * 3600.0
_MR_VALUATION_RANK_DIR = SCRIPT_DIR / ".cache" / "valuation_rankings"
_MR_VALUATION_RANKS = {
    "pe": ("hsdc_himk_syl", "dpe", "pe_ranking"),
    "pb": ("hsdc_himk_sjl", "sjl", "pb_ranking"),
}
_mr_valuation_cache: dict = {}
_mr_valuation_rank_cache: dict = {}
_mr_valuation_rank_locks = {field: threading.Lock() for field in _MR_VALUATION_RANKS}
# 固定数量的锁避免无限增长; 同股并发查询只取一次, 其它标的不共用一把网络锁。
_mr_valuation_locks = tuple(threading.Lock() for _ in range(32))


def _mr_valuation_number(value):
    value = _safe_float(value)
    return value if value is not None and np.isfinite(value) else None


def _mr_valuation_date(value):
    try:
        return dt_mod.date.fromisoformat(str(value)[:10]).isoformat()
    except (ValueError, TypeError):
        return None


def _mr_valuation_values(row, default_date=None):
    """缓存旧版无来源字段时按快照读; 缺失数值不携带来源, 避免误标日榜。"""
    out = {}
    for field, (_, _, rank_source) in _MR_VALUATION_RANKS.items():
        value = _mr_valuation_number(row.get(field))
        out[field] = value
        if value is not None:
            source = row.get(f"{field}_source")
            out[f"{field}_source"] = source if source == rank_source else "snapshot"
            out[f"{field}_date"] = _mr_valuation_date(row.get(f"{field}_date")) or default_date
    return out if any(out[field] is not None for field in _MR_VALUATION_RANKS) else None


def _mr_valuation_path(key, *, ranking=False):
    """估值缓存路径: 限定文件名, 并在解析符号链接后校验目录边界。"""
    if ranking:
        if key == "pe":
            name = "pe.json"
        elif key == "pb":
            name = "pb.json"
        else:
            raise ValueError("invalid valuation ranking key")
        directory = _MR_VALUATION_RANK_DIR
    else:
        if not isinstance(key, str) or not re.fullmatch(r"[0-9]{6}", key):
            raise ValueError("invalid valuation stock code")
        name = f"{key}.json"
        directory = _MR_VALUATION_DIR
    base = os.path.realpath(directory)
    path = os.path.realpath(os.path.join(base, name))
    # 带分隔符的前缀避免同名前缀的兄弟目录通过校验 (CodeQL py/path-injection)。
    if not path.startswith(base + os.sep):
        raise ValueError("invalid valuation cache path")
    return Path(path)


def _write_mr_valuation_cache(key, payload, *, ranking=False):
    tmp = None
    try:
        path = _mr_valuation_path(key, ranking=ranking)
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    except (OSError, ValueError) as e:
        log.warning("写入估值缓存失败: %s", _sanitize_error(e))
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _read_mr_valuation_rank(field):
    """只读完整磁盘版本; 原子替换确保不需要等待榜单网络锁。"""
    ent = {"ts": 0.0, "data": {}}
    try:
        raw = json.loads(_mr_valuation_path(field, ranking=True).read_text(encoding="utf-8"))
        ts = _mr_valuation_number(raw.get("ts"))
        data = {}
        for code, row in raw["data"].items():
            if not re.fullmatch(r"\d{6}", code) or not isinstance(row, dict):
                continue
            value, date = _mr_valuation_number(row.get("value")), _mr_valuation_date(row.get("date"))
            if value is not None and date:
                data[code] = {"value": value, "date": date}
        if raw.get("field") == field and ts is not None and data:
            ent.update(ts=ts, data=data)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return ent


def _mr_valuation_rank(field, *, allow_outside=False, refresh=True):
    """必要时按字段读全市场日榜; 同榜共享锁/12h磁盘缓存, 失败保留旧值。"""
    if field not in ("pe", "pb"):
        return {}
    if not refresh:
        # 快照预算不足只禁止回源, 仍可用共享旧榜单; 纯读取不等正在刷榜的锁。
        ent = _mr_valuation_rank_cache.get(field)
        return (ent if ent is not None else _read_mr_valuation_rank(field))["data"]
    method, value_key, _ = _MR_VALUATION_RANKS[field]
    with _mr_valuation_rank_locks[field]:
        ent = _mr_valuation_rank_cache.get(field)
        if ent is None:
            ent = _read_mr_valuation_rank(field)
            _mr_valuation_rank_cache[field] = ent
        now = time.time()
        if ent["data"] and 0 <= now - ent["ts"] < _MR_VALUATION_RANK_TTL:
            return ent["data"]
        if (not MAIRUI_API_KEY or now < ent.get("retry_at", 0)
                or (not allow_outside and not market_hours.in_session(market_hours.now(), strict=True))):
            return ent["data"]
        data = {}
        try:
            wait = max(2.0, _mr_quote_budget.interval + 0.5)
            if not _mr_quote_budget.acquire(timeout=wait):
                return ent["data"]
            if not allow_outside and not market_hours.in_session(market_hours.now(), strict=True):
                return ent["data"]
            rows = getattr(get_mr(), method)()
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict) or row.get("error"):
                    continue
                code = normalize_symbol(str(row.get("dm") or "")).split(".")[0]
                if not re.fullmatch(r"\d{6}", code):
                    continue
                value, date = _mr_valuation_number(row.get(value_key)), _mr_valuation_date(row.get("t"))
                if value is not None and date:
                    data[code] = {"value": value, "date": date}
        except Exception as e:
            log.warning("麦蕊%s估值日榜失败: %s", field.upper(), _sanitize_error(e))
        if not data:
            ent["retry_at"] = time.time() + _MR_FAIL_TTL
            return ent["data"]
        # 仅用有效新记录覆盖对应股票; 漏票/无效字段保留旧记录及其原始日期。
        data = {**ent["data"], **data}
        ent = {"ts": time.time(), "data": data}
        _mr_valuation_rank_cache[field] = ent
        _write_mr_valuation_cache(field, {"field": field, **ent}, ranking=True)
        return data


def _read_mr_stock_valuation(code):
    """只读个股磁盘缓存, 不发布到内存, 避免覆盖并发刷新已发布的新版本。"""
    ent = {"ts": 0.0, "day": None, "data": None}
    try:
        raw = json.loads(_mr_valuation_path(code).read_text(encoding="utf-8"))
        ts = _mr_valuation_number(raw.get("ts"))
        day = dt_mod.date.fromisoformat(raw["day"]).isoformat()
        data = _mr_valuation_values(raw["data"], day)
        if raw.get("code") == code and data and ts is not None:
            ent.update(ts=ts, day=day, data=data,
                       session_refresh=raw.get("session_refresh") is not False)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return ent


def _mr_stock_valuation(code, refresh=True):
    """按股读取/更新 PE/PB; 已有缓存仅连续交易时段回源, 无缓存可盘外补取。

    refresh=False 为信息栏核心包的纯缓存读取。缓存跨休市保留, 下次交易日
    首次查询重取; 同日盘中刷新后 30 分钟内不重取, force 信息包也不绕过此期限。
    盘外首次补取也落盘, 但不占用下次盘中查询的刷新机会。
    """
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        return None
    if not refresh:
        # 核心首包永不获取与网络刷新共用的条带锁。内存未命中时只读原子磁盘文件。
        ent = _mr_valuation_cache.get(code)
        cached = (ent if ent is not None else _read_mr_stock_valuation(code))["data"]
        return dict(cached) if cached else None

    with _mr_valuation_locks[hash(code) % len(_mr_valuation_locks)]:
        ent = _mr_valuation_cache.get(code)
        if ent is None:
            ent = _read_mr_stock_valuation(code)
            _mr_valuation_cache[code] = ent

        clock_now = market_hours.now()
        now = time.time()
        day = clock_now.date().isoformat()
        cached = ent["data"]
        if not refresh or not MAIRUI_API_KEY:
            return dict(cached) if cached else None
        if cached and not market_hours.in_session(clock_now, strict=True):
            return dict(cached)
        if (ent.get("session_refresh", True) and ent["day"] == day
                and 0 <= now - ent["ts"] < _MR_VALUATION_TTL):
            return dict(cached) if cached else None
        if ent.get("retry_day") == day and now < ent.get("retry_at", 0):
            return dict(cached) if cached else None

        data = None
        snapshot_admitted = False
        try:
            # 与行情回退共用原有预算; 已有缓存等待期间跨到午休/收盘不能再刷新。
            # 默认 20/min 的间隔为 3 秒。核心行情刚用过令牌时必须等完整间隔,
            # 并留出唤醒余量; 只增加等待, 不改变预算或绕过滚动窗口限额。
            wait = max(2.0, _mr_quote_budget.interval + 0.5)
            snapshot_admitted = _mr_quote_budget.acquire(timeout=wait)
            refresh_clock = market_hours.now()
            session_refresh = market_hours.in_session(refresh_clock, strict=True)
            if cached and not session_refresh:
                return dict(cached)
            rows = get_mr().stock_ssjy_more([code]) if snapshot_admitted else []
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict) or row.get("error"):
                    continue
                if normalize_symbol(str(row.get("dm") or "")).split(".")[0] != code:
                    continue
                snapshot_day = _mr_valuation_date(row.get("t")) or refresh_clock.date().isoformat()
                data = _mr_valuation_values({"pe": row.get("pe"), "pb": row.get("pb_ratio")}, snapshot_day)
                if data:
                    break
        except Exception as e:
            log.warning("麦蕊估值快照失败 %s: %s", code, _sanitize_error(e))
        # 按字段取值: 本次快照 > 旧快照 > 当前日榜 > 旧日榜。旧日榜不能挡住
        # 新快照, 也不能因字段已有数值就永远不再尝试更新对应榜单。
        fresh, old = data or {}, cached or {}
        data, updated = {}, False
        for field, (_, _, rank_source) in _MR_VALUATION_RANKS.items():
            chosen = fresh
            if fresh.get(field) is not None:
                updated = True
            elif old.get(field) is not None and old.get(f"{field}_source", "snapshot") == "snapshot":
                chosen = old
            else:
                rank = _mr_valuation_rank(field, allow_outside=not bool(cached),
                                          refresh=snapshot_admitted).get(code)
                if rank:
                    chosen = {field: rank["value"], f"{field}_source": rank_source,
                              f"{field}_date": rank["date"]}
                    updated = True
                else:
                    chosen = old
            data[field] = chosen.get(field)
            if data[field] is not None:
                data[f"{field}_source"] = chosen.get(f"{field}_source", "snapshot")
                data[f"{field}_date"] = chosen.get(f"{field}_date") or ent.get("day")
        if not updated:
            ent.update(retry_day=day, retry_at=time.time() + _MR_FAIL_TTL)
            return dict(cached) if cached else None

        refresh_clock = market_hours.now()
        session_refresh = market_hours.in_session(refresh_clock, strict=True)
        ent = {"ts": time.time(), "day": refresh_clock.date().isoformat(),
               "data": data, "session_refresh": session_refresh}
        _mr_valuation_cache[code] = ent
        _write_mr_valuation_cache(code, {"code": code, **ent})
        return dict(data)


# ── 股票基础信息 (涨停/跌停/前收/市值) ──
def _read_mr_instrument(symbol):
    row = get_mr().stock_instrument(symbol)
    if not isinstance(row, dict) or row.get("error"):
        return None
    if feed.limit_price(row.get("up")) is None and feed.limit_price(row.get("dp")) is None:
        return None
    return {
        "limit_up": row.get("up"),
        "limit_down": row.get("dp"),
        "prev_close": _safe_float(row.get("pc")),
        "float_value": _safe_float(row.get("fv")),
        "total_value": _safe_float(row.get("tv")),
        "listing_date": row.get("od"),
    }


def _mr_instrument(symbol):
    """麦蕊个股基础信息。保留原有的失败退避和缓存容量上限。"""
    return _cached_instrument(symbol, _mr_instrument_cache, _read_mr_instrument,
                              cache_failures=True, max_entries=_MEMO_MAX)


# ── 所属行业 (相关指数/行业/概念) ──
_MR_INDUSTRY_TTL = 7 * 24 * 3600
_mr_industry_cache: dict = {}
_mr_industry_lock = threading.Lock()
_INDUSTRY_PREFIXES = ("A股-申万行业-", "A股-行业-", "申万行业-")


def _mr_industry(code):
    """申万行业名 (去前缀); 取不到返回 None。"""
    def _fetch():
        rows = get_mr().concepts_of_stock(code)
        if not isinstance(rows, list):
            return None
        names = [str(r.get("name") or "").strip() for r in rows if isinstance(r, dict)]
        for name in names:
            for p in _INDUSTRY_PREFIXES:
                if name.startswith(p) and name[len(p):]:
                    return name[len(p):]
        for name in names:  # 无标准前缀时退而取含「行业」的条目
            if "行业" in name:
                return name.split("-")[-1] or name
        return None

    return _memo(code, _mr_industry_cache, _mr_industry_lock, _MR_INDUSTRY_TTL, _fetch)


# ── 个股 N 日涨幅 / 量比 / 交易状态 ──
def _n_day_change(closes, n):
    """最新收盘相对 n 个交易日前收盘的涨幅%; 数据不足返回 None。"""
    if not closes or len(closes) < n + 1:
        return None
    last, prev = closes[-1], closes[-n - 1]
    if not prev:
        return None
    try:
        return (last - prev) / prev * 100.0
    except (TypeError, ZeroDivisionError):
        return None


def _volume_ratio_from_df(df):
    """量比 = 当日每分钟均量 / 前5日每分钟均量。

    盘中用已过交易分钟折算; 非盘中用末根 bar 的全天 240 分钟口径 —— 这样
    收盘后/休市/未开盘时侧栏也能看到最近一个交易日的量比, 而不是空白。
    数据不足或末根无成交返回 None。
    """
    if df is None or len(df) < 6:
        return None
    vols = [_safe_float(v) for v in df["volume"].iloc[-6:].tolist()]
    if len(vols) < 6 or vols[-1] is None or vols[-1] <= 0:
        return None
    hist = [v for v in vols[:-1] if v is not None and v > 0]
    if len(hist) < 5:
        return None
    avg5 = sum(hist) / len(hist)
    if avg5 <= 0:
        return None
    if _last_bar_date(df) == market_hours.now().date():
        elapsed = market_hours.session_elapsed_minutes()
        if elapsed <= 0:
            return None  # 今日有 bar 但尚未开盘/无成交 → 盘中量比无意义
        return (vols[-1] / elapsed) / (avg5 / 240.0)
    # 末根非今日: 按最近一个交易日全天口径
    return vols[-1] / avg5


def _trade_status(quote):
    """A 股交易状态 (code, text): 停牌/休市/集合竞价/未开盘/交易中/午间休市/已收盘。"""
    now = market_hours.now()
    if not market_hours.is_trading_day(now):
        return "closed", "休市"
    elapsed = market_hours.session_elapsed_minutes(now)
    vol = _safe_float((quote or {}).get("volume"))
    if elapsed > 0 and quote is not None and (vol is None or vol <= 0):
        return "halt", "停牌"
    if elapsed <= 0:
        # 09:15-09:30 已在撮合, 快照有效, 与"未开盘"要区分开
        if market_hours.is_auction(now):
            return "auction", "集合竞价"
        return "pre", "未开盘"
    t = now.hour * 60 + now.minute
    if 11 * 60 + 30 < t < 13 * 60:
        return "break", "午间休市"
    if market_hours.in_session(now):
        return "trading", "交易中"
    return "closed", "已收盘"


_STOCK_INFO_TTL = 60.0
_info_quote_bases = {}
_stock_info_enrichment_cache: dict = {}  # symbol -> (北京时间到期时刻, extra)


def _finite_positive(v):
    """正的有限数; 0、NaN、无法解析都当没有。"""
    v = _safe_float(v)
    if v is None or not np.isfinite(v) or v <= 0:
        return None
    return v


def _daily_atr_pack(df):
    """日线 ATR14/ATR20（通达信 MA(TR,N)）以及盘中重算用的前序 TR 和。

    末根若是今天, 前序和去掉这根, 盘中只换今日 TR:
    ATR = (sum(TR[-N:-1]) + TR_today) / N，与整段 rolling 同口径。
    """
    pack = {
        "atr14": None, "atr20": None,
        "prev_close": None, "tr_sum_13": None, "tr_sum_19": None,
    }
    if df is None or len(df) < 2 or not {"high", "low", "close"}.issubset(df.columns):
        return pack
    high = pd.to_numeric(df["high"], errors="coerce")
    low = pd.to_numeric(df["low"], errors="coerce")
    close = pd.to_numeric(df["close"], errors="coerce")
    from stock_indicators_cn import atr as _cn_atr
    pack["atr14"] = _finite_positive(_cn_atr(high, low, close, 14).iloc[-1])
    pack["atr20"] = _finite_positive(_cn_atr(high, low, close, 20).iloc[-1])
    prev_c = close.shift(1)
    tr = pd.concat([
        high - low, (high - prev_c).abs(), (low - prev_c).abs(),
    ], axis=1).max(axis=1)
    live = _last_bar_date(df) == market_hours.now().date()
    prior = tr.iloc[:-1] if live else tr
    pack["prev_close"] = _finite_positive(close.iloc[-2] if live else close.iloc[-1])

    def _tail_sum(n):
        if len(prior) < n:
            return None
        window = prior.iloc[-n:].to_numpy(dtype=float)
        if not np.isfinite(window).all():
            return None
        total = float(window.sum())
        if not np.isfinite(total) or total < 0:
            return None
        return total

    pack["tr_sum_13"] = _tail_sum(13)
    pack["tr_sum_19"] = _tail_sum(19)
    return pack


def _live_atr(quote, prev_close, tr_sum, period):
    """用缓存的前序 TR 和 + 快照高低价重算当日 ATR, 不回源。"""
    prev = _finite_positive(prev_close)
    if prev is None or tr_sum is None:
        return None
    try:
        total = float(tr_sum)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(total) or total < 0:
        return None
    high = _finite_positive((quote or {}).get("high"))
    low = _finite_positive((quote or {}).get("low"))
    if high is None or low is None or high < low:
        return None
    tr = max(high - low, abs(high - prev), abs(low - prev))
    # 平盘 TR=0 仍是合法日波动, 要计入均线; 只丢掉负数和 NaN
    if not np.isfinite(tr) or tr < 0:
        return None
    val = (total + tr) / period
    return val if np.isfinite(val) and val > 0 else None


def _live_info_for_quote(symbol, quote):
    """Update quote-dependent info without refetching instruments/history per tick."""
    if _symbol_market(symbol) != "cn" and not market_hours.calendar_available():
        return {}
    code, label = _trade_status(quote)
    out = {"trade_status": code, "trade_status_text": label}
    # Mairui fund/stock snapshots may already carry lb (量比); preserve it when
    # there is no daily-history basis yet, so the first live frame is useful.
    raw_ratio = _safe_float((quote or {}).get("vol_ratio"))
    if raw_ratio is not None:
        out["vol_ratio"] = raw_ratio
    with _stock_info_lock:
        basis = _info_quote_bases.get(symbol)
    if not basis:
        return out
    day = market_hours.now().date()
    if basis["day"] != day:
        return out
    price = quote.get("last_price")
    for n, base in basis["closes"].items():
        if price is not None and base and base > 0:
            out[f"chg_{n}d"] = (price / base - 1) * 100
    elapsed = market_hours.session_elapsed_minutes()
    avg = basis["avg_volume"]
    volume = quote.get("volume")
    if avg and avg > 0 and volume is not None and elapsed > 0:
        out["vol_ratio"] = (volume / elapsed) / (avg / 240.0)
    atr14 = _live_atr(quote, basis.get("prev_close"), basis.get("tr_sum_13"), 14)
    atr20 = _live_atr(quote, basis.get("prev_close"), basis.get("tr_sum_19"), 20)
    if atr14 is not None:
        out["atr14"] = atr14
    if atr20 is not None:
        out["atr20"] = atr20
    return out


_stock_info_cache: dict = {}  # symbol -> (北京时间到期时刻, info)
_stock_info_lock = threading.Lock()
# 侧栏补全共用一个小池, 不要每个请求再 new 一个 4 线程的 Executor。
_stock_info_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="stock-info")

_INDEX_STOCK_INFO = {
    **dict.fromkeys(("limit_up", "limit_down", "industry", "float_shares", "total_shares",
                     "pe", "pb", "pe_source", "pb_source", "pe_date", "pb_date",
                     "pledge_ratio", "atr14", "atr20")),
    "is_index": True,
    "limit_estimated": False,
}


def _clear_index_stock_info_locked(symbol):
    """保留指数的成交及涨幅资料，清掉类型未确认时缓存的个股字段。"""
    for cache in (_stock_info_cache, _stock_info_enrichment_cache):
        entry = cache.get(symbol)
        if entry and entry[1].get("is_index") is not True:
            cache[symbol] = (entry[0], {**entry[1], **_INDEX_STOCK_INFO})
    basis = _info_quote_bases.get(symbol)
    if basis and "prev_close" in basis:
        _info_quote_bases[symbol] = {key: basis[key] for key in ("day", "closes", "avg_volume")}


def fetch_stock_info(symbol, force=False, include_enrichment=True, *, enrichment_only=False):
    """侧栏「基本信息」数据: 行业/总手/成交额/换手/量比/涨跌停/3-5-10日涨幅/PE/PB/交易状态。

    个股/ETF 另附前复权日线 atr14/atr20（仓位计算，指数为 null）。

    核心行情字段（量比和 N 日涨幅）先由 ``include_enrichment=False`` 返回，
    以免被行业/估值/涨跌停等麦蕊补充请求阻塞。完整资料会在第二次调用合并。
    两类结果各自最多缓存 60s，境内标的的前收和限价均在开盘时失效。
    PE/PB 独立按股缓存 30min, 快照为主、日榜补缺。
    已有估值仅盘中更新, 盘外无缓存时可首次补取。
    港股/美股跳过麦蕊专属字段。
    """
    symbol = normalize_symbol(symbol)
    asof = market_hours.now()
    market = _symbol_market(symbol)
    is_cn = market == "cn"
    expires = asof + dt_mod.timedelta(seconds=_STOCK_INFO_TTL)
    if is_cn:
        # 两家限价均缺失时会用核心包的前收估算，两个包必须在同一时刻跨日、切换到开盘后。
        expires = min(expires, feed.limit_session_end(asof))
    if include_enrichment:
        # 先复用（或取得）快速核心包。这样前端可以先画出量比/涨幅，后续的
        # 行业、PE/PB 和涨跌停即使慢也不会拖住它们。
        core = fetch_stock_info(symbol, force=force, include_enrichment=False)
        if not force:
            with _stock_info_lock:
                ent = _stock_info_enrichment_cache.get(symbol)
                if ent and asof < ent[0]:
                    extra = {**ent[1]}
                    if core["is_index"] is True:
                        extra.update(_INDEX_STOCK_INFO)
                    elif extra.get("is_index") is not True:
                        extra["is_index"] = core["is_index"]
                    return extra if enrichment_only else {**core, **extra}

        is_index = core["is_index"]
        # 麦蕊资料 (行业/PE/PB) 确实只对个股有意义; ETF/指数跳过以免浪费额度。
        # 涨跌停价不受此门禁限制 —— AlphaFeed 对 ETF 也返回真实值 (见下)。
        plain = is_cn and not is_index and not _is_etf(symbol)
        extra = {"industry": None, "limit_up": None, "limit_down": None,
                 "pe": None, "pb": None, "limit_estimated": False}
        meta = inst = None
        if is_cn and not is_index:
            code = symbol.split(".")[0]
            # 四项来自互不依赖的上游。并发取数可将首包后的等待从四段
            # 累加缩短为最慢的一段，且不会影响已先返回的行情核心包。
            pool = _stock_info_pool
            meta_task = pool.submit(_fetch_instrument_meta, symbol)
            valuation_task = pool.submit(_mr_stock_valuation, code) if plain else None
            industry_task = pool.submit(_mr_industry, code) if plain else None
            instrument_task = pool.submit(_mr_instrument, symbol) if plain else None
            meta = meta_task.result()
            valuation = valuation_task.result() if valuation_task else None
            ind = industry_task.result() if industry_task else None
            inst = instrument_task.result() if instrument_task else None
            if valuation:
                extra.update(valuation)
            if ind:
                extra["industry"] = ind

        # 网络与目录查找都在锁外。读取最新限价和发布侧栏包需要在同一临界区内完成。
        index_status = _instrument_is_index(symbol, market)
        with _stock_info_lock:
            if is_cn and not is_index:
                with _instrument_meta_lock:
                    af_entry = _instrument_meta_cache.get(symbol)
                    mr_entry = _mr_instrument_cache.get(symbol) if plain else None
                if af_entry and asof < af_entry.refresh_at:
                    meta = af_entry.data
                    expires = min(expires, af_entry.refresh_at)
                if mr_entry and asof < mr_entry.refresh_at:
                    inst = mr_entry.data
                    expires = min(expires, mr_entry.refresh_at)

            # 涨跌停价优先取 AlphaFeed 标的元数据: 股票与 ETF 均有值, 且已按板块
            # 区分 10% / 20% 限制 (ETF 最小变动价位 0.001, 显示为 3 位小数)。
            # 麦蕊 /hsstock/ 是股票接口, 仅作个股回退。
            if meta:
                if meta.get("type") == "index":
                    index_status = True
                extra["limit_up"] = meta.get("limit_up")
                extra["limit_down"] = meta.get("limit_down")
                # /api/kline 不再同步等 instruments，股本由这里带回侧栏
                extra["float_shares"] = meta.get("float_shares")
                extra["total_shares"] = meta.get("total_shares")
            if inst:
                if extra["limit_up"] is None:
                    extra["limit_up"] = inst.get("limit_up")
                if extra["limit_down"] is None:
                    extra["limit_down"] = inst.get("limit_down")

            # 涨停/跌停回退: 前收 ±10% (不区分 ST / 创业板 / 科创板), 仅个股。
            # ETF 一律不估算 —— 取不到就显示「—」, 不用规则值冒充真实限制。
            if plain:
                prev_close = _safe_float(core.get("prev_close"))
                if prev_close:
                    if extra["limit_up"] is None:
                        extra["limit_up"] = round(prev_close * 1.1, 2)
                        extra["limit_estimated"] = True
                    if extra["limit_down"] is None:
                        extra["limit_down"] = round(prev_close * 0.9, 2)
                        extra["limit_estimated"] = True
            current = _stock_info_cache.get(symbol)
            if is_index is True or index_status is True or (current and current[1]["is_index"] is True):
                _clear_index_stock_info_locked(symbol)
                extra.update(_INDEX_STOCK_INFO)
            else:
                extra["is_index"] = index_status if index_status is not None else is_index
            _stock_info_enrichment_cache[symbol] = (expires, extra)
        return extra if enrichment_only else {**core, **extra}

    if not force:
        with _stock_info_lock:
            ent = _stock_info_cache.get(symbol)
        if ent and asof < ent[0]:
            info = ent[1]
            if info["is_index"] is not True:
                is_index = _instrument_is_index(symbol)
                if is_index is True:
                    with _stock_info_lock:
                        _clear_index_stock_info_locked(symbol)
                    return {**info, **_INDEX_STOCK_INFO}
                if is_index is False and info["is_index"] is None:
                    return {**info, "is_index": False}
            return info

    if is_cn and not market_hours.calendar_available():
        raise market_hours.CalendarUnavailable("交易日历不可用，已暂停刷新行情")
    code = symbol.split(".")[0]
    quote = None
    try:
        import quote_snapshots
        quote = (fetch_display_quotes([symbol]).get(symbol) if quote_snapshots.current() else fetch_quote(symbol))
    except Exception as e:
        log.warning(f"基本信息快照失败 {symbol}: {_sanitize_error(e)}")

    df = None
    try:
        # 行情刚取过一次；日 K 只需补齐历史和今日 bar，勿再强刷快照。
        # 25 根覆盖 ATR20（至少 21 根才有完整前收）; 与原先 12 根同一次请求, 不另烧额度
        df, _name, _src = fetch_kline_ex(symbol, "1d", 25, quote_fresh=False)
    except Exception as e:
        log.warning(f"基本信息日K失败 {symbol}: {_sanitize_error(e)}")

    closes = []
    if df is not None and len(df) > 0:
        closes = [c for c in (_safe_float(x) for x in df["close"].tolist()) if c is not None]
    is_index = _instrument_is_index(symbol, market)
    plain = not _is_etf(symbol) and not is_index
    # 指数没有可下单的股数; 个股/ETF 的算仓 ATR 固定用前复权日线, 不跟图表周期走
    atr_pack = None if is_index else _daily_atr_pack(df)

    if is_cn:
        status_code, status_text = _trade_status(quote)
    else:
        status_code, status_text = "", "—"

    valuation = (_mr_stock_valuation(code, refresh=False) or {}) if is_cn and plain else {}
    info = {
        "symbol": symbol,
        "name": (quote or {}).get("name") or _lookup_name(symbol),
        "last_price": _safe_float((quote or {}).get("last_price")),
        "prev_close": _safe_float((quote or {}).get("prev_close")),
        "volume": _safe_float((quote or {}).get("volume")),
        "amount": _safe_float((quote or {}).get("amount")),
        "turnover_rate": _safe_float((quote or {}).get("turnover_rate")),
        "pe": valuation.get("pe"),
        "pb": valuation.get("pb"),
        "pe_source": valuation.get("pe_source"),
        "pb_source": valuation.get("pb_source"),
        "pe_date": valuation.get("pe_date"),
        "pb_date": valuation.get("pb_date"),
        "vol_ratio": _volume_ratio_from_df(df) if is_cn or market_hours.calendar_available() else None,
        "chg_3d": _n_day_change(closes, 3),
        "chg_5d": _n_day_change(closes, 5),
        "chg_10d": _n_day_change(closes, 10),
        "trade_status": status_code,
        "trade_status_text": status_text,
        "is_index": is_index,
        "atr14": None if atr_pack is None else atr_pack["atr14"],
        "atr20": None if atr_pack is None else atr_pack["atr20"],
    }
    with _stock_info_lock:
        current = _stock_info_cache.get(symbol)
        if is_index is True or (current and current[1]["is_index"] is True):
            _clear_index_stock_info_locked(symbol)
            info.update(_INDEX_STOCK_INFO)
            atr_pack = None
        if df is not None and len(df) >= 6:
            basis = {
                "day": _last_bar_date(df),
                "closes": {n: closes[-n - 1] for n in (3, 5, 10) if len(closes) > n},
                "avg_volume": _safe_float(df["volume"].iloc[-6:-1].mean()),
            }
            if atr_pack is not None:
                basis["prev_close"] = atr_pack["prev_close"]
                basis["tr_sum_13"] = atr_pack["tr_sum_13"]
                basis["tr_sum_19"] = atr_pack["tr_sum_19"]
            _info_quote_bases[symbol] = basis
        _stock_info_cache[symbol] = (expires, info)
    return info


# ── 市场数据抽屉: 全市场榜单 / 公告 / 股东 / 解禁 ──
_MR_MARKET_TTL = 600.0        # 主力净流入榜单 (每日 15:40 更新)
_MR_ANNOUNCE_TTL = 1800.0
_MR_HOLDER_TTL = 6 * 3600
_MR_UNLOCK_TTL = 12 * 3600
_mr_market_cache: dict = {}
_mr_market_lock = threading.Lock()
_mr_company_cache: dict = {}
_mr_company_lock = threading.Lock()


def mr_zljlr():
    """全市场主力净流入额降序榜单 (原样 list); 失败 None。"""
    return _memo("zljlr", _mr_market_cache, _mr_market_lock, _MR_MARKET_TTL,
                 lambda: _mr_rows(get_mr().hsdc_zljlr()))


def mr_announcements(code, lt=20):
    """交易所公告 (6 位代码); 失败 None。"""
    return _memo(f"ann:{code}", _mr_company_cache, _mr_company_lock, _MR_ANNOUNCE_TTL,
                 lambda: _mr_rows(get_mr().stock_announcement(code, lt=lt)))


def mr_holder_change(code):
    """股东户数变化趋势 (按截止日期倒序); 失败 None。"""
    return _memo(f"gdbh:{code}", _mr_company_cache, _mr_company_lock, _MR_HOLDER_TTL,
                 lambda: _mr_rows(get_mr().company_holder_change(code)))


def mr_top_holders(code):
    """十大股东 (嵌套 sdgd, 按截止日期倒序); 失败 None。"""
    return _memo(f"sdgd:{code}", _mr_company_cache, _mr_company_lock, _MR_HOLDER_TTL,
                 lambda: _mr_rows(get_mr().company_top10_holders(code)))


def mr_float_holders(code):
    """十大流通股东 (嵌套 sdgd, 按截止日期倒序); 失败 None。"""
    return _memo(f"ltgd:{code}", _mr_company_cache, _mr_company_lock, _MR_HOLDER_TTL,
                 lambda: _mr_rows(get_mr().company_top10_float_holders(code)))


def mr_unlock(code):
    """解禁限售 (按解禁日期倒序); 失败 None。"""
    return _memo(f"jjxs:{code}", _mr_company_cache, _mr_company_lock, _MR_UNLOCK_TTL,
                 lambda: _mr_rows(get_mr().company_unlock(code)))

