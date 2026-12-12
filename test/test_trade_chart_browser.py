"""真实交易编辑器写 SQLite，交易图表读取轻量接口并显示对应柱的标记和提示。"""
from datetime import date, timedelta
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


class TradeChartBrowserTest(unittest.TestCase):
    def test_edit_relocates_real_fill_on_kline_and_intraday(self):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("需要 Chrome 或 Chromium")
            self.skipTest("未安装 Chrome/Chromium")
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED": "1"}))
        import app
        import market
        import market_hours
        import pandas as pd
        import security
        import trades
        from api import trades as trade_api

        temp = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(patch.object(trades, "_db_path", temp / "trade.db"))
        self.enterContext(patch.object(trade_api, "_minute_days", market.TTLCache(ttl_seconds=60, max_entries=2)))
        self.enterContext(patch.object(market, "get_daily_bar", return_value={
            "low": 9, "high": 13, "open": 10, "close": 11, "volume": 1000}))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        trades.init_db()
        user = trades.create_user("chart_demo", "browser-pass")
        token, _ = trades.create_session(user)
        day = market_hours.last_trading_day(date.today() - timedelta(days=1)).date().isoformat()
        candles = pd.DataFrame({"low": [9.99], "high": [10.02], "volume": [400]},
                               index=pd.to_datetime([day + " 10:05"]))
        history = self.enterContext(patch.object(market, "fetch_af_history", return_value=candles))
        symbol = "600000.SH"
        row = trades.create_trade(user, {"name": "图表样本", "symbol": symbol, "status": "open",
            "entry_date": day, "entry_time": "10:03:27", "entry_price": 10, "quantity": 100,
            "entry_reason": "加仓"})
        fills = [
            ("09:57:12", "buy", 99), ("10:01:00", "buy", 101), ("10:01:05", "buy", 102),
            ("10:01:05", "sell", 103), ("10:07:47", "buy", 107), ("12:30:14", "buy", 112),
            ("15:00:00", "sell", 150), (None, "buy", 198),
        ] + [("10:05:33", "buy", 1000 + i) for i in range(80)]
        with patch.object(market, "get_daily_bars", return_value={day: {"low": 9, "high": 13, "volume": 1000}}):
            trades.create_trade(user, {"type": "batch", "symbol": symbol, "name": "逐笔边界样本",
                "legs": [dict(side=side, quantity=q, price=10.1254, date=day, time=t)
                         for t, side, q in reversed(fills)]})
        server_app = app.create_app()
        finished = threading.Event()
        results = []
        minute_labels = ["10:02", "10:03", "10:04", "10:05", "10:06", "13:01", "15:00"]

        @server_app.get("/trade-chart-test")
        def host():
            resp = make_response(f'<!doctype html><body data-day="{day}"><iframe id="chart" width="1200" '
                f'height="750" src="/?symbol={symbol}&period=1m"></iframe><iframe id="form" width="390" '
                'height="844" src="/trades.html"></iframe><script src="/trade-test.js"></script></body>')
            security.apply_session_cookie(resp, token)
            return resp

        @server_app.get("/trade-test.js")
        def runner():
            return send_file(TEST_DIR / "trade_chart_browser.js", mimetype="text/javascript")

        @server_app.post("/trade-result")
        def report():
            results.append(request.get_json())
            finished.set()
            return {}

        @server_app.before_request
        def offline_markets():
            path = request.path
            if not path.startswith("/api/") or path.startswith(("/api/auth/", "/api/trades")):
                return None
            if path in ("/api/trade-reasons", "/api/models", "/api/fees"):
                return None
            if path == "/api/kline":
                period = request.args.get("period", "1d")
                dates = {"1m": [day + " " + t for t in minute_labels],
                         "5m": [day + " 10:00", day + " 10:05", day + " 10:10"]}.get(period, [day])
                older = request.args.get("before")
                if older:
                    dates = [day + " 09:58"]
                return jsonify(symbol=request.args.get("symbol"), period=period, name="图表样本", has_more=period == "1m" and not older,
                    fields=["date","open","close","high","low","volume","amount"],
                    rows=[[d, 10, 11, 12, 9, 1000, 10000] for d in dates], meta={"adjust":"forward"})
            if path == "/api/intraday":
                return jsonify(symbol=symbol, period="1m", date=day, timestamp_phase="end", is_index=False,
                    fields=["time", "open", "high", "low", "close", "volume", "amount"],
                    rows=[[t, 10, 12, 9, 11, 1000, 10000] for t in minute_labels])
            return jsonify({})

        server = make_server("127.0.0.1", 0, server_app, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        flags = ["--headless=new", "--disable-gpu", "--window-size=1400,1050", "--no-first-run",
                 "--disable-background-networking", "--no-proxy-server", f"--user-data-dir={temp / 'chrome'}",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            flags.append("--no-sandbox")
        log = self.enterContext((temp / "browser.log").open("w+b"))
        with subprocess.Popen([chrome, *flags, f"http://127.0.0.1:{server.server_port}/trade-chart-test"],
                              stdout=subprocess.DEVNULL, stderr=log) as child:
            try:
                completed = wait_for_browser(finished, child, 45)
            finally:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
        log.seek(0)
        self.assertTrue(completed, log.read()[-2000:].decode(errors="replace"))
        self.assertEqual(results, [{"ok": True}], results)
        self.assertEqual(trades.get_trade(user, row["id"])["entry_time"], "10:04:15")
        self.assertEqual(history.call_args.args[3], "none")


if __name__ == "__main__":
    unittest.main()
