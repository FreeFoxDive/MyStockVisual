"""缠论画线同步和只用日内额度的真实 1 分钟预判数据。"""
from __future__ import annotations

from concurrent.futures import Future
from datetime import datetime, timedelta
from functools import lru_cache
import logging
import math
import re
import threading

from flask import request

import af_intraday
import af_limits
import kline_source
import market
import trades
from api import api_bp, kline
from api.common import _error, _json, _read_json_body, _require_user
from live_budget import PacedBudget
from logger import sanitize_error

log = logging.getLogger("api")


def _symbol(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", raw):
        return None
    return market.normalize_symbol(raw)


def _valid_snapshot(snapshot, minutes):
    """冻结行情不能丢行或换序，否则恢复时会越过缺口连笔。"""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("rows"), list):
        return False
    rows = snapshot["rows"]
    partial = snapshot.get("partialCount", 0)
    if (not rows or type(partial) is not int or not 0 <= partial <= len(rows)
            or type(snapshot.get("forming", False)) is not bool):
        return False
    prev = ""
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            return False
        stamp, high, low, hist, dif = row
        if not isinstance(stamp, str) or len(stamp) != (16 if minutes else 10) or stamp <= prev:
            return False
        date = datetime.fromisoformat(stamp)
        if stamp != (date.isoformat(" ", timespec="minutes") if minutes else date.date().isoformat()):
            return False
        if high is None or low is None or any(
                x is not None and (type(x) not in (int, float) or not math.isfinite(x))
                for x in (high, low, hist, dif)):
            return False
        if high < low:
            return False
        prev = stamp
    if "macdPending" in snapshot and (snapshot["macdPending"] is not True
            or not partial or rows[-1][3:] != [None, None]):
        return False
    # 独立保存预判实际截止时间。分钟柱可用起始或结束时刻标记，进度必须落在同一日的周期内。
    if "through" in snapshot:
        marks = snapshot["through"]
        if (not minutes or not snapshot.get("forming") or not isinstance(marks, list)
                or not 0 < len(marks) <= partial):
            return False
        last, prev = len(rows) - partial - 1, ""
        for mark in marks:
            if (not isinstance(mark, list) or len(mark) != 2 or type(mark[0]) is not int
                    or not last < mark[0] < len(rows) or not isinstance(mark[1], str)
                    or len(mark[1]) != 16 or mark[1] <= prev):
                return False
            last, prev = mark
            label = datetime.fromisoformat(rows[last][0])
            observed = datetime.fromisoformat(prev)
            if (observed.isoformat(" ", timespec="minutes") != prev or label.date() != observed.date()
                    or abs(observed - label) > timedelta(minutes=minutes)):
                return False
    # [快照内行号, 是否跳过该行]。只缺相邻两行之间的柱时，应保留两边实际价格。
    gaps = snapshot.get("gaps", [])
    if not isinstance(gaps, list) or len(gaps) > len(rows):
        return False
    last = -1
    for gap in gaps:
        if (not isinstance(gap, list) or len(gap) != 2 or type(gap[0]) is not int
                or type(gap[1]) is not bool or not last < gap[0] < len(rows)
                or (gap[0] == 0 and not gap[1])):
            return False
        last = gap[0]
    return True


def _valid_color(value):
    return isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None


def _valid_style(values):
    if not isinstance(values, dict):
        return False
    layers = {"merged", "fractals", "pens", "segments", "centers", "overlaps",
              "signals", "turns", "numbers", "dim"}
    for key, value in values.items():
        if key == "color":
            if not _valid_color(value):
                return False
        elif key == "width":
            if type(value) is not int or value not in (1, 2):
                return False
        elif key in layers or re.fullmatch(r"level-[1-9][0-9]?", key):
            if type(value) is not bool:
                return False
        else:
            return False
    return True


