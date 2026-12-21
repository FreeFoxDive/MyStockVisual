"""真浏览器经过 Flask 登录、CSRF 与 SQLite；行情、任务和通知接口使用离线样本。"""

import json
import os
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from flask import Response, g, jsonify, request
from werkzeug.serving import make_server, WSGIRequestHandler

VISUAL = Path(__file__).resolve().parents[1]
if str(VISUAL) not in sys.path:
    sys.path.insert(0, str(VISUAL))

# CI already runs Node 22 for JavaScript unit tests. Use its WebSocket client
# to send native input without introducing a browser automation dependency.
CDP_MOUSE = """
const events = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const socket = new WebSocket(process.argv[1]);
const boxProbes = {
  boxPressed: '!!STATE.draw.boxDrag',
  boxMoved: `(() => {
    const drag = STATE.draw.boxDrag;
    return !!drag && drag.end.x < drag.start.x - 4 && drag.end.y < drag.start.y - 4;
  })()`,
};
let id = 0, probe;
function sendNext() {
  if (!events.length) {
    socket.close();
    return;
  }
  const { waitFor, ...params } = events.shift();
  probe = waitFor;
  if (probe) {
    if (!Object.hasOwn(boxProbes, probe)) throw Error('Unknown browser probe: ' + probe);
    // Observe the renderer without detaching the CDP client during pointer capture.
    const expression = `new Promise(resolve => {
      const deadline = performance.now() + 2500;
      function check() {
        if (${boxProbes[probe]}) resolve(true);
        else if (performance.now() >= deadline) resolve(false);
        else requestAnimationFrame(check);
      }
      check();
    })`;
    socket.send(JSON.stringify({ id: ++id, method: 'Runtime.evaluate',
      params: { expression, awaitPromise: true, returnByValue: true } }));
    return;
  }
  socket.send(JSON.stringify({ id: ++id, method: 'Input.dispatchMouseEvent', params }));
}
socket.addEventListener('open', sendNext);
socket.addEventListener('message', ({data}) => {
  const reply = JSON.parse(data);
  if (reply.id !== id) return;
  if (reply.error) throw Error(reply.error.message);
  if (probe && reply.result?.result?.value !== true) throw Error('Browser did not observe ' + probe);
  sendNext();
});
socket.addEventListener('error', event => {
  throw new Error('Chromium DevTools WebSocket failed: ' + process.argv[1], { cause: event.error });
});
"""


def chrome_binary():
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        if found := shutil.which(name):
            return found
    for root in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        candidate = Path(os.getenv(root, "")) / "Google/Chrome/Application/chrome.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def wait_for_browser(event, child, timeout):
    deadline = time.monotonic() + timeout
    while not event.is_set() and child.poll() is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        event.wait(min(0.1, remaining))
    return event.is_set()


class QuietHandler(WSGIRequestHandler):
    def log(self, *args):
        pass


