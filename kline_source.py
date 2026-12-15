"""K线数据源注册与路由: 按类别 (分钟/股票/指数/基金) 配置数据源回退链。

market.fetch_kline_ex 是唯一取数入口; 每个数据源实现 KlineSource 接口, 产出与
market._normalize 一致的标准 DataFrame (DatetimeIndex + open/high/low/close/
volume/amount, 升序)。图表默认前复权 (forward); 成交校验等可显式传 none。

回退链用 .env 配置 (逗号分隔, 依次尝试, 未配置用默认链):
    KLINE_SOURCE_MINUTE=alphafeed,akshare
    KLINE_SOURCE_INTRADAY=alphafeed_intraday
    KLINE_SOURCE_STOCK=mairui,alphafeed,akshare
    KLINE_SOURCE_INDEX=mairui,alphafeed,akshare
    KLINE_SOURCE_FUND=alphafeed,akshare

day-only 的 "intraday" 类别 (分时图) 与 "minute" 类别分开: 后者是跨天分钟K历史,
前者只回当日 (日内走势接口优先, 权限不可用当日退回分钟K批量)。

默认链 = 券商/付费源优先, akshare 只兜底 (分时是例外: 默认只走 alphafeed_intraday,
不兜 akshare —— 见 DEFAULT_CHAINS 里的说明)。基金默认不含麦蕊 (jj/lskx 无复权)。
主源失败只在本次请求内切换下一源并记日志。分钟数据带新鲜度守卫: 末根 bar 距今超过
可显示的最近交易时段视为该源失败。
"""
from __future__ import annotations

import abc
import hashlib
import logging
import os
import threading
import time
from datetime import timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import market_hours
import perf

log = logging.getLogger("kline_source")

# 单源取数硬超时 (秒): akshare 内部 requests 调用**无超时**, 上游挂起会把用户
# 请求一起拖住 (waitress 只有 8 个线程), 表现为"同一只票忽快忽慢"。超时即判该源
# 失败并下沉到下一源。
SOURCE_TIMEOUT_SEC = max(1.0, float(os.environ.get("KLINE_SOURCE_TIMEOUT_SEC", "8")))
SOURCE_MAX_INFLIGHT = max(1, int(os.environ.get("KLINE_SOURCE_MAX_INFLIGHT", "2")))
SOURCE_MAX_TOTAL = max(1, int(os.environ.get("KLINE_SOURCE_MAX_TOTAL", "6")))

_active_lock = threading.Lock()
_active = {}   # 实际存活的工作数; join 超时不能释放配额
_flight_lock = threading.Lock()
_flights = {}  # (category, symbol, period, count, adj) -> 进行中的取数; 见 fetch_kline_df


class SourceBusy(Exception):
    """本地并发容量或调用额度不足。"""


class SourceTimeout(Exception):
    """单源硬超时。记为上游故障（与返回空数据区分开）。"""


class SourceSkip(Exception):
    """本源明确不服务这个市场或标的，例如分时无权限或当日无数据。"""


def _fetch_bounded(src, symbol, period, count, adj, name):
    """在独立线程里跑单源取数并加硬超时, 返回 df; 源内异常原样抛出。

    非阻塞获取每源/全局配额，无排队。超时只结束调用者等待，实际工作退出才
    释放配额，故永久挂起也不会无界创建线程。
    """
    box = {}
    with _active_lock:
        if (_active.get(name, 0) >= SOURCE_MAX_INFLIGHT
                or sum(_active.values()) >= SOURCE_MAX_TOTAL):
            raise SourceBusy(name)
        _active[name] = _active.get(name, 0) + 1

    def _release():
        with _active_lock:
            _active[name] -= 1
            if not _active[name]:
                del _active[name]

    def _work():
        try:
            box["df"] = src.fetch(symbol, period, count, adj)
        except Exception as e:  # 交给调用方按原语义记 warning 并下沉
            box["err"] = e
        finally:
            _release()

    t = threading.Thread(target=_work, name=f"klinesrc-{name}", daemon=True)
    try:
        t.start()
    except Exception:
        _release()
        raise
    t.join(SOURCE_TIMEOUT_SEC)
    if t.is_alive():
        perf.bump(f"src_timeout_{name}")
        log.warning("数据源 %s 获取 %s %s 超时 (>%.1fs), 判失败回退",
                    name, symbol, period, SOURCE_TIMEOUT_SEC)
        raise SourceTimeout(name)
    if "err" in box:
        raise box["err"]
    return box.get("df")


