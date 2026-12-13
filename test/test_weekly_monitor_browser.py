"""Local-only browser acceptance through actual Flask login and an isolated DB."""
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import request
from werkzeug.serving import make_server

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_chart_browser import QuietHandler, chrome_binary, wait_for_browser


class WeeklyUITest(unittest.TestCase):
    def test_weekly_setup_and_switch(self):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("找不到 Chrome/Chromium")
            self.skipTest("找不到 Chrome/Chromium")
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED":"1"}))
        import app
        import security
        import trades

        home = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.object(trades, "_db_path", Path(home) / "week.db"))
        self.enterContext(patch.object(trades, "PBKDF2_ITERATIONS", 1000))
        self.enterContext(patch.object(security, "_login_attempts", {}))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        trades.init_db(trades._db_path)
        trades.create_user("week_operator", "test-password", is_admin=True)
        done, result = threading.Event(), []
        site = app.create_app()

        @site.before_request
        def offline():
            if request.path.startswith("/api/") and not request.path.startswith((
                "/api/auth/", "/api/admin/users", "/api/weekly/", "/api/trades",
                "/api/models", "/api/fees", "/api/ignore-reasons", "/api/signal-ignores",
                "/api/trade-reasons"
            )):
                return {}

        @site.get("/test-weekly")
        def host():
            runner = (HERE / "weekly_monitor_browser.js").read_text(encoding="utf-8")
            return ('<!doctype html><meta charset="utf-8"><iframe width="1280" height="920"></iframe>'
                    '<script>' + runner + '</script>')

        @site.post("/test-result")
        def report():
            result.append(request.get_json())
            done.set()
            return {}

        server = make_server("127.0.0.1", 0, site, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        flags = ["--headless=new", "--window-size=1360,1000", "--disable-gpu", "--no-first-run",
                 "--no-default-browser-check", "--disable-background-networking", "--no-proxy-server",
                 "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                 f"--user-data-dir={home}/browser"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            flags.append("--no-sandbox")
        with subprocess.Popen([chrome, *flags, f"http://127.0.0.1:{server.server_port}/test-weekly"],
                              stdout=subprocess.DEVNULL) as browser:
            try:
                self.assertTrue(wait_for_browser(done,browser,35), "页面测试未返回")
            finally:
                if browser.poll() is None:
                    browser.terminate()
                    try:
                        browser.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        browser.kill()
        self.assertEqual(result, [{"ok":True}])


if __name__ == "__main__":
    unittest.main()
