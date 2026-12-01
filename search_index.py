"""Offline SQLite FTS5 catalogue for fast security search.

The index is disposable: callers build a temporary database and publish it with
``os.replace`` only after all rows have been written and checked.
"""
from __future__ import annotations

import heapq
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unicodedata
import uuid
from operator import itemgetter
from pathlib import Path

_connections = threading.local()


def _manifest_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".manifest.json")


def _resolve(path: Path) -> Path | None:
    """Resolve the published index version without following user-controlled paths."""
    manifest = _manifest_path(path)
    try:
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        name = Path(str(raw["file"])).name
        target = path.parent / name
        if target.exists() and target.parent == path.parent:
            return target
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return path if path.exists() else None  # compatibility with pre-versioned indexes


def index_timestamp(path: str | Path) -> float | None:
    target = _resolve(Path(path))
    return target.stat().st_mtime if target else None


def _cleanup_old_versions(path: Path, keep: int = 3):
    """Bound disk growth; active Windows connections are retained for a later pass."""
    versions = sorted(path.parent.glob(f"{path.stem}.*.sqlite3"),
                      key=lambda candidate: candidate.stat().st_mtime_ns,
                      reverse=True)
    for old in versions[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def close_connection(path: str | Path | None = None):
    """Close the current thread's cached read-only connection (mainly for tests)."""
    ent = getattr(_connections, "entry", None)
    if ent and (path is None or ent[0] == str(Path(path))):
        ent[1].close()
        _connections.entry = None


def _connection(path: Path, target: Path):
    key = str(path)
    stamp = (str(target), target.stat().st_mtime_ns)
    ent = getattr(_connections, "entry", None)
    if ent and ent[0] == key and ent[2] == stamp:
        return ent[1]
    if ent:
        ent[1].close()
    con = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA cache_size=-4096")
    _connections.entry = (key, con, stamp)
    return con


def _tokens(value: str, *, indexing=False):
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    chars = "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", text))
    terms = list(chars) if indexing or len(chars) < 3 else []
    terms.extend(chars[i:i + 3] for i in range(len(chars) - 2))
    return list(dict.fromkeys(terms))


def build_index(rows, path: str | Path) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.stem + ".", suffix=".tmp", dir=path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        con = sqlite3.connect(tmp)
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA user_version=2")
        con.execute("CREATE TABLE securities (symbol TEXT PRIMARY KEY, name TEXT NOT NULL, code TEXT NOT NULL, type TEXT NOT NULL)")
        con.execute("CREATE VIRTUAL TABLE securities_fts USING fts5(symbol, name, code, tokens, content='securities', content_rowid='rowid')")
        clean = []
        seen = set()
        for row in rows or []:
            symbol = str(row.get("symbol") or "").strip().upper()
            name = str(row.get("name") or "").strip()
            code = str(row.get("code") or symbol.split(".")[0]).strip().upper()
            if not symbol or not name or symbol in seen:
                continue
            seen.add(symbol)
            clean.append((symbol, name, code, str(row.get("type") or "stock"),
                          " ".join(_tokens(f"{symbol} {name} {code}", indexing=True))))
        con.executemany("INSERT INTO securities(symbol,name,code,type) VALUES (?,?,?,?)", [r[:4] for r in clean])
        # contentless rebuild is deterministic and avoids relying on rowid order.
        for rowid, row in enumerate(clean, 1):
            con.execute("INSERT INTO securities_fts(rowid,symbol,name,code,tokens) VALUES (?,?,?,?,?)",
                        (rowid, row[0], row[1], row[2], row[4]))
        con.execute("INSERT INTO securities_fts(securities_fts) VALUES ('optimize')")
        con.commit()
        con.close()
        version = path.with_name(f"{path.stem}.{int(time.time() * 1000)}.{uuid.uuid4().hex}.sqlite3")
        os.replace(tmp, version)
        manifest = _manifest_path(path)
        manifest_tmp = manifest.with_suffix(manifest.suffix + ".tmp")
        manifest_tmp.write_text(json.dumps({"file": version.name}, ensure_ascii=False), encoding="utf-8")
        os.replace(manifest_tmp, manifest)
        _cleanup_old_versions(path)
        return len(clean)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def search(path: str | Path, query: str, limit: int | None = None, *, rank=None):
    raw = unicodedata.normalize("NFKC", str(query or "")).strip().lower()
    target = _resolve(Path(path))
    if not raw or not target:
        return []
    con = _connection(Path(path), target)
    tokens = _tokens(raw)
    if tokens and con.execute("PRAGMA user_version").fetchone()[0] >= 2:
        candidates = con.execute(
            "SELECT s.symbol,s.name,s.code,s.type FROM securities_fts f "
            "JOIN securities s ON s.rowid=f.rowid WHERE securities_fts MATCH ? ORDER BY s.rowid",
            (" AND ".join('"' + token + '"' for token in tokens[:32]),),
        )
    else:
        # 老索引尚未做全角归一。下次发布前保留和内存目录相同的匹配语义。
        candidates = con.execute("SELECT symbol,name,code,type FROM securities ORDER BY rowid")

    def matches():
        for symbol, name, code, kind in candidates:
            fields = [unicodedata.normalize("NFKC", field).lower() for field in (symbol, name, code)]
            if any(raw in field for field in fields):
                row = {"symbol": symbol, "name": name, "code": code, "type": kind}
                yield (rank(row) if rank else raw not in fields), row

    order = itemgetter(0)
    hits = sorted(matches(), key=order) if limit is None else heapq.nsmallest(limit, matches(), key=order)
    return [row for _, row in hits]
