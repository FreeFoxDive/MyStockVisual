"""Visual 周频策略账本。由登录用户维护本金和现金，选股服务只发布估值和计划。"""
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import heapq
import json
import math

if __package__:
    from . import market_hours, trades, weekly_ledger as ledger
    from .weekly_errors import Reason, ValidationError
else:
    import market_hours
    import trades
    import weekly_ledger as ledger
    from weekly_errors import Reason, ValidationError


TOP = {"broad": 2, "sector": 3, "stock": 10}
MODES = ("half_kelly", "equal_weight")


class ConflictError(ValidationError):
    """A client used a stale account snapshot or reused an id for new data."""


def init_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS weekly_accounts(
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        strategy TEXT NOT NULL, model_id INTEGER NOT NULL REFERENCES models(id),
        initial_cents INTEGER NOT NULL, position_mode TEXT NOT NULL, cap REAL NOT NULL,
        pending_mode TEXT, pending_cap REAL, revision INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, PRIMARY KEY(user_id,strategy), UNIQUE(user_id,model_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS weekly_flows(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, strategy TEXT NOT NULL,
        kind TEXT NOT NULL, cents INTEGER NOT NULL, at TEXT NOT NULL, created_at TEXT NOT NULL,
        request_id TEXT NOT NULL, note TEXT NOT NULL, fill_hash TEXT, peer TEXT,
        FOREIGN KEY(user_id,strategy) REFERENCES weekly_accounts(user_id,strategy) ON DELETE CASCADE)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS weekly_flows_by_time
        ON weekly_flows(user_id,strategy,at,id)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS weekly_marks(
        user_id INTEGER NOT NULL, strategy TEXT NOT NULL, as_of TEXT NOT NULL,
        market INTEGER NOT NULL, mode TEXT NOT NULL, holdings TEXT NOT NULL, fill_hash TEXT NOT NULL,
        PRIMARY KEY(user_id,strategy,as_of),
        FOREIGN KEY(user_id,strategy) REFERENCES weekly_accounts(user_id,strategy) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS weekly_plans(
        user_id INTEGER NOT NULL, strategy TEXT NOT NULL, as_of TEXT NOT NULL,
        next_open TEXT NOT NULL, plan TEXT NOT NULL, flow_id INTEGER NOT NULL,
        PRIMARY KEY(user_id,strategy,as_of),
        FOREIGN KEY(user_id,strategy) REFERENCES weekly_accounts(user_id,strategy) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS weekly_requests(
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        operation TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL, reply TEXT,
        PRIMARY KEY(user_id,operation,request_id))""")
    if "reply" not in {r[1] for r in conn.execute("PRAGMA table_info(weekly_requests)")}:
        conn.execute("ALTER TABLE weekly_requests ADD COLUMN reply TEXT")


@contextmanager
def _db(write=False):
    conn = trades.get_conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
    finally:
        conn.close()


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_dump(value).encode()).hexdigest()


def _repeated(conn, user_id, operation, payload):
    key = payload.get("request_id")
    if not isinstance(key, str) or not key.strip() or len(key) > 160:
        raise ValidationError(Reason.INVALID_REQUEST_ID)
    args = (user_id, operation, key)
    previous = conn.execute("""SELECT digest FROM weekly_requests
        WHERE user_id=? AND operation=? AND request_id=?""", args).fetchone()
    fingerprint = _digest(payload)
    if previous:
        if previous[0] != fingerprint:
            raise ConflictError(Reason.REUSED_REQUEST_ID)
        return True
    conn.execute("""INSERT INTO weekly_requests(user_id,operation,request_id,digest)
                    VALUES(?,?,?,?)""", (*args, fingerprint))
    return False


def _money(value, zero=False):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > 10**12:
            raise ValidationError(Reason.AMOUNT_OUT_OF_RANGE)
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except InvalidOperation as exc:
        raise ValidationError(Reason.INVALID_AMOUNT) from exc
    if cents == 0 and not zero:
        raise ValidationError(Reason.NONPOSITIVE_AMOUNT)
    return cents


def _strategy(payload):
    if not isinstance(payload, dict) or str(payload.get("strategy")) not in TOP:
        raise ValidationError(Reason.UNKNOWN_STRATEGY)
    return payload["strategy"]


def _settings(data, strategy, current):
    mode = data.get("position_mode", current.get("position_mode", "half_kelly"))
    cap = data.get("max_position_weight", current.get("cap", 1 / TOP[strategy]))
    if mode not in MODES or type(cap) not in (int, float) or not 0 < cap <= 1:
        raise ValidationError(Reason.INVALID_POSITION_SETTINGS)
    return mode, cap


def _bound(conn, uid, strategy):
    row = conn.execute("""SELECT a.*,m.name model_name,m.active FROM weekly_accounts a
        JOIN models m ON m.id=a.model_id WHERE a.user_id=? AND a.strategy=?""",
        (uid, strategy)).fetchone()
    return dict(row) if row else None


def _weekly_symbol(code):
    symbol = code.upper()
    if symbol.isdigit() and len(symbol) == 6:
        symbol += (".SH" if symbol.startswith(("5","6")) else
                   ".BJ" if symbol.startswith(("4","8","92")) else ".SZ")
    return symbol


def _fills(conn, account):
    rows = [dict(r) for r in conn.execute("""SELECT * FROM trades
        WHERE user_id=? AND model_id=? AND type IN ('simple','batch') ORDER BY id""",
        (account["user_id"], account["model_id"]))]
    trades.attach_batch_legs(conn, rows)
    result = []
    for row in rows:
        symbol = _weekly_symbol(row["symbol"])
        if row["type"] == "batch":
            legs = trades._ordered_batch_legs(row["legs"])
        else:
            legs = [dict(side="buy", price=row["entry_price"], quantity=row["quantity"],
                         date=row["entry_date"], time=row["entry_time"], reason=row["entry_reason"])]
            if row["status"] == "closed":
                legs.append(dict(side="sell", price=row["exit_price"], quantity=row["quantity"],
                                 date=row["exit_date"], time=row["exit_time"], reason=row["exit_reason"]))
        for leg in legs:
            result.append(dict(symbol=symbol, trade_id=row["id"], name=row["name"],
                               date=leg["date"], time=leg["time"] or "", side=leg["side"],
                               price=leg["price"], qty=leg["quantity"], reason=leg["reason"] or ""))
    # Keep recorded position within a batch for equal timestamps. Leg rowids
    # are replaced by edit operations, so they are not part of the ledger.
    grouped = defaultdict(list)
    for i, fill in enumerate(result):
        grouped[fill["symbol"]].append(dict(fill, id=i, quantity=fill["qty"]))
    # Keep the valid legacy order for a trade date with missing timestamps.
    ordered = [trades._ordered_batch_legs(group) for group in grouped.values()]
    return [result[leg["id"]] for leg in heapq.merge(*ordered, key=trades._leg_chronology)]


def _fill_hash(fills, daily=None):
    """Optional end-of-day prefixes permit a single pass over the fill ledger."""
    digest = hashlib.sha256()
    for f in fills:
        fields = [f[k] for k in ("symbol", "date", "time", "side", "price", "qty")]
        digest.update(_dump(fields).encode())
        if daily is not None:
            daily[f["date"]] = digest.hexdigest()
    return digest.hexdigest()


def _version(account, fills):
    return _digest([account["user_id"], account["strategy"], account["revision"],
                    account["active"], _fill_hash(fills)])


def _check_version(account, fills, data):
    if _version(account, fills) != data.get("version"):
        raise ConflictError(Reason.STALE_VERSION)


def _flows(conn, uid, strategy):
    return [dict(r) for r in conn.execute("""SELECT * FROM weekly_flows
        WHERE user_id=? AND strategy=? ORDER BY at, id""", (uid, strategy))]


def _confirmed(flows, fills):
    last = next((f["fill_hash"] for f in reversed(flows) if f["kind"] == "reconcile"), None)
    return _fill_hash(fills) == last if last else not fills


def _touch(conn, uid, strategy):
    conn.execute("UPDATE weekly_accounts SET revision=revision+1 WHERE user_id=? AND strategy=?",
                 (uid, strategy))


def configure(user_id, payload):
    strategy = _strategy(payload)
    with _db(True) as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValidationError(Reason.ACCOUNT_NOT_FOUND)
        a = _bound(conn, user_id, strategy)
        model = payload.get("model_id", a["model_id"] if a else None)
        if type(model) is not int or not 0 < model < 2**63 or not conn.execute(
                "SELECT 1 FROM models WHERE active=1 AND id=?", (model,)).fetchone():
            raise ValidationError(Reason.INACTIVE_MODEL)
        if conn.execute("""SELECT 1 FROM weekly_accounts
                WHERE user_id=? AND model_id=? AND strategy<>?""", (user_id, model, strategy)).fetchone():
            raise ValidationError(Reason.MODEL_ALREADY_BOUND)
        mode, cap = _settings(payload, strategy, a or {})
        if not a:
            amount = _money(payload.get("initial_capital", 200000))
            conn.execute("""INSERT INTO weekly_accounts
                (user_id,strategy,model_id,initial_cents,position_mode,cap,created_at)
                VALUES(?,?,?,?,?,?,?)""", (user_id, strategy, model, amount, mode, cap, trades._now_iso()))
        else:
            fills = _fills(conn, a)
            _check_version(a, fills, payload)
            used = bool(fills or conn.execute("""SELECT 1 FROM weekly_marks
                WHERE user_id=? AND strategy=? LIMIT 1""", (user_id, strategy)).fetchone())
            initial = a["initial_cents"]
            if "initial_capital" in payload:
                amount = _money(payload["initial_capital"])
                if amount != initial and (used or _flows(conn, user_id, strategy)):
                    raise ValidationError(Reason.CAPITAL_CHANGE_REQUIRES_FLOW)
                initial = amount
            if model != a["model_id"] and used:
                raise ValidationError(Reason.MODEL_CHANGE_BLOCKED)
            active = (a["position_mode"], a["cap"]) if used else (mode, cap)
            if {"position_mode", "max_position_weight"}.isdisjoint(payload):
                pending = (a["pending_mode"], a["pending_cap"])
            else:
                pending = (None, None) if active == (mode, cap) else (mode, cap)
            conn.execute("""UPDATE weekly_accounts SET model_id=?,initial_cents=?,position_mode=?,cap=?,
                pending_mode=?,pending_cap=?,revision=revision+1 WHERE user_id=? AND strategy=?""",
                (model, initial, *active, *pending, user_id, strategy))
    return {"ok": True}


def _timestamp(value, now):
    if value in ("", None):
        return now
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ValidationError(Reason.INVALID_FLOW_TIME) from exc
    if moment.tzinfo is not None or moment > datetime.fromisoformat(now):
        raise ValidationError(Reason.FLOW_TIME_OUT_OF_RANGE)
    return moment.isoformat(timespec="seconds")


def record_flow(user_id, payload):
    strategy = _strategy(payload)
    kind = payload.get("kind")
    if kind not in ("deposit","withdraw","transfer","fee","income","reconcile","correct_initial"):
        raise ValidationError(Reason.INVALID_FLOW_KIND)
    cents = _money(payload.get("amount"), zero=kind == "reconcile")
    to = payload.get("to_strategy") if kind == "transfer" else None
    if kind == "transfer" and (str(to) not in TOP or to == strategy):
        raise ValidationError(Reason.INVALID_TRANSFER_TARGET)
    note = payload.get("note") or ""
    if not isinstance(note, str) or len(note) > 500:
        raise ValidationError(Reason.NOTE_TOO_LONG)
    with _db(True) as conn:
        if _repeated(conn, user_id, "flow", payload):
            return {"ok": True, "duplicate": True}
        now = trades._now_iso()
        at = _timestamp(payload.get("at"), now)
        legs = [(strategy, kind, None)] if not to else [
            (strategy, "transfer_out", to), (to, "transfer_in", strategy)]
        for owner, action, peer in legs:
            a = _bound(conn, user_id, owner)
            if not a:
                raise ValidationError(Reason.FLOW_REQUIRES_BINDING)
            fills = _fills(conn, a)
            if owner == strategy:
                _check_version(a, fills, payload)
            flows = _flows(conn, user_id, owner)
            if action in ledger.OUTFLOWS and not _confirmed(flows, fills):
                raise ValidationError(Reason.CASH_NOT_CONFIRMED)
            initial = a["initial_cents"]
            if action == "correct_initial":
                note = f"原本金 {initial / 100:.2f} 元。{note}"
                initial = cents
                conn.execute("UPDATE weekly_accounts SET initial_cents=? WHERE user_id=? AND strategy=?",
                             (initial, user_id, owner))
            fingerprint = None
            if action == "reconcile":
                fingerprint = _fill_hash([f for f in fills if
                    f["date"] < at[:10] or (f["date"] == at[:10] and (f["time"] or "00:00") <= at[11:])])
                # A reload may issue a fresh request id for the same broker
                # observation. Do not coalesce across fills, intervening flows
                # or different as-of times (including historical corrections).
                last = next((f for f in reversed(flows) if f["at"] <= at), None)
                if (last and last["kind"] == "reconcile" and last["at"] == at
                        and last["cents"] == cents and last["note"] == note
                        and last["fill_hash"] == fingerprint):
                    return {"ok": True, "duplicate": True}
            conn.execute("""INSERT INTO weekly_flows
                (user_id,strategy,kind,cents,at,created_at,request_id,note,fill_hash,peer)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (user_id, owner, action, cents, at, now, payload["request_id"], note, fingerprint, peer))
            ledger.cash_balance(initial, _flows(conn, user_id, owner))
            _touch(conn, user_id, owner)
    return {"ok": True}


def _positions(fills):
    qty = Counter()
    for row in fills:
        qty[row["symbol"]] += row["qty"] if row["side"] == "buy" else -row["qty"]
    return {s: q for s, q in qty.items() if q}


def _published(conn, key, flows, fingerprint):
    plans = []
    cutoff = 0
    for row in conn.execute("""SELECT plan,flow_id FROM weekly_plans
            WHERE user_id=? AND strategy=? ORDER BY as_of""", key):
        plan = json.loads(row["plan"])
        cutoff = row["flow_id"]
        plan["after_issue_trades"] = plan.pop("_fill_hash") != fingerprint
        plan["after_issue_withdrawal"] = sum(
            f["cents"] for f in flows if f["id"] > cutoff and f["kind"] in ledger.OUTFLOWS) / 100
        plan["_later_deposits"] = sum(
            f["cents"] for f in flows if f["id"] > cutoff and f["kind"] in ledger.INFLOWS) / 100
        plans.append(plan)
    return plans, cutoff


def _account(conn, a, fees):
    key = (a["user_id"], a["strategy"])
    fills = _fills(conn, a)
    daily = {"": _fill_hash([])}
    fingerprint = _fill_hash(fills, daily)
    fill_dates = sorted(daily)
    flows = _flows(conn, *key)
    reconciled = {"": _fill_hash([])}
    reconciled.update({f["at"][:10]: f["fill_hash"] for f in flows if f["kind"] == "reconcile"})
    confirmations = sorted(reconciled)
    plans, cutoff = _published(conn, key, flows, fingerprint)
    confirmed = _confirmed(flows, fills)
    holdings, marks, exits = [], {}, defaultdict(list)
    reprice = set()
    mark_hash = None
    for mark in conn.execute("""SELECT * FROM weekly_marks
            WHERE user_id=? AND strategy=? ORDER BY as_of""", key):
        day = mark["as_of"]
        mark_hash = mark["fill_hash"]
        holdings = json.loads(mark["holdings"])
        for h in holdings:
            if h.get("pending_reason"):
                exits[h["symbol"]].append((day, h["pending_reason"]))
        # Corrected trades invalidate only the affected dates. A later
        # reconciliation must not mark a prior close confirmed by accident.
        recorded_hash = daily[fill_dates[bisect_right(fill_dates, day) - 1]]
        cash_hash = reconciled[confirmations[bisect_right(confirmations, day) - 1]]
        valid = recorded_hash == mark_hash == cash_hash
        if recorded_hash != mark_hash:
            reprice.add(day)
        marks[day] = dict(mode=mark["mode"], market=mark["market"], valid=valid)
    if marks:
        # The current close gets its own normal update. Past gaps can be
        # priced independently of account configuration and published plans.
        gap = date.fromisoformat(min(marks)) + timedelta(days=1)
        while gap < trades._now().date():
            iso = gap.isoformat()
            if iso not in marks and market_hours.is_trading_day(iso):
                reprice.add(iso)
            gap += timedelta(days=1)
    out = ledger.replay(a["initial_cents"], flows, marks)
    # An earlier gap must remain visible even after the latest day's
    # valuation succeeds. Don't flag unposted future sessions as failures.
    if marks:
        last_close = max(marks)
        out["unconfirmed_dates"] = sorted(set(out["unconfirmed_dates"]).union(
            d for d in reprice if d <= last_close))
    pending = None if not a["pending_mode"] else dict(
        position_mode=a["pending_mode"], max_position_weight=a["pending_cap"])
    for plan in plans:
        # After a balance correction even an unchanged order sheet may
        # no longer be affordable. New money is unavailable to this plan.
        # A real purchase is not a withdrawal; such plans are archived only.
        later_deposits = plan.pop("_later_deposits")
        if not plan["after_issue_trades"]:
            shortfall = round(plan["cash"] - (out["cash"] - later_deposits), 2)
            plan["after_issue_withdrawal"] = max(plan["after_issue_withdrawal"], shortfall)
    def signed(f):
        return f["cents"] * (1 if f["kind"] in ledger.INFLOWS else -1)
    visible_flows = [dict(id=f["id"], kind=f["kind"], amount=f["cents"] / 100,
                          at=f["at"], created_at=f["created_at"], note=f["note"],
                          peer=f["peer"]) for f in flows]
    paused = confirmed and not out["cash"] and not _positions(fills)
    out.update(strategy=a["strategy"], active=bool(a["active"]), model_id=a["model_id"], model_name=a["model_name"],
               version=_version(a, fills), position_mode=a["position_mode"],
               max_position_weight=a["cap"], pending=pending,
               initial_capital=a["initial_cents"] / 100, cash_confirmed=confirmed,
               initial_editable=not (fills or flows or marks),
               paused=paused, as_of=max(marks, default=None), reprice_dates=sorted(reprice),
               previous_equity=plans[-1].get("capital") if plans else a["initial_cents"] / 100,
               flows=visible_flows, trades=fills, holdings=holdings, plans=plans,
               holdings_stale=(mark_hash != fingerprint and bool(mark_hash or fills)),
               deposits=sum(f["cents"] for f in flows if f["kind"] in ledger.INFLOWS) / 100,
               withdrawals=sum(f["cents"] for f in flows if f["kind"] in ledger.OUTFLOWS) / 100,
               net_flow=sum(signed(f) for f in flows if f["id"] > cutoff and
                            f["kind"] in ledger.EXTERNAL) / 100,
               error=None if a["active"] else "周频绑定模型已停用")
    if not confirmed or out["holdings_stale"] or out["as_of"] in out["unconfirmed_dates"]:
        out.update(nav=None, net_return=None, equity=None, pnl=None, exposure=None, units=None)
        if out["holdings_stale"]:
            out["market_value"] = None
    ledger.performance(out, fees, exits)
    return out


def _fees(conn, user_id):
    row = conn.execute("SELECT fee_config FROM users WHERE id=?", (user_id,)).fetchone()
    return {**trades.DEFAULT_FEES, **json.loads(row[0] if row and row[0] else "{}")}


def snapshot(user_id):
    with _db() as conn:
        accounts = []
        fees = _fees(conn, user_id)
        for strategy in TOP:
            a = _bound(conn, user_id, strategy)
            if a:
                accounts.append(_account(conn, a, fees))
        return {"accounts": accounts}


def _holding_status(row):
    if row.get("pending_reason"):
        reasons = {"stop": "固定止损", "trail": "移动止盈",
                   "market_cash": "弱市清仓", "rebalance": "周调仓"}
        action = "待减仓" if row.get("pending_qty") else "待卖出"
        return action + " · " + reasons.get(row["pending_reason"], "收盘信号")
    return "移动止盈中" if row.get("trailing_stop") is not None else "正常持有"


def account_view(user_id):
    """Display labels belong to the browser response, never to a saved checkpoint."""
    result = snapshot(user_id)
    for account in result["accounts"]:
        for row in account["holdings"]:
            row["weekly_status"] = _holding_status(row)
    return result


def attach_trade_status(user_id, records):
    """Trade rows need only the most recent verified risk badge, not a full account replay."""
    grouped = defaultdict(list)
    for trade in records:
        if trade.get("weekly_strategy") and trade["status"] == "open":
            grouped[(trade["weekly_strategy"], trade["model_id"])].append(trade)
    if not grouped:
        return
    with _db() as conn:
        for (strategy, model), rows in grouped.items():
            mark = conn.execute("""SELECT holdings,fill_hash FROM weekly_marks
                WHERE user_id=? AND strategy=? ORDER BY as_of DESC LIMIT 1""",
                (user_id, strategy)).fetchone()
            if not mark:
                continue
            fills = _fills(conn, {"user_id": user_id, "model_id": model})
            if mark["fill_hash"] != _fill_hash(fills):
                for row in rows:
                    row["weekly_status"] = "成交已更新 · 待收盘核验"
                continue
            badges = {h["symbol"]: _holding_status(h) for h in json.loads(mark["holdings"])}
            for row in rows:
                symbol = _weekly_symbol(row["symbol"])
                if symbol in badges:
                    row["weekly_status"] = badges[symbol]


def _date(value):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise ValidationError(Reason.INVALID_MARK_DATE) from exc


def _validated_mark(item, strategy, fills):
    rows = item.get("holdings")
    if not isinstance(rows, list):
        raise ValidationError(Reason.MISSING_HOLDINGS)
    symbols = {}
    for h in rows:
        if not isinstance(h, dict) or h.get("strategy", strategy) != strategy:
            raise ValidationError(Reason.HOLDING_STRATEGY_MISMATCH)
        symbol, qty = h.get("symbol"), h.get("qty")
        if not isinstance(symbol, str) or symbol in symbols or type(qty) is not int or qty <= 0:
            raise ValidationError(Reason.INVALID_HOLDING)
        symbols[symbol] = qty
    if symbols != _positions(fills):
        raise ConflictError(Reason.POSITIONS_CHANGED)
    market = _money(item.get("market_value"), zero=True)
    if bool(symbols) != bool(market):
        raise ValidationError(Reason.MARKET_VALUE_MISMATCH)
    if rows:
        for h in rows:
            price = h.get("basis_close")
            if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
                raise ValidationError(Reason.MISSING_CLOSE)
        computed = _money(math.fsum(h["qty"] * h["basis_close"] for h in rows))
        if abs(computed - market) > 1:
            raise ValidationError(Reason.INCORRECT_MARKET_VALUE)
    return rows, market


def _save_mark(conn, key, day, market, mode, rows, fingerprint):
    conn.execute("""INSERT INTO weekly_marks
        (user_id,strategy,as_of,market,mode,holdings,fill_hash) VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(user_id,strategy,as_of) DO UPDATE SET
        market=excluded.market,holdings=excluded.holdings,fill_hash=excluded.fill_hash""",
        (*key, day, market, mode, _dump(rows), fingerprint))


def _backfill(conn, key, repairs, day, fills):
    if not isinstance(repairs, list):
        raise ValidationError(Reason.INVALID_HISTORY)
    marks = {m["as_of"]: m for m in conn.execute("""SELECT as_of,mode,fill_hash FROM weekly_marks
        WHERE user_id=? AND strategy=? ORDER BY as_of""", key)}
    seen = set()
    if not marks:
        raise ConflictError(Reason.BACKFILL_BEFORE_FIRST_CLOSE)
    first = min(marks)
    for item in repairs:
        d = _date(item["as_of"])
        if d in seen or not first <= d < day or not market_hours.is_trading_day(d):
            raise ValidationError(Reason.INVALID_BACKFILL_DATE)
        seen.add(d)
        past = [f for f in fills if f["date"] <= d]
        digest = _fill_hash(past)
        if d in marks:
            if marks[d]["fill_hash"] == digest:
                raise ConflictError(Reason.UNCHANGED_HISTORY)
            mode = marks[d]["mode"]
        else:
            plan = conn.execute("""SELECT plan FROM weekly_plans
                WHERE user_id=? AND strategy=? AND next_open<=? ORDER BY as_of DESC LIMIT 1""",
                (*key, d)).fetchone()
            mode = json.loads(plan[0])["position_mode"] if plan else marks[first]["mode"]
        rows, market = _validated_mark(item, key[1], past)
        _save_mark(conn, key, d, market, mode, rows, digest)


def _checkpoint(conn, user_id, item, day, next_open, command):
    strategy = _strategy(item)
    key = (user_id, strategy)
    a = _bound(conn, *key)
    if not a or not a["active"]:
        raise ConflictError(Reason.INACTIVE_STRATEGY)
    fills = _fills(conn, a)
    _check_version(a, fills, item)
    previous = conn.execute("""SELECT as_of,mode FROM weekly_marks
        WHERE user_id=? AND strategy=? ORDER BY as_of DESC LIMIT 1""", key).fetchone()
    if previous and day < previous["as_of"]:
        raise ConflictError(Reason.STALE_CHECKPOINT)
    if fills and fills[-1]["date"] > day:
        raise ConflictError(Reason.LATER_TRADES)
    if item.get("reprice"):
        _backfill(conn, key, item["reprice"], day, fills)
    rows, market = _validated_mark(item, strategy, fills)
    existing = conn.execute("""SELECT 1 FROM weekly_plans
        WHERE user_id=? AND strategy=? AND as_of=?""", (*key, day)).fetchone()
    if existing and item.get("plan") is not None:
        raise ConflictError(Reason.PLAN_ALREADY_PUBLISHED)
    mark_mode = previous["mode"] if previous and previous["as_of"] == day else a["position_mode"]
    fingerprint = _fill_hash(fills)
    _save_mark(conn, key, day, market, mark_mode, rows, fingerprint)
    # Compute the closing NAV under this same write lock (including today's
    # new mark and any flows), then freeze it with the original weekly sheet.
    nav = _account(conn, a, _fees(conn, user_id))["nav"]
    plan = item.get("plan")
    if plan is not None:
        if (command != "screen" or not isinstance(plan, dict) or plan.get("strategy", strategy) != strategy
                or not isinstance(plan.get("orders"), list)
                or any(not isinstance(r, dict) or not isinstance(r.get("symbol"), str)
                       for r in plan["orders"])):
            raise ValidationError(Reason.INVALID_PLAN)
        flows = _flows(conn, *key)
        cash = ledger.cash_balance(a["initial_cents"], flows)
        if (not _confirmed(flows, fills) or not (market + cash) or plan.get("sizing_blocked")
                or (plan.get("coverage") or {}).get("status") == "insufficient_data"):
            raise ConflictError(Reason.PLAN_NOT_CONFIRMED)
        mode = a["pending_mode"] or a["position_mode"]
        cap = a["pending_cap"] or a["cap"]
        if plan.get("position_mode", mode) != mode or plan.get("max_position_weight", cap) != cap:
            raise ConflictError(Reason.POSITION_MODE_CHANGED)
        if plan.get("capital") is not None and abs(_money(plan["capital"]) - market - cash) > 1:
            raise ConflictError(Reason.PLAN_CAPITAL_MISMATCH)
        saved = dict(plan, as_of=day, next_open=next_open, strategy=strategy,
                     position_mode=mode, max_position_weight=cap, capital=(market + cash) / 100,
                     cash=cash / 100, plan_version=item["version"], _fill_hash=fingerprint)
        saved["account"] = dict(plan.get("account") or {}, nav=nav)
        conn.execute("""INSERT INTO weekly_plans(user_id,strategy,as_of,next_open,plan,flow_id)
                     VALUES(?,?,?,?,?,?)""",
                     (*key, day, next_open, _dump(saved), max((f["id"] for f in flows), default=0)))
        conn.execute("""UPDATE weekly_accounts SET position_mode=?,cap=?,
            pending_mode=NULL,pending_cap=NULL WHERE user_id=? AND strategy=?""", (mode, cap, *key))
    _touch(conn, *key)
    return nav


def apply_results(user_id, payload):
    command = payload.get("command")
    day, next_open = _date(payload.get("as_of")), _date(payload.get("next_open"))
    items = payload.get("accounts")
    if (command not in ("risk", "screen") or day >= next_open or
            not isinstance(items, list) or not 1 <= len(items) <= len(TOP) or
            len({_strategy(r) for r in items}) != len(items)):
        raise ValidationError(Reason.INVALID_SUBMISSION)
    now = trades._now()
    if (day < "1990-12-19" or day > now.date().isoformat()
            or (day == now.date().isoformat() and now.hour < 15)
            or not market_hours.is_trading_day(day)):
        raise ValidationError(Reason.MARKET_NOT_CLOSED)
    following = market_hours.next_trading_day(day)
    if not following or following.date().isoformat() != next_open:
        raise ValidationError(Reason.INVALID_NEXT_OPEN)
    if command == "screen" and date.fromisoformat(day).isocalendar()[:2] == following.isocalendar()[:2]:
        raise ValidationError(Reason.NOT_WEEK_END)
    with _db(True) as conn:
        if _repeated(conn, user_id, "result", payload):
            raw = conn.execute("""SELECT reply FROM weekly_requests
                WHERE user_id=? AND operation='result' AND request_id=?""",
                (user_id, payload["request_id"])).fetchone()
            return {"ok": True, "duplicate": True, "nav": json.loads(raw[0] or "{}")}
        nav = {item["strategy"]: _checkpoint(conn, user_id, item, day, next_open, command)
               for item in items}
        conn.execute("""UPDATE weekly_requests SET reply=? WHERE user_id=? AND operation='result'
                        AND request_id=?""", (_dump(nav), user_id, payload["request_id"]))
    return {"ok": True, "nav": nav}


def preview(user_id, payload):
    """Read-only estimate from the last published names and latest verified quotes."""
    strategy = _strategy(payload)
    with _db() as conn:
        a = _bound(conn, user_id, strategy)
        if not a:
            raise ValidationError(Reason.PREVIEW_REQUIRES_BINDING)
        fees = _fees(conn, user_id)
        account = _account(conn, a, fees)
        _check_version(a, account["trades"], payload)
    if not account["plans"]:
        raise ValidationError(Reason.NO_PLAN)
    if not account["cash_confirmed"] or account["holdings_stale"] or account["equity"] is None:
        raise ValidationError(Reason.PREVIEW_REQUIRES_MARK)
    mode, cap = _settings(payload, strategy, a)
    plan = account["plans"][-1]
    weight = min(cap, 1 / TOP[strategy])
    if mode == "half_kelly":
        sample = plan.get("half_kelly") or {}
        if sample.get("status") != "ok":
            raise ValidationError(Reason.NO_KELLY_SAMPLE)
        weight = min(weight, float(sample["fraction"]))
    targets = {r["symbol"]: r for r in plan["orders"] if
               r.get("strategy_weight", r.get("weight")) and r.get("reason") != "invalid_atr"}
    held = {h["symbol"]: h for h in account["holdings"]}
    for fill in account["trades"]:
        if fill["date"] > plan["as_of"] and fill["side"] == "sell" and fill["symbol"] not in held:
            # No mid-week replenishment of a position already liquidated.
            targets.pop(fill["symbol"], None)
    if not targets:
        weight = 0.
    prices = {r["symbol"]: r.get("reference_close") for r in plan["orders"]}
    rows = []
    for symbol in dict.fromkeys([*targets, *held]):
        h = held.get(symbol, {})
        price = h.get("basis_close") or prices.get(symbol)
        if type(price) not in (int,float) or price <= 0:
            raise ValidationError(Reason.MISSING_REFERENCE_PRICE)
        qty = h.get("qty", 0)
        selected = symbol in targets and h.get("pending_reason") not in ("stop", "trail")
        value = min(weight, targets[symbol].get("strategy_weight", weight)) * account["equity"] if selected else 0.
        rows.append(dict(symbol=symbol, price=price, qty=qty, value=value))
    cash = account["cash"]
    # Mirror the standalone weekly order engine's assumptions, not the
    # user's broker commission settings (the latter feed actual statistics).
    slippage = plan.get("slippage_bps", 5.) / 10000
    for row in sorted(rows, key=lambda r: r["value"] >= r["qty"] * r["price"]):
        symbol, qty, price = row["symbol"], row["qty"], row["price"]
        target = row.pop("value")
        gap = target - qty * price
        star = symbol.startswith(("688","689"))
        lot, step = (200, 1) if star else (100, 100)
        def cost(change):
            if not change:
                return 0.
            value = abs(change) * price
            rate = slippage
            if strategy == "stock":
                rate += .00001 + (.0005 if change < 0 else 0)
            return max(5., value * .00025) + rate * value
        if gap < 0:
            sell = min(qty, math.floor(-gap / price + 1e-8))
            if not target or (qty < lot and sell):
                delta = -qty
            else:
                delta = -int(sell // step * step) if sell >= lot else 0
        else:
            budget = min(cash, gap)
            lo, hi = 0, max(0, int(budget / price / step))
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if mid * step * price + cost(mid * step) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            delta = lo * step if lo * step >= lot else 0
        fee = cost(delta)
        cash -= delta * price + fee
        row.update(target_qty=qty + delta, delta=delta, amount=round(delta * price, 2), fee=round(fee, 2))
    return dict(orders=rows, mode=mode, weight=weight, as_of=plan["as_of"],
                estimated_cash=round(cash, 2), fees=round(sum(r["fee"] for r in rows), 2),
                invested_delta=round(sum(r["amount"] for r in rows), 2))
