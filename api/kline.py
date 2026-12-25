"""Flask 路由: K线/筹码/分时/末根增量 (/api/kline|kline/tail|chips|intraday)。"""
from __future__ import annotations

from collections import OrderedDict
import calendar
from concurrent.futures import Future
from datetime import date, datetime, time as clock_time, timedelta
from functools import lru_cache
import hashlib
import json
import logging
import os
import threading
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from flask import request

from af_limits import MINUTE_HISTORY_DAYS, MINUTE_SYMBOL_MAX_BARS
import kline_source
import market_hours
import perf
import premium
import quote_snapshots
from trades import DRAWING_DRILL_PERIODS as SEGMENT_PERIODS, DRAWING_PARENT_PERIODS
from trades import CHAN_EXTRA_STEPS as _CHAN_STEPS
from api import api_bp
from api.common import _error, _json
from chips import get_chips
from indicators import compute_all_indicators, intraday_avg_price
from logger import sanitize_error as _sanitize_error
from market import (
    MINUTE_COUNTS,
    MINUTE_PERIODS,
    TTLCache,
    _fetch_instrument_meta,  # 测试仍 patch 此名; 热路径改用 peek_instrument_meta
    _instrument_is_index,
    _is_etf,
    _is_index_symbol,
    _safe_float,
    _safe_int,
    _serve_chart_store,
    _symbol_market,
    fetch_af_history,
    fetch_kline_ex,
    fetch_quote,
    kline_cache,
    kline_cache_long,
    kline_cache_minute,
    local_minute_frame,
    normalize_symbol,
    peek_instrument_meta,
    _quote_cache_lookup,
    display_quote_cache,
)

log = logging.getLogger("api")

# 日K: 3年可见 (3×252) + RSI 收敛 warmup 250
DAILY_COUNT = 3 * 252 + 250  # 1006
HISTORY_PERIODS = ("1d", "1w", "1M")
SEGMENT_PAGE_SIZE = 300
SEGMENT_CONTEXT_BARS = 120
SEGMENT_WARMUP_BARS = 249
_history_cache = TTLCache(ttl_seconds=900, max_entries=128)
_history_pending = {}
_history_lock = threading.Lock()

# 图表当日 bar 的快照新鲜度: 默认复用 quote_cache (TTL 1.25s), 不再每次强制一次
# 实时行情往返 —— 实测该往返在 0~700ms 抖动, 是磁盘 TTL 抬高后热路径上仅剩的
# 耗时来源。当日 bar 仍**完全由后端快照产出** (契约不变: 前端不派生 OHLCV),
# 只是允许最多旧 1.25s; 缓存未命中时图表路径短等下一枚令牌 (不放大 48/min)。
# 前端另有 SSE 报价流及 /api/kline/tail (SSE 默认 5s)
# 持续纠正末根 bar。
# 成交校验 (market.get_daily_bar) 不经过这里, 始终强制新鲜快照。
# KLINE_TODAY_BAR_FRESH=1 → legacy 模式下每次强制拉新快照。
TODAY_BAR_QUOTE_FRESH = os.environ.get("KLINE_TODAY_BAR_FRESH", "").strip().lower() in (
    "1", "true", "yes", "on",
)

# 末根增量接口的短 TTL: 多客户端共用一次全量指标计算。
# 默认 2s, 下限 1s。必须短于 SSE 的 INDICATOR_SSE_INTERVAL (默认 5s): 否则 SSE
# 连续两帧命中同一份缓存, revision 不变, 前端会把活着的流判成指标停滞。
# 单次约 30ms (1006 根, 磁盘命中); 5s 推送先试跑, 环境变量可调回 15s 观察 CPU。
KLINE_TAIL_TTL = max(1.0, float(os.environ.get("KLINE_TAIL_TTL", "2")))
_tail_cache = TTLCache(KLINE_TAIL_TTL, max_entries=30)
_tail_version_cache = TTLCache(15, max_entries=40)
_tail_locks = [threading.Lock() for _ in range(16)]
_TAIL_CACHE_BARS = 10
_intraday_versions = OrderedDict()
_intraday_lock = threading.Lock()


def _today_quote_fields(df):
    """拼当日 bar 所用快照的交易所时间与服务端 revision; 没有则都是 None。"""
    raw = getattr(df, "attrs", {}).get("today_quote_meta") if df is not None else None
    if not isinstance(raw, dict):
        return {"today_quote_timestamp": None, "today_quote_revision": None}
    ts, rev = raw.get("timestamp"), raw.get("revision")
    try:
        ts = float(ts) if ts is not None else None
    except (TypeError, ValueError):
        ts = None
    try:
        rev = int(rev) if rev is not None else None
    except (TypeError, ValueError):
        rev = None
    return {"today_quote_timestamp": ts, "today_quote_revision": rev}


def _attach_quote(resp, symbol):
    """给 kline 响应挂实时快照; 失败静默, quote 缺席即可。

    盘中走 fetch_quote (缓存优先)。盘后只读本地快照 (含长 TTL 收盘快照), 不发网络:
    本地日K已命中时再等一次 AlphaFeed 会让切股一直「加载中」。
    """
    try:
        sym = normalize_symbol(symbol)
        if quote_snapshots.current():
            quotes, _ = display_quote_cache([sym])
            q = quotes.get(sym) or _quote_cache_lookup(sym, not market_hours.is_live())
        elif market_hours.is_live():
            q = fetch_quote(sym)
        else:
            q = _quote_cache_lookup(sym, True)
        if q:
            now = market_hours.now()
            quote = dict(q)
            quote["is_trading_day"] = market_hours.is_trading_day(now)
            resp["quote"] = quote
    except Exception:
        pass


# 单根 bar 的字段与转换器 (顺序即 JSON 字段顺序)。逐行与向量化序列化共用同一张
# 表, 避免两处字段清单漂移 (漏字段会静默让前端某条指标曲线消失)。
_BAR_FIELDS = (
    ("open", _safe_float), ("high", _safe_float), ("low", _safe_float),
    ("close", _safe_float), ("volume", _safe_int), ("amount", _safe_float),
    ("ma5", _safe_float), ("ma10", _safe_float), ("ma20", _safe_float),
    ("macd_dif", _safe_float), ("macd_dea", _safe_float), ("macd_hist", _safe_float),
    ("rsi6", _safe_float), ("rsi12", _safe_float), ("rsi24", _safe_float),
    ("kdj_k", _safe_float), ("kdj_d", _safe_float), ("kdj_j", _safe_float),
    ("atr14", _safe_float), ("atr20", _safe_float), ("ema13", _safe_float), ("impulse", _safe_int),
    ("obv", _safe_float), ("maobv", _safe_float),
    ("vol_ma5", _safe_float), ("vol_ma10", _safe_float), ("vol_ma20", _safe_float),
    ("boll_mid", _safe_float), ("boll_up", _safe_float), ("boll_low", _safe_float),
    ("wr14", _safe_float), ("cci14", _safe_float),
    ("bias6", _safe_float), ("bias12", _safe_float), ("bias24", _safe_float),
    ("dmi_pdi", _safe_float), ("dmi_mdi", _safe_float), ("dmi_adx", _safe_float),
)
_HISTORY_INPUT_FIELDS = ("open", "high", "low", "close", "volume")
_RAW_FIELDS = tuple((k, conv) for k, conv in _BAR_FIELDS if k in (*_HISTORY_INPUT_FIELDS, "amount"))
_CANDLE_PRICES = frozenset(("open", "high", "low", "close"))
_CHART_INDICATORS = frozenset(
    name for name, convert in _BAR_FIELDS
    if convert is _safe_float and name not in _CANDLE_PRICES and name != "amount"
) | {"avg_price"}
_CROSS_PAIRS = (("ma5", "ma20"), ("macd_dif", "macd_dea"))
_FLOAT32_MAX = float(np.finfo(np.float32).max)


@lru_cache(maxsize=8192)
def _short_chart_price(value):
    if value is None or abs(value) > _FLOAT32_MAX:
        return value
    stored = np.float32(value)
    return float(str(stored)) if float(stored) == value else value


def _compact_chart_rows(fields, rows):
    positions = {field: index for index, field in enumerate(fields)}
    prices = [positions[f] for f in fields if f in _CANDLE_PRICES]
    indicators = [positions[f] for f in fields if f in _CHART_INDICATORS]
    crosses = [(positions[a], positions[b]) for a, b in _CROSS_PAIRS if a in positions and b in positions]
    for row in rows:
        originals = [(a, b, row[a], row[b]) for a, b in crosses]
        for i in prices:
            row[i] = _short_chart_price(row[i])
        for i in indicators:
            value = row[i]
            if value is not None:
                # Preserve nonzero values that would become zero, e.g. a negative MACD bar.
                row[i] = round(value, 6) or value
        for a, b, left, right in originals:
            # Rounding is monotonic. Keeping pairs that become equal preserves crossover signs.
            if row[a] == row[b] and left != right:
                row[a], row[b] = left, right


def _bar_date(idx, period):
    """单根 bar 的日期文本 (分钟周期精确到分钟, 其余到日)。"""
    if hasattr(idx, "strftime"):
        return idx.strftime(
            "%Y-%m-%d %H:%M" if period in MINUTE_PERIODS else "%Y-%m-%d"
        )
    return str(idx)


def _serialize_bar(idx, row, period):
    """单根 bar → JSON entry (含全部指标)。保留供逐行/单根调用方与测试使用。"""
    out = {"date": _bar_date(idx, period)}
    for name, conv in _BAR_FIELDS:
        out[name] = conv(row.get(name))
    return out


def serialize_bars(df, period, *, packed=False, raw=False):
    """整段 K 线 → JSON entries (含全部指标)。

    替代 `[_serialize_bar(i, r, period) for i, r in df.iterrows()]`: iterrows
    每行构造一个 Series, 实测 1006 根约 86ms, 是指标计算 (约 29ms) 的 3 倍,
    也是 /api/kline 最大的单项 CPU。这里按列 tolist() 一次成型 (numpy 标量 →
    Python 原生类型, 与逐行取值口径一致), 再按行拼 dict。
    """
    n = len(df)
    if n == 0:
        return []
    idx = df.index
    if hasattr(idx, "strftime"):
        dates = idx.strftime(
            "%Y-%m-%d %H:%M" if period in MINUTE_PERIODS else "%Y-%m-%d"
        )
    else:
        dates = [str(i) for i in idx]
    selected = _RAW_FIELDS if raw else _BAR_FIELDS
    fields = [(name, conv, df[name].tolist() if name in df.columns else None)
              for name, conv in selected]
    out = []
    for i in range(n):
        if packed:
            out.append([dates[i], *(conv(vals[i]) if vals is not None else None
                                    for _, conv, vals in fields)])
            continue
        bar = {"date": dates[i]}
        for name, conv, vals in fields:
            bar[name] = conv(vals[i]) if vals is not None else None
        out.append(bar)
    if packed:
        _compact_chart_rows(["date", *(name for name, _ in selected)], out)
    return out


