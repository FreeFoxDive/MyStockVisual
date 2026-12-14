# -*- coding: utf-8 -*-
"""吊灯持仓的价位。历史高低、买入价和 N 在同一价格口径内计算。

盘中止损：保本未开用初始止损（主板 1.5N，创业板/科创板 ×1.2），已开用保本价。
保本价在买入时定死：max(买入价+0.6N, 买入价×1.004)。
保本开关：截至昨天的最高价到过买入价+2.2N。买入当日的最高价不计入。
收盘线：从初始止损起，每个有量交易日开盘前按
max(昨线, 截至昨天最高价−2.8N, 前 20 个有量交易日最低价) 只升不降，
再与当天的盘中止损取高。20 日最低回落时线不跟着往下。
停牌（成交量≤0）不抬最高价、不进 20 日窗口、不计入持有天数。
持有满 15 个有量交易日（不含买入当日）则今天收盘卖。
"""
from __future__ import annotations

if __package__:
    from .monitor_format import AMBER, BLUE, GREEN, PURPLE, card, display_price, field, md_text, strong
else:
    from monitor_format import AMBER, BLUE, GREEN, PURPLE, card, display_price, field, md_text, strong

STOP_MULT = 1.5
GEM_STOP_FACTOR = 1.2
TRAIL_MULT = 2.8
LOW_WINDOW = 20
BE_TRIGGER_N = 2.2
BE_OFFSET_N = 0.60
BE_FRICTION = 0.004          # 买入价 × (1 + 0.003 + 0.001)
HOLD_MAX = 15

REASON_TRAIL = "吊灯回撤"
REASON_LOW = "20日新低"
REASON_STOP = "初始止损"
REASON_BE = "保本"


def gem_board(code) -> bool:
    return str(code).split(".")[0].zfill(6).startswith(("30", "68"))


def stop_mult(code) -> float:
    return round(STOP_MULT * (GEM_STOP_FACTOR if gem_board(code) else 1.0), 4)


def _px(v) -> float:
    return round(float(v) + 1e-10, 3)


def initial_stop(entry, n, code) -> float:
    return _px(float(entry) - stop_mult(code) * float(n))


def breakeven_price(entry, n) -> float:
    entry = float(entry)
    n = float(n)
    return _px(max(entry + BE_OFFSET_N * n, entry * (1.0 + BE_FRICTION)))


def _traded(bars):
    out = []
    for b in bars or []:
        try:
            vol = float(b.get("volume") or 0)
        except (TypeError, ValueError):
            vol = 0.0
        if vol <= 0:
            continue
        day = str(b.get("date") or "")[:10]
        if len(day) != 10:
            continue
        try:
            high = float(b["high"])
            low = float(b["low"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"date": day, "high": high, "low": low})
    out.sort(key=lambda x: x["date"])
    return out


def compute_levels(entry, n, code, bars, today, entry_date) -> dict:
    """早盘用：bars、entry、n 在同一价格口径，日期为 YYYY-MM-DD。

    只使用 date < today 的有量 K。今天还没走完，不拿今天的高低价抬线。
    收盘线逐日只升不降。
    """
    entry = float(entry)
    n = float(n)
    today = str(today)[:10]
    entry_date = str(entry_date)[:10]
    # 判定用原始精度，尤以跨除权换算后常见；只在展示/报单时取报价小数位。
    hard = entry - stop_mult(code) * n
    be_px = max(entry + BE_OFFSET_N * n, entry * (1.0 + BE_FRICTION))
    prior = [b for b in _traded(bars) if b["date"] < today]
    after = [b for b in prior if b["date"] > entry_date]
    hh = entry
    # 买入之后每个交易日开盘时的「前 20 日最低」，留下其中最高的那次。
    raised_low = None
    for i, b in enumerate(prior):
        if b["date"] <= entry_date:
            continue
        window = prior[max(0, i - LOW_WINDOW):i]
        if window:
            low20 = min(x["low"] for x in window)
            if raised_low is None or low20 > raised_low:
                raised_low = low20
        if b["high"] > hh:
            hh = b["high"]
    if prior and today > entry_date:
        low20 = min(x["low"] for x in prior[-LOW_WINDOW:])
        if raised_low is None or low20 > raised_low:
            raised_low = low20
    armed = hh + 1e-9 >= entry + BE_TRIGGER_N * n
    intra = be_px if armed else hard
    close = intra
    reason = REASON_BE if armed else REASON_STOP
    trail = hh - TRAIL_MULT * n
    if trail > close + 1e-9:
        close, reason = trail, REASON_TRAIL
    if raised_low is not None and raised_low > close + 1e-9:
        close, reason = raised_low, REASON_LOW
    counts_today = today > entry_date
    held = len(after) + (1 if counts_today else 0)
    return {
        "stop": intra,
        "initial_stop": hard,
        "breakeven": be_px,
        "armed": bool(armed),
        "close": close,
        "reason": reason,
        "held": held,
        "expire": bool(counts_today and held >= HOLD_MAX),
    }


