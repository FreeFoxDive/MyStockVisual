# -*- coding: utf-8 -*-
"""/api/drawings 画线同步接口测试 (登录 + CSRF + upsert 往返)。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

SAMPLE_DRAWINGS = [
    {
        "id": "dtest1", "type": "trend",
        "points": [{"t": "2026-01-05", "p": 10.5, "off": -3},
                   {"t": "2026-01-08", "p": 11.2, "off": 0}],
        "style": {"color": "#e6a23c", "width": 1, "dash": False},
        "extendRight": True, "createdAt": 1700000000000,
    },
    {
        "id": "dtest2", "type": "hline",
        "points": [{"t": "2026-01-06", "p": 12.0, "off": 0}],
        "style": {"color": "#409eff", "width": 2, "dash": True},
        "extendRight": False, "createdAt": 1700000000001,
    },
]


class DrawingsApiTest(unittest.TestCase):
    SYMBOL = "600000.SH"
    PERIOD = "1d"

    @classmethod
    def setUpClass(cls):
        import security
        import trades
        # 登录与每个用例各自使用一桶令牌。
        cls.enterClassContext(patch.multiple(security, _rate_limit_tokens=float(security.RATE_LIMIT_PER_MIN),
                                             _rate_limit_last_refill=time.time()))
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_drawings.db"
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        if not any(u["username"] == "draw_admin" for u in trades.list_users()):
            trades.create_user("draw_admin", "password123", is_admin=True)
        from app import create_app
        cls.app = create_app()
        cls.client = cls.app.test_client()
        headers = cls._csrf(cls.client)
        r = cls.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "draw_admin", "password": "password123"}),
            content_type="application/json", headers=headers,
        )
        assert r.status_code == 200, r.data

    def setUp(self):
        import security
        self.enterContext(patch.multiple(security, _rate_limit_tokens=float(security.RATE_LIMIT_PER_MIN),
                                         _rate_limit_last_refill=time.time()))

    @classmethod
    def tearDownClass(cls):
        import trades
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    @staticmethod
    def _csrf(client):
        client.get("/login.html")
        headers = {}
        c = client.get_cookie("csrf_token")
        if c is not None:
            headers["X-CSRF-Token"] = c.value if hasattr(c, "value") else str(c)
        return headers

    def test_roundtrip(self):
        # 初始为空
        r = self.client.get(f"/api/drawings?symbol={self.SYMBOL}&period={self.PERIOD}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["drawings"], [])

        # PUT 保存
        r = self.client.put("/api/drawings", data=json.dumps({
            "symbol": self.SYMBOL, "period": self.PERIOD, "drawings": SAMPLE_DRAWINGS,
        }), content_type="application/json", headers=self._csrf(self.client))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["count"], 2)

        # GET 回读一致
        r = self.client.get(f"/api/drawings?symbol={self.SYMBOL}&period={self.PERIOD}")
        data = r.get_json()
        self.assertEqual(len(data["drawings"]), 2)
        self.assertEqual(data["drawings"][0]["id"], "dtest1")
        self.assertEqual(data["drawings"][0]["points"][1]["p"], 11.2)

        # PUT 再次保存 → 整体替换 (upsert)
        r = self.client.put("/api/drawings", data=json.dumps({
            "symbol": self.SYMBOL, "period": self.PERIOD, "drawings": SAMPLE_DRAWINGS[:1],
        }), content_type="application/json", headers=self._csrf(self.client))
        self.assertEqual(r.get_json()["count"], 1)
        r = self.client.get(f"/api/drawings?symbol={self.SYMBOL}&period={self.PERIOD}")
        self.assertEqual(len(r.get_json()["drawings"]), 1)

        # DELETE 清空
        r = self.client.delete(
            f"/api/drawings?symbol={self.SYMBOL}&period={self.PERIOD}",
            headers=self._csrf(self.client))
        self.assertEqual(r.status_code, 200)
        r = self.client.get(f"/api/drawings?symbol={self.SYMBOL}&period={self.PERIOD}")
        self.assertEqual(r.get_json()["drawings"], [])

    def test_rect_kind_roundtrip(self):
        symbol = "600002.SH"
        url = f"/api/drawings?symbol={symbol}&period=1d"
        legacy = {**SAMPLE_DRAWINGS[0], "type": "rect"}
        center = {**legacy, "id": "center", "rectKind": "zhongshu"}
        normal = {**legacy, "id": "normal", "rectKind": "normal"}
        payload = {"symbol": symbol, "period": "1d", "drawings": [legacy, center, normal]}
        response = self.client.put("/api/drawings", json=payload, headers=self._csrf(self.client))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(url).get_json()["drawings"], payload["drawings"])

    def test_period_isolated(self):
        self.client.put("/api/drawings", data=json.dumps({
            "symbol": self.SYMBOL, "period": "1w", "drawings": SAMPLE_DRAWINGS,
        }), content_type="application/json", headers=self._csrf(self.client))
        r = self.client.get(f"/api/drawings?symbol={self.SYMBOL}&period=1w")
        self.assertEqual(len(r.get_json()["drawings"]), 2)
        r = self.client.get(f"/api/drawings?symbol={self.SYMBOL}&period=1d")
        self.assertEqual(r.get_json()["drawings"], [])
        self.client.delete(f"/api/drawings?symbol={self.SYMBOL}&period=1w",
                           headers=self._csrf(self.client))

    def test_pending_save_from_other_account_returns_conflict(self):
        import trades
        symbol = "600001.SH"
        url = f"/api/drawings?symbol={symbol}&period=1d"
        owner = self.client.get(url).get_json()["user_id"]
        other = trades.create_user("draw_other", "password456")
        client = self.app.test_client()
        client.set_cookie("session", trades.create_session(other)[0])
        headers = self._csrf(client)
        payload = {"symbol": symbol, "period": "1d", "drawings": SAMPLE_DRAWINGS[:1], "user_id": other}
        self.assertEqual(client.put("/api/drawings", json=payload, headers=headers).status_code, 200)
        payload.update(user_id=owner, drawings=SAMPLE_DRAWINGS)
        self.assertEqual(client.put("/api/drawings", json=payload, headers=headers).status_code, 409)
        self.assertEqual(client.get(url).get_json()["drawings"], SAMPLE_DRAWINGS[:1])
        self.assertEqual(self.client.get(url).get_json()["drawings"], [])

    def test_validation(self):
        # drawings 非对象数组
        r = self.client.put("/api/drawings", data=json.dumps({
            "symbol": self.SYMBOL, "period": "1d", "drawings": ["x"],
        }), content_type="application/json", headers=self._csrf(self.client))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.get("/api/drawings?symbol=x").status_code, 400)
        self.assertEqual(self.client.put("/api/drawings", json={"drawings": []},
                                         headers=self._csrf(self.client)).status_code, 400)
        r = self.client.put("/api/drawings", data="not json", content_type="application/json",
                            headers=self._csrf(self.client))
        self.assertEqual(r.status_code, 400)

    def test_drawing_conflicts_do_not_return_exception_details(self):
        import trades

        url = "/api/drawings"
        scope = {"symbol": "600008.SH", "period": "5m"}
        state = self.client.get(url, query_string=scope).get_json()
        headers = self._csrf(self.client)
        with patch.object(trades, "update_chart_drawings", side_effect=trades.DrawingConflict("internal-db-path")):
            responses = [
                self.client.put(url, json={**scope, "drawings": []}, headers=headers),
                self.client.delete(url, query_string=scope, headers=headers),
            ]
        for response in responses:
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json(), {"error": "画线已在其他页面更新，请重新加载", "code": "revision"})

        drill = {"symbol": scope["symbol"], "source_period": scope["period"],
                 "user_id": state["user_id"], "revision": state["revision"],
                 "drawing_id": "poly", "start_id": "a", "end_id": "b"}
        interval = {"first": "2026-10-08 10:01", "last": "2026-10-08 10:05", "high": 12,
                    "low": 9, "direction": 1, "segment_number": 1}
        with patch.object(trades, "get_drawing_drill", side_effect=trades.DrawingConflict("internal-db-path")), \
             patch.object(trades, "save_drawing_drill", side_effect=trades.DrawingConflict("internal-db-path")):
            responses = [
                self.client.get(url + "/drill", query_string=drill),
                self.client.post(url + "/drill", json={**drill, **interval}, headers=headers),
            ]
        for response in responses:
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json(), {"error": "画线关联已变更，请重新加载画线后再下钻"})

    def test_drill_reuses_edited_rectangle_and_restores_it_after_parent_undo(self):
        symbol = "600004.SH"
        headers = self._csrf(self.client)
        first, last = "2026-10-08 10:00", "2026-10-12 15:00"
        a = {"nodeId": "a", "t": "2026-10-08", "p": 10}
        b = {"nodeId": "b", "t": "2026-10-12", "p": 12}
        c = {"nodeId": "c", "t": "2026-10-13", "p": 13}
        parent = {"type": "poly", "id": "parent", "points": [a, b, c]}
        shared = {**parent, "id": "other", "points": [a, b]}
        manual = {"type": "rect", "rectKind": "zhongshu", "id": "manual",
                  "points": [{"t": last, "p": 12}, {"t": "2026-10-13 15:00", "p": 9}]}

        def read(period):
            return self.client.get(f"/api/drawings?symbol={symbol}&period={period}").get_json()

        def write(period, drawings, revision=None, expected=200):
            if revision is None:
                revision = read(period)["revision"]
            response = self.client.put("/api/drawings", headers=headers, json={
                "symbol": symbol, "period": period, "drawings": drawings, "revision": revision,
            })
            self.assertEqual(response.status_code, expected, response.get_json())

        write("1d", [parent, shared])
        write("30m", [manual])

        def params(drawing_id="parent", start_id="a", end_id="b"):
            state = read("1d")
            return {"symbol": symbol, "source_period": "1d", "user_id": state["user_id"],
                    "revision": state["revision"], "drawing_id": drawing_id,
                    "start_id": start_id, "end_id": end_id}

        def bind(body, start=first, end=last):
            response = self.client.post("/api/drawings/drill", headers=headers, json={
                **body, "first": start, "last": end, "high": 14, "low": 8, "direction": 1, "segment_number": 1,
            })
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()

        main = bind(params())["rectangle"]
        self.assertEqual(bind(params("other"))["rectangle"]["id"], main["id"])
        self.assertEqual(bind(params(start_id="b", end_id="c"), last, "2026-10-13 15:00"),
                         {"rectangle": manual, "created": False})
        moved = {**main, "rectKind": "zhongshu", "text": "调整后的标题", "style": {"color": "#409eff"},
                 "points": [{"t": "2026-10-14 10:00", "p": 17}, {"t": "2026-10-14 15:00", "p": 12}]}
        write("30m", [manual, moved])
        moved_parent = {**parent, "points": [{**a, "t": "2026-10-09", "p": 11, "subBar": 0.25}, b, c]}
        write("1d", [moved_parent, shared])

        child_url = f"/api/drawings?symbol={symbol}&period=30m"
        child_before_split = self.client.get(child_url)
        owner_id = child_before_split.get_json()["user_id"]
        self.assertEqual(child_before_split.get_json()["source_rectangles"], [main["id"]])

        def read_source(rectangle_id=main["id"], **overrides):
            query = {"symbol": symbol, "period": "30m", "rectangle_id": rectangle_id,
                     "user_id": owner_id}
            return self.client.get("/api/drawings/source", query_string={**query, **overrides})

        def assert_original_source():
            response = read_source()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"period": "1d", "revision": read("1d")["revision"],
                "drawing_id": "parent", "start_id": "a", "end_id": "b", "points": moved_parent["points"][:2]})

        assert_original_source()
        self.assertEqual(read_source(manual["id"]).status_code, 404)
        self.assertEqual(read_source(user_id=-1).status_code, 409)
        self.assertEqual(read_source(symbol="600099.SH").status_code, 404)
        url = "/api/drawings/drill"
        self.assertEqual(self.client.get(url, query_string=params()).get_json()["rectangle"], moved)
        self.assertEqual(bind({**params(), "existing_id": moved["id"]})["rectangle"], moved)
        self.assertEqual(self.client.get(url, query_string={**params(), "user_id": -1}).status_code, 409)
        self.assertEqual(self.client.get(url, query_string={**params(), "symbol": "600099.SH"}).status_code, 409)

        split = {**moved_parent, "points": [moved_parent["points"][0], {**a, "nodeId": "inserted"}, b, c]}
        write("1d", [split, shared])
        child_after_split = self.client.get(child_url, headers={"If-None-Match": child_before_split.headers["ETag"]})
        self.assertEqual(child_after_split.status_code, 200)
        child_data = child_after_split.get_json()
        self.assertEqual(child_data["revision"], child_before_split.get_json()["revision"])
        self.assertEqual(child_data["drawings"], [manual, moved])
        self.assertEqual(child_data["source_rectangles"], [])
        self.assertEqual(read_source().status_code, 404)  # Only the secondary link is active.
        stale = read("30m")["revision"]
        write("1d", [split])
        self.assertEqual(read("30m")["drawings"], [manual])
        write("30m", [manual, moved], stale, expected=409)
        stale_legacy = self.client.put("/api/drawings", headers=headers, json={
            "symbol": symbol, "period": "30m", "drawings": [manual, moved],
        })
        self.assertEqual(stale_legacy.status_code, 409)
        write("1d", [moved_parent])
        self.assertEqual(read("30m")["drawings"], [manual, moved])
        self.assertEqual(read("30m")["source_rectangles"], [main["id"]])
        assert_original_source()

        response = self.client.delete("/api/drawings", headers=headers, query_string={
            "symbol": symbol, "period": "1d", "revision": read("1d")["revision"],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read("30m")["drawings"], [manual])
        write("1d", [moved_parent])
        self.assertEqual(read("30m")["drawings"], [manual, moved])
        write("30m", [manual])
        self.assertIsNone(self.client.get(url, query_string=params()).get_json()["rectangle"])
        # Undo a saved deletion of an edited automatic rectangle and a moved manual rectangle.
        moved_manual = {**manual, "points": [{**manual["points"][0], "t": "2026-10-14 15:00"}, manual["points"][1]]}
        write("30m", [moved_manual])
        write("30m", [])
        manual_segment = params(start_id="b", end_id="c")
        self.assertIsNone(self.client.get(url, query_string=manual_segment).get_json()["rectangle"])
        write("30m", [moved_manual, moved])
        for source, rectangle in ((params(), moved), (manual_segment, moved_manual)):
            self.assertEqual(self.client.get(url, query_string=source).get_json()["rectangle"], rectangle)
            self.assertEqual(bind(source), {"rectangle": rectangle, "created": False})
        self.assertEqual(read("30m")["drawings"], [moved_manual, moved])

        # A new drill while the rectangle remains deleted can bind a replacement.
        write("30m", [moved_manual])
        replacement = bind(params())
        self.assertTrue(replacement["created"])
        self.assertNotEqual(replacement["rectangle"]["id"], moved["id"])
        self.assertEqual(bind(params())["rectangle"], replacement["rectangle"])
        write("30m", [moved_manual, moved, replacement["rectangle"]])
        self.assertEqual(read_source().status_code, 404)  # Old metadata cannot claim a replacement's link.

    def test_five_minute_drill_links_one_minute_rectangles(self):
        symbol = "600007.SH"
        headers = self._csrf(self.client)
        parent = {"type": "poly", "id": "parent-5m", "points": [
            {"nodeId": "a", "t": "2026-10-08 10:05", "p": 10},
            {"nodeId": "b", "t": "2026-10-08 10:10", "p": 12},
            {"nodeId": "c", "t": "2026-10-08 10:20", "p": 9},
        ]}
        manual = {"type": "rect", "id": "manual-1m", "rectKind": "zhongshu", "points": [
            {"t": "2026-10-08 10:06", "p": 12}, {"t": "2026-10-08 10:20", "p": 9},
        ]}

        def read(period):
            return self.client.get("/api/drawings", query_string={"symbol": symbol, "period": period}).get_json()

        def write(period, drawings):
            response = self.client.put("/api/drawings", headers=headers, json={
                **read(period), "drawings": drawings,
            })
            self.assertEqual(response.status_code, 200, response.get_json())

        def params(start_id, end_id):
            state = read("5m")
            return {"symbol": symbol, "source_period": "5m", "user_id": state["user_id"],
                    "revision": state["revision"], "drawing_id": parent["id"],
                    "start_id": start_id, "end_id": end_id}

        def bind(source, first, last, direction, number):
            response = self.client.post("/api/drawings/drill", headers=headers, json={
                **source, "first": first, "last": last, "high": 13, "low": 8,
                "direction": direction, "segment_number": number,
            })
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()

        write("5m", [parent])
        write("1m", [manual])
        self.assertEqual(bind(params("b", "c"), "2026-10-08 10:06", "2026-10-08 10:20", -1, 2),
                         {"rectangle": manual, "created": False})
        first = bind(params("a", "b"), "2026-10-08 10:01", "2026-10-08 10:10", 1, 1)
        self.assertTrue(first["created"])
        auto = first["rectangle"]
        self.assertEqual(auto["text"], "5 分钟 第 1 段")
        self.assertEqual(auto["sourceDrawingId"], parent["id"])

        moved = {**auto, "points": [{"t": "2026-10-08 10:03", "p": 14}, {"t": "2026-10-08 10:12", "p": 9}]}
        write("1m", [manual, moved])
        response = self.client.get("/api/drawings/drill", query_string=params("a", "b"))
        self.assertEqual(response.get_json(), {"rectangle": moved})
        self.assertEqual(bind({**params("a", "b"), "existing_id": auto["id"]},
                              "2026-10-08 10:03", "2026-10-08 10:12", 0, 1),
                         {"rectangle": moved, "created": False})
        write("5m", [{**parent, "points": parent["points"][1:]}])
        self.assertEqual(read("1m")["drawings"], [manual])
        write("5m", [parent])
        self.assertEqual(read("1m")["drawings"], [manual, moved])

    def test_month_drill_reuses_existing_weekly_rectangle_with_an_older_date(self):
        import trades

        symbol = "600007.SH"
        snapshot = self.client.get(f"/api/drawings?symbol={symbol}&period=1M").get_json()
        uid = snapshot["user_id"]
        parent = {"type": "poly", "id": "monthly", "points": [
            {"nodeId": "a", "t": "2026-11-30", "p": 10}, {"nodeId": "b", "t": "2026-12-02", "p": 12},
        ]}
        rectangle = {"type": "rect", "rectKind": "zhongshu", "id": "weekly", "points": [
            {"t": "2026-11-06", "p": 13}, {"t": "2026-12-01", "p": 9},
        ]}
        trades.save_chart_drawings(uid, symbol, "1M", [parent])
        trades.save_chart_drawings(uid, symbol, "1w", [rectangle])
        _, revision = trades.get_chart_drawing_snapshot(uid, symbol, "1M")
        response = self.client.post("/api/drawings/drill", headers=self._csrf(self.client), json={
            "symbol": symbol, "source_period": "1M", "user_id": uid, "revision": revision,
            "drawing_id": "monthly", "start_id": "a", "end_id": "b", "first": "2026-11-06", "last": "2026-12-02",
            "high": 14, "low": 8, "direction": 1, "segment_number": 1,
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json(), {"rectangle": rectangle, "created": False})
        self.assertEqual(trades.get_chart_drawings(uid, symbol, "1w"), [rectangle])

    def test_concurrent_drill_and_legacy_rectangles(self):
        import trades
        uid = self.client.get("/api/drawings?symbol=600005.SH&period=1d").get_json()["user_id"]
        period, child = "1d", "30m"
        symbol = "600005.SH"
        a, b = "2026-10-08", "2026-10-12"
        parent = {"type": "poly", "id": "old", "points": [{"t": a, "p": 10}, {"t": b, "p": 20}]}
        trades.save_chart_drawings(uid, symbol, period, [parent])
        _, revision = trades.get_chart_drawing_snapshot(uid, symbol, period)
        key = ("old", "legacy-0", "legacy-1")
        first, last = a + " 10:00", b + " 15:00"

        def drill(_):
            return trades.save_drawing_drill(uid, symbol, period, key, revision, first, last, 13, 9, 1, None,
                                            segment_number=1)

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(drill, range(6)))
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len({rectangle["id"] for rectangle, _ in results}), 1)

        legacy_symbol = "600006.SH"
        trades.save_chart_drawings(uid, legacy_symbol, period, [parent])
        _, legacy_revision = trades.get_chart_drawing_snapshot(uid, legacy_symbol, period)
        moved = {"id": "moved", "type": "rect", "rectKind": "zhongshu", "coverBars": True,
                 "sourceDrawingId": "old", "sourceSegmentKey": json.dumps([a, 10, b, 20]),
                 "points": [{"t": "2026-10-15 10:00", "p": 13}, {"t": "2026-10-15 15:00", "p": 9}]}
        ambiguous = {**moved, "id": "unknown", "sourceSegmentKey": None}
        trades.save_chart_drawings(uid, legacy_symbol, child, [moved, ambiguous])
        source = trades.get_drawing_source(uid, legacy_symbol, child, moved["id"])
        self.assertEqual((source["drawing_id"], source["start_id"], source["end_id"]), key)
        self.assertIsNone(trades.get_drawing_source(uid, legacy_symbol, child, ambiguous["id"]))
        self.assertEqual(trades.get_chart_drawing_view(uid, legacy_symbol, child)[2], [moved["id"]])
        self.assertEqual(trades.get_drawing_drill(uid, legacy_symbol, period, key, legacy_revision), moved)
        # 未再次下钻的旧关联也随父线删除。
        trades.delete_chart_drawings(uid, legacy_symbol, period)
        self.assertEqual(trades.get_chart_drawings(uid, legacy_symbol, child), [ambiguous])

        fresh_symbol = "600007.SH"
        trades.save_chart_drawings(uid, fresh_symbol, period, [parent])
        trades.save_chart_drawings(uid, fresh_symbol, child, [moved])
        _, fresh_revision = trades.get_chart_drawing_snapshot(uid, fresh_symbol, period)
        prepended = {**parent, "points": [{"t": "2026-10-07", "p": 11}, *parent["points"]]}
        payload = {"symbol": fresh_symbol, "period": period, "drawings": [prepended]}
        headers = self._csrf(self.client)
        old_save = self.client.put("/api/drawings", json=payload, headers=headers)
        self.assertEqual(old_save.status_code, 409)
        self.assertEqual(trades.get_chart_drawings(uid, fresh_symbol, period), [parent])
        prepended["points"] = [{**point, "nodeId": node_id} for point, node_id in
                               zip(prepended["points"], ("new-node", "legacy-0", "legacy-1"))]
        modern_save = self.client.put("/api/drawings", json={**payload, "revision": fresh_revision}, headers=headers)
        self.assertEqual(modern_save.status_code, 200)
        new_revision = modern_save.get_json()["revision"]
        self.assertEqual(trades.get_drawing_drill(uid, fresh_symbol, period, key, new_revision), moved)
        self.assertIsNone(trades.get_drawing_drill(uid, fresh_symbol, period, ("old", "new-node", "legacy-0"), new_revision))

    def test_unauthorized_401(self):
        # app 层 before_request: 未登录 GET /api/* 返回 401
        anon = self.app.test_client()
        r = anon.get(f"/api/drawings?symbol={self.SYMBOL}&period=1d")
        self.assertEqual(r.status_code, 401)

    def test_csrf_required(self):
        # 变更方法缺 CSRF 头 → 403
        client = self.app.test_client()
        client.post("/api/auth/login",
                    data=json.dumps({"username": "draw_admin", "password": "password123"}),
                    content_type="application/json")
        r = client.put("/api/drawings", data=json.dumps({
            "symbol": self.SYMBOL, "period": "1d", "drawings": [],
        }), content_type="application/json")
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
