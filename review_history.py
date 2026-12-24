"""Server-local QM1 import and per-account, read-only historical queries."""
from __future__ import annotations

from contextlib import contextmanager, closing, ExitStack
from datetime import date, datetime, timezone
from enum import StrEnum
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import threading
import time

if __name__ == "__main__" and not __package__:
    # Support isolated maintenance runs (python -I visual/review_history.py).
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))

if __package__:
    from . import cn_calendar, memguard, trades
else:
    import cn_calendar
    import memguard
    import trades

PART_BYTES = 256 * 1024
BATCH = 512
PAGE = 2048
DAY = 86400
RECORD = struct.Struct("<I6fHH")
_paused = threading.Event()
PERIODS = ("1m", "5m", "15m", "30m", "60m")
SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets(
    id TEXT PRIMARY KEY, owner INTEGER NOT NULL,
    fingerprint TEXT NOT NULL, symbol TEXT NOT NULL, name TEXT NOT NULL,
    period TEXT NOT NULL, format TEXT NOT NULL, adjust TEXT NOT NULL,
    volume_unit TEXT NOT NULL, amount_unit TEXT NOT NULL,
    start TEXT NOT NULL, end TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'staging',
    parts INTEGER NOT NULL DEFAULT 0, size INTEGER NOT NULL DEFAULT 0,
    duplicates INTEGER NOT NULL DEFAULT 0, zero INTEGER NOT NULL DEFAULT 0,
    touched INTEGER NOT NULL, UNIQUE(owner, fingerprint)
);
CREATE INDEX IF NOT EXISTS dataset_owner ON datasets(owner, state, touched DESC);
CREATE TABLE IF NOT EXISTS parts(
    dataset TEXT NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    n INTEGER NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(dataset,n)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bars(
    dataset TEXT NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    t INTEGER NOT NULL, o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL,
    v REAL, a REAL,
    PRIMARY KEY(dataset,t)
) WITHOUT ROWID;
"""


class QueryReason(StrEnum):
    """Only these query errors are safe to show outside the local importer."""
    NOT_FOUND = "没有找到此数据集"
    INVALID_DATE = "日期格式应为 YYYY-MM-DD"
    INVALID_RANGE = "起止日期有误，每次最多查询五年"
    NO_RECORDS = "所选日期没有可读取的记录"
    UNPUBLISHED = "尚未发布"
    INVALID_CURSOR = "分页时间有误"


class Problem(Exception):
    def __init__(self, message, status=400):
        self.status = status
        self.reason = message if isinstance(message, QueryReason) else None
        super().__init__(message)


def _history_path():
    return trades._db_path.with_name("review_history.sqlite3")


def _read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


@contextmanager
def db(*, writable=False):
    path = _history_path()
    if not writable and not path.exists():
        raise Problem(QueryReason.NOT_FOUND, 404)
    with closing(sqlite3.connect(path, timeout=2) if writable else _read_only(path)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA cache_size=-1024")
        con.execute("PRAGMA temp_store=FILE")
        if writable:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
        with con:
            yield con


def cleanup(user_id):
    if _history_path().exists():
        with db(writable=True) as con:
            con.execute("DELETE FROM datasets WHERE owner=?", (user_id,))


def _windows_rss():
    # On the local Windows build /proc and cgroups are not available.
    import ctypes
    sizes = ctypes.c_size_t * 8

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32), ("sizes", sizes)]

    info = Counters()
    info.cb = ctypes.sizeof(info)
    if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(info), info.cb):
        return info.sizes[1]


def budget():
    stats = memguard.sample()
    used, limit = stats["usage_bytes"], stats["limit_bytes"]
    if used is None and os.name == "nt":
        used = _windows_rss()
    if (memguard.under_pressure() or not limit or used is None
            or used + 8 * 1024**2 >= limit * memguard.WARN_PCT / 100
            or (_paused.is_set() and used > limit * memguard.RECOVER_PCT / 100)):
        _paused.set()
        raise Problem("内存余量不足，已暂停。请稍后继续导入", 503)
    _paused.clear()


@contextmanager
def import_slot():
    if __package__:
        from . import factors
    else:
        import factors
    budget()
    if not factors.heavy_lock.acquire(blocking=False):
        raise Problem("其他计算任务正在运行，请稍后继续导入", 503)
    try:
        yield
    finally:
        factors.heavy_lock.release()


def _day(value):
    try:
        d = date.fromisoformat(value)
        if d.isoformat() == value and 1990 <= d.year <= 2100:
            return d
    except (TypeError, ValueError):
        pass
    raise Problem(QueryReason.INVALID_DATE)


def _bounds(start, end):
    first, last = _day(start), _day(end)
    if not 0 <= (last - first).days <= 366 * 5:
        raise Problem(QueryReason.INVALID_RANGE)
    return first, last


def _stamp(d):
    return (d - date(1970, 1, 1)).days * DAY


def _time(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")


def _calendar_source(sources):
    sources = set(sources)
    if not sources or not sources <= {"sse", "local"}:
        raise cn_calendar.CalendarUnavailable("所选区间的交易日历不完整，请调整日期或更新日历后重试")
    return sources.pop() if len(sources) == 1 else "mixed"


def calendar(start, end):
    first, last = _bounds(start, end)
    dates = cn_calendar.days(first, last)
    source = _calendar_source(cn_calendar.source(date(year, 1, 1))
                              for year in range(first.year, last.year + 1))
    return dict(source=source, days=list(dates))


def calendar_snapshot():
    """统一下发已核实的年份，浏览器无需上传本机文件的日期范围。"""
    start, end = cn_calendar.coverage()
    years, days = {}, []
    for year in range(int(start[:4]), int(end[:4]) + 1):
        try:
            source = cn_calendar.source(date(year, 1, 1))
            if source == "unavailable":
                continue
            dates = cn_calendar.trading_days(year, year)
        except cn_calendar.CalendarUnavailable:
            continue
        if dates:
            years[year] = dict(source=source, count=len(dates))
            days.extend(dates)
    source = _calendar_source(info["source"] for info in years.values())
    return dict(source=source, start=start, end=end, years=years, days=days)


def _get(con, owner, key):
    row = con.execute("SELECT * FROM datasets WHERE id=? AND owner=?", (key, owner)).fetchone()
    if not row:
        raise Problem(QueryReason.NOT_FOUND, 404)
    return row


def _summary(item):
    return {k: item[k] for k in item.keys() if k not in ("owner", "fingerprint")}


def create(owner, data):
    fields = ("symbol", "name", "period", "format", "adjust", "volume_unit",
              "amount_unit", "start", "end", "file_key")
    if any(not isinstance(data.get(k), str) for k in fields):
        raise Problem("请确认标的、日期及量额口径")
    values = [data[k].strip() for k in fields]
    symbol, name, period, fmt, adj, vol, amt, start, end, key = values
    if (not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", symbol) or len(name) > 64
            or period not in PERIODS or fmt not in ("QM1", "TXT", "CSV")
            or (fmt == "QM1" and period != "1m") or adj not in ("none", "qfq", "hfq")
            or vol not in ("手", "股", "原始") or amt not in ("元", "千元", "原始")
            or not 1 <= len(key) <= 8192):
        raise Problem("标的、文件或单位设置有误")
    calendar(start, end)  # 校验日历后再创建暂存版本。
    fingerprint = hashlib.sha256(json.dumps(values).encode()).hexdigest()
    now = int(time.time())
    with import_slot(), db(writable=True) as con:
        con.execute("BEGIN IMMEDIATE")
        # Reclaim only stale, unpublished work for this account.
        con.execute("""DELETE FROM datasets WHERE id IN
                    (SELECT id FROM datasets WHERE owner=? AND state!='published' AND touched<? LIMIT 1)""",
                    (owner, now - 86400))
        row = con.execute("SELECT * FROM datasets WHERE owner=? AND fingerprint=?",
                          (owner, fingerprint)).fetchone()
        if row:
            return _summary(row)
        if con.execute("SELECT count(*) FROM datasets WHERE owner=?", (owner,)).fetchone()[0] >= 300:
            raise Problem("数据集已达上限，请先清理旧版本", 413)
        item_id = secrets.token_hex(16)
        con.execute("""INSERT INTO datasets(id,owner,fingerprint,symbol,name,period,format,adjust,
                    volume_unit,amount_unit,start,end,touched) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (item_id, owner, fingerprint, *values[:-1], now))
        return _summary(_get(con, owner, item_id))


