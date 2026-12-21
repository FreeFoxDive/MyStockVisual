"""GET-only compatibility for pre-existing snapshots and cleanup after account deletion."""
import base64
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

VISUAL = Path(__file__).resolve().parents[1]
if str(VISUAL) not in sys.path:
    sys.path.insert(0, str(VISUAL))

import review_history
import security
import trades
from app import create_app


BAR = {"time":"2007-06-14 09:31","open":10,"high":12,"low":9,"close":11,"volume":323}
BAR2 = dict(BAR, time="2007-06-14 09:32")
CHANNEL = {"id":"channel1","type":"channel","locked":True,"points":[
    {"time":"2007-06-14 09:31","price":11},{"time":"2007-06-14 09:32","price":10},
    {"time":"2007-06-14 09:31","price":12}]}
NOTE = {"id":"note2","type":"text","text":"复盘标注","points":[{"time":0.5,"price":0.5}]}
DOC = {"schema":1,"type":"interval","title":"指数复盘","symbol":"000001.SH","period":"1m",
       "length":1,"warm":0,"tail":1,"objects":[CHANNEL],"tags":"突破","favorite":True}
IMG = {"schema":1,"type":"image","title":"截图","objects":[NOTE]}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class ReviewAPITest(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(trades, "_db_path", Path(self.tmp)/"trades.db"))
        self.enterContext(patch.multiple(security, _rate_limit_tokens=float(security.RATE_LIMIT_PER_MIN),
                                         _rate_limit_last_refill=time.time()))
        trades.init_db()
        self.app = create_app()
        self.a = self.session("review_a")
        self.b = self.session("review_b")

    def session(self, name):
        uid = trades.create_user(name, "test_only_password")
        client = self.app.test_client()
        client.set_cookie(security.SESSION_COOKIE, trades.create_session(uid)[0])
        client.get("/api/auth/me")
        client.review_uid = uid
        client.review_headers = {"X-CSRF-Token":client.get_cookie("csrf_token").value,
                                 "X-Review-User":str(uid)}
        return client

    def call(self, method, path, value=None, *, client=None, status=200):
        client = client or self.a
        kwargs = {}
        if isinstance(value, bytes):
            kwargs.update(data=value, content_type="application/octet-stream")
        elif value is not None:
            kwargs.update(json=value)
        with client.open("/api/" + path, method=method, headers=client.review_headers, **kwargs) as r:
            self.assertEqual(r.status_code, status, (path,r.data[:256]))
            if status == 200:
                self.assertIn("no-store", r.headers["Cache-Control"])
            return r.get_json() if r.is_json else r.data

    def seed(self, doc=DOC):
        """Create a pre-migration record in the test DB without using any HTTP writes."""
        uid = self.a.review_uid
        aid, rid = "a" * 32, "1" * 32
        if doc["type"] == "image":
            aid, rid = "b" * 32, "2" * 32
            parts = [PNG[:-5], PNG[-5:]]
        else:
            parts = [json.dumps([b]).encode() for b in (BAR, BAR2)]
        size = sum(map(len, parts))
        with closing(trades.get_conn()) as db, db:
            db.execute("""INSERT INTO review_assets(id,user_id,kind,size,received,parts,sealed,touched)
                         VALUES(?,?,?,?,?,?,1,0)""", (aid, uid, doc["type"], size, size, len(parts)))
            db.executemany("INSERT INTO review_asset_parts VALUES (?,?,?)",
                           [(aid, i, chunk) for i, chunk in enumerate(parts)])
            db.execute("""INSERT INTO reviews(id,user_id,asset,kind,symbol,title,tags,period,favorite,
                          updated,revision,document,thumbnail) VALUES(?,?,?,?,?,?,?,?,?,0,1,?,'')""",
                       (rid, uid, aid, doc["type"], doc.get("symbol", ""), doc["title"], doc.get("tags", ""),
                        doc.get("period", ""), int(doc.get("favorite", False)), json.dumps(doc)))
            db.execute("INSERT INTO review_requests VALUES(?,?,?,?,?)", (uid, rid, "legacy", rid, 1))
            db.execute("INSERT OR IGNORE INTO review_preferences VALUES(?,?)",
                       (uid, json.dumps({"tablet":{"macd":False}})))
        return rid, aid

    def test_protected_routes_account_and_preferences(self):
        guest = self.app.test_client()
        self.assertEqual(guest.get("/api/reviews").status_code, 401)
        self.assertEqual(guest.get("/api/reviews/preferences").status_code, 401)
        self.assertEqual(guest.get("/review.html").status_code, 302)
        with self.a.get("/review.html") as page:
            self.assertEqual(page.status_code, 200)
        self.seed()
        url = "reviews/preferences"
        prefs = self.call("GET", url)
        self.assertEqual(prefs["user_id"], self.a.review_uid)
        self.assertFalse(prefs["preferences"]["tablet"]["macd"])
        self.assertEqual(self.call("GET", url, client=self.b)["preferences"], {})
        stale = {"X-Review-User": str(self.b.review_uid)}
        self.assertEqual(self.a.get("/api/" + url, headers=stale).status_code, 409)

    def test_legacy_snapshot_and_ownership(self):
        rid, aid = self.seed()
        url = "reviews/" + rid
        self.assertEqual(self.call("GET", url)["document"], DOC)
        self.assertEqual(self.call("GET", url + "/assets/" + aid), [BAR, BAR2])
        self.assertEqual(self.call("GET", "reviews", client=self.b)["items"], [])
        self.call("GET", url, client=self.b, status=404)
        self.call("GET", url + "/assets/" + aid, client=self.b, status=404)
        self.call("GET", url + "/assets/unknown", status=404)
        rows = self.call("GET", "reviews?q=突破&favorite=1&type=interval")["items"]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("document", rows[0])
        self.assertEqual(self.call("GET", "reviews?type=image")["items"], [])
        self.call("GET", "reviews?offset=oops", status=400)

    def test_legacy_image_bytes_after_restart(self):
        rid, aid = self.seed(IMG)
        trades.init_db()
        self.assertEqual(self.call("GET", "reviews/" + rid)["document"], IMG)
        self.assertEqual(self.call("GET", f"reviews/{rid}/assets/{aid}"), PNG)

    def test_no_http_uploads_edits_or_deletions(self):
        rid, aid = self.seed()
        uid = self.a.review_uid
        key = "f" * 32
        payload = {"asset": aid, "request_id": "idempotent", "document": DOC, "revision": 1}
        # All calls have a valid authenticated session, account and CSRF token.
        for method, endpoint, body in (
            ("PUT", "reviews/preferences", {"preferences":{"tablet":{"macd":True}}}),
            ("POST", "review-uploads", {"type":"image", "size":len(PNG)}),
            ("PUT", f"review-uploads/{aid}/parts/0", PNG),
            ("POST", "reviews", payload),
            ("POST", f"reviews/{rid}/changes", payload),
            ("DELETE", f"reviews/{rid}", {"revision":1, "confirm":True}),
            ("POST", "review-history/imports", {"symbol":"000001.SH"}),
            ("PUT", f"review-history/imports/{key}/parts/0", b"QM1 data"),
            ("POST", f"review-history/imports/{key}/preview", {"parts":1}),
            ("POST", f"review-history/imports/{key}/commit", {}),
            ("DELETE", f"review-history/datasets/{key}", {}),
        ):
            with self.subTest(method=method, endpoint=endpoint):
                self.call(method, endpoint, body, status=405)
        for rule in self.app.url_map.iter_rules():
            if rule.rule.startswith("/api/review"):
                self.assertLessEqual(rule.methods, {"GET","HEAD","OPTIONS"}, rule.rule)
        self.assertEqual(self.call("GET", f"reviews/{rid}")["document"], DOC)
        self.assertFalse(self.call("GET", "reviews/preferences")["preferences"]["tablet"]["macd"])
        self.assertEqual(self.call("GET", "review-history/datasets"), {"items":[]})
        self.assertFalse((Path(self.tmp) / "review_history.sqlite3").exists())
        with closing(trades.get_conn()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM review_assets WHERE user_id=?", (uid,)).fetchone()[0], 1)

    def test_delete_account_retries_history_cleanup(self):
        uid = self.a.review_uid
        self.seed()
        with patch.object(review_history,"cleanup",side_effect=OSError("busy")), self.assertLogs("api",level="ERROR"):
            self.assertTrue(trades.delete_user(uid))
        with closing(trades.get_conn()) as db:
            for table in ("reviews","review_assets","review_asset_parts","review_requests","review_preferences"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
            self.assertEqual(db.execute("SELECT user_id FROM review_cleanup").fetchone()[0],uid)
        with patch.object(review_history,"cleanup") as cleanup:
            trades.init_db()
            cleanup.assert_called_once_with(uid)
        with closing(trades.get_conn()) as db:
            self.assertIsNone(db.execute("SELECT user_id FROM review_cleanup").fetchone())


if __name__ == "__main__":
    unittest.main()
