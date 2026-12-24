"""A 股交易日历与时段。无法核验的日期显式暂停，不能误作开市或休市。"""
from __future__ import annotations

from datetime import date, datetime, time as wall_time, timedelta, timezone
import logging
import threading

if __package__:
    from . import cn_calendar
else:
    import cn_calendar

CalendarUnavailable = cn_calendar.CalendarUnavailable

log = logging.getLogger("market_hours")

# A 股连续竞价: 09:30-11:30, 13:00-15:00; 午休按已过 120 分钟冻结
_AM_START = (9, 30)
_AM_END = (11, 30)
_PM_START = (13, 0)
_PM_END = (15, 0)
_SESSION_MINUTES = 240
# 开盘集合竞价: 09:15 起接受申报并给出虚拟匹配价, 09:25 撮合出开盘价, 09:30
# 连续竞价接棒。这段已有快照意义 (要退回只认 09:25 就改这一个常量)。
_AUCTION_START = (9, 15)
# 收盘集合竞价: 沪深两市 14:57-15:00。这段挂在连续竞价里 (in_session 为真), 但盘口
# 已不是「五档」—— 上游只给一个虚拟撮合价, 其余档位补 0 (见 depth_book_replayable)。
_CLOSING_AUCTION_START = (14, 57)
# 行情流提前建连时刻: 交易日 09:00 起允许建立 SSE, 只发保活帧不取上游数据,
# 换取 09:15 第一帧零握手延迟。
_STREAM_OPEN = (9, 0)

_CST = timezone(timedelta(hours=8))


def now():
    """当前北京时间 (naive UTC+8 墙钟), 不受部署容器时区影响。

    Docker 基础镜像 (python:3.12-slim) 默认 UTC, 直接用 datetime.now() 判断
    交易时段会整体错位 8 小时, 导致盘中永不轮询。所有时段判定统一走这里。
    """
    return datetime.now(_CST).replace(tzinfo=None)


def _now():
    """模块内部取当前北京时间 (避开与形参 now 的重名)。"""
    return now()


# 日历状态与最后一次成功入队的状态分别记录。两者不同才需要通知。
_paused_years = set()
_notified_pauses = set()
_alert_lock = threading.Lock()


def _calendar_event(year, paused):
    with _alert_lock:
        changed = (year in _paused_years) != paused
        needs_notice = (year in _notified_pauses) != paused
        if not changed and not needs_notice:
            return
        title = "交易日历不可用" if paused else "交易日历已恢复"
        text = (f"{year} 年 A 股交易日无法核验，已暂停依赖该日期的任务，请检查日历版本和年度表。"
                if paused else f"{year} 年 A 股交易日已通过核验，按原计划运行。")
        if changed:
            if paused:
                _paused_years.add(year)
            else:
                _paused_years.discard(year)
            log.warning("%s: %s", title, text)
        if not needs_notice:
            # 暂停未入队就已恢复，无需单独发送恢复。
            return
        # 锁内只做非阻塞入队，避免并发检查重复通知。失败时由下次检查重试。
        try:
            if __package__:
                from . import error_notify
            else:
                import error_notify
            queued = error_notify.notify_alert("calendar-paused" if paused else "calendar-restored", title, text)
        except Exception:
            queued = False
        if not queued:
            if changed:
                log.warning("%s 年日历状态通知未入队，将在下次检查时重试", year)
            return
        if paused:
            _notified_pauses.add(year)
        else:
            _notified_pauses.discard(year)


def _needs_recovery_check(year):
    return year in _paused_years or year in _notified_pauses


def _checked(fn, day, **kwargs):
    try:
        result = fn(day, **kwargs)
    except CalendarUnavailable as exc:
        _calendar_event(exc.year or day.year, True)
        raise
    # 跨年顺延可能只读取结果年。不能凭一次成功查询推断起算年已恢复。
    if _paused_years or _notified_pauses:
        years = {day.year}
        if isinstance(result, str):
            years.add(int(result[:4]))
        for year in years:
            if _needs_recovery_check(year) and cn_calendar.source(date(year, 1, 1)) != "unavailable":
                _calendar_event(year, False)
    return result


def calendar_source(day=None) -> str:
    """sse 和 local 均已逐日核验。unavailable 不表示休市。"""
    day = _as_date(day) or _now().date()
    origin = cn_calendar.source(day)
    if origin == "unavailable" or _needs_recovery_check(day.year):
        _calendar_event(day.year, origin == "unavailable")
    return origin


def calendar_available(day=None) -> bool:
    return calendar_source(day) != "unavailable"


def is_trading_day(value=None) -> bool:
    """value 为 datetime、date 或 YYYY-MM-DD，默认北京时间今天。"""
    day = _now().date() if value is None else _as_date(value)
    if day is None:
        return False
    return _checked(cn_calendar.is_trading_day, day)


