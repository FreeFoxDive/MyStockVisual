"""监控的 REST 行情接入层。

盘中价格优先复用 quote_snapshots 已发布的全池快照。缺失标的或未启用全池时，
本模块按代码查询 quotes.get(symbols=...)，沿用监控的 6 次/分钟额度。
盘口优先按市场走原生批量；仅明确缺少批量权益的市场当日走逐只回退（30 次/分钟）。
429 按响应体 retry_after_ms 退避。
"""
from __future__ import annotations

import inspect
import logging
import threading
import time
from datetime import datetime, timedelta

import af_intraday
import af_limits
import market_hours
from logger import redact_message


log = logging.getLogger("feed")


QUOTES_BATCH = 50
QUOTES_RATE_PER_MIN = 6          # 硬上限, 给选股留余量
DEPTH_GET_RATE_PER_MIN = 30      # 批量权益不足时监控逐只盘口的共享额度
DEPTH_NEAR_LIMIT_PCT = 0.015     # 距涨跌停 1.5% 才拉盘口
DEPTH_NEAR_STOP_PCT = 0.01       # 距止损 1% 才拉盘口
LIMIT_RETRY_INTERVAL = timedelta(minutes=5)  # 与侧栏补充资料的刷新间隔一致


def limit_price(value):
    """涨跌停字段的 99999 占位值不能作为价格参与展示或告警。"""
    if isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if 0 < price < 99999 else None


def limit_session_end(now):
    """涨跌停价不能跨日复用，盘前取得的资料也只保留到连续交易开始。"""
    if market_hours.calendar_available(now):
        sessions = market_hours.trading_sessions(now)
        if sessions and now < sessions[0][0]:
            return sessions[0][0]
    return datetime.combine(now.date() + timedelta(days=1), datetime.min.time())


def instrument_limits(ext, now, *, session_end=None):
    """单只和批量 instruments 共用校验。任一侧缺失或异常都要继续补取。"""
    limits = {key: limit_price(ext.get(key)) for key in ("limit_up", "limit_down")}
    expires = session_end or limit_session_end(now)
    if None in limits.values():
        expires = min(expires, now + LIMIT_RETRY_INTERVAL)
    return limits, expires


def merge_instrument_fields(current, previous):
    """补取时间由本次原始响应决定，展示时再沿用同一时段内已确认的字段。"""
    if not previous:
        return current
    return {key: previous.get(key) if value is None else value for key, value in current.items()}


class RateLimited(Exception):
    """上游 429。retry_after_ms 供调用方睡眠。"""

    def __init__(self, message, retry_after_ms=None):
        super().__init__(message)
        self.retry_after_ms = retry_after_ms


class TokenBucket:
    def __init__(self, rate_per_min=QUOTES_RATE_PER_MIN):
        self.capacity = float(rate_per_min)
        self.tokens = float(rate_per_min)
        self.rate = rate_per_min / 60.0
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def try_acquire(self, n=1) -> bool:
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
            self.last = now
            if self.tokens >= n:
                self.tokens -= n
                return True
            return False


def _retry_after_ms(exc):
    """从 SDK / HTTP 异常里抠 retry_after_ms。"""
    for attr in ("retry_after_ms", "retry_after"):
        val = getattr(exc, attr, None)
        if val is not None:
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
    resp = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(resp, "status_code", None)
    if status == 429:
        details = getattr(exc, "details", None)
        if isinstance(details, dict):
            try:
                return int(details["retry_after_ms"])
            except (KeyError, TypeError, ValueError):
                pass
    if resp is not None:
        body = getattr(resp, "json", None)
        if callable(body):
            try:
                data = body()
                if isinstance(data, dict) and data.get("retry_after_ms") is not None:
                    return int(data["retry_after_ms"])
            except Exception:
                pass
    if status is not None:
        return 60_000 if status == 429 else None
    msg = str(exc)
    if "429" in msg or "rate" in msg.lower() or "限流" in msg:
        return 60_000
    return None


