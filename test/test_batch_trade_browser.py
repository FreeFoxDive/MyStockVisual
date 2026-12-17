"""真实浏览器、离线接口，验证长批次核对保存、各页布局与共用弹窗。"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from flask import Flask, jsonify, request, send_file
from werkzeug.serving import make_server

TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR))
from test_chart_browser import QuietHandler, chrome_binary, wait_for_browser
import trades
from trades import DEFAULT_FEES

BROWSER_TIMEOUT_SECONDS = 45


class BatchTradeBrowserTest(unittest.TestCase):
    def test_page_layouts(self):
        user = {"id": 7, "username": "OfflineAccountTesting_0123456789", "is_admin": True}
        history = {
            "id": 12345678, "status": "done", "mode": "and", "price_mode": "close",
            "done_at": "2026-12-14T15:32:09", "n_results": 1,
            "conditions": [{"metric": "price", "label": "现价", "op": ">=", "value": 10}],
        }
        self.run_page("page_layout_browser.js", {
            "auth/me": user,
            "admin/users": [user],
            "models": [{"id": 1, "name": "周频样例", "active": True}],
            "trade-reasons": {"entry": [], "exit": []},
            "trades/stats": {"summary": {}, "series": {}, "open_positions": []},
            "trades": {"trades": [], "total": 0},
            "analysis/quant": {
                "summary": {"end_equity": 1234567890.12},
                "curve": {"dates": ["2026-12-11", "2026-12-14"], "nav": [1, 1.01],
                          "pos_pct": [10, 20], "drawdown": [0, 0]},
                "monthly": [{"month": "2026-12", "return_pct": 1.0, "pnl": 100}],
            },
            "weekly/account": {"accounts": [{
                "strategy": "broad", "position_mode": "equal_weight", "model_id": 1,
                "model_name": "周频样例", "trades": [], "cash_confirmed": True,
                "holdings": [{"symbol": "510300.SH", "qty": 100}],
            }]},
            "weekly/keys": {"keys": []},
            "factors/status": {"state": "done", "snapshot_day": "2026-12-14", "bars_count": 250},
            "screener/metrics": {"groups": [{"group": "行情", "metrics": [{"key": "price", "label": "现价"}]}]},
            "screener/status": {"recent": [history], "current": history},
            "screener/runs/12345678": {
                **history, "results": [{"symbol": "600000.SH", "name": "离线标的", "close": 11, "hit_count": 1}],
            },
            "monitor/overview": {"is_admin": False, "monitor_enabled": True,
                                 "status": {"running": True, "n_symbols": 126}},
        }, scenario="pages")

    def test_chandelier_batch(self):
        first = {"id": 101, "side": "buy", "date": "2024-03-01", "price": 10, "quantity": 100}
        batch = {
            "id": 73, "type": "batch", "status": "open", "symbol": "600000.SH", "name": "离线样本",
            "entry_date": first["date"], "entry_price": 12, "quantity": 100, "model_id": 1,
            "exit_mode": "chandelier", "atr_n": 0.5, "stop_loss": 11.25, "breakeven": 12.3,
            "legs": [first, {**first, "id": 102, "price": 14}, {**first, "id": 103, "price": 17, "side": "sell"}],
        }
        records = [batch,
                   {**batch, "id": 74, "type": "simple", "legs": None, "entry_price": 10,
                    "stop_loss": 9.25, "breakeven": 10.3},
                   {**batch, "id": 75, "atr_n": None, "take_profit": 15, "stop_loss": 10, "breakeven": 12}]
        self.run_page("batch_trade_browser.js", {
            "auth/me": {"username": "offline"},
            "models": [{"id": 1, "name": "吊灯", "active": True, "exit_mode": "chandelier"},
                       {"id": 2, "name": "周频", "active": True, "exit_mode": "chandelier", "weekly_strategy": "stock"}],
            "trade-reasons": {"entry": [], "exit": []},
            "trades/stats": {"summary": {}, "series": {}, "open_positions": []},
            "trades": {"trades": records, "total": len(records)},
            "search": {"results": [{"name": batch["name"], "symbol": batch["symbol"]}]},
        }, scenario="chandelier")

    def test_financing(self):
        simple = {
            "id": 74, "type": "simple", "symbol": "600000.SH", "name": "离线样本", "status": "open",
            "entry_price": 10, "quantity": 3600, "entry_date": "2024-03-01", "entry_reason": "加仓",
            "financing_rate": 0.0699, "fees": 26.33, "fee_breakdown": {"financing_interest": 20.97},
        }
        first = {"side": "buy", "price": 10, "quantity": 3600, "date": simple["entry_date"]}
        legs = [
            {**first, "id": 101, "financing_rate": 0.0699},
            {**first, "id": 102, "date": "2024-03-04"},
            {**first, "id": 103, "side": "sell", "date": "2024-03-04"},
        ]
        batch = {**simple, "id": 73, "type": "batch", "financing_rate": None,
                 "fees": 55.05, "pnl": -55.05, "legs": legs}
        records = [
            batch,
            simple,
            {**simple, "id": 75, "status": "closed", "exit_date": "2024-03-04", "exit_price": 10,
             "exit_reason": "减仓", "fees": 49.69, "pnl": -49.69, "return_pct": -0.14},
            {**batch, "id": 76, "financing_time_warning": "历史融资记录需要补齐 2024-03-04 的成交时间。",
             "legs": [legs[0], {**legs[1], "financing_rate": 0.07, "time": "10:04"}, legs[2]]},
            {**batch, "id": 77, "status": "closed", "quantity": 0, "exit_date": "2024-03-05", "exit_price": 10,
             "legs": [{**legs[0], "quantity": 1100}, {**legs[1], "side": "sell", "quantity": 200},
                      {**legs[2], "date": "2024-03-05", "quantity": 900}],
             "gross_pnl": 0, "pnl": -28.88, "fees": 28.875, "return_pct": -0.26,
             "fee_breakdown": {"financing_interest": 8.155, "financing_interest_display": 8.16,
                               "total": 28.875, "total_display": 28.88}},
            {**batch, "id": 78, "quantity": 5400, "legs": [
                {**first, "id": 105, "quantity": 1800},
                {**legs[0], "id": 106, "quantity": 1800},
                {**legs[0], "id": 107, "quantity": 1800, "time": "13:20"},
            ]},
        ]
        self.run_page("batch_trade_browser.js", {
            "auth/me": {"username": "offline"}, "models": [],
            "fees": {"fees": {**DEFAULT_FEES, "financing_rate": 0.07}},
            "trade-reasons": {"entry": ["加仓"], "exit": ["减仓"]},
            "trades/stats": {"summary": {"total_fees": 78.57, "total_financing_interest": 29.13},
                             "series": {}, "open_positions": [r for r in records if r["status"] == "open"]},
            "trades": {"trades": records, "total": len(records)},
        }, scenario="financing")

    def test_mixed_batch_valuation(self):
        day = "2025-12-05"
        mixed = [
            dict(side="buy", date="2025-12-04", price=10, quantity=1000),
            dict(side="buy", date=day, price=10.50, quantity=1000, financing_rate=0.0699),
            dict(side="buy", date=day, price=10.11, quantity=1000),
            dict(side="sell", date=day, price=10.30, quantity=500),
        ]
        reopened = [
            dict(side="buy", date=day, price=2.50, quantity=400, financing_rate=0.0699),
            dict(side="sell", date=day, price=2.50, quantity=400),
            dict(side="buy", date=day, price=2.50, quantity=200),
        ]
        with mock.patch.object(trades, "_today_iso", return_value="2025-12-08"):
            records = []
            for tid, symbol, legs in ((1, "000001.SZ", mixed), (2, "513100.SH", reopened)):
                qty, avg, _ = trades.batch_position(legs)
                row = dict(id=tid, symbol=symbol, name=symbol, type="batch", status="open", legs=legs,
                           entry_date=legs[0]["date"], entry_price=avg, quantity=qty)
                records.append(trades._row_to_dict(row, DEFAULT_FEES))
        self.run_page("batch_trade_browser.js", {
            "auth/me": {"username": "offline"}, "models": [], "fees": {"fees": DEFAULT_FEES},
            "trade-reasons": {"entry": [], "exit": []},
            "trades/stats": {"summary": {}, "series": {}, "open_positions": records},
            "trades": {"trades": records, "total": len(records)},
            "quotes": {"000001.SZ": {"last_price": 10.30}, "513100.SH": {"last_price": 2.50}},
        }, scenario="valuation")

    def test_long_batch_review_and_save(self):
        legs = [{
            "id": i + 1000, "side": "buy" if i % 2 else "sell", "price": 10 + i / 100,
            "quantity": 100, "date": "2024-03-01", "time": f"10:{i // 60:02}:{i % 60:02}",
            "reason": "加仓" if i % 2 else "减仓", "note": f"成交记录 {i}",
        } for i in range(1, 81)]
        for leg in legs[:4]:
            leg["note"] += "NoBreakTradeNote" * 25
        trade = {
            "id": 73, "type": "batch", "symbol": "600000.SH", "name": "离线样本",
            "status": "closed", "entry_price": 10.01, "entry_date": "2024-03-01",
            "exit_price": 10.8, "exit_date": "2024-03-01", "quantity": 0, "legs": legs, "model_id": 1,
            "pnl": 1234567.89, "return_pct": 12.34,
        }
        simple = {
            "id": 74, "type": "simple", "symbol": "000001.SZ", "name": "长名称" + "LongFundName" * 20,
            "status": "closed", "quantity": 1000000, "entry_price": 10, "exit_price": 8.765,
            "pnl": -1235000, "return_pct": -12.35,
            "entry_date": "2024-03-01", "exit_date": "2024-03-04", "model_id": 2,
            "entry_reason": "历史买入理由", "entry_note": "长备注 <文本> " * 25,
            "exit_reason": "卖出理由" * 35, "exit_note": "LongExitNote" * 40,
        }
        repo = {
            "id": 75, "type": "reverse_repo", "symbol": "204001.SH", "name": "沪市逆回购" * 30,
            "status": "open", "quantity": 1000, "entry_price": 2.3, "repo_days": 1,
            "interest": 0.06, "fees": 0.01, "pnl": 0.05,
            "entry_date": "2024-03-01", "exit_date": "2024-03-04",
            "entry_reason": "闲钱短期理财", "entry_note": "旧记录逆回购备注 <保留>\n" + "LegacyRepoNote" * 30,
        }
        records = [trade, simple, repo, {**repo, "id": 76, "exit_date": "2099-01-01"},
                   {**simple, "id": 77, "status": "open", "exit_date": None, "exit_price": None,
                    "model_id": None, "pnl": None, "return_pct": None}]
        data = {
            "auth/me": {"username": "offline"},
            "fees": {"fees": DEFAULT_FEES},
            "models": [
                {"id": 1, "name": "趋势模型", "active": True, "hold_days": 10},
                {"id": 2, "name": "历史模型", "active": False, "hold_days": 5},
            ],
            "trade-reasons": {"entry": ["加仓"], "exit": ["减仓"]},
            "trades/stats": {
                "summary": {"total_pnl": 1234567.89, "total_return_pct": 12.34},
                "series": {"week": [{"label": "2024-W09", "pnl": 1234567.89, "count": 1, "win_rate": 100}]},
                "open_positions": [records[-1]],
            },
            "trades": {"trades": records, "total": len(records)},
            "search": {"results": [{"name": trade["name"], "symbol": trade["symbol"]}]},
        }
        # 布局巡检和两轮 80 笔编辑各自计时，避免慢速 CI 上累计用时耗尽同一个限额。
        for scenario in ("layout", "desktop", "mobile"):
            with self.subTest(scenario=scenario):
                self.run_page("batch_trade_browser.js", data, scenario=scenario)

    def test_shared_dialogs(self):
        self.run_page("dialog_browser.js", {
            "auth/me": {"username": "offline", "is_admin": True},
            "admin/users": [{"id": 7, "username": "离线样本<test>"}],
            "models": [{"id": 1, "name": "趋势模型", "active": True}],
            "monitor/overview": {
                "trendline_monitors": [{"symbol": "600000.SH", "drawing_id": "sample"}],
                "price_alerts": [{"symbol": "600000.SH", "id": 12, "enabled": True}],
            },
        })

    def run_page(self, script, data, *, scenario="dialogs"):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("VISUAL_REQUIRE_CHROME=1 但找不到 Chrome/Chromium")
            self.skipTest("未安装 Chrome/Chromium")

        app = Flask(__name__, static_folder=str(TEST_DIR.parent / "static"), static_url_path="")
        finished = threading.Event()
        results = []

        @app.get("/")
        def host():
            return ('<!doctype html><meta charset="utf-8"><title>Batch trade test</title>'
                    f'<iframe id="viewport" data-scenario="{scenario}" style="border:0" width="1280" height="800"></iframe>'
                    '<script src="/runner.js"></script>')

        @app.get("/runner.js")
        def runner():
            return send_file(TEST_DIR / script, mimetype="text/javascript")

        @app.get("/api/<path:path>")
        def api(path):
            if scenario == "pages" and path == "auth/me" and request.referrer == request.host_url + "login.html":
                return jsonify(error="未登录"), 401
            if scenario == "financing" and path == "trades/stats":
                deduct = request.args.get("deduct_fees") == "1"
                summary = data[path]["summary"] if deduct else {}
                return jsonify({**data[path], "summary": {**summary, "deduct_fees": deduct}})
            return jsonify(data.get(path, {}))

        @app.post("/result")
        def report():
            results.append(request.get_json())
            finished.set()
            return {}

        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            flags = ["--headless=new", "--window-size=1440,1000", "--disable-gpu", "--no-first-run",
                     "--no-default-browser-check", "--disable-background-networking", "--no-proxy-server",
                     "--disable-component-update", "--enable-logging=stderr",
                     "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                     f"--user-data-dir={profile}"]
            if sys.platform.startswith("linux"):
                flags.append("--disable-dev-shm-usage")
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                flags.append("--no-sandbox")
            log_path = Path(profile) / "chrome.log"
            with log_path.open("wb") as log, subprocess.Popen(
                    [chrome, *flags, f"http://127.0.0.1:{server.server_port}/"],
                    stdout=subprocess.DEVNULL, stderr=log) as browser:
                try:
                    completed = wait_for_browser(finished, browser, BROWSER_TIMEOUT_SECONDS)
                    status = browser.poll()
                finally:
                    if browser.poll() is None:
                        browser.terminate()
                        try:
                            browser.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            browser.kill()
                            browser.wait()
            if not completed:
                reason = (f"等待结果超过 {BROWSER_TIMEOUT_SECONDS} 秒" if status is None
                          else f"浏览器提前退出 (exit {status})")
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                console = [line for line in lines if "CONSOLE" in line]
                self.fail(f"{script} [{scenario}] {reason}\n" + "\n".join((console or lines)[-10:]))
            self.assertEqual(results, [{"ok": True}], scenario)
