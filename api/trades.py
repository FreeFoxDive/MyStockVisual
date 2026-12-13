"""Flask 路由: 交易记录/费率/交易工具 (/api/trades*|fees|trade-reasons|repo-maturity)。"""
from __future__ import annotations

from concurrent.futures import Future
from datetime import date, datetime, time, timedelta
import logging
import math
import threading

from flask import request

import trades
import weekly_store
import kline_source
import market
from af_limits import MINUTE_HISTORY_DAYS
from api import api_bp
from api.common import _error, _json, _read_json_body, _require_user
from api.kline import _minute_sessions_for_day, _minute_timestamp_phases, _segment_clock, _short_chart_price
from logger import sanitize_error as _sanitize_error

log = logging.getLogger("api")

_minute_days = market.TTLCache(ttl_seconds=3600, max_entries=128)
_minute_day_pending = {}
_minute_day_lock = threading.Lock()


def _trade_minute_sessions(symbol, day):
    sessions = _minute_sessions_for_day(market._symbol_market(symbol), day)
    return [[start.strftime("%H:%M"), end.strftime("%H:%M")] for start, end in sessions]


def _fetch_trade_minutes(symbol, day, now):
    sessions = _trade_minute_sessions(symbol, day)
    payload = {"symbol": symbol, "date": day.isoformat(), "phase": "end", "sessions": sessions, "bars": []}
    if not sessions:
        return payload
    opened = datetime.combine(day, time.fromisoformat(sessions[0][0]), tzinfo=now.tzinfo)
    closed = datetime.combine(day, time.fromisoformat(sessions[-1][1]), tzinfo=now.tzinfo)
    if now < opened:
        return payload
    # 覆盖当日交易时段（含开盘竞价），日内最多取到当前正在形成的柱。
    cursor = min(closed, now.replace(second=0, microsecond=0) + timedelta(minutes=1))
    count = int((closed - opened).total_seconds() // 60) + 1
    frame = market.fetch_af_history(symbol, "1m", count, "none", int(cursor.timestamp() * 1000),
                                    minute_symbol=True)
    if frame is None or frame.empty:
        return payload

    phases = _minute_timestamp_phases(symbol, "1m", frame.index)
    phase = phases["timestamp_phases"].get(day.isoformat(), phases["timestamp_phase"])
    payload["phase"] = phase
    for stamp, bar in frame.iterrows():
        stamp = stamp.tz_convert(now.tzinfo) if stamp.tzinfo else stamp.tz_localize(now.tzinfo)
        if stamp.date() != day or stamp > cursor:
            continue
        clock = stamp.strftime("%H:%M")
        if phase == "start":
            valid_time = stamp <= now and any(start <= clock < end for start, end in sessions)
        else:
            valid_time = ((phase == "end_with_auction" and clock == "09:30")
                          or any(start < clock <= end for start, end in sessions))
        if not valid_time:
            continue
        low, high, volume = bar["low"], bar["high"], bar["volume"]
        if not all(math.isfinite(v) for v in (low, high, volume)) or not (0 < low <= high and volume > 0):
            continue
        payload["bars"].append({"time": clock, "low": _short_chart_price(float(low)),
                                "high": _short_chart_price(float(high))})
    return payload


def _cached_trade_minutes(symbol, day, now):
    bucket = now.replace(second=0, microsecond=0) if day == now.date() else None
    key = (symbol, day, bucket)
    with _minute_day_lock:
        cached = _minute_days.get(key)
        if cached is not None:
            return cached
        flight = _minute_day_pending.get(key)
        if flight is None:
            leader = True
            flight = _minute_day_pending[key] = Future()
        else:
            leader = False
    if not leader:
        return flight.result(timeout=10)
    try:
        payload = _fetch_trade_minutes(symbol, day, now)
        _minute_days.set(key, payload)
        flight.set_result(payload)
        return payload
    except Exception as exc:
        flight.set_exception(exc)
        raise
    finally:
        with _minute_day_lock:
            del _minute_day_pending[key]


@api_bp.get("/api/trades/minute-bars")
def trade_minute_bars():
    if not _require_user():
        return _error("未登录", 401)
    raw = (request.args.get("symbol") or "").strip()
    if not raw:
        return _error("请选择股票")
    symbol = market.normalize_symbol(raw)
    raw_day = request.args.get("date", "")
    try:
        day = date.fromisoformat(raw_day)
        if raw_day != day.isoformat():
            raise ValueError
    except ValueError:
        return _error("交易日期无效 (格式 YYYY-MM-DD)")
    now, retention = _segment_clock(symbol, "1m")
    if day > now.date() or day < retention.date():
        return _error(f"请选择最近 {MINUTE_HISTORY_DAYS} 天内且不晚于今天的交易日期", 422)
    try:
        payload = _cached_trade_minutes(symbol, day, now)
    except Exception as exc:
        if isinstance(exc, kline_source.SourceBusy) or getattr(exc, "status_code", None) == 429:
            return _error("分钟行情额度暂忙，请稍后重试", 429)
        log.warning("成交分钟行情获取失败 %s %s: %s", symbol, day, _sanitize_error(exc))
        return _error("分钟行情暂时无法加载，请稍后重试", 503)
    if not payload["bars"]:
        return _error("当天没有可用的成交分钟行情", 404)
    return _json(payload, compact=True)


@api_bp.route("/api/trade-reasons", methods=["GET"])
def trade_reasons():
    return _json({"entry": trades.ENTRY_REASONS, "exit": trades.EXIT_REASONS})


@api_bp.route("/api/repo-maturity", methods=["GET"])
def repo_maturity():
    """逆回购到期日预览。

    与 create_trade 入库口径完全一致 (自然日 + XSHG 交易日历顺延, 含节假日),
    前端不再自行用"只跳周末"的近似逻辑。
    """
    if not _require_user():
        return _error("未登录", 401)
    entry_date = (request.args.get("entry_date") or "").strip()
    try:
        tenor = int(request.args.get("tenor"))
    except (TypeError, ValueError):
        return _error("tenor 无效")
    return _json({"maturity": trades._repo_maturity(entry_date, tenor)})


@api_bp.route("/api/trades", methods=["GET"])
def trades_list():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    filters = {
        "status": request.args.get("status"),
        "symbol": request.args.get("symbol"),
        "q": request.args.get("q"),
        "from": request.args.get("from"),
        "to": request.args.get("to"),
        "model_id": request.args.get("model_id"),
        "limit": request.args.get("limit"),
        "offset": request.args.get("offset"),
    }
    chart = request.args.get("view") == "chart"
    deduct = not chart and (request.args.get("deduct_fees") or "").lower() in ("1", "true")
    fee_config = trades.get_user_fees(user["id"]) if deduct else None
    if chart:
        records, total = trades.list_trades(user["id"], filters, chart=True)
        result = {"trades": records, "total": total}
        symbol = filters["symbol"]
        if symbol and market._symbol_market(symbol) != "cn":
            # 只传已登记成交时分的交易日。分时与历史 K 线都需要同一交易所的半日市边界。
            days = {leg["date"] for row in records for leg in row.get("legs", ()) if leg.get("time")}
            for row in records:
                for side in ("entry", "exit"):
                    if row.get(side + "_time") and row.get(side + "_date"):
                        days.add(row[side + "_date"])
            sessions = {}
            for day in sorted(days):
                try:
                    sessions[day] = _trade_minute_sessions(symbol, date.fromisoformat(day))
                except (ValueError, KeyError, OverflowError, ImportError):
                    sessions[day] = []
            result["trade_sessions"] = sessions
        return _json(result, compact=True)
    records, total = trades.list_trades(user["id"], filters, fee_config=fee_config)
    weekly_store.attach_trade_status(user["id"], records)
    return _json({"trades": records, "total": total})


@api_bp.route("/api/trades", methods=["POST"])
def trades_create():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    body = _read_json_body()
    if body is None:
        return _error("请求体无效 JSON", 400)
    try:
        trade, error = trades.try_create_trade(user["id"], body)
    except ValueError as e:
        log.warning("创建交易失败: %s", _sanitize_error(e))
        return _error("交易数据无效", 400)
    if error:
        log.warning("创建交易校验拒绝 symbol=%s: %s",
                    _sanitize_error(body.get("symbol", "")), _sanitize_error(error))
        return _error(error, 400)
    return _json({"trade": trade}, 201)


@api_bp.route("/api/trades/<int:tid>", methods=["PUT"])
def trades_update(tid):
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    body = _read_json_body()
    if body is None:
        return _error("请求体无效 JSON", 400)
    existing = trades.get_trade(user["id"], tid)
    if not existing:
        return _error("记录不存在", 404)
    try:
        trade, error = trades.try_update_trade(user["id"], tid, body)
    except ValueError as e:
        log.warning("更新交易失败 id=%s: %s", tid, _sanitize_error(e))
        return _error("交易数据无效", 400)
    if error:
        log.warning("更新交易校验拒绝 id=%s symbol=%s: %s",
                    tid, _sanitize_error(body.get("symbol", existing["symbol"])), _sanitize_error(error))
        return _error(error, 400)
    if trade is None:
        return _error("记录不存在", 404)
    return _json({"trade": trade})


@api_bp.route("/api/trades/<int:tid>", methods=["DELETE"])
def trades_delete(tid):
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    if not trades.delete_trade(user["id"], tid):
        return _error("记录不存在", 404)
    return _json({"ok": True})


@api_bp.route("/api/trades/stats", methods=["GET"])
def trades_stats():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    start = request.args.get("from")
    end = request.args.get("to")
    deduct = (request.args.get("deduct_fees") or "").lower() in ("1", "true")
    fee_config = trades.get_user_fees(user["id"]) if deduct else None
    return _json(trades.compute_stats(
        user["id"], start, end, deduct_fees=deduct, fee_config=fee_config
    ))


@api_bp.route("/api/fees", methods=["GET"])
def fees_get():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    return _json({"fees": trades.get_user_fees(user["id"])})


@api_bp.route("/api/fees", methods=["PUT"])
def fees_put():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    body = _read_json_body()
    if body is None:
        return _error("请求体必须是 JSON 对象", 400)
    try:
        fees = trades.update_user_fees(user["id"], body)
    except ValueError as e:
        log.warning("费率配置无效 uid=%s: %s", user["id"], _sanitize_error(e))
        return _error("费率配置无效", 400)
    return _json({"fees": fees})