def _valid_boxes(boxes, period):
    """逐框设置只属于本线，可同时保留新老笔各自的覆盖项。"""
    if not isinstance(boxes, dict):
        return False
    minutes = period in market.MINUTE_PERIODS
    size = 16 if minutes else 7 if period == "1M" else 10
    for key, style in boxes.items():
        parts = key.split("|", 4)
        if (len(parts) != 5 or parts[0] not in ("new", "old")
                or not re.fullmatch(r"0|[1-9][0-9]?", parts[1])
                or not parts[2] < parts[3] < parts[4]):
            return False
        for stamp in parts[2:]:
            if len(stamp) != size:
                return False
            try:
                value = datetime.fromisoformat(stamp + "-01" if period == "1M" else stamp)
            except ValueError:
                return False
            expected = value.isoformat(" ", timespec="minutes") if minutes else value.date().isoformat()
            if stamp != (expected[:7] if period == "1M" else expected) or (period == "1w" and value.weekday()):
                return False
        if (not isinstance(style, dict) or not style or style.keys() - {"color", "hidden"}
                or ("hidden" in style and style["hidden"] is not True)
                or ("color" in style and not _valid_color(style["color"]))):
            return False
    return True


def _valid_lines(lines, period):
    if not isinstance(lines, list) or len(lines) > 500:
        return False
    seen = set()
    minutes = int(period[:-1]) if period in market.MINUTE_PERIODS else 0
    fmt = "%Y-%m-%d %H:%M" if minutes else "%Y-%m-%d"
    for line in lines:
        if not isinstance(line, dict):
            return False
        key, start = line.get("id"), line.get("start")
        if (not isinstance(key, str) or not key.strip() or len(key) > 128 or key in seen
                or line.get("rule") not in ("new", "old")
                or line.get("adjust") not in ("forward", "hfq", "none")
                or (minutes and line["adjust"] != "forward") or not isinstance(start, str)):
            return False
        if datetime.strptime(start, fmt).strftime(fmt) != start:
            return False
        if "overrides" in line and not _valid_style(line["overrides"]):
            return False
        if "boxes" in line and not _valid_boxes(line["boxes"], period):
            return False
        if "snapshot" in line and not _valid_snapshot(line["snapshot"], minutes):
            return False
        seen.add(key)
    return True


