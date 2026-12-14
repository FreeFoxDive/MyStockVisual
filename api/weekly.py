"""User-owned weekly strategy accounts and a narrow close-job API."""
from __future__ import annotations

import hashlib
import re
import secrets
from contextlib import closing

from flask import g, request

import trades
import weekly_store as store
from api import api_bp
from api.common import _error, _json, _read_json_body, _require_admin
from weekly_errors import Reason, ValidationError

# 异常仅用于选择固定文案，原文不得进入 JSON 响应。
_VALIDATION_MESSAGES = {reason: reason.value for reason in Reason}


def _response(result, status=200):
    response = _json(result, status, compact=True)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def _lookup(token, *, touch=False):
    if not isinstance(token, str) or not re.fullmatch(r"wk_[a-zA-Z0-9_-]{43}", token):
        return None
    with closing(trades.get_conn()) as conn, conn:
        if touch:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT k.id,k.user_id,u.username FROM weekly_service_keys k "
            "JOIN users u ON u.id=k.user_id WHERE k.digest=? AND k.revoked_at IS NULL",
            (_digest(token),)).fetchone()
        if row and touch:
            conn.execute("UPDATE weekly_service_keys SET last_used_at=? WHERE id=?",
                         (trades._now_iso(), row["id"]))
        return dict(row) if row else None


def authenticate_service():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    key = _lookup(token, touch=True) if scheme.lower() == "bearer" else None
    if not key:
        return _error("周频服务密钥无效或已撤销", 401)
    g.weekly_owner = key["user_id"]


def _uid(value):
    if isinstance(value, str) and re.fullmatch("[0-9]{1,18}", value):
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        return None
    return value


@api_bp.route("/api/weekly/keys", methods=["GET", "POST"])
def weekly_keys():
    if not _require_admin():
        return _error("仅管理员可管理服务密钥", 403)
    with closing(trades.get_conn()) as conn, conn:
        if request.method == "GET":
            rows = conn.execute(
                "SELECT k.id,k.user_id,u.username,k.prefix,k.created_at,k.last_used_at,k.revoked_at "
                "FROM weekly_service_keys k JOIN users u ON u.id=k.user_id ORDER BY k.id DESC")
            return _response({"keys": [dict(row) for row in rows]})
        body = _read_json_body()
        user_id = _uid(body.get("user_id") if isinstance(body, dict) else None)
        if user_id is None:
            return _error("账户无效")
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            return _error("用户不存在", 404)
        token = "wk_" + secrets.token_urlsafe(32)
        cur = conn.execute(
            "INSERT INTO weekly_service_keys(user_id,prefix,digest,created_at) VALUES(?,?,?,?)",
            (user_id, token[:10], _digest(token), trades._now_iso()))
        return _response({"id": cur.lastrowid, "token": token})


@api_bp.delete("/api/weekly/keys/<int:key_id>")
def weekly_revoke_key(key_id):
    if not _require_admin():
        return _error("仅管理员可撤销服务密钥", 403)
    with closing(trades.get_conn()) as conn, conn:
        if key_id >= 2**63 or not conn.execute(
                "UPDATE weekly_service_keys SET revoked_at=coalesce(revoked_at, ?) WHERE id=?",
                (trades._now_iso(), key_id)).rowcount:
            return _error("密钥不存在", 404)
    return _response({"ok": True})


@api_bp.post("/api/weekly/check-key")
def weekly_check_key():
    if not _require_admin():
        return _error("仅管理员可测试服务密钥", 403)
    body = _read_json_body()
    key = _lookup(body.get("token") if isinstance(body, dict) else None)
    if not key:
        return _error("密钥无效或已撤销")
    accounts = store.snapshot(key["user_id"])["accounts"]
    return _response({"ok": True, "username": key["username"],
                      "strategies": [account["strategy"] for account in accounts]})


def _call(func, user_id, body=None):
    try:
        return _response(func(user_id) if body is None else func(user_id, body))
    except store.ConflictError as exc:
        return _error(_VALIDATION_MESSAGES.get(exc.reason, "周频数据冲突，请刷新后重试"), 409)
    except ValidationError as exc:
        return _error(_VALIDATION_MESSAGES.get(exc.reason, "周频数据无效"))
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return _error("周频数据结构或数值无效")


@api_bp.get("/api/weekly/account")
def weekly_account():
    uid = _uid(request.args.get("user_id", g.user["id"]))
    if uid is None:
        return _error("账户无效")
    if uid != g.user["id"] and not _require_admin():
        return _error("只能查看自己的账户", 403)
    return _call(store.account_view, uid)


@api_bp.post("/api/weekly/configure")
@api_bp.post("/api/weekly/flow")
@api_bp.post("/api/weekly/preview")
def weekly_setting():
    body = _read_json_body()
    if not isinstance(body, dict):
        return _error("请求体无效")
    action = request.path.rsplit("/", 1)[-1]
    uid = _uid(body.pop("user_id", g.user["id"]))
    if uid is None:
        return _error("账户无效")
    if uid != g.user["id"] and not (action == "configure" and _require_admin()):
        return _error("只能操作自己的账户", 403)
    if action == "configure" and not _require_admin():
        if not body.get("version") or set(body) - {
                "strategy", "version", "position_mode", "max_position_weight"}:
            return _error("模型绑定须由管理员设置", 403)
    return _call({"configure": store.configure, "flow": store.record_flow,
                  "preview": store.preview}[action], uid, body)


@api_bp.get("/api/weekly/snapshot")
def weekly_snapshot():
    return _call(store.snapshot, g.weekly_owner)


@api_bp.post("/api/weekly/results")
def weekly_results():
    body = _read_json_body()
    if not isinstance(body, dict) or "user_id" in body:
        return _error("周频计算结果格式无效")
    return _call(store.apply_results, g.weekly_owner, body)
