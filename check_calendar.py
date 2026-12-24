"""离线核验。主项目执行 python -m visual.check_calendar 2027，Visual 执行 python check_calendar.py 2027。"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from importlib import metadata
import sys

if __package__:
    from . import cn_calendar as cal
else:
    import cn_calendar as cal


def _version(package):
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "未安装"


def check(year: int) -> bool:
    """主库和备用表须分别核验。即使备用表可用，主库异常仍须提示修复。"""
    versions = {name: _version(name) for name in ("pandas_market_calendars", "exchange_calendars")}
    print("环境", sys.executable, sys.version.split()[0], versions)
    print("已核验范围", *cal.coverage(), "本年来源", cal.source(date(year, 1, 1)))
    expected = cal._VERIFIED.get(year)
    results = {}
    for name, read in (("sse", cal._sse_days), ("local", cal._local_days)):
        try:
            sessions = read(year)
        except Exception as exc:
            print(name, "读取失败", type(exc).__name__)
            continue
        results[name] = sessions
        digest = cal._digest(sessions)
        print(name, len(sessions), "首日", sessions[:1], "摘要", digest,
              "通过" if expected == digest else "未通过核验")
    if len(results) != 2:
        return False
    sse, local = results["sse"], results["local"]
    print("仅主库", sorted(set(sse) - set(local)), "仅年度表", sorted(set(local) - set(sse)))
    if not expected or expected != cal._digest(local) or sse != local:
        return False

    if __package__:
        import market_dates
        actual = market_dates.trading_days(year, year)
        first = market_dates.next_trading_day(date(year - 1, 12, 31))
        label = "stock_pick"
    else:
        import market_hours
        start = date(year, 1, 1)
        days = (start + timedelta(days=i) for i in range((date(year + 1, 1, 1) - start).days))
        actual = tuple(day.isoformat() for day in days if market_hours.is_trading_day(day))
        first = market_hours.next_trading_day(date(year - 1, 12, 31)).date().isoformat()
        label = "Visual"
    print(label, "全年交易日", len(actual), "跨年首日", first,
          "日期差异", sorted(set(actual) ^ set(local)))
    return actual == local and first == local[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("year", type=int, choices=range(1991, 9999), metavar="YEAR")
    args = parser.parse_args()
    sys.exit(0 if check(args.year) else 1)
