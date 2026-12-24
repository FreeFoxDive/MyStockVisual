"""Flask 路由: 行情快照/搜索/盘口/配额 (/api/ping|search|quote|quotes|depth|pledge|quota)。"""
from __future__ import annotations

import logging
import time

from flask import request

import market
import market_hours
import quote_snapshots
from api import api_bp
from api.common import _error, _json, _monitor_error_label, _require_admin, _require_user
from logger import sanitize_error as _sanitize_error
from market import (
    _fetch_mairui_quota,
    _is_index_symbol,
    _load_pledge,
    _search_stocks,
    _search_catalog_status,
    fetch_depth,
    fetch_quote,
    fetch_quotes,
    fetch_stock_info,
    normalize_symbol,
)

log = logging.getLogger("api")


@api_bp.errorhandler(market_hours.CalendarUnavailable)
def _calendar_unavailable(_exc=None):
    """日历无可靠覆盖与正常休市是两个状态，不能将暂停写入误报成参数错误。"""
    return _json({"error": "交易日历不可用，相关操作已暂停", "code": "CALENDAR_UNAVAILABLE",
                  "calendar_source": "unavailable"}, 503)


@api_bp.route("/api/ping", methods=["GET"])
def ping():
    """市场状态 (公开, 免登录): 时段 + 下一次开盘/开始取数的相对秒数。

    高频路径不靠它 —— 盘中相位变更是 SSE 的 event: market 推过来的。这里只服务
    冷启动、兜底心跳和标签页回到前台这三处。next_live_in_sec 用**相对秒数**而不是
    绝对时刻, 客户端时钟不准也能精确唤醒, 不必靠 60s 轮询去撞开盘时刻。
    """
    return _json({"ok": True, **market_hours.market_status()})


# ── 深度健康检查 (/api/health) ──
_HEALTH_DB_TTL = 10.0
_health_db_cache = {"ts": 0.0, "ok": True}


def _db_ok_cached():
    """轻量 DB 探活 + 短缓存(豁免限流后避免被未授权请求放大成 DB 压力)。"""
    now = time.time()
    if now - _health_db_cache["ts"] < _HEALTH_DB_TTL:
        return _health_db_cache["ok"]
    ok = True
    try:
        import trades
        trades.count_admins()
    except Exception:
        ok = False
    _health_db_cache.update(ts=now, ok=ok)
    return ok


def _monitor_health():
    import monitor
    st = monitor.get_status() or {}
    age = None
    if st.get("last_poll_ts"):
        age = round(time.time() - float(st["last_poll_ts"]), 1)
    return {
        "running": bool(st.get("running")),
        "backend": st.get("backend"),
        "last_poll_age_sec": age,
        "in_backoff": bool(st.get("in_backoff")),
        "last_error": _monitor_error_label(st["last_error"]) if st.get("last_error") else None,
    }


def _monitor_stalled(mon, now):
    if not market_hours.in_session(now):
        return False
    if mon.get("in_backoff"):
        return False
    try:
        import watchdog
        stall_sec = watchdog.STALL_SEC
    except Exception:
        stall_sec = 600.0
    age = mon.get("last_poll_age_sec")
    return age is not None and age > stall_sec


@api_bp.route("/api/health", methods=["GET"])
def health():
    """容器 HEALTHCHECK / 运维探针: 正常 200, 异常 503。

    管理员会话可以读取诊断明细。
    """
    now = market_hours.now()
    db_ok = _db_ok_cached()
    mon = _monitor_health()
    source = market_hours.calendar_source(now)
    paused = source == "unavailable"
    # 暂停期间不产生轮询心跳，不能误判为监控线程卡死并反复重启容器。
    ok = bool(db_ok and mon.get("running") and (paused or not _monitor_stalled(mon, now)))
    payload = {"ok": ok, "time": str(now), "calendar_source": source, "calendar_paused": paused}
    if _require_admin():
        import memguard
        import watchdog
        wd = watchdog.get_state()
        mem = memguard.sample()
        payload["checks"] = {
            "monitor": mon,
            "watchdog": {
                "last_check": wd.get("last_check"),
                "breaker": bool(wd.get("breaker")),
                "running": watchdog.is_running(),
            },
            "db": {"ok": db_ok},
            "memory": {
                "rss_kb": mem.get("rss_kb"),
                "hwm_kb": mem.get("hwm_kb"),
                "usage_bytes": mem.get("usage_bytes"),
                "limit_bytes": mem.get("limit_bytes"),
                "pct": mem.get("pct"),
                "oom_kill": mem.get("oom_kill"),
                "pressure": memguard.under_pressure(),
            },
        }
    return _json(payload, 200 if ok else 503)


@api_bp.route("/api/search", methods=["GET"])
def search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return _json({"results": []})
    results = _search_stocks(q)
    return _json({"results": results, "catalog": _search_catalog_status()})