class ChartBrowserTest(unittest.TestCase):
    def test_chart_drawings_history_and_bookmarks(self):
        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("VISUAL_REQUIRE_CHROME=1 但找不到 Chrome/Chromium")
            self.skipTest("未安装 Chrome/Chromium")
        node = shutil.which("node")
        if not node or subprocess.run(
                [node, "-e", "process.exit(typeof WebSocket === 'function' ? 0 : 1)"], check=False
        ).returncode:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("真实鼠标测试需要 Node 22+ 的 WebSocket")
            self.skipTest("真实鼠标测试需要 Node 22+ 的 WebSocket")
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED": "1"}))
        import app
        import security
        import trades

        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(trades, "_db_path", Path(temp.name) / "browser.db"))
        self.enterContext(patch.object(security, "_login_attempts", {}))
        self.enterContext(patch.object(app, "check_rate_limit", return_value=True))
        trades.init_db(trades._db_path)
        first = trades.create_user("chart_first", "browser-password")
        second = trades.create_user("chart_second", "browser-password")
        trades.set_search_history(first, [{"symbol": "111111.SZ", "name": "First 'A' <company>"}])
        trades.set_search_history(second, [{"symbol": "222222.SZ", "name": "Second company"}])
        for symbol, label in (("600000.SH", "A"), ("600001.SH", "B")):
            trades.save_chart_drawings(first, symbol, "1d", [
                {"id": label, "type": "hline", "points": [{"p": 10}]}])
        second_drawings = [{"id": "second-A", "type": "hline", "points": [{"p": 55}]}]
        trades.save_chart_drawings(second, "600000.SH", "1d", second_drawings)
        polyline = {"id": "saved-poly", "type": "poly", "style": {"color": "#409eff", "width": 2},
                    "points": [{"t": f"2026-10-{day:02}", "p": price, "off": day - 15}
                               for day, price in [(3, 9.4), (6, 10.6), (9, 9.5)]]}
        trades.save_chart_drawings(first, "600002.SH", "1d", [polyline])
        drill_symbol = "510300.SH"
        chan_symbol = "600004.SH"
        drill_ranges = {
            "1w": ("2026-10-02", "2026-10-22"),
            "1d": ("2026-09-28", "2026-10-16"),
            "30m": ("2026-10-08 10:00", "2026-10-12 15:00"),
            "5m": ("2026-10-08 10:05", "2026-10-12 14:30"),
            "1m": ("2026-10-08 10:01", "2026-10-08 10:15"),
        }
        second_minute_range = ("2026-10-15 10:00", "2026-10-16 15:00")
        second_five_minute_range = ("2026-10-12 14:25", "2026-10-13 10:00")
        drill_dates = {
            "1M": ["2026-08-31", "2026-09-30", "2026-10-30", "2026-11-30"],
            "1w": ["2026-09-25", "2026-10-02", "2026-10-09", "2026-10-16", "2026-10-22"],
            "1d": ["2026-09-25", "2026-09-28", "2026-09-29", "2026-09-30", "2026-10-08", "2026-10-09",
                   "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19"],
            "30m": ["2026-10-07 15:00", "2026-10-08 10:00", "2026-10-08 10:30", "2026-10-08 11:00",
                    "2026-10-09 14:30", "2026-10-12 14:00", "2026-10-12 14:30", "2026-10-12 15:00", "2026-10-13 10:00"],
            "5m": ["2026-10-08 10:00", "2026-10-08 10:05", "2026-10-08 10:10", "2026-10-08 10:15",
                   "2026-10-12 14:25", "2026-10-12 14:30", "2026-10-12 14:35"],
            "1m": [(datetime(2026, 10, 8, 9, 59) + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M")
                   for i in range(19)],
        }
        for period, anchors in {
            "1M": [("2026-09-30", 9.4), ("2026-10-30", 10.6)],
            "1w": [("2026-10-16", 10.6), ("2026-10-02", 9.4), ("2026-09-25", 10)],
            "1d": [("2026-10-08", 10.6), ("2026-10-12", 9.4), ("2026-10-15", 9.6), ("2026-10-16", 10.5),
                   ("2026-10-15", 10.9)],
            "30m": [("2026-10-08 10:30", 9.4), ("2026-10-12 14:30", 10.6), ("2026-10-13 10:00", 9.7)],
        }.items():
            drawings = [{
                "id": "drill-" + period, "type": "poly", "points": [{"t": t, "p": p} for t, p in anchors],
            }]
            if period == "1d":
                drawings.append({"id": "later-vline", "type": "vline",
                                 "points": [{"t": "2026-10-19", "p": 10, "off": -2}]})
            trades.save_chart_drawings(first, drill_symbol, period, drawings)
        trades.save_chart_drawings(first, drill_symbol, "5m", [{
            "id": "existing-normal", "type": "rect", "rectKind": "normal",
            "points": [{"t": "2026-10-08 10:00", "p": 9.5}, {"t": "2026-10-08 10:05", "p": 10.5}],
        }, {
            "id": "existing-zhongshu", "type": "rect", "rectKind": "zhongshu",
            "points": [{"t": second, "p": price} for second, price in zip(drill_ranges["5m"], (11.2, 9.1))],
        }, {
            "id": "inner-rectangle", "type": "rect", "rectKind": "normal", "text": "30 分钟 第 2 段",
            "points": [{"t": "2026-10-08 10:10", "p": 10.4}, {"t": "2026-10-12 14:25", "p": 9.8}],
        }])

        test_app = app.create_app()
        result, pages, writes = [], [], []
        responses = deque(maxlen=15)
        first_page = threading.Event()
        finished = threading.Event()
        fail_once = {"600001.SH"}
        fail_save_once = {"600001.SH"}
        history_failures = []
        drill_queries = []
        fail_drills_once = {"1M", "1w"}
        segment_pages = []
        premium_queries = []
        runner = Path(__file__).with_name("chart_browser.js").read_bytes()

        @test_app.post("/browser-result")
        def receive_result():
            result.append(request.get_json())
            finished.set()
            return {}, 200

        @test_app.get("/browser-runner.js")
        def browser_runner():
            return Response(runner, mimetype="text/javascript")

        @test_app.post("/browser-mouse")
        def browser_mouse():
            port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                tab = next(tab for tab in json.load(response)
                           if tab["type"] == "page" and tab["url"].startswith(request.host_url))
            subprocess.run([node, "-e", CDP_MOUSE, tab["webSocketDebuggerUrl"]],
                           input=json.dumps(request.get_json()), text=True, check=True, timeout=8)
            return {}, 200

        @test_app.after_request
        def attach_runner(response):
            responses.append((request.method, request.path, response.status_code))
            if request.path == "/api/drawings" and request.method == "PUT":
                body = request.get_json()
                if body["symbol"] not in ("600002.SH", drill_symbol, chan_symbol):
                    writes.append((body["symbol"], body.get("user_id"), g.user["id"], response.status_code))
            if response.mimetype == "text/html" and response.status_code == 200:
                pages.append(request.path)
                response.direct_passthrough = False
                response.set_data(response.get_data().replace(
                    b"</body>", b'<script src="/browser-runner.js"></script></body>'))
                first_page.set()
            return response

        @test_app.before_request
        def offline_fixtures():
            path = request.path
            if path == "/api/me/search-history":
                if g.user["id"] == first and request.method == "GET" and not history_failures:
                    history_failures.append(503)
                    return jsonify(error="temporary"), 503
                return None
            if path == "/api/me/panel-config":
                return None
            if not path.startswith("/api/") or path.startswith("/api/auth/"):
                return None
            symbol = request.args.get("symbol", "")
            if path in ("/api/drawings/drill", "/api/drawings/source", "/api/chan-lines", "/api/chan-lines/drill",
                        "/api/chan-lines/preferences"):
                return None
            if path == "/api/macd-ellipses":
                return None
            if path == "/api/drawings":
                if request.method == "GET" and symbol in fail_once:
                    fail_once.remove(symbol)
                    return jsonify(error="temporary"), 503
                if request.method == "PUT" and (symbol := request.get_json()["symbol"]) in fail_save_once:
                    fail_save_once.remove(symbol)
                    return jsonify(error="temporary"), 503
                return None
            if path == "/api/kline":
                period = request.args.get("period", "1d")
                if symbol == chan_symbol and period == "1d":
                    # 锯齿行情，转折相隔六根，足够在两种笔规则下生成已确认端点。
                    rows = []
                    day = datetime(2026, 5, 11)
                    while len(rows) < 60:
                        if day.weekday() < 5:
                            p = 10 + abs(len(rows) % 12 - 6)
                            rows.append([day.date().isoformat(), p, p + .1, p + .25, p - .25,
                                         100, 100 * p, p / 10 - 1.3, p / 10 - 1.2])
                        day += timedelta(days=1)
                    return jsonify(symbol=symbol, period=period, name="缠论交互样本", has_more=False,
                                   fields=["date", "open", "close", "high", "low", "volume",
                                           "amount", "macd_hist", "macd_dif"], rows=rows, count=len(rows),
                                   meta={"adjust": request.args.get("adjust", "forward"), "last_trade_date": rows[-1][0],
                                         "session_phase": "closed"})
                if symbol == chan_symbol and period == "30m":
                    assert request.args["chan"] == "1" and request.args["source_period"] == "1d"
                    start, end = request.args["segment_start"], request.args["segment_end"]
                    if request.args.get("segment_exact") != "1":
                        assert (start, end) == ("2026-05-19", "2026-05-27")
                        start, end = start + " 10:00", end + " 15:00"
                    # 区间两侧的预热柱振幅更大，区间内的最低、最高价恰好在首、末两根。
                    stamps = [f"2026-05-{day} {t}" for day in (19, 20, 21, 22, 25, 26, 27)
                              for t in ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")]
                    rows = [[t, 12, 12.1, 14, 10, 100, 1200] for t in stamps]
                    rows[0][4], rows[-1][3] = 8.5, 17.5
                    rows.insert(0, ["2026-05-18 15:00", 12, 12.1, 18, 6, 100, 1200])
                    rows.append(["2026-05-28 10:00", 12, 12.1, 20, 7, 100, 1200])
                    return jsonify(symbol=symbol, period=period, name="缠论下钻样本", has_more=False,
                                   fields=["date", "open", "close", "high", "low", "volume", "amount"],
                                   rows=rows, count=len(rows), segment_window={"first": start, "last": end},
                                   segment_more={"before": False, "after": False},
                                   meta={"adjust": "forward", "session_phase": "closed"})
                if symbol == drill_symbol and period in drill_dates:
                    payload = {
                        "symbol": symbol, "period": period, "name": symbol, "has_more": False, "is_etf": True,
                        "fields": ["date", "open", "close", "high", "low", "volume", "amount"],
                        "rows": [[t, 10, 10.1, 12 if i == 3 else 11, 8 if i == 4 else 9, 100, 1010]
                                 for i, t in enumerate(drill_dates[period])],
                        "meta": {"adjust": "forward", "session_phase": "closed"},
                    }
                    if source_period := request.args.get("source_period"):
                        if period == "1d":
                            payload["warmup_closes"] = [10.1] * 249
                        if trades.DRAWING_PARENT_PERIODS.get(source_period) == period:
                            assert request.args["segment_exact"] == "1"
                            payload["segment_window"] = {"first": request.args["segment_start"],
                                                         "last": request.args["segment_end"]}
                            if period == "1d" and request.args["segment_end"] == "2026-10-16":
                                if request.args.get("segment_next") == "1":
                                    payload["segment_window"]["last"] = "2026-10-19"
                                else:
                                    payload["rows"].pop()  # The initial window ends at the saved anchor.
                            payload["segment_more"] = {"before": True, "after": True}
                            return jsonify(payload)
                        drill_queries.append((source_period, period, request.args["segment_start"], request.args["segment_end"]))
                        if source_period in fail_drills_once:
                            fail_drills_once.remove(source_period)
                            return jsonify(error="测试用历史行情失败"), 503
                        payload["segment_window"] = dict(zip(("first", "last"), drill_ranges[period]))
                        payload["segment_more"] = {"before": True, "after": True}
                        if period == "5m" and request.args["segment_end"] == "2026-10-13 10:00":
                            payload["segment_window"] = dict(zip(("first", "last"), second_five_minute_range))
                            payload["rows"].append(["2026-10-13 10:00", 10, 10.1, 11, 9, 100, 1010])
                        if period == "30m" and (request.args["segment_start"] == "2026-10-15"
                                                or request.args.get("segment_exact") == "1"):
                            payload["segment_window"] = dict(zip(("first", "last"), second_minute_range))
                            payload["rows"].extend(
                                [stamp, 10, 10.1, high, low, 100, 1010]
                                for stamp, high, low in (
                                    ("2026-10-14 15:00", 14, 7), (second_minute_range[0], 11, 9.2),
                                    ("2026-10-15 15:00", 10.8, 9.1), (second_minute_range[1], 10.9, 9),
                                    ("2026-10-19 10:00", 14, 7),
                                )
                            )
                        if request.args.get("segment_exact") == "1":
                            payload["segment_window"] = {"first": request.args["segment_start"],
                                                         "last": request.args["segment_end"]}
                            if period == "1w" and payload["segment_window"]["last"] == "2026-10-22":
                                payload["segment_window"]["last"] = drill_dates["1w"][-1]
                        if period == "1d":
                            payload["rows"].pop()
                            payload["meta"]["deferred"] = ["premium"]
                    for side in ("before", "after"):
                        if cursor := request.args.get("segment_" + side):
                            segment_pages.append((period, side, cursor))
                            assert request.args.get("verify") == "client"
                            assert not {"anchor_close", "anchor_prev_close", "anchor_prev_date"}.intersection(request.args)
                            payload.update(anchor_time=cursor, anchor_close=10.1)
                            if period == "1w" and side == "after" and cursor == "2026-10-22":
                                drill_dates["1w"][-1] = "2026-10-23"
                                payload.update(previous_time="2026-10-16", previous_close=10.1,
                                               anchor_time="2026-10-23", anchor_close=10.5,
                                               anchor_row=["2026-10-23", 10, 10.5, 11, 8, 150, 1510],
                                               rows=[["2026-10-30", 10.5, 10.6, 11, 9, 100, 1010]])
                                break
                            stamp = datetime.fromisoformat(cursor)
                            if side == "after" and period == "5m":
                                offset = timedelta(minutes=5)
                            elif period == "1m":
                                offset = timedelta(minutes=-1 if side == "before" else 1)
                            elif period == "1w":
                                offset = timedelta(weeks=-1 if side == "before" else 1)
                            else:
                                offset = timedelta(days=-1 if side == "before" else 3 if period == "1d" else 1)
                            page_stamp = (stamp + offset).strftime("%Y-%m-%d" if period in ("1d", "1w") else "%Y-%m-%d %H:%M")
                            payload["rows"] = [[page_stamp, 10, 10.1, 11, 9, 100, 1010]]
                            break
                    return jsonify(payload)
                rows = [[f"2026-10-{i:02}", 10, 10.1, 11, 9, 100, 1010] for i in range(1, 16)]
                if symbol == "600002.SH":
                    for row in rows[1:-1]:
                        row[3:5] = [10.2, 9.8]
                    rows[1][3] = 10.37  # 指针在第 6 根时，最高价在左边第 4 根。
                return jsonify(symbol=symbol, name=symbol, period=request.args.get("period", "1d"),
                               fields=["date", "open", "close", "high", "low", "volume", "amount"],
                               warmup_closes=[10.1] * 249 if symbol == "600002.SH" else [],
                               rows=rows, meta={"adjust": "forward", "last_trade_date": "2026-10-15",
                                                "session_phase": "closed"}, count=len(rows), has_more=False)
            if path == "/api/kline/deferred" and symbol == drill_symbol:
                first_date, last_date = request.args.get("from"), request.args.get("to")
                premium_queries.append((first_date, last_date))
                return jsonify(premium={"ready": True, "dates": [first_date, last_date], "values": [1.0, 2.5],
                                        "generated_at": 100, "max_age_sec": 60})
            if path == "/api/ping":
                return jsonify(market={"session_phase": "closed", "is_trading_day": False, "is_live": False})
            if path == "/api/stock-info":
                return jsonify(symbol=symbol, name=symbol)
            if path == "/api/depth":
                return jsonify(symbol=symbol, depth=None)
            return jsonify({})

        server = make_server("127.0.0.1", 0, test_app, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        flags = ["--headless=new", "--remote-debugging-port=0", "--window-size=1700,1000", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                 "--disable-popup-blocking",
                 "--disable-background-networking", "--disable-component-update", "--no-proxy-server",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--enable-logging=stderr"]
        if sys.platform.startswith("linux"):
            flags.append("--disable-dev-shm-usage")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            flags.append("--no-sandbox")

        url = f"http://127.0.0.1:{server.server_port}/monitor.html"
        failures = []
        # 仅在首个 HTML 尚未送达时重启。浏览器进入用例后，交互失败和超时直接报错。
        for attempt in (1, 2):
            profile = Path(temp.name) / f"profile-{attempt}"
            log_path = Path(temp.name) / f"chrome-{attempt}.log"
            command = [chrome, *flags, f"--user-data-dir={profile}", url]
            with log_path.open("wb") as stderr, subprocess.Popen(
                    command, stdout=subprocess.DEVNULL, stderr=stderr) as child:
                try:
                    loaded = wait_for_browser(first_page, child, 20)
                    completed = loaded and wait_for_browser(finished, child, 45)
                    exit_code = child.poll()
                finally:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
            if completed and result == [{"ok": True}]:
                break
            log_tail = log_path.read_bytes()[-4000:].decode("utf-8", errors="replace")
            failures.append(f"第 {attempt} 次，进程状态 {exit_code}，最近 HTTP 响应 {list(responses)}\n{log_tail}")
            if completed:
                self.fail(f"浏览器用例失败，结果 {result}，历史请求 {segment_pages}\n" + "\n".join(failures))
            if first_page.is_set():
                self.fail(f"浏览器交互未完成，已加载 {pages}\n" + "\n".join(failures))
        else:
            self.fail(f"浏览器未加载首个 HTML 页面（{chrome}，{url}）\n" + "\n".join(failures))
        self.assertEqual(writes, [
            ("600001.SH", first, first, 503), ("600001.SH", first, first, 200),
            ("600000.SH", first, second, 409),
        ])
        self.assertEqual(history_failures, [503])
        self.assertIn("600000.SH", [entry["symbol"] for entry in trades.get_search_history(first)])
        self.assertEqual(trades.get_chart_drawings(first, "600000.SH", "1d")[0]["points"][0]["p"], 10)
        self.assertEqual(trades.get_chart_drawings(first, "600001.SH", "1d")[0]["points"][0]["p"], 12)
        self.assertEqual(trades.get_chart_drawings(second, "600000.SH", "1d"), second_drawings)
        [chan], revision = trades.chan_line_snapshot(first, chan_symbol, "1d")
        self.assertGreaterEqual(revision, 4)
        self.assertEqual((chan["rule"], chan["start"]), ("old", "2026-05-13"))
        self.assertEqual(trades.chan_line_snapshot(first, chan_symbol, "1w")[0], [])
        [copied] = trades.get_chart_drawings(first, chan_symbol, "1d")
        self.assertEqual(copied["type"], "poly")
        self.assertNotEqual(copied["id"], chan["id"])
        self.assertGreaterEqual(len(copied["points"]), 3)
        [chan_rect] = trades.get_chart_drawings(first, chan_symbol, "30m")
        self.assertTrue(chan_rect["coverBars"])
        self.assertEqual(chan_rect["rectKind"], "normal")
        self.assertEqual(chan_rect["style"]["color"], "#f56c6c")
        self.assertEqual([pt["p"] for pt in chan_rect["points"]], [17.5, 8.5])
        self.assertEqual(trades.get_chart_drawings(second, chan_symbol, "30m"), [])
        [edited_polyline] = trades.get_chart_drawings(first, "600002.SH", "1d")
        self.assertEqual(edited_polyline["id"], polyline["id"])
        self.assertEqual(edited_polyline["style"]["color"], polyline["style"]["color"])
        self.assertEqual([point["t"] for point in edited_polyline["points"]],
                         [f"2026-10-{day:02}" for day in (1, 2, 3, 6, 9, 11, 13)])
        self.assertIn(("1M", "1w", "2026-09-30", "2026-10-30"), drill_queries)
        self.assertEqual(drill_queries.count(("1M", "1w", "2026-09-25", "2026-10-22")), 1)
        self.assertIn(("1w", "1d", "2026-10-02", "2026-10-16"), drill_queries)
        self.assertIn(("1d", "30m", "2026-10-08", "2026-10-12"), drill_queries)
        self.assertEqual(drill_queries.count(("1d", "30m", "2026-10-15", "2026-10-16")), 2)
        self.assertIn(("1d", "30m", *second_minute_range), drill_queries)
        self.assertIn(("30m", "5m", "2026-10-08 10:30", "2026-10-12 14:30"), drill_queries)
        self.assertIn(("5m", "1m", "2026-10-08 10:05", "2026-10-08 10:15"), drill_queries)
        self.assertEqual({(period, side) for period, side, _ in segment_pages},
                         {(period, side) for period in drill_ranges for side in ("before", "after")})
        self.assertEqual([cursor for period, side, cursor in segment_pages if (period, side) == ("5m", "after")],
                         ["2026-10-12 14:35", "2026-10-12 14:40"])
        self.assertIn(("2026-09-25", "2026-10-16"), premium_queries)
        for period, expected in (
            ("1w", [("月K 第 1 段", "#f56c6c", ("2026-09-25", "2026-10-22"), (12, 8))]),
            ("1d", [("周K 第 2 段", "#f56c6c", drill_ranges["1d"], (12, 8))]),
            ("30m", [("日K 第 2 段", "#67c23a", drill_ranges["30m"], (12, 8)),
                     ("日K 第 4 段", "#f56c6c", second_minute_range, (11, 9))]),
            ("5m", [("30 分钟 第 2 段", "#67c23a", second_five_minute_range, (11, 8))]),
            ("1m", [("5 分钟 第 1 段", "#f56c6c", drill_ranges["1m"], (12, 8))]),
        ):
            rectangles = [d for d in trades.get_chart_drawings(first, drill_symbol, period) if d.get("coverBars")]
            self.assertEqual(len(rectangles), len(expected))
            for rectangle, (title, color, dates, prices) in zip(rectangles, expected):
                self.assertEqual(rectangle["rectKind"], "normal")
                self.assertEqual(rectangle["text"], title)
                parent = {"1w": "1M", "1d": "1w", "30m": "1d", "5m": "30m", "1m": "5m"}[period]
                self.assertEqual(rectangle["sourceDrawingId"], "drill-" + parent)
                self.assertEqual(len(json.loads(rectangle["sourceSegmentKey"])), 4)
                self.assertEqual(rectangle["style"]["color"], color)
                self.assertEqual([(pt["t"], pt["p"]) for pt in rectangle["points"]], list(zip(dates, prices)))
        second_symbols = [entry["symbol"] for entry in trades.get_search_history(second)]
        self.assertIn("222222.SZ", second_symbols)
        self.assertNotIn("111111.SZ", second_symbols)
        self.assertNotIn("999999.SZ", second_symbols)