def _unpack(item, raw):
    if item["format"] == "QM1":
        if len(raw) % RECORD.size:
            raise Problem("QM1 记录被截断")
        for row in RECORD.iter_unpack(raw):
            yield row[:7]
    else:
        try:
            lines = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise Problem("文本分块解码失败") from None
        if not isinstance(lines, list) or not 1 <= len(lines) <= 1024:
            raise Problem("文本分块行数超出限制")
        for row in lines:
            if not isinstance(row, list) or len(row) != 7:
                raise Problem("列数有误")
            yield tuple(row)


def _validate(row, lo, hi, step, n):
    t, o, h, l, c, v, a = row
    if type(t) is not int or not lo <= t < hi or t % 60:
        raise Problem(f"分块第 {n} 行时间超出范围或精度错误")
    minute = t % DAY // 60
    if not (minute == 570 or (570 < minute <= 690 or 780 < minute <= 900)
            and (minute - (570 if minute <= 690 else 780)) % step == 0):
        raise Problem(f"{_time(t)} 不在分钟周期结束时刻")
    if (any(type(x) not in (int, float) or not 0 < x <= 1e12 for x in (o, h, l, c))
            or not l <= o <= h or not l <= c <= h):
        raise Problem(f"{_time(t)} 价格异常，请核对原始数据")
    if any(x is not None and (type(x) not in (int, float) or not 0 <= x <= 1e24) for x in (v, a)):
        raise Problem(f"{_time(t)} 量额异常")
    return v == a == 0 and l == h