def clip_cn_lunch(df, now):
    """A 股午休时，分时和跨天分钟 K 都只展示截至上午收盘的柱。"""
    sessions = market_hours.trading_sessions(now)
    if not sessions:
        return df
    morning_close, afternoon_open = sessions[0][1], sessions[1][0]
    if morning_close <= now < afternoon_open:
        if df.index.tz is not None:
            morning_close = morning_close.replace(tzinfo=exchange_zone("cn"))
        return df.loc[df.index <= morning_close]
    return df


def _try_source(name, symbol, period, count, adj, category, idx, chain):
    """单源尝试: 有界取数 + 新鲜度守卫。失败只影响本次请求。"""
    src = SOURCES[name]
    why = "该源无返回"
    try:
        df = _fetch_bounded(src, symbol, period, count, adj, name)
    except SourceBusy:
        perf.bump(f"src_busy_{name}")
        return None
    except SourceSkip as e:
        perf.bump(f"src_skip_{name}")
        log.info("数据源 %s 不服务 %s %s (%s), 直接下沉", name, symbol, period, e)
        return None
    except SourceTimeout:
        why = "超时"
        df = None
    except Exception as e:  # 单源异常不拖垮整条链
        log.warning("数据源 %s 获取 %s %s 异常: %s", name, symbol, period, e)
        why = f"异常 {type(e).__name__}"
        df = None
    # 裁剪与新鲜度校验共用响应时刻，避免跨过开盘或复市边界。
    asof = None
    if df is not None and category == "minute" and not df.empty:
        asof = market_hours.now()
        if market_hours.is_auction(asof):
            # 集合竞价时上游可能已经附上今日首柱（如 5m 标 09:35）。
            # 先取开盘前可展示的历史，再按原规则检查最后一根历史柱。
            index = df.index
            if index.tz is not None:
                index = index.tz_convert("Asia/Shanghai")
            df = df.loc[index.date < asof.date()]
        else:
            # 上游可能提前附上下午首柱，不能因此拒绝整段已成交的历史。
            df = clip_cn_lunch(df, asof)
    elif df is not None and category == "intraday":
        asof = df.attrs.pop("_intraday_asof", None)
    if df is not None and df.empty:
        df = None
    if df is not None and period.endswith("m") and not _minute_fresh(
            df, symbol=symbol, period=period, intraday=category == "intraday", now=asof):
        log.warning("数据源 %s 分钟K数据过旧 (末根 %s), 视为失败",
                    name, df.index[-1])
        perf.bump(f"src_stale_{name}")
        why = "分钟数据过旧"
        df = None
    if df is not None:
        if idx > 0:
            perf.bump("fallback")
            log.info("%s %s 已回退到数据源 %s", symbol, period, name)
        return df
    perf.bump(f"src_fail_{name}")
    if idx < len(chain) - 1:
        log.warning("数据源 %s 获取 %s %s 失败 (%s), 回退 %s",
                    name, symbol, period, why, chain[idx + 1])
    return None

# 内部口径: forward=前复权 / hfq=后复权 / none=未复权
ADJUST_FORWARD = "forward"
ADJUST_HFQ = "hfq"
ADJUST_NONE = "none"


