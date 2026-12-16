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
from contextlib import closing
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
        cls.enterClassContext(patch.dict(os.environ, ERROR_NOTIFY_DISABLED="1"))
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
        client.get("/login.html").close()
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
        write("1d", [split])
        self.assertEqual(read("30m"), child_data)  # 失去次关联仍保留自定义标题，不改子周期版本。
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
        self.assertEqual(read("30m")["drawings"], [manual, moved])
        self.assertEqual(read_source().status_code, 404)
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

    def test_parent_edits_renumber_surviving_segments_and_keep_missing_primary(self):
        import trades

        symbol = "600009.SH"
        headers = self._csrf(self.client)
        url = "/api/drawings"

        def read(period):
            return self.client.get(url, query_string={"symbol": symbol, "period": period}).get_json()

        def write(*drawings):
            response = self.client.put(url, headers=headers, json={**read("1d"), "drawings": drawings})
            self.assertEqual(response.status_code, 200, response.get_json())

        def bind(line, a, b):
            parent = read("1d")
            body = {"symbol": symbol, "source_period": "1d", "user_id": parent["user_id"],
                    "revision": parent["revision"], "drawing_id": line["id"],
                    "start_id": a["nodeId"], "end_id": b["nodeId"],
                    "first": a["t"] + " 10:00", "last": b["t"] + " 15:00",
                    "high": 19, "low": 8, "direction": 1, "segment_number": 99}
            response = self.client.post(url + "/drill", headers=headers, json=body)
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()["rectangle"]

        z, a, b, c = [{"t": f"2026-10-{i:02d}", "p": i, "nodeId": node}
                      for i, node in enumerate("zabc", 12)]
        line = {"type": "poly", "id": "main", "points": [a, b, c]}
        other = {**line, "id": "shared", "points": [a, b]}
        write(line, other)
        first, second = bind(line, a, b), bind(line, b, c)
        self.assertEqual(bind(other, a, b), first)
        self.assertEqual([first["text"], second["text"]], ["日K 第 1 段", "日K 第 2 段"])
        # 从尾端向更早日期续画，再拖动原折点。原来的两条关联及矩形范围都要留在原位。
        write({**line, "points": [a, b, c, z]}, other)
        self.assertEqual(read("30m")["drawings"], [
            {**first, "text": "日K 第 2 段"}, {**second, "text": "日K 第 3 段"}])
        write({**line, "points": [a, b, {**c, "t": z["t"]}]}, other)
        self.assertEqual(read("30m")["drawings"], [
            {**first, "text": "日K 第 2 段"}, {**second, "text": "日K 第 1 段"}])
        write(line, other)
        stale = read("30m")
        prepended = {**line, "points": [z, a, b, c]}
        write(prepended, other)
        updated = read("30m")
        self.assertEqual(updated["revision"], stale["revision"] + 1)
        self.assertEqual(updated["drawings"], [{**first, "text": "日K 第 2 段"}, {**second, "text": "日K 第 3 段"}])
        self.assertEqual(self.client.put(url, headers=headers, json=stale).status_code, 409)

        middle = {**a, "nodeId": "middle", "subBar": 0.5}
        split = {**line, "points": [z, a, middle, b, c]}
        write(split, other)
        missing = {**first, "text": "原日K 第 2 段不存在"}
        child = read("30m")
        self.assertEqual(child["drawings"], [missing, {**second, "text": "日K 第 4 段"}])
        self.assertEqual(child["source_rectangles"], [second["id"]])
        self.assertEqual(bind(other, a, b), missing)  # 次关联仍然可下钻，但不能取代原始来源。
        write(split, other)
        self.assertEqual(read("30m"), child)
        new = bind(split, middle, b)
        self.assertNotEqual(new["id"], first["id"])  # 同区间的新段不能接管原框。
        self.assertEqual(new["text"], "日K 第 3 段")

        write()
        stored = trades.get_chart_drawings(child["user_id"], symbol, "30m")
        self.assertEqual(stored, [missing, {**second, "text": "原日K 第 4 段不存在"},
                                  {**new, "text": "原日K 第 3 段不存在"}])
        write(prepended, other)
        restored = read("30m")
        self.assertEqual(restored["drawings"][:2], updated["drawings"])
        self.assertEqual(restored["drawings"][2], stored[2])
        self.assertEqual(restored["source_rectangles"], sorted([first["id"], second["id"]]))

    def test_segment_numbering_uses_chronological_bounds_and_stable_ties(self):
        import trades

        def numbers(period, points):
            line = {"type": "poly", "id": "main", "points": points}
            segments = trades._poly_segments([line])
            ranks = trades._poly_segment_numbers(segments, period)
            return [ranks[key] for key in segments]

        a, b, c = [{"t": f"2026-10-{i}"} for i in (12, 13, 14)]
        self.assertEqual(numbers("1d", [c, a, b, a, c]), [3, 1, 2, 4])
        self.assertEqual(numbers("1d", [{**a, "subBar": 0.75}, a, {**a, "subBar": 0.5}]), [2, 1])
        self.assertEqual(numbers("1d", [{"off": 2}, a, {"off": 1}, b]), [2, 1, 3])
        self.assertEqual(numbers("1w", [c, a, b]), [1, 2])
        self.assertEqual(numbers("1M", [c, a, b]), [1, 2])

    def test_full_child_survives_missing_titles_renumbering_and_resave(self):
        import trades

        url = "/api/drawings"
        headers = self._csrf(self.client)

        def read(period):
            return self.client.get(url, query_string={"symbol": symbol, "period": period}).get_json()

        def write(state, expected=200):
            response = self.client.put(url, headers=headers, json=state)
            self.assertEqual(response.status_code, expected, response.get_json())

        for symbol, old_number in (("600011.SH", 9), ("600012.SH", 10)):
            with self.subTest(old_number=old_number):
                # 第二个用例模拟旧版实际第 10 段，但库中仍为第 9 段。
                points = [{"t": f"2026-10-{i:02}", "p": i, "nodeId": str(i)} for i in range(1, 12)]
                line = {"id": "line", "type": "poly", "points": points[-old_number - 1:]}
                write({**read("1d"), "drawings": [line]})
                parent = read("1d")
                uid = parent["user_id"]
                rect, _ = trades.save_drawing_drill(uid, symbol, "1d", ("line", "10", "11"), parent["revision"],
                                                    "2026-10-10 10:00", "2026-10-11 15:00", 13, 9, 1, None,
                                                    segment_number=old_number)
                rect["text"] = "日K 第 9 段"
                label = {"type": "text", "id": "notes", "points": [points[-1]], "text": ""}
                payload = json.dumps([rect, label], ensure_ascii=False, separators=(",", ":")).encode()
                label["text"] = "x" * (512 * 1024 - len(payload))
                write({**read("30m"), "drawings": [rect, label]})
                child = read("30m")
                self.assertEqual(child["drawings"][0]["text"], f"日K 第 {old_number} 段")
                response = self.client.delete(url, headers=headers, query_string={
                    "symbol": symbol, "period": "1d", "revision": parent["revision"],
                })
                self.assertEqual(response.status_code, 200, response.get_json())
                missing = read("30m")
                self.assertEqual(missing["revision"], child["revision"] + 1)
                self.assertEqual(missing["source_rectangles"], [])
                self.assertEqual(missing["drawings"][0]["text"], f"原日K 第 {old_number} 段不存在")
                write(child, 409)
                # 修改用户数据，字节数不变，保存后撤销父线删除并续画到第 10 段。
                missing["drawings"][1]["text"] = "y" + label["text"][1:]
                write(missing)
                write({**read("1d"), "drawings": [{**line, "points": points}]})
                restored = read("30m")
                self.assertEqual(restored["revision"], missing["revision"] + 2)
                self.assertEqual(restored["source_rectangles"], [rect["id"]])
                self.assertEqual(restored["drawings"], [{**rect, "text": "日K 第 10 段"}, missing["drawings"][1]])
                write(restored)

                # 普通内容多 1 字节、伪造的同名框或超长段号均不能借机突破原限额。
                saved = read("30m")
                auto, note = saved["drawings"]
                write({**saved, "drawings": [auto, {**note, "text": note["text"] + "x"}]}, 400)
                write({**saved, "drawings": [{**auto, "id": "x" + auto["id"][1:]}, note]}, 400)
                write({**saved, "drawings": [{**auto, "text": "日K 第 44 段"}, note]}, 400)
                write({**saved, "drawings": [{**auto, "text": "日K 第 " + "1" * 100 + " 段"}, note]}, 400)
                self.assertEqual(read("30m"), saved)

                # 子周期自己删除、撤销原框时，库中尚有主关联，但已没有矩形正文可比较。
                for active in (True, False):
                    if not active:
                        write({**read("1d"), "drawings": []})
                    before = read("30m")
                    write({**before, "drawings": [note]})
                    write({**before, "revision": read("30m")["revision"]})
                    self.assertEqual(read("30m")["drawings"], before["drawings"])

    def test_old_titles_are_corrected_on_read_and_only_legacy_parked_frames_are_restored(self):
        import trades

        symbol = "600010.SH"
        url = f"/api/drawings?symbol={symbol}&period=30m"
        uid = self.client.get(url).get_json()["user_id"]
        points = [{"t": f"2026-10-{i}", "p": i} for i in (12, 13, 14)]
        parent = {"id": "p", "type": "poly", "points": points}
        key = ("p", "legacy-1", "legacy-2")
        revision = trades.update_chart_drawings(uid, symbol, "1d", [parent])
        rectangle, _ = trades.save_drawing_drill(uid, symbol, "1d", key, revision,
                                                 "2026-10-13 10:00", "2026-10-14 15:00", 17, 9, 1, None,
                                                 segment_number=2)
        # 模拟旧页面首端续画后尚未再次下钻，库内段号过期。
        stale = {**rectangle, "text": "日K 第 1 段"}
        with closing(trades.get_conn()) as conn:
            old_version = trades._write_drawings(conn, (uid, symbol, "30m"), [stale], True)
            conn.commit()
        state = self.client.get(url).get_json()
        self.assertEqual(state["drawings"], [rectangle])
        self.assertEqual(trades.get_drawing_drill(uid, symbol, "1d", key, revision), rectangle)
        self.assertEqual(trades.get_chart_drawing_snapshot(uid, symbol, "30m"), ([stale], old_version))
        trades.delete_chart_drawings(uid, symbol, "1d")
        self.assertEqual(trades.get_chart_drawings(uid, symbol, "30m"),
                         [{**rectangle, "text": "原日K 第 2 段不存在"}])

        # 旧版级联删除产生的是 [顺序, 自动框] 快照。只在关联恢复时回填一次。
        trades.save_chart_drawings(uid, symbol, "30m", [])
        with closing(trades.get_conn()) as conn:
            conn.execute("UPDATE chart_drawing_links SET parked=? WHERE user_id=? AND symbol=?",
                         (json.dumps([0, stale]), uid, symbol))
            conn.commit()
        self.assertEqual(self.client.get(url).get_json()["drawings"], [])
        trades.save_chart_drawings(uid, symbol, "1d", [parent])
        self.assertEqual(trades.get_chart_drawings(uid, symbol, "30m"), [rectangle])
        trades.delete_chart_drawings(uid, symbol, "30m")
        trades.delete_chart_drawings(uid, symbol, "1d")
        trades.save_chart_drawings(uid, symbol, "1d", [parent])
        self.assertEqual(trades.get_chart_drawings(uid, symbol, "30m"), [])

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
        self.assertEqual(read("1m")["drawings"], [manual, {**moved, "text": "原5 分钟 第 1 段不存在"}])
        self.assertEqual(read("1m")["source_rectangles"], [])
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
        # 旧版没有标题的手调框保留原样。父线删除后不再提供返回入口。
        trades.delete_chart_drawings(uid, legacy_symbol, period)
        self.assertEqual(trades.get_chart_drawings(uid, legacy_symbol, child), [moved, ambiguous])
        self.assertEqual(trades.get_chart_drawing_view(uid, legacy_symbol, child)[2], [])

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
