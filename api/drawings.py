"""Flask 路由: 图表画线同步 (/api/drawings, 按 用户+代码+周期 整体存取)。"""
from __future__ import annotations

import hashlib
import logging
import math
from datetime import datetime

from flask import request

import trades
from api import api_bp
from api.common import _error, _json, _read_json_body, _require_user
from logger import sanitize_error as _sanitize_error

log = logging.getLogger("api")
_REVISION_CONFLICT = "画线已在其他页面更新，请重新加载"


@api_bp.route("/api/drawings", methods=["GET"])
def drawings_get():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    symbol = (request.args.get("symbol") or "").strip()
    period = (request.args.get("period") or "").strip()
    if not symbol or not period:
        return _error("缺少 symbol/period 参数")
    drawings, revision, source_rectangles = trades.get_chart_drawing_view(user["id"], symbol, period)
    response = _json({"user_id": user["id"], "symbol": symbol, "period": period,
                      "drawings": drawings, "revision": revision, "source_rectangles": source_rectangles})
    response.headers["Cache-Control"] = "private, no-cache"
    response.vary.add("Cookie")
    response.set_etag(hashlib.sha256(str(user["id"]).encode() + b":" + response.data).hexdigest())
    return response.make_conditional(request)


@api_bp.route("/api/drawings", methods=["PUT"])
def drawings_put():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    body = _read_json_body()
    if body is None:
        return _error("请求体无效 JSON", 400)
    if "user_id" in body and (type(body["user_id"]) is not int or body["user_id"] != user["id"]):
        return _error("登录账号已更换，请刷新页面", 409)
    symbol = (body.get("symbol") or "").strip()
    period = (body.get("period") or "").strip()
    if not symbol or not period:
        return _error("缺少 symbol/period 参数")
    revision = body.get("revision")
    if "revision" in body and (type(revision) is not int or revision < 0):
        return _error("无效的画线版本")
    drawings = body.get("drawings")
    try:
        revision = trades.update_chart_drawings(user["id"], symbol, period, drawings, revision)
    except trades.DrawingConflict:
        return _json({"error": _REVISION_CONFLICT, "code": "revision"}, 409)
    except ValueError as e:
        log.warning("保存画线失败 %s %s: %s", symbol, period, _sanitize_error(e))
        return _error("画线数据无效", 400)
    return _json({"ok": True, "count": len(drawings), "revision": revision})


@api_bp.route("/api/drawings", methods=["DELETE"])
def drawings_delete():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    symbol = (request.args.get("symbol") or "").strip()
    period = (request.args.get("period") or "").strip()
    if not symbol or not period:
        return _error("缺少 symbol/period 参数")
    revision = request.args.get("revision", type=int)
    if "revision" in request.args and (revision is None or revision < 0):
        return _error("无效的画线版本")
    try:
        revision = trades.update_chart_drawings(user["id"], symbol, period, [], revision)
    except trades.DrawingConflict:
        return _json({"error": _REVISION_CONFLICT, "code": "revision"}, 409)
    return _json({"ok": True, "revision": revision})


@api_bp.route("/api/drawings/source", methods=["GET"])
def drawings_source():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    if request.args.get("user_id", type=int) != user["id"]:
        return _error("登录账号已更换，请刷新页面", 409)
    symbol, period, rectangle_id = (request.args.get(name, "").strip()
                                    for name in ("symbol", "period", "rectangle_id"))
    if not symbol or period not in trades.DRAWING_PARENT_PERIODS or not rectangle_id:
        return _error("无效的子周期矩形")
    source = trades.get_drawing_source(user["id"], symbol, period, rectangle_id)
    if source is None:
        return _error("找不到生成该矩形的父线段", 404)
    response = _json(source)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@api_bp.route("/api/drawings/drill", methods=["GET", "POST"])
def drawings_drill():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    body = request.args if request.method == "GET" else _read_json_body()
    if body is None:
        return _error("请求体无效 JSON")
    owner = request.args.get("user_id", type=int) if request.method == "GET" else body.get("user_id")
    if type(owner) is not int or owner != user["id"]:
        return _error("登录账号已更换，请刷新页面", 409)
    revision = request.args.get("revision", type=int) if request.method == "GET" else body.get("revision")
    symbol, source = body.get("symbol"), body.get("source_period")
    key = tuple(body.get(name) for name in ("drawing_id", "start_id", "end_id"))
    if (not all(isinstance(value, str) and value for value in (symbol, source, *key))
            or source not in trades.DRAWING_DRILL_PERIODS or type(revision) is not int or revision < 0):
        return _error("无效的父线段")
    try:
        if request.method == "GET":
            rectangle = trades.get_drawing_drill(owner, symbol, source, key, revision)
            return _json({"rectangle": rectangle})
        first, last = body.get("first"), body.get("last")
        fmt = "%Y-%m-%d" if trades.DRAWING_DRILL_PERIODS[source] in ("1d", "1w") else "%Y-%m-%d %H:%M"
        if not all(isinstance(stamp, str) and datetime.strptime(stamp, fmt).strftime(fmt) == stamp
                   for stamp in (first, last)) or first > last:
            return _error("无效的矩形区间")
        high, low, direction = (body.get(field) for field in ("high", "low", "direction"))
        if (not all(type(price) in (int, float) and math.isfinite(price) for price in (high, low))
                or high < low or type(direction) is not int or direction not in (-1, 0, 1)):
            return _error("无效的矩形价格或方向")
        existing_id = body.get("existing_id")
        if existing_id is not None and not isinstance(existing_id, str):
            return _error("无效的矩形 ID")
        segment_number = body.get("segment_number")
        if type(segment_number) is not int or segment_number < 1:
            return _error("无效的线段编号")
        rectangle, created = trades.save_drawing_drill(
            owner, symbol, source, key, revision, first, last, high, low, direction, existing_id,
            segment_number=segment_number,
        )
        return _json({"rectangle": rectangle, "created": created})
    except trades.DrawingConflict:
        return _error("画线关联已变更，请重新加载画线后再下钻", 409)
    except (ValueError, OverflowError):
        return _error("矩形数据无效或超过画线上限")
