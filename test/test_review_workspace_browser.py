"""Review page, authenticated offline end-to-end browser test."""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from flask import request, send_file
from werkzeug.serving import make_server

TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR))
from test_chart_browser import QuietHandler, chrome_binary, wait_for_browser


class ReviewBrowserTest(unittest.TestCase):
    def test_save_play_and_reload(self):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("需要 Chrome 或 Chromium")
            self.skipTest("未安装 Chrome/Chromium")
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED": "1"}))
        import app
        import api.auth
        import factors
        import review_history
        import security
        import trades

        temp = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(patch.object(trades, "_db_path", temp / 'workspace.db'))
        self.enterContext(patch.object(factors, "CACHE_DIR", temp))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        self.enterContext(patch.object(api.auth, "check_login_ip", return_value=True))
        trades.init_db()
        user = trades.create_user("review_browser", "browser-pass")
        token, _ = trades.create_session(user)
        trades.create_user("review_browser_2", "browser-pass")

        # Real, temporary, owner-scoped history. The selected day has exactly
        # 240 bars; only a successful continuation can reveal the next morning.
        with patch.object(review_history, "budget"):
            dataset = review_history.create(user, dict(symbol="000001.SH", name="上证指数", period="1m",
                start="2007-06-14", end="2007-06-15", format="QM1", file_key="workspace-sample",
                volume_unit="手", amount_unit="元", adjust="none"))["id"]
            start = int(datetime(2007, 6, 14, 9, 31, tzinfo=timezone.utc).timestamp())
            minutes = [*range(120), *range(210, 330), 1440]
            rows = b"".join(review_history.RECORD.pack(start + i * 60, 2, 4, 1, 3, 123, 4321, 0, 0)
                            for i in minutes)
            review_history.put(user, dataset, 0, rows)
            review_history.preview(user, dataset, 1)
            review_history.publish(user, dataset)
        collection = "/api/review-history/datasets"
        history_reads = []
        site = app.create_app()
        result = []
        unexpected = []
        finished = threading.Event()

        @site.get("/workspace-test")
        def host():
            resp = site.make_response('<!doctype html><iframe id="host" width="1280" height="810" src="/review.html"></iframe>'
                                      '<script src="/js/api.js"></script><script src="/workspace-test.js"></script>')
            security.apply_session_cookie(resp, token)
            return resp

        @site.get("/workspace-test.js")
        def runner():
            return send_file(TEST_DIR / "review_workspace_browser.js", mimetype="text/javascript")

        @site.post("/workspace-report")
        def report():
            result.append(request.get_json())
            finished.set()
            return {}

        @site.before_request
        def no_market_requests():
            if not request.path.startswith("/api/"):
                return None
            # Exercise real session changes in the host/login page, never in
            # the review page. Keep the market page entirely offline.
            referrer = (request.referrer or "").split("?", 1)[0]
            if request.method == "POST" and request.path in ("/api/auth/login", "/api/auth/logout") \
                    and referrer.endswith(("/workspace-test", "/login.html")):
                return None
            if request.method == "GET" and request.path == "/api/auth/me":
                return None
            if referrer.endswith("/index.html") and not request.path.startswith("/api/review"):
                if request.path == "/api/ping":
                    return dict(market={"session_phase": "closed", "is_trading_day": False, "is_live": False})
                if request.path == "/api/kline":
                    return dict(symbol="600000.SH", period="1d", name="离线样本", has_more=False,
                                fields=["date", "open", "high", "low", "close", "volume", "amount"],
                                rows=[["2026-10-02", 10, 12, 9, 11, 1000, 10000]], meta={"adjust": "forward"})
                return {}
            rid, aid = "1" * 32, "2" * 32
            old = "/api/reviews/" + rid
            if (request.method == "GET" and not request.data and
                    request.headers.get("X-Review-User") == str(user)):
                if request.path == collection and not request.query_string:
                    history_reads.append("datasets")
                    return None
                if request.path == f"{collection}/{dataset}/bars":
                    history_reads.append(request.args.to_dict())
                    return None
            if request.method == "GET" and not request.query_string:
                if request.path in ("/api/reviews/preferences", "/api/reviews"):
                    return None
                if request.path == old:
                    return dict(id=rid, user_id=user, asset=aid, revision=3, document={
                        "type": "interval", "schema": 1, "period": "1m", "symbol": "000001.SH",
                        "source": "online", "title": "旧复盘", "warm": 0, "length": 1, "tail": 0,
                        "objects": [], "datasetId": "a" * 32,
                    })
                if request.path == old + "/assets/" + aid:
                    return [dict(time="2007-06-14 09:31", open=2, high=4, low=1, close=3)]
            unexpected.append((request.method, request.full_path))
            return {"error": "Unexpected online request"}, 502

        server = make_server("127.0.0.1", 0, site, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        flags = ["--headless=new", "--disable-gpu", "--window-size=1400,950", "--no-first-run",
                 "--disable-popup-blocking", "--disable-background-timer-throttling",
                 "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
                 "--disable-background-networking", "--no-proxy-server", f"--user-data-dir={temp / 'chrome'}",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            flags.append("--no-sandbox")
        log = self.enterContext((temp / "browser.log").open("w+b"))
        with subprocess.Popen([chrome, *flags, f"http://127.0.0.1:{server.server_port}/workspace-test"],
                              stdout=subprocess.DEVNULL, stderr=log) as child:
            try:
                complete = wait_for_browser(finished, child, 35)
            finally:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
        log.seek(0)
        self.assertTrue(complete, log.read()[-2000:].decode(errors="replace"))
        self.assertEqual(result, [{"ok": True}], result)
        self.assertEqual(unexpected, [])
        selected = dict(start="2007-06-14", end="2007-06-14")
        self.assertEqual(history_reads, [
            "datasets", dict(selected, coverage="1"), dict(selected, warmup="1"), dict(selected, after=""),
            "datasets", dict(after="2007-06-14 15:00"),
        ])


if __name__ == "__main__":
    unittest.main()