def _mins(h, m):
    return h * 60 + m


def in_session(now: datetime | None = None, *, strict: bool = False) -> bool:
    """交易日 09:30-11:30 / 13:00-15:00; strict=True 精确到微秒且包含端点。

    默认按分钟判断并包含末分钟, 兼容 K 线时间戳等既有调用。
    """
    now = now or _now()
    if not is_trading_day(now):
        return False
    if strict:
        # 回源门禁精确到秒/微秒; 默认仍保留历史 K 线整分钟的闭区间语义。
        clock = now.time()
        return (wall_time(*_AM_START) <= clock <= wall_time(*_AM_END)
                or wall_time(*_PM_START) <= clock <= wall_time(*_PM_END))
    t = _mins(now.hour, now.minute)
    # 闭区间含 11:30 / 15:00 (1m K 线时间戳常打在整点)
    am = _mins(*_AM_START) <= t <= _mins(*_AM_END)
    pm = _mins(*_PM_START) <= t <= _mins(*_PM_END)
    return am or pm


def session_phase(now: datetime | None = None) -> str:
    """当前时段: non_trading | pre | auction | trading | break | closed。

    唯一时段口径, 供接口透传与"当日 bar 是否可用/是否终值"判定, 避免各处
    自行拼 is_trading_day + in_session 组合 (午休曾是 in_session=False 的陷阱)。

    auction = 交易日 09:15-09:30 开盘集合竞价: 快照已有效, 但当日 bar 未成型。
    """
    now = now or _now()
    if not is_trading_day(now):
        return "non_trading"
    t = _mins(now.hour, now.minute)
    if t < _mins(*_AUCTION_START):
        return "pre"
    if t < _mins(*_AM_START):
        return "auction"
    if in_session(now):
        return "trading"
    if t < _mins(*_PM_START):
        return "break"
    if t <= _mins(*_PM_END):
        return "trading"
    return "closed"


# 当日 bar 已成型(开盘后)的时段: 盘前 / 集合竞价 / 非交易日的快照是上一交易日
# 残留 (volume 可能 >0), 拼出来会凭空多一根"今日"bar。判定统一写
# `phase in BAR_READY_PHASES` 或 `phase not in BAR_READY_PHASES`, **不要写
# `phase == "pre"`** —— 竞价时段会让那种写法静默失效。
BAR_READY_PHASES = ("trading", "break", "closed")

# 行情有意义、需要向上游取数的时段 (集合竞价 + 连续竞价, 不含午休)。
LIVE_PHASES = ("auction", "trading")


def is_auction(now: datetime | None = None) -> bool:
    """开盘集合竞价 (交易日 09:15-09:30)。"""
    return session_phase(now) == "auction"


def in_closing_auction(now: datetime | None = None) -> bool:
    """收盘集合竞价 (交易日 14:57-15:00, 含 15:00 整点)。

    刻意不并进 session_phase(): 那会把 14:57-15:00 从 "trading" 拆出来, 牵动量比、
    BAR_READY_PHASES、前端相位分支一大片。这里只回答"盘口是不是虚拟撮合队列"。
    """
    now = now or _now()
    if not is_trading_day(now):
        return False
    t = _mins(now.hour, now.minute)
    return _mins(*_CLOSING_AUCTION_START) <= t <= _mins(*_PM_END)


def depth_book_replayable(now: datetime | None = None) -> bool:
    """现在取到的**完整盘口**值不值得当「当天最后一份」留档 (market._depth_day_set 的门槛)。

    排除两个集合竞价窗口 + 盘前: 09:15–09:30 开盘竞价与 14:57–15:00 收盘竞价给的是虚拟
    撮合队列而不是五档 (收盘那段另由形态判据兜底); 09:00–09:15 盘前上游手里还是上一个
    交易日的收盘盘口, 留档会被标成今天那份。其余时段都可以 —— 午休/盘后/非交易日取到的
    正是"当天最后一份连续竞价盘口" (实测盘后上游给的 timestamp 是 15:30, 内容是完整的
    双边五档), 盘后第一次取到就留档, 之后所有人回放都不用再花令牌。

    不变量: 09:30–11:30 与 13:00–14:56 (in_session 减去收盘竞价) 为真 —— 盘中留档口径与
    修复盘中事故时一致。588200.SH 2026-09-18 那份坏就坏在 14:59 也被算成"盘中最后一份"。
    """
    now = now or _now()
    phase = session_phase(now)
    if phase == "trading":
        return not in_closing_auction(now)
    return phase in ("break", "closed", "non_trading")


def is_live(now: datetime | None = None) -> bool:
    """现在要不要拉行情 —— 快照/五档/SSE 取数/磁盘 TTL 的唯一口径。

    与 in_session() 的区别: in_session() 仍只表示连续竞价 (09:30-11:30,
    13:00-15:00), 量比估算 (session_elapsed_minutes)、watchdog 停顿判定、
    监控价格预警都依赖它, 不要在那些地方换成 is_live()。
    """
    return session_phase(now) in LIVE_PHASES