def normalize_adjust(adjust) -> str:
    """把调用方 adjust 规范为 forward|hfq|none。"""
    if adjust in (None, "", ADJUST_FORWARD, "qfq", "fr"):
        return ADJUST_FORWARD
    if adjust in (ADJUST_HFQ, "backward", "hy"):
        return ADJUST_HFQ
    if adjust in (ADJUST_NONE, "raw", "n", False):
        return ADJUST_NONE
    return ADJUST_FORWARD


def adjust_tag(adjust) -> str:
    """磁盘/内存缓存 key 后缀。"""
    adj = normalize_adjust(adjust)
    if adj == ADJUST_HFQ:
        return "hfq"
    return "qfq" if adj == ADJUST_FORWARD else "raw"


class KlineSource(abc.ABC):
    """K线数据源接口: supports 声明能力, fetch 返回标准 df 或 None。"""

    name = ""

    def supports(self, category: str, period: str, adjust: str = ADJUST_FORWARD) -> bool:
        """该源能否服务 (category, period, adjust) 组合, 不支持直接跳过不发起请求。"""
        raise NotImplementedError

    @abc.abstractmethod
    def fetch(self, symbol: str, period: str, count: int, adjust: str = ADJUST_FORWARD):
        """拉取 K 线, 返回标准 DataFrame 或 None (异常自行吞掉并记日志)。"""
        raise NotImplementedError


class MairuiSource(KlineSource):
    """麦蕊智数: 股票/指数日周月K (股票支持 fr/n); 基金 jj/lskx 与分钟 fsjy 仅未复权。"""

    name = "mairui"

    def supports(self, category, period, adjust=ADJUST_FORWARD):
        adj = normalize_adjust(adjust)
        if category == "fund":
            # jj/lskx 无复权参数, 仅未复权可用
            return adj == ADJUST_NONE and period in ("1d", "1w", "1M")
        if category == "minute":
            # fsjy 无复权参数, 仅未复权可用
            return adj == ADJUST_NONE and period in ("5m", "15m", "30m", "60m")
        if category in ("stock", "index"):
            # 麦蕊股票接口仅 fr(前复权)/n(不复权), 无后复权 → hfq 跳过下沉
            return period in ("1d", "1w", "1M") and adj != ADJUST_HFQ
        return False

    def fetch(self, symbol, period, count, adjust=ADJUST_FORWARD):
        import market
        adj = normalize_adjust(adjust)
        if period in market.MINUTE_PERIODS:
            return market._fetch_mr_minute_kline(symbol, period, count)
        if market._is_etf(symbol):
            return market._fetch_fund_kline(symbol, period, count)
        return market._fetch_mr_kline(symbol, period, count, adjust=adj)


class AlphaFeedSource(KlineSource):
    """AlphaFeed: 分钟K主源 + 股票/ETF/指数 日/周/月K。

    周/月K原生支持 (含 000001.SH 等指数); 股票/ETF/指数周月K不再只靠抖动的 akshare。
    指数后复权走 API ``backward`` (麦蕊指数链无 hfq, 由本源承接)。
    """

    name = "alphafeed"

    def supports(self, category, period, adjust=ADJUST_FORWARD):
        import market
        if category == "minute":
            return period in market.MINUTE_PERIODS
        if category in ("hk", "us"):
            # 港/美股 v1: 仅日/周/月K (分时能力待探测)
            return period in ("1d", "1w", "1M")
        return category in ("stock", "fund", "index") and period in ("1d", "1w", "1M")

    def fetch(self, symbol, period, count, adjust=ADJUST_FORWARD):
        import market
        adj = normalize_adjust(adjust)
        if period in market.MINUTE_PERIODS:
            return market._fetch_minute_kline(symbol, period, count, adjust=adj)
        return market._fetch_af_kline(symbol, period, count, adjust=adj)


