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


@functools.lru_cache(maxsize=1)
def _calendar_snapshot():
    """One shared calendar so browser-local scans never disclose their date range."""
    try:
        # Outside the precomputed holiday bounds pandas_market_calendars can
        # silently include holidays as trading days. Let clients estimate there.
        from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar
        first = XSHGExchangeCalendar.bound_min().date()
        last = XSHGExchangeCalendar.bound_max().date()
        days = history.market_hours._xshg_sorted(first.year, last.year)
        start, end = first.isoformat(), last.isoformat()
        return dict(source="XSHG", start=start, end=end,
                    days=[day for day in days if start <= day <= end])
    except Exception:
        # Without an exchange calendar the client supplies its own weekdays.
        return dict(source="weekday", start=None, end=None, days=[])


@route("/calendar")
def review_calendar(owner):
    if "start" in request.args or "end" in request.args:
        return history.calendar(request.args.get("start"), request.args.get("end"))
    return _calendar_snapshot()


@route("/datasets")
def review_datasets(owner):
    return history.datasets(owner)


@route("/datasets/<key>/bars")
def review_history_bars(owner, key):
    return history.read(owner, key, request.args)