def _intraday_response(symbol, period, count, day, bars, *, is_index, is_etf, timestamp_phase=None):
    fields = list(bars[0])
    rows = [list(bar.values()) for bar in bars]
    _compact_chart_rows(fields, rows)
    encoded = json.dumps(rows, separators=(",", ":")).encode()
    context = (day, is_index, is_etf, timestamp_phase)
    version = hashlib.blake2b(json.dumps(context).encode() + encoded, digest_size=12).hexdigest()
    key = (symbol, period, count, version)
    previous = request.args.get("since")
    with _intraday_lock:
        old = _intraday_versions.get((symbol, period, count, previous))
        _intraday_versions[key] = (context, rows)
        _intraday_versions.move_to_end(key)
        if len(_intraday_versions) > 32:
            _intraday_versions.popitem(last=False)
    current = {row[0]: row for row in rows}
    delta = bool(old and old[0] == context and all(row[0] in current for row in old[1]))
    if delta:
        previous_rows = {row[0]: row for row in old[1]}
        rows = [row for row in rows if previous_rows.get(row[0]) != row]
    return _json({"symbol": symbol, "period": period, "date": day, "is_index": is_index, "is_etf": is_etf, "version": version,
                  "timestamp_phase": timestamp_phase, "delta": delta, "fields": fields, "rows": rows}, compact=True)


def _session_meta(now=None):
    """接口 meta 的统一时段字段 (唯一口径来自 market_hours)。

    与 /api/ping、/api/stream/status 同源 (market_status), 前端据 quote_live /
    next_live_in_sec 判断要不要刷新、何时唤醒 —— 集合竞价期 quote_live 为真,
    in_session 仍为假, 两者不能互相替代。
    """
    st = market_hours.market_status(now)
    return {
        "server_time": st["time"],
        "calendar_source": st["calendar_source"],
        "calendar_paused": st["calendar_paused"],
        "is_trading_day": st["is_trading_day"],
        "session_phase": st["session_phase"],
        "is_auction": st["is_auction"],
        "quote_live": st["quote_live"],
        "next_live_at": st["next_live_at"],
        "next_live_in_sec": st["next_live_in_sec"],
    }


@api_bp.route("/api/kline", methods=["GET"])
def kline():
    """K线 + 全部指标 (前端主图数据源)。

    观测: KLINE_PERF_LOG=1 时打一条 kline_perf 日志, 分解磁盘命中 / 实际数据源 /
    强制行情往返 / 指标计算 / 序列化耗时, 用于定位切换标的忽快忽慢的瓶颈。
    响应头 Server-Timing 的 app 是路由内部总耗时，不含服务器排队及网络传输。
    """
    timing = {}
    t0 = time.perf_counter()
    response = None
    try:
        response = _kline_body(timing)
        return response
    finally:
        perf.add_ms(timing, "total_ms", (time.perf_counter() - t0) * 1000.0)
        if response is not None:
            response.headers["Server-Timing"] = ", ".join(
                f"{'app' if key == 'total_ms' else key[:-3]};dur={value}"
                for key, value in timing.items() if key.endswith("_ms")
            )
        if perf.ENABLED:
            hot = {k: v for k, v in perf.counters().items() if v}
            log.info("kline_perf %s counters=%s", perf.fmt(
                timing,
                symbol=request.args.get("symbol"),
                period=request.args.get("period") or "1d",
            ), hot or "-")


def _listing_day(symbol):
    value = str((peek_instrument_meta(symbol) or {}).get("listing_date") or "")
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _history_close_matches(close, anchor):
    return close is not None and anchor is not None and np.isclose(close, anchor, rtol=1e-6, atol=0.0005)


def _history_warmup(bars, limit, warmup):
    seed = bars.iloc[:-limit].tail(warmup)
    fields = list(_HISTORY_INPUT_FIELDS)
    return [[_safe_float(value) for value in row] for row in seed[fields].itertuples(index=False, name=None)]


def _fetch_history_page(symbol, period, adjust, cursor, anchor_close, limit, warmup):
    # 请求包含游标这根，以确认复权口径，也能补齐日 K 仓边界上的残缺周/月柱。
    zone = {"us": "America/New_York", "hk": "Asia/Hong_Kong"}.get(_symbol_market(symbol), "Asia/Shanghai")
    end = datetime.combine(cursor + timedelta(days=1), clock_time.min, ZoneInfo(zone))
    frame = fetch_af_history(symbol, period, limit + max(249, warmup) + 2,
                             adjust, int(end.timestamp() * 1000) - 1)
    if frame is None:
        raise ValueError("历史行情缺少标的")
    payload = {"symbol": symbol, "period": period, "meta": {"adjust": adjust, "source": "alphafeed"},
               "history_cursor": True, "history_remote": True, "history_extended": True,
               "fields": ["date", *(name for name, _ in _BAR_FIELDS)], "rows": [],
               "warmup_closes": [], "has_more": False}
    if frame.empty:
        return {**payload, "history_end": cursor.isoformat()}

    days = frame.index.date
    if days[-1] != cursor:
        raise ValueError("历史游标与当前图表无法对齐")
    close = _safe_float(frame["close"].iloc[-1])
    payload.update(anchor_time=cursor.isoformat(), anchor_close=close)
    if anchor_close is not None and not _history_close_matches(close, anchor_close):
        raise ValueError("历史行情复权口径与当前图表不一致")

    frame, _ = compute_all_indicators(frame, period, serialize=False)
    bars = frame.iloc[:-1]
    payload["rows"] = serialize_bars(bars.tail(limit), period, packed=True)
    if payload["rows"] or period != "1d":
        payload["history_warmup"] = _history_warmup(bars, limit, warmup)
    payload["warmup_closes"] = [_short_chart_price(_safe_float(close))
                                for close in bars["close"].iloc[:-limit].tail(warmup)]
    if period != "1d":
        payload["anchor_row"] = serialize_bars(frame.tail(1), period, packed=True)[0]
    # 短页可能是上游返回上限。用最早一根再探一次，直到上游也只返回游标本身。
    first = date.fromisoformat(payload["rows"][0][0]) if payload["rows"] else cursor
    listing = _listing_day(symbol) if period == "1d" else None
    payload["has_more"] = bool(payload["rows"]) and first != listing
    if not payload["has_more"]:
        payload["history_end"] = first.isoformat()
    return payload


def _history_response(symbol, period, adjust, cursor, anchor_close, limit, warmup, *, raw=False, timing=None):
    args = (symbol, period, adjust, cursor, anchor_close, limit, warmup)
    key = (*args, raw)
    with _history_lock:
        cached = _history_cache.get(key)
        pending = _history_pending.get(key)
        leader = cached is None and pending is None
        if leader:
            pending = _history_pending[key] = Future()

    if cached is not None:
        with perf.Span(timing, "json_ms"):
            return _json(cached, compact=True)

    if leader:
        try:
            if period in MINUTE_PERIODS:
                payload = _fetch_minute_history_page(*args, raw=raw, timing=timing)
            else:
                payload = _fetch_history_page(*args)
            # 7 列原始行情的 900 行比 39 列指标的 300 行占用更少，切回分钟图时可复用。
            # 全历史的大页仍只合并在途请求，不挤占 LRU。
            if len(payload["rows"]) <= SEGMENT_PAGE_SIZE * (3 if raw else 1):
                _history_cache.set(key, payload)
            pending.set_result(payload)
        except Exception as exc:
            pending.set_exception(exc)
            log.warning("历史K线加载失败 %s %s %s: %s", symbol, period, cursor, _sanitize_error(exc))
        finally:
            with _history_lock:
                del _history_pending[key]
    try:
        with perf.Span(None if leader else timing, "coalesced_wait_ms"):
            payload = pending.result(timeout=10)
        with perf.Span(timing, "json_ms"):
            return _json(payload, compact=True)
    except market_hours.CalendarUnavailable:
        raise
    except Exception as exc:
        if isinstance(exc, kline_source.SourceBusy) or getattr(exc, "status_code", None) == 429:
            return _error("AlphaFeed 行情额度暂忙，请稍后重试", 429)
        return _error("历史行情暂时无法加载，请重试", 503)


def _segment_week(stamp):
    return pd.Period(stamp, freq="W-SUN")


def _segment_bucket(stamp, period):
    return pd.Period(stamp, freq="M") if period == "1M" else _segment_week(stamp)


def _segment_bounds(source, first, last):
    minute = source in MINUTE_PERIODS
    fmt = "%Y-%m-%d %H:%M" if minute else "%Y-%m-%d"
    start, end = (datetime.strptime(value, fmt) for value in (first, last))
    if start.strftime(fmt) != first or end.strftime(fmt) != last or start > end:
        raise ValueError("无效的线段日期")
    if source == "1w":
        start -= timedelta(days=start.weekday())
        end += timedelta(days=6 - end.weekday())
    if source == "1M":
        lower = start.replace(day=1)
        upper = datetime.combine(_segment_week(end).end_time.date(), clock_time.max)
        return lower, upper, start, end
    if minute:
        # 分钟柱以结束时间标记，上一根大周期柱的结束时间在区间之外。
        return start - timedelta(minutes=int(source[:-1]) - 1), end, start, end
    return start, end + timedelta(days=1, microseconds=-1), start, end


def _segment_history(symbol, period, adjust, lower, upper, retention, now):
    """从目标区间右侧往前取，保留视窗留白和指标预热所需的前置行情。"""
    padding = max(timedelta(days=35 if period == "1M" else 7), (upper - lower) / 3)
    earliest = lower - padding
    if retention:
        earliest = max(earliest, retention)
    cursor = min(upper + padding, now.replace(tzinfo=None) + timedelta(minutes=30))
    minute = retention is not None
    page_size = MINUTE_SYMBOL_MAX_BARS if minute else 1500
    pages = []
    for _ in range(16):
        end_ms = int(cursor.replace(tzinfo=now.tzinfo).timestamp() * 1000)
        options = {"minute_symbol": True} if minute else {}
        page = fetch_af_history(symbol, period, page_size, adjust, end_ms, **options)
        if page is None or page.empty:
            break
        page = page.loc[page.index <= cursor]
        if page.empty:
            raise ValueError("历史行情未按指定时间返回")
        pages.append(page)
        if page.index[0] <= earliest:
            break
        earliest_bar = page.index[0]
        if period in ("1w", "1M"):
            # 倒取时跳过已加载的周期，避免上游再返回同一根未收完的周/月柱。
            earliest_bar = _segment_bucket(earliest_bar, period).start_time
        cursor = earliest_bar.to_pydatetime() - timedelta(milliseconds=1)
    if not pages:
        return None
    frame = pd.concat(reversed(pages)).sort_index()
    if retention:
        frame = frame.loc[frame.index >= retention]
    return frame