class AlphaFeedIntradaySource(AlphaFeedSource):
    """分时 (日内走势) 源: /v1/klines/intraday 优先, 权限不可用则当日退回分钟K批量。

    与 "minute" 类别分开的原因: 分钟K视图 (1m/5m/15m/30m/60m) 是跨天历史
    (前端 1m 要 1200 根 ≈ 5 个交易日), 而日内走势只回当日 —— 两者不能共用一条链,
    分开后回退链和 chain_tag 缓存 key 各自独立。
    日内走势权限判定在 market._fetch_intraday_kline 里。
    """

    name = "alphafeed_intraday"

    def supports(self, category, period, adjust=ADJUST_FORWARD):
        import market
        return category == "intraday" and period in market.MINUTE_PERIODS

    def fetch(self, symbol, period, count, adjust=ADJUST_FORWARD):
        import market
        return market._fetch_intraday_kline(symbol, period, count,
                                            adjust=normalize_adjust(adjust))


class AkshareSource(KlineSource):
    """akshare(东财) 免费兜底: 日/周/月K + 分钟K, 无需 key。

    列名映射与单位以 akshare/东财实测为准。
    基金日K东财为「手」, 与 AlphaFeed / 快照同口径 (基金默认链已不含麦蕊股)。
    东财限流期可能持续拒绝连接 -> 返回 None, 由回退链下沉。
    """

    name = "akshare"

    _AK_PERIOD = {"1d": "daily", "1w": "weekly", "1M": "monthly"}
    _CN_COLS = {
        "开盘": "open", "最高": "high", "最低": "low", "收盘": "close",
        "成交量": "volume", "成交额": "amount",
    }

    def supports(self, category, period, adjust=ADJUST_FORWARD):
        import market
        if category in ("minute", "intraday"):
            # intraday 类别自带"只回当日"语义, 本源的分钟接口返回多日, 由路由层按当日
            # 截断 (口径与原来一致), 所以能服务该类目 —— 但**不在默认分时链里**
            # (实测其分钟数据不稳), 只有显式配置 KLINE_SOURCE_INTRADAY=...,akshare 才用。
            return period in market.MINUTE_PERIODS
        return category in ("stock", "index", "fund", "hk", "us") and period in ("1d", "1w", "1M")

    def fetch(self, symbol, period, count, adjust=ADJUST_FORWARD):
        import akshare as ak
        import market
        adj = normalize_adjust(adjust)
        if period in market.MINUTE_PERIODS:
            return self._fetch_minute(ak, market, symbol, period, count, adj)
        return self._fetch_daily(ak, market, symbol, period, count, adj)

    @staticmethod
    def _ak_adjust(adjust):
        if adjust == ADJUST_FORWARD:
            return "qfq"
        if adjust == ADJUST_HFQ:
            return "hfq"
        return ""

    def _fetch_daily(self, ak, market, symbol, period, count, adjust):
        # 东财按起止日期取数: count 根日K ≈ 1.7 倍自然日 + 缓冲 (同 get_daily_bar)
        natural = int(count * 1.7) + 40
        start = (market_hours.now() - timedelta(days=natural)).strftime("%Y%m%d")
        code = symbol.split(".")[0]
        category = market._symbol_market(symbol)
        ak_adj = self._ak_adjust(adjust)
        try:
            if market._is_etf(symbol):
                df = ak.fund_etf_hist_em(symbol=code, period=self._AK_PERIOD[period],
                                         start_date=start, end_date="20991231", adjust=ak_adj)
            elif category in ("hk", "us"):
                code = symbol.split(".")[0]
                if category == "hk":
                    code = code.zfill(5)
                    df = ak.stock_hk_hist_em(symbol=code, period=self._AK_PERIOD[period],
                                             start_date=start, end_date="20991231", adjust=ak_adj)
                else:
                    secid = market._resolve_us_secid(symbol)
                    if not secid:
                        return None
                    df = ak.stock_us_hist_em(symbol=secid, period=self._AK_PERIOD[period],
                                             start_date=start, end_date="20991231", adjust=ak_adj)
            elif market._is_index_symbol(symbol):
                # 指数接口无复权参数
                df = ak.index_zh_hist_em(symbol=code, period=self._AK_PERIOD[period],
                                         start_date=start, end_date="20991231")
            else:
                df = ak.stock_zh_a_hist_em(symbol=code, period=self._AK_PERIOD[period],
                                           start_date=start, end_date="20991231", adjust=ak_adj)
        except Exception as e:
            log.warning(f"akshare 获取 {symbol} {period} 失败: {market._sanitize_error(e)}")
            return None
        df = self._rename_cn(df, date_col="日期")
        if df is None:
            return None
        df = market._normalize(df)
        if df is not None and count:
            df = df.tail(count)
        return df

    def _fetch_minute(self, ak, market, symbol, period, count, adjust):
        code = symbol.split(".")[0]
        category = market._symbol_market(symbol)
        minutes = period[:-1]  # "5m" -> 东财接口的 "5"
        ak_adj = self._ak_adjust(adjust)
        # 东财分钟接口: 股票/ETF 支持 adjust, 指数接口无该参数;
        # 1m 走 trends2 仅近 5 个交易日, 5m+ 走 kline 接口全量 (服务端截 1488 根)
        try:
            if market._is_etf(symbol):
                df = ak.fund_etf_hist_min_em(symbol=code, period=minutes, adjust=ak_adj)
            elif category in ("hk", "us"):
                code = symbol.split(".")[0]
                if category == "hk":
                    df = ak.stock_hk_hist_min_em(symbol=code.zfill(5), period=minutes, adjust=ak_adj)
                else:
                    # AKShare 美股 trends2 只有 1m，且按前两段拼 secid，不能截断类别股代码。
                    if period != "1m":
                        return None
                    secid = market._resolve_us_secid(symbol)
                    if not secid or secid.count(".") != 1:
                        return None
                    df = ak.stock_us_hist_min_em(symbol=secid)
            elif market._is_index_symbol(symbol):
                df = ak.index_zh_hist_min_em(symbol=code, period=minutes)
            else:
                df = ak.stock_zh_a_hist_min_em(symbol=code, period=minutes, adjust=ak_adj)
        except Exception as e:
            log.warning(f"akshare 获取 {symbol} {period} 失败: {market._sanitize_error(e)}")
            return None
        df = self._rename_cn(df, date_col="时间", date_as="trade_time")
        if df is None:
            return None
        df = market._normalize(df, prefer_time=True)
        if df is not None and count:
            df = df.tail(count)
        return df

    @classmethod
    def _rename_cn(cls, df, date_col, date_as="trade_date"):
        if df is None or len(df) == 0:
            return None
        return df.rename(columns={date_col: date_as, **cls._CN_COLS})


