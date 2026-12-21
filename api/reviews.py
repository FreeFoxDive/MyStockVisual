"""Read-only compatibility for previously saved personal reviews."""
from __future__ import annotations

import json
from contextlib import closing
from functools import wraps

from flask import Response, g, request

import trades
from api import api_bp
from api.common import _json, _error


def route(path):
    def register(handler):
        @api_bp.get("/api/" + path)
        @wraps(handler)
        def run(**kwargs):
            uid = g.user["id"]
            if request.headers.get("X-Review-User", str(uid)) != str(uid):
                return _error("登录账号已切换，请刷新页面", 409)
            with closing(trades.get_conn()) as db:
                db.execute("PRAGMA query_only=ON")
                response = handler(db, uid, **kwargs)
            if isinstance(response, dict):
                response = _json(response, compact=True)
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return run
    return register


@route("reviews/preferences")
def review_preferences(db, uid):
    row = db.execute("SELECT value FROM review_preferences WHERE user_id=?", (uid,)).fetchone()
    return {"user_id": uid, "preferences": json.loads(row[0]) if row else {}}


@route("reviews")
def review_list(db, uid):
    args = request.args
    try:
        offset = max(0, min(int(args.get("offset", 0)), 1000000))
    except ValueError:
        return _error("分页参数无效")
    query = args.get("q", "").strip()[:100].lower()
    rows = db.execute("""SELECT id,kind,symbol,title,tags,period,favorite,updated,revision,thumbnail FROM reviews
        WHERE user_id=? AND instr(lower(title||' '||symbol||' '||tags),?)>0
        AND (?='' OR kind=?) AND favorite>=? ORDER BY updated DESC,id DESC LIMIT 19 OFFSET ?""",
        (uid, query, args.get("type", ""), args.get("type", ""), int(args.get("favorite") == "1"), offset)).fetchall()
    return {"items": [dict(row) for row in rows[:18]], "more": len(rows) > 18, "user_id": uid}


@route("reviews/<rid>")
def review_item(db, uid, rid):
    row = db.execute("SELECT asset,revision,document FROM reviews WHERE user_id=? AND id=?", (uid, rid)).fetchone()
    if not row:
        return _error("复盘不存在", 404)
    return {"id": rid, "user_id": uid, "asset": row["asset"], "revision": row["revision"],
            "document": json.loads(row["document"])}


@route("reviews/<rid>/assets/<aid>")
def review_bytes(db, uid, rid, aid):
    row = db.execute("""SELECT a.kind FROM reviews r JOIN review_assets a ON a.id=r.asset AND a.user_id=r.user_id
                        WHERE r.user_id=? AND r.id=? AND a.id=? AND a.sealed=1""", (uid, rid, aid)).fetchone()
    if not row:
        return _error("快照不存在", 404)
    image = row[0] == "image"

    def chunks():
        # Short reads; never hold a SQLite read transaction for the network transfer.
        if not image:
            yield b"["
        seq = 0
        with closing(trades.get_conn()) as conn:
            conn.execute("PRAGMA query_only=ON")
            while True:
                part = conn.execute("SELECT data FROM review_asset_parts WHERE asset=? AND seq=?", (aid, seq)).fetchone()
                if not part:
                    break
                if image:
                    yield part[0]
                else:
                    if seq:
                        yield b","
                    yield part[0].strip()[1:-1]
                seq += 1
        if not image:
            yield b"]"
    return Response(chunks(), mimetype="image/png" if image else "application/json",
                    headers={"X-Content-Type-Options": "nosniff"})