def put(owner, key, n, raw):
    if not raw or len(raw) > PART_BYTES or n < 0 or n >= 1024:
        raise Problem("分块大小或序号越界", 413)
    digest = hashlib.sha256(raw).hexdigest()
    with import_slot(), db(writable=True) as con:
        con.execute("BEGIN IMMEDIATE")
        item = _get(con, owner, key)
        if n < item["parts"]:
            old = con.execute("SELECT digest FROM parts WHERE dataset=? AND n=?", (key, n)).fetchone()
            if old and old[0] == digest:
                return _summary(item)
            raise Problem("本地文件已变更，不能覆盖已有分块，请重新导入", 409)
        if item["state"] != "staging" or n != item["parts"]:
            raise Problem("分块顺序或导入状态有误", 409)
        lo, hi = _stamp(_day(item["start"])), _stamp(_day(item["end"])) + DAY
        step = int(item["period"][:-1])
        rows = _unpack(item, raw)
        cursor = con.execute("SELECT max(t) FROM bars WHERE dataset=?", (key,)).fetchone()[0] or 0
        seen = added = duplicates = zero = 0
        while batch := list(itertools.islice(rows, BATCH)):
            budget()
            insert = []
            last = None
            for row in batch:
                seen += 1
                flat = _validate(row, lo, hi, step, seen)
                t = row[0]
                if t <= cursor:
                    existing = last if last and last[0] == t else con.execute(
                        "SELECT t,o,h,l,c,v,a FROM bars WHERE dataset=? AND t=?", (key, t)
                    ).fetchone()
                    if existing and tuple(existing) == row:
                        duplicates += 1
                        continue
                    raise Problem(f"{_time(t)} 时间逆序或同一时刻数据冲突", 409)
                cursor = t
                last = row
                zero += int(flat)
                insert.append((key, *row))
            con.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?)", insert)
            added += len(insert)
        quota = con.execute("SELECT sum(size) FROM datasets WHERE owner=?", (owner,)).fetchone()[0]
        if item["size"] + added > 300_000 or quota + added > 3_000_000:
            raise Problem("超出容量，请缩短日期或删除旧版本", 413)
        con.execute("INSERT INTO parts VALUES(?,?,?)", (key, n, digest))
        con.execute("""UPDATE datasets SET size=size+?, parts=parts+1, duplicates=duplicates+?,
                    zero=zero+?,touched=? WHERE id=?""", (added, duplicates, zero, int(time.time()), key))
        return _summary(_get(con, owner, key))


def _coverage(con, item, start, end):
    first, last = _bounds(start, end)
    plan = calendar(start, end)
    counts = con.execute("""SELECT t/86400*86400 AS day, count(*) AS n,
                         sum(t%86400=34200) AS auction, min(t), max(t)
                         FROM bars WHERE dataset=? AND t>=? AND t<? GROUP BY day ORDER BY day""",
                         (item["id"], _stamp(first), _stamp(last) + DAY)).fetchall()
    if not counts:
        raise Problem(QueryReason.NO_RECORDS, 422)
    observed = {_time(r[0])[:10]: r[1] - r[2] for r in counts}
    expected = 240 // int(item["period"][:-1])
    return dict(first=_time(counts[0][3]), last=_time(counts[-1][4]),
                bars=sum(r[1] for r in counts), days=len(counts), calendar=plan["source"],
                missing=sorted(set(plan["days"]) - observed.keys()),
                extra=sorted(observed.keys() - set(plan["days"])),
                short=[d for d, count in observed.items() if count != expected],
                auction=sum(r[2] for r in counts))