SOURCES = {cls.name: cls() for cls in (MairuiSource, AlphaFeedSource,
                                       AlphaFeedIntradaySource, AkshareSource)}

CATEGORY_ENV = {
    "minute": "KLINE_SOURCE_MINUTE",
    "intraday": "KLINE_SOURCE_INTRADAY",
    "stock": "KLINE_SOURCE_STOCK",
    "index": "KLINE_SOURCE_INDEX",
    "fund": "KLINE_SOURCE_FUND",
    "hk": "KLINE_SOURCE_HK",
    "us": "KLINE_SOURCE_US",
}

# 券商/付费源优先, akshare 兜底。mairui 分钟实测数据窗口滞后,
# 故默认不入分钟链; 可显式配置
# KLINE_SOURCE_MINUTE=alphafeed,mairui,akshare 加入 (新鲜度守卫自动拦旧数据)。
# 基金默认 alphafeed,akshare: 麦蕊 jj/lskx 无前复权。
DEFAULT_CHAINS = {
    "minute": "alphafeed,akshare",
    # 分时: 只走日内走势源 —— 默认**不**兜 akshare (实测其分钟数据不稳: 东财限流期可能
    # 整段失败, 而且是静默换供应商, 图上数据的出处会变)。AF 分来源内部已自带
    # 「无权限/无当日数据 → 退回 klines.batch」(见 market._fetch_intraday_kline),
    # A股 恒有数据; 港/美股本套餐两个接口都 403, 会直接报无数据。要老行为就显式配
    # KLINE_SOURCE_INTRADAY=alphafeed_intraday,akshare。
    "intraday": "alphafeed_intraday",
    "stock": "mairui,alphafeed,akshare",
    # 指数: 麦蕊优先; AF 实测支持 000001.SH 等 1d/1w/1M (含 backward),
    # 承接麦蕊失败 / 指数 hfq (麦蕊 supports 会跳过 hfq)。
    "index": "mairui,alphafeed,akshare",
    "fund": "alphafeed,akshare",
    # 港/美股: AlphaFeed 优先，akshare 日/周/月及分钟兜底（美股分钟仅 1m）
    "hk": "alphafeed,akshare",
    "us": "alphafeed,akshare",
}

