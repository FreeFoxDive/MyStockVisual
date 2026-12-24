"""Read-only access to the authenticated user’s server-local historical data."""
import functools
import sqlite3

from flask import request

from api import api_bp
from api.common import _error, _json, _require_user
import review_history as history

_QUERY_MESSAGES = {reason: reason.value for reason in history.QueryReason}


def route(path):
    def decorate(fn):
        @api_bp.get("/api/review-history" + path)
        @functools.wraps(fn)
        def call(**kwargs):
            user = _require_user()
            if not user:
                return _error("请先登录", 401)
            expected = request.headers.get("X-Review-User")
            if expected is not None and expected != str(user["id"]):
                return _error("登录账户变化，请刷新页面", 403)
            try:
                result = fn(user["id"], **kwargs)
            except history.Problem as exc:
                return _error(_QUERY_MESSAGES.get(exc.reason, "历史数据查询失败"), exc.status)
            except (OSError, sqlite3.OperationalError):
                return _error("历史库繁忙或空间不足，稍后可重试", 503)
            response = _json(result, compact=True)
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return call
    return decorate


@route("/calendar")
def review_calendar(owner):
    if "start" in request.args or "end" in request.args:
        return history.calendar(request.args.get("start"), request.args.get("end"))
    return history.calendar_snapshot()


@route("/datasets")
def review_datasets(owner):
    return history.datasets(owner)


@route("/datasets/<key>/bars")
def review_history_bars(owner, key):
    return history.read(owner, key, request.args)
