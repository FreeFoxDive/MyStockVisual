# -*- coding: utf-8 -*-
"""visual/trades.py 后端模块的单元测试。

覆盖范围（纯标准库，无网络依赖，可离线运行）：
- 建库 / 迁移 / 种子模型（A–E）
- 口令哈希与校验（PBKDF2-SHA256）
- 鉴权：create_user / login / 会话过期与撤销
- 用户管理：list / count / delete / reset_password
- 搜索/浏览历史：迁移 / 归一化 / 去重截断 / 账号隔离
- 模型 CRUD：软删除 / 恢复 / 名称唯一性 / 停用后同名复用
- 交易 CRUD：字段校验 / 归一化 / 账户隔离 / 过滤 / 分页
- 统计：summary / series(周/月/年) / by_symbol / by_model / open_positions / 日期区间

运行：
    venv/Scripts/python.exe -u visual/test/test_trades.py
"""

import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date as _date, datetime, timedelta, timezone
from unittest import mock

# visual/ 不是包（无 __init__.py），把其目录加入 sys.path 后直接 import trades
_VISUAL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _VISUAL_DIR not in sys.path:
    sys.path.insert(0, _VISUAL_DIR)

import trades  # noqa: E402


def _week_label(d):
    """把 'YYYY-MM-DD' 转成 trades.compute_stats 里的 ISO 周标签, 如 '2026-W33'。"""
    iso = _date.fromisoformat(d).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


# 测试期间把 PBKDF2 迭代次数调低, 口令哈希测试从 ~0.1s/次 降到毫秒级
trades.PBKDF2_ITERATIONS = 1000

# 默认宽松日K: 覆盖既有用例价格区间, 跳过真实行情拉取
_PERMISSIVE_BAR = {"high": 99999.0, "low": 0.01, "volume": 1_000_000, "open": 10.0, "close": 10.0}


def _permissive_bar(symbol, date_str):
    return dict(_PERMISSIVE_BAR, date=str(date_str)[:10])


def _permissive_bars(symbol, dates):
    return {str(d)[:10]: dict(_PERMISSIVE_BAR, date=str(d)[:10]) for d in dates}


