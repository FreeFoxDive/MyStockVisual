"""缠论独立存储、真实分钟预判和新增的下钻周期。全程使用临时库和模拟行情。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app
import market
import trades
from api import chan, kline


def frame(stamps):
    return pd.DataFrame(dict(open=10., high=13., low=9., close=11., volume=500., amount=5500.),
                        index=pd.DatetimeIndex(stamps))


class ChanApiTest(unittest.TestCase):
    symbol = "600000.SH"
    url = "/api/chan-lines"
    query = {"symbol": symbol, "period": "1d"}

    @classmethod
    def setUpClass(cls):
        cls.temp = cls.enterClassContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        cls.enterClassContext(patch.object(trades, "_db_path", Path(cls.temp) / "chan.db"))
        trades.init_db()
        trades.create_user("chan_user_1", "password123")
        trades.create_user("chan_user_2", "password123")
        cls.u1, cls.u2 = sorted(u["id"] for u in trades.list_users() if u["username"].startswith("chan_user_"))
        cls.web = app.create_app()

    def setUp(self):
        self.client = self.web.test_client()
        self.user = self.enterContext(patch.object(app, "current_user_from_request", return_value={"id": self.u1}))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        self.client.set_cookie("csrf_token", "test-token")
        self.headers = {"X-CSRF-Token": "test-token"}
        self.sdk = self.enterContext(patch.object(market, "get_af"))
        self.enterContext(patch.object(market, "_is_index_symbol", return_value=False))
        self.enterContext(patch.object(kline, "_instrument_is_index", return_value=False))
        self.enterContext(patch.object(kline, "_is_etf", return_value=False))
        self.enterContext(patch.object(kline, "fetch_af_history", side_effect=AssertionError("不能拉取真实历史")))
        self.line = dict(id="a", start="2026-03-09", adjust="hfq", rule="new", version=1)

    def read(self, **query):
        return self.client.get(self.url, query_string={**self.query, **query}).get_json()

    def put(self, lines, revision, **params):
        return self.client.put(self.url, json={**self.query, "user_id": self.u1, "revision": revision,
                                              "lines": lines, **params}, headers=self.headers)

    def put_style(self, values, revision):
        return self.client.put(self.url + "/preferences", json={
            "user_id": self.u1, "revision": revision, "preferences": values,
        }, headers=self.headers)

    def test_style_scope_revision_and_per_line_overrides(self):
        key = "600180.SH"
        line = dict(self.line, overrides={"fractals": False, "width": 2, "level-1": False})
        self.assertEqual(self.put([line], 0, symbol=key).status_code, 200)
        before = self.read(symbol=key)
        rev = before["style"]["revision"]
        values = {"fractals": False, "level-2": True, "color": "#9870dd", "width": 1}
        self.assertEqual(self.put_style(values, rev).get_json()["revision"], rev + 1)
        # 同一请求的重试不会增加版本；另一页面的迟到提交不得修改配置。
        self.assertEqual(self.put_style(values, rev).get_json()["revision"], rev + 1)
        self.assertEqual(self.put_style({"pens": False}, rev).status_code, 409)
        stored = self.read(symbol=key)
        self.assertEqual(stored["style"], {"preferences": values, "revision": rev + 1})
        self.assertEqual(stored["style"], self.read(period="5m", symbol="600000.SH")["style"])
        self.assertEqual((stored["lines"], stored["revision"]), ([line], before["revision"]))
        self.user.return_value = {"id": self.u2}
        self.assertNotEqual(self.read()["style"]["preferences"], values)
        self.assertEqual(self.put_style(values, rev).status_code, 409)
        self.user.return_value = None
        self.assertEqual(self.client.get(self.url + "/preferences").status_code, 401)

    def test_reject_invalid_style_and_line_overrides(self):
        style = self.read()["style"]
        for values in (None, [], {"width": True}, {"width": 3}, {"color": "#00z1ff"},
                       {"rule": True}, {"merged": 1}, {"level-0": True}, {"level-2": "yes"},
                       {"hidden": True}, {"snapshot": {}}, {"color": "url(javascript:1)"}):
            with self.subTest(values=values):
                self.assertEqual(self.put_style(values, style["revision"]).status_code, 400)
                self.assertEqual(self.put([dict(self.line, overrides=values)], 0, symbol="600181.SH").status_code,
                                 400)
        self.assertEqual(self.put_style({}, False).status_code, 400)
        self.assertEqual(self.client.put(self.url + "/preferences", json={}).status_code, 403)
        self.assertEqual(self.read()["style"], style)
        self.assertEqual(self.read(symbol="600181.SH")["lines"], [])

    def test_box_styles_round_trip_by_period_and_belong_to_one_line(self):
        symbol = "600182.SH"
        for period, slots in [
            ("1d", "2026-03-09|2026-03-10|2026-03-11"),
            ("1w", "2026-03-09|2026-03-16|2026-03-23"),
            ("1M", "2026-03|2026-04|2026-05"),
            ("5m", "2026-03-09 09:35|2026-03-09 10:15|2026-03-09 10:55"),
        ]:
            scope = dict(symbol=symbol, period=period)
            boxes = {"new|1|" + slots: {"hidden": True}, "new|0|" + slots: {"color": "#ffC210"},
                     "old|2|" + slots: {"hidden": True, "color": "#3489c2"}}
            line = dict(self.line, adjust="forward", start="2026-03-09 09:35" if period == "5m" else self.line["start"])
            lines = [dict(line, boxes=boxes), dict(line, id="b")]
            self.assertEqual(self.put(lines, 0, **scope).status_code, 200)
            self.assertEqual(self.read(**scope)["lines"], lines)
        self.assertEqual(self.put_style({"boxes": boxes}, self.read()["style"]["revision"]).status_code, 400)

    def test_reject_invalid_box_keys_and_values(self):
        key = "new|1|2026-03-09|2026-03-10|2026-03-11"
        scope = dict(symbol="600183.SH")
        for boxes in (None, [], {"__proto__": {"hidden": True}}, {key: {}}, {key: {"hidden": 1}},
                      {key: {"hidden": False}}, {key: {"color": "#fff"}}, {key: {"color": "url(#123)"}},
                      {key: {"extra": True}}, {key.replace("new", "rule"): {"hidden": True}},
                      {key.replace("|1|", "|-1|"): {"hidden": True}}, {key.replace("-10", "-09"): {"hidden": True}},
                      {key.replace("03-10", "03-99"): {"hidden": True}}):
            with self.subTest(boxes=boxes):
                result = self.put([dict(self.line, boxes=boxes)], 0, **scope)
                self.assertEqual(result.status_code, 400)
        self.assertEqual(self.read(**scope)["lines"], [])

    def test_concurrent_preferences_writers(self):
        version = self.read()["style"]["revision"]
        gate = threading.Barrier(2)

        def submit(hidden):
            gate.wait()
            try:
                return trades.chan_preferences(self.u1, preferences={"level-3": hidden}, revision=version)["revision"]
            except trades.DrawingConflict:
                return -1

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, (True, False))), [-1, version + 1])
        response = self.client.get(self.url + "/preferences")
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.get_json()["revision"], version + 1)

    def drill_body(self, symbol, **params):
        body = dict(user_id=self.u1, symbol=symbol, source_period="1d", line_id=self.line["id"],
                    kind="pen", number=1, start="2026-03-09", end="2026-03-13",
                    first="2026-03-09 10:00", last="2026-03-13 15:00", high=13.5, low=9.1, direction=1)
        body.update(params)
        parent = dict(self.line, start=body["start"], adjust="forward")
        response = self.put([parent], 0, symbol=symbol, period=body["source_period"])
        self.assertEqual(response.status_code, 200, response.get_json())
        return dict(body, revision=response.get_json()["revision"])

    def drill(self, body, status=200):
        response = self.client.post(self.url + "/drill", json=body, headers=self.headers)
        self.assertEqual(response.status_code, status, response.get_json())
        return response.get_json()

    def test_pen_drill_persists_one_editable_rectangle(self):
        body = self.drill_body("600011.SH")
        scope = self.u1, body["symbol"], "30m"
        note = {"id": "other", "type": "text", "text": "保留"}
        trades.save_chart_drawings(*scope, [note])
        result = self.drill(body)
        self.assertTrue(result["created"])
        rect = result["rectangle"]
        self.assertEqual((rect["type"], rect["rectKind"], rect["coverBars"]), ("rect", "normal", True))
        self.assertEqual([(p["t"], p["p"]) for p in rect["points"]],
                         [(body["first"], body["high"]), (body["last"], body["low"])])
        self.assertEqual(rect["style"]["color"], "#f56c6c")
        self.assertIn("缠论", rect["text"])
        self.assertIn("笔", rect["text"])
        self.assertIsInstance(rect["chanSourceKey"], str)
        drawings, revision, sources = trades.get_chart_drawing_view(*scope)
        self.assertEqual(drawings, [note, rect])
        self.assertEqual(sources, [])  # 不串到普通折线的回跳索引
        self.assertFalse(self.drill(body)["created"])
        self.assertEqual(trades.get_chart_drawing_snapshot(*scope), (drawings, revision))
        moved = dict(rect, text="手动调整", points=[{"t": "2026-03-10 11:00", "p": 14}, rect["points"][1]])
        trades.update_chart_drawings(*scope, [note, moved], revision)
        repeat = self.drill(body)
        self.assertFalse(repeat["created"])
        self.assertEqual(repeat["rectangle"], moved)
        self.assertEqual(trades.get_chart_drawings(*scope), [note, moved])
        self.assertEqual(trades.get_chart_drawings(self.u2, *scope[1:]), [])
        self.assertEqual(self.read(symbol=body["symbol"])["revision"], body["revision"])

    def test_segment_drill_extra_minute_periods(self):
        for symbol, source, child, first, last in [
            ("600012.SH", "60m", "30m", "10:00", "14:00"),
            ("600013.SH", "15m", "5m", "10:20", "14:00"),
        ]:
            with self.subTest(source=source):
                body = self.drill_body(symbol, source_period=source, kind="segment", direction=-1,
                                       start="2026-03-09 10:30", end="2026-03-11 14:00",
                                       first="2026-03-09 " + first, last="2026-03-11 " + last)
                rect = self.drill(body)["rectangle"]
                self.assertIn("线段", rect["text"])
                self.assertEqual(rect["style"]["color"], "#67c23a")
                self.assertEqual(trades.get_chart_drawings(self.u1, symbol, child), [rect])
                self.assertEqual(trades.get_chart_drawings(self.u1, symbol, source), [])

    def test_drill_preserves_hand_drawn_frame_in_same_window(self):
        body = self.drill_body("600014.SH")
        scope = self.u1, body["symbol"], "30m"
        manual = {"id": "manual", "type": "rect", "rectKind": "zhongshu", "text": "自画",
                  "points": [{"t": body["last"], "p": 15}, {"t": body["first"], "p": 8}]}
        trades.save_chart_drawings(*scope, [manual])
        result = self.drill(body)
        self.assertFalse(result["created"])
        self.assertEqual(result["rectangle"], manual)
        self.assertEqual(trades.get_chart_drawings(*scope), [manual])

    def test_month_drill_reuses_moved_frame_after_relabel_and_renumber(self):
        body = self.drill_body("600017.SH", source_period="1M", start="2026-03-31", end="2026-09-02",
                               first="2026-03-06", last="2026-09-02")
        scope = self.u1, body["symbol"], "1w"
        frame = self.drill(body)["rectangle"]
        frame["points"][0] = {"t": "2026-03-13", "p": 14}
        trades.save_chart_drawings(*scope, [frame])
        result = self.drill(dict(body, end="2026-09-04", last="2026-09-04", number=3))
        self.assertFalse(result["created"])
        self.assertEqual(result["rectangle"]["id"], frame["id"])
        self.assertIn("3", result["rectangle"]["text"])
        self.assertEqual(result["rectangle"]["points"], frame["points"])
        self.assertEqual(trades.get_chart_drawings(*scope), [result["rectangle"]])

    def test_concurrent_pen_drills_create_one_child_drawing(self):
        body = self.drill_body("600018.SH")
        gate = threading.Barrier(2)

        def post():
            client = self.web.test_client()
            client.set_cookie("csrf_token", "test-token")
            gate.wait(timeout=5)
            response = client.post(self.url + "/drill", json=body, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(post) for _ in range(2)]
            a, b = (result.result() for result in results)
        self.assertNotEqual(a["created"], b["created"])
        self.assertEqual(a["rectangle"], b["rectangle"])
        self.assertEqual(trades.get_chart_drawings(self.u1, body["symbol"], "30m"), [a["rectangle"]])

    def test_drill_rejects_wrong_owner_stale_source_and_invalid_window(self):
        body = self.drill_body("600015.SH")
        for invalid in (dict(number=0), dict(kind="center"), dict(start="2026-02-30"),
                        dict(last="2026-03-09 09:45"), dict(low=14), dict(high=float("nan")),
                        dict(first="2026-03-09"), dict(direction=True)):
            with self.subTest(invalid=invalid):
                self.drill({**body, **invalid}, 400)
        self.drill(dict(body, line_id="absent"), 409)
        self.assertEqual(self.put([], body["revision"], symbol=body["symbol"]).status_code, 200)
        self.drill(body, 409)
        self.user.return_value = {"id": self.u2}
        self.drill(body, 409)
        self.user.return_value = None
        self.drill(body, 401)
        for owner in (self.u1, self.u2):
            self.assertEqual(trades.get_chart_drawings(owner, body["symbol"], "30m"), [])

    def test_drill_rolls_back_at_drawing_limit(self):
        body = self.drill_body("600016.SH")
        scope = self.u1, body["symbol"], "30m"
        trades.save_chart_drawings(*scope, [{"id": str(i), "type": "text"} for i in range(trades.CHART_DRAWINGS_MAX)])
        before = trades.get_chart_drawing_snapshot(*scope)
        self.drill(body, 400)
        self.assertEqual(trades.get_chart_drawing_snapshot(*scope), before)

    def test_isolated_round_trip_freeze_reactivate_and_legacy_save(self):
        rev = self.read()["revision"]
        frozen = {**self.line, "snapshot": {"rows": [["2026-03-09", 12.1, 10, 0.7, None]]}}
        latest = dict(self.line, id="b", start="2026-02-10", adjust="none", rule="old")
        lines = [frozen, latest]
        saved = self.put(lines, rev).get_json()
        self.assertEqual(saved, {"ok": True, "count": 2, "revision": rev + 1})
        self.assertEqual(self.put(lines, rev).get_json(), saved)
        self.assertEqual(self.put([], rev).status_code, 409)
        trades.save_chart_drawings(self.u1, self.symbol, "1d", [{"type": "poly", "id": "a"}])
        self.assertEqual(self.read()["lines"], lines)
        self.assertEqual(self.read(period="1w")["lines"], [])
        self.assertEqual(self.read(symbol="600001.SH")["lines"], [])
        self.user.return_value = {"id": self.u2}
        self.assertEqual(self.read()["lines"], [])
        self.assertEqual(self.put([], rev+1).status_code, 409)
        self.user.return_value = {"id": self.u1}
        self.assertTrue(self.put([self.line], rev+1).get_json()["ok"])
        self.assertEqual(self.read()["lines"], [self.line])
        self.assertEqual(trades.get_chart_drawings(self.u1, self.symbol, "1d"), [{"type":"poly","id":"a"}])
        self.assertTrue(self.put([], rev+2).get_json()["ok"])
        self.assertEqual(self.read()["revision"], rev+3)

    def test_concurrent_writers_only_one_wins(self):
        symbol = "510300.SH"
        gate = threading.Barrier(2)

        def submit(i):
            gate.wait()
            try:
                _, revision = trades.chan_line_snapshot(self.u1, symbol, "1d",
                    lines=[dict(self.line, id=str(i))], revision=0)
                return revision
            except trades.DrawingConflict:
                return -1

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, (1, 2))), [-1, 1])
        self.assertEqual(len(self.read(symbol=symbol)["lines"]), 1)

    def test_invalid_request_never_overwrites_data(self):
        rev = self.read()["revision"]
        bad = [dict(self.line, id=""), dict(self.line, adjust="backward"), dict(self.line, rule="mix"),
               dict(self.line, start="2026-02-29"), dict(self.line, start="2026-03-09 10:50"),
               dict(self.line, value=float("nan")), dict(self.line, notes="a"*951000)]
        for lines in [[l] for l in bad] + [[self.line, self.line], None, {}, [None], [self.line]*501]:
            self.assertEqual(self.put(lines, rev).status_code, 400)
        self.assertEqual(self.put([], False).status_code, 400)
        self.assertEqual(self.put([dict(self.line, notes="a"*1_000_000)], rev).status_code, 413)
        self.assertEqual(self.put([], rev, period="intraday").status_code, 400)
        self.assertEqual(self.read()["revision"], rev)
        m = dict(self.line, start="2026-03-09 10:50")
        self.assertEqual(self.put([m], 0, period="5m").status_code, 400)
        self.assertEqual(self.put([dict(m, adjust="forward")], 0, period="5m").status_code, 200)
        self.assertEqual(self.client.put(self.url, json={}).status_code, 403)
        self.user.return_value = None
        for path in (self.url, "/api/chan-preview"):
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_refuse_damaged_snapshot_without_losing_original(self):
        rev = self.read()["revision"]
        row = ["2026-03-09", 11.5, 10, None, -0.101]
        data = {"rows": [row], "forming": True, "partialCount": 1}
        lines = [dict(self.line, snapshot=data)]
        rev = self.put(lines, rev).get_json()["revision"]
        for invalid in ({"rows": []}, {"rows": [row, row]}, {"rows": [row[:-1]]},
                        {"rows": [[row[0], 9, 10, None, 0]]}, {"rows": "broken"},
                        {"rows": [["2026-02-30", 11, 10, 0, 0]]},
                        {"rows": [[row[0], 11, 10, False, 0]]}, {"partialCount": 2}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.put([dict(self.line, snapshot={**data, **invalid})], rev).status_code, 400)
        self.assertEqual(self.read()["lines"], lines)

    def test_snapshot_gap_positions_preserve_valid_rows_and_reject_invalid_boundaries(self):
        scope = {"period": "1m", "symbol": "600187.SH"}
        rows = [[f"2026-03-09 09:{minute}", 12, 11, None, None] for minute in (31, 33, 34, 35)]
        line = dict(self.line, adjust="forward", start=rows[0][0])
        rev = self.read(**scope)["revision"]
        for gaps in (None, [], [[1, False], [2, True]]):
            snapshot = {"rows": rows, **({"gaps": gaps} if gaps is not None else {})}
            lines = [dict(line, snapshot=snapshot)]
            rev = self.put(lines, rev, **scope).get_json()["revision"]
            self.assertEqual(self.read(**scope)["lines"], lines)
        for bad in ("broken", [2], [[1]], [[2, 1]], [[0, False]], [[4, True]],
                    [[False, True]], [[1, False], [1, True]], [[2, True], [1, False]]):
            with self.subTest(gaps=bad):
                invalid = dict(line, snapshot={"rows": rows, "gaps": bad})
                self.assertEqual(self.put([invalid], rev, **scope).status_code, 400)
        self.assertEqual(self.read(**scope)["lines"], lines)

    def test_pending_macd_snapshot_only_accepts_unfinished_tail_without_indicators(self):
        row = ["2026-03-09", 17, 16, None, None]
        pending = {"rows": [row], "forming": True, "partialCount": 1, "macdPending": True}
        lines = [dict(self.line, snapshot=pending)]
        rev = self.put(lines, self.read()["revision"]).get_json()["revision"]
        for invalid in ({"partialCount": 0}, {"macdPending": 1}, {"macdPending": "yes"},
                        {"rows": [[*row[:3], 13, None]]}, {"rows": [[*row[:3], None, 0.65]]}):
            with self.subTest(invalid=invalid):
                bad = dict(self.line, snapshot={**pending, **invalid})
                self.assertEqual(self.put([bad], rev).status_code, 400)
        self.assertEqual(self.read()["lines"], lines)

    def test_snapshot_preview_clock_only_for_matching_minute_tail(self):
        scope = {"period": "5m"}
        rows = [[f"2026-03-09 10:{m}", 12, 11, None, None] for m in ("00", "05", "10")]
        line = dict(self.line, adjust="forward", start=rows[0][0])
        rev = self.read(**scope)["revision"]
        base = {"rows": rows, "forming": True, "partialCount": 2}
        clock = "2026-03-09 10:07"
        for marks in ([[1, rows[1][0]], [2, clock]], [[1, clock], [2, "2026-03-09 10:15"]]):
            lines = [dict(line, snapshot={**base, "through": marks})]
            rev = self.put(lines, rev, **scope).get_json()["revision"]
            self.assertEqual(self.read(**scope)["lines"], lines)
        for bad in (None, "bad", [1], [[0, rows[0][0]]], [[2]], [[3, clock]], [[True, clock]],
                    [[1, clock], [2, clock]], [[1, clock], [1, rows[1][0]]],
                    [[2, clock], [1, rows[1][0]]], [[2, "2026-03-09 10:16"]],
                    [[2, "2026-03-09 10:07:42"]], [[2, "2026-03-08 10:07"]], [[2, 0]]):
            with self.subTest(through=bad):
                invalid = dict(line, snapshot={**base, "through": bad})
                self.assertEqual(self.put([invalid], rev, **scope).status_code, 400)
        self.assertEqual(self.read(**scope)["lines"], lines)
        daily = {"rows": [["2026-03-09", 12, 11, None, None]], "forming": True, "partialCount": 1,
                 "through": [[0, clock]]}
        self.assertEqual(self.put([dict(self.line, snapshot=daily)], 0).status_code, 400)

    def preview(self, symbol=None, **extra):
        return self.client.get("/api/chan-preview", query_string={"symbol":symbol or self.symbol, **extra})

    def clock(self, stamp="2026-03-09 10:12:05"):
        self.clock_mock = self.enterContext(patch.object(kline.market_hours, "now",
                                                         return_value=datetime.fromisoformat(stamp)))
        self.enterContext(patch.object(chan, "_preview_cache", market.TTLCache(ttl_seconds=65)))
        self.low = self.enterContext(patch.object(chan, "_preview_budget", Mock()))
        self.shared = self.enterContext(patch.object(market, "_intraday_budget", Mock()))
        self.hk = self.enterContext(patch.object(market, "_take_af_market_kline_token"))
        self.available = self.enterContext(patch.object(chan.af_intraday, "available", return_value=True))
        self.enterContext(patch.object(market, "AF_API_KEY", "fake"))
        self.minutes = self.sdk.return_value.klines.intraday
        self.fallback = self.enterContext(patch.object(market, "_fetch_af_minute"))
        self.addCleanup(self.fallback.assert_not_called)
        self.addCleanup(self.sdk.return_value.klines.batch.assert_not_called)
        self.addCleanup(self.sdk.return_value.klines.get.assert_not_called)

    def test_real_minutes_normalized_and_shared_across_accounts(self):
        self.clock()
        self.minutes.return_value = frame(["2026-03-06 15:00", "2026-03-09 10:11",
            "2026-03-09 10:12", "2026-03-09 10:12", "2026-03-09 10:13"])
        self.minutes.return_value.iloc[3,3] = 12.5
        a = self.preview()
        self.assertIn("no-store", a.headers["Cache-Control"])
        body = a.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["asOf"], "2026-03-09 10:12")
        self.assertEqual([b["time"] for b in body["bars"]], ["2026-03-09 10:11","2026-03-09 10:12"])
        self.assertEqual(body["bars"][-1]["close"], 12.5)
        self.assertEqual(body["sessions"], [[570,690],[780,900]])
        self.user.return_value = {"id": self.u2}
        self.assertEqual(self.preview(user_id=self.u1).status_code, 409)
        self.assertEqual(self.preview().get_json()["user_id"], self.u2)
        self.minutes.assert_called_once_with(self.symbol, period="1m", count=241, to_dataframe=True)
        self.shared.try_acquire.assert_called_once()
        self.clock_mock.return_value = datetime(2026,3,9,10,13)
        self.assertEqual(len(self.preview().get_json()["bars"]), 3)
        self.assertEqual(self.minutes.call_count,2)

    def test_preview_at_open_uses_same_source_history_to_resolve_minute_labels(self):
        # 09:30 既可能是独立集合竞价，也可能是第一根连续交易分钟的起始标签。
        self.clock("2026-03-09 09:32:20")
        morning = pd.date_range("2026-03-09 09:30", periods=3, freq="min")
        for symbol, previous_open, phase, count in [
            ("600001.SH", "13:00", "start", 2),
            ("600002.SH", "13:01", "end_with_auction", 3),
        ]:
            with self.subTest(phase=phase):
                history = pd.date_range("2026-03-06 " + previous_open, periods=120, freq="min")
                self.minutes.return_value = frame(history.append(morning))
                self.minutes.return_value.iloc[-1, 1] = 99.0
                result = self.preview(symbol).get_json()
                self.assertEqual(result["phase"], phase)
                self.assertEqual([b["time"] for b in result["bars"]],
                                 list(morning[:count].strftime("%Y-%m-%d %H:%M")))
                self.assertEqual(result["bars"][-1]["high"], 13 if phase == "start" else 99)
        self.assertEqual(self.minutes.call_count, 2)

    def test_preview_prior_session_does_not_override_today_or_leak_stale_rows(self):
        self.clock("2026-03-09 13:02:20")
        self.minutes.return_value = frame(["2026-03-06 15:00", "2026-03-09 09:30",
                                           "2026-03-09 13:00", "2026-03-09 13:01", "2026-03-09 13:02"])
        result = self.preview().get_json()
        self.assertEqual(result["phase"], "start")
        self.assertEqual([b["time"] for b in result["bars"]],
                         ["2026-03-09 09:30", "2026-03-09 13:00", "2026-03-09 13:01"])
        self.minutes.return_value = frame(["2026-03-06 13:00", "2026-03-06 14:59"])
        self.assertEqual(self.preview("600003.SH").get_json()["status"], "missing")

    def test_no_fallback_on_limit_no_permission_or_source_failure(self):
        self.clock()
        self.low.try_acquire.return_value = False
        self.assertEqual(self.preview().get_json()["status"], "busy")
        self.shared.try_acquire.assert_not_called()
        self.low.try_acquire.return_value = True
        self.shared.try_acquire.return_value = False
        self.assertEqual(self.preview("600001.SH").get_json()["status"], "busy")
        self.shared.try_acquire.return_value = True
        self.available.return_value = False
        self.assertEqual(self.preview("600002.SH").get_json()["status"], "denied")
        self.minutes.assert_not_called()
        self.available.return_value = True
        self.minutes.side_effect = [PermissionError("forbidden"), TimeoutError("sensitive token")]
        with patch.object(chan.af_intraday, "note_denied") as note:
            self.assertEqual(self.preview("600003.SH").get_json()["status"], "denied")
            note.assert_called_once()
        response = self.preview("600004.SH")
        self.assertEqual(response.get_json()["status"], "unavailable")
        self.assertNotIn("sensitive", response.get_data(as_text=True))

    def test_exchange_time_holiday_lunch_short_day_and_us_dst(self):
        self.clock("2026-03-09 09:20:00")
        for moment in (datetime(2026,3,9,9,20), datetime(2026,3,9,11,30), datetime(2026,3,9,15,0),
                       datetime(2026,3,8,10,0)):
            self.clock_mock.return_value = moment
            self.assertEqual(self.preview().get_json()["status"], "idle")
        self.clock_mock.return_value = datetime(2026,11,28,2,1)
        self.assertEqual(self.preview("AAPL").get_json()["status"], "idle")
        self.minutes.assert_not_called()
        self.clock_mock.return_value = datetime(2026,3,9,21,32)
        self.minutes.return_value = frame(pd.date_range("2026-03-09 13:30", periods=3, freq="min",tz="UTC"))
        data = self.preview("AAPL").get_json()
        self.hk.assert_called_once_with("us")
        self.assertEqual(data["asOf"], "2026-03-09 09:32")
        self.assertEqual(data["phase"], "start")
        self.assertEqual([b["time"] for b in data["bars"]], ["2026-03-09 09:30","2026-03-09 09:31"])
        self.assertEqual(kline._period_close("us","1d","2026-11-27"), "2026-11-27 13:00")
        self.assertEqual(kline._period_close("cn","1w","2026-03-09"), "2026-03-13 15:00")
        self.assertEqual(kline._period_close("cn","1M","2026-03-09"), "2026-03-31 15:00")

    def test_same_minute_single_flight(self):
        self.clock()
        start, finish = threading.Event(), threading.Event()
        def source():
            start.set()
            self.assertTrue(finish.wait(timeout=3))
            return {"status":"ok"}
        def read():
            return chan._shared_minutes(self.symbol, "cn", datetime(2026,3,9,10,19), [])
        with patch.object(chan, "_read_minutes", side_effect=lambda *_: source()) as reader, \
                ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(read) for _ in range(6)]
            self.assertTrue(start.wait(timeout=3))
            finish.set()
            self.assertEqual([f.result() for f in futures], [{"status":"ok"}]*6)
            reader.assert_called_once()

    def test_cached_weekly_clock_never_finalizes_a_preclose_frame(self):
        self.clock("2026-03-13 14:59:59")
        weekly = frame(pd.date_range(end="2026-03-13", periods=40, freq="W-FRI"))
        query = {"symbol":self.symbol, "period":"1w"}
        with patch.object(kline, "kline_cache_long", market.TTLCache(ttl_seconds=300)), \
                patch.object(kline, "_tail_cache", market.TTLCache(ttl_seconds=5)), \
                patch.object(kline, "_attach_quote"), patch.object(kline, "peek_instrument_meta",return_value={}), \
                patch.object(kline, "fetch_kline_ex",return_value=(weekly,"浦发银行","alphafeed")) as fetch:
            a = self.client.get("/api/kline",query_string=query).get_json()["meta"]
            self.assertEqual(a["bars_asof"], "2026-03-13 14:59:59")
            self.assertEqual(a["period_close"], "2026-03-13 15:00")
            self.clock_mock.return_value = datetime(2026,3,13,15,0,3)
            cached = self.client.get("/api/kline",query_string=query).get_json()["meta"]
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["bars_asof"],a["bars_asof"])
            self.assertEqual(cached["server_time"],"2026-03-13 15:00:03")
            fetch.assert_called_once()
            fresh = self.client.get("/api/kline/tail",query_string=query).get_json()["meta"]
            self.assertEqual(fresh["bars_asof"],cached["server_time"])
            self.assertEqual(fresh["period_close"],a["period_close"])

    def test_chan_drill_extended_periods_and_return_keep_ordinary_routes(self):
        self.clock()
        for parent, child, dates, first, last in [
            ("60m","30m",["11:00","11:30","13:30","14:00"],"11:30","14:00"),
            ("15m","5m",["11:20","11:25","11:30","13:05","13:10","13:15"],"11:30","13:15"),
        ]:
            def at(hm):
                return "2026-03-06 "+hm

            def route(source, target, exact=False, chan_flag=True):
                with self.web.test_request_context("/api/kline", query_string={
                    "segment_exact":int(exact), "source_period":source, "chan":int(chan_flag),
                    "segment_start":at(first), "segment_end":at(last)}):
                    return kline._segment_kline_response(self.symbol, target, "forward")
            with patch.object(kline, "peek_instrument_meta", return_value=None), \
                    patch.object(kline, "_segment_history", return_value=frame([at(d) for d in dates])) as history:
                self.assertEqual(route(parent,child,chan_flag=False).status_code,400)
                body = route(parent,child).get_json()
                self.assertEqual(body["segment_window"], {"first":at(dates[0]),"last":at(dates[-1])})
                history.return_value = frame([at(d) for d in dates[1:]])
                self.assertEqual(route(parent,child).status_code,404)
                history.return_value = frame([at(first),at(last)])
                back=route(child,parent,exact=True).get_json()
                self.assertEqual(back["segment_window"], {"first":at(first),"last":at(last)})

    def test_chan_drill_uses_source_and_destination_label_phases_independently(self):
        self.clock()
        def at(hm):
            return "2026-03-06 " + hm

        def drill(**kwargs):
            query = {"source_period":"15m", "chan":1, "chan_first_phase":"start",
                     "chan_last_phase":"start", "segment_start":at("11:15"), "segment_end":at("13:00")}
            with self.web.test_request_context("/api/kline", query_string={**query, **kwargs}):
                return kline._segment_kline_response(self.symbol, "5m", "forward")

        with patch.object(kline, "peek_instrument_meta", return_value=None), \
                patch.object(kline, "_segment_history") as history:
            ends = ["11:15", "11:20", "11:25", "11:30", "13:05", "13:10", "13:15", "13:20"]
            starts = ["11:10", "11:15", "11:20", "11:25", "13:00", "13:05", "13:10", "13:15"]
            for dates, phase in [(starts, "start"), (ends, "end")]:
                history.return_value = frame([at(d) for d in dates])
                for response in [drill(), drill(chan_first_phase="end",segment_start=at("11:30"))]:
                    body = response.get_json()
                    self.assertEqual(body["timestamp_phase"], phase)
                    self.assertEqual(body["segment_window"], {"first":at(dates[1]), "last":at(dates[-2])})
                history.return_value = frame([at(d) for d in dates if d != dates[1]])
                self.assertEqual(drill().status_code,404)
            self.assertEqual(drill(chan_last_phase="mystery").status_code,400)
            self.assertEqual(drill(segment_end=at("13:01")).status_code,404)

    def test_chan_drill_start_label_tail_remains_open_despite_possible_right_page(self):
        self.clock("2026-03-09 10:12:00")
        times = ["2026-03-06 14:00", "2026-03-06 14:30", "2026-03-09 09:30", "2026-03-09 10:00"]
        query = {"source_period":"60m", "chan":1, "segment_exact":1,
                 "segment_start":times[0], "segment_end":times[1]}
        with self.web.test_request_context("/api/kline", query_string=query), \
                patch.object(kline, "peek_instrument_meta", return_value=None), \
                patch.object(kline, "_segment_history", return_value=frame(times)):
            data = kline._segment_kline_response(self.symbol,"30m","forward").get_json()
            self.assertEqual(data["rows"][-1][0], times[-1])
            self.assertEqual(data["timestamp_phases"]["2026-03-09"], "start")
            self.assertTrue(data["tail_incomplete"])
            self.assertEqual(data["meta"]["bars_asof"], "2026-03-09 10:12:00")

    def test_chan_drill_clips_final_hour_to_half_day_session(self):
        self.clock("2026-11-28 02:01:00")
        def at(hm):
            return "2026-11-27 " + hm
        query = {"source_period":"60m", "chan":1, "segment_start":at("11:30"), "segment_end":at("13:00")}
        # 美股感恩节次日，末根 60m 只有 12:30 至 13:00，目标周期同源窗口采用起相位。
        slots = ["09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30"]
        with self.web.test_request_context("/api/kline", query_string=query), \
                patch.object(kline, "peek_instrument_meta", return_value=None), \
                patch.object(kline, "_segment_history", return_value=frame([at(d) for d in slots])):
            data = kline._segment_kline_response("AAPL","30m","forward").get_json()
            self.assertEqual(data["segment_window"], {"first":at("10:30"), "last":at("12:30")})
            self.assertEqual(data["trading_sessions"]["2026-11-27"], [[570,780]])
