"""MACD 统计椭圆。与普通画线分开版本化，切换复权时所有圈都保留。"""
from datetime import datetime
import re

from flask import request

import macd_store
import market
import trades
from api import api_bp, kline
from api.common import _error, _json, _read_json_body, _require_user


def _key(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and bool(value.strip())


def _valid(items, minute):
    if not isinstance(items, list) or len(items) > 500:
        return False
    seen = set()
    fmt = "%Y-%m-%d %H:%M" if minute else "%Y-%m-%d"
    for item in items:
        if not isinstance(item, dict):
            return False
        key = item.get("id")
        if (not _key(key) or key == "@missing" or key in seen
                or item.get("mode") not in ("range", "wave", "both")
                or item.get("color") not in ("red", "green")
                or ("reverse" in item and type(item["reverse"]) is not bool)
                or item.get("adjust") not in ("forward", "hfq", "none")
                or (minute and item["adjust"] != "forward")):
            return False
        seen.add(key)
        for stamp in (item.get("start"), item.get("end")):
            if not isinstance(stamp, str) or datetime.strptime(stamp, fmt).strftime(fmt) != stamp:
                return False
        if item["start"] > item["end"]:
            return False
        # 删除或移动参照后仍保留绑定，故不能强制目标现在存在或位置有效。
        refs = item.get("refs", {})
        if not isinstance(refs, dict) or any(
            color not in ("red", "green") or not _key(target) or target == key
            for color, target in refs.items()
        ):
            return False
    return True


@api_bp.route("/api/macd-ellipses", methods=["GET", "PUT"])
def ellipses():
    user = _require_user()
    if not user:
        return _error("未登录", 401)
    writing = request.method == "PUT"
    try:
        args = _read_json_body() if writing else request.args
    except (RecursionError, ValueError):
        return _error("MACD 椭圆数据格式无效或嵌套过深")
    if args is None:
        return _error("无效的 MACD 椭圆请求")
    raw, period = args.get("symbol"), args.get("period")
    if (not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", raw)
            or not isinstance(period, str)
            or (period not in kline.HISTORY_PERIODS and period not in market.MINUTE_PERIODS)):
        return _error("无效的标的或周期")
    symbol = market.normalize_symbol(raw)
    if not symbol:
        return _error("无效的标的")
    scope = user["id"], symbol, period
    if not writing:
        items, revision = macd_store.snapshot(*scope)
        response = _json(dict(user_id=user["id"], symbol=symbol, period=period,
                              revision=revision, items=items), compact=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if type(args.get("user_id")) is not int or args["user_id"] != user["id"]:
        return _json({"error": "登录账号已更换，请重新加载 MACD 椭圆", "code": "user"}, 409)
    revision, items = args.get("revision"), args.get("items")
    if type(revision) is not int or revision < 0:
        return _error("无效的 MACD 椭圆版本")
    try:
        if not _valid(items, period in market.MINUTE_PERIODS):
            return _error("请检查 MACD 椭圆的时间、模式、颜色、复权和参照，每周期最多 500 个")
        _, version = macd_store.snapshot(*scope, items=items, revision=revision)
    except trades.DrawingConflict:
        return _json({"error": "其他页面已更新 MACD 椭圆，请重新加载", "code": "revision"}, 409)
    except (ValueError, OverflowError, RecursionError):
        return _error("MACD 椭圆格式无效或超过 950000 字节")
    return _json({"ok": True, "count": len(items), "revision": version})