_warned_names = set()


def _chain(category):
    """解析类别数据源链: env 覆盖 > 默认; 未知源名告警跳过。"""
    raw = os.environ.get(CATEGORY_ENV[category], "").strip()
    if not raw:
        raw = DEFAULT_CHAINS[category]
    names = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in SOURCES:
            if name not in _warned_names:
                _warned_names.add(name)
                log.warning("KLINE_SOURCE_%s: 未知数据源 %r 已跳过 (可用: %s)",
                            category.upper(), name, ", ".join(SOURCES))
            continue
        names.append(name)
    return names or DEFAULT_CHAINS[category].split(",")


def describe_chains():
    """启动横幅用: 各类别当前生效的数据源链。"""
    return {cat: ",".join(_chain(cat)) for cat in CATEGORY_ENV}


def chain_tag(category) -> str:
    """当前类别数据源链的短标识, 用作磁盘缓存 key 后缀: 改链即失效。

    依据「配置的链」(env 覆盖 > 默认) 而非实际服务源生成 —— 实际源要拉完才
    知道, 无法用于查缓存; 而改配置正是需要让旧源缓存失效的场景。同一链内主源
    故障回退到次源时仍复用缓存 (TTL 短, 可接受)。
    """
    raw = ",".join(_chain(category))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


@lru_cache(maxsize=64)
def _overseas_sessions(market, day):
    import pandas_market_calendars as mcal
    # XHKG 有除夕、圣诞前夕等半日市收盘时间；HKEX 别名不带提前收市表。
    calendar = mcal.get_calendar("XHKG" if market == "hk" else "NYSE")
    return calendar.schedule(start_date=day - timedelta(days=45), end_date=day)


def exchange_zone(market):
    return ZoneInfo({"us": "America/New_York", "hk": "Asia/Hong_Kong"}.get(market, "Asia/Shanghai"))