def preview(owner, key, parts):
    with import_slot(), db(writable=True) as con:
        con.execute("BEGIN IMMEDIATE")
        item = _get(con, owner, key)
        if type(parts) is not int or parts != item["parts"] or not item["size"]:
            raise Problem("分块数量不符或没有有效记录", 409)
        report = _coverage(con, item, item["start"], item["end"])
        if item["state"] == "staging":
            con.execute("UPDATE datasets SET state='preview',touched=? WHERE id=?",
                        (int(time.time()), key))
        return dict(**_summary(_get(con, owner, key)), coverage=report)


def publish(owner, key):
    with db(writable=True) as con:
        con.execute("BEGIN IMMEDIATE")
        item = _get(con, owner, key)
        if item["state"] == "staging":
            raise Problem("请先校验所有分块", 409)
        if item["state"] == "published":
            return _summary(item)
        con.execute("UPDATE datasets SET state='published',touched=? WHERE id=?",
                    (int(time.time()), key))
        return _summary(_get(con, owner, key))


def datasets(owner):
    if not _history_path().exists():
        return {"items": []}
    with db() as con:
        return {"items": [_summary(r) for r in con.execute(
            """SELECT * FROM datasets WHERE owner=? AND state='published'
               ORDER BY touched DESC,id DESC LIMIT 300""", (owner,))]}


def remove(owner, key):
    with db(writable=True) as con:
        con.execute("BEGIN IMMEDIATE")
        _get(con, owner, key)
        con.execute("DELETE FROM datasets WHERE id=?", (key,))
        return {"ok": True}


def read(owner, key, params):
    with db() as con:
        con.execute("BEGIN")
        item = _get(con, owner, key)
        if item["state"] != "published":
            raise Problem(QueryReason.UNPUBLISHED, 409)
        start, end = params.get("start", item["start"]), params.get("end", item["end"])
        first, last = _bounds(start, end)
        if params.get("coverage") == "1":
            return _coverage(con, item, start, end)
        lo, hi = _stamp(first), _stamp(last) + DAY
        after = params.get("after")
        if after:
            try:
                ts = datetime.strptime(after, "%Y-%m-%d %H:%M")
            except ValueError:
                raise Problem(QueryReason.INVALID_CURSOR) from None
            lo = max(lo, _stamp(ts.date()) + ts.hour * 3600 + ts.minute * 60 + 1)
        if params.get("warmup") == "1":
            rows = con.execute("""SELECT * FROM bars WHERE dataset=? AND t<? ORDER BY t DESC LIMIT 250""",
                               (key, lo)).fetchall()[::-1]
        else:
            rows = con.execute("""SELECT * FROM bars WHERE dataset=? AND t>=? AND t<? ORDER BY t LIMIT ?""",
                               (key, lo, hi, PAGE + 1)).fetchall()
        return {"hasMore": len(rows) > PAGE,
                "bars": [dict(time=_time(r["t"]), open=r["o"], high=r["h"], low=r["l"],
                              close=r["c"], volume=r["v"], amount=r["a"]) for r in rows[:PAGE]]}


def _qm1_blocks(stream, size, symbol):
    """Walk the directory by seeking over other symbols, never decoding their quotes."""
    header = stream.read(12)
    if len(header) != 12:
        raise Problem("QM1 文件头被截断")
    magic, version, entries = struct.unpack("<iII", header)
    if magic != -33 or version != 257 or not 0 < entries <= 20_000:
        raise Problem("QM1 版本或标的数异常")
    ticker, exchange = symbol.split(".")
    target = (exchange + ticker).encode("ascii")
    found = None
    for _ in range(entries):
        header = stream.read(28)
        if len(header) != 28:
            raise Problem("QM1 标的头被截断")
        key, name, rows = struct.unpack("<12s12sI", header)
        key = key.split(b"\0", 1)[0]
        offset = stream.tell()
        end = offset + rows * RECORD.size
        if not re.fullmatch(rb"(SH|SZ|BJ)\d{6}", key) or not rows or end > size:
            raise Problem("QM1 标的、记录数或长度异常")
        if key == target:
            if found:
                raise Problem("同一文件中标的重复")
            first = int.from_bytes(stream.read(4), "little")
            title = name.split(b"\0", 1)[0].decode("gb18030").strip()
            found = (first, stream, offset, end, title or symbol)
        stream.seek(end)
    if stream.tell() != size:
        raise Problem("QM1 尾部与记录数不匹配")
    return found


