"""持仓价格监控: 自建价格序列 + 七类告警 + 到期平仓提醒 + 钉钉 推送。

双入口:
  start_background(get_af, fallback_quotes)  — visual/server.py 起 daemon 线程
  python monitor.py [--replay SYM:YYYY-MM-DD ...]  — 单跑 / 离线回放校准
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import error_notify  # noqa: E402
# 别名 notify_mod: 本模块多个函数带 `notify` 布尔参数 (是否推送), 会遮蔽同名模块
import notify as notify_mod  # noqa: E402
import feed as feed_mod  # noqa: E402
import market_hours  # noqa: E402
import quote_snapshots  # noqa: E402
import trades  # noqa: E402
from monitor_format import (  # noqa: E402
    display_price as _display_price, md_text as _md_text, public_name,
    AMBER, BLUE, GREEN, PURPLE, RED, card, field, notification_pages, paired, strong,
)

import logging  # noqa: E402

log = logging.getLogger("monitor")

# ── 判定阈值 (集中, 便于校准) ──
W_FAST = 60.0                 # 秒
W_SLOW = 180.0                # 秒
Z_DOWN = -2.5
Z_UP = 2.5
VOL_RATIO_MIN = 2.0
ASK_PRESSURE_MIN = 1.5        # 有 depth 时急跌确认
NEAR_SL_BUFFER = 0.35         # (P-SL)/(entry-SL)
NEAR_SL_PCT = 0.01            # (P-SL)/P
NEAR_TP_PCT = 0.01
NEAR_LIMIT_UP_PCT = 0.015
ETA_MINUTES = 10.0
OPEN_DROP_PCT = 0.02          # 开盘档相对开盘价
OPEN_WINDOW_END = (9, 35)     # 09:30-09:35
MONOTONE_N = 3
SIGMA_MIN_SAMPLES = 10
PRIOR_DAILY_ATR_PCT = 0.03    # 开盘 σ 先验: 3% 日波动 / √240
EPS_PRICE = 0.0051
BUFFER_SECONDS = 30 * 60
COOLDOWN_ACCEL_SEC = 30 * 60
DAILY_ONCE = frozenset({
    "breakeven_hit", "be_broken", "sl_breached", "tp_reached", "limit_up_sealed",
    "hold_exit_am", "hold_exit_pm", "risk_missing",
    "ch_stop", "ch_pending", "ch_close_1449", "ch_close_1454",
})
ACCEL_TYPES = frozenset({"accel_down", "accel_up"})
HOLD_EXIT_TYPES = frozenset({"hold_exit_am", "hold_exit_pm"})
# 去重键带 trade_id 的类型: 同一标的的多笔持仓各自提醒, 互不遮挡
PER_TRADE_TYPES = HOLD_EXIT_TYPES | {
    "risk_missing", "ch_stop", "ch_pending", "ch_close_1449", "ch_close_1454",
}
CH_MORNING_START = (9, 0)
CH_MORNING_END = (9, 15)
# 每个窗口两分钟，躲开一轮 60 秒的行情退避。当天每个窗口只提醒一次。
CH_CLOSE_SLOTS = ((14, 49, "ch_close_1449"), (14, 54, "ch_close_1454"))
CH_CATCHUP_RETRY_SEC = 300
CH_QUOTE_MAX_AGE = 120        # 尾盘预警窗口长度；跨窗口的旧报价不能触发本窗口提醒
DEPTH_QUOTE_MAX_SKEW = 30    # 五档和成交快照必须属于同一轮附近的行情
HOLD_EXIT_AM = (10, 0)         # 到期日上午提醒
HOLD_EXIT_AM_END = (11, 30)
HOLD_EXIT_PM = (14, 0)         # 到期日下午提醒
HOLD_EXIT_PM_END = (15, 0)

_CST = timezone(timedelta(hours=8))

# ── 运行时状态 ──
_buffers = {}                 # symbol -> deque[{ts, price, volume}]
_lock = threading.Lock()
_status = {
    "running": False,
    "backend": "rest",
    "last_poll": None,
    "last_poll_ts": None,
    "n_symbols": 0,
    "n_fresh_quotes": None,
    "n_missing_hfq_basis": 0,
    "last_error": None,
    "in_backoff": False,
}
_feed = None
_thread = None


def _load_env():
    if os.environ.get("AF_API_KEY"):
        return
    for env_dir in (SCRIPT_DIR, SCRIPT_DIR.parent):
        env_file = env_dir / ".env"
        if not env_file.exists():
            continue
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
        except OSError:
            pass
        break


def get_status():
    with _lock:
        return dict(_status)


def is_thread_alive():
    """监控线程是否存活(供 watchdog 自愈判断)。"""
    return _thread is not None and _thread.is_alive()


def _set_status(**kwargs):
    with _lock:
        if "last_error" in kwargs and kwargs["last_error"] is not None:
            try:
                from logger import redact_message
                kwargs["last_error"] = redact_message(kwargs["last_error"])
            except Exception:
                pass
        _status.update(kwargs)


# ── 价格序列 ──
def append_sample(symbol, ts, price, volume):
    """timestamp 没前进则跳过, 避免重复采样点。"""
    price = _positive_number(price)
    ts = _positive_number(ts)
    if price is None or ts is None:
        return False
    buf = _buffers.setdefault(symbol, deque())
    if buf and ts <= buf[-1]["ts"]:
        return False
    buf.append({"ts": ts, "price": price, "volume": int(_positive_number(volume) or 0)})
    cutoff = ts - BUFFER_SECONDS
    while buf and buf[0]["ts"] < cutoff:
        buf.popleft()
    return True


def seed_buffer(symbol, samples):
    _buffers[symbol] = deque()
    for s in samples or []:
        append_sample(symbol, s.get("ts"), s.get("price"), s.get("volume"))


def get_buffer(symbol):
    return list(_buffers.get(symbol, ()))


def clear_buffers():
    _buffers.clear()


def prune_buffers(keep):
    """丢掉已不在持仓/预警集合里的序列, 否则换过的标的会一直留在进程里。"""
    keep = set(keep or ())
    for sym in [s for s in _buffers if s not in keep]:
        _buffers.pop(sym, None)


def _price_at(samples, target_ts):
    """不晚于 target_ts 的最近一根; 没有则 None。"""
    hit = None
    for s in samples:
        if s["ts"] <= target_ts:
            hit = s
        else:
            break
    return hit


def compute_metrics(samples, now_ts=None, session_elapsed_min=None, open_price=None):
    """按秒窗口算速度/加速度/z/量比。samples 已按 ts 升序。"""
    if not samples:
        return None
    now_ts = float(now_ts if now_ts is not None else samples[-1]["ts"])
    last = samples[-1]
    p = last["price"]
    if p <= 0:
        return None

    def _ret(window):
        ref = _price_at(samples, now_ts - window)
        if ref is None or ref["price"] <= 0:
            return None
        # 窗口实际跨度太短则不作数
        dt = now_ts - ref["ts"]
        if dt < window * 0.5:
            return None
        return (p - ref["price"]) / ref["price"]

    v60 = _ret(W_FAST)
    v180 = _ret(W_SLOW)
    v60_pm = (v60 * 60.0 / W_FAST) if v60 is not None else None
    v180_pm = (v180 * 60.0 / W_SLOW) if v180 is not None else None
    accel = None
    if v60_pm is not None and v180_pm is not None:
        accel = v60_pm - v180_pm

    # 1 分钟收益序列 → σ
    rets = []
    for i in range(1, len(samples)):
        dt = samples[i]["ts"] - samples[i - 1]["ts"]
        if dt <= 0 or samples[i - 1]["price"] <= 0:
            continue
        r = (samples[i]["price"] - samples[i - 1]["price"]) / samples[i - 1]["price"]
        # 归一到 60s
        r60 = r * (60.0 / dt) if dt > 0 else r
        rets.append(r60)
    if len(rets) >= SIGMA_MIN_SAMPLES:
        mean = sum(rets) / len(rets)
        var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
        sigma = math.sqrt(var) if var > 0 else PRIOR_DAILY_ATR_PCT / math.sqrt(240)
    else:
        sigma = PRIOR_DAILY_ATR_PCT / math.sqrt(240)
    z = (v60 / sigma) if (v60 is not None and sigma > 0) else None

    vol_ratio = None
    if len(samples) >= 2 and session_elapsed_min and session_elapsed_min > 1:
        dt_min = max((now_ts - samples[0]["ts"]) / 60.0, 1.0)
        # 近 60s 增量 vs 全日平均分钟量
        ref = _price_at(samples, now_ts - 60.0) or samples[0]
        dvol = max(0, last["volume"] - ref["volume"])
        dt = max((now_ts - ref["ts"]) / 60.0, 1.0 / 60.0)
        cur_vpm = dvol / dt
        total_vol = last["volume"]
        avg_vpm = total_vol / max(session_elapsed_min, 1.0)
        if avg_vpm > 0:
            vol_ratio = cur_vpm / avg_vpm

    monotone_down = False
    monotone_up = False
    if len(samples) >= MONOTONE_N:
        tail = samples[-MONOTONE_N:]
        monotone_down = all(tail[i]["price"] < tail[i - 1]["price"] for i in range(1, len(tail)))
        monotone_up = all(tail[i]["price"] > tail[i - 1]["price"] for i in range(1, len(tail)))

    vs_open = None
    if open_price and open_price > 0:
        vs_open = (p - open_price) / open_price

    # 每分钟跌/涨幅 (用 60s 窗口, 供 eta)
    vpm_abs = abs(v60_pm) if v60_pm is not None else None

    return {
        "price": p,
        "ts": now_ts,
        "v60": v60,
        "v180": v180,
        "v60_pm": v60_pm,
        "v180_pm": v180_pm,
        "a": accel,
        "z": z,
        "sigma": sigma,
        "vol_ratio": vol_ratio,
        "monotone_down": monotone_down,
        "monotone_up": monotone_up,
        "vs_open": vs_open,
        "vpm_abs": vpm_abs,
        "prev_price": samples[-2]["price"] if len(samples) >= 2 else None,
    }


def _in_open_window(now_dt):
    t = now_dt.hour * 60 + now_dt.minute
    return (9 * 60 + 30) <= t <= (OPEN_WINDOW_END[0] * 60 + OPEN_WINDOW_END[1])


def _book_number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _book_levels(depth, field, count):
    levels = depth.get(field) if isinstance(depth, dict) else None
    if not isinstance(levels, (list, tuple)) or len(levels) < count:
        return None
    values = tuple(_book_number(v) for v in levels[:count])
    return values if None not in values else None


def _ask_pressure(depth):
    """五档必须两侧齐全。显式的零量可用，未知档位不视为零。"""
    asks = _book_levels(depth, "ask_volumes", 5)
    bids = _book_levels(depth, "bid_volumes", 5)
    if asks is None or bids is None:
        return None
    ask_total, bid_total = sum(asks), sum(bids)
    if not math.isfinite(ask_total) or not math.isfinite(bid_total):
        return None
    if bid_total == 0:
        return 99.0 if ask_total else None
    ratio = ask_total / bid_total
    return ratio if math.isfinite(ratio) else None


def _sealed_limit_up(depth, price, limit_up):
    if not limit_up or not isinstance(depth, dict):
        return False
    # ETF 等标的可能报到厘。仅容许二进制浮点尾差，不按「分」取整或放宽一档。
    tolerance = 4 * math.ulp(limit_up)
    if not math.isclose(price, limit_up, rel_tol=0.0, abs_tol=tolerance):
        return False
    asks = _book_levels(depth, "ask_volumes", 1)
    bids = _book_levels(depth, "bid_volumes", 1)
    if asks != (0,) or bids is None or bids[0] <= 0:
        return False
    if "bid_prices" not in depth:
        return True
    best = _book_levels(depth, "bid_prices", 1)
    return best is not None and math.isclose(best[0], limit_up, rel_tol=0.0, abs_tol=tolerance)


def _fmt_pct(x):
    if x is None:
        return "—"
    return f"{x * 100:+.2f}%"


def chandelier_position(position) -> bool:
    """吊灯提醒只覆盖填了 N 的持仓。模型后改成吊灯、旧仓没有 N 的，仍走原来的止盈止损。"""
    if not position or position.get("exit_mode") != "chandelier":
        return False
    try:
        return float(position.get("atr_n") or 0) > 0
    except (TypeError, ValueError):
        return False


def _chandelier_today(position, today):
    """早盘补算期间沿用最近一次保护线，持有日到期只取当天结果。"""
    fresh = position.get("ch_asof") == today
    usable = position.get("ch_asof") and position["ch_asof"] <= today
    if usable and position.get("ch_stop"):
        stop = float(position["ch_stop"])
        armed = bool(position.get("ch_armed"))
    else:
        stop = position.get("stop_loss")
        stop = float(stop) if stop else None
        armed = False
    close = float(position["ch_close"]) if usable and position.get("ch_close") else None
    reason = position.get("ch_reason") if usable else None
    expire = bool(position.get("ch_expire")) if fresh else False
    return stop, armed, close, reason, expire


_ch_raw_closes = {}
_ch_raw_close_day = None


def _closed_raw_price(symbol, previous, today):
    """早盘快照缺失时核对昨日实际收盘。仅此回退路径需要取数，失败按补算间隔重试。"""
    import market

    global _ch_raw_close_day
    if _ch_raw_close_day != today:
        _ch_raw_closes.clear()
        _ch_raw_close_day = today
    key = symbol, previous
    cached, retry = _ch_raw_closes.get(key, (None, 0))
    if cached or time.monotonic() < retry:
        return cached
    try:
        bar = market.get_daily_bars(symbol, [previous]).get(previous) or {}
        close = _positive_number(bar.get("close")) if bar.get("date") == previous else None
    except Exception as exc:
        log.warning("吊灯缺少可核对的昨日收盘 %s %s: %s", symbol, previous, exc)
        close = None
    _ch_raw_closes[key] = close, time.monotonic() + CH_CATCHUP_RETRY_SEC
    return close


def align_chandelier_quote(position, quote, today, persist=True):
    """用今日行情的除权昨收校准盘前历史价格口径。交易所昨收与历史末收须为同一日。"""
    asof = position.get("ch_asof")
    if position.get("entry_date", "") >= today or position.get("ch_pending"):
        return position
    prev_close = _positive_number(quote.get("prev_close"))
    if asof != today:
        # 分批加仓的账面均价立即变化，不能用它或更早的线倒查今天的最低价。
        if position.get("type") == "batch" and position.get("batch_basis_key"):
            return None
        # 补算失败并不撤回保本。只在两日价格单位能核实时沿用旧线；
        # 不把暂用的线写成当天完整快照，以便行情恢复后重算真正的今日线。
        previous = market_hours.last_trading_day(datetime.fromisoformat(today) - timedelta(days=1))
        previous = previous.date().isoformat() if previous else None
        if not prev_close or not previous:
            return None
        if asof:
            if asof != previous or not position.get("ch_basis_verified"):
                return None
        elif position.get("entry_date") != previous:
            return None
        raw_close = _closed_raw_price(position["symbol"], previous, today)
        if not raw_close:
            return None
        ratio = prev_close / raw_close
        return {**position, **{key: position[key] * ratio for key in ("ch_stop", "ch_close", "stop_loss")
                               if position.get(key) is not None}}
    if position.get("ch_basis_verified"):
        return position
    reference = _positive_number(position.get("ch_reference_close"))
    if not (reference and prev_close):
        # 盘后调用方可用双口径日 K 重建。盘中等待带昨收的快照。
        return None
    ratio = prev_close / reference
    levels = {
        "stop": position["ch_stop"] * ratio,
        "armed": bool(position.get("ch_armed")),
        "close": position["ch_close"] * ratio,
        "reason": position["ch_reason"], "held": position["ch_held"],
        "expire": bool(position.get("ch_expire")),
        "reference_close": prev_close, "basis_verified": True,
        "entry_scale": position["ch_entry_scale"] * ratio,
        "basis_entry": (position["ch_basis_entry"] * ratio
                        if position.get("ch_basis_entry") is not None else None),
    }
    if persist and not trades.save_chandelier_snapshot(position["id"], today, levels, expected=position):
        return None
    return {**position, **{f"ch_{key}": value for key, value in levels.items()}}


def _positive_number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def chandelier_quote_metrics(q, now_dt):
    """只用本轮有成交的交易所快照；盘中止损不依赖采样缓存。"""
    price = _positive_number(q.get("last_price"))
    ts = _positive_number(q.get("timestamp"))
    if not price or not ts or not _positive_number(q.get("volume")):
        return None
    now_ts = now_dt.replace(tzinfo=_CST).timestamp()
    if not 0 <= now_ts - ts <= CH_QUOTE_MAX_AGE:
        return None
    return {
        "price": price,
        "open": _positive_number(q.get("open")),
        "high": _positive_number(q.get("high")),
        "low": _positive_number(q.get("low")),
        "prev_close": _positive_number(q.get("prev_close")),
    }


def chandelier_locked(metrics, limits=None, symbol=""):
    """当天高、低、现价均在跌停价则封板。缺官方限价时与海龟日线回放口径一致。"""
    down = _positive_number((limits or {}).get("limit_down"))
    if down is None:
        import chandelier

        prev = _positive_number(metrics.get("prev_close"))
        if prev is None:
            return False
        down = round(prev * (0.80 if chandelier.gem_board(symbol) else 0.90), 2)
    price = _positive_number(metrics.get("price"))
    if price is None or abs(price - down) >= EPS_PRICE:
        return False
    # 行情源缺高低价时，跌停价上已有的最新成交不足以证明开板。
    return all(abs((_positive_number(metrics.get(k)) or price) - down) < EPS_PRICE
               for k in ("open", "high", "low"))


def with_symbol_name(row, quotes=None, *, key="name"):
    """为监控卡片和站内记录补标的名，不改动持仓、预警规则或画线。"""
    symbol = row.get("symbol") or ""
    quote = (quotes or {}).get(symbol) or {}
    name = feed_mod.first_symbol_name(symbol, public_name(row.get(key)), public_name(quote.get("name")))
    if symbol and not name:
        try:
            import market
            name = feed_mod.first_symbol_name(symbol, public_name(market._lookup_name(symbol)))
        except Exception as exc:
            # 名称缺失不应阻断本条或同批其他已触发的通知。
            log.warning("补全监控标的名称失败 %s (%s)", symbol, type(exc).__name__)
    return {**row, key: name or symbol}


def _notify_monitor(title, markdown, now_dt=None, *, has_intro=False):
    """同一轮监控先排好各页，再依次交给异步钉钉队列。"""
    if now_dt:
        title += f" {now_dt:%Y-%m-%d %H:%M}"
    for subject, page in notification_pages(title, markdown, has_intro=has_intro):
        notify_mod.notify(subject, page, format="action_card")


def _monitor_alert(kind, price, summary, *lines, **extra):
    """把事件结论和触发依据一起留在站内，推送单独突出结论及价格。"""
    return {"alert_type": kind, "price": price, "summary": summary,
            "detail": " ｜ ".join([summary, *lines]).replace("**", ""),
            "highlight": "  \n".join(lines), **extra}


def _evaluate_chandelier_stop(position, metrics, now_dt, limits=None, *, price_label="现价"):
    """T+1 起按日内最低价判硬止损。一字跌停先记原因，开板再提醒。"""
    p = _positive_number(metrics.get("price"))
    today = now_dt.strftime("%Y-%m-%d")
    if p is None or (position.get("entry_date") or "")[:10] >= today:
        return []
    if "volume" in metrics and not _positive_number(metrics["volume"]):
        return []
    pending = position.get("ch_pending")
    if pending:
        if (position.get("ch_pending_day") or "") > today:
            return []
        if chandelier_locked(metrics, limits, position["symbol"]):
            return []
        return [_monitor_alert("ch_stop", p, "已开板，原退出信号仍有效",
                          f"原触发条件 **{_md_text(pending)}**", f"{price_label} **{_display_price(p)}**",
                          card_lines=[field(price_label, _display_price(p), BLUE),
                                      field("原触发条件", _md_text(pending))])]
    stop, armed, _close, _reason, _expire = _chandelier_today(position, today)
    if not stop or stop <= 0:
        return []
    opened = _positive_number(metrics.get("open"))
    low = _positive_number(metrics.get("low"))
    if min(p, opened or p, low or p) > stop:
        return []
    name = "保本止损" if armed else "初始止损"
    reason = f"{name}线 {_display_price(stop)}"
    if chandelier_locked(metrics, limits, position["symbol"]):
        return [_monitor_alert("ch_pending", p, f"{name}已触发，待开板",
                          f"一字跌停 **{_display_price(p)}** ≤ 止损线 **{_display_price(stop)}**",
                          "封板期间等待开板提醒。", pending_reason=reason,
                          card_summary="已触发退出，等待开板",
                          card_lines=[field("一字跌停价", _display_price(p), BLUE),
                                      field(f"≤ {name}线", _display_price(stop), GREEN)])]
    basis, hit = price_label, p
    if opened and opened <= stop:
        basis, hit = ("跳空开盘价" if opened < stop else "开盘价"), opened
    elif low and low < p:
        basis, hit = "盘中最低价", low
    lines = [f"{basis} **{_display_price(hit)}** ≤ 止损线 **{_display_price(stop)}**"]
    if basis != price_label:
        lines.append(f"{price_label} **{_display_price(p)}**" +
                     (" ｜ 已回升，止损信号仍有效" if p > stop else ""))
    checks = [field(basis, _display_price(hit), BLUE), field("≤ 止损线", _display_price(stop), GREEN)]
    if basis != price_label:
        checks.append(field(price_label, _display_price(p), BLUE))
        if p > stop:
            checks.append(strong("价格已回升，止损信号仍有效", AMBER))
    return [_monitor_alert("ch_stop", p, f"{name}已触发", *lines, card_lines=checks)]


def chandelier_close_slot(now_dt):
    """14:49–14:50 与 14:54–14:55。每个窗口当天只看一次。"""
    t = now_dt.hour * 60 + now_dt.minute
    for hour, minute, name in CH_CLOSE_SLOTS:
        start = hour * 60 + minute
        if start <= t <= start + 1:
            return name
    return None


def _chandelier_close_hit(position, price, today):
    """返回主因、命中的收盘线和当日到期标记。跌破收盘线仍优先于到期。"""
    if not chandelier_position(position) or (position.get("entry_date") or "")[:10] >= today:
        return None
    stop, _armed, close, reason, expire = _chandelier_today(position, today)
    if close is not None and stop is not None and close > stop and price < close:
        return f"低于收盘线 {_display_price(close)}（{reason}）", close, expire
    if expire:
        return f"持有 {position['ch_held']} 日到期", None, expire
    return None


def _close_checks(position, price, close, *, expire, final=False):
    """仅在收盘条件已命中时显示依据。收盘线严格小于，硬止损包含等号。"""
    label = "收盘价" if final else "现价"
    checks = [field(label, _display_price(price), BLUE)]
    if close is not None:
        checks.extend([field("＜ 收盘线", _display_price(close), BLUE),
                       field("主导防线", _md_text(position.get("ch_reason")) or "收盘线")])
    if expire:
        checks.append(field("持仓到期", f"{position['ch_held']} 日", PURPLE))
        if close is not None and not final:
            checks.append(strong("收盘价回升仍需确认到期退出", AMBER))
    return checks


def evaluate_chandelier_close(position, price, now_dt):
    """尾盘两次独立预警；此时的价格只能作为待确认信号。"""
    slot = chandelier_close_slot(now_dt)
    if not slot or price is None:
        return []
    hit = _chandelier_close_hit(position, price, now_dt.date().isoformat())
    if not hit:
        return []
    reason, line, expire = hit
    return [_monitor_alert(slot, price, "尾盘预警，尚未确认退出",
                      f"现价 **{_display_price(price)}** ｜ **{reason}**", "待最终收盘价确认。",
                      card_summary="尾盘预警，等待收盘确认", close_line_hit=line is not None,
                      card_lines=_close_checks(position, price, line, expire=expire))]


def evaluate_chandelier_final(position, bar, had_preview=False):
    """只接受同日已完结的有量日 K，按硬止损、收盘线、到期的顺序判定。"""
    day = position["ch_asof"]
    if bar.get("date") != day or not chandelier_position(position) or position["entry_date"] >= day:
        return []
    if not _valid_final_prices(bar) or bar["volume"] <= 0:
        return []
    close = bar["close"]
    reference = position.get("ch_reference_close") if position.get("ch_basis_verified") else None
    metrics = {**bar, "price": close,
               "prev_close": bar.get("prev_close") or reference or bar.get("prior_raw_close")}
    when = datetime.fromisoformat(day).replace(hour=15)
    limits = {"limit_down": bar.get("limit_down")}
    hard_stop = _evaluate_chandelier_stop(position, metrics, when, limits=limits, price_label="收盘价")
    if hard_stop:
        for alert in hard_stop:
            alert["detail"] = f"{day} 日K核对 ｜ {alert['detail']}"
            alert["highlight"] = f"{day} 日K核对  \n" + alert["highlight"]
            alert["card_lines"].insert(0, f"{day} 日 K 核对")
        return hard_stop
    if position.get("ch_pending"):
        return []
    hit = _chandelier_close_hit(position, close, day)
    if hit:
        reason, line, expire = hit
        basis = f"{day} 收盘价 **{_display_price(close)}**"
        checks = [f"{day} 日 K 核对", *_close_checks(position, close, line, expire=expire, final=True)]
        if chandelier_locked(metrics, limits, position["symbol"]):
            return [_monitor_alert("ch_pending", close, "收盘确认退出，待开板",
                              basis, f"**{reason}** ｜ 一字跌停封板", pending_reason=reason,
                              card_summary="已触发退出，等待开板", card_lines=checks + ["一字跌停封板"])]
        return [_monitor_alert("ch_close_final", close, "收盘确认退出", basis, f"触发条件 **{reason}**",
                          card_summary="持仓到期，确认退出" if line is None else "收盘确认退出",
                          card_lines=checks)]
    if had_preview:
        line = position.get("ch_close")
        comparison = f" ≥ 收盘线 **{_display_price(line)}**" if line is not None else ""
        checks = [f"{day} 日 K 核对", field("收盘价", _display_price(close), BLUE)]
        if line is not None:
            checks.extend([field("≥ 收盘线", _display_price(line), BLUE),
                           field("主导防线", _md_text(position.get("ch_reason")) or "收盘线")])
        return [_monitor_alert("ch_close_clear", close, "尾盘预警解除，未触发退出",
                          f"{day} 收盘价 **{_display_price(close)}**{comparison}", card_lines=checks)]
    return []


def _valid_final_prices(bar):
    values = [bar.get(k) for k in ("open", "high", "low", "close", "volume")]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
        return False
    opened, high, low, close, volume = values
    return 0 < low <= min(opened, close) <= max(opened, close) <= high and volume >= 0


def check_chandelier_final(now_dt=None, fetch_bars=None, notify=True):
    import market

    now_dt = now_dt or market_hours.now()
    through = now_dt.date() if now_dt.hour >= 15 else now_dt.date() - timedelta(days=1)
    session = market_hours.last_trading_day(through)
    if session is None:
        return []
    by_day = defaultdict(list)
    for pos in trades.due_chandelier_closes(session.date().isoformat()):
        if pos["resolved"] or (pos.get("ch_pending_day") or "") > pos["ch_asof"]:
            trades.finish_chandelier_check(pos)
        else:
            by_day[pos["ch_asof"]].append(pos)
    fired = []
    for day, positions in by_day.items():
        bars = (fetch_bars or market.get_final_daily_bars)(
            list(dict.fromkeys(p["symbol"] for p in positions)), day)
        for pos in positions:
            bar = bars.get(pos["symbol"])
            if not bar or bar.get("date") != day:
                continue  # 日 K 尚未发布，下一轮重试
            if bar.get("volume") == 0:
                trades.finish_chandelier_check(pos)
                continue
            if not _valid_final_prices(bar):
                continue
            pos = align_chandelier_quote(pos, bar, day, persist=False) or pos
            if not pos.get("ch_basis_verified"):
                try:
                    levels = chandelier_levels_for_day(pos, day)
                except Exception as exc:
                    log.warning("吊灯收盘价位尚未就绪 %s %s: %s", pos["symbol"], day, exc)
                    continue
                if not levels.get("basis_verified"):
                    continue
                pos = {**pos, **{"ch_" + k: v for k, v in levels.items()}}
            alerts = evaluate_chandelier_final(pos, bar, pos["had_preview"])
            if not alerts:
                trades.finish_chandelier_check(pos)
                continue
            for alert in alerts:
                if trades.record_chandelier_alert(pos, day, alert):
                    fired.append({"username": pos["username"], "position": pos, "alert": alert})
    if fired and notify:
        heading = _alert_title(fired, "吊灯收盘核对")
        _notify_monitor(heading, _build_message(fired, now_dt, heading=heading), now_dt)
    return fired


def _chandelier_stop_already(position, today):
    last = trades.last_monitor_alert(
        position["user_id"], position["symbol"], "ch_stop", trade_id=position["id"],
    )
    return bool(last and last.get("trade_date") == today)


_ALERT_SUMMARY = {
    "sl_breached": "止损触发", "tp_reached": "止盈触发",
    "breakeven_hit": "上穿保本线", "be_broken": "回落触及保本线",
    "limit_up_sealed": "涨停封板", "accel_down": "急跌预警", "accel_up": "急涨预警",
}


def _eta_hint(target, minutes):
    duration = "不到 1 分钟" if minutes < 1 else f"约 {minutes:.0f} 分钟"
    return f"按当前速度{duration}触及{target}"


def _price_hits(position, price):
    stop, target = position.get("stop_loss"), position.get("take_profit")
    return (stop is not None and stop > 0 and price <= stop,
            target is not None and target > 0 and price >= target)


def evaluate_alerts(position, metrics, limits=None, depth=None, now_dt=None, *, price_only=False):
    """纯函数。detail 是站内纯文本，highlight 是通知中的重点与行情。"""
    if not metrics:
        return []
    now_dt = now_dt or market_hours.now()
    p = metrics["price"]
    sl = position.get("stop_loss")
    tp = position.get("take_profit")
    be = position.get("breakeven")
    entry = position.get("entry_price")
    if chandelier_position(position):
        return _evaluate_chandelier_stop(position, metrics, now_dt, limits)
    limit_up = _book_number((limits or {}).get("limit_up"))
    pressure = _ask_pressure(depth)
    out = []

    def add(atype, *fields, summary=None):
        summary = summary or _ALERT_SUMMARY[atype]
        values = [f"现价 **{_display_price(p)}**", *fields]
        lines = [" ｜ ".join(values[i:i + 2]) for i in range(0, len(values), 2)]
        ratio = f"{metrics['vol_ratio']:.1f}" if metrics.get("vol_ratio") is not None else "—"
        lines.append(f"近 1 分钟涨跌幅 {_fmt_pct(metrics.get('v60'))} ｜ 量比 {ratio}")
        if pressure is not None:
            # 买量为零时 99 仅用于内部判定，不是实际比值。
            no_bids = pressure == 99 and not any(_book_levels(depth, "bid_volumes", 5))
            lines.append("五档买量为零" if no_bids else f"五档卖买量比 {pressure:.1f}")
        # 推送共用一次实时行情，每条告警保留独立的条件和距离。站内仍逐条落库。
        quote = [field("现价", _display_price(p), BLUE),
                 *paired(field("近 1 分钟涨跌幅", _fmt_pct(metrics.get("v60"))), field("量比", ratio))]
        if pressure is not None:
            quote.append("五档买量为零" if no_bids else field("五档卖买量比", f"{pressure:.1f}"))
        out.append(_monitor_alert(atype, p, summary, *lines, quote_lines=quote, card_lines=fields))

    # 1) 止损击穿
    hit_stop, hit_target = _price_hits(position, p)
    if hit_stop:
        add("sl_breached", f"止损价 **{_display_price(sl)}**")

    # 2) 止盈达成
    if hit_target:
        add("tp_reached", f"止盈价 **{_display_price(tp)}**")

    if price_only:
        # 两次定时采样之间只查现价阈值，不用高频报价改变保本穿越、加速度和盘口口径。
        return out

    # 3) 保本上穿
    if be is not None and be > 0:
        prev = metrics.get("prev_price")
        if prev is not None and prev < be <= p:
            add("breakeven_hit", f"保本价 **{_display_price(be)}**")

    # 3b) 跌破/跌回保本 (价格从上方到达保本价; 全天在保本下方的跳空低开不触发)
    if be is not None and be > 0:
        prev = metrics.get("prev_price")
        if prev is not None and p <= be < prev:
            add("be_broken", f"保本价 **{_display_price(be)}**",
                summary="跌破保本线" if p < be else "回落触及保本线")

    # 4) 涨停封板：官方板价上有买一，卖一量为零。
    if _sealed_limit_up(depth, p, limit_up):
        add("limit_up_sealed", f"涨停价 **{_display_price(limit_up)}**", "卖一量为零")

    # 5) 加速接近止损
    if sl is not None and sl > 0 and p > sl:
        near = False
        if entry and entry > sl:
            buf = (p - sl) / (entry - sl)
            if buf <= NEAR_SL_BUFFER:
                near = True
        if (p - sl) / p <= NEAR_SL_PCT:
            near = True
        vpm = metrics.get("vpm_abs") or 0
        eta = ((p - sl) / p / vpm / 60.0 * 60.0) if vpm else None
        # eta: (P-SL) / |每分钟绝对跌幅|
        # 每分钟绝对跌幅 = p * |v60_pm|
        drop_per_min = p * abs(metrics["v60_pm"]) if metrics.get("v60_pm") else None
        eta_min = (p - sl) / drop_per_min if drop_per_min and drop_per_min > 0 else None
        accelerating = (
            metrics.get("z") is not None and metrics["z"] <= Z_DOWN
            and metrics.get("a") is not None and metrics["a"] < 0
        )
        vol_ok = metrics.get("vol_ratio") is None or metrics["vol_ratio"] >= VOL_RATIO_MIN
        pressure_ok = pressure is None or pressure >= ASK_PRESSURE_MIN
        open_special = (
            _in_open_window(now_dt)
            and metrics.get("vs_open") is not None
            and metrics["vs_open"] <= -OPEN_DROP_PCT
            and metrics.get("monotone_down")
        )
        eta_ok = eta_min is not None and eta_min <= ETA_MINUTES
        if near and (open_special or (accelerating and vol_ok and pressure_ok and eta_ok)):
            why = "开盘急跌" if open_special else "加速下跌"
            parts = [f"止损价 **{_display_price(sl)}**", f"距止损 **{_display_price(p - sl)} 元**"]
            limit_down = _book_number((limits or {}).get("limit_down"))
            if limit_down and sl < limit_down:
                parts.append("止损价低于今日跌停价")
            elif eta_min is not None and metrics["v60_pm"] < 0:
                parts.append(_eta_hint("止损", eta_min))
            add("accel_down", *parts, summary=f"{why}预警")

    # 6) 加速接近止盈 / 快涨停
    near_up = False
    if limit_up and limit_up > 0 and (limit_up - p) / limit_up <= NEAR_LIMIT_UP_PCT:
        near_up = True
    if tp is not None and tp > 0 and p < tp and (tp - p) / tp <= NEAR_TP_PCT:
        near_up = True
    rise_per_min = p * abs(metrics["v60_pm"]) if metrics.get("v60_pm") else None
    eta_tp = None
    if tp and tp > p and rise_per_min and rise_per_min > 0:
        eta_tp = (tp - p) / rise_per_min
        if eta_tp <= ETA_MINUTES:
            near_up = True
    accelerating_up = (
        metrics.get("z") is not None and metrics["z"] >= Z_UP
        and metrics.get("a") is not None and metrics["a"] > 0
    )
    vol_ok_up = metrics.get("vol_ratio") is None or metrics["vol_ratio"] >= VOL_RATIO_MIN
    open_up = (
        _in_open_window(now_dt)
        and metrics.get("vs_open") is not None
        and metrics["vs_open"] >= OPEN_DROP_PCT
        and metrics.get("monotone_up")
    )
    if near_up and (open_up or (accelerating_up and vol_ok_up)):
        why = "开盘急涨" if open_up else "加速上涨"
        parts = []
        if tp:
            parts.append(f"止盈价 **{_display_price(tp)}**")
        if limit_up:
            parts.append(f"涨停价 **{_display_price(limit_up)}**")
            if p < limit_up:
                parts.append(f"距涨停 **{_display_price(limit_up - p)} 元**")
        if tp and limit_up and tp > limit_up:
            parts.append("止盈价高于今日涨停价")
        elif eta_tp is not None and metrics["v60_pm"] > 0:
            parts.append(_eta_hint("止盈", eta_tp))
        add("accel_up", *parts, summary=f"{why}预警")

    return out


def _clock_mins(dt):
    return dt.hour * 60 + dt.minute


def evaluate_hold_exit(pos, now_dt=None):
    """到期日 10:00-11:30 发 hold_exit_am, 14:00-15:00 发 hold_exit_pm; 非到期日空列表。

    pos 需 hold_days 与 hold_anchor_date (或已算好的 hold_end_date)。
    """
    now_dt = now_dt or market_hours.now()
    hold_days = pos.get("hold_days")
    if not hold_days:
        return []
    end = pos.get("hold_end_date")
    if not end:
        anchor = pos.get("hold_anchor_date") or pos.get("entry_date")
        if not anchor:
            return []
        end = market_hours.nth_trading_day(anchor, int(hold_days))
    today = now_dt.strftime("%Y-%m-%d")
    if not end or today != end:
        return []
    t = _clock_mins(now_dt)
    am_lo = HOLD_EXIT_AM[0] * 60 + HOLD_EXIT_AM[1]
    am_hi = HOLD_EXIT_AM_END[0] * 60 + HOLD_EXIT_AM_END[1]
    pm_lo = HOLD_EXIT_PM[0] * 60 + HOLD_EXIT_PM[1]
    pm_hi = HOLD_EXIT_PM_END[0] * 60 + HOLD_EXIT_PM_END[1]
    if am_lo <= t <= am_hi:
        slot, when = "hold_exit_am", "上午10:00"
    elif pm_lo <= t <= pm_hi:
        slot, when = "hold_exit_pm", "下午14:00"
    else:
        return []
    model = (pos.get("model_name") or "").strip()
    anchor = pos.get("hold_anchor_date") or pos.get("entry_date") or ""
    days = f"{int(hold_days)} 个交易日"
    detail = f"{when} 提醒 ｜ {model + ' ' if model else ''}推荐持仓 {days}，今日到期 ｜ 起算 {anchor}"
    fields = [f"持仓周期 **{days}** ｜ 起算 {_md_text(anchor) or '—'}"]
    if model:
        fields.append(f"模型 {_md_text(model)}")
    checks = [field("到期日期", _md_text(end), AMBER), field("推荐持仓", days, PURPLE),
              field("起算日期", _md_text(anchor) or "—")]
    if model:
        checks.append(field("模型", _md_text(model)))
    return [{"alert_type": slot, "price": None, "detail": detail, "summary": "今日到期",
             "highlight": "  \n".join(fields), "card_lines": checks}]


_UNSET = object()


def should_fire(user_id, symbol, alert_type, now_dt=None, last=_UNSET, trade_id=None):
    """节流: 每日一次 / 30 分钟冷却。last 可注入便于单测; 显式 None 表示无历史。

    hold_exit_* 与 risk_missing 按 (user, symbol, type, trade_id) 去重, 避免同股
    两笔持仓互相挡住。
    """
    now_dt = now_dt or market_hours.now()
    today = now_dt.strftime("%Y-%m-%d")
    if last is _UNSET:
        last = trades.last_monitor_alert(
            user_id, symbol, alert_type,
            trade_id=trade_id if alert_type in PER_TRADE_TYPES else None,
        )
    if last is None:
        return True
    if alert_type in DAILY_ONCE:
        return last.get("trade_date") != today
    if alert_type in ACCEL_TYPES:
        try:
            fired = datetime.fromisoformat(last["fired_at"])
        except (TypeError, ValueError):
            return True
        return (now_dt - fired).total_seconds() >= COOLDOWN_ACCEL_SEC
    return True


def _alert_title(fired, default="持仓监控"):
    """优先标明本轮的止损和退出信号，每笔的具体状态在正文列出。"""
    kinds = {item["alert"]["alert_type"] for item in fired}
    if not kinds:
        return default
    if "sl_breached" in kinds:
        return default + " · 止损触发"
    if kinds <= {"ch_close_1449", "ch_close_1454"}:
        return default + " · 尾盘预警"
    if kinds <= ACCEL_TYPES | {"ch_close_1449", "ch_close_1454"}:
        return default + " · 盘中预警"
    if kinds == {"ch_close_clear"}:
        return default + " · 预警解除"
    if kinds == {"ch_pending"}:
        return default + " · 已触发退出，待开板"
    if kinds == {"ch_close_final"}:
        return default + " · 确认退出"
    if kinds == {"ch_stop"}:
        labels = {item["alert"].get("summary") for item in fired}
        if len(labels) == 1 and None not in labels:
            return default + " · " + _md_text(labels.pop())
    if kinds & {"ch_stop", "ch_pending", "ch_close_final"}:
        return default + " · 退出信号"
    if len(kinds) == 1 and kinds <= _ALERT_SUMMARY.keys():
        return default + " · " + _ALERT_SUMMARY[next(iter(kinds))]
    return default + " · 多项提醒"


_SIGNAL_ORDER = {
    "ch_stop": 0, "ch_pending": 0, "sl_breached": 0, "ch_close_final": 0,
    "tp_reached": 1, "breakeven_hit": 2, "be_broken": 2, "limit_up_sealed": 3,
}
_SIGNAL_COLORS = {
    "ch_stop": GREEN, "ch_close_final": GREEN, "ch_pending": GREEN, "sl_breached": GREEN,
    "tp_reached": RED, "limit_up_sealed": RED, "ch_close_clear": None,
}


def _position_lines(items):
    lines = []
    quote = None
    for item in items:
        a = item["alert"]
        kind = a["alert_type"]
        color = _SIGNAL_COLORS.get(kind, AMBER)
        summary = a.get("card_summary") or a.get("summary") or _ALERT_SUMMARY.get(kind, "持仓提示")
        if lines:
            lines.append("")
        lines.append(strong(_md_text(summary), color))
        if a.get("quote_lines") and quote is None:
            quote = a["quote_lines"]
            lines.append(quote[0])
        lines.extend(a.get("card_lines") or [a.get("highlight") or _md_text(a.get("detail"))])
        if item.get("confirmed_levels"):
            import chandelier
            lines.extend(["", *chandelier.level_lines(
                item["confirmed_levels"], merged_with=kind, close_line_shown=a.get("close_line_hit", False),
            )])
    if quote:
        lines.extend(["", *quote[1:]])
    return lines


def _build_message(fired, now_dt, *, heading=None, intro=None, quotes=None):
    """同一账户、同一持仓、同一核对日合并。没有持仓 ID 时不能凭代码猜测。"""
    accounts = defaultdict(lambda: defaultdict(list))
    for index, item in enumerate(fired):
        pos = item["position"]
        user = pos.get("username") or item.get("username") or ""
        if not pos.get("username") and user == str(pos.get("user_id")):
            user = ""  # 数据库 ID 不发往群聊
        trade = pos.get("id")
        key = (trade if trade is not None else ("row", index), pos["symbol"], pos.get("ch_asof"))
        accounts[user, pos.get("user_id")][key].append(item)

    def priority(item):
        return _SIGNAL_ORDER.get(item["alert"]["alert_type"], 4)

    def position_priority(items):
        return min(map(priority, items))

    def account_order(group):
        (user, uid), positions = group
        return min(map(position_priority, positions.values())), user, uid or 0

    # 先排账户，再排各自的持仓。账户保持连续，首屏优先给出止损和退出明细。
    entries = []
    stops = 0
    for (user, _), positions in sorted(accounts.items(), key=account_order):
        for items in sorted(positions.values(), key=position_priority):
            items.sort(key=priority)
            entries.append((user, with_symbol_name(items[0]["position"], quotes), _position_lines(items)))
            if any(a["alert"]["alert_type"] in {"sl_breached", "ch_stop"}
                   and not a["position"].get("ch_pending") for a in items):
                stops += 1
    if not intro:
        if stops:
            intro = " ｜ ".join([field("止损触发", f"{stops} 笔", GREEN),
                                field("其他提醒", f"{len(fired) - stops} 条")])
        else:
            intro = " ｜ ".join([field("持仓", f"{len(entries)} 笔"), field("信号", f"{len(fired)} 条")])
    cleared = fired and all(item["alert"]["alert_type"] == "ch_close_clear" for item in fired)
    return card(heading or _alert_title(fired), now_dt.strftime("%Y-%m-%d %H:%M"), entries,
                icon="✅" if cleared else "🚨", intro=intro)


def _build_hold_message(fired, now_dt):
    """到期平仓提醒 markdown。"""
    slot = "上午提醒" if now_dt.hour < 12 else "下午提醒"
    return _build_message(fired, now_dt, heading="持仓到期提醒",
                          intro=f"{slot} ｜ 今日到期 **{len(fired)} 笔**  \n请核对平仓安排。")


def _check_hold_expire(now_dt=None, persist=True, notify=True):
    """到期日 10:00 / 14:00 窗口内推送平仓提醒。不拉行情。返回 fired 列表。"""
    now_dt = now_dt or market_hours.now()
    if not market_hours.is_trading_day(now_dt):
        return []
    positions = trades.list_hold_expire_positions()
    if not positions:
        return []
    today = now_dt.strftime("%Y-%m-%d")
    fired = []
    for pos in positions:
        try:
            alerts = evaluate_hold_exit(pos, now_dt=now_dt)
        except market_hours.CalendarUnavailable:
            # 单笔持仓到期日可能超出已核验年份，不能中断其余提醒或行情监控。
            continue
        for a in alerts:
            if not should_fire(
                pos["user_id"], pos["symbol"], a["alert_type"],
                now_dt=now_dt, trade_id=pos["id"],
            ):
                continue
            if persist:
                if trades.insert_monitor_alert(
                    pos["user_id"], pos["id"], pos["symbol"], a["alert_type"],
                    today, price=a.get("price"), detail=a["detail"],
                ) is False:
                    continue
            fired.append({
                "username": pos.get("username") or str(pos["user_id"]),
                "position": pos,
                "alert": a,
            })
    if fired and notify:
        md = _build_hold_message(fired, now_dt)
        _notify_monitor("持仓到期提醒", md, now_dt, has_intro=True)
    return fired


RISK_REMINDER_DEFAULT_AT = (9, 35)   # 交易日提醒时刻 (北京时间, 可被 env 覆盖)
# 提醒窗口长度 (分钟): 只在 [时刻, 时刻+窗口) 内触发。只判"不早于"的话, 进程若在
# 晚间启动/重启就会在 20:00 推一条"未设风控价", 与"每个交易日 09:35 检查"不符。
RISK_REMINDER_WINDOW_MIN = max(1, int(os.environ.get("RISK_REMINDER_WINDOW_MIN", "330")))


def _risk_reminder_at():
    """RISK_REMINDER_AT=HH:MM → (hour, minute); 非法值回落默认 09:35。"""
    raw = os.environ.get("RISK_REMINDER_AT", "").strip()
    if raw:
        try:
            h, m = raw.split(":")
            h, m = int(h), int(m)
            if 0 <= h <= 23 and 0 <= m <= 59:
                return (h, m)
        except (TypeError, ValueError):
            pass
        log.warning("RISK_REMINDER_AT 无效 (%s), 回落默认 09:35", raw)
    return RISK_REMINDER_DEFAULT_AT


def _risk_reminder_due(now):
    """当前是否落在提醒窗口内 (交易日由调用方判定)。窗口长度可运行时覆盖。"""
    try:
        window = max(1, int(os.environ.get("RISK_REMINDER_WINDOW_MIN",
                                           str(RISK_REMINDER_WINDOW_MIN))))
    except (TypeError, ValueError):
        window = RISK_REMINDER_WINDOW_MIN
    h, m = _risk_reminder_at()
    start = h * 60 + m
    now_min = now.hour * 60 + now.minute
    return start <= now_min < start + window


def _build_risk_missing_message(fired, now_dt):
    """未设风控价提醒 markdown (按用户名分组)。"""
    return _build_message(fired, now_dt, heading="持仓未设风控价",
                          intro=f"缺少风控设置 **{len(fired)} 笔**  \n请在「交易记录」补充。")


def check_risk_missing(now_dt=None, persist=True, notify=True):
    """交易日提醒: open 持仓未设置止盈/保本/止损。不拉行情。返回 fired 列表。

    每 (用户, 标的, 持仓) 每交易日一次。先写 monitor_alerts (站内为准) 再入队推送 ——
    推送失败/未配置不影响站内可见性。
    """
    now_dt = now_dt or market_hours.now()
    positions = trades.list_positions_missing_risk_prices()
    if not positions:
        return []
    today = now_dt.strftime("%Y-%m-%d")
    fired = []
    for pos in positions:
        if not should_fire(pos["user_id"], pos["symbol"], "risk_missing",
                           now_dt=now_dt, trade_id=pos["id"]):
            continue
        entry_day = (pos.get("entry_date") or "—")[:10]
        chandelier = pos.get("exit_mode") == "chandelier"
        action = "填写 N（ATR）启用吊灯监控" if chandelier else "补全止盈价、保本价和止损价"
        detail = (f"吊灯未启用 ｜ {action}" if chandelier else "未设置止盈/保本/止损") + f" ｜ 买入日期 {entry_day}"
        if persist:
            if trades.insert_monitor_alert(
                pos["user_id"], pos["id"], pos["symbol"], "risk_missing",
                today, price=None, detail=detail,
            ) is False:
                continue
        fired.append({
            "username": pos.get("username") or str(pos["user_id"]),
            "position": pos,
            "alert": {"alert_type": "risk_missing", "detail": detail,
                      "summary": "吊灯未启用" if chandelier else "待补风控价",
                      "card_lines": [action, field("买入日期", _md_text(entry_day))],
                      "highlight": f"**{action}**  \n买入日期 {_md_text(entry_day)}"},
        })
    if fired and notify:
        _notify_monitor("持仓未设风控价", _build_risk_missing_message(fired, now_dt), now_dt, has_intro=True)
    return fired


def _risk_reminder_loop():
    """交易日到点检查一次 (默认 09:35, 见 RISK_REMINDER_AT / RISK_REMINDER_WINDOW_MIN)。

    重启后同一交易日不会重复提醒: 是否已发由 monitor_alerts 落库决定 (should_fire)。
    """
    fired_day = None
    while True:
        try:
            now = market_hours.now()
            day = now.date().isoformat()
            if day != fired_day and market_hours.is_trading_day(now) \
                    and _risk_reminder_due(now):
                check_risk_missing(now_dt=now)
                fired_day = day
        except market_hours.CalendarUnavailable:
            pass  # 日历层已告警，保留下一轮重试
        except Exception as e:
            log.warning(f"未设风控价提醒失败: {e}")
            error_notify.notify_exception("risk-reminder", e)
        time.sleep(60)


_risk_thread = None
_risk_thread_lock = threading.Lock()


def start_risk_reminder():
    """启动未设风控价每日提醒线程 (daemon, 重复调用只起一次)。"""
    global _risk_thread
    with _risk_thread_lock:
        if _risk_thread is not None and _risk_thread.is_alive():
            return _risk_thread
        _risk_thread = threading.Thread(
            target=_risk_reminder_loop, name="risk-reminder", daemon=True)
        _risk_thread.start()
        return _risk_thread


PRICE_ALERT_COOLDOWN_SEC = 1800  # 同一条预警 30 分钟冷却


def _price_alert_metric(q, metric):
    field = {"price": "last_price", "change_pct": "change_pct"}.get(metric)
    try:
        value = float(q[field])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _live_alert_quote(q, now_dt):
    if not q or not market_hours.in_session(now_dt, strict=True):
        return None
    metrics = chandelier_quote_metrics(q, now_dt)
    if metrics and market_hours.in_session(datetime.fromtimestamp(float(q["timestamp"]), _CST), strict=True):
        return metrics
    return None


def _depth_for_quote(book, quote):
    if not isinstance(book, dict):
        return None
    from market import _safe_epoch
    stamp = _safe_epoch(book.get("timestamp"))
    quote_stamp = _safe_epoch(quote.get("timestamp"))
    if stamp is None or quote_stamp is None or abs(stamp - quote_stamp) > DEPTH_QUOTE_MAX_SKEW:
        return None
    book_time = datetime.fromtimestamp(stamp, _CST)
    quote_time = datetime.fromtimestamp(quote_stamp, _CST)
    if (book_time.date() != quote_time.date() or
            not market_hours.in_session(book_time, strict=True)):
        return None
    return book


def _price_rule_text(rule, *, private=True):
    """完整的私人阈值只展示在用户自己的站内记录。"""
    conditions = []
    for cond in rule:
        op = "≥" if cond["op"] == ">=" else "≤"
        is_price = cond["metric"] == "price"
        value = _display_price(cond["value"]) if is_price else f"{cond['value']:+g}%"
        conditions.append(f"{'现价' if is_price else '涨跌幅'} {op} {value if private else '设定值'}")
    return " 且 ".join(conditions)


def _price_message(fired, quotes, now_dt, heading):
    # price_alerts 为跨用户查询。群聊仅展示已命中的指标和公开行情，不带备注、阈值、账户。
    entries = []
    for item in fired:
        alert = item["alert"]
        label = "涨跌幅" if alert["rule"][0]["metric"] == "change_pct" else "价格"
        if len(alert["rule"]) > 1:
            label = "组合条件"
        change = _price_alert_metric(quotes[alert["symbol"]], "change_pct")
        fields = paired(field("现价", _display_price(item["price"]), BLUE),
                        field("涨跌幅", f"{change:+.2f}%" if change is not None else "—"))
        checks = [_price_rule_text([cond], private=False) for cond in alert["rule"]]
        lines = [strong(label + "触发", AMBER), *fields, "", checks[0], *("且 " + c for c in checks[1:])]
        entries.append(("", with_symbol_name(alert, quotes), lines))
    return card(heading, now_dt.strftime("%Y-%m-%d %H:%M"), entries, icon="📈")


def _evaluate_price_alerts(alerts, quotes, now_dt, persist=True, notify=True):
    """任意条件预警: AND 组合逐条评估, 30 分钟冷却, 钉钉 推送。"""
    fired = []
    for a in alerts:
        q = quotes.get(a["symbol"])
        metrics = _live_alert_quote(q, now_dt)
        if not metrics:
            continue
        last = metrics["price"]
        ok = True
        for cond in a["rule"]:
            val = _price_alert_metric(q, cond["metric"])
            if val is None:
                ok = False
                break
            if cond["op"] == ">=" and not val >= cond["value"]:
                ok = False
                break
            if cond["op"] == "<=" and not val <= cond["value"]:
                ok = False
                break
        if not ok:
            continue
        if a.get("last_fired_at"):
            try:
                dt = datetime.fromisoformat(str(a["last_fired_at"]))
                if (now_dt - dt).total_seconds() < PRICE_ALERT_COOLDOWN_SEC:
                    continue
            except (TypeError, ValueError):
                pass
        if persist:
            trades.mark_price_alert_fired(a["id"])
            trades.insert_monitor_alert(
                a["user_id"], None, a["symbol"], "price_alert",
                now_dt.strftime("%Y-%m-%d"), price=last,
                detail=a.get("note") or _price_rule_text(a["rule"]),
            )
        fired.append({"alert": a, "price": last})
    if fired and notify:
        heading = "价格预警触发"
        _notify_monitor(heading, _price_message(fired, quotes, now_dt, heading), now_dt)
    return fired


# ── 趋势线跌破监控 ──

LINE_MONITOR_PCT_MIN, LINE_MONITOR_PCT_MAX = 0.1, 20.0

_line_mon_cache = {}          # (user_id, symbol, period) -> (updated_at, [monitor])
_line_mon_lock = threading.Lock()
_line_mon_snap = {"ts": 0.0, "rows": None, "gen": 0}
_LINE_MON_TTL = 60.0


def invalidate_line_monitors(user_id=None, symbol=None, period=None):
    """画线增删改后立刻失效, 不必等 60s。

    给了 (user_id, symbol, period) 时连同该组的解析缓存一起丢: updated_at 只精确到秒,
    同一秒内连存两次时按 updated_at 判新旧会命中旧解析结果。
    """
    with _line_mon_lock:
        _line_mon_snap["ts"] = 0.0
        _line_mon_snap["rows"] = None
        _line_mon_snap["gen"] = _line_mon_snap.get("gen", 0) + 1
        if user_id is not None:
            _line_mon_cache.pop((user_id, symbol, period), None)
        else:
            _line_mon_cache.clear()


def _clean_monitored_drawing(d, period):
    """画线 dict → 监控条目; 未启用/类型/参数无效返回 None。"""
    if not isinstance(d, dict):
        return None
    mon = d.get("monitor")
    if not isinstance(mon, dict) or not mon.get("enabled"):
        return None
    adjust = trades.line_monitor_adjust(period, d.get("type"), mon.get("adjust"))
    if adjust is None:
        return None
    try:
        pct = float(mon.get("pct"))
    except (TypeError, ValueError):
        return None
    if not (LINE_MONITOR_PCT_MIN <= pct <= LINE_MONITOR_PCT_MAX):
        return None
    pts = d.get("points")
    if not isinstance(pts, list) or not pts:
        return None
    did = str(d.get("id") or "")
    if not did:
        return None
    return {
        "drawing_id": did,
        "name": trades.line_monitor_name(d.get("name")),
        "line_type": d["type"],
        "pct": pct,
        "dir": "up" if mon.get("dir") == "up" else "down",
        "adjust": adjust,
        "points": pts,
    }


def _load_line_monitors():
    """全部启用中的趋势线监控。解析结果缓存 60s, 画线写入时主动失效。"""
    now = time.time()
    with _line_mon_lock:
        if _line_mon_snap["rows"] is not None and now - _line_mon_snap["ts"] < _LINE_MON_TTL:
            return list(_line_mon_snap["rows"])
        gen = _line_mon_snap.get("gen", 0)
    out = []
    for row in trades.list_chart_drawing_rows():
        key = (row["user_id"], row["symbol"], row["period"])
        with _line_mon_lock:
            ent = _line_mon_cache.get(key)
        if ent and ent[0] == row["updated_at"]:
            out.extend(ent[1])
            continue
        try:
            data = json.loads(row["drawings"])
        except (TypeError, json.JSONDecodeError):
            data = []
        mons = []
        for d in data if isinstance(data, list) else []:
            m = _clean_monitored_drawing(d, row["period"])
            if m:
                m.update(user_id=row["user_id"], symbol=row["symbol"],
                         period=row["period"])
                mons.append(m)
        with _line_mon_lock:
            _line_mon_cache[key] = (row["updated_at"], mons)
        out.extend(mons)
    with _line_mon_lock:
        # 计算期间被 invalidate 过就不要把旧结果存回去
        if _line_mon_snap.get("gen", 0) == gen:
            _line_mon_snap["ts"] = time.time()
            _line_mon_snap["rows"] = out
    return out


def _period_bucket(date_str, period):
    """与前端 Drawings.periodBucket 一致: 周K → 该周周一, 月K → YYYY-MM, 其余 None。

    各数据源周/月K日期标签不同 (麦蕊周日 / AF 末个交易日), 锚点按桶匹配才能跨源。
    """
    if not date_str:
        return None
    s = str(date_str)[:10]
    if period == "1M":
        return s[:7]
    if period != "1w":
        return None
    try:
        d = datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None
    return (d - timedelta(days=d.weekday())).isoformat()


def _resolve_anchor_idx(pt, date_map, n, bucket_map=None, period=None):
    """与前端 resolveIdx 一致: 锚点 t 命中日期表取 idx, 周/月K再按桶匹配, 否则 n-1+off。"""
    t = pt.get("t")
    if t:
        idx = date_map.get(str(t)[:10])
        if idx is not None:
            return idx
        if bucket_map:
            idx = bucket_map.get(_period_bucket(t, period))
            if idx is not None:
                return idx
    try:
        off = float(pt.get("off") or 0)
    except (TypeError, ValueError):
        off = 0.0
    return n - 1 + off


def evaluate_trendline_break(points, line_type, pct, dates, price, direction="down",
                             period=None):
    """纯函数: 现价是否突破线值的百分比带。

    direction="down" (缺省, 以及除 "up" 以外的值): 现价 <= 线值 × (1 - pct/100)。
    direction="up": 现价 >= 线值 × (1 + pct/100)。
    points: 画线锚点 [{t, p, off}]; dates: bar 日期字符串列表 (升序)。
    trend/ray 按两锚点线性外推到最后一根 bar (监控语义=线向右延伸);
    hline 取锚点价格。触发返回 {value, threshold}, 否则/无法评估返回 None。
    """
    if not points or price is None or price <= 0:
        return None
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        return None
    if not (LINE_MONITOR_PCT_MIN <= pct <= LINE_MONITOR_PCT_MAX):
        return None
    def _price(pt):
        try:
            v = float(pt.get("p"))
            return v if math.isfinite(v) else None
        except (TypeError, ValueError, AttributeError):
            return None

    if line_type == "hline":
        value = _price(points[0])
    elif line_type in ("trend", "ray"):
        if len(points) < 2 or not dates or len(dates) < 2:
            return None
        n = len(dates)
        date_map = {}
        bucket_map = {} if period in ("1w", "1M") else None
        for i, d in enumerate(dates):
            date_map.setdefault(d, i)
            if bucket_map is not None:
                key = _period_bucket(d, period)
                if key is not None:
                    bucket_map.setdefault(key, i)
        p1, p2 = _price(points[0]), _price(points[1])
        if p1 is None or p2 is None:
            return None
        i1 = _resolve_anchor_idx(points[0], date_map, n, bucket_map, period)
        i2 = _resolve_anchor_idx(points[1], date_map, n, bucket_map, period)
        if i2 == i1:
            value = p1
        else:
            value = p1 + (p2 - p1) * ((n - 1) - i1) / (i2 - i1)
    else:
        return None
    if value is None or value <= 0:
        return None
    if direction == "up":
        threshold = value * (1 + pct / 100.0)
        hit = price >= threshold
    else:
        threshold = value * (1 - pct / 100.0)
        hit = price <= threshold
    if hit:
        return {"value": value, "threshold": threshold}
    return None


_BAR_DATES_TTL = 30 * 60
# 末根还不是今天 (开盘前/集合竞价) 时只缓存 60s: 当日 bar 一出现就要进序列,
# 否则开盘后最长 30 分钟里趋势线外推会错位一根。
_BAR_DATES_TTL_PENDING = 60
_BAR_DATES_MAX = 200
_bar_dates_cache = {}


def _load_bar_dates(symbol, period, adjust="forward"):
    """取该 (symbol, period, adjust) 的 bar 日期列表 (与图表同口径/同根数, 磁盘缓存兜底)。

    趋势线只比日期, 一个交易日内基本不变, 所以按交易日缓存 30 分钟,
    避免每轮轮询都把 1006 根 K 线读一遍。
    """
    import market_hours
    day = market_hours.now().date().isoformat()
    key = (symbol, period, adjust or "forward", day)
    now = time.time()
    ent = _bar_dates_cache.get(key)
    if ent:
        dates = ent[1] and ent[1][0]
        complete = dates and dates[-1] == day and (period != "1d" or adjust != "hfq" or ent[2])
        ttl = _BAR_DATES_TTL if complete else _BAR_DATES_TTL_PENDING
        if now - ent[0] < ttl:
            return ent[1]
    try:
        import market
        count = 1006 if period == "1d" else 200  # 与 /api/kline 默认根数一致
        df, _name = market.fetch_kline(symbol, period, count, adjust=adjust)
    except Exception as e:
        log.warning(f"趋势线监控取K线失败 {symbol} {period}: {e}")
        df = None
    # 行情失败也用短 TTL，避免全池每次发布都重拉历史。
    dates = [str(d)[:10] for d in df.index] if df is not None and len(df) >= 2 else []
    result = (dates, len(dates)) if dates else None
    _bar_dates_cache.pop(key, None)
    ref_open = None
    if dates and period == "1d" and adjust == "hfq" and dates[-1] == day and "open" in getattr(df, "columns", ()):
        ref_open = _positive_number(df["open"].iloc[-1])
    _bar_dates_cache[key] = (now, result, ref_open)
    while len(_bar_dates_cache) > _BAR_DATES_MAX:
        _bar_dates_cache.pop(next(iter(_bar_dates_cache)))
    return result


def _hfq_alert_price(symbol, quote, day):
    raw_open = _positive_number(quote.get("open"))
    if raw_open:
        _load_bar_dates(symbol, "1d", "hfq")
        entry = _bar_dates_cache.get((symbol, "1d", "hfq", day))
        if entry and entry[2]:
            return _positive_number(float(quote["last_price"]) * entry[2] / raw_open)
    log.debug("跳过后复权趋势线 %s %s：缺当日同口径开盘价", symbol, day)
    return None


def _evaluate_trendline_monitors(monitors, quotes, now_dt, persist=True, notify=True, *,
                                 missing_basis=None, clock=None):
    """趋势线跌破/往上突破: 逐条评估, 每条每日一次, 落库+钉钉 推送。"""
    fired = []
    if missing_basis is None:
        missing_basis = set()
    bars_cache = {}   # (symbol, period) -> (dates, n) | None
    today = now_dt.strftime("%Y-%m-%d")
    for m in monitors:
        q = quotes.get(m["symbol"]) or {}
        metrics = _live_alert_quote(q, now_dt)
        if not metrics:
            continue
        price = metrics["price"]
        key = (m["symbol"], m["period"], m.get("adjust") or "forward")
        line_id = (m["user_id"], m["drawing_id"])
        missing_basis.discard(line_id)
        dates = None
        if m["line_type"] != "hline":
            if key not in bars_cache:
                bars_cache[key] = _load_bar_dates(*key)
            if not bars_cache[key]:
                if key[2] == "hfq":
                    missing_basis.add(line_id)
                continue
            dates = bars_cache[key][0]
        up = m.get("dir") == "up"
        basis_price = _hfq_alert_price(m["symbol"], q, today) if key[2] == "hfq" else price
        if basis_price is None:
            missing_basis.add(line_id)
            continue
        if clock and not _live_alert_quote(q, clock()):
            continue
        r = evaluate_trendline_break(
            m["points"], m["line_type"], m["pct"], dates, basis_price,
            "up" if up else "down", period=m["period"])
        if not r:
            continue
        last = trades.get_trendline_fired(m["user_id"], m["drawing_id"])
        if last and str(last)[:10] == today:
            continue
        verb = "往上突破" if up else "向下跌破"
        alert_type = "trendline_break_up" if up else "trendline_break"
        line_type = LINE_TYPE_NAMES.get(m["line_type"], "趋势线")
        period = {"1d": "日线", "1w": "周线", "1M": "月线"}.get(m["period"], f"{m['period'][:-1]}分钟")
        adjust = {"hfq": "后复权", "none": "不复权"}.get(key[2], "前复权")
        fields = [f"{period} · {adjust} ｜ {verb} {m['pct']:g}%",
                  f"现价 **{_display_price(price)}**"]
        if key[2] == "hfq":
            fields[-1] += f" ｜ 后复权比较价 **{_display_price(basis_price)}**"
        fields.append(f"线值 {_display_price(r['value'])} ｜ 触发阈值 **{_display_price(r['threshold'])}**")
        detail = f"{m.get('name') or line_type} ｜ " + " ｜ ".join(fields).replace("**", "")
        if persist:
            trades.insert_monitor_alert(
                m["user_id"], None, m["symbol"], alert_type, today,
                price=price, detail=detail,
            )
            trades.mark_trendline_fired(
                m["user_id"], m["drawing_id"], m["symbol"], m["period"],
                now_dt.isoformat(timespec="seconds"),
            )
        # 画线名称是用户自由填写内容，仅保存在他自己的站内记录。
        color = RED if up else GREEN
        checks = [strong(line_type + verb, color), f"{period} · {adjust} ｜ {verb} {m['pct']:g}%",
                  "", field("现价", _display_price(price), BLUE)]
        if key[2] == "hfq":
            checks.append(field("后复权比较价", _display_price(basis_price), BLUE))
        checks.extend([field("线值", _display_price(r["value"]), BLUE),
                       field("触发阈值", _display_price(r["threshold"]), color)])
        fired.append({"monitor": m, "price": price, "detail": detail, "card_lines": checks})
    _set_status(n_missing_hfq_basis=len(missing_basis))
    if fired and notify:
        now_str = now_dt.strftime("%Y-%m-%d %H:%M")
        titles = {"down": "趋势线跌破预警", "up": "趋势线向上突破预警"}
        buckets = {"down": [], "up": []}
        for f in fired:
            buckets["up" if f["monitor"].get("dir") == "up" else "down"].append(f)
        for key in ("down", "up"):
            batch = buckets[key]
            if not batch:
                continue
            # monitor.name 是私人线名，只按代码从公开行情补标的名。
            entries = [("", with_symbol_name({"symbol": f["monitor"]["symbol"]}, quotes), f["card_lines"])
                       for f in batch]
            md = card(titles[key], now_str, entries, icon="📈" if key == "up" else "📉")
            _notify_monitor(titles[key], md, now_dt)
    return fired


LINE_TYPE_NAMES = {"trend": "趋势线", "ray": "射线", "hline": "水平线"}


def _chandelier_notice_row(position, today, levels=None):
    """早盘计算结果与盘中已校准快照使用同一份通知字段，不重新取行情。"""
    if levels is None:
        levels = {k[3:]: v for k, v in position.items() if k.startswith("ch_")}
    return {
        "id": position["id"],
        "user_id": position.get("user_id"),
        "username": position.get("username") or "",
        "symbol": position["symbol"],
        "name": position.get("name") or "",
        "stop": levels["stop"],
        "armed": bool(levels["armed"]),
        "close": levels["close"],
        "reason": levels["reason"],
        "held": levels["held"],
        "expire": bool(levels["expire"]),
        "pending": position.get("ch_pending"),
        "batch_price": position["entry_price"] if position.get("type") == "batch" else None,
        "basis_entry": levels.get("basis_entry"),
        "basis_verified": bool(levels.get("basis_verified")),
        "added_today": position["entry_date"] < today and any(
            leg["date"] == today and leg["side"] == "buy" for leg in position.get("legs") or []),
    }


def _mark_confirmed_additions(confirmed, positions, today):
    """只为刚校准的多笔买入批次查询当日加仓，不把成交明细带入每轮行情。"""
    ids = [p["id"] for p in positions if p.get("batch_basis_key") and p["id"] in confirmed]
    if not ids:
        return
    conn = None
    try:
        conn = trades.get_conn()
        for offset in range(0, len(ids), 500):
            group = ids[offset:offset + 500]
            marks = ",".join("?" for _ in group)
            rows = conn.execute(
                "SELECT DISTINCT trade_id FROM trade_legs WHERE side='buy' AND date=? "
                f"AND trade_id IN ({marks})", [today, *group])
            for row in rows:
                confirmed[row["trade_id"]]["added_today"] = True
    except sqlite3.Error:
        # 告警已落库，附加信息失败不能中断推送。无法区分加仓和除权时不解释均价。
        log.warning("吊灯批次加仓明细读取失败，本轮仅展示已确认的监控价位")
        for trade_id in ids:
            confirmed[trade_id]["batch_price"] = None
    finally:
        if conn is not None:
            conn.close()


class _IntradaySubscription:
    """仅由监控线程使用。两池分别发布，按标的识别新报价，定时补足池外行情。"""

    def __init__(self, worker):
        self.worker = worker
        self.revision = None
        self.seen = {}
        self.fallback = {}
        self.limits = {}
        self.missing_basis = set()
        self.n_positions = 0
        self.watching = False

    def _pool(self, symbols, now):
        if not self.worker:
            return {}, symbols
        quotes, gaps = {}, []
        now_ts = now.replace(tzinfo=_CST).timestamp()
        for symbol in symbols:
            q, refresh = self.worker.lookup(symbol, now)
            if refresh or not q or q.get("quote_status") != "live":
                gaps.append(symbol)
                continue
            # 收包时间新不代表交易所时间新。停牌/竞价的快照直接跳过，不反复回源。
            stamp = _positive_number(q.get("timestamp"))
            if not _positive_number(q.get("volume")):
                continue
            if not stamp or now_ts - stamp > CH_QUOTE_MAX_AGE or stamp < self.seen.get(symbol, (0,))[0]:
                gaps.append(symbol)
                continue
            quotes[symbol] = q
        return quotes, gaps

    def read(self, feed_obj, symbols, clock, sample):
        now = clock()
        if not market_hours.in_session(now, strict=True):
            return now, {}
        # 每轮只在初读前记录版本。补查期间发布的新行情留给 wait 唤醒下一轮。
        if self.worker:
            self.revision = self.worker.revision
        pool, gaps = self._pool(symbols, now)
        if sample:
            self.fallback = {}
            if gaps:
                try:
                    fetched = feed_obj.quotes(gaps) or {}
                    self.fallback = {s: fetched[s] for s in gaps if s in fetched}
                except feed_mod.RateLimited as exc:
                    _set_status(last_error=str(exc))
                except Exception as exc:
                    _set_status(last_error=str(exc))
                    log.warning("quotes 失败: %s", exc)
                # 只重查缺口，保留初读已触线的报价。按补查结束时间复核时效和交易时段。
                now = clock()
                if self.worker:
                    recovered, _ = self._pool(gaps, now)
                    pool.update(recovered)

        self.seen = {s: self.seen[s] for s in symbols if s in self.seen}
        valid = {}
        for symbol in symbols:
            q = pool.get(symbol)
            fallback = self.fallback.get(symbol)
            if fallback and _live_alert_quote(fallback, now) and (
                    not q or float(fallback["timestamp"]) > float(q["timestamp"])):
                q = fallback
            if not _live_alert_quote(q, now):
                continue
            if float(q["timestamp"]) >= self.seen.get(symbol, (0,))[0]:
                valid[symbol] = q
        return now, valid

    def consume(self, valid, sample):
        # 定时轮次仍需检查时间窗口、刚启用的规则及冷却到期，哪怕交易所时间未变。
        # 事件轮只消费本标的的新版本，另一池发布和已用过的回退报价不会重复触发。
        updates = {}
        for symbol, q in valid.items():
            stamp = float(q["timestamp"])
            revision = q.get("_revision") or 0
            previous = self.seen.get(symbol)
            if not previous or (stamp, revision) > previous:
                self.seen[symbol] = (stamp, revision)
                updates[symbol] = q
        return valid if sample else updates

    def load_instruments(self, feed_obj, positions, valid, sample):
        if sample:
            self.limits.clear()
            symbols = [p["symbol"] for p in positions]
            symbols.extend(s for s, q in valid.items() if not feed_mod.first_symbol_name(s, q.get("name")))
        else:
            # 首轮无成交或采样间新增持仓时，吊灯的第一笔有效行情也需要官方跌停价。
            symbols = [p["symbol"] for p in positions if p["symbol"] in valid
                       and p["symbol"] not in self.limits and chandelier_position(p)]
        if not symbols:
            return
        symbols = list(dict.fromkeys(symbols))
        try:
            info = feed_obj.instruments(symbols) or {}
        except Exception as e:
            log.warning("instruments 失败: %s", e)
            info = {}
        # 资料缺失时沿用推算逻辑，下一定时轮再试，避免每次发布都回源。
        self.limits.update((s, info.get(s) or {}) for s in symbols)


def _seed_classic(feed_obj, classic, valid):
    # 只有普通持仓的穿越和加速度用到历史序列。
    missing = [s for s in classic if s in valid and not _buffers.get(s)]
    if missing:
        try:
            seeded = feed_obj.seed_intraday(missing) or {}
            for s in missing:
                # 分钟柱可能标为本分钟结束时间；快照必须是序列的最后一点。
                stamp = float(valid[s]["timestamp"])
                seed_buffer(s, [p for p in seeded.get(s, ()) if 0 < (_positive_number(p.get("ts")) or 0) < stamp])
        except Exception as e:
            log.warning(f"补种失败: {e}")


def _poll_once(feed_obj, now_dt=None, persist=True, notify=True, *, subscription=None, sample=True):
    """定时轮次采样和回退取数，快照发布只评估有更新的标的。返回持仓告警。"""
    fixed_now = now_dt

    def clock():
        return fixed_now or market_hours.now()

    started = clock()
    sub = subscription or _IntradaySubscription(quote_snapshots.current())
    positions = trades.list_monitored_positions()
    price_alerts = trades.list_enabled_price_alerts()
    alert_symbols = {a["symbol"] for a in price_alerts}
    line_monitors = _load_line_monitors()
    line_symbols = {m["symbol"] for m in line_monitors}
    symbols = list(dict.fromkeys(
        [p["symbol"] for p in positions] + sorted(alert_symbols | line_symbols)))
    sub.n_positions = len({p["symbol"] for p in positions})
    sub.watching = bool(symbols)
    _set_status(n_symbols=len(symbols), last_poll=started.isoformat(timespec="seconds"),
                last_poll_ts=time.time())
    classic = list(dict.fromkeys(p["symbol"] for p in positions if not chandelier_position(p)))
    prune_buffers(classic)
    if not symbols:
        sub.seen.clear()
        sub.fallback.clear()
        sub.limits.clear()
        sub.missing_basis.clear()
        _set_status(n_fresh_quotes=0, n_missing_hfq_basis=0, last_error=None)
        return []

    now_dt, valid = sub.read(feed_obj, symbols, clock, sample)
    if valid:
        if sample:
            _seed_classic(feed_obj, classic, valid)
        sub.load_instruments(feed_obj, positions, valid, sample)
        # 补种、查询证券资料可能跨午休或收盘。不能用请求开始的时间放行迟到报价。
        now_dt = clock()
        valid = {s: q for s, q in valid.items() if _live_alert_quote(q, now_dt)}
    sub.missing_basis.intersection_update(
        (m["user_id"], m["drawing_id"]) for m in line_monitors
        if m["symbol"] in valid and m.get("adjust") == "hfq")
    _set_status(n_fresh_quotes=len(valid), n_missing_hfq_basis=len(sub.missing_basis))
    if sample and len(valid) == len(symbols):
        _set_status(last_error=None)
    quotes = sub.consume(valid, sample)
    if not quotes:
        return []

    limits_map = sub.limits
    for sym, q in quotes.items():
        instrument = limits_map.get(sym)
        if instrument and not feed_mod.first_symbol_name(sym, q.get("name")):
            quotes[sym] = {**q, "name": instrument.get("name")}
    if sample:
        for sym in classic:
            if q := quotes.get(sym):
                append_sample(sym, q["timestamp"], q["last_price"], q["volume"])

    # 任意条件预警 (价格/涨跌幅, AND 组合, 30 分钟冷却)
    if price_alerts:
        try:
            _evaluate_price_alerts(price_alerts, quotes, now_dt, persist=persist, notify=notify)
        except Exception as e:
            log.warning(f"价格预警评估失败: {e}")

    # 趋势线跌破/往上突破监控 (每条线每日一次)
    if line_monitors:
        try:
            _evaluate_trendline_monitors(line_monitors, quotes, now_dt, persist=persist, notify=notify,
                                         missing_basis=sub.missing_basis, clock=clock)
        except Exception as e:
            log.warning(f"趋势线监控评估失败: {e}")

    now_dt = clock()
    if not positions or not market_hours.in_session(now_dt, strict=True):
        return []
    elapsed = market_hours.session_elapsed_minutes(now_dt)

    # 按需 depth
    depth_syms = []
    for pos in positions if sample else ():
        if chandelier_position(pos):
            continue
        q = quotes.get(pos["symbol"])
        if not q or q.get("last_price") is None:
            continue
        lim = limits_map.get(pos["symbol"]) or {}
        if feed_mod.needs_depth(
            q["last_price"],
            stop_loss=pos.get("stop_loss"),
            limit_up=lim.get("limit_up"),
            limit_down=lim.get("limit_down"),
        ):
            depth_syms.append(pos["symbol"])
    depths = {}
    if depth_syms:
        try:
            depths = feed_obj.depth(list(dict.fromkeys(depth_syms))) or {}
        except feed_mod.RateLimited:
            depths = {}
        except Exception as e:
            log.warning(f"depth 失败: {e}")

    now_dt = clock()
    fired = []
    confirmed = {}
    today = now_dt.strftime("%Y-%m-%d")
    for pos in positions:
        q = quotes.get(pos["symbol"])
        live = _live_alert_quote(q, now_dt)
        if not live:
            continue
        is_chandelier = chandelier_position(pos)
        if is_chandelier:
            metrics = live
            # 只有成功写入当日未核验→已核验转换的轮询才补发。并发写入失败时
            # align_chandelier_quote 返回 None，重启后读取的是已核验快照。
            awaiting = (notify and persist and pos.get("ch_asof") == today
                        and not pos.get("ch_basis_verified") and not pos.get("ch_pending")
                        and pos["entry_date"] < today)
            pos = align_chandelier_quote(pos, q, today, persist=persist)
            if not pos:
                continue
            if awaiting and pos.get("ch_basis_verified"):
                confirmed[pos["id"]] = _chandelier_notice_row(pos, today)
        else:
            # 快照轮只查止盈止损。触线时用临时末点补齐通知中的短期涨幅及量比，
            # 不把临时末点写进保本穿越和加速度使用的定时采样序列。
            if not sample and not any(_price_hits(pos, live["price"])):
                continue
            samples = get_buffer(pos["symbol"])
            if not sample:
                stamp = float(q["timestamp"])
                samples = [p for p in samples if stamp - BUFFER_SECONDS <= p["ts"] < stamp]
                samples.append({"ts": stamp, "price": live["price"], "volume": float(q["volume"])})
            metrics = compute_metrics(
                samples, now_ts=q["timestamp"], session_elapsed_min=elapsed, open_price=live["open"],
            )
            # 同一交易所时间也可能发布报价修订。
            if metrics:
                metrics["price"] = live["price"]
        alerts = evaluate_alerts(
            pos, metrics, limits=limits_map.get(pos["symbol"]),
            depth=_depth_for_quote(depths.get(pos["symbol"]), q), now_dt=now_dt, price_only=not sample,
        )
        if is_chandelier and not alerts and not pos.get("ch_pending"):
            preview = evaluate_chandelier_close(pos, metrics["price"], now_dt)
            if preview:
                if _chandelier_stop_already(pos, today):
                    confirmed.pop(pos["id"], None)
                else:
                    alerts.extend(preview)
        for a in alerts:
            if not should_fire(
                pos["user_id"], pos["symbol"], a["alert_type"],
                now_dt=now_dt, trade_id=pos["id"],
            ):
                # 同仓告警已被其他轮次处理，不能退回到独立价位通知。
                confirmed.pop(pos["id"], None)
                continue
            if persist and is_chandelier:
                if not trades.record_chandelier_alert(pos, today, a):
                    confirmed.pop(pos["id"], None)
                    continue
            elif persist:
                if trades.insert_monitor_alert(
                    pos["user_id"], pos["id"], pos["symbol"], a["alert_type"],
                    today, price=a["price"], detail=a["detail"],
                ) is False:
                    continue
            fired.append({
                "username": pos.get("username") or str(pos["user_id"]),
                "position": pos,
                "alert": a,
            })

    if confirmed:
        _mark_confirmed_additions(confirmed, positions, today)
    if fired and notify:
        for item in fired:
            # 同一标的可能有不同用户、多笔仓位，不能按代码合并。
            levels = confirmed.pop(item["position"]["id"], None)
            if levels is not None:
                item["confirmed_levels"] = levels
        heading = _alert_title(fired)
        _notify_monitor(heading, _build_message(fired, now_dt, heading=heading, quotes=quotes), now_dt)
    if confirmed:
        import chandelier

        heading = "吊灯监控 · 价位已确认"
        md = chandelier.morning_lines([with_symbol_name(row, quotes) for row in confirmed.values()],
                                      now_dt.strftime("%Y-%m-%d %H:%M"),
                                      heading=heading, confirmed=True)
        _notify_monitor(heading, md, now_dt, has_intro=True)
    return fired


_alert_prune_state = {"last_date": None}


def _prune_alerts_daily(now_dt):
    """每日首轮: 清理超过保留期的 monitor_alerts (表 append-only, 防无限膨胀)。"""
    day = now_dt.date().isoformat()
    if _alert_prune_state["last_date"] == day:
        return
    _alert_prune_state["last_date"] = day
    try:
        n = trades.prune_monitor_alerts()
        if n:
            log.info(f"monitor_alerts 清理 {n} 条 (> {trades.MONITOR_ALERT_RETENTION_DAYS} 天)")
    except Exception as e:
        log.warning(f"monitor_alerts 清理失败: {e}")


def _morning_window(now_dt):
    t = now_dt.hour * 60 + now_dt.minute
    start = CH_MORNING_START[0] * 60 + CH_MORNING_START[1]
    end = CH_MORNING_END[0] * 60 + CH_MORNING_END[1]
    if not (start <= t <= end):
        return False
    return market_hours.is_trading_day(now_dt)


def _fetch_chandelier_bars(symbol, entry_date, asof_date, *, require_target=False):
    """用前复权高低和未复权实际成交量回放，保留日期配对后的收盘价倍率。"""
    import market
    import chandelier

    target = datetime.fromisoformat(str(asof_date)[:10])
    entry = datetime.fromisoformat(str(entry_date)[:10])
    count = max(120, (target - entry).days + 60)
    end_ms = int((target.replace(tzinfo=_CST) + timedelta(days=1)).timestamp() * 1000) - 1

    def history(adjust):
        if require_target:
            frame = market.fetch_af_history(symbol, "1d", count, adjust, end_ms)
        else:
            frame, _, _ = market.fetch_kline_ex(symbol, "1d", count, adjust=adjust, append_today=False)
        if frame is None or frame.empty:
            raise ValueError(f"{symbol} 缺少 {adjust} 日K")
        return {ts.strftime("%Y-%m-%d"): row for ts, row in frame.iterrows()}

    raw = history("none")
    adjusted = history("forward")
    today = target.date().isoformat()
    if require_target and (today not in raw or today not in adjusted):
        raise ValueError(f"{symbol} 缺少 {today} 的完整复权或未复权日K")
    # 两源拉到的前缀长度可不同；实际用到的 20 日最低窗口和持仓期间都必须配对。
    pre_entry = {d for series in (raw, adjusted) for d, bar in series.items()
                 if d <= entry_date and bar["volume"] > 0}
    warmup = sorted(pre_entry)[-chandelier.LOW_WINDOW:]
    start = warmup[0] if warmup else entry_date
    if entry.date() < target.date() and not (entry_date in raw and entry_date in adjusted):
        raise ValueError(f"{symbol} 买入日缺少复权或未复权日K")
    if any(start <= day < today and row["volume"] > 0 and day not in raw
           for day, row in adjusted.items()):
        raise ValueError(f"{symbol} 未复权日K序列有缺口")
    out = []
    for day, row in sorted(raw.items()):
        if day < start or day > today:
            continue
        if day == today and not require_target:
            # 复牌首日有的源不为昨日停牌补行。盘中已有当天成交可证明历史覆盖；
            # 两种日 K 更新时刻可能不同，不能以尚在形成的两个收盘价相除。
            if day in adjusted and row["volume"] > 0:
                out.append({"date": day, "volume": 0})
            continue
        volume = float(row["volume"])
        if not math.isfinite(volume) or volume < 0:
            raise ValueError(f"{symbol} {day} 成交量无效")
        if volume == 0:
            out.append({"date": day, "volume": 0})
            continue
        adj = adjusted.get(day)
        if adj is None:
            raise ValueError(f"{symbol} {day} 前复权日K缺失")
        high, low, close = (float(adj[key]) for key in ("high", "low", "close"))
        raw_close = float(row["close"])
        if not all(math.isfinite(x) and x > 0 for x in (high, low, close, raw_close)) or high < low:
            raise ValueError(f"{symbol} {day} 日K价格无效")
        out.append({"date": day, "high": high, "low": low, "volume": volume,
                    "close": close, "scale": close / raw_close})
    return out


def _chandelier_entry_price(position, by_date, day, target_scale, entry_scale):
    """已持仓用开盘前的成交均价，建仓日只试算。各笔按各自成交日换算。"""
    raw = position["entry_price"] * entry_scale
    legs = position.get("legs")
    if position.get("type") != "batch":
        return raw
    if not legs:
        raise ValueError(f"{position['symbol']} 批次缺少成交明细")
    has_scales = any("scale" in b for b in by_date.values())
    adjusted = []
    same_basis = True
    for leg in legs:
        date = leg["date"]
        if date > day or (date == day and position["entry_date"] < day):
            continue
        if leg["side"] == "buy":
            bar = by_date.get(date, {})
            if date < day and has_scales and "scale" not in bar:
                raise ValueError(f"{position['symbol']} {date} 分批买入缺少日K")
            scale = bar.get("scale", target_scale) / target_scale
            same_basis = same_basis and scale == entry_scale
            leg = {**leg, "price": leg["price"] * scale}
        adjusted.append(leg)
    if same_basis and len(legs) == len(adjusted):
        return raw
    held, average, _ = trades.batch_position(adjusted, ordered=True)
    if held <= 0:
        raise ValueError(f"{position['symbol']} {day} 当日没有有效持仓")
    return average


def chandelier_levels_for_day(position, day, fetch_bars=None, *, require_target=True):
    """计算 day 开盘时已知的风控线。盘后以该日 raw/qfq 折算成当日可成交价。"""
    entry_date = position["entry_date"]
    bars = (fetch_bars(position["symbol"], entry_date) if fetch_bars else
            _fetch_chandelier_bars(position["symbol"], entry_date, day, require_target=require_target))
    by_date = {bar["date"]: bar for bar in bars or []}
    previous = market_hours.last_trading_day(datetime.fromisoformat(day) - timedelta(days=1))
    # 行尾落后时继续补算；明确的停牌零量行也能证明行情已覆盖上一交易日。
    # 历史回看若已拿到目标日双口径，行尾本身已覆盖，不要求源补齐停牌占位。
    if previous is None or not (previous.date().isoformat() in by_date or day in by_date):
        raise ValueError(f"{position['symbol']} 日K未覆盖上一交易日")
    return _chandelier_levels_from_bars(position, day, by_date, supplied=fetch_bars is not None)


def _chandelier_levels_from_bars(position, day, by_date, *, supplied):
    """实盘与回放共用的开盘基准和历史风控线计算，不访问行情。"""
    import chandelier

    entry_date = position["entry_date"]
    target_bar = by_date.get(day) or {}
    confirmed = "scale" in target_bar
    target_scale = target_bar.get("scale", 1.0)
    entry_scale = by_date.get(entry_date, {}).get("scale", target_scale) / target_scale
    history = [b for b in by_date.values() if b["date"] < day]
    if target_scale != 1.0:
        history = [{**b, "high": b["high"] / target_scale, "low": b["low"] / target_scale}
                   if b["volume"] > 0 else b for b in history]
    entry = _chandelier_entry_price(position, by_date, day, target_scale, entry_scale)
    levels = chandelier.compute_levels(entry, position["atr_n"] * entry_scale, position["symbol"],
                                       history, day, entry_date)
    anchor = max((b for b in history if b["volume"] > 0), key=lambda b: b["date"], default={})
    levels.update(entry_scale=entry_scale, basis_entry=entry,
                  reference_close=anchor["close"] / target_scale if anchor.get("close") else None,
                  basis_verified=confirmed or supplied and not anchor.get("scale"))
    # 旧版绝对价快照可能已混入除权前的高水位；跨除权的存量仓用成套历史重建。
    asof = position.get("ch_asof") or ""
    # 前次快照后有加仓，按新均价和相同历史重算，不沿用旧均价的保本开关。
    changed = any(leg["side"] == "buy" and asof <= leg["date"] < day
                  for leg in position.get("legs") or [])
    if entry_date < asof <= day and not changed:
        if position.get("ch_entry_scale") or math.isclose(entry_scale, 1.0, abs_tol=1e-8):
            levels = chandelier.carry_forward(levels, position)
    return levels


_ch_retry_at = {}          # trade_id -> 最早可再取数的 epoch 秒


def _refresh_chandelier(now_dt, fetch_bars, persist, notify, heading, throttle):
    """重算当天还没有快照的吊灯持仓。收盘线相对上一份只升不降。"""
    import chandelier

    today = now_dt.strftime("%Y-%m-%d")
    now_ts = time.time()
    pending = []
    for p in trades.list_chandelier_positions(pending_for=today):
        if throttle and now_ts < _ch_retry_at.get(p["id"], 0):
            continue
        pending.append(p)
    if not pending:
        return []
    updated = []
    for p in pending:
        try:
            levels = chandelier_levels_for_day(p, today, fetch_bars, require_target=now_dt.hour >= 15)
        except Exception as e:
            if throttle:
                _ch_retry_at[p["id"]] = now_ts + CH_CATCHUP_RETRY_SEC
            log.warning(f"{heading} {p.get('symbol')} 失败: {e}")
            continue
        _ch_retry_at.pop(p["id"], None)
        if persist and not trades.save_chandelier_snapshot(p["id"], today, levels, expected=p):
            continue
        updated.append(_chandelier_notice_row(p, today, levels))
    if updated and notify:
        heading += " · 价位更新"
        md = chandelier.morning_lines(
            [with_symbol_name(row) for row in updated], now_dt.strftime("%Y-%m-%d %H:%M"), heading=heading,
        )
        _notify_monitor(heading, md, now_dt, has_intro=True)
    return updated


def check_chandelier_morning(now_dt=None, fetch_bars=None, persist=True, notify=True):
    """9:00–9:15 对每笔未平仓吊灯持仓重算一次，合并成一条通知。当天已写过快照的跳过。"""
    now_dt = now_dt or market_hours.now()
    if not _morning_window(now_dt):
        return []
    return _refresh_chandelier(
        now_dt, fetch_bars, persist, notify, "吊灯早盘", throttle=False,
    )


def catch_up_chandelier(now_dt=None, fetch_bars=None, persist=True, notify=True):
    """早盘窗口过后，给当天还没有快照的吊灯持仓补算。

    进程 9:15 后才起来、窗口内取数失败、或盘中才录入的仓，不再整日退回初始止损。
    取数失败 5 分钟后再试，避免每轮轮询都打行情。
    """
    now_dt = now_dt or market_hours.now()
    if _morning_window(now_dt) or not market_hours.is_trading_day(now_dt):
        return []
    t = now_dt.hour * 60 + now_dt.minute
    if t <= CH_MORNING_END[0] * 60 + CH_MORNING_END[1]:
        return []
    return _refresh_chandelier(
        now_dt, fetch_bars, persist, notify, "吊灯补算", throttle=True,
    )


def _wait_for_session(now):
    """休市等待。交易日 9:00 前把苏醒点落在早盘窗口里，避免 5 分钟一跳跨过 9:00–9:15。"""
    wait = min(market_hours.seconds_until_session(now), 300)
    if market_hours.is_trading_day(now):
        opening = now.replace(hour=9, minute=0, second=0, microsecond=0)
        if now < opening:
            wait = min(wait, max(5.0, (opening - now).total_seconds()))
    time.sleep(max(5.0, wait))


def _wait_for_updates(feed_obj, sub):
    """在下一次采样前消费池发布。采集线程只负责唤醒，绝不在发布锁里查库或推送。"""
    interval = feed_obj.poll_interval(sub.n_positions)
    if not sub.worker or not sub.watching:
        time.sleep(interval)
        return
    deadline = time.monotonic() + interval
    while sub.watching:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        sub.worker.wait(sub.revision, remaining)
        if time.monotonic() >= deadline or sub.worker.revision == sub.revision:
            return
        if not market_hours.in_session(market_hours.now(), strict=True):
            return
        _poll_once(feed_obj, subscription=sub, sample=False)


def _loop(get_af, fallback_quotes):
    global _feed
    _load_env()
    _feed = feed_mod.RestFeed(get_af, fallback_quotes=fallback_quotes)
    _set_status(running=True, backend=_feed.backend, last_error=None)
    log.info("持仓监控线程已启动")
    next_close_check = None
    close_through = None
    subscription = None
    while True:
        try:
            now = market_hours.now()
            # 吊灯补算和收盘核对也可能回源，先确认今天的日历可用。
            if not market_hours.calendar_available(now):
                subscription = None
                time.sleep(30)
                continue
            try:
                check_chandelier_morning(now)
            except Exception as e:
                log.warning(f"吊灯早盘失败: {e}")
            try:
                catch_up_chandelier(now)
            except Exception as e:
                log.warning(f"吊灯补算失败: {e}")
            through = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
            if through != close_through or next_close_check is None or now >= next_close_check:
                close_through = through
                next_close_check = now + timedelta(seconds=CH_CATCHUP_RETRY_SEC)
                try:
                    check_chandelier_final(now)
                except Exception as e:
                    log.warning("吊灯收盘核对失败: %s", e)
            if not market_hours.in_session(now, strict=True):
                subscription = None
                _wait_for_session(now)
                continue
            _check_hold_expire(now_dt=now)
            if subscription is None:
                subscription = _IntradaySubscription(quote_snapshots.current())
            # 按代码的 429 由 RestFeed 自己退避，不能挡住全池更新和定时采样。
            _poll_once(_feed, subscription=subscription)
            _set_status(in_backoff=_feed.in_backoff())
            _prune_alerts_daily(now)
            _wait_for_updates(_feed, subscription)
        except market_hours.CalendarUnavailable:
            subscription = None
            time.sleep(30)
        except Exception as e:
            _set_status(last_error=str(e))
            log.warning(f"循环异常: {e}")
            error_notify.notify_exception("monitor-loop", e)
            time.sleep(30)


def start_background(get_af, fallback_quotes=None):
    """daemon 线程。重复调用只起一次。"""
    global _thread
    if _thread is not None and _thread.is_alive():
        return _thread
    t = threading.Thread(
        target=_loop, args=(get_af, fallback_quotes),
        name="position-monitor", daemon=True,
    )
    t.start()
    _thread = t
    return t


# ── 回放校准 ──
def _end_time_ms(day: str) -> int:
    """该日 CST 15:00 对应的 UTC 毫秒时间戳 (与 build_daily_qfq_cache 同口径)。"""
    y, m, d = (int(x) for x in day.split("-"))
    cst_close = datetime(y, m, d, 15, 0, 0)
    return int((cst_close - datetime(1970, 1, 1)).total_seconds() * 1000) - 8 * 3600 * 1000


def _load_fixture(symbol, day):
    path = SCRIPT_DIR / "test" / "fixtures" / f"{symbol.replace('.', '_')}_{day}.json"
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_fixture(symbol, day, payload):
    d = SCRIPT_DIR / "test" / "fixtures"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{symbol.replace('.', '_')}_{day}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    log.info(f"已写入 {path}")


def fetch_replay_bars(af, symbol, day):
    """拉历史 1m (adjust=none), 只保留 day 当日。"""
    from af_intraday import market_of
    from af_limits import shared_endpoint_budget, try_hkus_kline_token
    if market_of(symbol) != "cn" and not try_hkus_kline_token():
        raise feed_mod.RateLimited("港美股 K 线额度已用完，请稍后重试")
    if not shared_endpoint_budget("kline_minute_batch").try_acquire():
        raise feed_mod.RateLimited("回放分钟 K 额度已用完，请稍后重试")
    dfs = af.klines.batch(
        [symbol], period="1m", count=240, adjust="none",
        to_dataframe=True, end_time=_end_time_ms(day),
    )
    df = (dfs or {}).get(symbol)
    if df is None or getattr(df, "empty", True):
        return []
    samples = feed_mod._df_to_samples(df, include_ohlc=True)
    day_samples = []
    prior_volume = 0
    for s in samples:
        dt = datetime.fromtimestamp(s["ts"], tz=_CST)
        if dt.strftime("%Y-%m-%d") != day:
            if dt.date().isoformat() < day:
                prior_volume = s["volume"]
            continue
        hm = dt.hour * 60 + dt.minute
        if hm < 9 * 60 + 30 or hm > 15 * 60:
            continue
        s = dict(s)
        s["volume"] -= prior_volume
        s["clock"] = dt.strftime("%H:%M")
        day_samples.append(s)
    return day_samples


def _replay_batch_position(pos, day):
    """将交易详情的历史首买日、全部成交转换为回放日当前连续持仓。"""
    # 导出的 ch_entry_date 可能属于回放日之后重开的仓位，仅在没有成交明细时作依据。
    latest_entry = pos.get("ch_entry_date")
    if pos.get("legs"):
        held, price, cycle = trades.batch_position([leg for leg in pos["legs"] if leg["date"] <= day])
        if not held:
            return False
        entry = cycle[0]["date"]
        pos.update(legs=cycle, entry_price=price)
    else:
        entry = latest_entry or pos.get("entry_date")
    if not entry:
        raise ValueError("回放批次吊灯需提供当前持仓首买日或成交明细")
    if entry >= day:
        return False
    pos.update(entry_date=entry, ch_entry_date=entry)
    # 清仓重开不继承上轮封板原因，历史回放也不能提前看见将来的触发。
    pending_day = pos.get("ch_pending_day")
    if ((pending_day and not entry < pending_day <= day)
            or (not pending_day and latest_entry and latest_entry != entry)):
        pos.update(ch_pending=None, ch_pending_day=None)
    return True


def _replay_batch_levels(pos, day, prior, final_bar):
    """优先按逐笔成本核算；缺历史时只采信当天的快照，不回退到账面止损。"""
    if pos.get("ch_pending"):
        # 已触发的退出只待开板，正式日 K 也可以确认，无须新一天的风控线。
        pos["ch_asof"] = day
        return True
    snapshot = pos.get("ch_asof") == day and _positive_number(pos.get("ch_stop")) is not None
    if not prior or not pos.get("legs"):
        if not snapshot:
            log.warning("%s %s 回放批次吊灯需提供成交明细和 prior_bars，或当天的吊灯快照，已跳过",
                        pos["symbol"], day)
        return snapshot
    try:
        by_date = {b["date"]: b for b in prior if b["date"] <= day}
        if not any(date < day for date in by_date):
            raise ValueError("prior_bars 未提供回放日前的日K")
        if final_bar and final_bar.get("date") == day and final_bar.get("scale"):
            by_date[day] = {"date": day, "scale": final_bar["scale"]}
        levels = _chandelier_levels_from_bars(pos, day, by_date, supplied=True)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        log.warning("%s %s 批次吊灯回放日K无法核算（%s），%s", pos["symbol"], day, exc,
                    "沿用当天快照" if snapshot else "已跳过")
        return snapshot
    # 只有历史倍率时，重算结果仍待昨收校准，不能覆盖当天已核验的实价线。
    if snapshot and pos.get("ch_basis_verified", True) and not levels["basis_verified"]:
        return True
    pos.update({f"ch_{k}": v for k, v in levels.items()}, ch_asof=day)
    return True


def _replay_chandelier(pos, day, bars, final_bar, limits, *, prior=None):
    """与实时监控共用三个判定入口；状态限于本次回放，不读取实盘去重记录。"""
    import chandelier

    if pos.get("type") == "batch":
        if not _replay_batch_levels(pos, day, prior, final_bar):
            return [], None, None
    else:
        if not pos.get("entry_date") or not pos.get("entry_price"):
            raise ValueError("回放吊灯持仓需提供 entry_date 和 entry_price")
        if prior is not None:
            levels = chandelier.compute_levels(pos["entry_price"], pos["atr_n"], pos["symbol"],
                                               prior, day, pos["entry_date"])
            pos.update({f"ch_{k}": v for k, v in levels.items()}, ch_asof=day)
        pos.setdefault("stop_loss", chandelier.initial_stop(pos["entry_price"], pos["atr_n"], pos["symbol"]))
    # 手填的 fixture 价位按当日实价；导出的快照有明确标记，沿用其复权校验。
    pos.setdefault("ch_basis_verified", True)
    seen = set()
    hits = []

    def record(clock, alerts):
        for alert in alerts:
            kind = alert["alert_type"]
            if kind in seen:
                continue
            seen.add(kind)
            if kind == "ch_pending":
                pos["ch_pending"] = alert["pending_reason"]
                pos["ch_pending_day"] = day
            elif kind == "ch_stop":
                pos["ch_pending"] = None
                pos["ch_pending_day"] = None
            hits.append({"clock": clock, "alert": alert})
            print(f"  {clock}  {kind:16s}  {alert['detail']}", flush=True)

    first_open = None
    day_high, day_low = -math.inf, math.inf
    prev_vol = 0
    for bar in bars:
        dt = datetime.fromtimestamp(bar["ts"], tz=_CST).replace(tzinfo=None)
        volume = _positive_number(bar.get("volume"))
        price = _positive_number(bar.get("price"))
        if dt.date().isoformat() != day or price is None or volume is None or volume <= prev_vol:
            continue
        prev_vol = volume
        first_open = first_open or _positive_number(bar.get("open")) or price
        day_high = max(day_high, _positive_number(bar.get("high")) or price, price)
        day_low = min(day_low, _positive_number(bar.get("low")) or price, price)
        metrics = {"price": price, "open": first_open, "high": day_high, "low": day_low,
                   "prev_close": pos.get("prev_close"), "volume": volume}
        if pos.get("ch_asof") == day:
            aligned = align_chandelier_quote(pos, metrics, day, persist=False)
            if aligned is None:
                continue
            pos = aligned
        alerts = _evaluate_chandelier_stop(pos, metrics, dt, limits)
        if not alerts and not pos.get("ch_pending"):
            alerts = evaluate_chandelier_close(pos, price, dt)
        record(dt.strftime("%H:%M"), alerts)
        if "ch_stop" in seen:
            break

    if final_bar and final_bar.get("date") == day and "ch_stop" not in seen and pos.get("ch_asof") == day:
        bar = {**final_bar, "limit_down": final_bar.get("limit_down") or limits.get("limit_down"),
               "prev_close": final_bar.get("prev_close") or pos.get("prev_close")}
        aligned = align_chandelier_quote(pos, bar, day, persist=False)
        if aligned is not None:
            pos = aligned
            had_preview = bool(seen & {"ch_close_1449", "ch_close_1454"})
            record("15:00", evaluate_chandelier_final(pos, bar, had_preview))
    return hits, pos.get("ch_pending"), pos.get("ch_pending_day")


def replay(spec_list, persist_fixture=True, position_overrides=None):
    """逐分钟回放 SYMBOL:YYYY-MM-DD。吊灯 fixture 用 position 提供当天同口径价位，
    或以 prior_bars 提供同口径历史；final_bar 是单独提供的正式日 K。
    批次须提供当天快照或 legs 和 prior_bars，分批买入从次日计入监控均价。
    position_overrides 以 symbol 或完整 spec 为键，可覆盖 fixture 中的持仓参数。
    """
    _load_env()
    af = None
    key = os.environ.get("AF_API_KEY", "")
    if key:
        try:
            from alphafeed import AlphaFeed
            af = AlphaFeed(api_key=key, timeout=float(os.environ.get("AF_TIMEOUT_SEC", "30")), max_retries=0)
        except Exception as e:
            log.warning(f"AlphaFeed 不可用: {e}")

    overrides = position_overrides or {}
    all_hits = {}
    pending_by_position = {}
    for spec in spec_list:
        if ":" not in spec:
            log.warning(f"跳过无效参数 {spec}, 需要 SYMBOL:YYYY-MM-DD")
            continue
        symbol, day = spec.split(":", 1)
        symbol, day = symbol.strip().upper(), day.strip()
        fixture = _load_fixture(symbol, day) or {}
        ov = {**fixture.get("position", {}), **overrides.get(symbol, {}),
              **overrides.get(f"{symbol}:{day}", {})}
        batch = chandelier_position(ov) and ov.get("type") == "batch"
        if batch and not _replay_batch_position(ov, day):
            all_hits[f"{symbol}:{day}"] = []
            continue
        bars = fixture.get("bars") or []
        fetched = False
        if not bars and af is not None:
            log.info(f"拉取 {symbol} {day} 1m ...")
            bars = fetch_replay_bars(af, symbol, day)
            fetched = bool(bars)
        final_bar = fixture.get("final_bar")
        if chandelier_position(ov) and not final_bar and af is not None:
            import market
            final_bar = market.get_final_daily_bars([symbol], day).get(symbol)
            fetched = fetched or bool(final_bar)
        if fetched and persist_fixture:
            payload = {**fixture, "symbol": symbol, "day": day, "bars": bars}
            if final_bar:
                payload["final_bar"] = final_bar
            _save_fixture(symbol, day, payload)

        if chandelier_position(ov):
            pos = {**ov, "symbol": symbol}
            # 加仓会改变账面均价，但不会撤销同一轮持仓已触发的退出。
            identity = ("batch", pos.get("id")) if batch else pos.get("entry_price")
            key_pos = (symbol, pos.get("entry_date"), identity, pos["atr_n"])
            previous = pending_by_position.get(key_pos)
            if previous and previous[0] < day and previous[1] and not pos.get("ch_pending"):
                pos["ch_pending"], pos["ch_pending_day"] = previous[1], previous[2]
            hits, pending, pending_day = _replay_chandelier(
                pos, day, bars, final_bar, {"limit_down": ov.get("limit_down")},
                prior=fixture.get("prior_bars"))
            pending_by_position[key_pos] = day, pending, pending_day
            all_hits[f"{symbol}:{day}"] = hits
            print(f"[Replay] {symbol} {day}: {len(hits)} 次触发 / {len(bars)} 根", flush=True)
            continue
        if not bars:
            log.warning(f"{symbol} {day} 无数据 (无 fixture 且未拉到 K 线)")
            continue

        # 默认风控价: 用当日高低点附近, 保证能测到规则; 调用方可覆盖
        highs = max(b["price"] for b in bars)
        lows = min(b["price"] for b in bars)
        open_px = bars[0]["price"]
        pos = {
            "symbol": symbol,
            "name": ov.get("name") or symbol,
            "entry_price": ov.get("entry_price", open_px),
            "stop_loss": ov.get("stop_loss", lows * 0.995),
            "take_profit": ov.get("take_profit", highs * 0.995),
            "breakeven": ov.get("breakeven", open_px),
            "quantity": 100,
            "user_id": 0,
        }
        limit_up = ov.get("limit_up")
        if limit_up is None and len(bars) > 0:
            # 回放没有 instruments, 用当日最高价近似涨停 (仅用于 near-limit 测试)
            limit_up = highs
        limits = {"limit_up": limit_up, "limit_down": ov.get("limit_down")}

        hits = []
        last_fired = {}  # in-memory throttle
        cum = []
        for i, bar in enumerate(bars):
            cum.append({"ts": bar["ts"], "price": bar["price"], "volume": bar["volume"]})
            dt = datetime.fromtimestamp(bar["ts"], tz=_CST).replace(tzinfo=None)
            elapsed = market_hours.session_elapsed_minutes(dt)
            metrics = compute_metrics(
                cum, now_ts=bar["ts"], session_elapsed_min=elapsed, open_price=open_px,
            )
            alerts = evaluate_alerts(pos, metrics, limits=limits, depth=None, now_dt=dt)
            for a in alerts:
                key_a = a["alert_type"]
                prev = last_fired.get(key_a)
                last_row = None
                if prev is not None:
                    last_row = {
                        "trade_date": prev.strftime("%Y-%m-%d"),
                        "fired_at": prev.isoformat(timespec="seconds"),
                    }
                if not should_fire(0, symbol, key_a, now_dt=dt, last=last_row):
                    continue
                last_fired[key_a] = dt
                clock = bar.get("clock") or dt.strftime("%H:%M")
                hits.append({"clock": clock, "alert": a})
                print(f"  {clock}  {a['alert_type']:16s}  {a['detail']}", flush=True)
        print(f"[Replay] {symbol} {day}: {len(hits)} 次触发 / {len(bars)} 根", flush=True)
        all_hits[f"{symbol}:{day}"] = hits
    return all_hits


def main():
    parser = argparse.ArgumentParser(description="持仓价格监控")
    parser.add_argument(
        "--replay", nargs="+", metavar="SYM:YYYY-MM-DD",
        help="离线回放 1m K 线, 打印告警触发时刻",
    )
    parser.add_argument("--once", action="store_true", help="只跑一轮 (需在交易时段)")
    args = parser.parse_args()
    _load_env()
    from logger import configure as _log_configure
    _log_configure()
    if args.replay:
        replay(args.replay)
        return
    trades.init_db()

    def _get_af():
        from alphafeed import AlphaFeed
        key = os.environ.get("AF_API_KEY", "")
        if not key:
            raise RuntimeError("未设置 AF_API_KEY")
        return AlphaFeed(api_key=key, timeout=float(os.environ.get("AF_TIMEOUT_SEC", "30")), max_retries=0)

    if args.once:
        f = feed_mod.RestFeed(_get_af)
        now = market_hours.now()
        if not market_hours.calendar_available(now):
            raise SystemExit("交易日历不可用，已暂停本轮监控")
        check_chandelier_morning(now)
        catch_up_chandelier(now)
        final = check_chandelier_final(now)
        hold_fired = _check_hold_expire(now_dt=now)
        fired = _poll_once(f) if market_hours.in_session(now) else []
        log.info(
            f"本轮触发 {len(fired)} 条价格告警 / {len(hold_fired)} 条到期提醒 / {len(final)} 条收盘核对"
        )
        return

    start_background(_get_af)
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        log.info("已停止")


if __name__ == "__main__":
    main()