def _minute_fresh(df, *, symbol="", period="1m", intraday=False, now=None):
    """分时须匹配最近交易时段；多日分钟图允许最近完整交易日，历史游标不走此门。"""
    if df is None or len(df) == 0:
        return False
    try:
        import af_intraday
        market = af_intraday.market_of(symbol)
        zone = exchange_zone(market)
        now = (now or market_hours.now()).replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(zone)
        stamp = df.index[-1]
        stamp = stamp.replace(tzinfo=zone) if stamp.tzinfo is None else stamp.astimezone(zone)
        if stamp > now:
            # AlphaFeed 的分时和跨天分钟 K 都按未完成柱的区间结束时间标记。
            return (market == "cn"
                    and stamp == market_hours.current_minute_bar_end(now, int(period[:-1])))
        if market == "cn":
            if not market_hours.in_session(stamp, strict=True):
                return False
            clock = (now.hour, now.minute)
            # 首根分时柱可能要到 09:31 才到达。此前允许保留完整的上一交易日。
            waiting_for_open = intraday and clock == (9, 30) and stamp.date() < now.date()
            day = now.date() - timedelta(days=clock < (9, 30) or waiting_for_open)
            session = market_hours.last_trading_day(day)
            if session is None:
                return False
            day = session.date()
            previous = market_hours.last_trading_day(day - timedelta(days=1))
            earliest = previous.date() if previous else day
            end = min(now, session.replace(hour=15, tzinfo=zone))
            if (11, 30) <= (end.hour, end.minute) < (13, 0):
                end = end.replace(hour=11, minute=30, second=0, microsecond=0)
        else:
            schedule = _overseas_sessions(market, now.date())
            opened = schedule[schedule["market_open"] <= now]
            if opened.empty:
                return False
            row = opened.iloc[-1]
            day = opened.index[-1].date()
            earliest = opened.index[max(0, len(opened) - 2)].date()
            end = min(now, row["market_close"].tz_convert(zone))
            if market == "hk" and row["break_start"] <= now < row["break_end"]:
                end = row["break_start"].tz_convert(zone)
        if not intraday:
            if market == "cn":
                return stamp.date() in (earliest, day) and stamp <= end
            return earliest <= stamp.date() <= now.date()
        # During lunch/overnight compare against the previous close instead of wall time.
        tolerance = timedelta(minutes=max(5, int(period[:-1]) + 2))
        return stamp.date() == day and end - tolerance <= stamp <= end
    except Exception as e:
        log.warning("分钟新鲜度检查失败, 按滞后处理: %s", e)
        return False


def fetch_kline_df(category, symbol, period, count, adjust=ADJUST_FORWARD, *, timing=None):
    """按类别数据源链依次尝试, 返回 (标准 df, 源名) 或 (None, None)。

    单源失败 (异常/空数据/分钟数据过旧) 记 warning 后继续下一源; 全部失败
    返回 (None, None), 对外表现与旧版单源一致 (调用方返回 404)。

    同参数并发请求合并为一次上游取数 (single-flight): 首屏 kline / tail / 延迟
    加载会同时要同一份 K 线, 各自去抢会占满 SOURCE_MAX_INFLIGHT, 挤掉的那个
    在单源链上直接判 SourceBusy → 404。跟随者拿 df 副本, 调用方可以随意改。
    """
    adj = normalize_adjust(adjust)
    key = (category, symbol, period, count, adj)
    with _flight_lock:
        flight = _flights.get(key)
        owner = flight is None
        if owner:
            flight = _flights[key] = {"event": threading.Event(), "result": (None, None)}
    if not owner:
        perf.bump("kline_coalesced")
        # 首发者每个源都有 SOURCE_TIMEOUT_SEC 硬超时, 整条链跑完不会超过这个上限
        with perf.Span(timing, "coalesced_wait_ms"):
            ready = flight["event"].wait(SOURCE_TIMEOUT_SEC * max(1, len(_chain(category))))
        if not ready:
            perf.bump("kline_coalesced_timeout")
            log.warning("等待同参数取数超时 %s %s, 放弃", symbol, period)
            return None, None
        df, name = flight["result"]
        return (df.copy() if df is not None else None), name
    try:
        df, name = _fetch_chain(category, symbol, period, count, adj, timing=timing)
        # 调用方拿到 df 就可能原地改, 跟随者读的是交出前的快照
        flight["result"] = ((df.copy() if df is not None else None), name)
        return df, name
    finally:
        with _flight_lock:
            _flights.pop(key, None)
        flight["event"].set()


def _fetch_chain(category, symbol, period, count, adj, *, timing=None):
    chain = _chain(category)
    for i, name in enumerate(chain):
        src = SOURCES[name]
        if not src.supports(category, period, adj):
            continue
        with perf.Span(timing, f"src_{name}_ms"):
            df = _try_source(name, symbol, period, count, adj, category, i, chain)
        if df is not None:
            return df, name
    perf.bump("chain_exhausted")
    return None, None