def _paused_quotes(symbols, *, single=False, cache_only=False):
    """A 股暂停期间只返回明确标注的存量快照，禁止据此刷新当日 K 线。"""
    symbols = list(dict.fromkeys(normalize_symbol(s) for s in symbols))
    quotes, missing = market.display_quote_cache(symbols, live_info=False)
    overseas = []
    for symbol in missing:
        if not cache_only and market._symbol_market(symbol) != "cn":
            overseas.append(symbol)
        elif cached := market._quote_cache_lookup(symbol, True):
            quotes[symbol] = cached
    rows = {}
    for symbol, quote in quotes.items():
        row = {**quote, "is_trading_day": None, "calendar_source": "unavailable",
               "session_phase": "unavailable", "quote_status": "last_quote"}
        row.pop("_live_info", None)  # 陈旧快照中的“交易中”和量比已不可用
        rows[symbol] = row
    if overseas:
        rows.update(fetch_quotes(overseas, only_requested=True))
    if not rows:
        return _calendar_unavailable()
    return _json(rows[symbols[0]] if single else rows)


@api_bp.route("/api/quote", methods=["GET"])
def quote():
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    try:
        trading = market_hours.is_trading_day()
        q = (market.fetch_display_quotes([symbol]).get(symbol)
             if quote_snapshots.current() else fetch_quote(symbol))
        if q is None:
            return _error(f"无法获取 {symbol} 的快照", 404)
        # fetch_quote 返回 quote_cache 共享条目, 复制后再挂标志避免污染缓存;
        # 前端据此拦截非交易日用残留快照补当日 bar。
        resp = dict(q)
        resp["is_trading_day"] = trading
        return _json(resp)
    except market_hours.CalendarUnavailable:
        return _paused_quotes([symbol], single=True)
    except Exception as e:
        log.warning("获取快照失败 %s: %s", symbol, _sanitize_error(e))
        return _error("获取快照失败，请稍后重试", 500)


@api_bp.route("/api/quotes", methods=["GET"])
def quotes():
    raw = request.args.get("symbols") or ""
    symbols = [s.strip() for s in raw.split(",") if s.strip()]
    if not symbols:
        return _error("缺少 symbols 参数")
    fresh = (request.args.get("fresh") or "0").lower() in ("1", "true", "yes")
    try:
        td = market_hours.is_trading_day()
        if request.args.get("cache_only") == "1":
            quotes, missing = market.display_quote_cache(symbols)
            cached = {s: q for s in missing if (q := market._quote_cache_lookup(s, True)) is not None}
            if quote_snapshots.current():
                market.merge_display_quotes(quotes, cached)
            else:
                quotes.update(cached)
        elif quote_snapshots.current():
            quotes = market.fetch_display_quotes(symbols, fresh=fresh)
        else:
            quotes = fetch_quotes(symbols, fresh=fresh)
        # 与 /api/quote、SSE 口径一致: 每条快照带交易日标志 (不改写共享缓存条目)
        return _json({s: {**q, "is_trading_day": td} for s, q in quotes.items()})
    except market_hours.CalendarUnavailable:
        return _paused_quotes(symbols, cache_only=request.args.get("cache_only") == "1")
    except Exception as e:
        log.warning("批量快照失败: %s", _sanitize_error(e))
        return _error("获取快照失败，请稍后重试", 500)


@api_bp.route("/api/depth", methods=["GET"])
def depth():
    """五档盘口 (分时用); 失败/限流返回 depth=null。"""
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    try:
        d = fetch_depth(symbol)
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning("获取五档异常 %s: %s", symbol, _sanitize_error(e))
        return _error("获取五档失败", 500)
    return _json({"symbol": symbol, "depth": d})


@api_bp.route("/api/stock-info", methods=["GET"])
def stock_info():
    """侧栏基本信息 (行业/总手/成交额/换手/量比/涨跌停/N日涨幅/PE/PB/交易状态)。"""
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    # 首屏先取不依赖麦蕊特色资料的核心行情，量比和 N 日涨幅不应等待
    # ROE 榜、行业及涨跌停等慢请求。未传 core 时保持完整资料的 API 语义。
    core_only = (request.args.get("core") or "").lower() in ("1", "true", "yes")
    try:
        if request.args.get("view") == "enrichment":
            return _json(fetch_stock_info(symbol, enrichment_only=True), compact=True)
        if core_only and request.args.get("view") == "chart":
            data = dict(fetch_stock_info(symbol, include_enrichment=False))
            pledge = None if data.get("is_index") else _load_pledge(background_only=True)
            if pledge or data.get("is_index"):
                data["pledge_ratio"] = (pledge or {}).get(symbol.split(".")[0], {}).get("ratio")
            return _json(data, compact=True)
        return _json(fetch_stock_info(symbol, include_enrichment=not core_only))
    except market_hours.CalendarUnavailable:
        raise
    except Exception as e:
        log.warning("获取基本信息失败 %s: %s", symbol, _sanitize_error(e))
        return _error("获取基本信息失败，请稍后重试", 500)


@api_bp.route("/api/pledge", methods=["GET"])
def pledge():
    symbol_raw = request.args.get("symbol")
    if not symbol_raw:
        return _error("缺少 symbol 参数")
    symbol = normalize_symbol(symbol_raw)
    if _is_index_symbol(symbol):
        return _json({"symbol": symbol, "pledge": None})
    code = symbol.split(".")[0]
    if request.args.get("view") == "chart":
        cached = _load_pledge(background_only=True)
        return _json({"symbol": symbol, "pledge": (cached or {}).get(code), "ready": bool(cached)})
    return _json({"symbol": symbol, "pledge": _load_pledge().get(code)})


@api_bp.route("/api/quota", methods=["GET"])
def quota():
    if not _require_user():
        return _error("未登录", 401)
    return _json(_fetch_mairui_quota())
