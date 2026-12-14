"""日频基金份额账及成交回合统计。资金流水使用整数分，估值与业绩均可重放。"""
from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import fmean, stdev
from math import sqrt

if __package__:
    from . import market_hours, trades
    from .weekly_errors import Reason, ValidationError
else:
    import market_hours
    import trades
    from weekly_errors import Reason, ValidationError


INFLOWS = {"deposit", "transfer_in"}
OUTFLOWS = {"withdraw", "transfer_out"}
EXTERNAL = INFLOWS | OUTFLOWS


def cash_effect(cash, flow):
    kind, amount = flow["kind"], flow["cents"]
    if kind == "reconcile":
        # An absolute broker balance, inclusive of any earlier flow.
        return amount
    if kind in OUTFLOWS or kind == "fee":
        return cash - amount
    if kind in INFLOWS or kind == "income":
        return cash + amount
    return cash


def cash_balance(initial, flows):
    balance = initial
    for flow in flows:
        balance = cash_effect(balance, flow)
        if balance < 0:
            raise ValidationError(Reason.INSUFFICIENT_CASH)
    return balance


def replay(initial, flows, marks):
    """Rebuild from ordered flows, never from the previous run's NAV.

    An unconfirmed mark is skipped unless an external flow actually needs
    that price. Then later NAVs must wait for the missing price. Cash always
    reflects the reconciled broker balance, independent of the NAV status.
    """
    cash = net = units = initial
    nav = peak = 1.
    by_day = defaultdict(list)
    for f in flows:
        by_day[f["at"][:10]].append(f)
    history = []
    market, pending = 0, []
    blocked = False
    first_mark = min(marks, default=None)
    for day in sorted(set(by_day) | set(marks)):
        mark = marks.get(day)
        trade_day = bool(mark) or market_hours.is_trading_day(day)
        # Cash received during a trading day gets that close's pre-flow NAV.
        opening = deferred = 0
        for f in by_day[day]:
            change = cash_effect(cash, f) - cash
            cash += change
            if f["kind"] not in EXTERNAL:
                continue
            net += change
            if trade_day and f["at"][11:16] >= "09:30":
                deferred += change
            else:
                opening += change
        if opening and first_mark and first_mark < day and units > 1e-6:
            # An opening / holiday transfer uses the preceding trading
            # session's NAV. A chronological repair may change that NAV.
            prior = market_hours.last_trading_day(date.fromisoformat(day) - timedelta(days=1))
            if prior:
                anchor = prior.date().isoformat()
                if first_mark <= anchor and not marks.get(anchor, {}).get("valid"):
                    blocked = True
                    if anchor not in pending:
                        pending.append(anchor)
        if not blocked:
            units += opening / nav
        valid = bool(mark and mark["valid"])
        # Prior to a portfolio's first valuation we use the starting unit
        # price. Once running, never silently price a flow on stale NAV.
        if deferred and not valid and first_mark and first_mark <= day:
            blocked = True
            pending.append(day)
        elif mark is not None and not valid:
            pending.append(day)
        if valid:
            market = mark["market"]
        if blocked:
            continue
        pre_flow = cash + market - deferred
        if units > 1e-6 and pre_flow > 0 and valid:
            nav = pre_flow / units
        if deferred and nav > 0:
            units += deferred / nav
        if abs(units) < 1e-6:
            units = 0
        if valid:
            if units < 0 or (not units and cash + market > 0):
                pending.append(day)
                blocked = True
                continue
            peak = max(peak, nav)
            value = market + cash
            if not units and not value and nav == (history[-1]["nav"] if history else 1):
                continue  # Zero-unit pause does not dilute strategy returns.
            history.append(dict(date=day, equity=value / 100, cash=cash / 100,
                                market_value=market / 100, net_invested=net / 100,
                                pnl=(value - net) / 100, nav=nav, units=units / 100,
                                drawdown=nav / peak - 1, exposure=market / value if value else 0.,
                                position_mode=mark["mode"]))
    return dict(cash=cash / 100, nav=None if blocked else nav,
                units=None if blocked else units / 100, net_invested=net / 100,
                pnl=(cash + market - net) / 100, market_value=market / 100,
                equity=(cash + market) / 100, net_return=None if blocked else nav - 1,
                exposure=market / (cash + market) if cash + market else 0.,
                history=history, unconfirmed_dates=pending)