def carry_forward(levels, previous) -> dict:
    """上一份快照只升不降。K 线没拉全时，不让收盘线或保本开关退回去。

    previous 用持仓行的 ch_asof / ch_close / ch_reason / ch_armed。
    没有上一份，或买入价、N 变更后快照已清空（ch_asof 为空），原样返回。
    """
    out = dict(levels)
    if not previous or not previous.get("ch_asof") or previous.get("ch_close") is None:
        return out
    if previous.get("ch_armed") and not out["armed"]:
        out["armed"] = True
        out["stop"] = out["breakeven"]
    # 送转除息后昨日的绝对线也要换到今日的单位，再执行「只升不降」。
    prev_scale = float(previous.get("ch_entry_scale") or 1)
    prev_close = float(previous["ch_close"]) * float(out.get("entry_scale", 1)) / prev_scale
    if prev_close > float(out["close"]) + 1e-9:
        out["close"] = prev_close
        if previous.get("ch_reason"):
            out["reason"] = previous["ch_reason"]
    if float(out["stop"]) > float(out["close"]) + 1e-9:
        out["close"] = out["stop"]
        out["reason"] = REASON_BE if out["armed"] else REASON_STOP
    return out


def level_lines(row, *, merged_with=None, close_line_shown=False):
    """展示已保存快照。触发提醒已有持仓结论和止损比较，补充其余已确认价位。"""
    if row.get("pending"):
        return [strong("已触发退出，等待开板", GREEN),
                f"原触发条件 {md_text(row['pending'])}"]

    first = row["held"] == 0
    verified = first or row.get("basis_verified", True)
    lines = []
    if merged_with:
        lines.append(strong("今日监控价位已确认"))
    elif first:
        lines.extend([strong("建仓当日，尚未启用监控", AMBER), "下一交易日起检查止损"])
    elif row["expire"]:
        lines.extend([strong(f"今日有成交则持满 {row['held']} 日", PURPLE), "到期退出待收盘确认"])
    else:
        lines.append("今日有成交则为持仓第 " + strong(f"{row['held']} 日", PURPLE))

    # 持有日按有量交易日统计，不依赖当日价格口径。
    if not verified:
        lines.extend(["", strong("价格待核验", AMBER), "校准后补发有效监控价位"])

    if row.get("batch_price") is not None:
        average = display_price(row["batch_price"])
        lines.extend(["", field("持仓成交均价", average, BLUE)])
        basis = row.get("basis_entry")
        if verified and basis is not None:
            lines.append(field("试算基准" if first else "当日监控基准", display_price(basis), PURPLE))
        if row.get("added_today"):
            lines.append("今日加仓，" + strong("新均价下一交易日生效", PURPLE))
        elif verified and basis is not None and display_price(basis) != average:
            lines.append("已按各笔成交日换算至当日价格")
    if not verified:
        return lines

    stop = display_price(row["stop"])
    name = "保本止损" if row["armed"] else "初始止损"
    lines.append("")
    if first:
        lines.append(field(f"{name}线（试算）", stop, BLUE))
    elif merged_with not in ("ch_stop", "ch_pending"):
        lines.append(f"{name}条件")
        lines.append("盘中最低价 ≤ " + strong(stop, GREEN))
    lines.append(field("保本保护", "已启用" if row["armed"] else "未启用"))
    # 跌破收盘线与持仓到期可同时发生。只省略预警正文已经列出的收盘线。
    if close_line_shown:
        return lines
    if row["close"] > row["stop"]:
        lines.extend(["", field("收盘线" + ("（试算）" if first else ""), display_price(row["close"]), BLUE),
                      "主导防线 " + md_text(row["reason"])])
        if not first and not merged_with:
            lines.append("收盘价 ＜ 收盘线时确认退出")
    else:
        lines.append("收盘线与止损线相同")
    return lines


def morning_lines(rows, when_text, heading="吊灯早盘", *, confirmed=False) -> str:
    """早盘、补算与盘中校准只更新价位，不据此宣告止损。"""
    ordered = sorted(rows, key=lambda r: (r.get("username") or "", r.get("user_id") or 0))
    entries = [(r.get("username") or "", r, level_lines(r)) for r in ordered]
    intro = "已按当日行情校准监控价位。" if confirmed else "仅更新监控价位，本次不判断止损。"
    return card(heading, when_text, entries, icon="🛡️", intro=strong(intro))