def can_connect_stream(now: datetime | None = None) -> bool:
    """现在能不能建立行情流 (交易日 09:00 ~ 15:00, 含午休)。

    只管"能不能连"; "要不要取数"由 is_live() 决定 —— 09:00-09:15 建连只花
    保活字节, 不消耗上游额度, 换来 09:15 首帧零握手延迟; 午休期间保持连接,
    13:00 的第一帧同样不必重新握手。

    收盘后不再允许 (否则空闲连接会整夜占线程并持续发保活帧): 客户端收到
    closed 相位就断开, 下一个交易日 09:00 再按 next_stream_at() 连回来。
    """
    now = now or _now()
    if not is_trading_day(now):
        return False
    t = _mins(now.hour, now.minute)
    return _mins(*_STREAM_OPEN) <= t <= _mins(*_PM_END)


def session_elapsed_minutes(now: datetime | None = None) -> float:
    """当日已过交易分钟数 (0~240)。午休冻结在 120。非交易日/未开盘返回 0。"""
    now = now or _now()
    if not is_trading_day(now):
        return 0.0
    t = now.hour * 60 + now.minute + now.second / 60.0
    am_s, am_e = _mins(*_AM_START), _mins(*_AM_END)
    pm_s, pm_e = _mins(*_PM_START), _mins(*_PM_END)
    if t < am_s:
        return 0.0
    if t <= am_e:
        return t - am_s
    if t < pm_s:
        return 120.0
    if t <= pm_e:
        return 120.0 + (t - pm_s)
    return float(_SESSION_MINUTES)


