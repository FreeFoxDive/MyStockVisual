"""沪深 A 股交易日。应用只消费已核验年份，Visual 可独立部署。

年度核验基准是按日期排序、用单个空格隔开的 YYYY-MM-DD 交易日序列。
指纹独立于备用文件，主库无报错却漏掉节假日时也能发现。来源见 cn_holidays.txt。
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import logging
from pathlib import Path
import threading
from time import monotonic

_HOLIDAYS = Path(__file__).with_name("cn_holidays.txt")
_CST = timezone(timedelta(hours=8))
_VERIFIED = {
    1991: "d404b30bf1d1f953",
    1992: "f8001343efdca9b8",
    1993: "3489f5310780fb84",
    1994: "f470a501b93ed8a9",
    1995: "92e1a076c767642a",
    1996: "60b4d8487b231ad2",
    1997: "7be621d70ccae91a",
    1998: "8fcd83f246940bf2",
    1999: "cee79ee4e4820d1b",
    2000: "27d24fff8927fdc8",
    2001: "0c52eaba2f0abbc8",
    2002: "5f3cd87877c1d8fe",
    2003: "3962dcf4291d90fc",
    2004: "84458901d303c674",
    2005: "038be7f4f6e57080",
    2006: "2da92f8911fa11e6",
    2007: "80553777da2bf9e4",
    2008: "85b793cfe3c23280",
    2009: "de42f984316b2651",
    2010: "c1843ac2c075d8af",
    2011: "058952ce149b1a3c",
    2012: "0e5b1faf29b5e3f2",
    2013: "009c791159b2bd28",
    2014: "5c304b0441bf1f98",
    2015: "29e0f4a0a02153fd",
    2016: "9a75834b40bf3531",
    2017: "929872537a702b1a",
    2018: "da4db3d952a9bcb4",
    2019: "87e223ed419653bb",
    2020: "bf493f74a9aba320",
    2021: "0eadbbce28c4f9eb",
    2022: "3abc2d25dc835941",
    2023: "1b64bf12966574e2",
    2024: "7cde5fa1caee4033",
    2025: "670cbb683e31c7a6",
    2026: "703fbe31943dc774",
    2027: "ddbb5cbee26eb837",
}


class CalendarUnavailable(RuntimeError):
    """无法确认交易日。调用方应暂停相关操作，不能按休市跳过。"""

    def __init__(self, message: str, *, year: int | None = None):
        super().__init__(message)
        self.year = year


def coverage() -> tuple[str, str]:
    return f"{min(_VERIFIED)}-01-01", f"{max(_VERIFIED)}-12-31"


def _date(value) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_CST)
        return value.date()
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _digest(sessions) -> str:
    return sha256(" ".join(sessions).encode("ascii")).hexdigest()[:16]


@lru_cache(maxsize=1)
def _calendar():
    import pandas_market_calendars as mcal

    return mcal.get_calendar("SSE")


def _sse_days(year: int) -> tuple[str, ...]:
    # 只取交易日标签，不用 UTC 开收盘时间推算北京时间。
    dates = _calendar().valid_days(f"{year}-01-01", f"{year}-12-31")
    return tuple(dates.strftime("%Y-%m-%d"))


def _local_days(year: int) -> tuple[str, ...]:
    rows = _HOLIDAYS.read_text(encoding="utf-8").splitlines()
    row, = (line for line in rows if line.startswith(f"{year} "))
    closed = {date.fromisoformat(f"{year}-{md}") for md in row.split()[1:]}
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    dates = (start + timedelta(days=i) for i in range((end - start).days))
    return tuple(d.isoformat() for d in dates if d.weekday() < 5 and d not in closed)


# 主源核验通过后本进程内不变。备用和失败都有重试期限，避免逐标的重复加载。
_cache: dict[int, tuple[float, str, tuple[str, ...]]] = {}
_lock = threading.RLock()
_log = logging.getLogger(__name__)


def _year(year: int) -> tuple[str, tuple[str, ...]]:
    if year not in _VERIFIED:
        raise CalendarUnavailable(f"{year} 年 A 股交易日历未经核验，请更新年度表", year=year)
    with _lock:
        now = monotonic()
        cached = _cache.get(year)
        if not cached or now >= cached[0]:
            for name, read, ttl in (("sse", _sse_days, float("inf")), ("local", _local_days, 300)):
                try:
                    sessions = read(year)
                    if _digest(sessions) != _VERIFIED[year]:
                        raise ValueError("交易日序列与已核验日历不符")
                except Exception as exc:
                    if not cached or cached[1] == "sse":
                        _log.warning("%s 年 %s 日历校验失败 (%s)", year, name, type(exc).__name__)
                    continue
                _cache[year] = (now + ttl, name, sessions)
                break
            else:
                _cache[year] = (now + 30, "unavailable", ())
        _, origin, sessions = _cache[year]
    if origin == "unavailable":
        raise CalendarUnavailable(f"{year} 年 A 股交易日历不可用，SSE 和本地年度表均未通过校验", year=year)
    return origin, sessions


def source(day) -> str:
    try:
        return _year(_date(day).year)[0]
    except CalendarUnavailable:
        return "unavailable"


def trading_days(start_year: int, end_year: int) -> tuple[str, ...]:
    """指定年份内所有交易日。缺少任意一年都不能返回部分结果。"""
    if start_year == end_year:
        return _year(start_year)[1]
    return tuple(d for year in range(start_year, end_year + 1) for d in _year(year)[1])


def days(start, end) -> tuple[str, ...]:
    first, last = _date(start), _date(end)
    if first > last:
        return ()
    sessions = trading_days(first.year, last.year)
    return sessions[bisect_left(sessions, first.isoformat()):bisect_right(sessions, last.isoformat())]


def is_trading_day(day) -> bool:
    d = _date(day)
    sessions = _year(d.year)[1]
    label = d.isoformat()
    i = bisect_left(sessions, label)
    return i < len(sessions) and sessions[i] == label


def next_day(day, inclusive: bool = False) -> str:
    d = _date(day)
    if not inclusive:
        d += timedelta(days=1)
    sessions = _year(d.year)[1]
    i = bisect_left(sessions, d.isoformat())
    return sessions[i] if i < len(sessions) else _year(d.year + 1)[1][0]


def previous_day(day, inclusive: bool = False) -> str:
    d = _date(day)
    if not inclusive:
        d -= timedelta(days=1)
    sessions = _year(d.year)[1]
    i = bisect_right(sessions, d.isoformat())
    return sessions[i - 1] if i else _year(d.year - 1)[1][-1]
