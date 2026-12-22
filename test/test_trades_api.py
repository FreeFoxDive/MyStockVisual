# -*- coding: utf-8 -*-
"""/api/trades 录入接口: 校验失败回传固定文案, 不回传异常原文 (CodeQL #47)。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))


def _fake_bar(symbol, date_str):
    return {
        "date": str(date_str)[:10],
        "open": 10.0,
        "high": 99999.0,
        "low": 0.01,
        "close": 10.0,
        "volume": 1_000_000,
    }


class TradesApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import trades
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_trades_api.db"
        cls._orig_db = trades._db_path
        cls._orig_iter = trades.PBKDF2_ITERATIONS
        trades.PBKDF2_ITERATIONS = 1000
        trades.init_db(cls._db)
        if not any(u["username"] == "trade_admin" for u in trades.list_users()):
            trades.create_user("trade_admin", "password123", is_admin=True)
        from app import create_app
        cls.app = create_app()
        cls.client = cls.app.test_client()
        r = cls.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "trade_admin", "password": "password123"}),
            content_type="application/json", headers=cls._csrf(cls.client),
        )
        assert r.status_code == 200, r.data

    @classmethod
    def tearDownClass(cls):
        import trades
        trades._db_path = cls._orig_db
        trades.PBKDF2_ITERATIONS = cls._orig_iter
        cls._tmpdir.cleanup()

    def setUp(self):
        self._bar_patch = mock.patch("market.get_daily_bar", side_effect=_fake_bar)
        self._bar_patch.start()
        self.addCleanup(self._bar_patch.stop)

    @staticmethod
    def _csrf(client):
        client.get("/login.html")
        headers = {}
        c = client.get_cookie("csrf_token")
        if c is not None:
            headers["X-CSRF-Token"] = c.value if hasattr(c, "value") else str(c)
        return headers

    def _create(self, **overrides):
        body = {
            "symbol": "600000.SH",
            "name": "浦发银行",
            "status": "open",
            "entry_price": 10.0,
            "quantity": 100,
            "entry_date": "2026-08-20",
            "entry_reason": "突破买入",
        }
        body.update(overrides)
        return self.client.post(
            "/api/trades", data=json.dumps(body),
            content_type="application/json", headers=self._csrf(self.client),
        )

    def _assert_no_exception_leak(self, r):
        raw = r.get_data(as_text=True)
        for needle in ("Traceback", "ValueError", "Exception", "line "):
            self.assertNotIn(needle, raw)

    def test_create_invalid_price_returns_specific_message(self):
        r = self._create(entry_price=0)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "买入价必须大于 0")
        self._assert_no_exception_leak(r)

    def test_create_missing_symbol_returns_specific_message(self):
        r = self._create(symbol="")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "缺少股票代码")
        self._assert_no_exception_leak(r)

    def test_financing_rate_errors_use_only_validation_messages(self):
        leg = dict(side="buy", date="2026-01-09", price=10, quantity=100, financing_rate=-1)
        single = self._create(financing_rate="bad")
        batch = self._create(type="batch", legs=[leg])
        self.assertEqual(single.status_code, 400)
        self.assertEqual(single.get_json(), {"error": "融资年利率无效"})
        self.assertEqual(batch.status_code, 400)
        self.assertEqual(batch.get_json(), {"error": "第1笔融资年利率须为非负有限数"})

        with mock.patch("trades._financing_rate", side_effect=ValueError("internal-db-path")):
            for response in (self._create(financing_rate=0), self._create(type="batch", legs=[leg])):
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json(), {"error": "交易数据无效"})

    def test_financing_rate_snapshot_and_conversion(self):
        headers = self._csrf(self.client)
        initial = self.client.get("/api/fees").get_json()["fees"]
        self.assertEqual(initial["financing_rate"], 0.0699)
        self.addCleanup(self.client.put, "/api/fees", json=initial, headers=headers)
        symbol = "600008.SH"
        created = self._create(symbol=symbol, quantity=3600, entry_date="2026-01-09",
                               financing_rate=initial["financing_rate"])
        self.assertEqual(created.status_code, 201, created.data)
        url = "/api/trades/" + str(created.get_json()["trade"]["id"])
        new_fees = dict(initial, financing_rate=0.05)
        self.assertEqual(self.client.put("/api/fees", json=new_fees, headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/fees").get_json()["fees"]["financing_rate"], 0.05)
        self.assertEqual(self.client.put("/api/fees", json={"financing_rate": -1}, headers=headers).status_code, 400)
        sale = dict(status="closed", exit_price=10, exit_date="2026-01-12", exit_reason="清仓")
        saved = self.client.put(url, json=sale, headers=headers).get_json()["trade"]
        self.assertEqual(saved["financing_rate"], 0.0699)
        buy = dict(side="buy", price=10, quantity=3600, date=saved["entry_date"],
                   financing_rate=saved["financing_rate"])
        sell = dict(side="sell", price=10, quantity=3600, date=saved["exit_date"])
        bars = {leg["date"]: _fake_bar(symbol, leg["date"]) for leg in (buy, sell)}
        with mock.patch("market.get_daily_bars", return_value=bars):
            converted = self.client.put(url, json=dict(type="batch", legs=[sell, buy]), headers=headers)
        batch = converted.get_json()["trade"]
        self.assertIsNone(batch["financing_rate"])
        self.assertEqual([leg["financing_rate"] for leg in batch["legs"]], [0.0699, None])
        for deduct, interest, fees in ((1, 20.97, 49.69), (0, 0, 0)):
            row = self.client.get("/api/trades", query_string=dict(
                symbol=symbol, deduct_fees=deduct)).get_json()["trades"][0]
            self.assertEqual((row["fee_breakdown"]["financing_interest"], row["fees"], row["pnl"]),
                             (interest, fees, -fees))
            summary = self.client.get("/api/trades/stats", query_string={
                "from": sell["date"], "to": sell["date"], "deduct_fees": deduct}).get_json()["summary"]
            self.assertEqual((summary["total_financing_interest"], summary["total_fees"]), (interest, fees))
        cleared = self.client.put(url, json=dict(type="simple", quantity=3600, entry_price=10,
                                                 entry_reason="建仓", financing_rate=None, **sale), headers=headers)
        self.assertEqual(cleared.status_code, 200, cleared.data)
        self.assertIsNone(cleared.get_json()["trade"]["financing_rate"])

    def test_financing_reentry_requires_unambiguous_same_day_order(self):
        import trades

        symbol = "600009.SH"
        headers = self._csrf(self.client)
        cash = dict(side="buy", date="2025-12-04", price=10, quantity=3600)
        sell = dict(cash, side="sell", date="2025-12-05", time="10:00")
        rebuy = dict(cash, date=sell["date"], financing_rate=0.0699)
        close = dict(cash, side="sell", date="2025-12-08")
        legs = [close, rebuy, sell, cash]
        body = dict(type="batch", symbol=symbol, name="同日重开", legs=legs)
        bars = {leg["date"]: _fake_bar(symbol, leg["date"]) for leg in legs}

        def read(deduct=1):
            return self.client.get("/api/trades", query_string=dict(
                symbol=symbol, deduct_fees=deduct)).get_json()["trades"][0]

        with mock.patch("market.get_daily_bars", return_value=bars) as fetch:
            bad = self.client.post("/api/trades", json=body, headers=headers)
            self.assertEqual(bad.status_code, 400, bad.data)
            self.assertIn("2025-12-05", bad.get_json()["error"])
            self.assertIn("第3笔", bad.get_json()["error"])
            fetch.assert_not_called()
            fixed = [close, dict(rebuy, time="10:15"), sell, cash]
            created = self.client.post("/api/trades", json=dict(body, legs=fixed), headers=headers)
            self.assertEqual(created.status_code, 201, created.data)
            tid = created.get_json()["trade"]["id"]
            url = f"/api/trades/{tid}"
            fetch.reset_mock()
            bad = self.client.put(url, json={"legs": legs}, headers=headers)
            self.assertEqual(bad.status_code, 400, bad.data)
            fetch.assert_not_called()
            self.assertEqual(read()["fee_breakdown"]["financing_interest"], 20.97)

            # 先融资再卖出会当日还款。都不填时间则按原笔序，先卖出再融资。
            for buy_time, sell_time, expected in (("09:45", "10:00", 0), (None, None, 20.97)):
                edited = [close, dict(rebuy, time=buy_time), dict(sell, time=sell_time), cash]
                saved = self.client.put(url, json={"legs": edited}, headers=headers)
                self.assertEqual(saved.status_code, 200, saved.data)
                row = read()
                self.assertNotIn("financing_time_warning", row)
                self.assertEqual(row["fee_breakdown"]["financing_interest"], expected)

            # 模拟旧版保存的混填记录，读时告警，改好成交时间后才消除告警。
            conn = trades.get_conn()
            try:
                with conn:
                    conn.execute("UPDATE trade_legs SET time='10:00' WHERE trade_id=? AND side='sell' AND date=?",
                                 (tid, sell["date"]))
            finally:
                conn.close()
            for deduct in (0, 1):
                self.assertIn("第3笔", read(deduct)["financing_time_warning"])
            self.assertEqual(self.client.put(url, json={"legs": fixed}, headers=headers).status_code, 200)
            self.assertNotIn("financing_time_warning", read())
            self.assertEqual(read()["fee_breakdown"]["financing_interest"], 20.97)

    def test_multiple_financed_buys_require_fifo_order_even_when_selling_later(self):
        import trades

        symbol = "600019.SH"
        headers = self._csrf(self.client)
        first = dict(side="buy", date="2025-12-05", price=10, quantity=3600, financing_rate=0.0699, time="09:35")
        second = dict(first, price=10.5, time=None)
        sale = dict(side="sell", date="2025-12-08", price=10, quantity=3600)
        legs = [dict(sale, date="2025-12-12"), sale, second, first]
        body = dict(type="batch", symbol=symbol, name="融资买入排序", legs=legs)
        bars = {leg["date"]: _fake_bar(symbol, leg["date"]) for leg in legs}

        def read():
            return self.client.get("/api/trades", query_string=dict(
                symbol=symbol, deduct_fees=1)).get_json()["trades"][0]

        with mock.patch("market.get_daily_bars", return_value=bars) as fetch:
            bad = self.client.post("/api/trades", json=body, headers=headers)
            self.assertEqual(bad.status_code, 400, bad.data)
            self.assertRegex(bad.get_json()["error"], "2025-12-05.*多笔融资买入.*第2笔")
            fetch.assert_not_called()
            fixed = [*legs[:2], dict(second, time="14:00"), first]
            created = self.client.post("/api/trades", json=dict(body, legs=fixed), headers=headers)
            self.assertEqual(created.status_code, 201, created.data)
            tid = created.get_json()["trade"]["id"]
            url = f"/api/trades/{tid}"
            bad = self.client.put(url, json={"legs": legs}, headers=headers)
            self.assertEqual(bad.status_code, 400, bad.data)
            self.assertEqual(read()["fee_breakdown"]["financing_interest_display"], 72.35)
            conn = trades.get_conn()
            try:
                with conn:
                    conn.execute("UPDATE trade_legs SET time=NULL WHERE trade_id=? AND price=10.5", (tid,))
            finally:
                conn.close()
            self.assertRegex(read()["financing_time_warning"], "多笔融资买入.*第2笔")
            blank = [*legs[:3], dict(first, time=None)]
            self.assertEqual(self.client.put(url, json={"legs": blank}, headers=headers).status_code, 200)
            row = read()
            self.assertNotIn("financing_time_warning", row)
            self.assertEqual(row["fee_breakdown"]["financing_interest_display"], 72.35)
            # 无同日卖出时，自有资金的时刻不影响融资笔之间的顺序。
            cash = dict(first, financing_rate=None, time=None)
            self.assertIsNone(trades._financing_time_warning([cash, first, fixed[2]]))
            self.assertIsNone(trades._financing_time_warning([dict(cash, time="10:15"), *blank[2:]]))

    def test_batch_chandelier_entry_edit_convert_and_close(self):
        import trades

        mid = trades.create_model("接口吊灯样本", "", exit_mode="chandelier")
        symbol = "300750.SZ"
        buy = dict(side="buy", price=10, quantity=100, date="2026-08-20", reason="首买")
        add = dict(buy, price=14, date="2026-08-21")
        sell = dict(buy, side="sell", price=15, quantity=200, date="2026-08-24")
        body = dict(type="batch", symbol=symbol, name="批次样本", model_id=mid, legs=[add, buy])
        headers = self._csrf(self.client)
        bars = {leg["date"]: _fake_bar(symbol, leg["date"]) for leg in (buy, add, sell)}
        with mock.patch("market.get_daily_bars", return_value=bars):
            bad = self.client.post("/api/trades", json=body, headers=headers)
            self.assertEqual(bad.status_code, 400)
            self.assertIn("N", bad.get_json()["error"])
            created = self.client.post("/api/trades", json=dict(body, atr_n=0.5), headers=headers)
            self.assertEqual(created.status_code, 201, created.data)
            row = created.get_json()["trade"]
            self.assertEqual((row["entry_price"], row["stop_loss"], row["breakeven"]), (12, 11.1, 12.3))
            self.assertIsNone(row["take_profit"])
            url = f"/api/trades/{row['id']}"
            edit = self.client.put(url, json={"atr_n": 1}, headers=headers)
            self.assertEqual(edit.status_code, 200, edit.data)
            for view in ("chart", ""):
                result = self.client.get("/api/trades", query_string={"symbol": symbol, "view": view})
                saved = result.get_json()["trades"][0]
                self.assertEqual((saved["id"], saved["exit_mode"], saved["atr_n"]), (row["id"], "chandelier", 1))
                self.assertEqual((saved["ch_entry_date"], saved["stop_loss"]), (buy["date"], 10.2))
            closed = self.client.put(url, json={"legs": [sell, add, buy]}, headers=headers)
            self.assertEqual(closed.status_code, 200, closed.data)
            self.assertEqual(closed.get_json()["trade"]["status"], "closed")

            single = self._create(symbol=symbol, model_id=mid, atr_n=0.5).get_json()["trade"]
            url = f"/api/trades/{single['id']}"
            converted = self.client.put(url, json=body, headers=headers)
            self.assertEqual(converted.status_code, 200, converted.data)
            batch = converted.get_json()["trade"]
            self.assertEqual((batch["type"], batch["atr_n"], batch["stop_loss"]), ("batch", 0.5, 11.1))

    def test_edit_third_leg_round_trips_all_80_legs_in_recorded_order(self):
        symbol, day = "600001.SH", "2026-08-20"
        recorded = []
        for i in range(80):
            side = "sell" if i % 4 == 3 else "buy"
            clock = f"10:{i // 2:02}"
            if i % 2:
                clock += ":27"
            if i % 9 == 0 and side == "buy":
                clock = None
            recorded.append(dict(side=side, price=round(10 + i / 100, 2), quantity=100,
                                 date=day, time=clock, reason=f"成交理由 {i + 1}", note=f"备注 {i + 1}"))
        headers = self._csrf(self.client)
        body = dict(symbol=symbol, name="离线批次样本", type="batch", legs=list(reversed(recorded)))
        with mock.patch("market.get_daily_bars", return_value={day: _fake_bar(symbol, day)}):
            created = self.client.post("/api/trades", json=body, headers=headers)
            self.assertEqual(created.status_code, 201, created.data)
            tid = created.get_json()["trade"]["id"]
            before = self.client.get("/api/trades", query_string={"symbol": symbol}).get_json()["trades"][0]
            self.assertEqual(before["id"], tid)
            self.assertEqual(before["quantity"], 4000)
            fields = tuple(recorded[0])
            draft = [{field: leg[field] for field in fields} for leg in before["legs"]]
            self.assertEqual(draft, recorded)
            draft[2]["quantity"] = 200
            body["legs"] = list(reversed(draft))  # 编辑框提交顺序为第80…第1笔。
            saved = self.client.put(f"/api/trades/{tid}", json=body, headers=headers)
        self.assertEqual(saved.status_code, 200, saved.data)
        after = self.client.get("/api/trades", query_string={"symbol": symbol}).get_json()["trades"][0]
        self.assertEqual(after["id"], tid)
        self.assertEqual(after["quantity"], 4100)
        expected = list(recorded)
        expected[2] = dict(expected[2], quantity=200)
        self.assertEqual([{field: leg[field] for field in fields} for leg in after["legs"]], expected)

    def test_minute_lookup_returns_only_day_session_fills_and_shares_cache(self):
        import pandas as pd
        from api import trades as trade_api
        index = pd.to_datetime(["2026-12-09 15:00", "2026-12-10 09:30", "2026-12-10 09:31",
                                "2026-12-10 09:32", "2026-12-10 09:33", "2026-12-10 12:01",
                                "2026-12-10 13:01", "2026-12-11 09:31"])
        # 同一未复权端点在 float32 行情中带尾差；价格恰好 10.2 也应命中。
        frame = pd.DataFrame({"low": 10, "high": [11, 11, 10.199999809265137, 11, float("nan"), 11, 12, 11],
                              "volume": [1, 1, 1, 0, 1, 1, 1000, 1]}, index=index)
        url = "/api/trades/minute-bars?symbol=600000.SH&date=2026-12-10"
        trade_api._minute_days.clear()
        with mock.patch("market_hours.now", return_value=datetime(2026, 12, 11, 12)), \
             mock.patch("market.fetch_af_history", return_value=frame) as fetch:
            self.assertEqual(self.app.test_client().get(url).status_code, 401)
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, res.data)
            data = res.get_json()
            self.assertEqual(data["phase"], "end_with_auction")
            self.assertEqual(data["sessions"], [["09:30", "11:30"], ["13:00", "15:00"]])
            self.assertEqual(data["bars"], [{"time": t, "low": 10, "high": h} for t, h in
                                           (("09:30", 11), ("09:31", 10.2), ("13:01", 12))])
            self.assertEqual(self.client.get(url).get_json(), data)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[:2], ("600000.SH", "1m"))
            self.assertEqual(fetch.call_args.args[3], "none")
            self.assertEqual(fetch.call_args.kwargs, {"minute_symbol": True})

    def test_minute_lookup_refreshes_current_day_and_distinguishes_failures(self):
        import pandas as pd
        import kline_source
        from api import trades as trade_api
        base = "/api/trades/minute-bars?symbol=600000.SH&date="
        trade_api._minute_days.clear()
        with mock.patch("market_hours.now", return_value=datetime(2026, 12, 10, 10, 5, 23)) as clock, \
             mock.patch("market.fetch_af_history", return_value=pd.DataFrame()) as fetch:
            for day, status in (("yesterday", 400), ("2026-12-11", 422), ("2025-12-09", 422)):
                self.assertEqual(self.client.get(base + day).status_code, status)
            self.assertEqual(fetch.call_count, 0)
            url = base + "2026-12-10"
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(fetch.call_count, 1)
            clock.return_value = datetime(2026, 12, 10, 10, 6, 1)
            fetch.side_effect = kline_source.SourceBusy("额度")
            self.assertEqual(self.client.get(url).status_code, 429)
            fetch.side_effect = RuntimeError("offline failure")
            self.assertEqual(self.client.get(url).status_code, 503)
            self.assertEqual(fetch.call_count, 3)

    def test_minute_lookup_respects_exchange_half_days_and_local_time(self):
        import pandas as pd
        from api import kline, trades as trade_api
        for symbol, day, stamps, sessions, times in [
            ("00700.HK", "2026-02-16", ["01:31", "04:00", "05:01"], [["09:30", "12:00"]], ["09:31", "12:00"]),
            ("AAPL", "2026-11-27", ["14:31", "18:00", "18:01"], [["09:30", "13:00"]], ["09:31", "13:00"]),
        ]:
            with self.subTest(symbol=symbol):
                index = pd.to_datetime([day + " " + stamp for stamp in stamps], utc=True)
                frame = pd.DataFrame(dict(open=10., low=10., high=11., close=10., volume=100, amount=1000.), index=index)
                trade_api._minute_days.clear()
                kline.kline_cache_minute.clear()
                with mock.patch("market_hours.now", return_value=datetime(2026, 12, 11)), \
                     mock.patch("market._fetch_af_kline_frame", return_value=frame), \
                     mock.patch.object(kline, "fetch_kline_ex", return_value=(frame.iloc[:2], "样本", "alphafeed")), \
                     mock.patch.object(kline.kline_source, "fetch_kline_df", return_value=(frame.iloc[:2], "alphafeed_intraday")), \
                     mock.patch.object(kline, "_attach_quote"), mock.patch.object(kline, "peek_instrument_meta", return_value=None):
                    res = self.client.get("/api/trades/minute-bars", query_string={"symbol": symbol, "date": day})
                    for endpoint, labels in (("/api/kline", [day + " " + t for t in times]), ("/api/intraday", times)):
                        response = self.client.get(endpoint, query_string=dict(symbol=symbol, period="1m", format="rows"))
                        self.assertEqual(response.status_code, 200, response.data)
                        self.assertEqual([row[0] for row in response.get_json()["rows"]], labels)
                        self.assertEqual(response.get_json()["timestamp_phase"], "end")
                self.assertEqual(res.status_code, 200, res.data)
                self.assertEqual(res.get_json()["sessions"], sessions)
                self.assertEqual([bar["time"] for bar in res.get_json()["bars"]], times)

    def test_trade_lookup_intraday_and_chart_agree_on_start_labeled_data(self):
        import pandas as pd
        from api import kline, trades as trade_api
        day, symbol = "2026-12-10", "600008.SH"
        stamps = ["09:30", "10:03", "11:29", "13:00", "14:59"]
        index = pd.to_datetime([day + " " + stamp for stamp in stamps])
        frame = pd.DataFrame(dict(open=10., high=11., low=9., close=10., volume=100, amount=1000.), index=index)
        trade_api._minute_days.clear()
        kline.kline_cache_minute.clear()
        with mock.patch("market_hours.now", return_value=datetime(2026, 12, 11)), \
             mock.patch("market.fetch_af_history", return_value=frame), \
             mock.patch.object(kline.kline_source, "fetch_kline_df", return_value=(frame, "akshare")), \
             mock.patch.object(kline, "fetch_kline_ex", return_value=(frame, "样本", "akshare")), \
             mock.patch.object(kline, "_attach_quote"), mock.patch.object(kline, "peek_instrument_meta", return_value=None):
            picked = self.client.get("/api/trades/minute-bars", query_string=dict(symbol=symbol, date=day)).get_json()
            self.assertEqual(picked["phase"], "start")
            self.assertEqual([b["time"] for b in picked["bars"]], stamps)
            for endpoint in ("/api/intraday", "/api/kline"):
                with self.subTest(endpoint=endpoint):
                    result = self.client.get(endpoint, query_string=dict(symbol=symbol, period="1m", format="rows", limit=1)).get_json()
                    self.assertEqual(result["timestamp_phase"], "start")
                    if endpoint == "/api/kline":
                        # 当前响应只含最后一柱，证据来自被裁掉的开盘午盘边界。
                        self.assertEqual(len(result["rows"]), 1)
                        self.assertEqual(result["timestamp_phases"], {day: "start"})

    def test_update_invalid_price_returns_specific_message(self):
        r = self._create()
        self.assertEqual(r.status_code, 201, r.data)
        tid = r.get_json()["trade"]["id"]
        r = self.client.put(
            f"/api/trades/{tid}", data=json.dumps({"entry_price": 0}),
            content_type="application/json", headers=self._csrf(self.client),
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "买入价必须大于 0")
        self._assert_no_exception_leak(r)

    def test_update_invalid_risk_returns_specific_message(self):
        r = self._create()
        tid = r.get_json()["trade"]["id"]
        r = self.client.put(
            f"/api/trades/{tid}", data=json.dumps({"take_profit": -1}),
            content_type="application/json", headers=self._csrf(self.client),
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "止盈价必须大于 0")
        self._assert_no_exception_leak(r)

    def test_update_missing_trade_404(self):
        r = self.client.put(
            "/api/trades/999999", data=json.dumps({"entry_price": 0}),
            content_type="application/json", headers=self._csrf(self.client),
        )
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["error"], "记录不存在")

    def test_trade_validation_exception_details_stay_out_of_response(self):
        import trades

        created = self._create()
        self.assertEqual(created.status_code, 201)
        tid = created.get_json()["trade"]["id"]
        with mock.patch.object(trades, "_clean", side_effect=trades.TradeValidationError("internal-db-path")):
            responses = [
                self._create(),
                self.client.put(f"/api/trades/{tid}", json={"entry_price": 11}, headers=self._csrf(self.client)),
            ]
        for response in responses:
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json(), {"error": "交易数据无效"})

    def test_missing_bar_validation_is_logged_before_write(self):
        created = self._create(symbol="588200.SH", name="科创芯片ETF嘉实")
        self.assertEqual(created.status_code, 201, created.data)
        tid = created.get_json()["trade"]["id"]
        error = "2026-10-08 无日K数据（行情暂不可用、非交易日或未上市，请稍后重试）"

        def bar(symbol, date_str):
            if str(date_str)[:10] == "2026-10-08":
                return None
            return _fake_bar(symbol, date_str)

        with mock.patch("market.get_daily_bar", side_effect=bar), \
             self.assertLogs("api", level="WARNING") as logs:
            response = self.client.put(
                f"/api/trades/{tid}",
                data=json.dumps({
                    "status": "closed",
                    "exit_price": 1.038,
                    "exit_date": "2026-10-08",
                    "exit_reason": "止盈(达到目标价)",
                }),
                content_type="application/json", headers=self._csrf(self.client),
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], error)
        self.assertIn(f"更新交易校验拒绝 id={tid} symbol=588200.SH", logs.output[0])
        self.assertIn("2026-10-08 无日K数据", logs.output[0])
        kept = self.client.get("/api/trades?symbol=588200.SH")
        self.assertEqual(kept.get_json()["trades"][0]["status"], "open")

    def test_update_looks_up_bars_once(self):
        created = self._create()
        self.assertEqual(created.status_code, 201, created.data)
        tid = created.get_json()["trade"]["id"]
        calls = []

        def bar(symbol, date_str):
            calls.append(str(date_str)[:10])
            return _fake_bar(symbol, date_str)

        with mock.patch("market.get_daily_bar", side_effect=bar):
            response = self.client.put(
                f"/api/trades/{tid}",
                data=json.dumps({"entry_price": 10.5}),
                content_type="application/json", headers=self._csrf(self.client),
            )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(calls, ["2026-08-20"])

    def test_create_validation_is_logged_without_notes(self):
        with self.assertLogs("api", level="WARNING") as logs:
            response = self._create(entry_price=0, entry_note="private-note")
        self.assertEqual(response.status_code, 400)
        self.assertIn("创建交易校验拒绝 symbol=600000.SH", logs.output[0])
        self.assertIn("买入价必须大于 0", logs.output[0])
        self.assertNotIn("private-note", logs.output[0])


if __name__ == "__main__":
    unittest.main()