def _selected_parts(blocks, lo, hi):
    for _, stream, offset, end, _ in blocks:
        stream.seek(offset)
        previous = 0
        while stream.tell() < end:
            budget()
            size = min(PART_BYTES, end - stream.tell())
            buf = stream.read(size)
            if len(buf) != size:
                raise Problem("QM1 记录被截断")
            left, right = size, 0
            for pos in range(0, size, RECORD.size):
                t = struct.unpack_from("<I", buf, pos)[0]
                if t <= previous:
                    raise Problem("QM1 原始时间逆序或重复")
                previous = t
                if lo <= t < hi:
                    left = min(left, pos)
                    right = pos + RECORD.size
            if right:
                yield buf[left:right]


def _owner(username):
    # Read only the chosen account ID. Never bootstrap an account or a session.
    with closing(_read_only(trades._db_path)) as con:
        row = con.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        raise Problem("未找到指定的 Visual 账户")
    return row[0]


def import_qm1(files, *, user, symbol, start, end, adjust="none", volume_unit="原始", amount_unit="原始"):
    """Only for local operators. The web layer exposes no file or mutation endpoints."""
    first, last = _bounds(start, end)
    if not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", symbol):
        raise Problem("请指定标的及市场，如 000001.SH")
    if not 1 <= len(files) <= 32:
        raise Problem("一次请选择 1 到 32 个本机 QM1 文件")
    owner = _owner(user)
    with ExitStack() as stack:
        blocks, identities, opened = [], [], []
        total = 0
        for file in files:
            path = Path(file)
            if ("://" in str(file) or str(file).startswith(("//", "\\\\"))
                    or path.suffix.lower() != ".qm1" or not path.is_file()):
                raise Problem("请选择服务器本地 QM1 普通文件")
            stream = stack.enter_context(path.open("rb"))
            stat = os.fstat(stream.fileno())
            opened.append((stream, stat))
            total += stat.st_size
            if total > 8 * 1024**3:
                raise Problem("单批文件超出 8 GiB 上限")
            identities.append([path.name, stat.st_size, stat.st_mtime_ns // 1_000_000])
            found = _qm1_blocks(stream, stat.st_size, symbol)
            if found:
                blocks.append(found)
        if not blocks:
            raise Problem(f"原包中没有找到 {symbol}")
        blocks.sort(key=lambda block: block[0])
        meta = dict(symbol=symbol, name=blocks[-1][-1], period="1m", format="QM1", adjust=adjust,
                    volume_unit=volume_unit, amount_unit=amount_unit, start=start, end=end,
                    file_key=json.dumps([sorted(identities), None], ensure_ascii=False, separators=(",", ":")))
        key = None
        for seq, part in enumerate(_selected_parts(blocks, _stamp(first), _stamp(last) + DAY)):
            if key is None:
                key = create(owner, meta)["id"]
            put(owner, key, seq, part)
        if key is None:
            raise Problem("指定日期没有记录")
        for stream, before in opened:
            now = os.fstat(stream.fileno())
            if (now.st_size, now.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise Problem("导入期间原件发生变化，停止发布")
        result = preview(owner, key, seq + 1)
        if _owner(user) != owner:
            raise Problem("目标账户已变更，停止发布")
        return dict(publish(owner, key), coverage=result["coverage"])


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="将服务器本地 QM1 文件的一个标的和日期区间导入已有账户")
    parser.add_argument("--user", required=True, help="已有 Visual 用户名")
    parser.add_argument("--symbol", required=True, type=str.upper, help="标的及市场，如 000001.SH")
    parser.add_argument("--start", required=True, help="首日 YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="末日 YYYY-MM-DD")
    parser.add_argument("--adjust", choices=("none", "qfq", "hfq"), default="none")
    parser.add_argument("--volume-unit", choices=("原始", "手", "股"), default="原始")
    parser.add_argument("--amount-unit", choices=("原始", "元", "千元"), default="原始")
    parser.add_argument("files", nargs="+", help="服务器本地 QM1 文件")
    args = parser.parse_args(argv)
    try:
        result = import_qm1(**vars(args))
    except (Problem, cn_calendar.CalendarUnavailable, OSError, sqlite3.Error, UnicodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    main()