def _extend_segment_daily_warmup(frame, symbol, adjust, now, missing):
    """补齐下钻首柱之前的预热，保留原有可见窗口和右侧行情。"""
    listing = _listing_day(symbol)
    cursor = frame.index[0]
    anchor_close = frame["close"].iloc[0]
    pages = []
    while missing > 0 and (listing is None or cursor.date() > listing):
        end = (cursor + timedelta(days=1, milliseconds=-1)).replace(tzinfo=now.tzinfo)
        try:
            page = fetch_af_history(symbol, "1d", missing + 1, adjust, int(end.timestamp() * 1000))
        except Exception as exc:
            log.warning("下钻日K预热补取失败 %s: %s", symbol, _sanitize_error(exc))
            break
        if page is None or cursor not in page.index or not _history_close_matches(page.at[cursor, "close"], anchor_close):
            # 只拼接收盘价能对齐的历史。预热不可用时仍可用已有行情下钻。
            break
        older = page.loc[:cursor].iloc[:-1].tail(missing)
        if older.empty:
            break
        pages.append(older)
        cursor = older.index[0]
        anchor_close = older["close"].iloc[0]
        missing -= len(older)
    return pd.concat([*reversed(pages), frame]) if pages else frame


def _segment_sessions(market, day, zone, schedule_end):
    if market == "cn":
        return market_hours.trading_sessions(datetime.combine(day, clock_time.min))
    schedule = kline_source._overseas_sessions(market, schedule_end)
    stamp = pd.Timestamp(day)
    if stamp not in schedule.index:
        return ()
    row = schedule.loc[stamp]

    def local(field):
        return row[field].tz_convert(zone).tz_localize(None)

    if pd.notna(row.get("break_start")) and row["break_end"] < row["market_close"]:
        return ((local("market_open"), local("break_start")), (local("break_end"), local("market_close")))
    return ((local("market_open"), local("market_close")),)


@lru_cache(maxsize=2048)
def _minute_sessions_for_day(market, day):
    # 按市场而非标的缓存，每月复用同一张交易日历，包含半日市。
    month_end = day.replace(day=calendar.monthrange(day.year, day.month)[1])
    return _segment_sessions(market, day, kline_source.exchange_zone(market), month_end)


@lru_cache(maxsize=512)
def _period_close(market, period, stamp):
    """末柱对应的交易所当地收盘时刻。周、月的标签可以停留在期内任一交易日。"""
    if period not in HISTORY_PERIODS or not stamp:
        return None
    try:
        first = day = date.fromisoformat(stamp[:10])
        if period == "1w":
            first = day - timedelta(days=day.weekday())
            # A 股周线只需核验至周五，不能因周末迈入尚未公布的下一年而失效。
            day = first + timedelta(days=4 if market == "cn" else 6)
        if period == "1M":
            day = day.replace(day=calendar.monthrange(day.year, day.month)[1])
            first = day.replace(day=1)
        while day >= first:
            sessions = _minute_sessions_for_day(market, day)
            if sessions:
                return sessions[-1][1].strftime("%Y-%m-%d %H:%M")
            day -= timedelta(days=1)
    except (ValueError, KeyError, ImportError, OverflowError):
        pass
    return None


def _minute_timestamp_phases(symbol, period, index):
    """从同源完整窗口的交易时段边界识别柱标签；切页前调用，内点不构成按日证据。"""
    if period not in MINUTE_PERIODS:
        return {}
    market = _symbol_market(symbol)
    if index.tz is not None:
        index = index.tz_convert(kline_source.exchange_zone(market))
    minutes_by_day = {}
    for day, minute in zip(index.date, index.hour * 60 + index.minute):
        minutes_by_day.setdefault(day, set()).add(minute)
    by_day = {}
    trading_sessions = {}
    auction_seen = False
    for day, minutes in minutes_by_day.items():
        try:
            sessions = _minute_sessions_for_day(market, day)
        except (ValueError, KeyError, OverflowError, ImportError):
            continue
        if not sessions:
            continue
        if market != "cn":
            # 复盘按交易所当地时钟合成。即使分页只有盘中柱，也要保留实际午休和半日市边界。
            trading_sessions[day.isoformat()] = [
                [a.hour * 60 + a.minute, b.hour * 60 + b.minute] for a, b in sessions
            ]
        opens = {a.hour * 60 + a.minute for a, _ in sessions}
        closes = {b.hour * 60 + b.minute for _, b in sessions}
        # A 股 09:30 的 1m 柱可能是独立集合竞价。只靠这一根不能判为起相位，
        # 午后开市柱或明确结束柱才作为区分两种相位的证据。
        morning_open = min(opens)
        auction = market == "cn" and period == "1m" and morning_open in minutes
        if auction:
            opens.discard(morning_open)
            auction_seen = True
        if minutes & closes:
            by_day[day.isoformat()] = "end_with_auction" if auction else "end"
        elif minutes & opens:
            by_day[day.isoformat()] = "start"
    evidence = set(by_day.values())
    # 只有内部分钟的残页沿用同源已知相位；没有证据时沿用历史末相位口径。
    default = "start" if evidence == {"start"} else ("end_with_auction" if auction_seen else "end")
    result = {"timestamp_phase": default, "timestamp_phases": by_day}
    if trading_sessions:
        result["trading_sessions"] = trading_sessions
    return result


def _segment_trading_days(market, start, end, now, listing):
    wall_now = now.replace(tzinfo=None)
    day = max(start, listing) if listing else start
    last_day = min(end, wall_now.date())
    while day <= last_day:
        sessions = _segment_sessions(market, day, now.tzinfo, last_day)
        if sessions and sessions[0][0] < wall_now:
            yield day
        day += timedelta(days=1)


def _segment_endpoint_bars(symbol, source, first, last, now, target=None, phases=("end", "end")):
    market = _symbol_market(symbol)
    if source == "1w":
        listing = _listing_day(symbol)
        weeks = {first.date(), last.date() - timedelta(days=6)}
        days = set()
        for week in weeks:
            trading_days = set(_segment_trading_days(market, week, week + timedelta(days=6), now, listing))
            if not trading_days:
                return set()
            days.update(trading_days)
        return days

    step = timedelta(minutes=int((target or SEGMENT_PERIODS[source])[:-1]))
    parent_span = timedelta(minutes=int(source[:-1])) if source in MINUTE_PERIODS else None
    expected = set()
    for anchor, phase in zip((first, last), phases):
        sessions = _segment_sessions(market, anchor.date(), now.tzinfo, anchor.date())
        closes = set()
        for opened, closed in sessions:
            start, end = opened, closed
            if parent_span is not None:
                if phase == "start":
                    if not opened <= anchor < closed:
                        continue
                    if (anchor - opened) % parent_span:
                        return set()
                    start, end = anchor, min(anchor + parent_span, closed)
                elif not opened < anchor <= closed:
                    continue
                elif target:
                    # 每个连续交易时段独立分桶。港美股末根 60 分钟柱可能只有 30 分钟。
                    slot = (anchor - opened - timedelta(microseconds=1)) // parent_span
                    start = opened + slot * parent_span
                    end = min(start + parent_span, closed)
                    if end != anchor:
                        return set()
                else:
                    start, end = max(opened, anchor - parent_span), anchor
            while start < end:
                start = min(start + step, end)
                closes.add(start)
        if not closes:
            return set()
        expected.update(closes)
    return expected


def _chan_segment_labels(symbol, period, expected, phases):
    """以目标周期自己的开/闭标签校验端点。短尾柱需从开市时刻推算，不能倒减整周期。"""
    step = timedelta(minutes=int(period[:-1]))
    labels = set()
    for close in expected:
        day = close.date()
        if phases["timestamp_phases"].get(day.isoformat(), phases["timestamp_phase"]) == "start":
            sessions = _minute_sessions_for_day(_symbol_market(symbol), day)
            opened = next(a for a, b in sessions if a < close <= b)
            close = opened + (close - opened - timedelta(microseconds=1)) // step * step
        labels.add(close)
    return labels


def _segment_clock(symbol, period):
    zone = kline_source.exchange_zone(_symbol_market(symbol))
    now = market_hours.now().replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(zone)
    retention = (datetime.combine(now.date() - timedelta(days=MINUTE_HISTORY_DAYS), clock_time.min)
                 if period in MINUTE_PERIODS else None)
    return now, retention