def _as_date(value):
    """datetime / date / YYYY-MM-DD → date; 无效返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(_CST).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def next_trading_day(day=None, inclusive: bool = False) -> datetime:
    """下一个交易日零点，inclusive 时允许当天。"""
    base = _as_date(day) or _now().date()
    return datetime.fromisoformat(_checked(cn_calendar.next_day, base, inclusive=inclusive))


def last_trading_day(day=None) -> datetime:
    """当天或之前最近的交易日零点，供盘口等历史快照确定归属。"""
    base = _as_date(day) or _now().date()
    return datetime.fromisoformat(_checked(cn_calendar.previous_day, base, inclusive=True))


def _at(day: datetime | None, hm) -> datetime | None:
    if day is None:
        return None
    return day.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def trading_sessions(day: datetime):
    """当日连续交易时段，使用北京时间。"""
    if not is_trading_day(day):
        return ()
    return ((_at(day, _AM_START), _at(day, _AM_END)), (_at(day, _PM_START), _at(day, _PM_END)))


def current_minute_bar_end(now: datetime, minutes: int) -> datetime | None:
    """返回北京时间当前分钟柱的结束时间，上午和下午分别从开市时刻对齐。"""
    if not in_session(now, strict=True):
        return None
    morning = now.time() <= wall_time(*_AM_END)
    start = _at(now, _AM_START if morning else _PM_START)
    close = _at(now, _AM_END if morning else _PM_END)
    interval = timedelta(minutes=minutes)
    return min(close, start + ((now - start) // interval + 1) * interval)


def minute_chart_phase(now: datetime) -> str:
    """分钟图缓存跨相位失效，上午与下午各自计算。"""
    phase = session_phase(now)
    if phase == "trading":
        return "afternoon" if now.time() >= wall_time(*_PM_START) else "morning"
    return phase


def minute_chart_target(now: datetime) -> datetime | None:
    """分钟图在当前时段应至少加载到的北京时间。"""
    phase = minute_chart_phase(now)
    hour_minute = {"morning": _AM_START, "break": _AM_END,
                   "afternoon": _PM_START, "closed": _PM_END}.get(phase)
    if hour_minute:
        return _at(now, hour_minute)
    day = now.date() - timedelta(days=phase in ("pre", "auction"))
    return _at(last_trading_day(day), _PM_END)


def next_session_open(now: datetime | None = None) -> datetime | None:
    """下一个连续竞价开盘时刻: 今日 09:30 / 今日 13:00 / 次交易日 09:30。

    已在连续竞价中返回 None (没有"下一个"可言)。
    """
    now = now or _now()
    if in_session(now):
        return None
    if is_trading_day(now):
        t = _mins(now.hour, now.minute)
        if t < _mins(*_AM_START):
            return _at(now, _AM_START)
        if t < _mins(*_PM_START):
            return _at(now, _PM_START)
    return _at(next_trading_day(now), _AM_START)


def next_live_at(now: datetime | None = None) -> datetime | None:
    """下一个"开始拉行情"时刻: 今日 09:15 / 今日 13:00 / 次交易日 09:15。

    与 next_session_open() 的差别只在 09:15-09:30 —— 集合竞价期快照已有意义。
    """
    now = now or _now()
    if is_live(now):
        return None
    if is_trading_day(now):
        t = _mins(now.hour, now.minute)
        if t < _mins(*_AUCTION_START):
            return _at(now, _AUCTION_START)
        if t < _mins(*_PM_START):
            return _at(now, _PM_START)
    return _at(next_trading_day(now), _AUCTION_START)


def next_stream_at(now: datetime | None = None) -> datetime | None:
    """下一个可建立行情流的时刻: 今日 09:00 / 次交易日 09:00。已在窗口内 None。"""
    now = now or _now()
    if can_connect_stream(now):
        return None
    if is_trading_day(now) and _mins(now.hour, now.minute) < _mins(*_STREAM_OPEN):
        return _at(now, _STREAM_OPEN)
    return _at(next_trading_day(now), _STREAM_OPEN)


def _secs_until(target: datetime | None, now: datetime) -> float | None:
    if target is None:
        return None
    return max(0.0, round((target - now).total_seconds(), 1))


def seconds_until_session(now: datetime | None = None) -> float:
    """距离下一个连续竞价窗口的秒数。已在窗口内返回 0。"""
    now = now or _now()
    if in_session(now):
        return 0.0
    secs = _secs_until(next_session_open(now), now)
    return 60.0 if secs is None else max(1.0, secs)


def seconds_until_live(now: datetime | None = None) -> float:
    """距离下一个"开始拉行情"时刻的秒数 (含集合竞价)。已在活跃时段返回 0。"""
    now = now or _now()
    if is_live(now):
        return 0.0
    secs = _secs_until(next_live_at(now), now)
    return 60.0 if secs is None else max(1.0, secs)


def _fmt_dt(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else None


def market_status(now: datetime | None = None) -> dict:
    """接口透传的统一市场状态 (ping / stream/status / kline meta 共用一份口径)。

    in_session 语义与历史一致 (仅连续竞价), 老客户端不受影响; quote_live 才是
    "现在该不该拉行情" (含集合竞价)。next_live_in_sec 下发的是**相对秒数**——
    客户端时钟不准也能精确唤醒, 不要下发绝对时刻让前端去跟本地时钟比。

    server_ms 必须按 _CST 解释后再取 epoch: now 是 naive 北京时间, 直接
    .timestamp() 会在 UTC 容器里被当成 UTC, 整体差 8 小时。
    """
    now = now or _now()
    origin = calendar_source(now)
    available = origin != "unavailable"
    phase = session_phase(now) if available else "unavailable"
    live = phase in LIVE_PHASES
    stream_ok = available and can_connect_stream(now)
    missing = set()

    def target(fn):
        # 比如已能确定今天收盘、却还不知道明年的开盘日。只省略缺失字段。
        if available:
            try:
                return fn(now)
            except CalendarUnavailable as exc:
                missing.add(str(exc))
        return None

    nxt_live = None if live else target(next_live_at)
    nxt_open = target(next_session_open)
    nxt_stream = None if stream_ok else target(next_stream_at)
    chart_target = target(minute_chart_target)
    return {
        "time": str(now),
        "server_ms": int(now.replace(tzinfo=_CST).timestamp() * 1000),
        "is_trading_day": is_trading_day(now) if available else None,
        "in_session": available and in_session(now),
        "session_phase": phase,
        "minute_chart_target": _fmt_dt(chart_target),
        "is_auction": phase == "auction",
        "quote_live": live,
        "stream_allowed": stream_ok,
        "next_open_at": _fmt_dt(nxt_open),
        "next_open_in_sec": _secs_until(nxt_open, now),
        "next_live_at": _fmt_dt(nxt_live),
        "next_live_in_sec": _secs_until(nxt_live, now),
        "next_stream_at": _fmt_dt(nxt_stream),
        "next_stream_in_sec": _secs_until(nxt_stream, now),
        "calendar_source": origin,
        "calendar_paused": not available,
        "calendar_range": cn_calendar.coverage(),
        "calendar_warnings": sorted(missing),
    }


def nth_trading_day(start_day: str, n: int):
    """推荐持仓周期的第 n 个交易日 (含起算日)。

    start_day 当天若是交易日则计为第 1 日, 否则从其后第一个交易日起算。
    n < 1 或日期无效返回 None，超出核验范围则暂停该计算。
    """
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    if n < 1:
        return None
    try:
        dt = datetime.strptime(str(start_day)[:10], "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    found = 0
    for _ in range(max(n * 4, n + 60)):
        if is_trading_day(dt):
            found += 1
            if found >= n:
                return dt.strftime("%Y-%m-%d")
        dt += timedelta(days=1)
    return None
