"""按账号、标的、周期保存整组 MACD 统计椭圆。仅保存时间锚点与比较设置。"""
from contextlib import closing
import json

if __package__:
    from . import trades
else:
    import trades


def init_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS macd_ellipses (
            user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            symbol   TEXT NOT NULL,
            period   TEXT NOT NULL,
            items    TEXT NOT NULL,
            revision INTEGER NOT NULL,
            PRIMARY KEY (user_id, symbol, period)
        )
    """)


def snapshot(user_id, symbol, period, *, items=None, revision=None):
    key = (user_id, symbol, period)
    payload = None
    if items is not None:
        payload = json.dumps(items, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(payload.encode("utf-8")) > 950_000:
            raise ValueError("MACD 椭圆超过存储容量")
    with closing(trades.get_conn()) as conn:
        if payload is not None:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT items, revision FROM macd_ellipses WHERE user_id=? AND symbol=? AND period=?", key
        ).fetchone()
        current = row["revision"] if row else 0
        if payload is None:
            return (json.loads(row["items"]) if row else []), current
        if row and payload == row["items"]:
            return items, current  # 提交后丢响应，重试不增加版本号
        if current != revision:
            raise trades.DrawingConflict("MACD 椭圆已在其他页面更新")
        # 清空时也保留版本，防止旧页面恢复已删除的圈。
        conn.execute(
            """INSERT INTO macd_ellipses(user_id, symbol, period, items, revision)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id, symbol, period) DO UPDATE SET
                    items=excluded.items, revision=excluded.revision""",
            (*key, payload, current + 1),
        )
        conn.commit()
        return items, current + 1
