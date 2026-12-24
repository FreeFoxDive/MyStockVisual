# -*- coding: utf-8 -*-
"""监控页 API 测试: overview 合并形状 / 用户隔离 / 自服务监控开关。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import trades  # noqa: E402  (需先注入 visual/ 到 sys.path)

# 录入校验会用真实行情源校验交易日K; 测试环境无源, 统一放行
# (high/low 拉满, 使任意录入价都落在当日振幅内)
_PERMISSIVE_BAR = {"open": 10, "high": 1e9, "low": 0.01, "close": 10, "volume": 1000}


def _permissive_bar(symbol, date_str):
    return dict(_PERMISSIVE_BAR, date=str(date_str)[:10])


def _csrf(client):
    client.get("/login.html")
    headers = {}
    c = client.get_cookie("csrf_token")
    if c is not None:
        headers["X-CSRF-Token"] = c.value if hasattr(c, "value") else str(c)
    return headers


class MonitorApiTest(unittest.TestCase):
    # 各测试用独立 symbol, 避免共享 DB 的跨用例污染
    ALICE_SYM = "600519.SH"
    BOB_SYM = "000858.SZ"
    HOLD_SYM = "601318.SH"

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(mock.patch("market._lookup_name", side_effect=lambda symbol: symbol))
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_monitor_page.db"
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        cls._bar_patch = mock.patch("market.get_daily_bar", side_effect=_permissive_bar)
        cls._bar_patch.start()
        # admin + 两个普通用户
        trades.create_user("admin1", "password123", is_admin=True)
        trades.create_user("alice", "password123", is_admin=False)
        trades.create_user("bob", "password123", is_admin=False)
        users = {u["username"]: u["id"] for u in trades.list_users()}
        cls.admin_id, cls.alice_id, cls.bob_id = users["admin1"], users["alice"], users["bob"]
        cls.uid = users
        # alice 开启监控; bob 关闭
        trades.set_user_monitor(cls.alice_id, True)
        trades.set_user_monitor(cls.bob_id, False)
        # alice 一笔带风控价的持仓
        trades.create_trade(cls.alice_id, {
            "symbol": cls.ALICE_SYM, "name": "贵州茅台", "status": "open",
            "entry_price": 100.0, "quantity": 100, "entry_date": "2026-01-05",
            "entry_reason": "测试",
            "take_profit": 120.0, "stop_loss": 90.0, "breakeven": 105.0,
        })
        # bob 一笔带风控价的持仓 (bob 未开监控, 不应出现在任何监控清单)
        trades.create_trade(cls.bob_id, {
            "symbol": cls.BOB_SYM, "name": "五粮液", "status": "open",
            "entry_price": 10.0, "quantity": 1000, "entry_date": "2026-01-05",
            "entry_reason": "测试",
            "take_profit": 12.0, "stop_loss": 9.0, "breakeven": 10.5,
        })
        from app import create_app
        cls.app = create_app()
        cls.clients = {}

    @classmethod
    def tearDownClass(cls):
        cls._bar_patch.stop()
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def _client(self, username):
        """直接注入会话 Cookie (绕开 /api/auth/login —— 全量套件下登录限流 5/min/IP 会被 429)。"""
        if username not in self.clients:
            client = self.app.test_client()
            token, _ = trades.create_session(self.uid[username])
            client.set_cookie("session", token)
            _csrf(client)  # 预置 CSRF cookie
            self.clients[username] = client
        return self.clients[username]

    def test_overview_requires_login(self):
        anon = self.app.test_client()
        self.assertEqual(anon.get("/api/monitor/overview").status_code, 401)

    def test_overview_scoped_to_self(self):
        c = self._client("alice")
        r = c.get("/api/monitor/overview")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["monitor_enabled"])
        symbols = [p["symbol"] for p in data["positions"]]
        self.assertIn(self.ALICE_SYM, symbols)
        self.assertNotIn(self.BOB_SYM, symbols, "非管理员只能看到自己的持仓")
        row = next(p for p in data["positions"] if p["symbol"] == self.ALICE_SYM)
        self.assertTrue(row["has_risk_prices"])
        self.assertEqual(row["take_profit"], 120.0)
        self.assertEqual(row["stop_loss"], 90.0)
        self.assertEqual(row["breakeven"], 105.0)
        self.assertIn("status", data)
        self.assertIn("alerts", data)
        self.assertIsInstance(data["alerts"], list)

    def test_overview_admin_sees_all_and_scoping(self):
        c = self._client("admin1")
        data = c.get("/api/monitor/overview").get_json()
        self.assertTrue(data["is_admin"])
        self.assertEqual(data["positions"], [], "管理员默认只看自己 (无持仓)")
        data2 = c.get("/api/monitor/overview?all=1").get_json()
        self.assertTrue(data2["scope_all"])
        symbols = [p["symbol"] for p in data2["positions"]]
        self.assertIn(self.ALICE_SYM, symbols)
        self.assertNotIn(self.BOB_SYM, symbols, "bob 未开启监控, 不纳入")
        row = next(p for p in data2["positions"] if p["symbol"] == self.ALICE_SYM)
        self.assertEqual(row["username"], "alice")

    def test_overview_disabled_user_excluded(self):
        c = self._client("bob")
        symbols = [p["symbol"] for p in c.get("/api/monitor/overview").get_json()["positions"]]
        self.assertNotIn(self.BOB_SYM, symbols, "bob 未开启监控")
        trades.set_user_monitor(self.bob_id, True)
        try:
            symbols2 = [p["symbol"] for p in
                        c.get("/api/monitor/overview").get_json()["positions"]]
            self.assertIn(self.BOB_SYM, symbols2)
        finally:
            trades.set_user_monitor(self.bob_id, False)

    def test_hold_expire_merge(self):
        # alice 关联模型 (hold_days=10) 的持仓 → 合并出 hold 字段与到期日
        mid = trades.create_model("监控页测试模型", "", 10)
        try:
            trades.create_trade(self.alice_id, {
                "symbol": self.HOLD_SYM, "name": "中国平安", "status": "open",
                "entry_price": 11.0, "quantity": 500, "entry_date": "2026-01-05",
                "entry_reason": "测试", "model_id": mid,
            })
            c = self._client("alice")
            data = c.get("/api/monitor/overview").get_json()
            row = next(p for p in data["positions"] if p["symbol"] == self.HOLD_SYM)
            self.assertTrue(row["has_hold_expire"])
            self.assertFalse(row["has_risk_prices"], "未填风控价, 只挂到期提醒")
            self.assertEqual(row["model_name"], "监控页测试模型")
            self.assertEqual(row["hold_days"], 10)
            self.assertIsNotNone(row["hold_end_date"], "应预计算到期日")
            self.assertIsInstance(row["hold_days_left"], int)
            import cn_calendar
            with mock.patch("market_hours.nth_trading_day", side_effect=cn_calendar.CalendarUnavailable("missing")):
                data = c.get("/api/monitor/overview").get_json()
            row = next(p for p in data["positions"] if p["symbol"] == self.HOLD_SYM)
            self.assertTrue(row["hold_calendar_unavailable"])
            self.assertIsNone(row["hold_end_date"])
            self.assertIsNone(row["hold_days_left"])
        finally:
            trades.delete_model(mid)

    def test_trading_days_remaining_check_only_the_requested_range(self):
        import cn_calendar
        from api.monitor import _trading_days_between

        self.assertEqual(_trading_days_between("2026-12-31", "2027-01-04"), 2)
        self.assertEqual(_trading_days_between("2027-02-05", "2027-02-14"), 0)
        self.assertEqual(_trading_days_between("2027-12-31", "2027-12-31"), 1)
        with mock.patch.object(cn_calendar, "days", side_effect=cn_calendar.CalendarUnavailable("missing")):
            self.assertEqual(_trading_days_between("2027-01-04", "2026-12-31"), 0)
            with self.assertRaises(cn_calendar.CalendarUnavailable):
                _trading_days_between("2027-01-01", "2027-01-04")

    def test_self_toggle_enabled(self):
        c = self._client("bob")
        r = c.post("/api/monitor/enabled", data=json.dumps({"enabled": True}),
                   content_type="application/json", headers=_csrf(c))
        self.assertTrue(r.get_json()["ok"])
        row = next(u for u in trades.list_users() if u["id"] == self.bob_id)
        self.assertTrue(row["monitor_enabled"])
        r2 = c.post("/api/monitor/enabled", data=json.dumps({"enabled": False}),
                    content_type="application/json", headers=_csrf(c))
        self.assertTrue(r2.get_json()["ok"])
        row = next(u for u in trades.list_users() if u["id"] == self.bob_id)
        self.assertFalse(row["monitor_enabled"])

    def test_admin_toggle_rejected(self):
        c = self._client("admin1")
        r = c.post("/api/monitor/enabled", data=json.dumps({"enabled": False}),
                   content_type="application/json", headers=_csrf(c))
        body = r.get_json()
        self.assertFalse(body["ok"])
        self.assertTrue(body["is_admin"])
        self.assertTrue(body["monitor_enabled"], "管理员恒开")

    def test_toggle_requires_login_and_validation(self):
        anon = self.app.test_client()
        self.assertEqual(anon.post("/api/monitor/enabled",
                                   data=json.dumps({"enabled": True}),
                                   content_type="application/json").status_code, 401)
        c = self._client("alice")
        r = c.post("/api/monitor/enabled", data=json.dumps({"enabled": "yes"}),
                   content_type="application/json", headers=_csrf(c))
        self.assertEqual(r.status_code, 400)

    # ── 价格监控 (趋势线跌破 + 条件预警) 在监控页的暴露 ──
    TL_SYM = "600036.SH"
    PA_SYM = "601988.SH"
    ALERT_SYM = "601398.SH"

    @staticmethod
    def _trendline_drawing(did="dtl1"):
        return {
            "id": did, "type": "trend", "name": "上升支撑线",
            "points": [{"t": "2026-01-05", "p": 12.0, "off": 0},
                       {"t": "2026-02-05", "p": 14.0, "off": 0}],
            "style": {"color": "#e6a23c", "width": 1, "dash": False},
            "monitor": {"enabled": True, "pct": 2.0, "adjust": "forward"},
        }

    def test_overview_includes_price_monitoring(self):
        c = self._client("alice")
        trades.save_chart_drawings(self.alice_id, self.TL_SYM, "1d",
                                   [self._trendline_drawing()])
        aid = trades.create_price_alert(
            self.alice_id, self.PA_SYM, "低价提醒",
            [{"metric": "price", "op": "<=", "value": 9.5}], note="观察")
        try:
            data = c.get("/api/monitor/overview").get_json()
            tls = {m["drawing_id"]: m for m in data["trendline_monitors"]}
            self.assertIn("dtl1", tls)
            self.assertEqual(tls["dtl1"]["symbol"], self.TL_SYM)
            self.assertEqual(tls["dtl1"]["pct"], 2.0)
            self.assertEqual(tls["dtl1"]["dir"], "down")
            self.assertEqual(tls["dtl1"]["adjust"], "forward")
            pas = {a["id"]: a for a in data["price_alerts"]}
            self.assertIn(aid, pas)
            self.assertEqual(pas[aid]["rule"],
                             [{"metric": "price", "op": "<=", "value": 9.5}])
            self.assertTrue(pas[aid]["enabled"])
            # 用户隔离: bob 看不到 alice 的价格监控配置
            bob = self._client("bob").get("/api/monitor/overview").get_json()
            self.assertEqual(bob["trendline_monitors"], [])
            self.assertEqual(bob["price_alerts"], [])
        finally:
            trades.delete_chart_drawings(self.alice_id, self.TL_SYM, "1d")
            trades.delete_price_alert(self.alice_id, aid)

    def test_overview_every_symbol_row_carries_name(self):
        """监控页「标的」列统一只显示名称, 所以四张表每条都要有 name。

        趋势线监控 (只 SELECT symbol) 与告警流水 (库表只有 symbol) 原本没有 name,
        页面只好显示代码; 现在由 _with_name 用名称映射补齐。
        """
        c = self._client("alice")
        trades.save_chart_drawings(self.alice_id, self.TL_SYM, "1d",
                                   [self._trendline_drawing("dtl_name")])
        aid = trades.create_price_alert(
            self.alice_id, self.PA_SYM, "",  # 故意不给名称 → 由映射补
            [{"metric": "price", "op": "<=", "value": 9.5}])
        aid_blank = trades.create_price_alert(
            self.alice_id, self.ALERT_SYM, "   ",  # 只填空格也算没名称
            [{"metric": "price", "op": "<=", "value": 9.5}])
        alert_id = trades.insert_monitor_alert(
            self.alice_id, None, self.ALERT_SYM, "price_alert",
            "2026-01-05", price=9.4, detail="测试流水")
        try:
            with mock.patch("market._lookup_name", side_effect=lambda s: f"名-{s}"):
                data = c.get("/api/monitor/overview").get_json()
            for key in ("positions", "alerts", "trendline_monitors", "price_alerts"):
                name_key = "symbol_name" if key == "trendline_monitors" else "name"
                rows = list(data[key])
                with self.subTest(table=key):
                    self.assertTrue(rows, f"{key} 应有数据才能验到 name")
                    for r in rows:
                        self.assertTrue(r.get(name_key),
                                        f"{key} 的 {r.get('symbol')} 缺 {name_key}")
            tl = next(m for m in data["trendline_monitors"] if m["drawing_id"] == "dtl_name")
            self.assertEqual(tl["symbol_name"], f"名-{self.TL_SYM}",
                             "趋势线监控载荷原本没有标的名称, 必须补上")
            self.assertEqual(tl["name"], "上升支撑线",
                             "趋势线表里的 name 是监控线自己的名字, 不能被标的名称覆盖")
            al = next(a for a in data["alerts"] if a["id"] == alert_id)
            self.assertEqual(al["name"], f"名-{self.ALERT_SYM}",
                             "告警流水只存 symbol, 必须补上")
            pa = next(a for a in data["price_alerts"] if a["id"] == aid)
            self.assertEqual(pa["name"], f"名-{self.PA_SYM}", "落库名称为空时也要补")
            blank = next(a for a in data["price_alerts"] if a["id"] == aid_blank)
            self.assertEqual(blank["name"], f"名-{self.ALERT_SYM}",
                             "只填空格的名称也算缺失")
        finally:
            trades.delete_chart_drawings(self.alice_id, self.TL_SYM, "1d")
            trades.delete_price_alert(self.alice_id, aid)
            trades.delete_price_alert(self.alice_id, aid_blank)

    def test_overview_survives_name_lookup_failure(self):
        """名称只是显示用: 查不到必须回落代码, 不能把监控页唯一的数据源打成 500。"""
        c = self._client("alice")
        trades.save_chart_drawings(self.alice_id, self.TL_SYM, "1d",
                                   [self._trendline_drawing("dtl_fail")])
        try:
            with mock.patch("market._lookup_name", side_effect=RuntimeError("名称源挂了")):
                r = c.get("/api/monitor/overview")
            self.assertEqual(r.status_code, 200, "名称查询失败不该影响接口本身")
            data = r.get_json()
            self.assertIn("positions", data)
            tl = next(m for m in data["trendline_monitors"] if m["drawing_id"] == "dtl_fail")
            self.assertEqual(tl["symbol_name"], self.TL_SYM, "回落成代码")
        finally:
            trades.delete_chart_drawings(self.alice_id, self.TL_SYM, "1d")

    def test_recent_alerts_resolve_each_symbol_independently(self):
        c = self._client("alice")
        alerts = [{"symbol": self.TL_SYM}, {"symbol": self.PA_SYM}, {"symbol": ""}]

        def lookup(symbol):
            if symbol == self.TL_SYM:
                raise RuntimeError("单条目录记录损坏")
            return "测试标的"

        with mock.patch.object(trades, "list_monitor_alerts", return_value=alerts), \
             mock.patch("market._lookup_name", side_effect=lookup):
            for endpoint in ("/api/monitor/status", "/api/monitor/overview"):
                with self.subTest(endpoint=endpoint):
                    rows = c.get(endpoint).get_json()["alerts"]
                    self.assertEqual([r["name"] for r in rows], [self.TL_SYM, "测试标的", ""])

    def test_minute_horizontal_line_roundtrip_and_disable(self):
        c = self._client("alice")
        period = "15m"
        did = "minute_level"
        line = dict(self._trendline_drawing(did), type="hline", name="分钟支撑",
                    points=[{"t": "2026-01-05 10:15", "p": 12.0, "off": 0}])
        scope = {"symbol": self.TL_SYM, "period": period}
        try:
            saved = c.put("/api/drawings", headers=_csrf(c), json={**scope, "drawings": [line]})
            self.assertEqual(saved.status_code, 200, saved.data)
            for path, key in (("/api/monitor/overview", "trendline_monitors"),
                              ("/api/trendline-monitors", "monitors")):
                rows = c.get(path).get_json()[key]
                self.assertEqual([(m["drawing_id"], m["line_type"], m["period"]) for m in rows],
                                 [(did, "hline", period)])
            response = c.put(f"/api/trendline-monitors/{did}", headers=_csrf(c),
                             json={"enabled": False}).get_json()
            self.assertTrue(response["ok"])
            self.assertEqual(response["period"], period)
            self.assertEqual(c.get("/api/monitor/overview").get_json()["trendline_monitors"], [])
            saved = c.get("/api/drawings", query_string=scope).get_json()["drawings"]
            self.assertFalse(saved[0]["monitor"]["enabled"])
            self.assertEqual(saved[0]["points"], line["points"])
        finally:
            trades.delete_chart_drawings(self.alice_id, self.TL_SYM, period)

    def test_trendline_disable_endpoint(self):
        c = self._client("alice")
        trades.save_chart_drawings(self.alice_id, self.TL_SYM, "1d",
                                   [self._trendline_drawing("dtl2")])
        try:
            anon = self.app.test_client()
            self.assertEqual(anon.put(
                "/api/trendline-monitors/dtl2",
                data=json.dumps({"enabled": False}),
                content_type="application/json").status_code, 401)

            r = c.put("/api/trendline-monitors/dtl2",
                      data=json.dumps({"enabled": "no"}),
                      content_type="application/json", headers=_csrf(c))
            self.assertEqual(r.status_code, 400)

            bob = self._client("bob")
            r = bob.put("/api/trendline-monitors/dtl2",
                        data=json.dumps({"enabled": False}),
                        content_type="application/json", headers=_csrf(bob))
            self.assertFalse(r.get_json()["ok"], "不能停用他人监控线")
            self.assertIn("dtl2", [m["drawing_id"] for m in
                                   trades.list_trendline_monitors(self.alice_id)])

            r = c.put("/api/trendline-monitors/dtl2",
                      data=json.dumps({"enabled": False}),
                      content_type="application/json", headers=_csrf(c))
            body = r.get_json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["symbol"], self.TL_SYM)
            self.assertEqual(body["period"], "1d")
            self.assertEqual([m["drawing_id"] for m in
                              trades.list_trendline_monitors(self.alice_id)], [])
            saved = trades.get_chart_drawings(self.alice_id, self.TL_SYM, "1d")
            self.assertEqual(saved[0]["name"], "上升支撑线", "画线本身保留")
            self.assertEqual(saved[0]["monitor"]["pct"], 2.0)
            self.assertFalse(saved[0]["monitor"]["enabled"])
        finally:
            trades.delete_chart_drawings(self.alice_id, self.TL_SYM, "1d")


if __name__ == "__main__":
    unittest.main()