def _chunks(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _by_market(symbols):
    """按市场 (cn/hk/us) 分组, 保持首次出现的顺序。

    权限与当日熔断都是按市场记的, 而批量接口一次只认一个市场的权限 —— 分时相关的
    批量请求 (日内走势批量、分钟K批量兜底) 都要先分组, 否则一只没权限的港/美股会把
    整批 (含 A股) 一起 403 掉。
    """
    groups = {}
    for s in symbols:
        groups.setdefault(af_intraday.market_of(s), []).append(s)
    return groups


def _depth_get_items(af, symbols, bucket, log_skip, on_attempt=None):
    for sym in symbols:
        if not bucket.try_acquire(1):
            if log_skip:
                log.debug("depth.get 额度用完，从 %s 起跳过本批剩余标的", sym)
            break
        if on_attempt is not None:
            on_attempt()
        try:
            d = af.depth.get(sym)
            if d:
                yield sym, d
        except Exception as e:
            if _retry_after_ms(e) is not None:
                raise
            log.warning("depth.get 失败 %s (%s)", sym, type(e).__name__)


def depth_get_batch(af, symbols, bucket: TokenBucket, *, log_skip: bool = True):
    """逐只查询，每只消耗一枚令牌。供独立探针使用。"""
    return dict(_depth_get_items(af, dict.fromkeys(s for s in symbols if s), bucket, log_skip))


def _depth_plan_denied(exc):
    """只有上游明确指出套餐或批量访问模式未授权，才允许消耗逐只额度。"""
    if getattr(exc, "status_code", None) not in (402, 403):
        return False
    if getattr(exc, "code", "") in {"PLAN_REQUIRED", "PLAN_NOT_INCLUDED", "PLAN_UPGRADE_REQUIRED"}:
        return True
    message = str(exc).strip().casefold()
    if message.startswith("access mode 'batch' not available for "):
        return True
    mentions_depth = any(name in message for name in ("depth", "盘口", "五档", "order book"))
    feature_denied = message.startswith("feature not enabled:")
    market_denied = message.startswith("no permission for ") and "(markets:" in message
    if mentions_depth and (feature_denied or market_denied):
        return True
    return any(phrase in message for phrase in (
        "not available on your current plan", "not available for your plan",
        "not included in your plan", "not included in your current plan",
        "当前套餐不支持", "当前套餐未开通", "当前套餐不包含",
    ))


def _depth_native_chunk(af, batch, bucket):
    if not bucket.try_acquire():
        return {}
    books = af.depth.batch(batch)
    if not isinstance(books, dict):
        return {}
    return {s: books[s] for s in batch if isinstance(books.get(s), dict) and books[s]}


def market_batches(symbols):
    for market, group in _by_market(dict.fromkeys(s for s in symbols if s)).items():
        for batch in _chunks(group, af_limits.BATCH_SIZE):
            yield market, batch


def depth_batch_native(af, symbols):
    """只走原生接口，每批独立记账，权限及限流错误原样传给调用者。"""
    bucket = af_limits.shared_endpoint_budget("depth_batch")
    out = {}
    for _, batch in market_batches(symbols):
        out.update(_depth_native_chunk(af, batch, bucket))
    return out


def _fallback_options(callback):
    """兼容只收 symbols 或另收 fresh 的旧回调，避免因回调内部 TypeError 重复发请求。"""
    try:
        params = inspect.signature(callback).parameters
    except (TypeError, ValueError):
        return {}
    # market.fetch_quotes 默认合并所有网页订阅。监控回退只应强刷本轮缺失的标的。
    options = {"fresh": True, "only_requested": True}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return options
    return {key: value for key, value in options.items()
            if key in params and params[key].kind != inspect.Parameter.POSITIONAL_ONLY}


class RestFeed:
    """AlphaFeed REST 轮询后端。判定逻辑对数据来源无感, 只消费本接口。"""

    backend = "rest"

    def __init__(self, get_af, fallback_quotes=None):
        self._get_af = get_af
        self._fallback_quotes = fallback_quotes
        self._fallback_kwargs = _fallback_options(fallback_quotes) if fallback_quotes else {}
        self._quotes_bucket = af_limits.shared_endpoint_budget(
            "quotes_symbol", allocation="monitor", rate=QUOTES_RATE_PER_MIN)
        self._depth_get_bucket = af_limits.shared_endpoint_budget(
            "depth_symbol", allocation="monitor", rate=DEPTH_GET_RATE_PER_MIN)
        self._depth_batch_bucket = af_limits.shared_endpoint_budget("depth_batch")
        self._depth_denied_day = {}     # {市场: 最近一次明确被拒的北京时间日期}
        self._next_depth_symbol = None
        self._depth_backoff_until = {"batch": 0.0, "single": 0.0}
        self._next_quote_symbol = None
        self._limit_cache = {}          # {session_end: {symbol: (retry_at, info)}}
        self._limit_lock = threading.Lock()
        self.backoff_until = 0.0        # monotonic deadline

    def poll_interval(self, n_symbols: int) -> float:
        return 30.0 if n_symbols > 100 else 20.0

    def in_backoff(self) -> bool:
        return time.monotonic() < self.backoff_until

    def _set_backoff(self, retry_after_ms, *, depth=None):
        sec = max(1.0, (retry_after_ms or 60_000) / 1000.0)
        deadline = time.monotonic() + sec
        if depth is None:
            self.backoff_until = deadline
        else:
            self._depth_backoff_until[depth] = deadline
        log.warning("%s 429 退避 %.0fs", "quotes" if depth is None else f"depth.{depth}", sec)

    def quotes(self, symbols):
        """按代码拉快照, 返回 {symbol: quote_dict}。

        quote_dict: last_price, prev_close, open, high, low, volume, amount,
                    timestamp (epoch seconds, 交易所时间), name,
                    change_pct (百分数, 官方小数已在此 ×100)。
        令牌不足时跳过本轮 (返回 {}); 失败回退 fallback_quotes;
        AF 批量成功但个别标的无数据 (典型: 指数) 时, 缺失部分走 fallback
        (market.fetch_quotes 内含麦蕊 指数/ETF/股票 逐类回退), 否则这些标的
        上的预警永远拿不到行情、静默失效。
        """
        symbols = list(dict.fromkeys(s for s in symbols if s))
        if not symbols:
            return {}
        if self.in_backoff():
            return {}
        if self._next_quote_symbol in symbols:
            start = symbols.index(self._next_quote_symbol)
            symbols = symbols[start:] + symbols[:start]
        attempted = []
        out = {}
        try:
            for batch in _chunks(symbols, QUOTES_BATCH):
                if not self._quotes_bucket.try_acquire():
                    self._next_quote_symbol = batch[0]
                    break
                attempted.extend(batch)
                df = self._get_af().quotes.get(symbols=batch, to_dataframe=True)
                self._next_quote_symbol = symbols[len(attempted) % len(symbols)]
                if df is None or getattr(df, "empty", True):
                    continue
                for _, row in df.iterrows():
                    q = _row_to_quote(row)
                    if q and q.get("symbol"):
                        out[q["symbol"]] = q
            missing = [s for s in attempted if s not in out]
            if missing:
                out.update(self._fallback(missing))
            self._publish_snapshot(out)
            return out
        except Exception as e:
            wait = _retry_after_ms(e)
            if wait is not None:
                self._set_backoff(wait)
                self._next_quote_symbol = batch[0]
                if out:
                    self._publish_snapshot(out)
                    return out
                raise RateLimited(str(e), retry_after_ms=wait) from e
            log.warning(f"quotes 失败, 尝试回退: {e}")
            out.update(self._fallback([s for s in attempted if s not in out]))
            self._publish_snapshot(out)
            return out

    @staticmethod
    def _publish_snapshot(out):
        """把按代码获取的快照写入 market 的盘后长 TTL 缓存，供页面显示最后行情。

        仅写快照, 不碰 1.25s 实时缓存; 任何异常都不能拖垮监控轮询。
        """
        if not out:
            return
        try:
            import market
            for sym, q in out.items():
                market.publish_quote_snapshot(sym, q)
        except Exception as e:
            log.warning(f"快照入缓存失败: {e}")

    def _fallback(self, symbols):
        if not self._fallback_quotes or not symbols:
            return {}
        try:
            raw = self._fallback_quotes(symbols, **self._fallback_kwargs)
        except Exception as e:
            log.warning(f"回退快照失败: {e}")
            return {}
        out = {}
        for sym, q in (raw or {}).items():
            if not q:
                continue
            out[sym] = {
                "symbol": sym,
                "last_price": q.get("last_price"),
                "prev_close": q.get("prev_close"),
                "open": q.get("open"),
                "high": q.get("high"),
                "low": q.get("low"),
                "volume": q.get("volume") or 0,
                "amount": q.get("amount"),
                "timestamp": q.get("timestamp"),
                "name": q.get("name"),
                # 回退源 market.fetch_quotes 输出 change_pct 已是百分数, 直接透传
                "change_pct": _to_float(q.get("change_pct")),
            }
        return out

    def instruments(self, symbols):
        """当日涨跌停价, 进程内按交易日缓存。返回 {symbol: {limit_up, limit_down, name}}。"""
        symbols = list(dict.fromkeys(s for s in symbols if s))
        now = market_hours.now()
        session_end = limit_session_end(now)
        with self._limit_lock:
            cache = self._limit_cache.get(session_end, {})
            missing = [s for s in symbols if s not in cache or cache[s][0] <= now]
            if not missing:
                return {s: cache[s][1] for s in symbols}
        try:
            af = self._get_af()
            insts = af.instruments.batch(missing) or []
        except Exception as e:
            log.warning(f"instruments.batch 失败: {e}")
            insts = []
        rows = {item["symbol"]: item for item in insts if isinstance(item, dict) and item.get("symbol")}
        with self._limit_lock:
            if session_end not in self._limit_cache:
                self._limit_cache.clear()
                self._limit_cache[session_end] = {}
            cache = self._limit_cache[session_end]
            for sym in missing:
                item = rows.get(sym, {})
                if not item and sym not in cache:
                    continue
                ext = item.get("ext") if isinstance(item.get("ext"), dict) else {}
                limits, retry_at = instrument_limits(ext, now, session_end=session_end)
                limits["name"] = first_symbol_name(sym, ext.get("name"), item.get("name"))
                previous = cache[sym][1] if sym in cache else {}
                cache[sym] = (retry_at, merge_instrument_fields(limits, previous))
            return {s: cache[s][1] for s in symbols if s in cache}

    def _depth_singles(self, af, symbols):
        if self._next_depth_symbol in symbols:
            start = symbols.index(self._next_depth_symbol)
            symbols = symbols[start:] + symbols[:start]
        next_symbols = iter(symbols[1:] + symbols[:1])

        def advance():
            self._next_depth_symbol = next(next_symbols)

        return _depth_get_items(af, symbols, self._depth_get_bucket, log_skip=True, on_attempt=advance)

    def depth(self, symbols):
        """优先原生批量。某市场明确缺少权益时，当天仅该市场回退逐只查询。"""
        if not symbols:
            return {}
        try:
            af = self._get_af()
        except Exception as e:
            log.warning("获取盘口客户端失败 (%s)", type(e).__name__)
            return {}

        today = market_hours.now().date()
        out = {}
        singles = []
        rate_error = None
        for market, batch in market_batches(symbols):
            if self._depth_denied_day.get(market) == today:
                singles.extend(batch)
                continue
            if time.monotonic() < self._depth_backoff_until["batch"]:
                continue
            try:
                out.update(_depth_native_chunk(af, batch, self._depth_batch_bucket))
            except Exception as e:
                if _depth_plan_denied(e):
                    self._depth_denied_day[market] = today
                    singles.extend(batch)
                    log.warning("%s 市场缺少批量盘口权益，当日回退逐只查询 (%s)", market, redact_message(e))
                    continue
                wait = _retry_after_ms(e)
                if wait is None:
                    log.warning("盘口请求失败 (%s, %s): %s", market, type(e).__name__, redact_message(e))
                else:
                    self._set_backoff(wait, depth="batch")
                    rate_error = e, wait
        if singles and time.monotonic() >= self._depth_backoff_until["single"]:
            try:
                out.update(self._depth_singles(af, singles))
            except Exception as e:
                wait = _retry_after_ms(e)
                if wait is None:
                    log.warning("逐只盘口失败: %s", redact_message(e))
                else:
                    self._set_backoff(wait, depth="single")
                    rate_error = e, wait
        if rate_error and not out:
            exc, wait = rate_error
            raise RateLimited(str(exc), retry_after_ms=wait) from exc
        return out

    def seed_intraday(self, symbols):
        """用当日 1m 分时补种序列。返回 {symbol: [{ts, price, volume}, ...]}。

        volume 转为当日累计 (与快照 volume 口径一致)。

        优先日内走势接口, 并**按市场分组**请求: 权限是按市场授权的, 而 intraday_batch
        是一次 HTTP 带多只 (≤100 只时单分片的异常会原样抛出), 混一只没权限的港/美股就
        会让整批 403 —— 所以不能像早先那样"一批被拒就把所有市场都标记成当日不可用"
        (那会把 A股 的日内走势偏好一起关掉)。原接口兜底同样按市场分组: 混合批一旦被
        市场权限拒, 整批都拿不到数据, 分组才能保住有权限的那部分。
        """
        symbols = list(dict.fromkeys(s for s in symbols if s))
        if not symbols:
            return {}
        try:
            af = self._get_af()
        except Exception as e:
            log.warning(f"补种取不到 AF 客户端: {e}")
            return {}
        out = {}
        missing = []
        for market, group in market_batches(symbols):
            if not af_intraday.available(group[0]):
                missing.extend(group)
                continue
            try:
                if market != "cn" and not af_limits.try_hkus_kline_token():
                    continue
                if not af_limits.shared_endpoint_budget("intraday_symbol").try_acquire():
                    missing.extend(group)
                    continue
                dfs = af.klines.intraday_batch(group, to_dataframe=True) or {}
            except Exception as e:
                if af_intraday.is_permission_error(e):
                    af_intraday.note_denied(e, group[0])   # 只关这一组所属的市场
                else:
                    log.warning(f"intraday_batch 失败 ({group[0]} 等 {len(group)} 只), "
                                f"回退 klines.batch 1m: {e}")
                missing.extend(group)
                continue
            for sym, df in dfs.items():
                samples = _df_to_samples(df)
                if samples:
                    out[sym] = samples
            missing.extend(s for s in group if s not in out)
        for market, group in market_batches(missing):
            try:
                if market != "cn" and not af_limits.try_hkus_kline_token():
                    continue
                if not af_limits.shared_endpoint_budget("kline_minute_batch").try_acquire():
                    break
                more = af.klines.batch(
                    group, period="1m", count=240, adjust="none", to_dataframe=True
                ) or {}
            except Exception as e:
                log.warning(f"klines.batch 1m 兜底失败 ({group[0]} 等 {len(group)} 只): {e}")
                continue
            for sym, df in more.items():
                samples = _df_to_samples(df)
                if samples:
                    out[sym] = samples
        return out


def _to_float(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _to_int(v):
    if v is None:
        return 0
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0


def first_symbol_name(symbol, *candidates):
    """跳过行情缺失值（含 DataFrame 的 NaN/NA）和用代码占位的名称。"""
    code = str(symbol).strip().upper()
    placeholders = (code, code.partition(".")[0])
    for value in candidates:
        if not isinstance(value, str):
            continue
        name = value.strip()
        if name and name.upper() not in placeholders:
            return name
    return None


def _row_to_quote(row):
    """把 quotes.get DataFrame 的一行转成标准 dict。timestamp 统一为 epoch 秒。"""
    try:
        data = row.to_dict() if hasattr(row, "to_dict") else dict(row)
    except Exception:
        return None
    # ext.* 列可能被 pandas 展平; 未展平时从 ext dict 取
    raw_ext = data.get("ext")
    ext = raw_ext if isinstance(raw_ext, dict) else {}

    def _ext(key):
        v = data.get(f"ext.{key}")
        return ext.get(key) if v is None else v

    name = first_symbol_name(data.get("symbol"), data.get("ext.name"), ext.get("name"), data.get("name"))
    # ext.change_pct 官方是小数 (0.01 表示 1%); 在唯一出口统一转百分数,
    # 与麦蕊 pc 口径一致, 消费方 (monitor 涨跌幅预警 / 前端) 不再区分数据源。
    change_pct = _to_float(_ext("change_pct"))
    if change_pct is not None:
        change_pct *= 100.0
    ts = data.get("timestamp")
    ts_sec = None
    if ts is not None:
        try:
            ts = float(ts)
            ts_sec = ts / 1000.0 if ts > 1e12 else ts
        except (TypeError, ValueError):
            ts_sec = None
    return {
        "symbol": data.get("symbol"),
        "last_price": _to_float(data.get("last_price")),
        "prev_close": _to_float(data.get("prev_close")),
        "open": _to_float(data.get("open")),
        "high": _to_float(data.get("high")),
        "low": _to_float(data.get("low")),
        "volume": _to_int(data.get("volume")),
        "amount": _to_float(data.get("amount")),
        "timestamp": ts_sec,
        "name": name,
        "change_pct": change_pct,  # 百分数 (官方小数已 ×100)
        "turnover_rate": _to_float(_ext("turnover_rate")),  # 官方是小数
        "vol_ratio": _to_float(_ext("vol_ratio") if _ext("vol_ratio") is not None
                                else _ext("volume_ratio")),
        "amplitude": _to_float(_ext("amplitude")),          # 官方是小数
        "change_amount": _to_float(_ext("change_amount")),
        "type": _ext("type"),
    }


def _df_to_samples(df, *, include_ohlc=False):
    if df is None or getattr(df, "empty", True):
        return []
    time_col = "trade_time" if "trade_time" in df.columns else (
        "trade_date" if "trade_date" in df.columns else None
    )
    samples = []
    cum_vol = 0
    for _, row in df.iterrows():
        price = _to_float(row.get("close") if "close" in df.columns else row.get("last_price"))
        if price is None or price <= 0:
            continue
        vol = _to_int(row.get("volume"))
        # 分时 volume 通常是当根成交量; 快照是累计。统一累加。
        cum_vol += vol
        ts = None
        if time_col:
            raw = row.get(time_col)
            ts = _parse_ts(raw)
        if ts is None:
            continue
        sample = {"ts": ts, "price": price, "volume": cum_vol}
        if include_ohlc:
            for field in ("open", "high", "low"):
                value = _to_float(row.get(field))
                if value is not None and value > 0:
                    sample[field] = value
        samples.append(sample)
    return samples


def _parse_ts(raw):
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return v / 1000.0 if v > 1e12 else v
    try:
        import pandas as pd
        from datetime import timezone, timedelta
        t = pd.to_datetime(raw, errors="coerce")
        if t is None or (hasattr(t, "value") and t.value != t.value):  # NaT
            return None
        # 交易所时间字符串 (如 trade_time) 是北京时间; naive 的 Timestamp.timestamp()
        # 按 UTC 解释会差 8 小时, 这里显式按 +8 定本地时区再取 epoch。
        if t.tz is None:
            t = t.tz_localize(timezone(timedelta(hours=8)))
        return float(t.timestamp())
    except Exception:
        return None


def needs_depth(price, stop_loss=None, limit_up=None, limit_down=None):
    """是否值得拉盘口: 距涨跌停 ≤1.5% 或距止损 ≤1%。"""
    if price is None or price <= 0:
        return False
    if stop_loss is not None and stop_loss > 0:
        if abs(price - stop_loss) / price <= DEPTH_NEAR_STOP_PCT:
            return True
        if price <= stop_loss:
            return True
    if limit_up is not None and limit_up > 0:
        if (limit_up - price) / limit_up <= DEPTH_NEAR_LIMIT_PCT:
            return True
    if limit_down is not None and limit_down > 0:
        if (price - limit_down) / limit_down <= DEPTH_NEAR_LIMIT_PCT:
            return True
    return False
