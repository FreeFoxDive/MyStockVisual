"""进程间共享的 AlphaFeed 令牌桶。状态文件须位于各进程共用的缓存目录。"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

FOREGROUND_LOCK_WAIT_S = 0.25


class SharedTokenBucket:
    """用 SQLite 写事务串行化取令牌；取不到令牌时不等待。"""

    def __init__(self, path, rate_per_min, *, allocation="", allocation_rate=None):
        self.path = Path(path)
        self.capacity = int(rate_per_min)
        self.allocation = allocation
        self.allocation_rate = min(self.capacity, int(allocation_rate or self.capacity))
        self.rate = self.allocation_rate / 60.0

    def try_acquire(self, n=1, *, lock_wait_s=1.0):
        """只为 SQLite 锁等待；额度不足时立即返回 False。"""
        if n <= 0:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 重试只消化「立刻返回的 locked」。每轮只用剩余时间，到点返回 False，不把超时乘倍。
        deadline = time.monotonic() + lock_wait_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                return self._claim(n, deadline)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower():
                    raise
                pause = deadline - time.monotonic()
                if pause <= 0:
                    return False
                time.sleep(min(0.02, pause))

    def _claim(self, n, deadline):
        # 独立于 factors.db，构建写 bars 时不能挡住图表取令牌。
        # 保留数据库既有日志模式；取令牌时不争抢切换日志模式所需的锁。
        with closing(sqlite3.connect(str(self.path), timeout=0, isolation_level=None)) as conn:
            def set_remaining_timeout():
                ms = max(0, int((deadline - time.monotonic()) * 1000))
                conn.execute(f"PRAGMA busy_timeout={ms}")

            set_remaining_timeout()
            conn.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                # Upgraded daily ledgers have a balance, but no per-request timestamps.
                # Reserve the remainder of their last minute conservatively once.
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "admissions" not in tables:
                    conn.execute("CREATE TABLE admissions (at REAL NOT NULL, allocation TEXT NOT NULL, units INTEGER NOT NULL)")
                    if "bucket" in tables:
                        row = conn.execute("SELECT updated FROM bucket WHERE name='daily'").fetchone()
                        if row and row[0] > now - 60:
                            conn.execute("INSERT INTO admissions VALUES (?, '', ?)", (row[0], self.capacity))
                conn.execute("DELETE FROM admissions WHERE at <= ?", (now - 60,))
                total, allocated = conn.execute(
                    "SELECT COALESCE(SUM(units), 0), COALESCE(SUM(CASE WHEN allocation=? THEN units END), 0) "
                    "FROM admissions", (self.allocation,)).fetchone()
                if total + n > self.capacity or allocated + n > self.allocation_rate:
                    set_remaining_timeout()
                    conn.commit()
                    return False
                conn.execute("INSERT INTO admissions VALUES (?, ?, ?)", (now, self.allocation, n))
                # 回滚日志模式下，COMMIT 也可能等待读者释放锁，不能再用一整轮预算。
                set_remaining_timeout()
                conn.commit()
                return True
            finally:
                if conn.in_transaction:
                    conn.rollback()
