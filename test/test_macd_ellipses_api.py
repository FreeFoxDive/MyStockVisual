"""统计椭圆按账号独立存储；使用临时库，不连接行情源。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app
import market
import trades


class MacdEllipseApiTest(unittest.TestCase):
    url = "/api/macd-ellipses"
    item = dict(id="a", start="2026-03-09", end="2026-03-11", adjust="forward",
                mode="range", color="red", refs={})
    headers = {"X-CSRF-Token": "test-token"}

    @classmethod
    def setUpClass(cls):
        folder = cls.enterClassContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        cls.enterClassContext(patch.object(trades, "_db_path", Path(folder) / "test.db"))
        trades.init_db()
        for i in (1, 2):
            trades.create_user(f"ellipse_user_{i}", "password123")
        cls.owner, cls.other = sorted(u["id"] for u in trades.list_users()
                                      if u["username"].startswith("ellipse_user_"))
        cls.web = app.create_app()

    def setUp(self):
        self.client = self.web.test_client()
        self.client.set_cookie("csrf_token", "test-token")
        self.login = self.enterContext(patch.object(app, "current_user_from_request",
                                                    return_value={"id": self.owner}))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        self.enterContext(patch.object(market, "get_af", side_effect=AssertionError("不应取行情")))

    def read(self, **params):
        return self.client.get(self.url, query_string={"symbol": "600000", "period": "1d", **params})

    def put(self, items, revision=0, **params):
        return self.client.put(self.url, headers=self.headers, json={
            "user_id": self.owner, "symbol": "600000.SH", "period": "1d",
            "items": items, "revision": revision, **params,
        })

    def test_scope_references_revision_and_clear(self):
        snapshot = self.read()
        self.assertEqual(snapshot.get_json(), dict(user_id=self.owner, symbol="600000.SH",
                                                   period="1d", items=[], revision=0))
        self.assertIn("no-store", snapshot.headers["Cache-Control"])
        items = [self.item, dict(self.item, id="b", color="green", mode="wave", adjust="hfq"),
                 dict(self.item, id="c", start="2026-03-12", end="2026-03-12", mode="both",
                      refs={"red": "a", "green": "deleted"}, reverse=True)]
        self.assertEqual(self.put(items).get_json()["revision"], 1)
        self.assertEqual(self.put(items).get_json()["revision"], 1)
        self.assertEqual(self.put([], revision=0).status_code, 409)
        self.assertEqual(self.put([], user_id=self.other).get_json()["code"], "user")
        self.assertEqual(self.read(period="1w").get_json()["items"], [])
        self.assertEqual(self.read(symbol="600001").get_json()["items"], [])
        self.login.return_value = {"id": self.other}
        self.assertEqual(self.read(user_id=self.owner).get_json()["items"], [])
        self.assertEqual(self.put([], revision=1).status_code, 409)
        self.login.return_value = {"id": self.owner}
        trades.init_db()
        self.assertEqual(self.read().get_json()["items"], items)
        self.assertEqual(trades.get_chart_drawings(self.owner, "600000.SH", "1d"), [])
        self.assertEqual(self.put([], revision=1).get_json()["revision"], 2)
        self.assertEqual(self.put(items, revision=1).get_json()["code"], "revision")
        self.assertEqual(self.read().get_json()["items"], [])

    def test_invalid_requests_and_guard(self):
        for params in ({"symbol": "bad code"}, {"period": []}, {"period": "4h"},
                       {"revision": True}, {"revision": -2}):
            with self.subTest(params=params):
                self.assertEqual(self.put([self.item], **params).status_code, 400)
        for change in ({"id": ""}, {"id": "@missing"}, {"id": "x" * 129},
                       {"start": "2026-09-01"}, {"end": "2026-02-30"}, {"start": None},
                       {"mode": "other"}, {"color": "blue"}, {"adjust": "other"}, {"reverse": 1},
                       {"refs": []}, {"refs": {"red": "a"}}, {"refs": {"blue": "ab"}},
                       {"refs": {"green": None}}):
            with self.subTest(change=change):
                self.assertEqual(self.put([dict(self.item, **change)]).status_code, 400)
        for invalid in ([self.item, self.item], [None], None, {},
                        [dict(self.item, id=str(i)) for i in range(501)],
                        [dict(self.item, text="w" * 951000)]):
            self.assertEqual(self.put(invalid).status_code, 400)
        self.assertEqual(self.client.put(self.url, json={}).status_code, 403)
        self.login.return_value = None
        self.assertEqual(self.read().status_code, 401)
        self.assertEqual(self.put([]).status_code, 401)

    def test_minute_adjust_and_stamps(self):
        minute = dict(self.item, start="2026-04-08 09:35", end="2026-04-08 10:15")
        for row in [self.item, dict(minute, adjust="hfq"), dict(minute, end="2026-04-08 24:00")]:
            self.assertEqual(self.put([row], period="5m").status_code, 400)
        self.assertEqual(self.put([minute], period="5m").status_code, 200)
        self.assertEqual(self.read(period="5m").get_json()["items"], [minute])

    def test_first_writer_wins(self):
        gate = threading.Barrier(2)
        query = {"symbol": "600012.SH", "period": "1d"}

        def write(key):
            client = self.web.test_client()
            client.set_cookie("csrf_token", "test-token")
            gate.wait(timeout=5)
            result = client.put(self.url, headers=self.headers,
                                json=dict(query, user_id=self.owner, revision=0, items=[dict(self.item, id=key)]))
            return result.status_code

        with ThreadPoolExecutor(2) as pool:
            states = list(pool.map(write, "ab"))
        self.assertEqual(sorted(states), [200, 409])
        saved = self.read(**query).get_json()
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["items"][0]["id"], "ab"[states.index(200)])
