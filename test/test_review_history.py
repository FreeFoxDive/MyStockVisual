"""Offline server-local QM1 import, coverage and private read-only API."""
from contextlib import redirect_stdout
import io
import struct
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import review_history as h
import trades

DAY = "2007-06-14"
T = int(datetime(2007, 6, 14, 9, 31, tzinfo=timezone.utc).timestamp())
META = dict(symbol="000001.SH", name="上证指数", format="QM1", period="1m",
            adjust="none", volume_unit="手", amount_unit="元",
            start=DAY, end="2007-06-21", file_key="local-sample")


def candle(t, close=3):
    return h.RECORD.pack(t, 2, 4, 1, close, 123, 4321, 0, 0)


class TestReviewHistory(unittest.TestCase):
    def setUp(self):
        import factors
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(factors, "CACHE_DIR", Path(self.temp)))
        self.enterContext(patch.object(trades, "_db_path", Path(self.temp)/"trades.db"))
        self.enterContext(patch.object(h.memguard, "sample", return_value={
            "usage_bytes": 120 << 20, "limit_bytes": 400 << 20}))
        self.enterContext(patch.object(h.memguard, "under_pressure", return_value=False))
        self.enterContext(patch.object(h, "_paused", threading.Event()))

    def test_resumable_private_snapshots(self):
        key = h.create(1, META)["id"]
        part = candle(T) + candle(T + 60)
        h.put(1, key, 0, part)
        self.assertEqual(h.create(1, META)["id"], key)
        self.assertEqual(h.put(1, key, 0, part)["size"], 2)
        self.assertEqual(h.datasets(2)["items"], [])
        with self.assertRaises(h.Problem):
            h.put(2, key, 1, candle(T + 120))
        with self.assertRaises(h.Problem):
            h.put(1, key, 0, candle(T))
        with self.assertRaises(h.Problem):
            h.put(1, key, 2, candle(T))
        with self.assertRaises(h.Problem):
            h.read(1, key, {})
        with self.assertRaises(h.Problem):
            h.publish(1, key)
        h.put(1, key, 1, candle(T + 60) + candle(T + 120))
        info = h.preview(1, key, 2)
        self.assertEqual(info["duplicates"], 1)
        self.assertEqual(info["coverage"]["bars"], 3)
        self.assertEqual(info["coverage"]["short"], [DAY])
        h.publish(1, key)
        self.assertEqual(len(h.read(1, key, {})["bars"]), 3)
        with self.assertRaises(h.Problem):
            h.remove(2, key)
        with self.assertRaises(h.Problem):
            h.read(2, key, {})
        with patch.object(h, "PAGE", 2):
            page = h.read(1, key, {})
            self.assertTrue(page["hasMore"])
            self.assertEqual(h.read(1, key, {"after":page["bars"][-1]["time"]})["bars"][0]["time"],
                             "2007-06-14 09:33")
        key2 = h.create(2, META)["id"]
        self.assertEqual(h.datasets(2)["items"], [])
        h.put(2, key2, 0, part)
        h.preview(2, key2, 1)
        h.publish(2, key2)
        h.cleanup(1)
        self.assertEqual(h.datasets(1)["items"], [])
        self.assertEqual(h.datasets(2)["items"][0]["id"], key2)

    def test_bad_data_rollback_and_pressure(self):
        import factors
        item = h.create(1, META)
        with patch.object(factors.heavy_lock, "acquire", return_value=False):
            with self.assertRaises(h.Problem) as busy:
                h.put(1,item["id"],0,candle(T))
            self.assertEqual(busy.exception.status,503)
        for invalid in (candle(T, close=5), candle(T, close=float("nan")), candle(T-86400),
                        candle(T + 3 * 3600), candle(T + 5), b"X", b"0"*(h.PART_BYTES+1),
                        candle(T) + candle(T, close=2)):
            with self.assertRaises(h.Problem):
                h.put(1, item["id"], 0, invalid)
        with patch.object(h.memguard, "sample", return_value={
                "usage_bytes":294 << 20,"limit_bytes":400 << 20}):
            with self.assertRaises(h.Problem) as caught:
                h.put(1, item["id"], 0, candle(T))
            self.assertEqual(caught.exception.status, 503)
        with patch.object(h.memguard, "sample", return_value={
                "usage_bytes":270 << 20,"limit_bytes":400 << 20}):
            with self.assertRaises(h.Problem):
                h.put(1, item["id"], 0, candle(T))
        self.assertEqual(h.create(1, META)["parts"], 0)

    def test_csv_missing_amount_and_opening_auction(self):
        key = h.create(1, dict(META, format="CSV"))["id"]
        data = [[ts,2,3,1,1.5,None,None] for ts in (T-60,T)]
        h.put(1, key, 0, json.dumps(data).encode())
        self.assertEqual(h.preview(1, key, 1)["coverage"]["auction"], 1)
        h.publish(1,key)
        self.assertIsNone(h.read(1, key, {})["bars"][0]["amount"])

    def test_fixed_calendar_private_and_verified(self):
        from flask import Flask, g
        from api import api_bp

        app = Flask(__name__)
        app.register_blueprint(api_bp)
        user = {}

        @app.before_request
        def fake_session():
            g.user = user

        client = app.test_client()
        path = "/api/review-history/calendar"
        self.assertEqual(client.get(path).status_code, 401)
        user["id"] = 1
        result = client.get(path).get_json()
        self.assertIn(result["source"], ("sse", "local", "mixed"))
        self.assertEqual((result["start"], result["end"]), h.cn_calendar.coverage())
        self.assertEqual([day for day in result["days"] if DAY <= day <= META["end"]],
                         ["2007-06-14", "2007-06-15", "2007-06-18",
                          "2007-06-19", "2007-06-20", "2007-06-21"])
        self.assertNotIn("2007-10-01", result["days"])
        self.assertNotIn("2027-01-01", result["days"])
        self.assertIn("2027-01-04", result["days"])
        self.assertEqual(result["years"]["2027"]["count"], 243)
        self.assertEqual(result["days"], sorted(set(result["days"])))
        self.assertTrue(all(result["start"] <= d <= result["end"] for d in result["days"]))
        user["id"] = 2
        self.assertEqual(client.get(path, headers={"X-Review-User": "1"}).status_code, 403)
        self.assertEqual(client.get(path).get_json(), result)

    def test_incomplete_year_is_never_treated_as_closed_or_cached(self):
        client = self._private_client()
        path = "/api/review-history/calendar"
        source = h.cn_calendar.source
        with patch.object(h.cn_calendar, "source", side_effect=lambda d: (
                "unavailable" if d.year == 2007 else source(d))):
            result = client.get(path).get_json()
            self.assertNotIn("2007", result["years"])
            self.assertNotIn(DAY, result["days"])
            self.assertIn("2027-01-04", result["days"])
        self.assertIn(DAY, client.get(path).get_json()["days"])
        with patch.object(h.cn_calendar, "source", return_value="unavailable"):
            self.assertEqual(client.get(path).status_code, 503)
        with patch.object(h.cn_calendar, "days", side_effect=h.cn_calendar.CalendarUnavailable("internal")):
            response = client.get(path + "?start=" + DAY + "&end=" + DAY)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.get_json()["code"], "CALENDAR_UNAVAILABLE")
            self.assertNotIn("internal", response.get_json()["error"])
            with self.assertRaises(h.cn_calendar.CalendarUnavailable):
                h.create(1, META)
            self.assertFalse(h._history_path().exists())
        self.assertEqual(h.calendar("2027-01-01", "2027-01-03")["days"], [])
        self.assertEqual(h.calendar("2026-12-31", "2027-01-04")["days"], ["2026-12-31", "2027-01-04"])

    def _private_client(self):
        from flask import Flask, g
        from api import api_bp
        app = Flask(__name__)
        app.register_blueprint(api_bp)

        @app.before_request
        def fake_session():
            g.user = {"id": 1}

        return app.test_client()

    def test_query_errors_only_expose_known_messages(self):
        client = self._private_client()
        base = "/api/review-history"

        def check(path, status, message):
            response = client.get(base + path)
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.get_json(), {"error": message})

        check("/calendar?start=bad&end=" + DAY, 400, "日期格式应为 YYYY-MM-DD")
        check("/calendar?start=2007-06-15&end=" + DAY, 400, "起止日期有误，每次最多查询五年")
        check("/datasets/missing/bars", 404, "没有找到此数据集")
        key = h.create(1, META)["id"]
        path = f"/datasets/{key}/bars"
        check(path, 409, "尚未发布")
        h.put(1, key, 0, candle(T))
        h.preview(1, key, 1)
        h.publish(1, key)
        check(path + "?after=bad", 400, "分页时间有误")
        check(path + "?coverage=1&start=2007-06-15", 422, "所选日期没有可读取的记录")
        with patch.object(h, "datasets", side_effect=h.Problem("internal-db-path", 503)):
            check("/datasets", 503, "历史数据查询失败")

    def test_private_api(self):
        client = self._private_client()
        base = "/api/review-history"
        self.assertEqual(client.get(base + "/datasets").get_json(), {"items":[]})
        self.assertFalse((Path(self.temp) / "review_history.sqlite3").exists())
        key = h.create(1, META)["id"]
        h.put(1, key, 0, candle(T))
        h.preview(1, key, 1)
        self.assertEqual(client.get(base + "/datasets").get_json(), {"items":[]})
        h.publish(1, key)
        collection = base + "/datasets/"
        path = collection + key + "/bars"
        resp = client.get(path)
        self.assertIn("no-store", resp.headers["Cache-Control"])
        self.assertEqual(resp.get_json()["bars"][0]["time"], DAY + " 09:31")
        self.assertEqual(client.get(path, headers={"X-Review-User":"2"}).status_code, 403)
        self.assertEqual(client.delete(collection + key, headers={"X-Review-User":"1"}).status_code, 404)
        self.assertEqual(client.get(path + "?coverage=1").get_json()["bars"], 1)
        other = h.create(2, META)["id"]
        h.put(2, other, 0, candle(T))
        h.preview(2, other, 1)
        h.publish(2, other)
        self.assertEqual(client.get(collection + other + "/bars").status_code, 404)
        self.assertEqual([r["id"] for r in client.get(base + "/datasets").get_json()["items"]], [key])
        self.assertIn(DAY, client.get(base + "/calendar?start=" + DAY + "&end=" + DAY).get_json()["days"])
        with h.db() as con, self.assertRaises(h.sqlite3.OperationalError):
            con.execute("DELETE FROM datasets")

    def _file(self, name, records):
        path = Path(self.temp) / name
        with path.open("wb") as out:
            out.write(struct.pack("<iII", -33, 257, 2))
            out.write(struct.pack("<12s12sI", b"SZ000001", b"other", 1))
            out.write(candle(T, 1))
            out.write(struct.pack("<12s12sI", b"SH000001", "上证指数".encode("gb18030"), len(records)))
            for raw in records:
                out.write(raw)
        return path

    def test_cli_filters_by_exchange_account_and_date(self):
        trades.init_db()
        uid = trades.create_user("local_reader", "test-only-pass")
        early = self._file("one.QM1", [candle(T - 86400), candle(T), candle(T + 60)])
        late = self._file("two.QM1", [candle(T + 86400), candle(T + 2*86400)])
        args = ["--user", "local_reader", "--symbol", "000001.sh", "--start", DAY, "--end", "2007-06-15",
                "--adjust", "none", "--volume-unit", "手", "--amount-unit", "元", str(late), str(early)]
        with patch.object(h, "PART_BYTES", h.RECORD.size), patch("socket.socket.connect", side_effect=AssertionError):
            keys = []
            for batch in (args, args[:-2] + [str(early), str(late)]):
                with redirect_stdout(io.StringIO()) as output:
                    h.main(batch)
                info = json.loads(output.getvalue())
                self.assertEqual(info["name"], "上证指数")
                self.assertEqual(info["parts"], 3)
                self.assertEqual(info["coverage"]["days"], 2)
                self.assertEqual(info["volume_unit"], "手")
                keys.append(info["id"])
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(len(h.datasets(uid)["items"]), 1)
        bars = h.read(uid, keys[0], {})["bars"]
        self.assertEqual([b["close"] for b in bars], [3, 3, 3])
        self.assertEqual([b["time"] for b in bars], [DAY + " 09:31", DAY + " 09:32", "2007-06-15 09:31"])

    def test_cli_rejects_invalid_sources_before_publication(self):
        trades.init_db()
        uid = trades.create_user("local_reader", "test-only-pass")
        valid = self._file("valid.QM1", [candle(T)])
        corrupt = self._file("bad.QM1", [candle(T)])
        corrupt.write_bytes(corrupt.read_bytes()[:-1])
        opts = dict(user="local_reader", symbol="000001.SH", start=DAY, end=DAY)
        for path, override in (
            ("https://example.invalid/sample.qm1", {}),
            (valid, {"user":"unknown"}),
            (valid, {"symbol":"000002.SH"}),
            (valid, {"start":"2007-06-18", "end":"2007-06-18"}),
            (corrupt, {}),
            (self._file("reverse.qm1", [candle(T+60), candle(T)]), {}),
            (self._file("ohlc.qm1", [candle(T, 7)]), {}),
        ):
            with self.subTest(path=path, override=override), self.assertRaises(h.Problem):
                h.import_qm1([path], **(opts | override))
        self.assertEqual(h.datasets(uid), {"items":[]})

    def test_local_qm1_if_present(self):
        path = ROOT.parent / "data/kline_history/raw/cn/1m/qm1/2007/2007上半年.QM1"
        if not path.exists():
            self.skipTest("optional local sample")
        trades.init_db()
        uid = trades.create_user("local_reader", "test-only-pass")
        result = h.import_qm1([path], user="local_reader", symbol="000001.SH", start=DAY, end="2007-06-21",
                              volume_unit="手", amount_unit="元")
        key, info = result["id"], result["coverage"]
        self.assertEqual((info["days"], info["bars"], info["missing"], info["short"]), (6, 1440, [], []))
        bars = h.read(uid, key, {})["bars"]
        self.assertAlmostEqual(bars[0]["open"],4162.207,places=3)
        self.assertAlmostEqual(bars[-1]["close"],4230.823,places=3)
        self.assertEqual(bars[480]["time"], "2007-06-18 09:31")
        self.assertEqual(len(h.read(uid,key,{"warmup":"1","start":"2007-06-18"})["bars"]),250)

    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_file_worker(self):
        subprocess.run(["node",str(ROOT/"test/review_history_worker.js")],check=True,timeout=30)

    @unittest.skipUnless(os.getenv("REVIEW_QM1_BENCH") == "1", "optional 2.57 GB local scan")
    def test_local_scan(self):
        folder = ROOT.parent / "data/kline_history/raw/cn/1m/qm1/2007"
        calendar = h.calendar("2007-01-04","2007-12-28")
        self.assertIn(calendar["source"], ("sse", "local"))
        subprocess.run(["node","--max-old-space-size=64",str(ROOT/"test/review_history_worker.js"),str(folder)],
                       input=json.dumps(calendar["days"]).encode(),check=True,timeout=240)


if __name__ == "__main__":
    unittest.main()
