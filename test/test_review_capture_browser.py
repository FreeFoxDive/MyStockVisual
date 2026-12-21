"""真实浏览器截取冻结 K 线及截图，使用本地离线行情、临时账号和临时数据库。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from flask import jsonify, make_response, request, send_file
from werkzeug.serving import make_server

TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR))
from test_chart_browser import QuietHandler, chrome_binary, wait_for_browser


class ReviewCaptureBrowserTest(unittest.TestCase):
    def test_frozen_capture_and_save(self):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("需要 Chrome 或 Chromium")
            self.skipTest("未安装 Chrome/Chromium")
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED": "1"}))
        import app
        import security
        import trades

        temp = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(patch.object(trades, "_db_path", temp / 'capture.db'))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        trades.init_db()
        user = trades.create_user("review_capture_test", "browser-pass")
        token, _ = trades.create_session(user)
        trades.save_chart_drawings(user, "600000.SH", "1d", [
            {"type": "trend", "id": "existing", "points": [
                {"t": "2026-10-02", "p": 9}, {"t": "2026-10-10", "p": 11}]}])
        site = app.create_app()
        result = []
        unexpected = []
        finished = threading.Event()

        @site.get("/capture-test")
        def host():
            resp = make_response('<!DOCTYPE html><body><iframe id="host" width="1280" height="750" '
                                 'src="/?symbol=600000.SH&period=1d"></iframe>'
                                 '<script src="/capture-test.js"></script></body>')
            security.apply_session_cookie(resp, token)
            return resp

        @site.get("/capture-test.js")
        def runner():
            return send_file(TEST_DIR / "review_capture_browser.js", mimetype="text/javascript")

        @site.post("/capture-report")
        def report():
            result.append(request.get_json())
            finished.set()
            return {}

        @site.before_request
        def fixtures():
            p = request.path
            reads = ('/api/reviews/preferences', '/api/reviews', '/api/review-history/datasets')
            if p.startswith('/api/review') and (request.method != 'GET' or request.query_string or p not in reads):
                unexpected.append((request.method, request.full_path))
                return {"error": "Unexpected review request"}, 502
            if not p.startswith('/api/') or p.startswith(('/api/auth/', '/api/me/', '/api/review', '/api/drawings')):
                return None
            if p == '/api/macd-ellipses':
                items = [dict(id=f'live-{a}', mode='range', color='red', adjust='forward',
                              start=f'2026-10-{a:02}', end=f'2026-10-{b:02}',
                              refs={"red": "live-5"} if a == 8 else {})
                         for a, b in [(3, 6), (5, 6), (8, 11), (9, 12)]]
                return jsonify(user_id=user, symbol="600000.SH", period="1d", revision=1, items=items)
            if p == '/api/kline':
                return jsonify(symbol="600000.SH", period="1d", name="离线样本", has_more=False,
                    fields=["date", "open", "high", "low", "close", "volume", "amount",
                            "ma5", "ma20", "macd_dif", "macd_dea", "atr14", "ema13", "impulse", "macd_hist"],
                    rows=[[f"2026-10-{day:02}", 10, 12, 9, 11, 1000, 10000, 9 + .15*day,
                           10, day - 8, 0, .7, 10, 1, 1 if day < 8 else .25] for day in range(1, 16)],
                    meta={"adjust": "forward"})
            if p == '/api/ping':
                return jsonify(market={"session_phase": "closed", "is_trading_day": False, "is_live": False})
            return jsonify({})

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
        with subprocess.Popen([chrome, *flags, f"http://127.0.0.1:{server.server_port}/capture-test"],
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


if __name__ == "__main__":
    unittest.main()