def _close_reason(reason):
    if reason in ("stop", "初始止损") or "止损" in reason:
        return "stops"
    if reason == "trail" or "止盈" in reason:
        return "trailing_exits"
    if reason in ("rebalance", "market_cash", "调仓换股"):
        return "weekly_exits"
    return "other_exits"


def trade_returns(fills, fees, exit_signals):
    """Closed symbol cycles, even when a holding spans several simple/batch trades."""
    costs, exits = [], []
    active = defaultdict(lambda: [0, 0., 0., ""])
    for f in fills:
        symbol, day, side = f["symbol"], f["date"], f["side"]
        qty, price = f["qty"], f["price"]
        fee = trades._calc_side_fees(symbol, side, price, qty, fees)["total"]
        costs.append((day, fee))
        cycle = active[symbol]
        cycle[2] -= fee
        if side == "buy":
            if cycle[0] == 0:
                cycle[3] = day
            cycle[0] += qty
            cycle[1] += qty * price
            cycle[2] -= qty * price
        else:
            cycle[0] -= qty
            cycle[2] += qty * price
            if cycle[0] == 0 and cycle[1] > 0:
                reason = f.get("reason") or ""
                if _close_reason(reason) == "other_exits":
                    reason = next((r for d, r in reversed(exit_signals.get(symbol, []))
                                   if cycle[3] <= d < day), reason)
                exits.append((day, cycle[2] / cycle[1], _close_reason(reason)))
                del active[symbol]
    return costs, exits


def _metrics(rows, anchor, costs, exits, first, last):
    nav = [anchor] + [row["nav"] for row in rows]
    returns = [b / a - 1. for a, b in zip(nav, nav[1:]) if a > 0]
    vol = stdev(returns) if len(returns) > 1 else None
    values = [r for d, r, _ in exits if first <= d <= last]
    counts = Counter(reason for d, _, reason in exits if first <= d <= last)
    wins = [v for v in values if v > 0]
    losses = [-v for v in values if v < 0]
    peak, mdd = nav[0], 0.
    for n in nav[1:]:
        peak = max(peak, n)
        mdd = min(mdd, n / peak - 1.)
    change = nav[-1] / nav[0]
    try:
        annualized = change ** (252 / len(returns)) - 1 if returns else None
    except OverflowError:
        annualized = None
    return dict(net_return=change - 1, cagr=annualized, max_drawdown=mdd,
                sharpe=fmean(returns) * sqrt(252) / vol if vol and vol > 1e-12 else None,
                avg_exposure=fmean(r["exposure"] for r in rows) if rows else None,
                sessions=len(rows), closed_trades=len(values),
                win_rate=len(wins) / len(values) if values else None,
                payoff_ratio=fmean(wins) / fmean(losses) if wins and losses else None,
                ev=fmean(values) if values else None,
                fees=round(sum(f for d, f in costs if first <= d <= last), 2),
                stops=counts["stops"], trailing_exits=counts["trailing_exits"],
                weekly_exits=counts["weekly_exits"], other_exits=counts["other_exits"])


def performance(account, fees, exits):
    rows = account["history"]
    costs, closed = trade_returns(account["trades"], fees, exits)
    # A manually recorded fee on a day replaces estimated brokerage on that day.
    posted = [(f["at"][:10], f["amount"]) for f in account["flows"] if f["kind"] == "fee"]
    charged_days = {d for d, _ in posted}
    costs = [(d, f) for d, f in costs if d not in charged_days] + posted
    account["stats"] = _metrics(rows, 1., costs, closed, "", date.max.isoformat())
    stages = account["stages"] = []
    begin, anchor = 0, 1.
    for i, row in enumerate(rows):
        if i + 1 < len(rows) and row["position_mode"] == rows[i + 1]["position_mode"]:
            continue
        first, last = rows[begin]["date"], row["date"]
        metrics = _metrics(rows[begin:i + 1], anchor, costs, closed, first, last)
        stages.append(dict(start=first, end=last, position_mode=row["position_mode"], **metrics))
        begin, anchor = i + 1, row["nav"]