class TradesTestCase(unittest.TestCase):
    """每个测试用独立的临时 DB 文件, 保证互相隔离。

    注意: 不能用 ':memory:' —— trades.get_conn() 每次开新连接, 内存库会各自独立。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self._tmp.name, "test_trades.db")
        trades.init_db(self.db_path)
        trades.PBKDF2_ITERATIONS = 1000
        self._bar_patch = mock.patch("market.get_daily_bar", side_effect=_permissive_bar)
        self._bar_patch.start()
        self.addCleanup(self._bar_patch.stop)
        self._bars_patch = mock.patch("market.get_daily_bars", side_effect=_permissive_bars)
        self._bars_patch.start()
        self.addCleanup(self._bars_patch.stop)

    def tearDown(self):
        self._tmp.cleanup()

    # ---- 辅助构造 ----
    def _make_user(self, username="alice", password="secret123", is_admin=False):
        return trades.create_user(username, password, is_admin=is_admin)

    @staticmethod
    def _closed(symbol="000001.SZ", name="平安银行", entry=10.0, exit_=13.0,
                qty=100, entry_date="2026-01-05", exit_date="2026-01-12",
                reason="突破买入", exit_reason="止盈(达到目标价)", model_id=None,
                **extra):
        d = {
            "symbol": symbol, "name": name, "status": "closed",
            "entry_price": entry, "exit_price": exit_, "quantity": qty,
            "entry_date": entry_date, "exit_date": exit_date,
            "entry_reason": reason, "exit_reason": exit_reason,
            "model_id": model_id,
        }
        d.update(extra)
        return d

    @staticmethod
    def _open(symbol="300750.SZ", name="宁德时代", entry=200.0, qty=100,
              entry_date="2026-08-01", reason="动力绿转", model_id=None,
              **extra):
        d = {
            "symbol": symbol, "name": name, "status": "open",
            "entry_price": entry, "quantity": qty,
            "entry_date": entry_date, "entry_reason": reason,
            "model_id": model_id,
        }
        d.update(extra)
        return d

    def _assert_value_error(self, fn, *args, sub=None, **kwargs):
        with self.assertRaises(ValueError) as cm:
            fn(*args, **kwargs)
        if sub is not None:
            self.assertIn(sub, str(cm.exception))


# ---------------------------------------------------------------------------
# 1. 建库 / 种子 / 迁移
# ---------------------------------------------------------------------------
class TestInitDb(TradesTestCase):
    def test_seed_models_created_in_order(self):
        models = trades.list_models(active_only=False)
        self.assertEqual([m["name"] for m in models],
                         ["A 60分钟超短", "B 日线波段", "C 日线波段·阳包阴",
                          "D 动力管线", "E K线反转管线"])
        self.assertEqual([m["id"] for m in models], [1, 2, 3, 4, 5])
        self.assertTrue(all(m["active"] == 1 for m in models))
        self.assertEqual([m["hold_days"] for m in models], [3, 20, 10, 7, None])

    def test_init_db_idempotent_no_reseed(self):
        trades.create_model("自定义模型", "")
        trades.init_db(self.db_path)  # 再次 init 不应重复播种
        names = [m["name"] for m in trades.list_models(active_only=False)]
        self.assertEqual(names.count("A 60分钟超短"), 1)
        self.assertIn("自定义模型", names)

    def test_migration_adds_model_id_column(self):
        # 新建库自带 model_id; 模拟旧库: 先手工删列无法直接测, 此处验证列存在
        with trades.get_conn() as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(trades)")}
        self.assertIn("model_id", cols)

    def test_migration_adds_hold_days_and_backfills_abcd(self):
        import sqlite3
        old_db = os.path.join(self._tmp.name, "old_models.db")
        conn = sqlite3.connect(old_db)
        conn.executescript("""
            CREATE TABLE models (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                deleted_at TEXT
            );
        """)
        now = "2026-01-01T00:00:00"
        conn.executemany(
            "INSERT INTO models(name, description, created_at) VALUES(?,?,?)",
            [
                ("A 60分钟超短", "", now),
                ("B 日线波段", "", now),
                ("C 日线波段·阳包阴", "", now),
                ("D 动力管线", "", now),
                ("E K线反转管线", "", now),
                ("自定义模型", "", now),
            ],
        )
        conn.commit()
        conn.close()
        trades.init_db(old_db)
        hold = {m["name"]: m["hold_days"] for m in trades.list_models(active_only=False)}
        self.assertEqual(hold["A 60分钟超短"], 3)
        self.assertEqual(hold["B 日线波段"], 20)
        self.assertEqual(hold["C 日线波段·阳包阴"], 10)
        self.assertEqual(hold["D 动力管线"], 7)
        self.assertIsNone(hold["E K线反转管线"])
        self.assertIsNone(hold["自定义模型"])


# ---------------------------------------------------------------------------
# 2. 口令哈希与校验
# ---------------------------------------------------------------------------
class TestPassword(TradesTestCase):
    def test_hash_and_verify_roundtrip(self):
        h, salt = trades.hash_password("secret123")
        self.assertTrue(trades.verify_password("secret123", salt, h))
        self.assertFalse(trades.verify_password("wrong", salt, h))

    def test_hash_random_salt(self):
        h1, s1 = trades.hash_password("same")
        h2, s2 = trades.hash_password("same")
        self.assertNotEqual(s1, s2)
        self.assertNotEqual(h1, h2)

    def test_verify_wrong_salt(self):
        h, _ = trades.hash_password("secret123")
        _, other_salt = trades.hash_password("whatever")
        self.assertFalse(trades.verify_password("secret123", other_salt, h))


# ---------------------------------------------------------------------------
# 3. 鉴权
# ---------------------------------------------------------------------------
class TestAuth(TradesTestCase):
    def test_create_user_validation(self):
        self._assert_value_error(trades.create_user, "a", "secret123",
                                 sub="用户名长度需 2~32 个字符")
        self._assert_value_error(trades.create_user, "x" * 33, "secret123",
                                 sub="用户名长度需 2~32 个字符")
        self._assert_value_error(trades.create_user, "bob", "123",
                                 sub="密码至少 6 位")

    def test_create_user_duplicate(self):
        self._make_user("alice", "secret123")
        self._assert_value_error(trades.create_user, "alice", "secret123",
                                 sub="用户名已存在")

    def test_username_stripped(self):
        uid = trades.create_user("  alice  ", "secret123")
        self.assertEqual(trades.list_users()[0]["username"], "alice")
        self.assertEqual(trades.login("alice", "secret123")[0] is not None, True)
        self.assertEqual(uid > 0, True)

    def test_login_success_and_failure(self):
        self._make_user("alice", "secret123")
        ok = trades.login("alice", "secret123")
        self.assertIsNotNone(ok)
        token, expires = ok
        self.assertTrue(token)
        self.assertTrue(expires)
        self.assertIsNone(trades.login("alice", "wrong"))
        self.assertIsNone(trades.login("nobody", "secret123"))

    def test_session_roundtrip(self):
        uid = self._make_user("alice", "secret123", is_admin=True)
        token, _ = trades.login("alice", "secret123")
        sess = trades.get_session(token)
        self.assertEqual(sess["id"], uid)
        self.assertEqual(sess["username"], "alice")
        self.assertIs(sess["is_admin"], True)

    def test_get_session_invalid(self):
        self.assertIsNone(trades.get_session("deadbeef"))

    def test_session_revoked_by_logout(self):
        self._make_user("alice", "secret123")
        token, _ = trades.login("alice", "secret123")
        self.assertIsNotNone(trades.get_session(token))
        trades.delete_session(token)
        self.assertIsNone(trades.get_session(token))

    def test_session_expiry(self):
        self._make_user("alice", "secret123")
        token, _ = trades.login("alice", "secret123")
        # 手动把过期时间改到过去, 模拟过期
        with trades.get_conn() as conn:
            conn.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00' WHERE token=?",
                         (token,))
        self.assertIsNone(trades.get_session(token))

    def test_create_session_sweeps_expired_rows(self):
        """新建会话时顺带清扫全部过期行 (原 token 不再复现的被遗弃登录)。"""
        uid = self._make_user("sweeper", "secret123")
        token, _ = trades.create_session(uid)
        with trades.get_conn() as conn:
            conn.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00' WHERE token=?",
                         (token,))
            conn.commit()
            n = conn.execute("SELECT COUNT(*) AS c FROM sessions").fetchone()["c"]
            self.assertEqual(n, 1, "过期行此时仍在 (get_session 才惰性删)")
        token2, _ = trades.create_session(uid)
        with trades.get_conn() as conn:
            rows = conn.execute("SELECT token FROM sessions").fetchall()
        self.assertEqual(len(rows), 1, "过期行应被顺带清扫")
        self.assertEqual(rows[0]["token"], token2)
        self.assertIsNotNone(trades.get_session(token2))


# ---------------------------------------------------------------------------
# 4. 用户管理
# ---------------------------------------------------------------------------
class TestUserAdmin(TradesTestCase):
    def test_count_admins(self):
        self.assertEqual(trades.count_admins(), 0)
        self._make_user("admin", "secret123", is_admin=True)
        self.assertEqual(trades.count_admins(), 1)

    def test_list_users_shape(self):
        uid = self._make_user("alice", "secret123", is_admin=True)
        users = trades.list_users()
        self.assertEqual(len(users), 1)
        u = users[0]
        self.assertEqual(u["id"], uid)
        self.assertEqual(u["username"], "alice")
        self.assertIs(u["is_admin"], True)
        self.assertIn("created_at", u)

    def test_delete_admin_rejected(self):
        uid = self._make_user("admin", "secret123", is_admin=True)
        self._assert_value_error(trades.delete_user, uid, sub="不能删除管理员")

    def test_delete_user_ok_and_not_found(self):
        uid = self._make_user("alice", "secret123")
        self.assertTrue(trades.delete_user(uid))
        self.assertFalse(trades.delete_user(uid))  # 已删除 → 不存在

    def test_delete_user_cascades_trades(self):
        uid = self._make_user("alice", "secret123")
        trades.create_trade(uid, self._closed())
        trades.delete_user(uid)
        records, total = trades.list_trades(uid, {})
        self.assertEqual(total, 0)

    def test_reset_password(self):
        uid = self._make_user("alice", "oldpass123")
        self.assertTrue(trades.reset_password(uid, "newpass123"))
        self.assertIsNotNone(trades.login("alice", "newpass123"))
        self.assertIsNone(trades.login("alice", "oldpass123"))

    def test_reset_password_short_and_not_found(self):
        uid = self._make_user("alice", "oldpass123")
        self._assert_value_error(trades.reset_password, uid, "123",
                                 sub="密码至少 6 位")
        self.assertFalse(trades.reset_password(999999, "newpass123"))

    def test_reset_password_revokes_sessions(self):
        self._make_user("alice", "oldpass123")
        token, _ = trades.login("alice", "oldpass123")
        self.assertIsNotNone(trades.get_session(token))
        uid = trades.list_users()[0]["id"]
        trades.reset_password(uid, "newpass123")
        self.assertIsNone(trades.get_session(token))


# ---------------------------------------------------------------------------
# 5. 模型 CRUD
# ---------------------------------------------------------------------------
class TestModelCRUD(TradesTestCase):
    def test_create_model(self):
        mid = trades.create_model("F 突破模型", "描述")
        self.assertGreater(mid, 0)
        models = {m["id"]: m for m in trades.list_models(active_only=False)}
        self.assertEqual(models[mid]["name"], "F 突破模型")
        self.assertEqual(models[mid]["description"], "描述")
        self.assertIsNone(models[mid]["hold_days"])

    def test_create_model_hold_days(self):
        mid = trades.create_model("F 突破模型", "", 15)
        m = next(x for x in trades.list_models(active_only=False) if x["id"] == mid)
        self.assertEqual(m["hold_days"], 15)
        mid2 = trades.create_model("G 空持仓", "", "")
        m2 = next(x for x in trades.list_models(active_only=False) if x["id"] == mid2)
        self.assertIsNone(m2["hold_days"])

    def test_create_model_hold_days_validation(self):
        self._assert_value_error(trades.create_model, "F", "", 0,
                                 sub="推荐持仓交易日须为")
        self._assert_value_error(trades.create_model, "F", "", 251,
                                 sub="推荐持仓交易日须为")
        self._assert_value_error(trades.create_model, "F", "", "x",
                                 sub="推荐持仓交易日无效")

    def test_create_model_validation(self):
        self._assert_value_error(trades.create_model, "", "", sub="模型名称不能为空")
        self._assert_value_error(trades.create_model, "x" * 65, "", sub="模型名称过长")

    def test_create_model_duplicate_active(self):
        self._assert_value_error(trades.create_model, "A 60分钟超短", "",
                                 sub="模型名已存在")

    def test_update_model(self):
        self.assertTrue(trades.update_model(1, "A 改名", "新描述"))
        m = next(x for x in trades.list_models(active_only=False) if x["id"] == 1)
        self.assertEqual(m["name"], "A 改名")
        self.assertEqual(m["description"], "新描述")
        self.assertEqual(m["hold_days"], 3)  # 未传 hold_days 不改
        self.assertFalse(trades.update_model(999, "不存在", ""))

    def test_update_model_hold_days(self):
        self.assertTrue(trades.update_model(1, "A 60分钟超短", "", 5))
        m = next(x for x in trades.list_models(active_only=False) if x["id"] == 1)
        self.assertEqual(m["hold_days"], 5)
        self.assertTrue(trades.update_model(1, "A 60分钟超短", "", None))
        m = next(x for x in trades.list_models(active_only=False) if x["id"] == 1)
        self.assertIsNone(m["hold_days"])

    def test_update_model_duplicate(self):
        self._assert_value_error(trades.update_model, 2, "A 60分钟超短", "",
                                 sub="模型名已存在")

    def test_soft_delete_and_restore(self):
        self.assertTrue(trades.delete_model(1))
        models = trades.list_models(active_only=False)
        m = next(x for x in models if x["id"] == 1)
        self.assertEqual(m["active"], 0)
        self.assertIsNotNone(m["deleted_at"])
        # active_only 默认过滤停用项
        self.assertEqual([x["id"] for x in trades.list_models(active_only=True)],
                         [2, 3, 4, 5])

        self.assertTrue(trades.restore_model(1))
        m = next(x for x in trades.list_models(active_only=False) if x["id"] == 1)
        self.assertEqual(m["active"], 1)
        self.assertIsNone(m["deleted_at"])

    def test_delete_model_not_found(self):
        self.assertFalse(trades.delete_model(999))
        self.assertFalse(trades.restore_model(999))

    def test_reuse_name_after_soft_delete(self):
        # 停用后同名可复用
        trades.delete_model(1)
        mid = trades.create_model("A 60分钟超短", "")
        self.assertGreater(mid, 5)

    def test_restore_conflict_with_active_duplicate(self):
        trades.delete_model(1)
        trades.create_model("A 60分钟超短", "")  # 占用同名
        self._assert_value_error(trades.restore_model, 1,
                                 sub="模型名与启用中的模型重复")


# ---------------------------------------------------------------------------
# 6. 交易 CRUD
# ---------------------------------------------------------------------------
class TestTradeCRUD(TradesTestCase):
    def test_optional_trade_clocks_roundtrip_clear_and_legacy_update(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._closed(entry_time="093527", exit_time="14:20"))
        self.assertEqual((t["entry_time"], t["exit_time"]), ("09:35:27", "14:20"))
        t = trades.update_trade(uid, t["id"], {"entry_note": "旧客户端"})
        self.assertEqual((t["entry_time"], t["exit_time"]), ("09:35:27", "14:20"))
        chart = trades.list_trades(uid, {"symbol": t["symbol"]}, chart=True)[0][0]
        self.assertEqual((chart["entry_time"], chart["exit_time"]), ("09:35:27", "14:20"))
        t = trades.update_trade(uid, t["id"], {"entry_time": None, "status": "open"})
        self.assertIsNone(t["entry_time"])
        self.assertIsNone(t["exit_time"])
        for invalid in ("2500", "09:60", "09:35:72", "x", 935):
            self._assert_value_error(trades.update_trade, uid, t["id"], {"entry_time": invalid}, sub="买入时间无效")

    def test_create_open_trade(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open())
        self.assertIsNone(t["exit_price"])
        self.assertIsNone(t["pnl"])
        self.assertIsNone(t["return_pct"])
        self.assertEqual(t["symbol"], "300750.SZ")

    def test_create_closed_trade_computes_pnl(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._closed())
        self.assertEqual(t["pnl"], 300.0)
        self.assertEqual(t["return_pct"], 30.0)

    def test_symbol_uppercased(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._closed(symbol="600519.sh"))
        self.assertEqual(t["symbol"], "600519.SH")

    def test_closed_trade_validation(self):
        uid = self._make_user()
        # 缺股票代码
        self._assert_value_error(trades.create_trade, uid,
                                 {"status": "closed"}, sub="缺少股票代码")
        # 状态非法
        d = self._closed(); d["status"] = "pending"
        self._assert_value_error(trades.create_trade, uid, d,
                                 sub="status 必须为 open 或 closed")
        # 买入价无效 / 必须大于 0
        d = self._closed(); d["entry_price"] = "abc"
        self._assert_value_error(trades.create_trade, uid, d, sub="买入价无效")
        d = self._closed(); d["entry_price"] = 0
        self._assert_value_error(trades.create_trade, uid, d, sub="买入价必须大于 0")
        # 数量无效 / 必须大于 0
        d = self._closed(); d["quantity"] = "x"
        self._assert_value_error(trades.create_trade, uid, d, sub="数量无效")
        d = self._closed(); d["quantity"] = 0
        self._assert_value_error(trades.create_trade, uid, d, sub="数量必须大于 0")
        # 买入日期
        d = self._closed(); d["entry_date"] = "2026/01/05"
        self._assert_value_error(trades.create_trade, uid, d,
                                 sub="买入日期无效 (格式 YYYY-MM-DD)")
        # 缺买入理由
        d = self._closed(); d["entry_reason"] = ""
        self._assert_value_error(trades.create_trade, uid, d, sub="缺少买入理由")
        # 退出价
        d = self._closed(); d["exit_price"] = "abc"
        self._assert_value_error(trades.create_trade, uid, d, sub="退出价无效")
        d = self._closed(); d["exit_price"] = -1
        self._assert_value_error(trades.create_trade, uid, d, sub="退出价必须大于 0")
        # 卖出日期
        d = self._closed(); d["exit_date"] = "bad"
        self._assert_value_error(trades.create_trade, uid, d,
                                 sub="卖出日期无效 (格式 YYYY-MM-DD)")
        # 卖出日期早于买入日期
        d = self._closed(exit_date="2026-01-01")
        self._assert_value_error(trades.create_trade, uid, d,
                                 sub="卖出日期不能早于买入日期")
        # 缺卖出理由
        d = self._closed(); d["exit_reason"] = ""
        self._assert_value_error(trades.create_trade, uid, d, sub="缺少卖出理由")

    def test_model_id_validation(self):
        uid = self._make_user()
        d = self._closed(model_id="abc")
        self._assert_value_error(trades.create_trade, uid, d, sub="模型无效")
        d = self._closed(model_id=999)
        self._assert_value_error(trades.create_trade, uid, d, sub="模型不存在")

    def test_model_id_accepts_soft_deleted(self):
        uid = self._make_user()
        trades.delete_model(4)
        t = trades.create_trade(uid, self._closed(model_id=4))
        self.assertEqual(t["model_id"], 4)

    def test_get_trade_isolation(self):
        u1 = self._make_user("alice", "secret123")
        u2 = self._make_user("bob", "secret123")
        t = trades.create_trade(u1, self._closed())
        self.assertIsNotNone(trades.get_trade(u1, t["id"]))
        self.assertIsNone(trades.get_trade(u2, t["id"]))  # 他人不可见

    def test_list_trades_filters_and_pagination(self):
        uid = self._make_user()
        for s, n, p in [("000001.SZ", "平安银行", 10.0),
                        ("600519.SH", "贵州茅台", 1500.0),
                        ("000002.SZ", "万科A", 8.0)]:
            trades.create_trade(uid, self._closed(symbol=s, name=n, entry=p, exit_=p))
        # 全部 3 条
        records, total = trades.list_trades(uid, {})
        self.assertEqual(total, 3)
        # symbol 过滤
        _, total = trades.list_trades(uid, {"symbol": "000001.SZ"})
        self.assertEqual(total, 1)
        # status 过滤
        trades.create_trade(uid, self._open())
        _, total = trades.list_trades(uid, {"status": "open"})
        self.assertEqual(total, 1)
        # q 模糊匹配
        _, total = trades.list_trades(uid, {"q": "茅台"})
        self.assertEqual(total, 1)
        _, total = trades.list_trades(uid, {"q": "600519"})
        self.assertEqual(total, 1)
        # 分页
        records, total = trades.list_trades(uid, {"limit": 2, "offset": 0})
        self.assertEqual(total, 4)
        self.assertEqual(len(records), 2)

    def test_list_trades_model_id_filter(self):
        uid = self._make_user()
        trades.create_trade(uid, self._closed(model_id=4))
        trades.create_trade(uid, self._closed(
            symbol="600519.SH", name="贵州茅台", entry=1500.0, exit_=1500.0, model_id=2))
        trades.create_trade(uid, self._closed(
            symbol="000002.SZ", name="万科A", entry=8.0, exit_=8.0, model_id=None))
        trades.create_trade(uid, self._open(model_id=4))
        _, total = trades.list_trades(uid, {"model_id": 4})
        self.assertEqual(total, 2)
        _, total = trades.list_trades(uid, {"model_id": "none"})
        self.assertEqual(total, 1)
        _, total = trades.list_trades(uid, {"model_id": "null"})
        self.assertEqual(total, 1)
        recs, total = trades.list_trades(uid, {"model_id": 4, "status": "open"})
        self.assertEqual(total, 1)
        self.assertEqual(recs[0]["status"], "open")
        recs, total = trades.list_trades(uid, {"model_id": "2"})
        self.assertEqual(total, 1)
        self.assertEqual(recs[0]["model_id"], 2)
        _, total = trades.list_trades(uid, {"model_id": ""})
        self.assertEqual(total, 4)

    def test_update_trade(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._closed())
        upd = trades.update_trade(uid, t["id"], {"exit_price": 11.0, "quantity": 200})
        self.assertEqual(upd["exit_price"], 11.0)
        self.assertEqual(upd["pnl"], 200.0)  # (11-10)*200
        self.assertEqual(upd["return_pct"], 10.0)
        self.assertIsNone(trades.update_trade(uid, 999, {"quantity": 1}))

    def test_delete_trade(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._closed())
        self.assertTrue(trades.delete_trade(uid, t["id"]))
        self.assertIsNone(trades.get_trade(uid, t["id"]))
        self.assertFalse(trades.delete_trade(uid, t["id"]))


# ---------------------------------------------------------------------------
# 7. 统计
# ---------------------------------------------------------------------------
class TestStats(TradesTestCase):
    def _seed(self, uid):
        """4 平仓 + 1 持仓, 覆盖盈利/亏损/持平/多股票/多模型/无模型。"""
        # 盈利 300 (000001, D, 1月)
        trades.create_trade(uid, self._closed(
            symbol="000001.SZ", name="平安银行", entry=10.0, exit_=13.0, qty=100,
            entry_date="2026-01-05", exit_date="2026-01-12", model_id=4))
        # 盈利 200 (000001, D, 1月)
        trades.create_trade(uid, self._closed(
            symbol="000001.SZ", name="平安银行", entry=8.0, exit_=10.0, qty=100,
            entry_date="2026-01-15", exit_date="2026-01-22", model_id=4))
        # 亏损 100 (600519, B, 2月)
        trades.create_trade(uid, self._closed(
            symbol="600519.SH", name="贵州茅台", entry=1000.0, exit_=900.0, qty=1,
            entry_date="2026-02-02", exit_date="2026-02-09", model_id=2))
        # 持平 0 (000002, 无模型, 3月)
        trades.create_trade(uid, self._closed(
            symbol="000002.SZ", name="万科A", entry=5.0, exit_=5.0, qty=10,
            entry_date="2026-03-01", exit_date="2026-03-08", model_id=None))
        # 持仓 (300750)
        trades.create_trade(uid, self._open())

    def test_summary(self):
        uid = self._make_user()
        self._seed(uid)
        s = trades.compute_stats(uid)["summary"]
        self.assertEqual(s["closed_count"], 4)
        self.assertEqual(s["open_count"], 1)
        self.assertEqual(s["win_count"], 2)
        self.assertEqual(s["loss_count"], 1)
        self.assertEqual(s["break_even_count"], 1)
        self.assertEqual(s["total_pnl"], 400.0)
        self.assertEqual(s["total_return_pct"], 14.04)  # 400 / (1000+800+1000+50) * 100
        self.assertEqual(s["win_rate"], 66.67)
        self.assertEqual(s["profit_factor"], 5.0)
        self.assertEqual(s["avg_win"], 250.0)
        self.assertEqual(s["avg_loss"], -100.0)
        self.assertEqual(s["max_win"]["pnl"], 300.0)
        self.assertEqual(s["max_win"]["return_pct"], 30.0)
        self.assertEqual(s["max_win"]["symbol"], "000001.SZ")
        self.assertEqual(s["max_loss"]["pnl"], -100.0)
        self.assertEqual(s["max_loss"]["return_pct"], -10.0)
        self.assertEqual(s["max_loss"]["symbol"], "600519.SH")
        self.assertEqual(s["avg_holding_days"], 7.0)

    def test_summary_no_closed_trades(self):
        uid = self._make_user()
        s = trades.compute_stats(uid)["summary"]
        self.assertEqual(s["closed_count"], 0)
        self.assertEqual(s["total_pnl"], 0)
        self.assertEqual(s["total_return_pct"], 0.0)
        self.assertIsNone(s["win_rate"])
        self.assertIsNone(s["profit_factor"])
        self.assertIsNone(s["avg_win"])
        self.assertIsNone(s["avg_loss"])
        self.assertIsNone(s["max_win"])
        self.assertIsNone(s["max_loss"])
        self.assertIsNone(s["avg_holding_days"])

    def test_series_month(self):
        uid = self._make_user()
        self._seed(uid)
        series = trades.compute_stats(uid)["series"]["month"]
        self.assertEqual([b["label"] for b in series],
                         ["2026-01", "2026-02", "2026-03"])
        self.assertEqual(series[0]["pnl"], 500.0)
        self.assertEqual(series[0]["win_rate"], 100.0)
        self.assertEqual(series[1]["pnl"], -100.0)
        self.assertEqual(series[1]["win_rate"], 0.0)
        self.assertEqual(series[2]["pnl"], 0.0)
        self.assertIsNone(series[2]["win_rate"])

    def test_series_week_and_year(self):
        uid = self._make_user()
        self._seed(uid)
        stats = trades.compute_stats(uid)
        weeks = stats["series"]["week"]
        self.assertEqual([b["label"] for b in weeks],
                         [_week_label("2026-01-12"), _week_label("2026-01-22"),
                          _week_label("2026-02-09"), _week_label("2026-03-08")])
        years = stats["series"]["year"]
        self.assertEqual([b["label"] for b in years], ["2026"])
        self.assertEqual(years[0]["pnl"], 400.0)
        self.assertEqual(years[0]["win_rate"], 66.67)

    def test_by_symbol(self):
        uid = self._make_user()
        self._seed(uid)
        by_symbol = trades.compute_stats(uid)["by_symbol"]
        # 按盈亏降序
        self.assertEqual([x["symbol"] for x in by_symbol],
                         ["000001.SZ", "000002.SZ", "600519.SH"])
        self.assertEqual(by_symbol[0]["pnl"], 500.0)
        self.assertEqual(by_symbol[0]["count"], 2)
        self.assertEqual(by_symbol[0]["win_rate"], 100.0)
        self.assertEqual(by_symbol[1]["pnl"], 0.0)
        self.assertIsNone(by_symbol[1]["win_rate"])
        self.assertEqual(by_symbol[2]["pnl"], -100.0)
        self.assertEqual(by_symbol[2]["win_rate"], 0.0)

    def test_by_model(self):
        uid = self._make_user()
        self._seed(uid)
        by_model = trades.compute_stats(uid)["by_model"]
        self.assertEqual([x["name"] for x in by_model],
                         ["D 动力管线", "无", "B 日线波段"])
        self.assertEqual(by_model[0]["pnl"], 500.0)
        self.assertEqual(by_model[0]["count"], 2)
        self.assertEqual(by_model[0]["win_rate"], 100.0)
        self.assertTrue(by_model[0]["active"])
        self.assertEqual(by_model[1]["pnl"], 0.0)
        self.assertIsNone(by_model[1]["model_id"])
        self.assertEqual(by_model[2]["pnl"], -100.0)

    def test_by_model_soft_deleted_suffix(self):
        uid = self._make_user()
        trades.create_trade(uid, self._closed(model_id=4))
        trades.delete_model(4)
        by_model = trades.compute_stats(uid)["by_model"]
        self.assertEqual(by_model[0]["name"], "D 动力管线（已删除）")
        self.assertFalse(by_model[0]["active"])
        self.assertEqual(by_model[0]["pnl"], 300.0)

    def test_date_range(self):
        uid = self._make_user()
        self._seed(uid)
        s = trades.compute_stats(uid, start="2026-01-01", end="2026-01-31")
        self.assertEqual(s["summary"]["closed_count"], 2)
        self.assertEqual(s["summary"]["total_pnl"], 500.0)
        s = trades.compute_stats(uid, start="2026-03-01", end="2026-03-31")
        self.assertEqual(s["summary"]["closed_count"], 1)
        self.assertEqual(s["summary"]["total_pnl"], 0.0)

    def test_open_positions(self):
        uid = self._make_user()
        self._seed(uid)
        pos = trades.compute_stats(uid)["open_positions"]
        self.assertEqual(len(pos), 1)
        self.assertEqual(pos[0]["symbol"], "300750.SZ")
        self.assertEqual(pos[0]["entry_price"], 200.0)
        self.assertEqual(pos[0]["quantity"], 100)
        self.assertIn("model_id", pos[0])
        self.assertIsNone(pos[0]["model_id"])


# ---------------------------------------------------------------------------
# 8. 理由分类常量
# ---------------------------------------------------------------------------
class TestReasons(TradesTestCase):
    def test_entry_reasons(self):
        # 绿转=买入, 蓝转=买入
        self.assertIn("动力绿转", trades.ENTRY_REASONS)
        self.assertIn("动力蓝转", trades.ENTRY_REASONS)
        self.assertIn("其他", trades.ENTRY_REASONS)
        self.assertNotIn("动力红转", trades.ENTRY_REASONS)

    def test_exit_reasons(self):
        # 红转=卖出
        self.assertIn("动力红转", trades.EXIT_REASONS)
        self.assertIn("其他", trades.EXIT_REASONS)
        self.assertNotIn("动力绿转", trades.EXIT_REASONS)
        self.assertNotIn("动力蓝转", trades.EXIT_REASONS)

    def test_no_overlap_of_direction_markers(self):
        # 红转=卖出(仅EXIT), 绿转/蓝转=买入(仅ENTRY)
        self.assertIn("动力红转", trades.EXIT_REASONS)
        self.assertNotIn("动力红转", trades.ENTRY_REASONS)
        self.assertIn("动力绿转", trades.ENTRY_REASONS)
        self.assertNotIn("动力绿转", trades.EXIT_REASONS)
        self.assertIn("动力蓝转", trades.ENTRY_REASONS)
        self.assertNotIn("动力蓝转", trades.EXIT_REASONS)


# ---------------------------------------------------------------------------
# 9. 融资买入与批次交易 (多次买卖/加仓减仓/做T)
# ---------------------------------------------------------------------------
class TestFinancing(TradesTestCase):
    def test_migration_keeps_old_trades_self_funded(self):
        uid = self._make_user()
        trades.create_trade(uid, self._closed())
        trades.create_trade(uid, dict(type="batch", symbol="600000.SH", name="历史持仓", legs=[
            dict(side="buy", date="2026-01-09", price=10, quantity=3600),
        ]))
        conn = trades.get_conn()
        try:
            with conn:
                conn.execute("ALTER TABLE trades DROP COLUMN financing_rate")
                conn.execute("ALTER TABLE trade_legs DROP COLUMN financing_rate")
        finally:
            conn.close()
        trades.init_db(self.db_path)
        trades.init_db(self.db_path)
        rows, count = trades.list_trades(uid, fee_config=trades.get_user_fees(uid))
        self.assertEqual(count, 2)
        for row in rows:
            self.assertIsNone(row["financing_rate"])
            self.assertEqual(row["fee_breakdown"]["financing_interest"], 0)
            for leg in row.get("legs", []):
                self.assertIsNone(leg["financing_rate"])

    def test_single_snapshot_open_close_and_disable_fees(self):
        uid = self._make_user()
        rate = trades.get_user_fees(uid)["financing_rate"]
        self.assertEqual(rate, 0.0699)
        bought = trades.create_trade(uid, self._open(symbol="600000.SH", entry=10, qty=3600,
                                                     entry_date="2026-01-09", financing_rate=rate))
        trades.update_user_fees(uid, {"financing_rate": 0.04})
        fees = trades.get_user_fees(uid)
        self.assertEqual(fees["financing_rate"], 0.04)
        with mock.patch.object(trades, "_today_iso", return_value="2026-01-11"):
            opened = trades.list_trades(uid, fee_config=fees)[0][0]
            self.assertEqual(opened["fee_breakdown"]["financing_interest"], 13.98)
            self.assertEqual(opened["fees"], 19.34)
            self.assertIsNone(opened["pnl"])
            summary = trades.compute_stats(uid, deduct_fees=True, fee_config=fees)["summary"]
            self.assertEqual(summary["total_financing_interest"], 0)
        closed = trades.update_trade(uid, bought["id"], dict(
            status="closed", exit_price=10, exit_date="2026-01-12", exit_reason="清仓"))
        self.assertEqual(closed["financing_rate"], rate)
        row = trades.list_trades(uid, fee_config=fees)[0][0]
        self.assertEqual(row["fee_breakdown"], dict(buy_comm=5, sell_comm=5, stamp=18,
                                                     transfer=0.72, financing_interest=20.97, total=49.69,
                                                     financing_interest_display=20.97, total_display=49.69))
        self.assertEqual((row["fees"], row["pnl"]), (49.69, -49.69))
        for deduct, interest, total in [(True, 20.97, 49.69), (False, 0, 0)]:
            s = trades.compute_stats(uid, deduct_fees=deduct, fee_config=fees)["summary"]
            self.assertEqual((s["total_financing_interest"], s["total_fees"], s["total_pnl"]),
                             (interest, total, -total))
        trades.update_trade(uid, bought["id"], {"financing_rate": None})
        row = trades.list_trades(uid, fee_config=fees)[0][0]
        self.assertIsNone(row["financing_rate"])
        self.assertEqual((row["fees"], row["pnl"]), (28.72, -28.72))

    def test_half_cent_fees_match_rows_stats_and_net_pnl(self):
        for qty, partial, interest, fees, shown_interest, shown_fees in (
            (1400, False, 8.155, 25.435, 8.16, 25.44),
            (1100, True, 8.155, 28.875, 8.16, 28.88),
            (500, True, 3.495, 21.095, 3.50, 21.10),
        ):
            with self.subTest(qty=qty):
                uid = self._make_user(username=f"alice{qty}")
                if partial:
                    body = dict(type="batch", symbol="600000.SH", name="分批", legs=[
                        dict(side="sell", date="2025-12-09", price=10, quantity=qty - 200),
                        dict(side="sell", date="2025-12-08", price=10, quantity=200),
                        dict(side="buy", date="2025-12-05", price=10, quantity=qty, financing_rate=0.0699),
                    ])
                else:
                    body = self._closed(qty=qty, exit_=10, entry_date="2025-12-05",
                                        exit_date="2025-12-08", financing_rate=0.0699)
                trades.create_trade(uid, body)
                row = trades.list_trades(uid, fee_config=trades.DEFAULT_FEES)[0][0]
                detail = row["fee_breakdown"]
                summary = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
                self.assertEqual((detail["financing_interest"], detail["total"], row["fees"]),
                                 (interest, fees, fees))
                self.assertEqual((detail["financing_interest_display"], detail["total_display"]),
                                 (shown_interest, shown_fees))
                self.assertEqual((summary["total_financing_interest"], summary["total_fees"]),
                                 (shown_interest, shown_fees))
                self.assertEqual((row["pnl"], summary["total_pnl"]), (-shown_fees, -shown_fees))
                if partial:
                    self.assertEqual(row["gross_pnl"], 0)

    def test_reentry_keeps_closed_cycle_net_and_separates_new_fees(self):
        first = [
            dict(side="buy", date="2025-12-05", price=10, quantity=2400, financing_rate=0.0699),
            dict(side="sell", date="2025-12-08", price=10, quantity=100),
            dict(side="sell", date="2025-12-09", price=10, quantity=2300),
        ]
        second = [
            dict(side="buy", date="2025-12-16", price=10, quantity=500),
            dict(side="sell", date="2025-12-17", price=10, quantity=500),
        ]
        for count, pnl in enumerate((-45.93, -50.98, -58.53)):
            with self.subTest(reopened_legs=count):
                metrics = trades._batch_metrics("600000.SH", first + second[:count], trades.DEFAULT_FEES)
                self.assertEqual(metrics["closed_cycle_pnl"][2], -45.93)
                self.assertEqual(metrics["pnl"], pnl)
                self.assertEqual(metrics["fee_breakdown"]["financing_interest"], 18.4458)

    def test_reentry_interest_is_independent_of_prior_sub_cent_residual(self):
        legs = [
            dict(side="buy", date="2025-12-01", price=10, quantity=100, financing_rate=0.0699),
            dict(side="sell", date="2025-12-02", price=10, quantity=100),
            dict(side="buy", date="2025-12-03", price=10.15, quantity=100, financing_rate=0.0699),
            dict(side="sell", date="2025-12-04", price=10.15, quantity=100),
        ]
        schedule = trades.FinancingSchedule(legs)
        self.assertEqual(schedule.settled, [0, 0.1942, 0, 0.1971])
        self.assertEqual(schedule.accrued("2025-12-04"), 0.3913)
        metrics = trades._batch_metrics("600000.SH", legs, trades.DEFAULT_FEES)
        separate = trades._batch_metrics("600000.SH", legs[2:], trades.DEFAULT_FEES)
        self.assertEqual(metrics["closed_cycle_pnl"], {1: -10.71, 3: -10.73})
        self.assertEqual(metrics["closed_cycle_pnl"][3], separate["pnl"])
        self.assertEqual(metrics["pnl"], -21.44)

    def test_partial_sales_and_batch_edit_keep_snapshot(self):
        uid = self._make_user()
        buy = dict(side="buy", date="2026-01-09", price=10, quantity=3600, financing_rate=0.0699)
        first = dict(side="sell", date="2026-01-12", price=10, quantity=1200)
        last = dict(first, date="2026-01-14", quantity=2400)
        trade = trades.create_trade(uid, dict(type="batch", symbol="000001.SZ", name="分批",
                                              legs=[last, first, buy]))
        trade = trades.update_trade(uid, trade["id"], {"model_id": None})
        self.assertEqual([leg["financing_rate"] for leg in trade["legs"]], [0.0699, None, None])
        row = trades.list_trades(uid, fee_config=trades.DEFAULT_FEES)[0][0]
        self.assertEqual(row["fee_breakdown"]["financing_interest"], 30.29)
        self.assertEqual(row["fees"], 64.01)
        self.assertEqual(row["pnl"], -64.01)
        self.assertEqual(trades.list_trades(uid)[0][0]["pnl"], 0)
        trades.update_trade(uid, trade["id"], {"legs": [last, first, dict(buy, financing_rate=None)]})
        row = trades.list_trades(uid, fee_config=trades.DEFAULT_FEES)[0][0]
        self.assertEqual(row["fees"], 33.72)
        self.assertEqual(row["fee_breakdown"]["financing_interest"], 0)

    def test_mixed_funding_fifo_and_reentry(self):
        # 先买的自有股不占还款额度。首次卖出先偿还 10 元的 1000 股，再还 20 元的 200 股。
        legs = [
            dict(side="buy", date="2026-01-02", price=11, quantity=800),
            dict(side="buy", date="2026-01-05", price=10, quantity=1000, financing_rate=0.036),
            dict(side="buy", date="2026-01-06", price=20, quantity=500, financing_rate=0.072),
            dict(side="sell", date="2026-01-07", price=15, quantity=1200),
            dict(side="sell", date="2026-01-09", price=9, quantity=1100),
            dict(side="buy", date="2026-01-12", price=10, quantity=1000, financing_rate=0.036),
            dict(side="sell", date="2026-01-12", price=11, quantity=1000),
        ]
        plan = trades.FinancingSchedule(legs)
        self.assertEqual(plan.settled, [0, 0, 0, 2.8, 3.6, 0, 0])
        self.assertEqual([plan.accrued(day) for day in ("2026-01-01", "2026-01-07", "2026-01-08",
                                                        "2026-01-12", "2026-01-20")],
                         [0, 4, 5.2, 6.4, 6.4])
        # 重开时不抹去上一轮利息。核算按时间顺序，同日做 T 仍是毛价差。
        batch = dict(type="batch", symbol="000001.SZ", legs=list(reversed(legs[:5])) + legs[5:])
        net = trades._trade_metrics(batch, fee_config=trades.DEFAULT_FEES)
        gross = trades._trade_metrics(batch, fee_config=trades.DEFAULT_FEES, deduct_fees=False)
        self.assertEqual(net["fee_breakdown"]["financing_interest"], 6.4)
        self.assertEqual(net["t_stats"], gross["t_stats"])
        self.assertEqual(net["t_stats"]["pnl"], 1000)
        self.assertEqual(net["cost_price"], gross["cost_price"])

    def test_intraday_mixed_orders_repay_only_existing_financing(self):
        # 周四旧融资每天每百股 0.10 元，周五新融资每天每百股 0.40 元。
        cash = dict(side="buy", date="2025-12-04", price=11, quantity=500)
        old = dict(cash, price=10, quantity=200, financing_rate=0.036)
        new = dict(side="buy", date="2025-12-05", price=20, quantity=200, financing_rate=0.072)
        timed = ("09:35", "10:00", "10:00:01")
        # 底仓、卖出股数、周五结息、周一累计利息（先卖后融 / 先融后卖）。
        # 无底仓时自有买入仅 100 股，不能借用后续买入的 200 股完成卖出。
        for prior, qty, settled, sell_first, buy_first in (
            ([], 200, 0, None, 0),
            ([cash], 100, 0, 2.4, 1.2),
            ([cash], 200, 0, 2.4, 0),
            ([cash], 300, 0, 2.4, 0),
            ([old], 100, 0.1, 2.9, 2.9),
            ([old], 200, 0.2, 2.6, 2.6),
            ([cash, old], 300, 0.2, 2.6, 1.4),
            ([cash, old], 400, 0.2, 2.6, 0.2),
            ([cash, old], 500, 0.2, 2.6, 0.2),
        ):
            actions = {"融": new, "自": dict(cash, date=new["date"], quantity=100),
                       "卖": dict(side="sell", date=new["date"], price=15, quantity=qty)}
            for order in ("融自卖", "融卖自", "自融卖", "自卖融", "卖融自", "卖自融"):
                expected = sell_first if order.index("卖") < order.index("融") else buy_first
                # 有时间时核算不受录入顺序影响；同刻或全部留空按原笔序。
                for clocks, reverse in ((timed, False), (timed, True),
                                        (("09:35", "09:35:00", "09:35"), False), ((None,) * 3, False)):
                    with self.subTest(prior=prior, qty=qty, order=order, clocks=clocks, reverse=reverse):
                        today = [dict(actions[a], reason=a, time=c) for a, c in zip(order, clocks)]
                        recorded = prior + (today[::-1] if reverse else today)
                        clean, error = trades._clean_batch(dict(symbol="000001.SZ", name="混合",
                                                                legs=recorded[::-1]))
                        if expected is None:
                            self.assertEqual(error, "卖出数量超过当前持仓")
                            continue
                        self.assertIsNone(error)
                        self.assertEqual(clean["status"], "open")
                        ordered = trades._ordered_batch_legs(clean["legs"])
                        self.assertEqual("".join(leg["reason"] for leg in ordered[-3:]), order)
                        schedule = trades.FinancingSchedule(ordered)
                        self.assertEqual(sum(schedule.settled), settled)
                        self.assertEqual(schedule.accrued("2025-12-05"), 0.2 if old in prior else 0)
                        result = trades._trade_metrics(clean, trades.DEFAULT_FEES, as_of="2025-12-08")
                        self.assertEqual(result["fee_breakdown"]["financing_interest"], expected)

    def test_intraday_missing_times_report_original_numbers_including_cash_buy(self):
        # 第 2 笔是后补的前日底仓。报错笔号不跟随日期排序，也不按 API 数组倒序。
        buy = dict(side="buy", date="2025-12-05", price=10, quantity=100, time="09:35")
        recorded = [dict(buy, financing_rate=0.0699), dict(buy, date="2025-12-04", time=None),
                    dict(buy, time="09:40"), dict(buy, side="sell", time="10:00")]
        for missing in ((1,), (3,), (4,), (1, 3), (1, 4), (3, 4)):
            with self.subTest(missing=missing):
                legs = [dict(leg, time=None) if i in missing else leg for i, leg in enumerate(recorded, 1)]
                error = trades.validate_trade(dict(type="batch", symbol="000001.SZ", name="混合", legs=legs[::-1]))
                numbers = "、".join(map(str, missing))
                self.assertRegex(error, rf"2025-12-05.*第{numbers}笔")

    def test_same_day_sale_order_cannot_change_interest_or_net_pnl(self):
        # 两组精确利息分别为 11.68495、19.95645，第二组的尾差还会改变净盈亏。
        for dates, price, qty, first, second, interest, shown, pnl in (
            (("05", "08", "09"), 10.20, 1600, 400, 100, 11.6850, 11.69, -40.17),
            (("01", "02", "03"), 11.42, 6200, 1100, 2300, 19.9565, 19.96, -78.86),
        ):
            start, partial, close = ["2025-12-" + d for d in dates]
            for q1, q2 in ((first, second), (second, first)):
                with self.subTest(price=price, q1=q1):
                    uid = self._make_user(f"sales{qty}_{q1}")
                    buy = dict(side="buy", date=start, price=price, quantity=qty, financing_rate=0.0699)
                    sell = dict(side="sell", date=partial, price=price, quantity=q1)
                    legs = [buy, sell, dict(sell, quantity=q2), dict(sell, date=close, quantity=qty - q1 - q2)]
                    plan = trades.FinancingSchedule(legs)
                    self.assertEqual(plan.accrued(close), interest)
                    self.assertEqual(trades.FinancingSchedule(legs[:-1]).accrued(close), interest)
                    self.assertAlmostEqual(sum(plan.settled), interest)
                    trades.create_trade(uid, dict(type="batch", symbol="000001.SZ", name="分批卖出",
                                                  legs=legs[::-1]))
                    summary = trades.compute_stats(uid, deduct_fees=True, fee_config=trades.DEFAULT_FEES)["summary"]
                    self.assertEqual((summary["total_financing_interest"], summary["total_pnl"]), (shown, pnl))

    def test_cash_cycle_after_financed_close_is_independent_of_first_sale_price(self):
        cash = [
            dict(side="buy", date="2025-12-08", time="10:05", price=9.50, quantity=100),
            dict(side="sell", date="2025-12-09", price=9.52, quantity=100),
        ]
        standalone = trades._batch_metrics("000001.SZ", cash, trades.DEFAULT_FEES)
        self.assertEqual(standalone["pnl"], -8.50)
        for price in (10.15, 10.21):
            with self.subTest(price=price):
                first = [
                    dict(side="buy", date="2025-12-05", price=10, quantity=3000, financing_rate=0.0699),
                    dict(side="sell", date="2025-12-08", time="09:40", price=price, quantity=3000),
                ]
                result = trades._batch_metrics("000001.SZ", first + cash, trades.DEFAULT_FEES)
                self.assertEqual(result["closed_cycle_pnl"][3], standalone["pnl"])
                self.assertEqual(result["pnl"], round(result["closed_cycle_pnl"][1] - 8.50, 2))

    def test_financed_zero_days_rounds_fees_and_net_consistently(self):
        for rate in (0, 0.0699):
            with self.subTest(rate=rate):
                trade = self._closed(symbol="000001.SZ", qty=100, entry=7.98, exit_=7.98,
                                     entry_date="2025-12-05", exit_date="2025-12-05", financing_rate=rate)
                simple = trades._trade_metrics(trade, trades.DEFAULT_FEES)
                batch = trades._batch_metrics(trade["symbol"], trades.trade_legs_for_calculation(trade),
                                              trades.DEFAULT_FEES)
                for result in (simple, batch):
                    self.assertEqual(result["fee_breakdown"]["financing_interest"], 0)
                    self.assertEqual(result["fees"], 10.415)
                    self.assertEqual(result["pnl"], -10.42)

    def test_many_small_sales_preserve_total_interest(self):
        legs = [dict(side="buy", date="2026-01-05", price=1, quantity=1000, financing_rate=0.0699)]
        legs.extend(dict(side="sell", date="2026-01-06", price=1, quantity=100) for _ in range(10))
        schedule = trades.FinancingSchedule(legs)
        self.assertEqual(schedule.accrued("2026-01-06"), 0.1942)
        self.assertAlmostEqual(sum(schedule.settled), schedule.accrued("2026-01-06"))

    def test_validate_funding_on_buys_only(self):
        uid = self._make_user()
        for invalid in (-0.001, True, "bad", float("nan"), float("inf")):
            with self.subTest(rate=invalid):
                self._assert_value_error(trades.update_user_fees, uid, {"financing_rate": invalid})
                self._assert_value_error(trades.create_trade, uid, self._open(financing_rate=invalid),
                                         sub="融资年利率")
        self.assertIsNotNone(trades.create_trade(uid, self._open(financing_rate=0))["financing_rate"])
        buy = dict(side="buy", date="2026-01-05", price=10, quantity=100)
        for leg in (dict(buy, side="sell", financing_rate=0.0699), dict(buy, financing_rate=-1)):
            body = dict(type="batch", symbol="000001.SZ", name="错误样例", legs=[leg, buy])
            self._assert_value_error(trades.create_trade, uid, body, sub="第2笔")
        self._assert_value_error(trades.create_trade, uid, dict(type="reverse_repo", financing_rate=0.0699),
                                 sub="融资年利率")


class TestBatchTrade(TradesTestCase):
    def test_legacy_unpadded_time_reads_with_same_precision_everywhere(self):
        uid = self._make_user()
        buy = dict(side="buy", price=10, quantity=100, date="2026-01-05", time="10:03:02")
        sell = dict(buy, side="sell", time="10:05")
        tid = trades.create_trade(uid, self._batch(legs=self._ui_legs(buy, sell)))["id"]
        conn = trades.get_conn()
        try:
            with conn:
                conn.execute("UPDATE trade_legs SET time=CASE side WHEN 'buy' THEN '10:3:2' ELSE '10:5' END WHERE trade_id=?", (tid,))
        finally:
            conn.close()
        for trade in (trades.get_trade(uid, tid), trades.list_trades(uid)[0][0],
                      trades.list_trades(uid, chart=True)[0][0]):
            self.assertEqual([leg["time"] for leg in trade["legs"]], ["10:03:02", "10:05"])

    def test_equal_minute_and_second_follow_leg_sequence(self):
        uid = self._make_user()
        buy = dict(side="buy", price=10, quantity=100, date="2026-01-05", time="09:35:00")
        sell = dict(buy, side="sell", price=12, time="0935")
        t = trades.create_trade(uid, self._batch(legs=self._ui_legs(buy, sell)))
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["t_stats"]["positive"], 1)
        self.assertEqual([l["time"] for l in t["legs"]], ["09:35:00", "09:35"])
        t = trades.update_trade(uid, t["id"], {"model_id": None})
        self.assertEqual([l["side"] for l in t["legs"]], ["buy", "sell"])
        self._assert_value_error(trades.create_trade, uid, self._batch(legs=[dict(buy, time="09:60")]), sub="第1笔时间")

    @staticmethod
    def _batch(symbol="000001.SZ", name="平安银行", legs=None, model_id=None):
        return {"type": "batch", "symbol": symbol, "name": name,
                "legs": legs or [], "model_id": model_id}

    @staticmethod
    def _ui_legs(*legs_first_to_last):
        """笔数序第1…第N → API 数组(最新在上, 与编辑器 collectLegs 一致)。"""
        return list(reversed(legs_first_to_last))

    def test_convert_same_day_simple_with_only_entry_time(self):
        uid = self._make_user()
        day = "2026-01-05"
        simple = trades.create_trade(uid, self._closed(entry_date=day, exit_date=day, entry_time="10:03:27"))
        buy = dict(side="buy", date=day, time=simple["entry_time"], price=simple["entry_price"],
                   quantity=simple["quantity"])
        sell = dict(side="sell", date=day, time=simple["exit_time"], price=simple["exit_price"],
                    quantity=simple["quantity"])
        batch = trades.update_trade(uid, simple["id"], {"type": "batch", "legs": self._ui_legs(buy, sell)})
        self.assertEqual((batch["status"], batch["quantity"], batch["pnl"]), ("closed", 0, 300))
        self.assertEqual(batch["t_stats"]["positive"], 1)
        chart = trades.list_trades(uid, chart=True)[0][0]
        self.assertEqual([(leg["side"], leg["time"]) for leg in chart["legs"]],
                         [("buy", "10:03:27"), ("sell", None)])

    def test_untimed_sale_keeps_slot_between_out_of_order_timed_buys(self):
        uid = self._make_user()
        buy_late = dict(side="buy", date="2026-01-05", time="14:00", price=11, quantity=100)
        sell = dict(buy_late, side="sell", time=None, price=13)
        buy_early = dict(buy_late, time="10:00", price=9)
        batch = trades.create_trade(uid, self._batch(legs=self._ui_legs(buy_late, sell, buy_early)))
        # 按 9 元买入、13 元卖出、11 元买入滚动结算；对外展示仍按原笔序。
        self.assertEqual((batch["quantity"], batch["entry_price"], batch["pnl"]), (100, 11, 400))
        self.assertEqual([leg["time"] for leg in batch["legs"]], ["14:00", None, "10:00"])

    def test_mixed_time_fallback_preserves_other_days_existing_cost_and_t_direction(self):
        uid = self._make_user()
        initial = dict(side="buy", date="2026-01-05", time="10:00", price=5, quantity=100)
        sell = dict(initial, side="sell", date="2026-01-06", price=13)
        untimed_buy = dict(sell, side="buy", time=None, price=20)
        legs = [initial, sell, untimed_buy]
        batch = trades.create_trade(uid, self._batch(legs=self._ui_legs(*legs)))
        # 1 月 6 日按既有顺序先补仓，成本为 (5 + 20) / 2，卖出盈利 50 元。
        self.assertEqual((batch["entry_price"], batch["pnl"], batch["t_stats"]["positive"]), (12.5, 50, 1))
        legs.extend([
            dict(initial, date="2026-01-07", price=15),
            dict(sell, date="2026-01-07", time=None, quantity=200, price=16),
        ])
        result = trades.update_trade(uid, batch["id"], {"legs": self._ui_legs(*legs)})
        # 只有 1 月 7 日须用笔序解歧。前一日结转 100 股；当日加仓后卖 200 股获利 450 元。
        self.assertEqual((result["quantity"], result["pnl"], result["t_stats"]["positive"]), (0, 500, 2))

    def test_untimed_leg_does_not_allow_overselling(self):
        uid = self._make_user()
        buy = dict(side="buy", date="2026-01-05", time="10:00", price=10, quantity=100)
        sell = dict(buy, side="sell", time=None)
        for legs in (self._ui_legs(sell, buy),
                     self._ui_legs(buy, dict(sell, quantity=101)),
                     self._ui_legs(buy, dict(sell, time="09:35"), dict(buy, time=None, quantity=10))):
            with self.subTest(legs=legs):
                self._assert_value_error(trades.create_trade, uid, self._batch(legs=legs),
                                         sub="卖出数量超过当前持仓")

    def test_batch_weighted_avg_pnl_and_return(self):
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-01-05", "time": "09:30"},
            {"side": "buy", "price": 12.0, "quantity": 500, "date": "2026-01-10", "time": "09:30"},
            {"side": "sell", "price": 15.0, "quantity": 800, "date": "2026-02-01", "time": "14:00"},
            {"side": "sell", "price": 16.0, "quantity": 700, "date": "2026-02-10", "time": "14:00"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        # 累计卖出==累计买入 → 自动平仓
        self.assertEqual(t["type"], "batch")
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["quantity"], 0)
        self.assertEqual(t["entry_price"], 0.0)   # 平仓后加权均价归零
        self.assertEqual(t["entry_date"], "2026-01-05")
        self.assertEqual(t["exit_date"], "2026-02-10")
        # 移动加权平均毛盈亏: (15-10.667)*800 + (16-10.667)*700 = 7200
        self.assertAlmostEqual(t["pnl"], 7200.0, places=2)
        self.assertAlmostEqual(t["return_pct"], 45.0, places=2)  # 7200/16000
        self.assertAlmostEqual(t["cost"], 16000.0, places=2)
        self.assertEqual(len(t["legs"]), 4)

        # 扣佣: 每腿各计一次最低佣金 5 元 + 印花税(卖) + 过户费(双向)
        fee_config = trades.get_user_fees(uid)
        rows, total = trades.list_trades(uid, fee_config=fee_config)
        f = rows[0]
        # 费用 = 5.1 + 5.06 + 11.12 + 10.712 = 31.992
        self.assertAlmostEqual(f["fees"], 31.992, places=3)
        self.assertAlmostEqual(f["pnl"], 7168.01, places=2)
        self.assertAlmostEqual(f["return_pct"], 44.8, places=2)
        self.assertEqual(f["fee_breakdown"]["buy_comm"], 10.0)    # 两次买入各 5 元
        self.assertEqual(f["fee_breakdown"]["sell_comm"], 10.0)   # 两次卖出各 5 元
        self.assertAlmostEqual(f["fee_breakdown"]["stamp"], 11.6, places=2)
        self.assertAlmostEqual(f["fee_breakdown"]["transfer"], 0.392, places=3)

    def test_batch_partial_sell_stays_open(self):
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-03-02", "time": "09:30"},
            {"side": "sell", "price": 15.0, "quantity": 300, "date": "2026-03-03", "time": "14:00"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        self.assertEqual(t["status"], "open")
        self.assertEqual(t["quantity"], 700)
        self.assertEqual(t["entry_price"], 10.0)   # 仅买入更新加权均价
        self.assertIsNone(t["exit_date"])
        # 已实现盈亏 = (15-10)*300 (卖出不改变均价)
        self.assertAlmostEqual(t["pnl"], 1500.0, places=2)
        self.assertAlmostEqual(t["return_pct"], 15.0, places=2)

    def test_backfilled_entry_date_migrates_and_keeps_recorded_reason(self):
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 11, "quantity": 100, "date": "2026-01-07", "reason": "加仓"},
            {"side": "buy", "price": 10, "quantity": 100, "date": "2026-01-05", "reason": "突破买入"},
        )
        trade = trades.create_trade(uid, self._batch(legs=legs))
        self.assertEqual((trade["entry_date"], trade["entry_reason"]), ("2026-01-05", "加仓"))
        conn = trades.get_conn()
        try:
            conn.execute("UPDATE trades SET entry_date='2026-01-07' WHERE id=?", (trade["id"],))
            conn.execute("PRAGMA user_version=0")
            conn.commit()
        finally:
            conn.close()
        trades.init_db(self.db_path)
        rows, total = trades.list_trades(uid, {"from": "2026-01-05", "to": "2026-01-05"})
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["entry_reason"], "加仓")

    def test_batch_stats_bound_connections_and_date_filter(self):
        uid = self._make_user()
        for sell_day in ("2026-01-07",) * 12 + ("2026-01-08",):
            legs = self._ui_legs(
                {"side": "buy", "price": 10, "quantity": 100, "date": "2026-01-05"},
                {"side": "sell", "price": 12, "quantity": 100, "date": sell_day},
            )
            trades.create_trade(uid, self._batch(legs=legs))
        with mock.patch.object(trades, "get_conn", wraps=trades.get_conn) as connections:
            summary = trades.compute_stats(uid, "2026-01-07", "2026-01-07")["summary"]
        self.assertLessEqual(connections.call_count, 2)
        self.assertEqual((summary["closed_count"], summary["total_pnl"]), (12, 2400))

    def test_batch_oversell_rejected(self):
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 100, "date": "2026-03-02", "time": "09:30"},
            {"side": "sell", "price": 10.0, "quantity": 200, "date": "2026-03-03", "time": "14:00"},
        )
        self._assert_value_error(
            trades.create_trade, uid, self._batch(legs=legs), sub="卖出数量超过当前持仓")

    def test_batch_requires_buy_leg(self):
        uid = self._make_user()
        legs = [
            {"side": "sell", "price": 10.0, "quantity": 100, "date": "2026-03-02", "time": "09:30"},
        ]
        self._assert_value_error(
            trades.create_trade, uid, self._batch(legs=legs), sub="至少需要一笔买入")

    def test_batch_reasons_use_first_leg_each_side(self):
        """父行 entry/exit_reason 以该侧笔数最前一笔为准。"""
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-03-02",
             "time": "09:30", "reason": "突破买入", "note": "首仓"},
            {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-03-03",
             "time": "09:30", "reason": "加仓", "note": ""},
            {"side": "sell", "price": 12.0, "quantity": 400, "date": "2026-03-04",
             "time": "10:00", "reason": "止盈减仓"},
            {"side": "sell", "price": 13.0, "quantity": 600, "date": "2026-03-05",
             "time": "14:00", "reason": "清仓", "note": "全部了结"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        self.assertEqual(t["entry_reason"], "突破买入")
        self.assertEqual(t["entry_note"], "首仓")
        self.assertEqual(t["exit_reason"], "止盈减仓")
        self.assertIsNone(t["exit_note"])

    def test_batch_seq_order_not_date_order(self):
        """同日无时间: 入库/返回按笔数第1→第N, 不按日期重排。"""
        uid = self._make_user()
        # 笔数序第1…第N；同日多笔时间相同也保持录入顺序
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-03-02",
             "reason": "突破买入"},
            {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-03-02",
             "reason": "加仓"},
            {"side": "sell", "price": 11.5, "quantity": 600, "date": "2026-03-10",
             "reason": "止盈减仓"},
            {"side": "sell", "price": 12.0, "quantity": 400, "date": "2026-03-10",
             "reason": "清仓"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        buys = [l for l in t["legs"] if l["side"] == "buy"]
        sells = [l for l in t["legs"] if l["side"] == "sell"]
        self.assertEqual([b["reason"] for b in buys], ["突破买入", "加仓"])
        self.assertEqual([s["reason"] for s in sells], ["止盈减仓", "清仓"])
        self.assertEqual(t["entry_reason"], "突破买入")
        self.assertEqual(t["exit_reason"], "止盈减仓")
        self.assertEqual(
            [l["reason"] for l in t["legs"]],
            ["突破买入", "加仓", "止盈减仓", "清仓"],
        )

    def test_batch_t_stats(self):
        uid = self._make_user()
        legs = self._ui_legs(
            # 03-02 正T: 首腿买, 买1000 卖500 → 配对500, (10.5-10.0)*500=+250
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-03-02", "time": "09:30"},
            {"side": "sell", "price": 10.5, "quantity": 500, "date": "2026-03-02", "time": "14:00"},
            # 03-03 反T: 首腿卖, 卖500 买300 → 配对300, (11.0-10.8)*300=+60
            {"side": "sell", "price": 11.0, "quantity": 500, "date": "2026-03-03", "time": "09:30"},
            {"side": "buy", "price": 10.8, "quantity": 300, "date": "2026-03-03", "time": "14:00"},
            # 03-04 仅卖出 → 不计做T, 清仓
            {"side": "sell", "price": 11.5, "quantity": 300, "date": "2026-03-04", "time": "10:00"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        self.assertEqual(t["status"], "closed")
        ts = t["t_stats"]
        self.assertEqual(ts["count"], 2)
        self.assertEqual(ts["positive"], 1)
        self.assertEqual(ts["reverse"], 1)
        self.assertEqual(ts["success"], 2)
        self.assertEqual(ts["success_rate"], 100.0)
        self.assertAlmostEqual(ts["pnl"], 310.0, places=2)

        # 汇总做T统计 (同一 closed 集合)
        summary_ts = trades.compute_stats(uid)["summary"]["t_stats"]
        self.assertEqual(summary_ts["count"], 2)
        self.assertEqual(summary_ts["positive"], 1)
        self.assertEqual(summary_ts["reverse"], 1)
        self.assertEqual(summary_ts["success"], 2)
        self.assertEqual(summary_ts["success_rate"], 100.0)
        self.assertAlmostEqual(summary_ts["pnl"], 310.0, places=2)

    def test_batch_list_get_returns_legs(self):
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 100, "date": "2026-03-02", "time": "09:30"},
            {"side": "sell", "price": 12.0, "quantity": 100, "date": "2026-03-03", "time": "14:00"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        got = trades.get_trade(uid, t["id"])
        self.assertEqual(len(got["legs"]), 2)
        self.assertIsNotNone(got["t_stats"])
        rows, total = trades.list_trades(uid)
        self.assertEqual(total, 1)
        self.assertEqual(len(rows[0]["legs"]), 2)
        self.assertIsNotNone(rows[0]["t_stats"])

    def test_batch_update_replaces_legs(self):
        uid = self._make_user()
        legs = self._ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 100, "date": "2026-03-02", "time": "09:30"},
            {"side": "sell", "price": 12.0, "quantity": 100, "date": "2026-03-03", "time": "14:00"},
        )
        t = trades.create_trade(uid, self._batch(legs=legs))
        new_legs = [
            {"side": "buy", "price": 20.0, "quantity": 100, "date": "2026-03-04", "time": "09:30"},
        ]
        upd = trades.update_trade(uid, t["id"], {"type": "batch", "legs": new_legs})
        self.assertEqual(upd["status"], "open")
        self.assertEqual(len(upd["legs"]), 1)
        self.assertEqual(upd["entry_price"], 20.0)
        self.assertEqual(upd["quantity"], 100)

    def test_migration_old_trades_gain_type_simple(self):
        # 模拟「旧库」: 仅建无 type 列的 trades 表, 其余表交给 init_db 的 executescript
        import sqlite3
        old_db = os.path.join(self._tmp.name, "old.db")
        conn = sqlite3.connect(old_db)
        conn.executescript("""
            CREATE TABLE trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL,
                quantity INTEGER NOT NULL,
                entry_date TEXT NOT NULL,
                exit_date TEXT,
                entry_reason TEXT NOT NULL,
                entry_note TEXT,
                exit_reason TEXT,
                exit_note TEXT,
                model_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO trades(user_id, symbol, name, status, entry_price, quantity, entry_date,
                               entry_reason, created_at, updated_at)
                VALUES(1, '000001.SZ', '旧记录', 'open', 10, 100, '2026-01-05', '买入', 'old', 'old');
        """)
        conn.commit()
        conn.close()

        trades.init_db(old_db)  # 迁移应补 type 列
        with trades.get_conn() as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(trades)")}
        self.assertIn("type", cols)
        trades.init_db(old_db)
        legacy = trades.get_trade(1, 1)
        self.assertIsNone(legacy["entry_time"])
        self.assertIsNone(legacy["exit_time"])
        self.assertIsNone(legacy["ch_entry_date"])
        self.assertIsNone(legacy["batch_basis_key"])

        uid = trades.create_user("alice", "secret123")
        t = trades.create_trade(uid, self._closed())
        self.assertEqual(t["type"], "simple")
        self.assertEqual(t["pnl"], 300.0)   # 老口径逐位不变


class TestBatchChandelier(TradesTestCase):
    day = "2026-01-08"
    levels = dict(stop=11.25, armed=False, close=11.9, reason="吊灯回撤", held=3, expire=False)

    def setUp(self):
        super().setUp()
        self.uid = self._make_user(is_admin=True)
        self.model = trades.create_model("批次吊灯", "", 15, "chandelier")
        self.buy = dict(date="2026-01-05", side="buy", quantity=200, price=10, reason="首买")
        self.sell = dict(date="2026-01-06", side="sell", quantity=100, price=11)
        self.add = dict(date="2026-01-07", side="buy", quantity=100, price=14)
        self.data = dict(type="batch", symbol="000001.SZ", name="样本", model_id=self.model,
                         legs=[self.add, self.sell, self.buy], atr_n=0.5)

    def test_required_n_and_new_chandelier_model(self):
        for n in (None, "", True, "N", -1, 0, "nan", "inf", 10):
            with self.subTest(n=n):
                row, error = trades.try_create_trade(self.uid, dict(self.data, atr_n=n))
                self.assertIsNone(row)
                self.assertIn("初始止损" if n == 10 else "N", error)
        ordinary = trades.create_trade(self.uid, dict(self.data, model_id=None))
        self.assertIsNone(ordinary["atr_n"])
        self._assert_value_error(trades.update_trade, self.uid, ordinary["id"], {"model_id": self.model}, sub="N")
        updated = trades.update_trade(self.uid, ordinary["id"], {"model_id": self.model, "atr_n": "0.5"})
        self.assertEqual((updated["atr_n"], updated["stop_loss"]), (0.5, 11.25))

    def test_current_average_partial_reduction_and_close(self):
        row = trades.create_trade(self.uid, dict(self.data, entry_price=100, take_profit=90, stop_loss=50))
        tid = row["id"]
        # 先减掉 100 股，再买 100 股。当前均价为 12，历史全量买入均价为 11.3333。
        self.assertEqual((row["entry_price"], row["cost_price"], row["quantity"]), (12, 11.3333, 200))
        self.assertEqual((row["take_profit"], row["stop_loss"], row["breakeven"]), (None, 11.25, 12.3))
        self.assertEqual(trades.list_hold_expire_positions(), [])
        self.assertTrue(trades.save_chandelier_snapshot(tid, self.day, self.levels, expected=row))
        before = trades.due_chandelier_closes(self.day)[0]
        partial = dict(self.sell, date=self.day, price=15)
        legs = [partial, self.add, self.sell, dict(self.buy, note="修订理由")]
        reduced = trades.update_trade(self.uid, tid, {"legs": legs})
        self.assertEqual((reduced["entry_price"], reduced["quantity"], reduced["ch_asof"]), (12, 100, self.day))
        self.assertEqual(reduced["ch_close"], 11.9)
        due = trades.due_chandelier_closes(self.day)[0]
        self.assertEqual(due["_close_snapshot"], before["_close_snapshot"])
        self.assertEqual(len(due["legs"]), 4)
        closed = trades.update_trade(self.uid, tid, {"legs": [partial, *legs]})
        self.assertEqual((closed["status"], closed["entry_price"], closed["quantity"]), ("closed", 0, 0))
        self.assertEqual((closed["atr_n"], closed["stop_loss"], closed["breakeven"]), (0.5, 11.25, 12.3))
        self.assertIsNone(closed["ch_asof"])
        self.assertFalse(trades.list_monitored_positions())
        self.assertFalse(trades.list_chandelier_positions())
        self.assertFalse(trades.due_chandelier_closes(self.day))

    def test_disabling_chandelier_does_not_turn_derived_levels_into_classic_alerts(self):
        row = trades.create_trade(self.uid, self.data)
        tid = row["id"]
        self.assertTrue(trades.save_chandelier_snapshot(tid, self.day, self.levels))
        pos = trades.list_monitored_positions()[0]
        self.assertTrue(trades.record_chandelier_alert(
            pos, self.day, dict(alert_type="ch_pending", pending_reason="止损线", price=10, detail="待开板")))
        trades.update_model(self.model, "批次吊灯", "改名不影响价位", exit_mode="chandelier")
        self.assertEqual(trades.list_monitored_positions()[0]["ch_pending"], "止损线")
        trades.update_model(self.model, "批次吊灯", "", exit_mode="classic")
        self.assertEqual(trades.list_monitored_positions(), [])
        self.assertEqual(trades.list_chandelier_positions(), [])
        self.assertIsNone(trades.list_positions_missing_risk_prices()[0]["stop_loss"])
        inactive = trades.get_trade(self.uid, tid)
        for key in ("stop_loss", "breakeven", "ch_pending", "ch_stop", "ch_asof"):
            self.assertIsNone(inactive[key], key)
        trades.update_model(self.model, "批次吊灯", "", exit_mode="chandelier")
        restored = trades.list_chandelier_positions(pending_for=self.day)[0]
        self.assertEqual((restored["atr_n"], restored["stop_loss"], restored["ch_pending"]),
                         (0.5, 11.25, None))
        self.assertIsNone(trades.due_chandelier_closes(self.day)[0]["ch_stop"])

    def test_reopen_preserves_first_buy_but_restarts_t_plus_one(self):
        sell = dict(self.sell, quantity=200)
        data = dict(self.data, legs=[self.add, sell, self.buy])
        row = trades.create_trade(self.uid, data)
        ordinary = trades.create_trade(self.uid, dict(data, model_id=None))
        for key in ("pnl", "cost", "cost_price", "fees", "return_pct", "entry_date"):
            self.assertEqual(row[key], ordinary[key], key)
        self.assertEqual((row["entry_date"], row["ch_entry_date"]), (self.buy["date"], self.add["date"]))
        self.assertEqual((row["entry_price"], row["stop_loss"]), (14, 13.25))
        self.assertFalse(trades.due_chandelier_closes(self.add["date"]))
        live = trades.list_monitored_positions()[0]
        self.assertNotIn("legs", live)
        preview = trades.list_chandelier_positions()[0]
        self.assertTrue(trades.save_chandelier_snapshot(row["id"], self.day, self.levels, expected=preview))
        due = trades.due_chandelier_closes(self.day)[0]
        for pos in (live, preview, due):
            self.assertEqual((pos["type"], pos["entry_date"], pos["entry_price"]), ("batch", self.add["date"], 14))
        for pos in (preview, due):
            self.assertEqual(pos["legs"], [dict(self.add, time=None)])
        alert = dict(alert_type="ch_stop", price=10, detail="测试")
        self.assertFalse(trades.record_chandelier_alert(live, self.add["date"], alert))
        self.assertTrue(trades.record_chandelier_alert(due, self.day, alert))

    def test_same_average_changed_buy_day_and_n_invalidate_pending_work(self):
        row = trades.create_trade(self.uid, self.data)
        tid = row["id"]
        stale = trades.list_chandelier_positions()[0]
        self.assertTrue(trades.save_chandelier_snapshot(tid, self.day, self.levels))
        previous_close = trades.due_chandelier_closes(self.day)[0]
        changed = trades.update_trade(self.uid, tid, {
            "legs": [dict(self.add, date=self.day), self.sell, self.buy],
        })
        self.assertEqual(changed["entry_price"], row["entry_price"])
        self.assertIsNone(changed["ch_asof"])
        self.assertFalse(trades.save_chandelier_snapshot(tid, self.day, self.levels, expected=stale))
        self.assertFalse(trades.record_chandelier_alert(previous_close, self.day, {"alert_type": "ch_stop"}))
        self.assertTrue(trades.save_chandelier_snapshot(tid, self.day, self.levels, expected=changed))
        updated = trades.update_trade(self.uid, tid, {"atr_n": 1})
        self.assertEqual((updated["stop_loss"], updated["breakeven"]), (10.5, 12.6))
        self.assertIsNone(updated["ch_asof"])
        due = trades.due_chandelier_closes(self.day)[0]
        self.assertEqual((due["atr_n"], due["stop_loss"], due["ch_stop"]), (1, 10.5, None))

    def test_legacy_can_convert_either_way_then_opt_in(self):
        old_model = trades.create_model("原模型", "", 5)
        prices = dict(take_profit=15, breakeven=12, stop_loss=9)
        legacy = trades.create_trade(self.uid, dict(self.data, model_id=old_model, **prices))
        tid = legacy["id"]
        trades.update_model(old_model, "原模型", "", exit_mode="chandelier")
        self.assertFalse(trades.list_chandelier_positions())
        self.assertEqual(trades.list_hold_expire_positions()[0]["id"], tid)
        unchanged = trades.update_trade(self.uid, tid, {"name": "旧批次"})
        self.assertEqual(tuple(unchanged[k] for k in prices), tuple(prices.values()))
        simple = trades.update_trade(self.uid, tid, {"type": "simple"})
        self.assertIsNone(simple["atr_n"])
        batch = trades.update_trade(self.uid, tid, {"type": "batch", "legs": self.data["legs"]})
        self.assertEqual((batch["atr_n"], batch["stop_loss"]), (None, 9))
        migrated = trades.update_trade(self.uid, tid, {"atr_n": 0.5})
        self.assertEqual((migrated["take_profit"], migrated["stop_loss"]), (None, 11.25))
        for n in ("", None):
            self._assert_value_error(trades.update_trade, self.uid, tid, {"atr_n": n}, sub="N")
        self.assertTrue(trades.save_chandelier_snapshot(tid, self.day, self.levels))
        normal = trades.update_trade(self.uid, tid, {"model_id": None})
        for field in ("atr_n", "ch_entry_date", "ch_asof", "ch_close", "stop_loss", "breakeven"):
            self.assertIsNone(normal[field], field)
        self.assertFalse(trades.list_monitored_positions())

    def test_weekly_binding_excludes_batches_and_pending_closes(self):
        import weekly_store
        row = trades.create_trade(self.uid, self.data)
        self.assertTrue(trades.save_chandelier_snapshot(row["id"], self.day, self.levels))
        weekly_store.configure(self.uid, {"strategy": "stock", "model_id": self.model})
        self.assertFalse(trades.due_chandelier_closes(self.day))
        self.assertFalse(trades.list_monitored_positions())
        self.assertFalse(trades.list_chandelier_positions())
        self.assertFalse(trades.save_chandelier_snapshot(row["id"], self.day, self.levels))
        saved = trades.update_trade(self.uid, row["id"], {"atr_n": 0.9})
        self.assertEqual(saved["weekly_strategy"], "stock")
        for field in ("atr_n", "ch_entry_date", "ch_asof", "stop_loss", "breakeven"):
            self.assertIsNone(saved[field])

    def test_monitor_poll_does_not_load_legs_and_rebuilds_load_together(self):
        for _ in range(3):
            trades.create_trade(self.uid, self.data)
        connect = trades.get_conn
        queries = []

        def traced_conn():
            conn = connect()
            conn.set_trace_callback(lambda sql: queries.append(sql) if "FROM trade_legs" in sql else None)
            return conn

        with mock.patch.object(trades, "get_conn", side_effect=traced_conn):
            self.assertEqual(len(trades.list_monitored_positions()), 3)
            self.assertEqual(queries, [])
            pending = trades.list_chandelier_positions(pending_for=self.day)
            self.assertEqual([len(p["legs"]) for p in pending], [3, 3, 3])
            self.assertEqual(len(queries), 1)
            for pos in pending:
                self.assertTrue(trades.save_chandelier_snapshot(pos["id"], self.day, self.levels, expected=pos))
            self.assertFalse(trades.list_chandelier_positions(pending_for=self.day))
            self.assertEqual(len(queries), 1)
            self.assertEqual(len(trades.due_chandelier_closes(self.day)), 3)
            self.assertEqual(len(queries), 2)


class TestRiskPricesAndMonitorAuth(TradesTestCase):
    def test_migration_adds_risk_and_monitor_columns(self):
        with trades.get_conn() as conn:
            tcols = {r[1] for r in conn.execute("PRAGMA table_info(trades)")}
            ucols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
        for col in ("take_profit", "stop_loss", "breakeven", "repo_days"):
            self.assertIn(col, tcols)
        self.assertIn("monitor_enabled", ucols)
        self.assertIn("search_history", ucols)
        self.assertIn("monitor_alerts", tables)

    def test_risk_prices_optional_and_clear(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open(take_profit=220, stop_loss=180, breakeven=200))
        self.assertEqual(t["take_profit"], 220)
        self.assertEqual(t["stop_loss"], 180)
        self.assertEqual(t["breakeven"], 200)
        t2 = trades.update_trade(uid, t["id"], {"take_profit": "", "stop_loss": "", "breakeven": ""})
        self.assertIsNone(t2["take_profit"])
        self.assertIsNone(t2["stop_loss"])
        self.assertIsNone(t2["breakeven"])
        self._assert_value_error(
            trades.update_trade, uid, t["id"], {"take_profit": -1}, sub="止盈价必须大于 0"
        )
        self._assert_value_error(
            trades.update_trade, uid, t["id"], {"stop_loss": "x"}, sub="止损价无效"
        )

    def test_risk_prices_all_or_nothing_and_order(self):
        uid = self._make_user()
        self._assert_value_error(
            trades.create_trade, uid, self._open(stop_loss=180),
            sub="止盈/止损/保本须全部填写或全部留空",
        )
        self._assert_value_error(
            trades.create_trade, uid,
            self._open(take_profit=200, stop_loss=180, breakeven=210),
            sub="须满足止盈价 > 保本价 > 止损价",
        )
        self._assert_value_error(
            trades.create_trade, uid,
            self._open(take_profit=200, stop_loss=200, breakeven=200),
            sub="须满足止盈价 > 保本价 > 止损价",
        )
        t = trades.create_trade(uid, self._open())
        self.assertIsNone(t["take_profit"])
        t2 = trades.update_trade(uid, t["id"], {
            "take_profit": 220, "stop_loss": 180, "breakeven": 200,
        })
        self.assertEqual((t2["take_profit"], t2["breakeven"], t2["stop_loss"]), (220, 200, 180))

    def test_legacy_partial_risk_kept_on_other_update(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open())
        with trades.get_conn() as conn:
            conn.execute("UPDATE trades SET stop_loss=180 WHERE id=?", (t["id"],))
            conn.commit()
        t2 = trades.update_trade(uid, t["id"], {"entry_note": "备注"})
        self.assertEqual(t2["stop_loss"], 180)
        self.assertIsNone(t2["take_profit"])
        self.assertEqual(t2["entry_note"], "备注")
        self._assert_value_error(
            trades.update_trade, uid, t["id"], {"take_profit": 220},
            sub="止盈/止损/保本须全部填写或全部留空",
        )

    def test_batch_keeps_risk_prices(self):
        uid = self._make_user()
        t = trades.create_trade(uid, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "take_profit": 12.0, "stop_loss": 9.0, "breakeven": 10.5,
            "legs": [
                {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-03-02"},
            ],
        })
        self.assertEqual(t["take_profit"], 12.0)
        self.assertEqual(t["status"], "open")

    def test_batch_with_risk_in_monitored_positions(self):
        """open 批次填齐风控价进监控列表; 无风控价 / 已平仓不进。"""
        admin = self._make_user("admin", "secret123", is_admin=True)
        with_risk = trades.create_trade(admin, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "take_profit": 12.0, "stop_loss": 9.0, "breakeven": 10.5,
            "legs": [
                {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-03-02"},
            ],
        })
        trades.create_trade(admin, {
            "type": "batch", "symbol": "000002.SZ", "name": "万科A",
            "legs": [
                {"side": "buy", "price": 8.0, "quantity": 500, "date": "2026-03-02"},
            ],
        })
        closed = trades.create_trade(admin, {
            "type": "batch", "symbol": "600000.SH", "name": "浦发银行",
            "take_profit": 12.0, "stop_loss": 9.0, "breakeven": 10.5,
            "legs": [
                {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-03-01"},
                {"side": "sell", "price": 11.0, "quantity": 1000, "date": "2026-03-03"},
            ],
        })
        self.assertEqual(closed["status"], "closed")
        pos = trades.list_monitored_positions()
        self.assertEqual({p["id"] for p in pos}, {with_risk["id"]})
        self.assertEqual(pos[0]["take_profit"], 12.0)
        self.assertEqual(pos[0]["breakeven"], 10.5)
        self.assertEqual(pos[0]["stop_loss"], 9.0)

    def test_open_positions_include_risk_fields(self):
        uid = self._make_user()
        trades.create_trade(uid, self._open(take_profit=240, stop_loss=180, breakeven=200))
        pos = trades.compute_stats(uid)["open_positions"]
        self.assertEqual(len(pos), 1)
        self.assertEqual(pos[0]["take_profit"], 240)
        self.assertEqual(pos[0]["stop_loss"], 180)
        self.assertEqual(pos[0]["breakeven"], 200)

    def test_monitor_enabled_and_positions(self):
        admin = self._make_user("admin", "secret123", is_admin=True)
        bob = self._make_user("bob", "secret123")
        trades.create_trade(admin, self._open(
            symbol="600000.SH", name="浦发", take_profit=10.0, breakeven=9.0, stop_loss=8.0))
        trades.create_trade(bob, self._open(
            symbol="000001.SZ", name="平安", take_profit=13.0, breakeven=11.0, stop_loss=9.0))
        # bob 未授权 → 只有管理员持仓
        pos = trades.list_monitored_positions()
        self.assertEqual({p["symbol"] for p in pos}, {"600000.SH"})
        self.assertTrue(trades.set_user_monitor(bob, True))
        pos = trades.list_monitored_positions()
        self.assertEqual({p["symbol"] for p in pos}, {"600000.SH", "000001.SZ"})

    def test_hold_expire_positions_anchor_and_auth(self):
        admin = self._make_user("admin", "secret123", is_admin=True)
        bob = self._make_user("bob", "secret123")
        # 无风控价也进到期列表; 无模型 / E(空 hold_days) 不进
        trades.create_trade(admin, self._open(
            symbol="000001.SZ", name="平安", model_id=1, entry_date="2026-08-21"))
        trades.create_trade(admin, self._open(
            symbol="000002.SZ", name="万科", model_id=5, entry_date="2026-08-21"))
        trades.create_trade(admin, self._open(
            symbol="000003.SZ", name="无模型", model_id=None, entry_date="2026-08-21"))
        trades.create_trade(bob, self._open(
            symbol="600000.SH", name="浦发", model_id=2, entry_date="2026-08-10"))
        pos = trades.list_hold_expire_positions()
        self.assertEqual({p["symbol"] for p in pos}, {"000001.SZ"})
        self.assertEqual(pos[0]["hold_days"], 3)
        self.assertEqual(pos[0]["hold_anchor_date"], "2026-08-21")
        trades.set_user_monitor(bob, True)
        pos = {p["symbol"]: p for p in trades.list_hold_expire_positions()}
        self.assertEqual(set(pos), {"000001.SZ", "600000.SH"})
        self.assertEqual(pos["600000.SH"]["hold_days"], 20)

    def test_hold_expire_batch_uses_latest_buy(self):
        """批次起算日 = 买入腿日历最晚日 (与入库笔数序无关)。"""
        admin = self._make_user("admin", "secret123", is_admin=True)
        # API 最新在上 (与编辑器一致): 第3买→第2卖→第1买
        trades.create_trade(admin, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "model_id": 1,
            "legs": list(reversed([
                {"side": "buy", "price": 10.0, "quantity": 1000,
                 "date": "2026-08-03", "time": "09:30"},
                {"side": "sell", "price": 10.5, "quantity": 400,
                 "date": "2026-08-10", "time": "14:00"},
                {"side": "buy", "price": 11.0, "quantity": 200,
                 "date": "2026-08-19", "time": "10:00"},
            ])),
        })
        pos = trades.list_hold_expire_positions()
        self.assertEqual(len(pos), 1)
        self.assertEqual(pos[0]["hold_anchor_date"], "2026-08-19")

    def test_hold_expire_batch_anchor_ignores_seq_order(self):
        """笔数序与买入日历序不一致时, 起算仍取 MAX(买日), 不用笔数首/末腿。"""
        admin = self._make_user("admin", "secret123", is_admin=True)
        # 笔数第1=晚买, 第2=早买 → 笔数末腿日期 ≠ 日历最晚
        trades.create_trade(admin, {
            "type": "batch", "symbol": "000002.SZ", "name": "万科A",
            "model_id": 1,
            "legs": list(reversed([
                {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-08-19"},
                {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-08-03"},
            ])),
        })
        # 笔数第1=早买, 第2=晚买 → 笔数首腿日期 ≠ 日历最晚
        trades.create_trade(admin, {
            "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
            "model_id": 1,
            "legs": list(reversed([
                {"side": "buy", "price": 10.0, "quantity": 500, "date": "2026-08-03"},
                {"side": "buy", "price": 11.0, "quantity": 500, "date": "2026-08-19"},
            ])),
        })
        pos = {p["symbol"]: p for p in trades.list_hold_expire_positions()}
        self.assertEqual(pos["000001.SZ"]["hold_anchor_date"], "2026-08-19")
        self.assertEqual(pos["000002.SZ"]["hold_anchor_date"], "2026-08-19")
        # 首买日取最早成交日期，到期锚点取最后一次增仓日。
        self.assertEqual(pos["000002.SZ"]["entry_date"], "2026-08-03")
        self.assertEqual(pos["000001.SZ"]["entry_date"], "2026-08-03")

    def test_trade_row_attaches_hold_days(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open(model_id=4))
        self.assertEqual(t["hold_days"], 7)
        recs, _ = trades.list_trades(uid)
        self.assertEqual(recs[0]["hold_days"], 7)

    def test_monitor_alerts_roundtrip(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open(take_profit=240, stop_loss=180, breakeven=200))
        aid = trades.insert_monitor_alert(
            uid, t["id"], t["symbol"], "accel_down", "2026-08-19",
            price=18.8, detail="test",
        )
        self.assertTrue(aid > 0)
        last = trades.last_monitor_alert(uid, t["symbol"], "accel_down")
        self.assertEqual(last["trade_date"], "2026-08-19")
        rows = trades.list_monitor_alerts(uid)
        self.assertEqual(len(rows), 1)

    def test_prune_monitor_alerts_retention(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open(take_profit=240, stop_loss=180, breakeven=200))
        trades.insert_monitor_alert(uid, t["id"], t["symbol"], "accel_down", "2026-08-19")
        trades.insert_monitor_alert(uid, t["id"], t["symbol"], "hold_expire", "2026-09-01")
        # 第一条 fired_at 改到保留期之外
        old_iso = (trades._now() - timedelta(days=trades.MONITOR_ALERT_RETENTION_DAYS + 5)
                   ).isoformat(timespec="seconds")
        conn = trades.get_conn()
        try:
            conn.execute(
                "UPDATE monitor_alerts SET fired_at=? WHERE alert_type='accel_down'",
                (old_iso,))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(trades.prune_monitor_alerts(), 1)
        rows = trades.list_monitor_alerts(uid)
        self.assertEqual([r["alert_type"] for r in rows], ["hold_expire"])

    def test_prune_monitor_alerts_custom_days(self):
        uid = self._make_user()
        t = trades.create_trade(uid, self._open())
        trades.insert_monitor_alert(uid, t["id"], t["symbol"], "accel_down", "2026-08-19")
        old_iso = (trades._now() - timedelta(days=10)).isoformat(timespec="seconds")
        conn = trades.get_conn()
        try:
            conn.execute("UPDATE monitor_alerts SET fired_at=?", (old_iso,))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(trades.prune_monitor_alerts(retention_days=30), 0)
        self.assertEqual(trades.prune_monitor_alerts(retention_days=5), 1)


# ---------------------------------------------------------------------------
# 逆回购 (国债逆回购 reverse_repo)
# ---------------------------------------------------------------------------
class TestReverseRepo(TradesTestCase):
    def test_classify_symbol_repo_codes(self):
        self.assertEqual(trades.classify_symbol("204001.SH"), ("reverse_repo", "1"))
        self.assertEqual(trades.classify_symbol("204007.SH"), ("reverse_repo", "7"))
        self.assertEqual(trades.classify_symbol("204182.SH"), ("reverse_repo", "182"))
        self.assertEqual(trades.classify_symbol("131810.SZ"), ("reverse_repo", "1"))
        self.assertEqual(trades.classify_symbol("131802.SZ"), ("reverse_repo", "14"))
        self.assertEqual(trades.classify_symbol("131806.SZ"), ("reverse_repo", "182"))
        self.assertEqual(trades.classify_symbol("600000.SH"), ("stock", None))
        self.assertEqual(trades.classify_symbol("204001"), ("reverse_repo", "1"))

    def test_clean_reverse_repo_defaults(self):
        d, err = trades._clean_reverse_repo({
            "symbol": "204001.SH", "entry_price": 2.5, "quantity": 100000,
            "entry_date": "2026-08-25",
        })
        self.assertIsNone(err)
        self.assertEqual(d["type"], "reverse_repo")
        self.assertEqual(d["status"], "open")
        self.assertEqual(d["name"], "国债逆回购1天")
        self.assertEqual(d["entry_price"], 2.5)
        self.assertEqual(d["quantity"], 100000)
        self.assertEqual(d["repo_days"], 1)          # 默认=期限
        self.assertEqual(d["exit_date"], "2026-08-26")  # 买入日+1天
        self.assertIsNone(d["take_profit"])

    def test_clean_reverse_repo_validation(self):
        base = {"symbol": "204001.SH", "entry_price": 2.5,
                "quantity": 100000, "entry_date": "2026-08-25"}

        def _err(**over):
            d, err = trades._clean_reverse_repo({**base, **over})
            return err

        self.assertIn("不是逆回购代码", _err(symbol="600000.SH"))
        self.assertIn("必须大于 0", _err(entry_price=0))
        self.assertIn("成交利率无效", _err(entry_price="x"))
        self.assertIn("最低 1000", _err(quantity=500))
        self.assertIn("必须大于 0", _err(quantity=0))
        self.assertIn("买入日期无效", _err(entry_date="bad"))
        self.assertIn("计息天数", _err(repo_days=0))
        self.assertIn("计息天数无效", _err(repo_days="x"))

    def test_repo_maturity_skips_weekend(self):
        # 2026-08-28 是周五, 1天期到期 08-29(周六) → 顺延 08-31(周一)
        self.assertEqual(trades._repo_maturity("2026-08-28", 1), "2026-08-31")

    def test_repo_metrics_interest_and_commission(self):
        # 10万 × 2.5% × 3天 /365 = 20.55; 1天期佣金 10万×十万分之1 = 1.0
        d, _ = trades._clean_reverse_repo({
            "symbol": "204001.SH", "entry_price": 2.5, "quantity": 100000,
            "entry_date": "2026-08-25", "repo_days": 3,
        })
        m = trades._trade_metrics(d, fee_config=trades.DEFAULT_FEES, deduct_fees=True)
        self.assertAlmostEqual(m["interest"], 20.55, places=2)
        self.assertEqual(m["fees"], 1.0)
        self.assertAlmostEqual(m["pnl"], 19.55, places=2)
        self.assertEqual(m["tenor"], 1)
        self.assertEqual(m["repo_days"], 3)
        # 不扣佣金 → 毛利 = 利息
        m2 = trades._trade_metrics(d, fee_config=trades.DEFAULT_FEES, deduct_fees=False)
        self.assertAlmostEqual(m2["pnl"], 20.55, places=2)
        self.assertEqual(m2["fees"], 0.0)

    def test_create_repo_and_stats_separate(self):
        uid = self._make_user("admin", "secret123", is_admin=True)
        r1 = trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "204001.SH", "entry_price": 2.5,
            "quantity": 100000, "entry_date": "2026-08-25", "repo_days": 3,
        })
        self.assertEqual(r1["name"], "国债逆回购1天")
        self.assertEqual(r1["interest"], 20.55)
        self.assertEqual(r1["fees"], 1.0)
        self.assertEqual(r1["pnl"], 19.55)
        trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "131802.SZ", "entry_price": 2.8,
            "quantity": 50000, "entry_date": "2026-08-10",
        })
        st = trades.compute_stats(uid, start="2026-08-01", end="2026-08-31",
                                  deduct_fees=True, fee_config=trades.DEFAULT_FEES)
        s = st["summary"]
        self.assertEqual(s["repo_count"], 2)
        self.assertAlmostEqual(s["repo_income"], 19.55 + 48.70, places=2)
        # 单独汇总, 不并总盈亏
        self.assertEqual(s["total_pnl"], 0)
        self.assertEqual(s["win_count"], 0)
        # 不进持仓/不进监控
        self.assertEqual(st["open_positions"], [])
        self.assertEqual(trades.list_monitored_positions(), [])

    def test_repo_excluded_from_monitor_and_open_positions(self):
        uid = self._make_user("admin", "secret123", is_admin=True)
        trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "204001.SH", "entry_price": 2.5,
            "quantity": 100000, "entry_date": "2026-08-25",
        })
        trades.create_trade(uid, self._open(take_profit=220, stop_loss=180, breakeven=200))
        self.assertEqual(len(trades.list_monitored_positions()), 1)
        st = trades.compute_stats(uid)
        self.assertEqual(len(st["open_positions"]), 1)
        self.assertEqual(st["open_positions"][0]["symbol"], "300750.SZ")

    def test_update_repo_recomputes(self):
        uid = self._make_user("admin", "secret123", is_admin=True)
        r = trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "204007.SH", "entry_price": 2.0,
            "quantity": 50000, "entry_date": "2026-08-20",
        })
        self.assertEqual(r["tenor"], 7)
        u = trades.update_trade(uid, r["id"], {"repo_days": 9, "entry_price": 2.2})
        # 5万 × 2.2% × 9/365 = 27.12; 佣金 5万×十万分之5 = 2.5
        self.assertAlmostEqual(u["interest"], 27.12, places=2)
        self.assertEqual(u["fees"], 2.5)
        self.assertAlmostEqual(u["pnl"], 24.62, places=2)

    def test_repo_list_by_entry_date_not_maturity(self):
        """列表按买入日归属: 到期日(次日)超出查询区间时仍应显示。"""
        uid = self._make_user("admin", "secret123", is_admin=True)
        trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "204001.SH", "entry_price": 2.0,
            "quantity": 100000, "entry_date": "2026-08-25",
        })
        recs, total = trades.list_trades(
            uid, {"from": "2026-08-25", "to": "2026-08-25"}, fee_config=trades.DEFAULT_FEES,
        )
        self.assertEqual(total, 1)
        self.assertEqual(recs[0]["type"], "reverse_repo")
        # 到期日 08-26 在区间外, 若按 COALESCE(exit_date, entry_date) 会被过滤
        recs2, total2 = trades.list_trades(
            uid, {"from": "2026-08-20", "to": "2026-08-24"}, fee_config=trades.DEFAULT_FEES,
        )
        self.assertEqual(total2, 0)

    def test_repo_status_filter_uses_exit_date(self):
        """逆回购 status 恒 open: 筛持仓中只含未到期, 筛已平仓含已到期。"""
        from datetime import timedelta
        uid = self._make_user("admin", "secret123", is_admin=True)
        today = trades._now().date()
        # 已到期: 不能写死「今天-3」—— 节假日顺延会把到期日推到今天之后
        # (2026-09-27 复现: 09-24 买 1 天期 → 原料 09-25 中秋休市 → 顺延到 09-28)。
        # 从今天往前找第一个「到期日 ≤ 今天」的买入日。
        entry_matured = today - timedelta(days=1)
        while True:
            exit_guess = trades._repo_maturity(entry_matured.isoformat(), 1)
            if exit_guess and exit_guess <= today.isoformat():
                break
            entry_matured -= timedelta(days=1)
            self.assertGreater(entry_matured.isoformat(), "2020-01-01", "找不到已到期买入日")
        matured = trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "204001.SH", "entry_price": 2.0,
            "quantity": 100000,
            "entry_date": entry_matured.isoformat(),
        })
        self.assertLessEqual(matured["exit_date"], today.isoformat())
        # 未到期: 买入日 = 今天 → 到期至少明天
        active = trades.create_trade(uid, {
            "type": "reverse_repo", "symbol": "131810.SZ", "entry_price": 2.0,
            "quantity": 100000, "entry_date": today.isoformat(),
        })
        self.assertGreater(active["exit_date"], today.isoformat())
        open_recs, open_n = trades.list_trades(uid, {"status": "open"})
        closed_recs, closed_n = trades.list_trades(uid, {"status": "closed"})
        open_ids = {r["id"] for r in open_recs}
        closed_ids = {r["id"] for r in closed_recs}
        self.assertIn(active["id"], open_ids)
        self.assertNotIn(matured["id"], open_ids)
        self.assertIn(matured["id"], closed_ids)
        self.assertNotIn(active["id"], closed_ids)
        self.assertEqual(open_n, 1)
        self.assertEqual(closed_n, 1)


class TestSearchHistory(TradesTestCase):
    def test_migration_adds_search_history_column(self):
        with trades.get_conn() as conn:
            ucols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        self.assertIn("search_history", ucols)

    def test_empty_by_default(self):
        uid = self._make_user()
        self.assertEqual(trades.get_search_history(uid), [])

    def test_roundtrip_with_ts(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "平安银行", "ts": 2000},
            {"symbol": "600000.SH", "name": "浦发银行", "ts": 1000},
        ])
        self.assertEqual(saved, [
            {"symbol": "000001.SZ", "name": "平安银行", "ts": 2000},
            {"symbol": "600000.SH", "name": "浦发银行", "ts": 1000},
        ])
        self.assertEqual(trades.get_search_history(uid), saved)

    def test_sort_by_ts_descending(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "600000.SH", "name": "浦发", "ts": 100},
            {"symbol": "000001.SZ", "name": "平安", "ts": 300},
            {"symbol": "300750.SZ", "name": "宁德", "ts": 200},
        ])
        self.assertEqual([h["symbol"] for h in saved], [
            "000001.SZ", "300750.SZ", "600000.SH",
        ])

    def test_legacy_without_ts_goes_after_timestamped(self):
        """无 ts 的旧记录排在有 ts 的后面，且不伪造 ts。"""
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "LEGACY.SZ", "name": "旧股"},
            {"symbol": "000001.SZ", "name": "平安", "ts": 100},
            {"symbol": "OLD2.SZ", "name": "旧2"},
            {"symbol": "600000.SH", "name": "浦发", "ts": 200},
        ])
        self.assertEqual([h["symbol"] for h in saved], [
            "600000.SH", "000001.SZ", "LEGACY.SZ", "OLD2.SZ",
        ])
        self.assertIn("ts", saved[0])
        self.assertIn("ts", saved[1])
        self.assertNotIn("ts", saved[2])
        self.assertNotIn("ts", saved[3])

    def test_legacy_only_preserves_relative_order(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "平安银行"},
            {"symbol": "600000.SH", "name": "浦发银行"},
            {"symbol": "300750.SZ", "name": "宁德时代"},
        ])
        self.assertEqual([h["symbol"] for h in saved], [
            "000001.SZ", "600000.SH", "300750.SZ",
        ])
        for h in saved:
            self.assertNotIn("ts", h)

    def test_dedupe_prefers_timestamped_over_legacy(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "无时间戳版"},
            {"symbol": "000001.SZ", "name": "有时间戳版", "ts": 50},
        ])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["name"], "有时间戳版")
        self.assertEqual(saved[0]["ts"], 50)

    def test_dedupe_keeps_newer_ts(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "旧名", "ts": 100},
            {"symbol": "000001.SZ", "name": "新名", "ts": 200},
            {"symbol": "600000.SH", "name": "浦发", "ts": 150},
        ])
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0], {"symbol": "000001.SZ", "name": "新名", "ts": 200})
        self.assertEqual(saved[1]["symbol"], "600000.SH")

    def test_dedupe_legacy_keeps_first(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "先出现"},
            {"symbol": "000001.SZ", "name": "后出现应丢"},
        ])
        self.assertEqual(saved, [{"symbol": "000001.SZ", "name": "先出现"}])

    def test_invalid_ts_treated_as_legacy(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "BAD.SZ", "name": "坏", "ts": "x"},
            {"symbol": "NEG.SZ", "name": "负", "ts": -1},
            {"symbol": "OK.SZ", "name": "好", "ts": 10},
        ])
        self.assertEqual(saved[0]["symbol"], "OK.SZ")
        self.assertEqual([h["symbol"] for h in saved[1:]], ["BAD.SZ", "NEG.SZ"])
        self.assertNotIn("ts", saved[1])
        self.assertNotIn("ts", saved[2])

    def test_merge_local_new_with_server_legacy(self):
        """模拟：服务端旧无 ts + 本地新搜索带 ts → 新的在前。"""
        merged = trades._normalize_search_history([
            {"symbol": "LEGACY.SZ", "name": "旧"},
            {"symbol": "NEW.SZ", "name": "新", "ts": 999},
            {"symbol": "MID.SZ", "name": "中", "ts": 500},
        ])
        self.assertEqual([h["symbol"] for h in merged], ["NEW.SZ", "MID.SZ", "LEGACY.SZ"])

    def test_truncate_keeps_timestamped_first(self):
        uid = self._make_user()
        # 无 ts 条数跟随上限, 保证总数超过 SEARCH_HISTORY_MAX 而必须发生截断
        raw = (
            [{"symbol": f"L{i}.SZ", "name": f"旧{i}"} for i in range(trades.SEARCH_HISTORY_MAX + 5)]
            + [{"symbol": f"T{i}.SZ", "name": f"新{i}", "ts": 100 + i} for i in range(8)]
        )
        saved = trades.set_search_history(uid, raw)
        self.assertEqual(len(saved), trades.SEARCH_HISTORY_MAX)
        # 8 条有 ts（按 ts 降序）应全部在前，再补无 ts
        self.assertTrue(all("ts" in h for h in saved[:8]))
        self.assertEqual(saved[0]["symbol"], "T7.SZ")
        self.assertTrue(all("ts" not in h for h in saved[8:]))

    def test_normalize_skips_invalid(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            None,
            "not-a-dict",
            {"symbol": "", "name": "空代码"},
            {"symbol": "  000001.SZ  ", "name": "  平安  ", "ts": 50},
            {"name": "无代码"},
            {"symbol": "600000.SH", "ts": 40},
        ])
        self.assertEqual(saved[0]["symbol"], "000001.SZ")
        self.assertEqual(saved[0]["name"], "平安")
        self.assertEqual(saved[1]["symbol"], "600000.SH")
        self.assertEqual(saved[1]["name"], "600000.SH")

    def test_corrupt_json_returns_empty(self):
        uid = self._make_user()
        with trades.get_conn() as conn:
            conn.execute(
                "UPDATE users SET search_history=? WHERE id=?",
                ("{not-json", uid),
            )
            conn.commit()
        self.assertEqual(trades.get_search_history(uid), [])

    def test_isolation_between_users(self):
        a = self._make_user("alice", "secret123")
        b = self._make_user("bob", "secret123")
        trades.set_search_history(a, [{"symbol": "000001.SZ", "name": "平安银行", "ts": 1}])
        trades.set_search_history(b, [{"symbol": "600000.SH", "name": "浦发银行", "ts": 1}])
        self.assertEqual(trades.get_search_history(a)[0]["symbol"], "000001.SZ")
        self.assertEqual(trades.get_search_history(b)[0]["symbol"], "600000.SH")

    def test_overwrite_and_clear(self):
        uid = self._make_user()
        trades.set_search_history(uid, [{"symbol": "000001.SZ", "name": "平安银行", "ts": 1}])
        cleared = trades.set_search_history(uid, [])
        self.assertEqual(cleared, [])
        self.assertEqual(trades.get_search_history(uid), [])

    def test_empty_put_preserves_existing_when_clear_disallowed(self):
        """模拟浏览器清缓存后上传 []：不得抹掉服务端已有记录。"""
        uid = self._make_user()
        trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "平安银行", "ts": 100},
            {"symbol": "600000.SH", "name": "浦发银行", "ts": 50},
        ])
        kept = trades.set_search_history(uid, [], allow_clear=False)
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0]["symbol"], "000001.SZ")
        self.assertEqual(trades.get_search_history(uid), kept)

    def test_empty_put_allowed_when_explicit_clear(self):
        uid = self._make_user()
        trades.set_search_history(uid, [{"symbol": "000001.SZ", "name": "平安", "ts": 1}])
        trades.set_search_history(uid, [], allow_clear=True)
        self.assertEqual(trades.get_search_history(uid), [])

    def test_sync_scenario_local_empty_server_intact(self):
        """本地空 + 服务端有数据：合并后应保留服务端，且不应因 [] 上传而清空。"""
        merged = trades._normalize_search_history([
            {"symbol": "000636.SZ", "name": "风华", "ts": 500},
        ])
        self.assertEqual(len(merged), 1)
        # 客户端若误传 []，服务端 guard 仍保留
        uid = self._make_user()
        trades.set_search_history(uid, merged)
        after = trades.set_search_history(uid, [], allow_clear=False)
        self.assertEqual(after, merged)

    def test_explicit_null_ts_treated_as_legacy(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [
            {"symbol": "NULL.SZ", "name": "空ts", "ts": None},
            {"symbol": "OK.SZ", "name": "好", "ts": 1},
        ])
        self.assertEqual(saved[0]["symbol"], "OK.SZ")
        self.assertEqual(saved[1]["symbol"], "NULL.SZ")
        self.assertNotIn("ts", saved[1])

    def test_delete_one_keeps_order(self):
        uid = self._make_user()
        trades.set_search_history(uid, [
            {"symbol": "000001.SZ", "name": "平安银行", "ts": 300},
            {"symbol": "600000.SH", "name": "浦发银行", "ts": 200},
            {"symbol": "000636.SZ", "name": "风华高科", "ts": 100},
        ])
        left = trades.delete_search_history(uid, "600000.SH")
        self.assertEqual([h["symbol"] for h in left], ["000001.SZ", "000636.SZ"],
                         "删除中间一条后其余顺序不变")
        self.assertEqual(trades.get_search_history(uid), left, "删除需落库")

    def test_delete_last_one_may_empty(self):
        """显式删除最后一条必须能清空 (PUT [] 被 guard 拒绝, 见上一条用例)。"""
        uid = self._make_user()
        trades.set_search_history(uid, [{"symbol": "000001.SZ", "name": "平安银行", "ts": 1}])
        self.assertEqual(trades.delete_search_history(uid, "000001.SZ"), [])
        self.assertEqual(trades.get_search_history(uid), [])

    def test_delete_unknown_symbol_is_noop(self):
        uid = self._make_user()
        saved = trades.set_search_history(uid, [{"symbol": "000001.SZ", "name": "平安银行", "ts": 1}])
        self.assertEqual(trades.delete_search_history(uid, "999999.SZ"), saved)

    def test_delete_blank_symbol_keeps_all(self):
        """空 symbol 不得被当成"删全部"。"""
        uid = self._make_user()
        saved = trades.set_search_history(uid, [{"symbol": "000001.SZ", "name": "平安银行", "ts": 1}])
        for blank in ("", None, "   "):
            self.assertEqual(trades.delete_search_history(uid, blank), saved)
        self.assertEqual(len(trades.get_search_history(uid)), 1)

    def test_delete_isolated_between_users(self):
        a = self._make_user("alice", "secret123")
        b = self._make_user("bob", "secret123")
        for u in (a, b):
            trades.set_search_history(u, [{"symbol": "000001.SZ", "name": "平安银行", "ts": 1}])
        self.assertEqual(trades.delete_search_history(a, "000001.SZ"), [])
        self.assertEqual(len(trades.get_search_history(b)), 1, "不得删到别的账号")

    def test_delete_unknown_user_noop(self):
        self.assertEqual(trades.delete_search_history(999999, "000001.SZ"), [])

    def test_unknown_user_get_empty(self):
        self.assertEqual(trades.get_search_history(999999), [])


class TestMarketBarValidation(TradesTestCase):
    """未来日 / 振幅 / 零成交量校验 (mock get_daily_bar)。"""

    def test_reject_future_entry_date(self):
        uid = self._make_user()
        future = (trades._now().date() + timedelta(days=3)).isoformat()
        with self.assertRaises(ValueError) as cm:
            trades.create_trade(uid, self._open(entry_date=future))
        self.assertIn("不能晚于今天", str(cm.exception))

    def test_reject_price_out_of_range(self):
        uid = self._make_user()
        self._bar_patch.stop()

        def bar(symbol, date_str):
            return {"date": date_str, "high": 11.0, "low": 10.0, "volume": 1000}

        with mock.patch("market.get_daily_bar", side_effect=bar):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, self._open(entry=12.0, entry_date="2026-08-01"))
            self.assertIn("不在当日振幅", str(cm.exception))

    def test_reject_zero_volume(self):
        uid = self._make_user()
        self._bar_patch.stop()

        def bar(symbol, date_str):
            return {"date": date_str, "high": 11.0, "low": 10.0, "volume": 0}

        with mock.patch("market.get_daily_bar", side_effect=bar):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, self._open(entry=10.5, entry_date="2026-08-01"))
            self.assertIn("成交量为0", str(cm.exception))

    def test_reject_missing_bar(self):
        uid = self._make_user()
        self._bar_patch.stop()
        with mock.patch("market.get_daily_bar", return_value=None):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, self._open(entry_date="2026-08-01"))
            self.assertIn("无日K数据", str(cm.exception))

    def test_missing_bar_mentions_temporary_market_data_failure(self):
        with mock.patch("market.get_daily_bar", return_value=None):
            error = trades._validate_price_on_bar(
                "588200.SH", "2026-10-08", 1.038, "卖出", "第2笔 ")
        self.assertTrue(error.startswith("第2笔 2026-10-08 无日K数据"))
        self.assertIn("行情暂不可用", error)
        self.assertIn("稍后重试", error)

    def test_ok_within_range(self):
        uid = self._make_user()
        self._bar_patch.stop()

        def bar(symbol, date_str):
            return {"date": date_str, "high": 11.0, "low": 10.0, "volume": 1000}

        with mock.patch("market.get_daily_bar", side_effect=bar):
            t = trades.create_trade(uid, self._open(entry=10.5, entry_date="2026-08-01"))
            self.assertEqual(t["entry_price"], 10.5)

    def test_batch_leg_error_prefix(self):
        uid = self._make_user()
        self._bar_patch.stop()

        def bars(symbol, dates):
            out = {}
            for raw in dates:
                date_str = str(raw)[:10]
                if date_str == "2026-08-05":
                    out[date_str] = {"date": date_str, "high": 11.0, "low": 10.0, "volume": 0}
                else:
                    out[date_str] = {"date": date_str, "high": 11.0, "low": 10.0, "volume": 1000}
            return out

        with mock.patch("market.get_daily_bars", side_effect=bars):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, {
                    "type": "batch", "symbol": "000001.SZ", "name": "平安银行",
                    "take_profit": 12, "stop_loss": 8, "breakeven": 10,
                    "legs": [
                        {"side": "sell", "price": 10.8, "quantity": 100, "date": "2026-08-05"},
                        {"side": "buy", "price": 10.5, "quantity": 100, "date": "2026-08-01"},
                    ],
                })
            self.assertIn("第2笔", str(cm.exception))
            self.assertIn("成交量为0", str(cm.exception))

    def test_batch_error_leg_number_newest_first(self):
        """API 数组最新在上时, 报错笔号与 UI 一致 (非 enumerate 序)。"""
        uid = self._make_user()
        self._bar_patch.stop()

        def bars(symbol, dates):
            return {
                str(raw)[:10]: {"date": str(raw)[:10], "high": 26.0, "low": 25.0, "volume": 1000}
                for raw in dates
            }

        with mock.patch("market.get_daily_bars", side_effect=bars):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, {
                    "type": "batch", "symbol": "000975.SZ", "name": "山金国际",
                    "legs": [
                        {"side": "buy", "price": 70.0, "quantity": 100, "date": "2026-09-01"},
                        {"side": "buy", "price": 25.5, "quantity": 100, "date": "2026-09-01"},
                        {"side": "buy", "price": 25.0, "quantity": 100, "date": "2026-08-28"},
                    ],
                })
            msg = str(cm.exception)
            self.assertIn("第3笔", msg)
            self.assertNotIn("第1笔", msg)
            self.assertIn("70.00", msg)

    def test_repo_future_only(self):
        """逆回购只拦未来日，不查 OHLC。"""
        uid = self._make_user()
        future = (trades._now().date() + timedelta(days=2)).isoformat()
        with self.assertRaises(ValueError) as cm:
            trades.create_trade(uid, {
                "type": "reverse_repo", "symbol": "204001.SH",
                "entry_price": 1.5, "quantity": 10000,
                "entry_date": future, "repo_days": 1,
            })
        self.assertIn("不能晚于今天", str(cm.exception))


class TestGetDailyBarTodayFallback(unittest.TestCase):
    """get_daily_bar 当日无历史 K 时回退快照。"""

    def setUp(self):
        import market as market_mod
        from datetime import datetime
        self.market = market_mod
        # 本组验证收盘后快照回退；凌晨运行不应被真实盘前时钟改变测试语义。
        fixed = datetime(2026, 9, 15, 15, 30)
        for clock in (mock.patch('market_hours.now', return_value=fixed),
                      mock.patch.object(trades, '_now', return_value=fixed)):
            clock.start()
            self.addCleanup(clock.stop)

    def _mock_quotes(self, symbol, quote):
        sym = self.market.normalize_symbol(symbol)
        return mock.patch.object(
            self.market, "fetch_quotes", return_value={sym: quote},
        )

    def test_today_fallback_from_quote_when_no_history(self):
        today = trades._now().date().isoformat()
        quote = {"open": 10.0, "high": 11.0, "low": 9.5, "last_price": 10.5, "volume": 10000}
        with mock.patch.object(self.market, "fetch_kline", return_value=(None, None)):
            with self._mock_quotes("601058.SH", quote):
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    bar = self.market.get_daily_bar("601058.SH", today)
        self.assertIsNotNone(bar)
        self.assertEqual(bar["date"], today)
        self.assertEqual(bar["high"], 11.0)
        self.assertEqual(bar["low"], 9.5)
        self.assertEqual(bar["close"], 10.5)
        self.assertEqual(bar["volume"], 10000)

    def test_today_prefers_quote_over_history(self):
        """当日校验以实时快照为准 (历史源当日 bar 可能滞后)。"""
        today = trades._now().date().isoformat()
        import pandas as pd
        idx = pd.Timestamp(today)
        df = pd.DataFrame([{"open": 8.0, "high": 9.0, "low": 7.5, "close": 8.5, "volume": 5000}], index=[idx])
        quote = {"open": 10.0, "high": 11.0, "low": 9.5, "last_price": 10.5, "volume": 10000}
        with mock.patch.object(self.market, "fetch_kline", return_value=(df, "赛轮轮胎")):
            with self._mock_quotes("601058.SH", quote) as fq:
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    bar = self.market.get_daily_bar("601058.SH", today)
        fq.assert_called()
        self.assertEqual(bar["high"], 11.0)
        self.assertEqual(bar["low"], 9.5)

    def test_today_stale_history_bar_overridden_by_quote(self):
        """回归 601058.SH 2026-09-10: 麦蕊当日 bar 滞后 (low=14.30) 时,
        当日校验取实时快照 low=14.18, 买入价 14.20 不再被误拒。"""
        today = trades._now().date().isoformat()
        import pandas as pd
        idx = pd.Timestamp(today)
        stale = pd.DataFrame(
            [{"open": 14.62, "high": 14.64, "low": 14.30, "close": 14.32, "volume": 144462}],
            index=[idx],
        )
        quote = {"open": 14.62, "high": 14.64, "low": 14.18,
                 "last_price": 14.22, "volume": 264196}
        with mock.patch.object(self.market, "fetch_kline", return_value=(stale, "赛轮轮胎")):
            with self._mock_quotes("601058.SH", quote):
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    bar = self.market.get_daily_bar("601058.SH", today)
        self.assertEqual(bar["low"], 14.18)
        self.assertEqual(bar["high"], 14.64)
        self.assertEqual(bar["close"], 14.22)
        self.assertEqual(bar["volume"], 264196)

    def test_today_trade_entry_stale_history_passes(self):
        """端到端: 麦蕊当日 bar 滞后时, 收盘后录入快照振幅内的买入价可通过。"""
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "test_trades.db")
        trades.init_db(db_path)
        uid = trades.create_user("bob", "secret123")
        today = trades._now().date().isoformat()
        import pandas as pd
        stale = pd.DataFrame(
            [{"open": 14.62, "high": 14.64, "low": 14.30, "close": 14.32, "volume": 144462}],
            index=[pd.Timestamp(today)],
        )
        quote = {"open": 14.62, "high": 14.64, "low": 14.18,
                 "last_price": 14.22, "volume": 264196}
        with mock.patch.object(self.market, "fetch_kline", return_value=(stale, "赛轮轮胎")):
            with self._mock_quotes("601058.SH", quote):
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    t = trades.create_trade(uid, {
                        "symbol": "601058.SH", "name": "赛轮轮胎",
                        "entry_price": 14.20, "quantity": 100,
                        "entry_date": today, "entry_reason": "突破买入",
                    })
        self.assertEqual(t["entry_price"], 14.20)

    def test_past_date_no_quote_fallback(self):
        with mock.patch.object(self.market, "fetch_kline", return_value=(None, None)):
            with mock.patch.object(self.market, "fetch_quotes") as fq:
                bar = self.market.get_daily_bar("601058.SH", "2026-01-05")
        fq.assert_not_called()
        self.assertIsNone(bar)

    def test_today_zero_volume_no_fallback(self):
        today = trades._now().date().isoformat()
        with mock.patch.object(self.market, "fetch_kline", return_value=(None, None)):
            with self._mock_quotes("601058.SH", {
                "open": 10.0, "high": 11.0, "low": 9.5, "last_price": 10.5, "volume": 0,
            }):
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    bar = self.market.get_daily_bar("601058.SH", today)
        self.assertIsNone(bar)

    def test_today_trade_entry_via_quote_bar(self):
        """端到端: 当日卖出价在快照振幅内可通过校验。"""
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "test_trades.db")
        trades.init_db(db_path)
        uid = trades.create_user("bob", "secret123")
        today = trades._now().date().isoformat()
        entry_date = "2026-08-01"
        import pandas as pd
        df = pd.DataFrame(
            [{"open": 8.0, "high": 99999.0, "low": 0.01, "close": 8.5, "volume": 5000}],
            index=[pd.Timestamp(entry_date)],
        )
        quote = {"open": 10.0, "high": 11.0, "low": 9.5, "last_price": 10.5, "volume": 10000}
        with mock.patch.object(self.market, "fetch_kline", return_value=(df, "赛轮轮胎")):
            with self._mock_quotes("601058.SH", quote):
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    t = trades.create_trade(uid, {
                        "symbol": "601058.SH", "name": "赛轮轮胎", "status": "closed",
                        "entry_price": 10.0, "exit_price": 10.5, "quantity": 100,
                        "entry_date": entry_date, "exit_date": today,
                        "entry_reason": "突破买入", "exit_reason": "止盈(达到目标价)",
                    })
        self.assertEqual(t["exit_date"], today)
        self.assertEqual(t["exit_price"], 10.5)

    def test_etf_quote_volume_stays_shou(self):
        """ETF 合成今日 bar 的快照 volume 保持「手」, 与 AF/东财日K同口径。"""
        today = trades._now().date().isoformat()
        quote = {"open": 4.637, "high": 4.672, "low": 4.599,
                 "last_price": 4.616, "volume": 8414655}
        with mock.patch.object(self.market, "fetch_kline", return_value=(None, None)):
            with self._mock_quotes("510300.SH", quote):
                with mock.patch("market_hours.is_trading_day", return_value=True):
                    bar = self.market.get_daily_bar("510300.SH", today)
        self.assertIsNotNone(bar)
        self.assertEqual(bar["volume"], 8414655)


class TestDateCanonicalization(TradesTestCase):
    """紧凑 ISO 日期 ('YYYYMMDD') 须归一为 'YYYY-MM-DD' 再入库。

    3.11+ 的 date.fromisoformat 接受紧凑写法: 直接入库会被字典序未来日校验
    误判 ('20260805' > '2026-09-05'), 并让统计分桶 split('-') 抛 ValueError
    打挂 /api/trades/stats。
    """

    def test_compact_dates_normalized(self):
        uid = self._make_user()
        trades.create_trade(uid, self._closed(
            entry_date="20260801", exit_date="20260805"))
        records, total = trades.list_trades(uid, {})
        self.assertEqual(total, 1)
        self.assertEqual(records[0]["entry_date"], "2026-08-01")
        self.assertEqual(records[0]["exit_date"], "2026-08-05")

    def test_compact_past_date_not_rejected_as_future(self):
        uid = self._make_user()
        # 修复前: '20260801' > '2026-09-05' 按字典序为 True → 被当未来日拒绝
        t = trades.create_trade(uid, self._open(entry_date="20260801"))
        self.assertEqual(t["entry_date"], "2026-08-01")

    def test_stats_survives_legacy_compact_exit_date(self):
        import sqlite3
        uid = self._make_user()
        trades.create_trade(uid, self._closed(
            entry_date="2026-08-01", exit_date="2026-08-05"))
        tid = trades.list_trades(uid, {})[0][0]["id"]
        # 模拟修复前的遗留脏数据 (紧凑格式已入库)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE trades SET exit_date='20260805' WHERE id=?", (tid,))
            conn.commit()
        finally:
            conn.close()
        # 统计不得抛异常; 遗留紧凑日期被 _bucket_label 归一, 落回正确的周分桶
        stats = trades.compute_stats(uid)
        self.assertIn("summary", stats)
        self.assertEqual(stats["series"]["week"],
                         [{"label": "2026-W32", "pnl": 300.0,
                           "count": 1, "win_rate": 100.0}])


# ---------------------------------------------------------------------------
# 时段 × 交易操作矩阵
#
# 交易日/非交易日 × 盘中/午休/盘后/盘前 × 单次/平仓/加仓/做T/批次。
# A 组走真实 market.get_daily_bar / get_daily_bars (只 mock 底层
# fetch_trade_quote / fetch_kline / fetch_kline_ex 与时钟), 验证时段对成交校验的影响;
# B 组直接 mock 日K查询, 隔离交易层本身 (查询次数/短路/文案/边界/批次分支)。
# ---------------------------------------------------------------------------

_SESSION_SYM = "600000.SH"
_CST = timezone(timedelta(hours=8))
_TODAY = "2026-09-15"          # 周二 (交易日)
_HIST = "2026-08-03"           # 历史交易日 (由 mock K 线提供)
_FUTURE = "2026-09-16"
_NOW_TRADING = datetime(2026, 9, 15, 10, 30)
_NOW_BREAK = datetime(2026, 9, 15, 12, 0)
_NOW_CLOSED = datetime(2026, 9, 15, 15, 30)
_NOW_PRE = datetime(2026, 9, 15, 9, 0)
_NOW_NON_TRADING = datetime(2026, 9, 19, 10, 30)   # 周六


def _cst_ts(now):
    return now.replace(tzinfo=_CST).timestamp()


def _mk_quote(now=_NOW_TRADING, high=11.0, low=9.0, volume=1000,
              last=10.0, ts="auto"):
    """AlphaFeed 口径快照 (get_daily_bar 当日路径经 fetch_trade_quote 读取)。"""
    return {
        "symbol": _SESSION_SYM, "open": 10.0, "high": high, "low": low,
        "last_price": last, "volume": volume,
        "timestamp": _cst_ts(now) if ts == "auto" else ts,
    }


def _mk_kline(dates, high=11.0, low=9.0, volume=1000.0):
    import pandas as pd
    dates = list(dates)
    idx = pd.to_datetime(dates)
    n = len(idx)
    vols = list(volume) if isinstance(volume, (list, tuple)) else [volume] * n
    return pd.DataFrame(
        {"open": [10.0] * n, "high": [high] * n, "low": [low] * n,
         "close": [10.0] * n, "volume": vols},
        index=idx,
    )


def _ui_legs(*legs_first_to_last):
    """笔数序第1…第N → API 数组 (最新在上, 与编辑器 collectLegs 一致)。"""
    return list(reversed(legs_first_to_last))


def _batch_payload(legs, symbol=_SESSION_SYM, name="测试标的", **extra):
    d = {"type": "batch", "symbol": symbol, "name": name, "legs": legs}
    d.update(extra)
    return d


class _SessionCase(TradesTestCase):
    """真实 get_daily_bar + mock 底层源/时钟。"""

    def setUp(self):
        super().setUp()
        self._bar_patch.stop()  # 用真实 market.get_daily_bar / get_daily_bars
        self._bars_patch.stop()

    @contextmanager
    def _session(self, now, phase, trading=True, quote=None, kline=None):
        def _kline_ex(*_args, **_kwargs):
            return (kline, "测试标的", "test")

        with mock.patch("market_hours.now", return_value=now), \
             mock.patch.object(trades, "_now", return_value=now), \
             mock.patch("market_hours.is_trading_day", return_value=trading), \
             mock.patch("market_hours.session_phase", return_value=phase), \
             mock.patch("market_hours.in_session", return_value=(phase == "trading")), \
             mock.patch("market.fetch_trade_quote", return_value=quote), \
             mock.patch("market.fetch_kline", return_value=(kline, "测试标的")), \
             mock.patch("market.fetch_kline_ex", side_effect=_kline_ex):
            yield

    def _open_sym(self, **kw):
        kw.setdefault("symbol", _SESSION_SYM)
        kw.setdefault("name", "测试标的")
        return self._open(**kw)

    def _closed_sym(self, **kw):
        kw.setdefault("symbol", _SESSION_SYM)
        kw.setdefault("name", "测试标的")
        return self._closed(**kw)


class TestSimpleOpenSessionStates(_SessionCase):
    """单次开仓: 今日 entry_date 在五种时段下的校验结果。"""

    def test_trading_today_quote_bar_passes(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=11.0, low=9.0),
                           kline=_mk_kline([_HIST])):
            t = trades.create_trade(uid, self._open_sym(entry=10.5, entry_date=_TODAY))
        self.assertEqual(t["entry_price"], 10.5)
        self.assertEqual(t["entry_date"], _TODAY)

    def test_trading_today_out_of_range_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=11.0, low=9.0),
                           kline=_mk_kline([_HIST])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=12.0, entry_date=_TODAY),
                sub="不在当日振幅")

    def test_break_today_quote_bar_passes(self):
        # 午休 in_session=False 但当日 bar 已成型 (BAR_READY_PHASES 含 break)
        uid = self._make_user()
        with self._session(_NOW_BREAK, "break",
                           quote=_mk_quote(now=_NOW_BREAK, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST])):
            t = trades.create_trade(uid, self._open_sym(entry=10.5, entry_date=_TODAY))
        self.assertEqual(t["entry_price"], 10.5)

    def test_closed_today_quote_bar_passes(self):
        uid = self._make_user()
        with self._session(_NOW_CLOSED, "closed",
                           quote=_mk_quote(now=_NOW_CLOSED, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST])):
            t = trades.create_trade(uid, self._open_sym(entry=10.5, entry_date=_TODAY))
        self.assertEqual(t["entry_price"], 10.5)

    def test_pre_today_no_bar_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_PRE, "pre",
                           quote=_mk_quote(now=_NOW_PRE, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=10.5, entry_date=_TODAY),
                sub="无日K数据")

    def test_non_trading_day_rejected(self):
        uid = self._make_user()
        today = _NOW_NON_TRADING.date().isoformat()
        with self._session(_NOW_NON_TRADING, "non_trading", trading=False,
                           quote=_mk_quote(now=_NOW_NON_TRADING, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=10.5, entry_date=today),
                sub="无日K数据")


class TestTodayBarGuardsTradeLevel(_SessionCase):
    """当日快照守卫在交易层的表现 (停牌/陈旧时间戳/缺高低)。"""

    def test_suspended_volume_zero_rejected(self):
        uid = self._make_user()
        # 快照 volume=0 时不拼当日 bar, 回退日 K; 日 K 当日 volume=0 → 停牌文案
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(volume=0),
                           kline=_mk_kline([_HIST, _TODAY], volume=[1000.0, 0.0])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=10.5, entry_date=_TODAY),
                sub="成交量为0")

    def test_stale_quote_timestamp_rejected(self):
        uid = self._make_user()
        stale = _cst_ts(datetime(2026, 9, 14, 10, 0))
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(ts=stale),
                           kline=_mk_kline([_HIST])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=10.5, entry_date=_TODAY),
                sub="无日K数据")

    def test_missing_high_low_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=None, low=None),
                           kline=_mk_kline([_HIST])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=10.5, entry_date=_TODAY),
                sub="无日K数据")


class TestHistoricalDates(_SessionCase):
    """历史日期只走日 K (与时段无关)。"""

    def test_historical_trading_day_passes(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading", quote=_mk_quote(),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            t = trades.create_trade(uid, self._open_sym(entry=10.5, entry_date=_HIST))
        self.assertEqual(t["entry_date"], _HIST)

    def test_historical_out_of_range_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading", quote=_mk_quote(),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=12.0, entry_date=_HIST),
                sub="不在当日振幅")

    def test_historical_missing_bar_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading", quote=_mk_quote(),
                           kline=_mk_kline(["2026-07-01"])):
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=10.5, entry_date=_HIST),
                sub="无日K数据")


class TestSimpleCloseOperations(_SessionCase):
    """单次平仓: exit_date 在各时段/日期下的校验。"""

    def test_close_exit_today_closed_session_passes(self):
        uid = self._make_user()
        with self._session(_NOW_CLOSED, "closed",
                           quote=_mk_quote(now=_NOW_CLOSED, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            t = trades.create_trade(uid, self._closed_sym(
                entry=10.0, exit_=10.5, entry_date=_HIST, exit_date=_TODAY))
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["exit_date"], _TODAY)

    def test_close_exit_today_pre_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_PRE, "pre",
                           quote=_mk_quote(now=_NOW_PRE, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid,
                self._closed_sym(entry=10.0, exit_=10.5,
                                 entry_date=_HIST, exit_date=_TODAY),
                sub="无日K数据")

    def test_close_exit_historical_passes(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading", quote=_mk_quote(),
                           kline=_mk_kline([_HIST, "2026-08-10"], high=11.0, low=9.0)):
            t = trades.create_trade(uid, self._closed_sym(
                entry=10.0, exit_=10.5, entry_date=_HIST, exit_date="2026-08-10"))
        self.assertEqual(t["exit_date"], "2026-08-10")

    def test_close_exit_non_trading_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_TRADING, "trading", quote=_mk_quote(),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid,
                self._closed_sym(entry=10.0, exit_=10.5,
                                 entry_date=_HIST, exit_date="2026-08-08"),
                sub="无日K数据")

    def test_close_exit_future_rejected(self):
        uid = self._make_user()
        with self._session(_NOW_CLOSED, "closed",
                           quote=_mk_quote(now=_NOW_CLOSED, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid,
                self._closed_sym(entry=10.0, exit_=10.5,
                                 entry_date=_HIST, exit_date=_FUTURE),
                sub="不能晚于今天")


class TestUpdateCloseOperations(_SessionCase):
    """已开仓单次记录通过 update 平仓时的时段校验。"""

    def _open_then_update(self, uid, phase, now):
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            t = trades.create_trade(uid, self._open_sym(entry=10.0, entry_date=_HIST))
        with self._session(now, phase,
                           quote=_mk_quote(now=now, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            return trades.update_trade(uid, t["id"], {
                "status": "closed", "exit_price": 10.5, "exit_date": _TODAY,
                "exit_reason": "止盈(达到目标价)"})

    def test_update_close_today_closed_session_passes(self):
        uid = self._make_user()
        upd = self._open_then_update(uid, "closed", _NOW_CLOSED)
        self.assertEqual(upd["status"], "closed")
        self.assertEqual(upd["exit_date"], _TODAY)

    def test_update_close_today_pre_rejected(self):
        uid = self._make_user()
        with self.assertRaises(ValueError) as cm:
            self._open_then_update(uid, "pre", _NOW_PRE)
        self.assertIn("无日K数据", str(cm.exception))


class TestAddPosition(_SessionCase):
    """批次加仓: 追加买腿 (历史 + 今日) 的合并与时段校验。"""

    def test_batch_add_historical_and_today(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST, "time": "09:30"},
            {"side": "buy", "price": 11.0, "quantity": 500, "date": _TODAY, "time": "14:00"},
        )
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=12.0, low=9.0),
                           kline=_mk_kline([_HIST], high=12.0, low=9.0)):
            t = trades.create_trade(uid, _batch_payload(legs))
        self.assertEqual(t["status"], "open")
        self.assertEqual(t["quantity"], 1500)
        self.assertAlmostEqual(t["entry_price"], 15500 / 1500, places=4)

    def test_update_batch_append_buy_today(self):
        uid = self._make_user()
        first = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST, "time": "09:30"},
        )
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=12.0, low=9.0),
                           kline=_mk_kline([_HIST], high=12.0, low=9.0)):
            t = trades.create_trade(uid, _batch_payload(first))
            added = _ui_legs(
                {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST, "time": "09:30"},
                {"side": "buy", "price": 11.0, "quantity": 500, "date": _TODAY, "time": "14:00"},
            )
            upd = trades.update_trade(uid, t["id"], {"type": "batch", "legs": added})
        self.assertEqual(upd["quantity"], 1500)
        self.assertEqual(len(upd["legs"]), 2)

    def test_add_leg_future_rejected(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST},
            {"side": "buy", "price": 10.0, "quantity": 500, "date": _FUTURE},
        )
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=12.0, low=9.0),
                           kline=_mk_kline([_HIST], high=12.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid, _batch_payload(legs),
                sub="不能晚于今天")


class TestIntradayT(_SessionCase):
    """批次做T: 同日先买后卖 (正T) / 先卖后买 (反T) 在今日盘后。"""

    def test_positive_t_today_closed_session(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _TODAY, "time": "09:30"},
            {"side": "sell", "price": 10.5, "quantity": 500, "date": _TODAY, "time": "14:00"},
        )
        with self._session(_NOW_CLOSED, "closed",
                           quote=_mk_quote(now=_NOW_CLOSED, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            t = trades.create_trade(uid, _batch_payload(legs))
        self.assertEqual(t["t_stats"]["count"], 1)
        self.assertEqual(t["t_stats"]["positive"], 1)
        self.assertEqual(t["status"], "open")   # 净 500 未平

    def test_reverse_t_today_closed_session(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST, "time": "09:30"},
            {"side": "sell", "price": 11.0, "quantity": 500, "date": _TODAY, "time": "09:30"},
            {"side": "buy", "price": 10.8, "quantity": 300, "date": _TODAY, "time": "14:00"},
        )
        with self._session(_NOW_CLOSED, "closed",
                           quote=_mk_quote(now=_NOW_CLOSED, high=11.5, low=10.0),
                           kline=_mk_kline([_HIST], high=11.5, low=9.0)):
            t = trades.create_trade(uid, _batch_payload(legs))
        self.assertEqual(t["t_stats"]["count"], 1)
        self.assertEqual(t["t_stats"]["reverse"], 1)

    def test_t_leg_non_trading_rejected(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST},
            {"side": "sell", "price": 10.5, "quantity": 500, "date": "2026-08-08"},
        )
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid, _batch_payload(legs),
                sub="无日K数据")

    def test_t_leg_future_rejected(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST},
            {"side": "sell", "price": 10.5, "quantity": 500, "date": _FUTURE},
        )
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid, _batch_payload(legs),
                sub="不能晚于今天")


class TestBatchClose(_SessionCase):
    """批次平仓: 今日卖出腿净 0 自动平仓 / 卖出腿缺 bar。"""

    def test_batch_close_net_zero_today(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST, "time": "09:30"},
            {"side": "sell", "price": 10.5, "quantity": 1000, "date": _TODAY, "time": "14:00"},
        )
        with self._session(_NOW_CLOSED, "closed",
                           quote=_mk_quote(now=_NOW_CLOSED, high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            t = trades.create_trade(uid, _batch_payload(legs))
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["exit_date"], _TODAY)
        self.assertEqual(t["quantity"], 0)

    def test_batch_sell_leg_missing_bar_rejected(self):
        uid = self._make_user()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": _HIST},
            {"side": "sell", "price": 10.5, "quantity": 1000, "date": "2026-08-09"},
        )
        with self._session(_NOW_TRADING, "trading",
                           quote=_mk_quote(high=11.0, low=9.0),
                           kline=_mk_kline([_HIST], high=11.0, low=9.0)):
            self._assert_value_error(
                trades.create_trade, uid, _batch_payload(legs),
                sub="无日K数据")


class TestOperationBarLookupMock(TradesTestCase):
    """直接 mock 日K查询: 交易层查询次数/短路/文案/边界。"""

    def setUp(self):
        super().setUp()
        self._bar_patch.stop()
        self._bars_patch.stop()

    @staticmethod
    def _bar(symbol, date_str):
        return dict(_PERMISSIVE_BAR, date=str(date_str)[:10])

    def _open_sym(self, **kw):
        kw.setdefault("symbol", _SESSION_SYM)
        kw.setdefault("name", "测试标的")
        return self._open(**kw)

    def _closed_sym(self, **kw):
        kw.setdefault("symbol", _SESSION_SYM)
        kw.setdefault("name", "测试标的")
        return self._closed(**kw)

    def test_simple_open_looks_up_entry_bar_only(self):
        uid = self._make_user()
        with mock.patch("market.get_daily_bar", return_value=self._bar(_SESSION_SYM, _HIST)) as gb:
            trades.create_trade(uid, self._open_sym(entry_date=_HIST))
        gb.assert_called_once_with(_SESSION_SYM, _HIST)

    def test_simple_close_looks_up_entry_and_exit(self):
        uid = self._make_user()
        calls = []

        def bar(symbol, date_str):
            calls.append((symbol, date_str))
            return self._bar(symbol, date_str)

        with mock.patch("market.get_daily_bar", side_effect=bar):
            trades.create_trade(uid, self._closed_sym(entry_date=_HIST, exit_date="2026-08-10"))
        self.assertEqual(calls, [(_SESSION_SYM, _HIST), (_SESSION_SYM, "2026-08-10")])

    def test_batch_fetches_unique_dates_once(self):
        uid = self._make_user()
        calls = []

        def bars(symbol, dates):
            calls.append((symbol, [str(d)[:10] for d in dates]))
            return {str(d)[:10]: self._bar(symbol, d) for d in dates}

        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 1000, "date": "2026-08-03", "time": "09:30"},
            {"side": "buy", "price": 10.2, "quantity": 200, "date": "2026-08-03", "time": "10:00"},
            {"side": "sell", "price": 10.5, "quantity": 500, "date": "2026-08-10", "time": "14:00"},
        )
        with mock.patch("market.get_daily_bars", side_effect=bars) as gb, \
             mock.patch("market.get_daily_bar") as one:
            trades.create_trade(uid, _batch_payload(legs))
        self.assertEqual(gb.call_count, 1)
        one.assert_not_called()
        self.assertEqual(calls[0][0], _SESSION_SYM)
        self.assertEqual(sorted(calls[0][1]), ["2026-08-03", "2026-08-03", "2026-08-10"])

    def test_future_entry_skips_bar_lookup(self):
        uid = self._make_user()
        future = (trades._now().date() + timedelta(days=3)).isoformat()
        with mock.patch("market.get_daily_bar") as gb:
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry_date=future), sub="不能晚于今天")
        gb.assert_not_called()

    def test_future_exit_skips_exit_bar_lookup(self):
        uid = self._make_user()
        future = (trades._now().date() + timedelta(days=3)).isoformat()
        with mock.patch("market.get_daily_bar", return_value=self._bar(_SESSION_SYM, _HIST)) as gb:
            self._assert_value_error(
                trades.create_trade, uid,
                self._closed_sym(entry_date=_HIST, exit_date=future),
                sub="不能晚于今天")
        gb.assert_called_once_with(_SESSION_SYM, _HIST)

    def test_future_leg_skips_bar_lookup(self):
        uid = self._make_user()
        future = (trades._now().date() + timedelta(days=3)).isoformat()
        legs = _ui_legs(
            {"side": "buy", "price": 10.0, "quantity": 100, "date": "2026-08-03"},
            {"side": "buy", "price": 10.0, "quantity": 100, "date": future},
        )
        with mock.patch("market.get_daily_bars") as gb:
            self._assert_value_error(
                trades.create_trade, uid, _batch_payload(legs), sub="不能晚于今天")
        gb.assert_not_called()

    def test_none_bar_messages(self):
        uid = self._make_user()
        with mock.patch("market.get_daily_bar", return_value=None):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, self._open_sym(entry_date=_HIST))
        self.assertIn("无日K数据", str(cm.exception))
        with mock.patch("market.get_daily_bar",
                        side_effect=[self._bar(_SESSION_SYM, _HIST), None]):
            with self.assertRaises(ValueError) as cm:
                trades.create_trade(uid, self._closed_sym(
                    entry_date=_HIST, exit_date="2026-08-10"))
        self.assertIn("无日K数据", str(cm.exception))

    def test_price_boundary_inclusive(self):
        uid = self._make_user()

        def bar(symbol, date_str):
            return {"date": str(date_str)[:10], "high": 11.0, "low": 10.0,
                    "volume": 1000, "open": 10.0, "close": 10.0}

        with mock.patch("market.get_daily_bar", side_effect=bar):
            self.assertEqual(
                trades.create_trade(uid, self._open_sym(entry=10.0, entry_date=_HIST))["entry_price"],
                10.0)
            self.assertEqual(
                trades.create_trade(uid, self._open_sym(entry=11.0, entry_date=_HIST))["entry_price"],
                11.0)
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=9.99, entry_date=_HIST), sub="不在当日振幅")
            self._assert_value_error(
                trades.create_trade, uid,
                self._open_sym(entry=11.01, entry_date=_HIST), sub="不在当日振幅")


class TestBatchValidationEdges(TradesTestCase):
    """批次字段校验分支 (现有用例未覆盖的部分)。"""

    def test_empty_legs_rejected(self):
        uid = self._make_user()
        self._assert_value_error(trades.create_trade, uid, _batch_payload([]),
                                 sub="批次交易至少需要一笔")

    def test_leg_not_dict_rejected(self):
        uid = self._make_user()
        self._assert_value_error(trades.create_trade, uid, _batch_payload(["x"]),
                                 sub="第1笔格式无效")

    def test_leg_side_invalid(self):
        uid = self._make_user()
        self._assert_value_error(
            trades.create_trade, uid,
            _batch_payload([{"side": "hold", "price": 10.0, "quantity": 100, "date": "2026-08-03"}]),
            sub="第1笔方向必须为买入或卖出")

    def test_leg_price_invalid_and_non_positive(self):
        uid = self._make_user()
        base = {"side": "buy", "quantity": 100, "date": "2026-08-03"}
        self._assert_value_error(trades.create_trade, uid,
                                 _batch_payload([dict(base, price="x")]),
                                 sub="第1笔价格无效")
        self._assert_value_error(trades.create_trade, uid,
                                 _batch_payload([dict(base, price=0)]),
                                 sub="第1笔价格必须大于 0")

    def test_leg_quantity_invalid_and_non_positive(self):
        uid = self._make_user()
        base = {"side": "buy", "price": 10.0, "date": "2026-08-03"}
        self._assert_value_error(trades.create_trade, uid,
                                 _batch_payload([dict(base, quantity="x")]),
                                 sub="第1笔数量无效")
        self._assert_value_error(trades.create_trade, uid,
                                 _batch_payload([dict(base, quantity=0)]),
                                 sub="第1笔数量必须大于 0")

    def test_leg_date_invalid(self):
        uid = self._make_user()
        self._assert_value_error(
            trades.create_trade, uid,
            _batch_payload([{"side": "buy", "price": 10.0, "quantity": 100, "date": "bad"}]),
            sub="第1笔日期无效")

    def test_leg_time_invalid(self):
        uid = self._make_user()
        self._assert_value_error(
            trades.create_trade, uid,
            _batch_payload([{"side": "buy", "price": 10.0, "quantity": 100,
                             "date": "2026-08-03", "time": "9-30"}]),
            sub="第1笔时间无效")

    def test_missing_name_rejected(self):
        uid = self._make_user()
        self._assert_value_error(
            trades.create_trade, uid,
            _batch_payload([{"side": "buy", "price": 10.0, "quantity": 100, "date": "2026-08-03"}],
                           name=""),
            sub="缺少股票名称")

    def test_model_invalid_and_missing(self):
        uid = self._make_user()
        legs = [{"side": "buy", "price": 10.0, "quantity": 100, "date": "2026-08-03"}]
        self._assert_value_error(trades.create_trade, uid,
                                 _batch_payload(legs, model_id="abc"), sub="模型无效")
        self._assert_value_error(trades.create_trade, uid,
                                 _batch_payload(legs, model_id=999), sub="模型不存在")


if __name__ == "__main__":
    unittest.main(verbosity=2)