@api_bp.route("/api/chan-lines", methods=["GET", "PUT"])
def chan_lines():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    writing = request.method == "PUT"
    try:
        args = _read_json_body() if writing else request.args
    except (RecursionError, ValueError):
        return _error("缠论折线数据格式无效或嵌套过深")
    if args is None:
        return _error("无效的缠论折线请求")
    symbol = _symbol(args.get("symbol", request.args.get("symbol")))
    period = args.get("period", request.args.get("period"))
    if not symbol or not isinstance(period, str) or (
            period not in kline.HISTORY_PERIODS and period not in market.MINUTE_PERIODS):
        return _error("无效的标的或周期")
    scope = (user["id"], symbol, period)
    if not writing:
        lines, revision = trades.chan_line_snapshot(*scope)
        response = _json(dict(user_id=user["id"], symbol=symbol, period=period,
                              lines=lines, revision=revision, style=trades.chan_preferences(user["id"])), compact=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if type(args.get("user_id")) is not int or args["user_id"] != user["id"]:
        return _json({"error": "登录账号已更换，请重新加载缠论折线", "code": "user"}, 409)
    revision, lines = args.get("revision"), args.get("lines")
    if type(revision) is not int or revision < 0:
        return _error("无效的缠论折线版本")
    try:
        if not _valid_lines(lines, period):
            return _error("请检查缠论起点、笔规则、复权方式和框设置，每个周期最多保存 500 条")
        _, version = trades.chan_line_snapshot(*scope, lines=lines, revision=revision)
    except trades.DrawingConflict:
        return _json({"error": "其他页面已更新缠论折线，请重新加载", "code": "revision"}, 409)
    except (ValueError, OverflowError, RecursionError):
        return _error("缠论折线格式无效或超过 950000 字节，请检查后重试")
    return _json({"ok": True, "count": len(lines), "revision": version})


@api_bp.route("/api/chan-lines/preferences", methods=["GET", "PUT"])
def chan_preferences():
    """以登录账号为唯一作用域，专门校验单线可覆盖的外观字段。"""
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    uid = user["id"]
    if request.method == "GET":
        response = _json(dict(user_id=uid, symbol=None, period=None, **trades.chan_preferences(uid)), compact=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    try:
        body = _read_json_body()
    except (RecursionError, ValueError):
        return _error("缠论配置格式无效")
    if not isinstance(body, dict):
        return _error("无效的缠论配置请求")
    if type(body.get("user_id")) is not int or body["user_id"] != uid:
        return _json({"error": "登录账号已更换，请重新加载缠论配置", "code": "user"}, 409)
    revision, values = body.get("revision"), body.get("preferences")
    if type(revision) is not int or revision < 0 or not _valid_style(values):
        return _error("无效的缠论配置或版本")
    try:
        saved = trades.chan_preferences(uid, preferences=values, revision=revision)
    except trades.DrawingConflict:
        return _json({"error": "其他页面已更新缠论配置，请重新读取", "code": "revision"}, 409)
    return _json({"ok": True, "revision": saved["revision"]})


@api_bp.post("/api/chan-lines/drill")
def chan_drill():
    """缠论在前端分析，矩形的高低价和时间均取实际返回的子周期窗口。"""
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    body = _read_json_body()
    if not isinstance(body, dict):
        return _error("无效的缠论下钻请求")
    owner = body.get("user_id")
    if type(owner) is not int or owner != user["id"]:
        return _error("登录账号已更换，请刷新页面", 409)
    symbol = _symbol(body.get("symbol"))
    source, line_id, kind = (body.get(k) for k in ("source_period", "line_id", "kind"))
    revision, number = body.get("revision"), body.get("number")
    if (not symbol or not isinstance(source, str) or source not in trades.CHAN_DRILL_PERIODS
            or not isinstance(line_id, str) or not line_id.strip() or len(line_id) > 128
            or kind not in ("pen", "segment") or type(number) is not int or number < 1
            or type(revision) is not int or revision < 0):
        return _error("无效的缠论来源")
    start, end, first, last = (body.get(k) for k in ("start", "end", "first", "last"))
    high, low, direction = (body.get(k) for k in ("high", "low", "direction"))
    try:
        for period, a, b in ((source, start, end), (trades.CHAN_DRILL_PERIODS[source], first, last)):
            fmt = "%Y-%m-%d %H:%M" if period in market.MINUTE_PERIODS else "%Y-%m-%d"
            if not all(isinstance(t, str) and datetime.strptime(t, fmt).strftime(fmt) == t for t in (a, b)) or a > b:
                return _error("无效的下钻时段")
        if (start == end or not all(type(p) in (float, int) and math.isfinite(p) for p in (high, low))
                or high < low or type(direction) is not int or direction not in (-1, 1)):
            return _error("无效的下钻区间、价格或方向")
        rect, created = trades.save_chan_drill(owner, symbol, source, revision, line_id, kind, number,
                                               start, end, first, last, high, low, direction)
    except trades.DrawingConflict:
        return _error("缠论来源已变化，请重新加载后再下钻", 409)
    except (ValueError, OverflowError):
        return _error("矩形数据无效或超过画线上限")
    return _json({"rectangle": rect, "created": created})


# 分时、行情、监控原有额度保持不变。预判先通过额外的低优先级门，再尝试
# 既有市场、日内令牌；任何一个不足均不排队，也不改走分钟批量或历史。
_preview_budget = PacedBudget(af_limits.bucket_rate("intraday_symbol") // 4)
_preview_cache = market.TTLCache(ttl_seconds=65, max_entries=96)
_pending = {}
_lock = threading.Lock()


def _read_minutes(symbol, exchange, now, spans):
    if not market.AF_API_KEY or not af_intraday.available(symbol):
        return {"status": "denied"}
    if not _preview_budget.try_acquire():
        return {"status": "busy"}
    try:
        market._take_af_market_kline_token(exchange)
        if not market._intraday_budget.try_acquire():
            return {"status": "busy"}
        count = sum(end - start for start, end in spans) + int(exchange == "cn")
        source = market.get_af().klines.intraday(symbol, period="1m", count=count, to_dataframe=True)
    except Exception as exc:
        if af_intraday.is_permission_error(exc):
            af_intraday.note_denied(exc, symbol)
            return {"status": "denied"}
        if isinstance(exc, kline_source.SourceBusy) or getattr(exc, "status_code", None) == 429:
            return {"status": "busy"}
        return {"status": "unavailable"}
    frame = market._normalize(source, prefer_time=True, min_bars=1)
    if frame is None:
        return {"status": "missing"}
    frame = market.local_minute_frame(frame, symbol)
    day = now.date()
    # A 股早盘仅凭 09:30 无法区分起始标签和集合竞价。先利用同源前日的时段边界，
    # 再裁出当天行情；若当天已有明确相位，仍优先采用当天的判断。
    phases = kline._minute_timestamp_phases(symbol, "1m", frame.index)
    frame = frame.loc[frame.index.date == day]
    if frame.empty:
        return {"status": "missing"}
    phase = phases.get("timestamp_phases", {}).get(day.isoformat(), phases["timestamp_phase"])
    # 只合成已经过完的分钟。起始标签 10:11 与结束标签 10:12 均表示该分钟。
    edge = now.replace(tzinfo=None, second=0, microsecond=0)
    frame = frame.loc[frame.index < edge if phase == "start" else frame.index <= edge]
    rows = []
    for row in frame.itertuples():
        if row.Index.second or row.Index.microsecond:
            continue
        prices = {name: market._safe_float(getattr(row, name)) for name in ("open", "high", "low", "close")}
        if any(value is None or value <= 0 for value in prices.values()):
            continue
        rows.append({"time": row.Index.strftime("%Y-%m-%d %H:%M"), **prices,
                     "volume": market._safe_float(row.volume), "amount": market._safe_float(row.amount)})
    return {"status": "ok" if rows else "missing", "bars": rows, "phase": phase}


def _shared_minutes(symbol, exchange, now, spans):
    # 同一标的所有账号、所有目标周期使用同一份分钟数据。只在登记和发布时持锁。
    key = (symbol, now.strftime("%Y-%m-%d %H:%M"))
    with _lock:
        cached = _preview_cache.get(key)
        if cached is not None:
            return cached
        pending = _pending.get(key)
        if not pending:
            _pending[key] = owner = Future()
    if pending:
        try:
            return pending.result(timeout=10)
        except TimeoutError:
            return {"status": "unavailable"}
    try:
        result = _read_minutes(symbol, exchange, now, spans)
    except Exception as exc:
        log.warning("缠论分钟预判 %s 暂不可用: %s", symbol, sanitize_error(exc))
        result = {"status": "unavailable"}
    with _lock:
        _preview_cache.set(key, result)
        _pending.pop(key)
    owner.set_result(result)
    return result


@lru_cache(maxsize=32)
def _previous_close(exchange, day):
    # 防止断流数天后直接把今日分钟接到一段过期历史上。
    for i in range(1, 46):
        spans = kline._minute_sessions_for_day(exchange, day - timedelta(days=i))
        if spans:
            return spans[-1][1].strftime("%Y-%m-%d %H:%M")
    return None


@api_bp.route("/api/chan-preview", methods=["GET"])
def chan_preview():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    if "user_id" in request.args and request.args.get("user_id", type=int) != user["id"]:
        return _error("账号已切换", 409)
    symbol = _symbol(request.args.get("symbol"))
    if not symbol:
        return _error("无效的标的")
    now, _ = kline._segment_clock(symbol, "1m")
    exchange = market._symbol_market(symbol)
    try:
        sessions = kline._minute_sessions_for_day(exchange, now.date())
        previous = _previous_close(exchange, now.date()) if sessions else None
    except (ValueError, KeyError, ImportError, OverflowError):
        return _error("交易日历缺失，暂无分钟预判", 503)
    spans = [[a.hour * 60 + a.minute, b.hour * 60 + b.minute] for a, b in sessions]
    minute = now.hour * 60 + now.minute
    result = {"status": "idle"}
    if any(start <= minute < end for start, end in spans):
        result = _shared_minutes(symbol, exchange, now, spans)
    response = _json({**result, "symbol": symbol, "user_id": user["id"], "adjust": "forward",
                      "sessions": spans, "previousClose": previous, "asOf": now.strftime("%Y-%m-%d %H:%M"),
                      "second": now.second}, compact=True)
    response.headers["Cache-Control"] = "private, no-store"
    return response
