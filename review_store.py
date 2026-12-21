"""Schema, cleanup and document format for legacy personal reviews."""
from __future__ import annotations

import json
import math
import re

PERIODS = ("1m", "5m", "15m", "30m", "60m", "1d", "1w", "1M")
TOOLS = frozenset("""line arrow ray horizontal vertical rect ellipse polyline channel fibonacci
    regression zone pivot measure long short prediction pen marker text bubble label mosaic mask""".split())


def init_schema(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS review_assets (
        id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, size INTEGER NOT NULL, received INTEGER DEFAULT 0,
        parts INTEGER DEFAULT 0, bar_count INTEGER DEFAULT 0, last_time TEXT DEFAULT '',
        sealed INTEGER DEFAULT 0, touched INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS review_uploads ON review_assets(user_id,sealed,touched);
    CREATE TABLE IF NOT EXISTS review_asset_parts (
        asset TEXT NOT NULL REFERENCES review_assets(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(asset,seq)
    );
    CREATE TABLE IF NOT EXISTS reviews (
        id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        asset TEXT NOT NULL REFERENCES review_assets(id),
        kind TEXT NOT NULL, symbol TEXT NOT NULL, title TEXT NOT NULL, tags TEXT NOT NULL,
        period TEXT, favorite INTEGER, updated INTEGER NOT NULL, revision INTEGER NOT NULL,
        document TEXT NOT NULL, thumbnail TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS review_catalog ON reviews(user_id,updated DESC);
    CREATE INDEX IF NOT EXISTS review_asset_refs ON reviews(asset);
    CREATE TABLE IF NOT EXISTS review_requests (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        request_id TEXT NOT NULL, digest TEXT NOT NULL,
        review_id TEXT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE, revision INTEGER NOT NULL,
        PRIMARY KEY(user_id,request_id)
    );
    CREATE TABLE IF NOT EXISTS review_preferences (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS review_cleanup (user_id INTEGER PRIMARY KEY);
    """)


def cleanup_pending(conn):
    """Retry history removal after account deletion, including on service restart."""
    for (uid,) in conn.execute("SELECT user_id FROM review_cleanup").fetchall():
        if __package__:
            from . import review_history
        else:
            import review_history
        try:
            review_history.cleanup(uid)
        except Exception:
            import logging
            logging.getLogger("api").exception("历史复盘库清理失败，保留重试任务")
        else:
            conn.execute("DELETE FROM review_cleanup WHERE user_id=?", (uid,))
            conn.commit()


def require(ok, reason="稿件内容无效"):
    if not ok:
        raise ValueError(reason)


def dumps(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def number(value):
    return type(value) in (int, float) and -1e20 < value < 1e20 and math.isfinite(value)


def check_document(doc, asset):
    require(isinstance(doc, dict) and doc.get("schema") == 1 and doc.get("type") == asset["kind"])
    for key, limit in (("title", 100), ("symbol", 40), ("name", 100), ("period", 12),
                       ("tags", 200), ("notes", 20000), ("source", 150)):
        require(isinstance(doc.get(key, ""), str) and len(doc.get(key, "")) <= limit)
    require(doc.get("title", "").strip(), "请填写标题")
    require(type(doc.get("favorite", False)) is bool)
    if asset["kind"] == "interval":
        require(doc.get("period") in PERIODS and doc.get("symbol"))
        require(all(type(doc.get(k)) is int and doc[k] >= 0 for k in ("warm", "length", "tail")))
        require(doc["length"] > 0 and doc["length"] + doc["warm"] + doc["tail"] == asset["bar_count"], "行情快照不完整")
        if doc.get("datasetId") is not None:
            require(isinstance(doc["datasetId"], str) and re.fullmatch("[a-f0-9]{32}", doc["datasetId"]))
        total = doc["length"] + doc["tail"]
        if "startAt" in doc:
            require(type(doc["startAt"]) is int and 1 <= doc["startAt"] <= total)
        attempts = doc.get("attempts", [])
        require(isinstance(attempts, list) and len(attempts) <= 500)
        for run in attempts:
            require(isinstance(run, dict) and run.get("period") in PERIODS)
            require(isinstance(run.get("key"), str) and len(run["key"]) <= 64)
            require(all(type(run.get(k)) is int and 1 <= run[k] <= total for k in ("start", "cursor")))
        mode = doc.get("practiceMode")
        if mode is not None:
            require(isinstance(mode, dict) and type(mode.get("blind")) is bool)
            require(type(mode.get("cursor")) is int and 1 <= mode["cursor"] <= total)
            require(any(a["key"] == mode.get("key") for a in attempts))
        require(isinstance(doc.get("indicators", {}), dict))
        periods = doc.get("maPeriods") or []
        require(isinstance(periods, list) and len(periods) <= 32)
        require(all(type(n) is int and 1 <= n <= 2000 for n in periods))
        require(number(doc.get("padding", 15)) and 0 <= doc.get("padding", 15) <= 100)
    objects = doc.get("objects")
    require(isinstance(objects, list) and len(objects) <= 300, "最多保存 300 个图形")
    ids = set()
    for obj in objects:
        require(isinstance(obj, dict) and isinstance(obj.get("id"), str) and 0 < len(obj["id"]) <= 128)
        require(obj["id"] not in ids and obj.get("type") in TOOLS, "重复或未知图形")
        ids.add(obj["id"])
        require(isinstance(obj.get("text", ""), str) and len(obj.get("text", "")) <= 300)
        points = obj.get("points")
        require(isinstance(points, list) and 0 < len(points) <= 4096)
        for p in points:
            require(isinstance(p, dict) and number(p.get("price")))
            require(number(p.get("time")) or isinstance(p.get("time"), str) and len(p["time"]) <= 32)
            require(all(number(p[k]) for k in ("offset", "index") if k in p))
            require(isinstance(p.get("panel", ""), str) and len(p.get("panel", "")) <= 20)
        style = obj.get("style", {})
        require(isinstance(style, dict))
        for k in ("color", "bg"):
            if style.get(k):
                require(isinstance(style[k], str) and re.fullmatch(r"[\w#.,%() -]{1,64}", style[k]))
        for k in ("opacity", "width", "size"):
            if k in style:
                require(number(style[k]) and 0 <= style[k] <= (1 if k == "opacity" else 256))
    result = dumps(doc)
    require(len(result.encode()) <= 850_000, "批注过多，请拆分稿件")
    return result
