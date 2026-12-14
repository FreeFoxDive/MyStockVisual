"""Authentication and account isolation with a disposable Visual database."""
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import trades
import weekly_store as store
from app import create_app
from weekly_errors import ValidationError


class WeeklyApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        for p in (patch.object(trades, "_db_path", Path(tmp.name) / "test.db"),
                  patch.object(trades, "PBKDF2_ITERATIONS", 500),
                  patch("app.check_rate_limit", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        trades.init_db()
        trades.init_db()
        self.app = create_app()
        self.client = self.app.test_client()
        self.uid = trades.create_user("owner", "anybody")
        self.admin_id = trades.create_user("manager", "somebody", is_admin=True)
        self.admin = self.login(self.admin_id)
        self.owner = self.login(self.uid)
        self.csrf = {"X-CSRF-Token": "x"}
        self.base = "/api/weekly/"
        self.model = trades.list_models()[0]["id"]
        r = self.admin.post(self.base + "configure", headers=self.csrf, json={
            "strategy": "stock", "model_id": self.model, "user_id": self.uid})
        self.assertEqual(r.status_code, 200, r.data)

    def login(self, uid):
        c = self.app.test_client()
        c.set_cookie("session", trades.create_session(uid)[0])
        c.set_cookie("csrf_token", "x")
        return c

    def key(self):
        r = self.admin.post(self.base + "keys", json={"user_id": self.uid}, headers=self.csrf)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn("no-store", r.headers["Cache-Control"])
        return r.json["id"], r.json["token"]

    def test_scoped_key_and_revocation(self):
        key_id, token = self.key()
        h = {"Authorization": "Bearer " + token}
        r = self.client.get(self.base + "snapshot?user_id=" + str(self.admin_id), headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json["accounts"][0]["model_id"], self.model)
        for route in ("keys", "account", "flow", "preview", "configure", "check-key"):
            self.assertEqual(self.client.open(self.base + route, headers=h,
                method="GET" if route in ("keys","account") else "POST").status_code, 401)
        self.assertEqual(self.client.get("/api/trades", headers=h).status_code, 401)
        self.assertEqual(self.admin.get(self.base + "snapshot").status_code, 401)
        self.assertEqual(self.admin.post(self.base + "results", headers=self.csrf, json={}).status_code, 401)
        test = self.admin.post(self.base + "check-key", headers=self.csrf, json={"token": token})
        self.assertEqual(test.json["strategies"], ["stock"])
        listing = self.admin.get(self.base + "keys")
        self.assertNotIn(token, listing.text)
        self.assertTrue(listing.json["keys"][0]["last_used_at"])
        with closing(trades.get_conn()) as conn:
            self.assertNotIn(token, str(tuple(conn.execute("SELECT * FROM weekly_service_keys").fetchone())))
        _, next_key = self.key()
        self.assertEqual(self.admin.delete(self.base + f"keys/{key_id}", headers=self.csrf).status_code, 200)
        self.assertEqual(self.client.get(self.base + "snapshot", headers=h).status_code, 401)
        self.assertEqual(self.client.get(self.base + "snapshot",
                         headers={"Authorization": "Bearer " + next_key}).status_code, 200)

    def test_account_ownership_and_csrf(self):
        self.assertEqual(self.admin.post(self.base + "configure", headers=self.csrf,
            json={"user_id": self.admin_id + 1000, "model_id": self.model, "strategy": "stock"}).status_code, 400)
        self.assertEqual(self.owner.get(self.base + "keys").status_code, 403)
        self.assertEqual(self.admin.post(self.base + "keys", json={"user_id": self.uid}).status_code, 403)
        self.assertEqual(self.owner.get(self.base + f"account?user_id={self.admin_id}").status_code, 403)
        self.assertEqual(self.owner.post(self.base + "configure", headers=self.csrf,
            json={"model_id": self.model, "strategy": "sector"}).status_code, 403)
        current = self.owner.get(self.base + "account").json["accounts"][0]
        change = dict(strategy="stock", version=current["version"], position_mode="equal_weight")
        self.assertEqual(self.owner.post(self.base + "configure", headers=self.csrf, json=change).status_code, 200)
        stale = self.owner.post(self.base + "configure", headers=self.csrf, json=change)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json, {"error": "策略或交易数据已更新，请刷新后重试"})
        self.assertEqual(self.admin.get(self.base + "account").json["accounts"], [])

    def test_internal_errors_never_reach_weekly_responses(self):
        detail = "Traceback: /private/weekly.db token=secret-47"
        for error, status, message in (
            (ValueError(detail), 400, "周频数据结构或数值无效"),
            (ValidationError(detail), 400, "周频数据无效"),
            (store.ConflictError(detail), 409, "周频数据冲突，请刷新后重试"),
        ):
            with self.subTest(error=type(error)), patch.object(store, "account_view", side_effect=error):
                response = self.owner.get(self.base + "account")
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json, {"error": message})

    def test_invalid_user_id_returns_fixed_message(self):
        for response in (
            self.admin.post(self.base + "keys", headers=self.csrf, json={"user_id": False}),
            self.owner.get(self.base + "account?user_id=bad"),
            self.owner.post(self.base + "flow", headers=self.csrf, json={"user_id": -1}),
        ):
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json, {"error": "账户无效"})

    def test_flow_keeps_actionable_validation_messages(self):
        account = self.owner.get(self.base + "account").json["accounts"][0]
        flow = dict(strategy="stock", version=account["version"], request_id="withdraw",
                    kind="withdraw", amount=200001)
        for data, message in ((dict(flow, at="invalid"), "请填写有效的资金发生时间"),
                              (flow, "操作后现金余额不足，请核对金额及发生时间")):
            with self.subTest(message=message):
                response = self.owner.post(self.base + "flow", headers=self.csrf, json=data)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json, {"error": message})

    def test_service_result_retries_and_rejects_stale_snapshot(self):
        _, token = self.key()
        h = {"Authorization": "Bearer " + token}
        a = self.client.get(self.base + "snapshot", headers=h).json["accounts"][0]
        mark = dict(strategy="stock", version=a["version"], holdings=[], market_value=0)
        doc = dict(command="risk", as_of="2026-12-10", next_open="2026-12-11",
                   request_id="test-01", accounts=[mark])
        for i in range(2):
            r = self.client.post(self.base + "results", headers=h, json=doc)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(bool(r.json.get("duplicate")), i > 0)
        for bad, code in [(dict(doc, user_id=self.admin_id), 400), (dict(doc, request_id="second"), 409)]:
            self.assertEqual(self.client.post(self.base + "results", headers=h, json=bad).status_code, code)
        account = self.owner.get(self.base + "account").json["accounts"][0]
        self.assertEqual(len(account["history"]), 1)
        self.assertEqual(account["net_invested"], 200000)

    def test_trade_rows_get_only_current_weekly_badge_without_account_replay(self):
        _, token = self.key()
        h = {"Authorization": "Bearer " + token}
        def insert(owner):
            with closing(trades.get_conn()) as conn, conn:
                conn.execute("""INSERT INTO trades(user_id,model_id,symbol,name,status,entry_price,
                    quantity,entry_date,entry_time,entry_reason,created_at,updated_at)
                    VALUES(?,?,?,'样本','open',10,500,'2026-12-07','09:30','其他','x','x')""",
                    (owner, self.model, "600000.SH"))
        def trade_row(client):
            with patch("weekly_store._account", side_effect=AssertionError("full account replay")):
                return client.get("/api/trades").json["trades"][0]
        insert(self.uid)
        insert(self.admin_id)
        self.assertNotIn("weekly_status", trade_row(self.owner))
        a = self.client.get(self.base + "snapshot", headers=h).json["accounts"][0]
        mark = dict(strategy="stock", version=a["version"], market_value=4900, holdings=[
            dict(symbol="600000.SH",qty=500,basis_close=9.8,pending_reason="stop")])
        doc = dict(command="risk", as_of="2026-12-10", next_open="2026-12-11",
                   request_id="risk-label", accounts=[mark])
        response = self.client.post(self.base + "results", headers=h, json=doc)
        self.assertEqual(response.status_code, 200, response.text)
        label = trade_row(self.owner)["weekly_status"]
        self.assertEqual(label, "待卖出 · 固定止损")
        self.assertNotIn("weekly_status", trade_row(self.admin))
        view = self.owner.get(self.base + "account").json["accounts"][0]
        self.assertEqual(view["holdings"][0]["weekly_status"], label)
        saved = self.client.get(self.base + "snapshot", headers=h).json["accounts"][0]
        self.assertNotIn("weekly_status", saved["holdings"][0])
        insert(self.uid)
        self.assertEqual(trade_row(self.owner)["weekly_status"], "成交已更新 · 待收盘核验")