def _segment_tail_meta(symbol, period, stamp, now):
    # 与主图一致，行情取样时间用北京时间，收盘时间用交易所当地时间。
    meta = {"bars_asof": now.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")}
    try:
        meta["period_close"] = _period_close(_symbol_market(symbol), period, _bar_date(stamp, period))
    except market_hours.CalendarUnavailable:
        # 已有的历史柱仍可展示，无法判断的收盘时间不能用工作日猜测。
        meta.update(period_close=None, calendar_paused=True, calendar_source="unavailable")
    return meta


def _review_tail_incomplete(symbol, period, stamp, now, phases):
    """只标记当前仍在形成的柱；日、周、月的标签为最后实际交易日。"""
    if period in ("1w", "1M"):
        # 日内收盘和换日只改变标签，周、月须等交易所该周期的最后一场交易结束。
        close = _period_close(_symbol_market(symbol), period, _bar_date(stamp, period))
        return stamp.date() <= now.date() and bool(close and now.strftime("%Y-%m-%d %H:%M") < close)
    if stamp.date() != now.date():
        return False
    try:
        sessions = _minute_sessions_for_day(_symbol_market(symbol), now.date())
    except (ValueError, KeyError, OverflowError, ImportError):
        return False
    wall = now.replace(tzinfo=None)
    if period == "1d":
        # 午休后当日柱仍会变化。
        return bool(sessions) and sessions[0][0] <= wall < sessions[-1][1]
    phase = phases.get("timestamp_phases", {}).get(now.date().isoformat(), phases.get("timestamp_phase"))
    step = timedelta(minutes=int(period[:-1]))
    for opened, closed in sessions:
        if opened <= wall < closed:
            start = opened + ((wall - opened) // step) * step
            label = start if phase == "start" else min(start + step, closed)
            return stamp == label
    return False


def _fetch_minute_history_page(symbol, period, adjust, cursor, anchor_close, limit, warmup, *, raw=False, timing=None):
    now, retention = _segment_clock(symbol, period)
    fields = _RAW_FIELDS if raw else _BAR_FIELDS
    payload = {"symbol": symbol, "period": period, "meta": {"adjust": adjust, "source": "alphafeed"},
               "history_cursor": True, "history_remote": True, "history_extended": True,
               "minute_history": True, "fields": ["date", *(name for name, _ in fields)],
               "rows": [], "has_more": False}
    if cursor <= retention:
        return {**payload, "history_end": _bar_date(cursor, period)}
    count = limit + max(SEGMENT_WARMUP_BARS, warmup) + 1
    end_ms = int(cursor.replace(tzinfo=now.tzinfo).timestamp() * 1000)
    with perf.Span(timing, "fetch_ms"):
        frame = fetch_af_history(symbol, period, count, adjust, end_ms, minute_symbol=True)
    if frame is None or frame.empty:
        raise ValueError("分钟历史缺少接缝行情")
    frame = frame.loc[retention:cursor]
    if cursor not in frame.index or (anchor_close is not None
                                    and not _history_close_matches(frame.at[cursor, "close"], anchor_close)):
        raise ValueError("分钟历史与当前图表无法对齐")
    payload.update(anchor_time=_bar_date(cursor, period), anchor_close=_safe_float(frame.at[cursor, "close"]))
    if len(frame) == 1:
        return {**payload, "history_end": _bar_date(cursor, period)}
    # 缠论补起点的多页行情由浏览器合并后统一计算指标，仍需预热和原始时间标签。
    bars = frame.iloc[:-1]
    if not raw:
        with perf.Span(timing, "indicators_ms"):
            bars, _ = compute_all_indicators(bars, period, serialize=False)
    with perf.Span(timing, "serialize_ms"):
        payload.update(_minute_timestamp_phases(symbol, period, frame.index))
        older = bars.tail(limit)
        more = older.index[0] > retention
        payload.update(rows=serialize_bars(older, period, packed=True, raw=raw), has_more=more,
                       history_warmup=_history_warmup(bars, limit, warmup),
                       warmup_closes=[_short_chart_price(_safe_float(close))
                                      for close in bars["close"].iloc[:-limit].tail(warmup)])
    if not more:
        payload["history_end"] = _bar_date(older.index[0], period)
    return payload


def _segment_page_anchor(frame, period, cursor, before):
    if frame is None or frame.empty:
        return None
    if cursor in frame.index:
        return pd.Timestamp(cursor)
    if period in ("1w", "1M") and not before:
        same_bucket = frame.loc[cursor:_segment_bucket(cursor, period).end_time]
        if not same_bucket.empty:
            return same_bucket.index[-1]
    return None


def _segment_previous_bar_matches(frame, index, previous):
    day, close = previous
    return index > 0 and frame.index[index - 1] == day and _history_close_matches(frame["close"].iloc[index - 1], close)


def _segment_page_frame(symbol, period, adjust, cursor, anchor_close, before, now, retention, previous,
                        limit=SEGMENT_PAGE_SIZE):
    """取紧邻游标的一页，复用日周月线历史来源和按标的分钟接口。"""
    if period in ("1d", "1w", "1M"):
        local, _, _ = fetch_kline_ex(symbol, period, DAILY_COUNT, adjust=adjust, quote_fresh=False)
        anchor = _segment_page_anchor(local, period, cursor, before)
        if anchor is not None and anchor > cursor:
            if previous is None or _segment_previous_bar_matches(local, local.index.get_loc(anchor), previous):
                return local, local.index[-1].date() < now.date()
        elif anchor is not None and (anchor_close is None
                                     or _history_close_matches(local.at[anchor, "close"], anchor_close)):
            index = local.index.get_loc(anchor)
            first = index - limit if before else index
            if (before and index > 0) or (not before and index < len(local) - 1):
                # 本地窗口可能从历史中间开始，补页首柱也需要完整的指标预热。
                if first >= SEGMENT_WARMUP_BARS or local.index[0].date() == _listing_day(symbol):
                    return local, local.index[-1].date() < now.date()

    options = {"minute_symbol": True} if retention is not None else {}
    if before:
        end = cursor + timedelta(days=1, milliseconds=-1) if retention is None else cursor
        end_ms = int(end.replace(tzinfo=now.tzinfo).timestamp() * 1000)
        frame = fetch_af_history(symbol, period, limit + SEGMENT_WARMUP_BARS + 1, adjust, end_ms, **options)
        if frame is not None and not frame.empty:
            frame = frame.loc[:cursor]
            if retention is not None:
                frame = frame.loc[retention:]
        return frame, False

    # 按结束游标倒取，但只取靠近接缝的柱。即使跨午休/休市，分页也不会跳过中间的柱。
    latest = now.replace(tzinfo=None)
    days = {"1M": 31 * limit, "1w": 7 * limit, "1d": 900, "60m": 365,
            "30m": 180, "15m": 90, "5m": 45, "1m": 9}[period]
    span = timedelta(days=days)
    page_size = MINUTE_SYMBOL_MAX_BARS if retention is not None else 1500
    end = min(latest, cursor + span)
    for _ in range(16):
        end_ms = int(end.replace(tzinfo=now.tzinfo).timestamp() * 1000)
        frame = fetch_af_history(symbol, period, page_size, adjust, end_ms, **options)
        if frame is None or frame.empty:
            return frame, False
        frame = frame.loc[retention:end]
        anchor = _segment_page_anchor(frame, period, cursor, before)
        if anchor is None and not frame.empty and frame.index[0] > cursor and end > cursor + timedelta(days=1):
            # 数据源单页实际条数小于区间所需时，缩小区间再试，保留可校验的接缝。
            span = max((end - cursor) / 2, timedelta(days=1))
            end = cursor + span
            continue
        if anchor is None or anchor > cursor or frame.index[-1] > anchor or end >= latest:
            return frame, end < latest
        end = min(latest, end + span)
    raise ValueError("未能在上游分页范围内定位后续行情")


def _segment_original_close(symbol, period, adjust, cursor, now):
    # 只有一根已加载周/月柱时，回查改标前的收盘价校验复权接缝。
    end = (cursor + timedelta(days=1, milliseconds=-1)).replace(tzinfo=now.tzinfo)
    old = fetch_af_history(symbol, period, 1, adjust, int(end.timestamp() * 1000))
    return _safe_float(old.at[cursor, "close"]) if old is not None and cursor in old.index else None


def _segment_rollover_matches(frame, index, previous, symbol, period, adjust, cursor, anchor_close, now):
    if previous is not None:
        return _segment_previous_bar_matches(frame, index, previous)
    return _history_close_matches(_segment_original_close(symbol, period, adjust, cursor, now), anchor_close)


def _segment_extend_right(frame, symbol, period, adjust, retention, now):
    cursor = frame.index[-1]
    anchor_close = frame["close"].iloc[-1]
    if cursor >= now.replace(tzinfo=None):
        return None
    previous = ((frame.index[-2], frame["close"].iloc[-2])
                if period in ("1w", "1M") and len(frame) > 1 else None)
    following, _ = _segment_page_frame(symbol, period, adjust, cursor, anchor_close, False, now, retention, previous)
    anchor = _segment_page_anchor(following, period, cursor, False)
    if anchor is None:
        return None
    index = int(following.index.get_loc(anchor))
    if index + 1 == len(following):
        return None
    if anchor > cursor:
        if _segment_rollover_matches(following, index, previous, symbol, period, adjust, cursor, anchor_close, now):
            return pd.concat([frame.iloc[:-1], following.iloc[index:]])
    elif _history_close_matches(following.at[anchor, "close"], anchor_close):
        return pd.concat([frame, following.iloc[index + 1:]])
    return None


def _segment_page_response(symbol, period, adjust):
    before = "segment_before" in request.args
    after = "segment_after" in request.args
    chan = request.args.get("chan") == "1"
    if before == after or (period not in SEGMENT_PERIODS and period not in DRAWING_PARENT_PERIODS
                           and not ((after or chan) and period in _CHAN_STEPS)):
        return _error("无效的下钻补页方向或周期")
    fmt = "%Y-%m-%d %H:%M" if period in MINUTE_PERIODS else "%Y-%m-%d"
    value = request.args["segment_before" if before else "segment_after"]
    previous = None
    # 新版客户端本地核对接缝，只发送游标。兼容旧 GET 查询的服务端校验。
    client_verify = request.args.get("verify") == "client"
    try:
        limit = (MINUTE_SYMBOL_MAX_BARS - SEGMENT_WARMUP_BARS - 1
                 if period in MINUTE_PERIODS and request.args.get("history") == "full" else SEGMENT_PAGE_SIZE)
        cursor = datetime.strptime(value, fmt)
        anchor_close = None if client_verify else float(request.args.get("anchor_close", ""))
        if cursor.strftime(fmt) != value or (not client_verify and not np.isfinite(anchor_close)):
            raise ValueError
        weekly_or_monthly = period in ("1w", "1M")
        if ((weekly_or_monthly or request.args.get("review_incomplete") == "1") and after
                and ("anchor_prev_date" in request.args or "anchor_prev_close" in request.args)):
            day = datetime.strptime(request.args.get("anchor_prev_date", ""), fmt)
            close = float(request.args.get("anchor_prev_close", ""))
            if (day.strftime(fmt) != request.args["anchor_prev_date"]
                    or day >= cursor
                    or (weekly_or_monthly and _segment_bucket(day, period) >= _segment_bucket(cursor, period))
                    or not np.isfinite(close)):
                raise ValueError
            previous = day, close
    except ValueError:
        return _error("无效的下钻行情游标")

    now, retention = _segment_clock(symbol, period)
    latest = now.replace(tzinfo=None)
    payload = {"symbol": symbol, "period": period, "meta": {"adjust": adjust},
               "fields": ["date", *(field for field, _ in _BAR_FIELDS)], "rows": [], "has_more": False}
    if cursor.date() > latest.date():
        return _error("下钻行情游标超出已交易日期")
    if retention is not None and cursor < retention:
        if after:
            return _error(f"已加载的分钟行情超出 AlphaFeed 最近 {MINUTE_HISTORY_DAYS} 天的范围，请重新下钻", 422)
        return _json(payload, compact=True)
    unfinished = after and request.args.get("review_incomplete") == "1"
    if after and (cursor > latest or (cursor == latest and not unfinished)):
        return _json(payload, compact=True)

    try:
        frame, more_after = _segment_page_frame(symbol, period, adjust, cursor, anchor_close,
                                                before, now, retention, previous, limit)
        anchor = _segment_page_anchor(frame, period, cursor, before)
        if anchor is None:
            return _error("补页行情与已加载的 K 线无法对齐", 409)
        index = int(frame.index.get_loc(anchor))
        rollover = anchor > cursor
        if client_verify:
            if rollover and request.args.get("single") == "1":
                payload.update(anchor_time=value, anchor_close=_segment_original_close(symbol, period, adjust, cursor, now))
            else:
                payload.update(anchor_time=_bar_date(anchor, period), anchor_close=_safe_float(frame.at[anchor, "close"]))
            if index > 0:
                payload.update(previous_time=_bar_date(frame.index[index - 1], period),
                               previous_close=_safe_float(frame["close"].iloc[index - 1]))
            matches = payload["anchor_close"] is not None
        elif rollover:
            matches = _segment_rollover_matches(frame, index, previous, symbol, period, adjust, cursor, anchor_close, now)
        else:
            matches = _history_close_matches(frame.at[anchor, "close"], anchor_close)
        # An unfinished capture may change before the next bar. Only accept a
        # changed close if the preceding *completed* candle still aligns.
        phases = _minute_timestamp_phases(symbol, period, frame.index)
        # 末柱到达实际收盘后，即使尚无下一根、标签也没改，仍可用前一根已完成柱核对并校准。
        finalized = (unfinished and not rollover
                     and (index + 1 < len(frame)
                          or not _review_tail_incomplete(symbol, period, anchor, now, phases))
                     and ((client_verify and index > 0)
                          or (previous is not None and _segment_previous_bar_matches(frame, index, previous))))
        if not matches and not finalized:
            return _error("补页行情与已加载的 K 线无法对齐", 409)
        if before:
            start, stop = max(0, index - limit), index
            first = frame.index[start]
            floor = retention.date() if retention is not None else _listing_day(symbol)
            more = start > 0 or (stop > start and (floor is None or first.date() > floor))
        else:
            start, stop = index + 1, min(len(frame), index + 1 + limit)
            more = stop < len(frame) or more_after
        if start == stop and not (rollover or finalized):
            return _json(payload, compact=True)
        seed = max(0, (start if before else index) - SEGMENT_WARMUP_BARS)
        computed, _ = compute_all_indicators(frame.iloc[seed:max(stop, index + 1)], period, serialize=False)
        if rollover or finalized:
            payload["anchor_row"] = serialize_bars(computed.iloc[index - seed:index - seed + 1], period, packed=True)[0]
            if previous is not None or (client_verify and index > seed):
                payload["previous_obv"] = _safe_float(computed["obv"].iloc[index - seed - 1])
        if after:
            payload["meta"].update(_segment_tail_meta(symbol, period, frame.index[stop - 1], now))
        # 仅替换周/月接缝时 rows 为空，末柱仍是返回的 anchor_row。
        if (after and client_verify and stop == len(frame)
                and _review_tail_incomplete(symbol, period, frame.index[stop - 1], now, phases)):
            payload["tail_incomplete"] = True
        return _json({**payload, **phases, "has_more": more,
                      "rows": serialize_bars(computed.iloc[start - seed:stop - seed], period, packed=True),
                      "anchor_obv": _safe_float(computed["obv"].iloc[index - seed]),
                      "warmup_closes": [_short_chart_price(float(close)) for close in frame["close"].iloc[seed:start]]
                      if before else []}, compact=True)
    except kline_source.SourceBusy:
        return _error("AlphaFeed 行情额度暂忙，请稍后重试", 429)
    except market_hours.CalendarUnavailable:
        raise
    except Exception as exc:
        log.warning("下钻窗口补页失败 %s %s: %s", symbol, period, _sanitize_error(exc))
        if getattr(exc, "status_code", None) == 429:
            return _error("AlphaFeed 行情额度暂忙，请稍后重试", 429)
        return _error("历史行情暂时无法加载，请重试", 503)


@api_bp.route("/api/review-range")
def review_range():
    """Explicit online lookup only. One bounded page per call, same shared AF budget."""
    symbol = normalize_symbol(request.args.get("symbol", ""))
    period = request.args.get("period", "")
    if not symbol or len(symbol) > 32 or period not in MINUTE_PERIODS:
        return _error("请指定标的和分钟周期")
    now, floor = _segment_clock(symbol, period)
    try:
        start = datetime.strptime(request.args.get("start", ""), "%Y-%m-%d")
        end = datetime.strptime(request.args.get("end", ""), "%Y-%m-%d")
        upper = min(now.replace(tzinfo=None), end.replace(hour=23, minute=59))
        if request.args.get("before"):
            upper = min(upper, datetime.strptime(request.args["before"], "%Y-%m-%d %H:%M") - timedelta(minutes=1))
        if start > upper:
            raise ValueError
    except (ValueError, OverflowError):
        return _error("请检查起止日期")
    if start < floor:
        return _error(f"在线分钟数据限最近 {MINUTE_HISTORY_DAYS} 天，更早的日期请导入历史文件", 422)
    try:
        end_ms = int(upper.replace(tzinfo=now.tzinfo).timestamp() * 1000)
        frame = fetch_af_history(symbol, period, MINUTE_SYMBOL_MAX_BARS, "forward", end_ms, minute_symbol=True)
        if frame is not None:
            frame = frame.loc[floor:upper]
        # 恰好满一页时，下一页可能只有预热数据，或已到数据源起点。
        before = request.args.get("before")
        if frame is None or frame.empty:
            if before:
                return _json({"rows": [], "has_more": False}, compact=True)
            return _error("在线行情未覆盖所选日期，请导入文件", 404)
        if frame.index[-1] < start and not before:
            return _error("在线行情未覆盖所选日期，请导入文件", 404)
        first = max(0, int(frame.index.searchsorted(start)) - SEGMENT_WARMUP_BARS)
        phases = _minute_timestamp_phases(symbol, period, frame.index)
        if _review_tail_incomplete(symbol, period, frame.index[-1], now, phases):
            phases["tail_incomplete"] = True
        # 页是倒序获取的。拼好 OHLCV 后统一在本机计算历史指标。
        return _json({"symbol": symbol, "period": period, "adjust": "forward",
                      "rows": serialize_bars(frame.iloc[first:], period, packed=True, raw=True),
                      "fields": ["date", *(key for key, _ in _RAW_FIELDS)],
                      **phases,
                      "has_more": frame.index[0] > start and len(frame) >= MINUTE_SYMBOL_MAX_BARS}, compact=True)
    except kline_source.SourceBusy:
        return _error("行情额度暂忙，请稍后再试", 429)
    except Exception as exc:
        log.warning("复盘分钟区间读取失败 %s", _sanitize_error(exc))
        return _error("在线行情暂时不可用", 503)


def _segment_kline_response(symbol, period, adjust):
    source = request.args.get("source_period")
    exact = request.args.get("segment_exact") == "1"
    chan = request.args.get("chan") == "1"
    returning = exact and (DRAWING_PARENT_PERIODS.get(source) == period
                           or (chan and _CHAN_STEPS.get(period) == source))
    if not source or (not returning and SEGMENT_PERIODS.get(source) != period
                      and not (chan and _CHAN_STEPS.get(source) == period)):
        return _error("不支持这个线段跳转周期")
    bucket_range = returning and period in ("1w", "1M")
    include_next = returning and request.args.get("segment_next") == "1"
    try:
        if exact:
            # 已绑定的矩形锚点就是目标周期柱，无需再展开成大周期的整根区间。
            fmt = "%Y-%m-%d %H:%M" if period in MINUTE_PERIODS else "%Y-%m-%d"
            stamps = [request.args.get(name, "") for name in ("segment_start", "segment_end")]
            first, last = (datetime.strptime(stamp, fmt) for stamp in stamps)
            if [first.strftime(fmt), last.strftime(fmt)] != stamps or first > last:
                raise ValueError("invalid destination range")
            lower, upper = first, last
        else:
            lower, upper, first, last = _segment_bounds(
                source, request.args.get("segment_start", ""), request.args.get("segment_end", ""))
    except (ValueError, OverflowError):
        return _error("无效的线段日期")
    now, retention = _segment_clock(symbol, period)
    if retention is not None and lower < retention:
        return _error(f"所选区间超出 AlphaFeed 最近 {MINUTE_HISTORY_DAYS} 天的分钟行情范围", 422)
    last_bucket_start = last.date() - timedelta(days=6 if source == "1w" and not exact else 0)
    if last_bucket_start > now.date():
        return _error("所选线段超出已交易的日期", 422)

    try:
        if bucket_range:
            first_bucket, last_bucket = (_segment_bucket(stamp, period) for stamp in (first, last))
            lower = first_bucket.start_time
            upper = datetime.combine(min(last_bucket.end_time.date(), now.date()), clock_time.max)
        elif period == "1w":
            # 月柱和已保存周框的日期都来自标的实际交易日，可用来校验端点周。
            # 月内整周停牌时没有对应柱，正常跳过。
            upper = datetime.combine(min(_segment_week(last).end_time.date(), now.date()), clock_time.max)
            expected = {first, last}
        else:
            if exact:
                expected = {first, last}
            elif chan and source in MINUTE_PERIODS:
                phases = tuple(request.args.get(f"chan_{field}_phase", "end") for field in ("first", "last"))
                if any(p not in ("start", "end", "end_with_auction") for p in phases):
                    return _error("无效的线段端点时间标签")
                expected = _segment_endpoint_bars(symbol, source, first, last, now, target=period, phases=phases)
                if expected:
                    lower, upper = min(expected), max(expected)
            else:
                expected = _segment_endpoint_bars(symbol, source, first, last, now)
            if not expected:
                return _error("所选线段端点没有对应的交易时段", 404)
            if period in MINUTE_PERIODS and max(expected) > now.replace(tzinfo=None):
                return _error("所选线段端点的交易时段尚未结束", 422)

        def covered(frame):
            if frame is None or frame.empty:
                return False
            stamps = frame.loc[lower:upper].index
            if bucket_range:
                buckets = {_segment_bucket(stamp, period) for stamp in stamps}
                return {first_bucket, last_bucket}.issubset(buckets)
            if period == "1w":
                closes = dict(zip(stamps.to_period("W-SUN"), stamps))
                return all(closes.get(_segment_week(day), pd.Timestamp.min) >= day for day in expected)
            return expected.issubset(stamps.date if source == "1w" and not exact else stamps)

        frame, name, vendor = (None, symbol, "alphafeed")
        if period in ("1d", "1w", "1M"):
            frame, name, vendor = fetch_kline_ex(symbol, period, DAILY_COUNT, adjust=adjust, quote_fresh=False)
        # 日 K 仓可能从周/月中截断。选区触及仓的首个周期时，改取完整柱。
        truncated_bucket = (period in ("1w", "1M") and vendor == "daily_chart"
                            and frame is not None and not frame.empty
                            and _segment_bucket(frame.index[0], period) >= _segment_bucket(lower, period))
        if truncated_bucket or not covered(frame):
            frame = _segment_history(symbol, period, adjust, lower, upper, retention, now)
            vendor = "alphafeed"
        if chan and not exact and period in MINUTE_PERIODS and frame is not None and not frame.empty:
            phases = _minute_timestamp_phases(symbol, period, frame.index)
            expected = _chan_segment_labels(symbol, period, expected, phases)
            lower, upper = min(expected), max(expected)
        if not covered(frame):
            return _error("目标周期行情未覆盖线段的两端", 404)

        left, right = map(int, frame.index.searchsorted([lower, upper], side="left"))
        right += int(right < len(frame) and frame.index[right] == upper)
        if include_next:
            if right == len(frame):
                # 柱间折点需要下一根实际交易柱，停牌或长假可能超出初始窗口的留白。
                frame = _segment_extend_right(frame, symbol, period, adjust, retention, now)
                if frame is None:
                    return _error("目标周期行情未覆盖柱间折点的下一根 K 线", 404)
            right += 1
        pad = max(SEGMENT_CONTEXT_BARS, (right - left + 4) // 5)
        start = max(0, left - pad)
        stop = min(len(frame), right + pad)
        if period == "1d" and start < SEGMENT_WARMUP_BARS:
            count = len(frame)
            frame = _extend_segment_daily_warmup(frame, symbol, adjust, now, SEGMENT_WARMUP_BARS - start)
            added = len(frame) - count
            left, right, start, stop = left + added, right + added, start + added, stop + added
        seed = max(0, start - SEGMENT_WARMUP_BARS)
        computed, indicators = compute_all_indicators(frame.iloc[seed:stop], period, serialize=False)
        rows = serialize_bars(computed.tail(stop - start), period, packed=True)
        inst_meta = peek_instrument_meta(symbol) or {}
        is_etf = _is_etf(symbol)
        phases = _minute_timestamp_phases(symbol, period, frame.index)
        tail = frame.index[stop - 1]
        if stop == len(frame) and _review_tail_incomplete(symbol, period, tail, now, phases):
            phases["tail_incomplete"] = True
        return _json({
            "symbol": symbol, "period": period, "name": inst_meta.get("name") or name or symbol,
            **phases,
            "count": len(rows), "has_more": False, "is_etf": is_etf, "is_index": _instrument_is_index(symbol),
            "fields": ["date", *(field for field, _ in _BAR_FIELDS)], "rows": rows,
            "segment_window": {"first": rows[left - start][0], "last": rows[right - start - 1][0]},
            "segment_more": {"before": start > 0 or retention is None or frame.index[0].date() > retention.date(),
                             "after": stop < len(frame) or frame.index[-1].date() < now.date()
                             or period in MINUTE_PERIODS and frame.index[-1] < now.replace(tzinfo=None)},
            "warmup_closes": [_short_chart_price(float(close)) for close in frame["close"].iloc[seed:start]],
            "macd_params": indicators.get("macd", {}).get("params"),
            "meta": {**_session_meta(), **_segment_tail_meta(symbol, period, tail, now),
                     "source": vendor, "adjust": adjust,
                     "deferred": ["premium"] if is_etf and period == "1d" else [],
                     "last_trade_date": _bar_date(frame.index[-1], period)},
        }, compact=True)
    except kline_source.SourceBusy:
        return _error("AlphaFeed 行情额度暂忙，请稍后重试", 429)
    except market_hours.CalendarUnavailable:
        raise
    except Exception as exc:
        log.warning("线段下钻行情加载失败 %s %s: %s", symbol, period, _sanitize_error(exc))
        if getattr(exc, "status_code", None) == 429:
            return _error("AlphaFeed 行情额度暂忙，请稍后重试", 429)
        return _error("目标周期历史行情暂时无法加载，请重试", 503)


def _kline_body(timing):
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")

    symbol = normalize_symbol(symbol_raw)
    period = request.args.get("period") or "1d"
    # 复权: forward(前,默认) / hfq(后) / none(不复权); 分钟周期固定前复权 (源口径)
    adjust = kline_source.normalize_adjust(request.args.get("adjust"))
    if period in MINUTE_PERIODS:
        adjust = kline_source.ADJUST_FORWARD
    if "segment_before" in request.args or "segment_after" in request.args:
        return _segment_page_response(symbol, period, adjust)
    if "source_period" in request.args or "segment_start" in request.args or "segment_end" in request.args:
        return _segment_kline_response(symbol, period, adjust)
    # 日K: 3年可见 + RSI 收敛 warmup (DAILY_COUNT 模块常量, tail 接口须同 count)
    if period == "1d":
        default_count = DAILY_COUNT
    else:
        default_count = MINUTE_COUNTS.get(period, 200)
    try:
        count = min(int(request.args.get("count") or str(default_count)), 1500)
    except ValueError:
        count = default_count

    packed = request.args.get("format") == "rows"
    before = request.args.get("before") if packed else None
    history_mode = request.args.get("history")
    minute_history = packed and period in MINUTE_PERIODS and history_mode in ("1", "local", "remote", "full")
    client_verify = request.args.get("verify") == "client"
    minute_cursor = minute_anchor_close = None
    if minute_history and before:
        try:
            minute_cursor = datetime.strptime(before, "%Y-%m-%d %H:%M")
            if not client_verify:
                minute_anchor_close = float(request.args.get("anchor_close", ""))
            if _bar_date(minute_cursor, period) != before or (not client_verify and not np.isfinite(minute_anchor_close)):
                raise ValueError
            max_limit = MINUTE_SYMBOL_MAX_BARS - SEGMENT_WARMUP_BARS - 1
            default_limit = max_limit if history_mode == "full" else SEGMENT_PAGE_SIZE
            limit = max(1, min(max_limit, int(request.args.get("limit", default_limit))))
        except ValueError:
            return _error("无效的分钟历史游标、接缝价格或分页大小")
        if minute_cursor > _segment_clock(symbol, period)[0].replace(tzinfo=None):
            return _error("分钟历史游标超出已交易时段")
        if history_mode != "local":
            return _history_response(symbol, period, adjust, minute_cursor, minute_anchor_close, limit,
                                     SEGMENT_WARMUP_BARS, raw=request.args.get("raw") == "1", timing=timing)
    history = history_mode if packed and period in HISTORY_PERIODS else None
    history_cursor = history in ("1", "local", "remote")
    cursor = None
    anchor_close = None
    if history_cursor and before:
        try:
            cursor = date.fromisoformat(before)
            before = cursor.isoformat()
        except ValueError:
            return _error("无效的历史日期")
        raw_anchor = request.args.get("anchor_close")
        anchor_close = _safe_float(raw_anchor)
        if raw_anchor is not None and (anchor_close is None or not np.isfinite(anchor_close)):
            return _error("无效的历史接缝价格")
    with_gap_seed = (packed and not before and period in ("1d", "1w", "1M", "60m")
                     and request.args.get("gaps") == "1")
    try:
        limit = max(1, min(1500, int(request.args.get("limit", "1500")))) if packed else None
        if history in ("1", "remote") and before:
            limit = min(300, limit)
        warmup = max(0, min(249, int(request.args.get("warmup", "0")))) if packed else 0
    except ValueError:
        return _error("无效 limit 或 warmup")
    if history == "remote" and cursor:
        return _history_response(symbol, period, adjust, cursor, anchor_close, limit, warmup)
    revision = time.time_ns() // 1000
    cache_key = f"{symbol}:{period}:{count}:{kline_source.adjust_tag(adjust)}"
    if packed:
        cache_key += f":rows:{limit}:{before or ''}:{int(with_gap_seed)}:{warmup}"
        if minute_history:
            cache_key += f":minute_history:{minute_anchor_close}"
        if history_cursor:
            cache_key += f":history:{history}:{anchor_close}"
    available = market_hours.calendar_available()
    paused = not available and _symbol_market(symbol) == "cn"
    trading_day = period in HISTORY_PERIODS and available and market_hours.is_trading_day()
    skip_1d_cache = trading_day and period == "1d"
    # 本地周/月K由实时日K聚合，主图不能在行情补齐后继续返回旧聚合。
    live_aggregate = trading_day and period in ("1w", "1M") and not before
    if period in MINUTE_PERIODS:
        cache = kline_cache_minute
        if _symbol_market(symbol) == "cn":
            now = market_hours.now()
            cache_key += f":{now.date()}:{market_hours.minute_chart_phase(now)}"
    elif period in ("1w", "1M"):
        cache = kline_cache_long
    else:
        cache = kline_cache
    cached = None if skip_1d_cache else cache.get(cache_key)
    # 后复权尾帧切源时绕过旧整图响应，仍由 fetch_kline_ex 选择数据源并复用磁盘缓存。
    tail_source = request.args.get("tail_source")
    if (cached and tail_source and adjust == kline_source.ADJUST_HFQ and not before
            and cached["meta"]["source"] != tail_source):
        cached = None
    if cached and not (live_aggregate and cached["meta"]["source"] == "daily_chart"):
        if timing is not None:
            timing["disk"] = "mem"
        resp = cached.copy()
        resp["meta"] = dict(resp.get("meta") or {})
        resp["meta"].update(cached=True, **_session_meta())
        with perf.Span(timing, "attach_quote_ms"):
            _attach_quote(resp, symbol)
        with perf.Span(timing, "json_ms"):
            return _json(resp, compact=packed)

    bars_asof = market_hours.now()
    try:
        if paused:
            chart = _serve_chart_store(symbol, period, count, adjust, timing, quote_fresh=False,
                                       append_today=False, quote_wait_budget=False, read_only=True)
            if chart is None:
                raise market_hours.CalendarUnavailable("交易日历不可用，无法刷新日 K")
            df, name, source = chart
        else:
            df, name, source = fetch_kline_ex(symbol, period, count, adjust=adjust,
                                             timing=timing, quote_fresh=TODAY_BAR_QUOTE_FRESH,
                                             quote_wait_budget=not TODAY_BAR_QUOTE_FRESH,
                                             **({"append_today": False} if cursor else {}))
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning("获取K线失败 %s %s: %s", symbol, period, _sanitize_error(e))
        return _error("获取K线失败，请稍后重试", 500)

    # 请求的复权无数据 (如 AF 不支持后复权) → 回退前复权重取一次, 保住图表
    adjust_fallback = False
    if df is None and not cursor and adjust != kline_source.ADJUST_FORWARD and period not in MINUTE_PERIODS:
        log.warning("%s %s 无 %s 复权数据, 回退前复权", symbol, period, adjust)
        adjust = kline_source.ADJUST_FORWARD
        adjust_fallback = True
        try:
            df, name, source = fetch_kline_ex(symbol, period, count, adjust=adjust,
                                             timing=timing,
                                             quote_fresh=TODAY_BAR_QUOTE_FRESH,
                                             quote_wait_budget=not TODAY_BAR_QUOTE_FRESH)
        except Exception as e:
            log.warning("复权回退获取失败 %s: %s", symbol, _sanitize_error(e))
        if df is None:
            return _error(f"无法获取 {symbol} 的K线数据", 404)

    if cursor:
        anchors = df.loc[df.index.date == cursor, "close"] if df is not None else ()
        local_close = _safe_float(anchors.iloc[-1]) if len(anchors) else None
        if history == "1" and (not len(anchors) or cursor <= df.index[0].date()):
            return _history_response(symbol, period, adjust, cursor,
                                     anchor_close if anchor_close is not None else local_close, limit, warmup)
        if anchor_close is not None and not _history_close_matches(local_close, anchor_close):
            return _error("历史行情与当前图表无法对齐，请刷新后重试", 503)
    if df is None:
        return _error(f"无法获取 {symbol} 的K线数据", 404)

    if period in MINUTE_PERIODS:
        df = local_minute_frame(df, symbol)
    bars_asof = df.attrs.get("bars_asof", bars_asof)
    quote_fields = _today_quote_fields(df)
    try:
        with perf.Span(timing, "indicators_ms"):
            df, indicators = compute_all_indicators(df, period, serialize=not packed)
    except Exception as e:
        log.warning("指标计算失败 %s %s: %s", symbol, period, _sanitize_error(e))
        return _error("指标计算失败", 500)

    # 主图已是前复权, impulse 直接用 compute_all_indicators 结果 (不再另拉 qfq)

    is_etf = _is_etf(symbol)
    deferred = []
    # 溢价依赖 akshare 净值 (无缓存无超时), 原内联在此处会拖慢每次 ETF 切换。
    # 改为只预热后台计算, 立即返回; 客户端用 /api/kline/deferred 取回 (见 premium.py)。
    if not paused and is_etf and period not in MINUTE_PERIODS:
        premium.request(symbol, period, count, df=df)
        deferred.append("premium")

    if minute_cursor is not None:
        local_close = _safe_float(df.at[minute_cursor, "close"]) if minute_cursor in df.index else None
        if local_close is None or (not client_verify and not _history_close_matches(local_close, minute_anchor_close)):
            return _error("分钟历史与当前图表无法对齐", 503)

    with perf.Span(timing, "serialize_ms"):
        last_date = _bar_date(df.index[-1], period) if len(df) else None
        window = df
        if before:
            window = df[[_bar_date(idx, period) < before for idx in df.index]]
        has_more = packed and len(window) > limit
        warmup_closes = window["close"].iloc[:-limit].tail(warmup) if warmup else ()
        if packed:
            window = window.tail(limit)
        klines = serialize_bars(window, period, packed=packed)

    # 股本不挡主图: 只读内存缓存。缺的时候由同时发出的 /api/stock-info 补全并带回 float_shares。
    inst_meta = peek_instrument_meta(symbol) or {}
    now = market_hours.now()
    resp = {
        "symbol": symbol,
        "name": name,
        "period": period,
        **_minute_timestamp_phases(symbol, period, df.index),
        "count": len(klines),
        "_revision": revision,
        "is_etf": is_etf,
        "is_index": _instrument_is_index(symbol) if not paused else None,
        "float_shares": inst_meta.get("float_shares"),
        "total_shares": inst_meta.get("total_shares"),
        "instrument_type": inst_meta.get("type"),
        "obv_params": indicators.get("obv", {}).get("params"),
        "macd_params": indicators.get("macd", {}).get("params"),
        "boll_params": indicators.get("boll", {}).get("params"),
        "meta": {
            "cached": False,
            **_session_meta(now),
            "last_trade_date": last_date,
            # 缓存命中只刷新时钟。不能把上一分钟取到的未收盘柱误认为已经校准。
            "bars_asof": str(bars_asof),
            "period_close": None if paused else _period_close(_symbol_market(symbol), period, last_date),
            "source": source,
            "adjust": adjust,
            "adjust_fallback": adjust_fallback,
            **quote_fields,
            # 慢派生字段清单: 客户端据此拉 /api/kline/deferred 补齐 (现仅 ETF 溢价)
            "deferred": deferred,
        },
    }
    if packed:
        from indicators import get_macd_params
        resp.update(fields=["date", *(name for name, _ in _BAR_FIELDS)], rows=klines,
                    has_more=has_more, macd_params=get_macd_params(period),
                    obv_params={"ma_period": 30}, boll_params={"n": 20, "k": 2})
        if cursor or minute_cursor is not None:
            resp.update(anchor_time=before, anchor_close=local_close)
        if history_cursor:
            resp["history_cursor"] = True
            first = date.fromisoformat(klines[0][0]) if klines else cursor
            resp["history_remote"] = bool(first and first <= df.index[0].date())
            listing = _listing_day(symbol) if period == "1d" else None
            resp["has_more"] = not (listing and first == listing)
            if not resp["has_more"]:
                resp["history_end"] = first.isoformat()
            if cursor and klines:
                resp["history_warmup"] = _history_warmup(df.loc[df.index.date < cursor], limit, warmup)
        if minute_history:
            resp.update(minute_history=True, history_cursor=True, history_remote=True, has_more=True)
            if not df.empty:
                resp["minute_recent_start"] = _bar_date(df.index[0], period)
            if minute_cursor is not None:
                resp["history_extended"] = True
                if klines:
                    resp["history_warmup"] = _history_warmup(df.loc[df.index < minute_cursor], limit, warmup)
        if warmup:
            resp["warmup_closes"] = [_short_chart_price(_safe_float(value)) for value in warmup_closes]
        if with_gap_seed and has_more:
            # The browser runs the same gap scanner over earlier high/low data.
            # Include only the fields it consumes, without indicators or OHLCV duplicates.
            older = df.iloc[:-limit]
            resp["gap_seed"] = [
                [_bar_date(idx, period), _short_chart_price(_safe_float(high)),
                 _short_chart_price(_safe_float(low)), (_safe_int(volume) or 0) > 0]
                for idx, high, low, volume in older[["high", "low", "volume"]].itertuples(name=None)
            ]
    else:
        resp["klines"] = klines

    # 缓存里不存 quote: TTLCache 存引用, 事后挂 quote 会污染缓存条目,
    # 让后续命中拿到最长 TTL 前的旧快照。改为存副本 (不含 quote), 每次返回前现挂。
    with perf.Span(timing, "attach_quote_ms"):
        _attach_quote(resp, symbol)
    if not (paused or skip_1d_cache or adjust_fallback or (live_aggregate and source == "daily_chart")):
        # 分钟视图的重试以请求开始计时，回源耗时不能延长旧柱的缓存周期。
        fetched_at = revision / 1_000_000 if cache is kline_cache_minute else None
        cache.set(cache_key, {k: v for k, v in resp.items() if k != "quote"}, fetched_at=fetched_at)

    with perf.Span(timing, "json_ms"):
        return _json(resp, compact=packed)


@api_bp.route("/api/kline/tail", methods=["GET"])
def kline_tail():
    """日/周/月K 末 N 根 (含全部指标), 供图表增量刷新。

    与 /api/kline 同口径 (同一 fetch_kline_ex + compute_all_indicators), count
    必须与图表一致 —— 否则 OBV 等全序列指标会漂移。非交易日/盘前时服务端本就不
    拼当日 bar, 故返回的末根仍是最近交易日, 前端按 date 合并不会凭空多一根。
    """
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    period = request.args.get("period") or "1d"
    if period in MINUTE_PERIODS or period not in ("1d", "1w", "1M"):
        return _error("tail 仅支持 1d/1w/1M", 400)
    adjust = kline_source.normalize_adjust(request.args.get("adjust"))
    default_count = DAILY_COUNT if period == "1d" else MINUTE_COUNTS.get(period, 300)
    try:
        count = min(int(request.args.get("count") or str(default_count)), 1500)
    except ValueError:
        count = default_count
    try:
        n = max(1, min(int(request.args.get("n") or "1"), 10))
    except ValueError:
        n = 1

    try:
        payload = build_kline_tail(symbol, period, count, adjust, n)
        if request.args.get("precision") == "chart":
            return _json(compact_chart_tail(payload), compact=True)
        return _json(payload)
    except LookupError:
        # LookupError 的文本可能包含上游响应或内部路径，不应直接返回给客户端。
        return _error("无法获取K线数据", 404)
    except market_hours.CalendarUnavailable:
        raise
    except Exception:
        return _error("指标更新失败", 500)


def build_kline_tail(symbol, period, count, adjust, n=2, quote_fresh=True):
    # n 不进 key: 缓存末 _TAIL_CACHE_BARS 根, 不同 n / 多客户端共用一次计算。
    # legacy 模式的 HTTP tail 可强刷，SSE 继续复用短缓存。全池按快照版本共享指标。
    phase = ("overseas" if _symbol_market(symbol) != "cn" and not market_hours.calendar_available()
             else market_hours.session_phase())
    cache_key = f"{symbol}:{period}:{count}:{kline_source.adjust_tag(adjust)}:{phase}"
    if quote_snapshots.current() and period == "1d" and adjust != kline_source.ADJUST_HFQ:
        quotes, missing = display_quote_cache([symbol], live_info=False)
        if not missing and symbol in quotes:
            quote = quotes[symbol]
            cache_key = (cache_key, quote["_revision"])
            with _tail_locks[hash(cache_key) % len(_tail_locks)]:
                return _build_kline_tail(symbol, period, count, adjust, n, False, cache_key, _tail_version_cache)
    return _build_kline_tail(symbol, period, count, adjust, n, quote_fresh, cache_key, _tail_cache)


def compact_chart_tail(payload):
    bars = payload["bars"]
    if not bars:
        return payload
    fields = list(bars[0])
    rows = [[bar.get(field) for field in fields] for bar in bars]
    _compact_chart_rows(fields, rows)
    return {**payload, "bars": [dict(zip(fields, row)) for row in rows]}


def _build_kline_tail(symbol, period, count, adjust, n, quote_fresh, cache_key, cache):
    cached = cache.get(cache_key)
    if cached is not None:
        bars = list(cached["bars"][-n:])
        resp = dict(cached)
        resp["bars"] = bars
        resp["count"] = len(bars)
        return resp

    revision = time.time_ns() // 1000
    bars_asof = market_hours.now()
    try:
        df, name, source = fetch_kline_ex(symbol, period, count, adjust=adjust,
                                           quote_fresh=quote_fresh)
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning("获取K线失败(tail) %s %s: %s", symbol, period, _sanitize_error(e))
        raise RuntimeError("获取K线失败") from e
    if df is None:
        raise LookupError(f"无法获取 {symbol} 的K线数据")
    bars_asof = df.attrs.get("bars_asof", bars_asof)
    quote_fields = _today_quote_fields(df)
    # 日K或其周/月聚合缺今日快照时，下一次 tail 可以立即补齐。
    omit_cache = bool(df.attrs.get("today_bar_missing"))
    try:
        df, _ind = compute_all_indicators(df, period, serialize=False)
    except Exception as e:
        log.warning("指标计算失败(tail) %s %s: %s", symbol, period, _sanitize_error(e))
        raise RuntimeError("指标计算失败") from e

    bars = serialize_bars(df.tail(_TAIL_CACHE_BARS), period)
    now = market_hours.now()
    stored = {
        "symbol": symbol,
        "_revision": revision,
        "name": name or symbol,
        "period": period,
        "count": len(bars),
        "bars": bars,
        "meta": {
            **_session_meta(now),
            "last_trade_date": bars[-1]["date"] if bars else None,
            "bars_asof": str(bars_asof),
            "period_close": _period_close(_symbol_market(symbol), period, bars[-1]["date"] if bars else None),
            "source": source,
            "adjust": adjust,
            **quote_fields,
        },
    }
    if not omit_cache:
        if not isinstance(cache_key, tuple) or quote_fields["today_quote_revision"] == cache_key[1]:
            cache.set(cache_key, stored)
    out_bars = list(bars[-n:])
    resp = dict(stored)
    resp["bars"] = out_bars
    resp["count"] = len(out_bars)
    return resp


@api_bp.route("/api/kline/deferred", methods=["GET"])
def kline_deferred():
    """慢派生字段的补齐接口 (现仅 ETF 溢价 premium)。

    溢价走 akshare 净值 (无缓存无超时), 若内联在 /api/kline 会拖慢每次 ETF 切换,
    故 /api/kline 只预热并在 meta.deferred 里声明; 客户端随后拉这里补齐。

    未就绪返回 200 + ready=false (不是错误): 前端退避重试, 不弹错误提示。
    """
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    period = request.args.get("period") or "1d"
    if period in MINUTE_PERIODS or period not in ("1d", "1w", "1M"):
        return _error("deferred 仅支持 1d/1w/1M", 400)
    fields = [f.strip() for f in (request.args.get("fields") or "premium").split(",")]
    if "premium" not in fields:
        return _error("不支持的 fields", 400)
    try:
        count = max(1, min(int(request.args.get("count") or str(DAILY_COUNT)), 1500))
    except ValueError:
        count = DAILY_COUNT
    start = request.args.get("from")
    end = request.args.get("to")
    if end is not None:
        try:
            window = (date.fromisoformat(start or ""), date.fromisoformat(end))
            if (period != "1d" or start != window[0].isoformat() or end != window[1].isoformat()
                    or not window[0] <= window[1] <= market_hours.now().date()):
                raise ValueError("invalid premium window")
        except ValueError:
            return _error("无效的历史溢价区间")
        result = premium.get(symbol, period, count, window=window)
    else:
        result = premium.get(symbol, period, count)
    if start and result and result.get("ready") and "dates" in result:
        result = {**result}
        if request.args.get("version") == str(result.get("generated_at")):
            result.pop("dates")
            result.pop("values")
        else:
            pairs = [(date, value) for date, value in zip(result["dates"], result["values"]) if date >= start]
            result["dates"] = [date for date, _ in pairs]
            result["values"] = [value for _, value in pairs]
    return _json({"symbol": symbol, "period": period, "premium": result}, compact=bool(start))


@api_bp.route("/api/chips", methods=["GET"])
def chips():
    """筹码分布 (股票/ETF); 指数或无数据返回 chips=null。

    period 1d/1w/1M 只决定日线回看窗口 (210/600/600 根), 算法与粒度不变。
    指数无份额与换手率, 筹码无意义, 故仍拦截。
    """
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    period = request.args.get("period") or "1d"
    if period not in ("1d", "1w", "1M"):
        period = "1d"
    if _is_index_symbol(symbol):
        return _json({"symbol": symbol, "chips": None})
    try:
        data = get_chips(symbol, period)
    except Exception as e:
        log.warning("获取筹码分布异常 %s: %s", symbol, _sanitize_error(e))
        return _error("获取筹码分布失败", 500)
    return _json({"symbol": symbol, "chips": data})


@api_bp.route("/api/intraday", methods=["GET"])
def intraday():
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    period = request.args.get("period") or "5m"
    try:
        count = max(1, min(int(request.args.get("count") or "120"), 250))
    except ValueError:
        count = 120
    try:
        # 分时走 "intraday" 类别。A 股开盘前优先用分钟 K 批量取上一交易日分时，
        # 其余时段优先用日内走势。df 已标准化前复权。
        # 注意不能挂到 "minute" 类别 —— 那是跨天分钟K历史视图 (1m 要 1200 根),
        # 换成只回当日的接口会把 1m/5m/15m/30m/60m 视图打坏。
        market = _symbol_market(symbol)
        if market == "cn" and not market_hours.calendar_available():
            raise market_hours.CalendarUnavailable("交易日历不可用，已暂停刷新分时")
        session_minutes = {"cn": 240, "hk": 330, "us": 390}[market]
        fetch_count = count
        if period in MINUTE_PERIODS:
            minutes = int(period[:-1])
            # 均价和指标从该交易日第一根开始计算，再按 count 截取响应。
            session_bars = (session_minutes + minutes - 1) // minutes
            if market == "cn" and period == "1m":
                session_bars += 1  # AlphaFeed 还可能带 09:30 集合竞价成交柱。
            if request.args.get("count") == "session":
                count = session_bars
            fetch_count = max(count, session_bars)
        df, source = kline_source.fetch_kline_df(
            "intraday", symbol, period, fetch_count, adjust="forward"
        )
        if df is None or len(df) == 0:
            return _error(f"无法获取 {symbol} 的分钟线", 404)
        df = local_minute_frame(df, symbol)
        last_day = df.index.normalize().max()
        mask = df.index.normalize() == last_day
        phases = _minute_timestamp_phases(symbol, period, df.index)
        df = df[mask]
        if len(df) == 0:
            return _error("无分时数据", 404)
        timestamp_phase = phases.get("timestamp_phases", {}).get(last_day.date().isoformat(),
                                                                phases.get("timestamp_phase"))
        df, indicators = compute_all_indicators(df, period="1d", with_atr_val=True)
        # 指数的量额汇总自成分股，两者相除得不到指数点位。
        is_index = _instrument_is_index(symbol, market)
        if is_index:
            points = df["close"]
            avgs = points.where(np.isfinite(points) & (points > 0)).expanding().mean().tolist()
        elif is_index is False:
            avgs = intraday_avg_price(df["close"], df["volume"], df.get("amount"))
        else:
            avgs = [None] * len(df)
        bars = []
        start = max(0, len(df) - count)
        for i, (idx, row) in enumerate(df.iloc[start:].iterrows(), start=start):
            ts = idx.strftime("%H:%M") if hasattr(idx, "strftime") else str(idx)[-8:-3]
            bars.append({
                "time": ts,
                "open": _safe_float(row.get("open")),
                "high": _safe_float(row.get("high")),
                "low": _safe_float(row.get("low")),
                "close": _safe_float(row.get("close")),
                "volume": _safe_int(row.get("volume")),
                "amount": _safe_float(row.get("amount")),
                "avg_price": _safe_float(avgs[i]),
                "macd_dif": indicators["macd"]["dif"][i],
                "macd_dea": indicators["macd"]["dea"][i],
                "macd_hist": indicators["macd"]["hist"][i],
                "kdj_k": indicators["kdj"]["k"][i] if "kdj" in indicators else None,
                "kdj_d": indicators["kdj"]["d"][i] if "kdj" in indicators else None,
                "kdj_j": indicators["kdj"]["j"][i] if "kdj" in indicators else None,
                "rsi6": indicators["rsi"]["rsi6"][i] if "rsi" in indicators else None,
                "rsi12": indicators["rsi"]["rsi12"][i] if "rsi" in indicators else None,
                "rsi24": indicators["rsi"]["rsi24"][i] if "rsi" in indicators else None,
                "atr14": indicators["atr"]["values"][i] if "atr" in indicators else None,
                "atr20": indicators["atr"]["values20"][i] if "atr" in indicators else None,
                # 成交量面板的提示框与日K 同口径 (成交量 + VOL MA + 成交额), 指标已在
                # compute_all_indicators 里算好, 这里只是补进 bar。
                "vol_ma5": _safe_float(row.get("vol_ma5")),
                "vol_ma10": _safe_float(row.get("vol_ma10")),
                "vol_ma20": _safe_float(row.get("vol_ma20")),
            })
        is_etf = _is_etf(symbol)
        if request.args.get("format") == "rows":
            return _intraday_response(symbol, period, count, last_day.strftime("%Y-%m-%d"), bars,
                                      is_index=is_index, is_etf=is_etf, timestamp_phase=timestamp_phase)
        return _json({
            "symbol": symbol,
            "is_index": is_index,
            "is_etf": is_etf,
            "timestamp_phase": timestamp_phase,
            "period": period,
            # 当日日期: bar 只有 HH:MM, 而图表左上角标题要「分时 · 2026-09-18」这种口径;
            # 不能让客户端用本地时钟推"今天" —— 周末/节假日打开时会说错日子。
            "date": last_day.strftime("%Y-%m-%d"),
            "bars": bars,
        })
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning("获取分钟线失败 %s %s: %s", symbol, period, _sanitize_error(e))
        return _error("获取分钟线失败，请稍后重试", 500)
