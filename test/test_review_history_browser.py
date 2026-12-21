"""Browser-only import, indexing and replay. Record every API request to detect uploads."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from flask import make_response, request, send_file
from werkzeug.serving import make_server

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_chart_browser import QuietHandler, chrome_binary, wait_for_browser


class ReviewHistoryBrowserTest(unittest.TestCase):
    def test_local_import_preview_coverage_and_save(self):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("需要 Chrome 或 Chromium")
            self.skipTest("未安装 Chrome/Chromium")
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED": "1"}))
        import app
        import security
        import trades
        import memguard
        import factors

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(patch.object(factors, "CACHE_DIR", tmp))
        self.enterContext(patch.object(trades, "_db_path", tmp / "history.db"))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        self.enterContext(patch.object(memguard, "sample", return_value={
            "usage_bytes": 100 << 20, "limit_bytes": 400 << 20}))
        trades.init_db()
        uid = trades.create_user("history_tester", "test-only")
        token, _ = trades.create_session(uid)
        site = app.create_app()
        result = []
        api_calls = []
        finished = threading.Event()

        @site.before_request
        def observe_api():
            if request.path.startswith("/api/"):
                api_calls.append((request.method,request.path,request.query_string,request.content_length))
                if request.path not in ("/api/reviews","/api/reviews/preferences",
                        "/api/review-history/datasets","/api/review-history/calendar"):
                    return {"error":"unexpected API"}, 502

        @site.get("/history-test")
        def host():
            resp = make_response('<!DOCTYPE html><body><iframe id="page" width="1250" height="760" '
                                 'src="/review.html"></iframe><script src="/history-test.js"></script></body>')
            security.apply_session_cookie(resp, token)
            return resp

        @site.get("/history-test.js")
        def runner():
            return send_file(TESTS / "review_history_browser.js", mimetype="text/javascript")

        @site.post("/history-report")
        def report():
            result.append(request.get_json())
            finished.set()
            return {}

        server = make_server("127.0.0.1", 0, site, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        flags = ["--headless=new", "--disable-gpu", "--window-size=1300,900", "--no-first-run",
                 "--disable-background-networking", "--no-proxy-server", f"--user-data-dir={tmp / 'chrome'}",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            flags.append("--no-sandbox")
        log = self.enterContext((tmp / "browser.log").open("w+b"))
        with subprocess.Popen([chrome, *flags, f"http://127.0.0.1:{server.server_port}/history-test"],
                              stdout=subprocess.DEVNULL, stderr=log,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            try:
                complete = wait_for_browser(finished, child, 60)
            finally:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
        log.seek(0)
        self.assertTrue(complete, log.read()[-1000:].decode(errors="replace"))
        self.assertEqual(result, [{"ok":True}], result)
        self.assertTrue(api_calls)
        for method, path, query, length in api_calls:
            self.assertEqual((method,query,length or 0),("GET",b"",0),path)
            self.assertIn(path, ("/api/reviews","/api/reviews/preferences",
                                 "/api/review-history/datasets","/api/review-history/calendar"))
        self.assertEqual(sum("/calendar" in path for _,path,_,_ in api_calls),1)
