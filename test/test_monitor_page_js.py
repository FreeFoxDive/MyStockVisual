# -*- coding: utf-8 -*-
"""监控页 (monitor.html) 前端测试: 告警标签覆盖 + 价格监控区块结构 + condText 行为。

关键回归点:
  * ALERT_LABELS 必须覆盖 monitor.py 会写入 monitor_alerts 的全部 alert_type,
    否则「最近告警」表/持仓「最近触发」列直接显示英文原文
    (trendline_break / price_alert / hold_exit_am / hold_exit_pm 曾漏标);
  * 监控页必须有价格监控区块 (趋势线跌破列表 + 条件预警列表) 及其渲染与管理函数;
  * condText 把规则数组渲染为「现价 ≥ 10.5 且 涨跌幅% ≤ -3」。

运行:
    venv/Scripts/python.exe -u visual/test/test_monitor_page_js.py
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
MONITOR_HTML = _VISUAL_DIR / "static" / "monitor.html"
INDEX_HTML = _VISUAL_DIR / "static" / "index.html"
MONITOR_PY = _VISUAL_DIR / "monitor.py"

# monitor.py 写入 monitor_alerts.alert_type 的全部取值:
# DAILY_ONCE ∪ ACCEL_TYPES ∪ {price_alert, trendline_break, trendline_break_up}。
# 吊灯持仓另有 ch_stop / ch_close_1449 / ch_close_1454。
# 到期提醒的 alert_type 是时段槽 hold_exit_am/pm, 而非 hold_expire (后者从未落库)。
EXPECTED_ALERT_TYPES = {
    "sl_breached", "tp_reached", "breakeven_hit", "be_broken", "limit_up_sealed",
    "hold_exit_am", "hold_exit_pm", "accel_down", "accel_up",
    "trendline_break", "trendline_break_up", "price_alert", "risk_missing",
    "ch_stop", "ch_pending", "ch_close_1449", "ch_close_1454", "ch_close_final", "ch_close_clear",
}
# 选股任务的通知类型 (写库在 api/screener.py, 与持仓告警同一张 monitor_alerts 表)
SCREENER_ALERT_TYPES = {"screener_start", "screener_progress", "screener_done",
                        "screener_error"}
FACTOR_ALERT_TYPES = {"factors_build_start", "factors_build_done", "factors_build_error"}
# 历史遗留标签 (从未落库的旧类型), 允许保留以示兼容
LEGACY_LABEL_KEYS = {"hold_expire"}

# 监控页价格监控区块的两个表格体与渲染/操作函数
PRICE_SECTION_TOKENS = ('id="price-section"', 'id="tl-tbody"', 'id="pa-tbody"')
PRICE_SECTION_FNS = ("condText", "renderTrendlineMonitors", "renderPriceAlerts",
                     "stopTrendlineMonitor", "togglePriceAlert", "deletePriceAlert")


def _extract_fn(src: str, name: str) -> str:
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        raise AssertionError(f"monitor.html 中找不到 function {name}")
    start = src.index("{", m.end() - 1)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    raise AssertionError(f"function {name} 大括号不配对")


def _extract_const(src: str, name: str) -> str:
    m = re.search(r"const\s+" + re.escape(name) + r"\s*=\s*\{.*?\}\s*;", src, re.S)
    if not m:
        raise AssertionError(f"monitor.html 中找不到 const {name}")
    return m.group(0)


def _object_keys(body: str) -> set:
    return set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*:", body))


class MonitorPageStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = MONITOR_HTML.read_text(encoding="utf-8")

    def test_title_renamed_to_monitor_center(self):
        self.assertIn("<title>🛡 监控中心 — Visual</title>", self.src)
        self.assertIn('<span class="title">🛡 监控中心</span>', self.src)

    def test_index_entry_button_renamed(self):
        idx = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('id="monitor-entry"', idx, "index.html 应保留 monitor-entry 入口")
        # 顶栏按钮文案收短为「监控」; 全称留在 title 里 (悬浮可见)
        i = idx.index('id="monitor-entry"')
        open_tag = idx[i:idx.index(">", i)]
        body = idx[idx.index(">", i) + 1:idx.index("</button>", i)]
        self.assertIn('<span class="nav-txt">监控</span>', body, "文字层收短为「监控」")
        self.assertNotIn("监控中心", body, "顶栏文案应收短 (全称只在 title/aria-label)")
        self.assertIn("监控中心", open_tag, "monitor-entry 的 title 应保留全称")
        # 图标/文字两层: 平板/手机只显示图标层 (见 test_home_toolbar_js 的平板口径),
        # 文字层一藏按钮就没有可读文字了 —— 无障碍名必须写在标签上
        self.assertIn('<span class="nav-ico"', body)
        self.assertIn('aria-label="监控中心"', open_tag)

    def test_alert_labels_cover_backend_types(self):
        keys = _object_keys(_extract_const(self.src, "ALERT_LABELS"))
        missing = (EXPECTED_ALERT_TYPES | SCREENER_ALERT_TYPES | FACTOR_ALERT_TYPES) - keys
        self.assertFalse(missing, f"ALERT_LABELS 缺少后端会落库的告警类型: {sorted(missing)}")
        self.assertLessEqual(keys - EXPECTED_ALERT_TYPES - SCREENER_ALERT_TYPES - FACTOR_ALERT_TYPES,
                             LEGACY_LABEL_KEYS,
                             "ALERT_LABELS 出现未知类型 (拼写错误?)")

    def test_screener_alert_types_exist_in_backend(self):
        # 选股通知写库在 api/screener.py, 标签表与后端同样不能漂移
        py = (_VISUAL_DIR / "api" / "screener.py").read_text(encoding="utf-8")
        for t in SCREENER_ALERT_TYPES:
            self.assertIn(f'"{t}"', py, f"api/screener.py 中找不到告警类型 {t}")
        fac = (_VISUAL_DIR / "factors.py").read_text(encoding="utf-8")
        for t in FACTOR_ALERT_TYPES:
            self.assertIn(f'"{t}"', fac, f"factors.py 中找不到告警类型 {t}")

    def test_expected_types_actually_exist_in_monitor_py(self):
        # 防止标签表与后端实现漂移: 每个预期类型都必须出现在 monitor.py 源码中
        py = MONITOR_PY.read_text(encoding="utf-8")
        for t in EXPECTED_ALERT_TYPES:
            self.assertIn(f'"{t}"', py, f"monitor.py 中找不到告警类型 {t}")

    def test_price_monitoring_sections_present(self):
        for token in PRICE_SECTION_TOKENS:
            self.assertIn(token, self.src, token)
        # 两张表的表头文案
        for head in ("突破幅度", "复权", "条件 (AND)", "状态"):
            self.assertIn(head, self.src, head)
        for fn in PRICE_SECTION_FNS:
            self.assertIn(f"function {fn}", self.src, fn)

    def test_symbol_column_has_one_rendering_rule(self):
        """四张表的「标的」列必须同一口径: 只显示名称 + 可点击跳转。

        原来四套写法: 持仓"名称+代码"两行、告警流水根本不是链接、趋势线只给代码、
        条件预警"名称 代码"同行 —— 同一个页面里同一列四种样子。
        """
        # 不再有手写的标的单元格, 全部走 symbolCell
        self.assertNotIn('<td class="sym">', self.src,
                         "标的列不得再手写单元格 (统一走 symbolCell)")
        for fn in ("renderPositions", "renderAlerts", "renderTrendlineMonitors",
                   "renderPriceAlerts"):
            body = _extract_fn(self.src, fn)
            self.assertIn("symbolCell(", body, f"{fn} 的标的列要走 symbolCell")
        # 趋势线表里的 name 是监控线自己的名字, 标的名称在 symbol_name
        tl = _extract_fn(self.src, "renderTrendlineMonitors")
        self.assertIn('symbolCell(m.symbol_name, m.symbol, m.period || "1d")', tl,
                      "趋势线的标的名称取 symbol_name, 且要保留周期跳转")
        self.assertIn("m.name", tl, "监控名称列仍用线名, 不能被标的名称顶掉")
        # 告警流水不再自己反查名称 (服务器已给)
        self.assertNotIn("nameOf", _extract_fn(self.src, "renderAlerts"),
                         "客户端名称映射已由服务端 name 取代")
        # 死规则: 代码不再可见, 该样式无人使用
        self.assertNotIn("td.sym .code", self.src)

    def test_stat_cards_include_price_monitoring(self):
        for token in ('id="st-tl"', 'id="st-pa"', "趋势线监控", "条件预警"):
            self.assertIn(token, self.src, token)
        render = _extract_fn(self.src, "render")
        self.assertIn("st-tl", render)
        self.assertIn("st-pa", render)

    def test_render_wires_both_lists(self):
        render = _extract_fn(self.src, "render")
        self.assertIn("trendline_monitors", render)
        self.assertIn("price_alerts", render)
        # 价格监控区块独立于持仓区块, 空持仓时也应渲染
        self.assertNotIn("price-section", render, "价格监控不应被持仓空态逻辑隐藏")

    def test_trendline_disable_calls_put_endpoint(self):
        body = _extract_fn(self.src, "stopTrendlineMonitor")
        self.assertIn("/api/trendline-monitors/", body)
        self.assertIn("enabled: false", body)

    def test_price_alert_management_endpoints(self):
        toggle = _extract_fn(self.src, "togglePriceAlert")
        self.assertIn('"/api/alerts/"', toggle)
        self.assertIn('"PUT"', toggle)
        delete = _extract_fn(self.src, "deletePriceAlert")
        self.assertIn('"/api/alerts/"', delete)
        self.assertIn('"DELETE"', delete)

    def test_escape_html_used_for_server_text(self):
        # 监控名称/备注/详情等来自用户输入, 必须转义
        tl = _extract_fn(self.src, "renderTrendlineMonitors")
        pa = _extract_fn(self.src, "renderPriceAlerts")
        for body in (tl, pa):
            self.assertIn("escHtml(", body)


@unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端行为测试")
class TrendlineLinkBehaviorTest(unittest.TestCase):
    """趋势线监控的图表链接必须带 period: 画线与监控配置按 代码+周期 分库。"""

    @classmethod
    def setUpClass(cls):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        cls.script = "\n".join([
            _extract_const(src, "TL_TYPE_NAMES"),
            _extract_const(src, "ADJUST_LABELS"),
            _extract_fn(src, "escHtml"),
            _extract_fn(src, "escAttr"),
            _extract_fn(src, "fmtTs"),
            _extract_fn(src, "symbolCell"),
            _extract_fn(src, "renderTrendlineMonitors"),
            "const boxes = {};",
            "globalThis.document = {getElementById: (id) => "
            "(boxes[id] = boxes[id] || {innerHTML: '', textContent: ''})};",
            "renderTrendlineMonitors(JSON.parse(process.argv[1]));",
            "process.stdout.write(boxes['tl-tbody'].innerHTML);",
        ])

    @staticmethod
    def _mon(**over):
        m = {"drawing_id": "d1", "symbol": "000001.SH", "period": "1w",
             "name": "周线支撑", "symbol_name": "平安银行", "line_type": "trend", "pct": 2.0,
             "adjust": "forward", "last_fired_at": None}
        m.update(over)
        return m

    def _render(self, monitors):
        proc = subprocess.run(["node", "-e", self.script, json.dumps(monitors)],
                              capture_output=True, check=True)
        return proc.stdout.decode("utf-8")

    def test_break_pct_shows_direction(self):
        down = self._render([self._mon()])
        self.assertIn("跌破 2%", down)
        self.assertNotIn("往上突破", down)
        up = self._render([self._mon(dir="up", pct=3)])
        self.assertIn("往上突破 3%", up)

    def test_weekly_monitor_links_to_weekly_chart(self):
        html = self._render([self._mon()])
        self.assertIn("/?symbol=000001.SH&period=1w", html)
        self.assertEqual(html.count("&period=1w"), 2, "标的与去图表都应带周期")
        self.assertNotIn('href="/?symbol=000001.SH"', html)

    def test_monthly_monitor_links_to_monthly_chart(self):
        html = self._render([self._mon(period="1M")])
        self.assertIn("/?symbol=000001.SH&period=1M", html)

    def test_daily_monitor_links_to_daily_chart(self):
        html = self._render([self._mon(period="1d")])
        self.assertIn("/?symbol=000001.SH&period=1d", html)

    def test_missing_period_falls_back_to_daily(self):
        html = self._render([self._mon(period=None)])
        self.assertIn("/?symbol=000001.SH&period=1d", html)

    def test_symbol_is_url_encoded(self):
        html = self._render([self._mon(symbol="00700.HK")])
        self.assertIn("/?symbol=00700.HK&period=1w", html)

    def test_symbol_column_shows_stock_name_not_line_name(self):
        """标的列要标的名称 (symbol_name), 不是监控线自己的名字 (name)。"""
        html = self._render([self._mon()])
        cell = html[html.index('class="sym"'):]
        cell = cell[:cell.index("</td>")]
        self.assertIn("平安银行", cell, "标的列显示标的名称")
        self.assertNotIn("周线支撑", cell, "线名是「监控名称」列的事, 不能混进标的列")
        self.assertIn('data-symbol="000001.SH"', cell, "代码保留为元素属性")
        self.assertIn('title="000001.SH"', cell, "悬停可见代码")


@unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端行为测试")
class SymbolCellBehaviorTest(unittest.TestCase):
    """标的列的唯一渲染口径: 可见只有名称, 代码进属性, 名称缺失回落代码。"""

    @classmethod
    def setUpClass(cls):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        cls.script = "\n".join([
            _extract_fn(src, "escHtml"),
            _extract_fn(src, "escAttr"),
            _extract_fn(src, "symbolCell"),
            "const cases = JSON.parse(process.argv[1]);",
            "process.stdout.write(JSON.stringify(cases.map(c =>"
            " symbolCell(c.name, c.symbol, c.period))));",
        ])

    def _cells(self, *cases):
        proc = subprocess.run(["node", "-e", self.script, json.dumps(list(cases))],
                              capture_output=True, check=True, text=True, encoding="utf-8")
        return json.loads(proc.stdout)

    def test_only_name_is_visible(self):
        cell = self._cells({"name": "贵州茅台", "symbol": "600519.SH"})[0]
        self.assertIn("<b>贵州茅台</b>", cell, "名称加粗可见")
        self.assertNotIn(">600519.SH<", cell, "代码不作为可见文字")
        self.assertNotIn('class="code"', cell, "旧的代码行已去掉 (该列只显示名称)")

    def test_code_is_kept_as_attributes(self):
        cell = self._cells({"name": "贵州茅台", "symbol": "600519.SH"})[0]
        self.assertIn('data-symbol="600519.SH"', cell, "data-symbol 与 quant/trades 同约定")
        self.assertIn('title="600519.SH"', cell, "悬停可见代码")

    def test_clickable_and_jumps_with_period(self):
        cell = self._cells({"name": "平安银行", "symbol": "000001.SH", "period": "1w"})[0]
        self.assertIn('<a href="/?symbol=000001.SH&period=1w"', cell)
        no_period = self._cells({"name": "平安银行", "symbol": "000001.SH"})[0]
        self.assertIn('href="/?symbol=000001.SH"', no_period)
        self.assertNotIn("period=", no_period, "没有周期就不该拼空的 period")

    def test_name_missing_falls_back_to_code(self):
        """港美股/新股不在 A 股名称表里 → 回落代码, 而不是留空。"""
        for case in ({"name": "", "symbol": "00700.HK"}, {"symbol": "00700.HK"},
                     {"name": None, "symbol": "00700.HK"},
                     {"name": "   ", "symbol": "00700.HK"}):  # 只填空格的自由文本
            with self.subTest(case=case):
                cell = self._cells(case)[0]
                self.assertIn("<b>00700.HK</b>", cell)

    def test_name_is_trimmed(self):
        cell = self._cells({"name": "  贵州茅台  ", "symbol": "600519.SH"})[0]
        self.assertIn("<b>贵州茅台</b>", cell, "首尾空白不该带进单元格")

    def test_both_missing_renders_placeholder(self):
        cell = self._cells({"name": "", "symbol": ""})[0]
        self.assertIn("<b>—</b>", cell)

    def test_html_is_escaped(self):
        cell = self._cells({"name": '<img src=x onerror="a">', "symbol": '"><b>x</b>'})[0]
        self.assertNotIn("<img", cell, "名称里的标签必须转义")
        self.assertNotIn('"><b>x</b>', cell, "属性里的引号必须转义")
        self.assertIn("&lt;img", cell)
        self.assertIn("&quot;", cell)


@unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端行为测试")
class CondTextBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        cls.script = (
            (MONITOR_HTML.parent / "js/live-market.js").read_text(encoding="utf-8") + "\n"
            + _extract_fn(src, "fmt") + "\n"
            + _extract_const(src, "METRIC_LABELS") + "\n"
            + _extract_fn(src, "condText") + "\n"
            + "process.stdout.write(condText(JSON.parse(process.argv[1])));"
        )

    def _run(self, rule):
        proc = subprocess.run(["node", "-e", self.script, json.dumps(rule)],
                              capture_output=True, check=True)
        return proc.stdout.decode("utf-8")

    def test_and_combination(self):
        rule = [{"metric": "price", "op": ">=", "value": 10.5},
                {"metric": "change_pct", "op": "<=", "value": -3}]
        self.assertEqual(self._run(rule), "现价 ≥ 10.5 且 涨跌幅% ≤ -3")

    def test_single_condition(self):
        self.assertEqual(self._run([{"metric": "price", "op": "<=", "value": 9}]),
                         "现价 ≤ 9")

    def test_unknown_metric_falls_back_to_raw(self):
        self.assertEqual(self._run([{"metric": "pe", "op": ">=", "value": 1}]), "pe ≥ 1")

    def test_empty_rule(self):
        self.assertEqual(self._run([]), "")


@unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端行为测试")
class ChandelierBadgesTest(unittest.TestCase):
    def test_risk_distance_uses_the_actual_sign_and_expiry_is_not_repeated(self):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(src, name) for name in (
            "fmt", "distPct", "pctStr", "symbolCell", "escHtml", "escAttr", "localDay",
            "chandelierPriceNotice", "condBadges", "renderPositions",
        )) + r"""
const assert = require('node:assert/strict');
const VisualMarketClock = {shanghaiDay: () => '2026-11-18'}, VisualLive = {price: String};
const tbody = {}, document = {getElementById: () => tbody};
const STATE = {overview: {alerts: []}, quotes: {}};
const p = {symbol:'600000.SH', name:'样例', take_profit:100, has_risk_prices:true,
           has_hold_expire:true, hold_days:15, hold_days_left:0};
for (const [last_price, expected] of [[95,'-5.0%'], [100,'0.0%'], [105,'+5.0%'], [null,'—']]) {
  STATE.quotes[p.symbol] = {last_price};
  renderPositions([p]);
  assert.ok(tbody.innerHTML.includes('>(' + expected + ')</span>'), tbody.innerHTML);
  assert.match(tbody.innerHTML, />已到期<\/span>/);
}
assert.match(condBadges({...p, hold_days_left:2}, 95), />到期·剩2日<\/span>/);
const missing = condBadges({...p, hold_days_left:null, hold_calendar_unavailable:true}, 95);
assert.match(missing, /到期·日历缺失/);
assert.doesNotMatch(missing, /已到期/);
"""
        subprocess.run(["node", "-e", script], check=True)

    def test_unverified_ex_date_row_waits_for_adjusted_prices(self):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(src, name) for name in (
            "fmt", "distPct", "pctStr", "symbolCell", "escHtml", "escAttr", "localDay",
            "chandelierPriceNotice", "condBadges", "renderPositions",
        )) + r"""
const assert = require('node:assert/strict');
const VisualMarketClock = {shanghaiDay: () => '2026-11-18'}, VisualLive = {price: String};
const tbody = {}, document = {getElementById: () => tbody};
const STATE = {overview: {alerts: []}, quotes: {'000001.SZ': {last_price: 5.30}}};
const base = {id: 1, symbol: '000001.SZ', name: '调价样例', type: 'batch', exit_mode: 'chandelier',
  atr_n: .5, entry_date: '2026-11-16', entry_price: 10, stop_loss: 9.25, breakeven: 10.3,
  ch_asof: '2026-11-18', ch_basis_entry: 10.2, ch_stop: 9.25, ch_close: 9.8, ch_held: 2};
function row(change) {
  renderPositions([{...base, ...change}]);
  return tbody.innerHTML;
}
for (const flag of [false, 0, null]) {
  for (const type of ['batch', 'simple']) {
    const pending = row({type, ch_basis_verified:flag});
    assert.ok(pending.includes('价格口径待核验'));
    for (const label of ['triggered', 'level-hit', 'badge risk', '9.25', '9.8', '10.3', '监控基准']) {
      assert.ok(!pending.includes(label), label);
    }
  }
}
assert.match(row({ch_basis_verified:0, ch_pending:'封板'}), /已触发退出，待开板/);
const opening = row({ch_basis_verified:0, ch_entry_date:'2026-11-18'});
assert.match(opening, /建仓当日不检查止损/);
assert.doesNotMatch(opening, /triggered|level-hit|badge risk/);
const aligned = {ch_basis_verified:1, ch_basis_entry:5, ch_stop:4.625, ch_close:4.9, ch_breakeven:5.15};
assert.match(row(aligned), /4\.625/);
assert.doesNotMatch(row(aligned), /triggered|level-hit|badge risk|待核验/);
STATE.quotes['000001.SZ'].last_price = 4.62;
assert.match(row(aligned), /triggered/);
assert.match(row(aligned), /level-hit/);
"""
        subprocess.run(["node", "-e", script], check=True)

    def test_stale_protection_survives_shanghai_day_change(self):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        clock = _VISUAL_DIR / "static" / "js" / "market-clock.js"
        script = _extract_fn(src, "localDay") + _extract_fn(src, "chandelierPriceNotice") + _extract_fn(src, "condBadges") + """
require(process.argv[1]);
process.env.TZ = 'America/New_York';
Date.now = () => Date.parse('2026-11-18T01:40:00Z');
const fmt=String, escAttr=String, assert=require('node:assert/strict');
assert.equal(localDay(),'2026-11-18');
const base={exit_mode:'chandelier',atr_n:.5,stop_loss:9.25,ch_stop:10.3,
  ch_armed:1,ch_close:10.6,ch_held:4,ch_expire:1};
const today=condBadges({...base,ch_asof:'2026-11-18'},10.5);
assert.ok(today.includes('保本已启用') && today.includes('持有4日'));
const stale=condBadges({...base,ch_asof:'2026-11-17'},10.5);
assert.ok(stale.includes('保本已启用') && stale.includes('10.3') && stale.includes('10.6'));
assert.ok(!stale.includes('持有4日') && !stale.includes('badge expired'));
const batch=condBadges({...base,type:'batch',entry_date:'2026-11-16',ch_asof:'2026-11-17'},9);
assert.ok(batch.includes('吊灯价位待更新') && !batch.includes('badge risk'));
const entry = condBadges({...base,entry_date:'2026-11-18'},9);
assert.ok(entry.includes('建仓当日不检查止损') && !entry.includes('badge risk'));
const same = condBadges({...base,ch_asof:'2026-11-18',ch_armed:0,ch_close:10.3,ch_reason:'仍是止损'},11);
assert.ok(same.includes('收盘线同止损线') && !same.includes('仍是止损'));
assert.ok(condBadges({...base,ch_pending:'初始止损'},10.9).includes('已触发退出，待开板'));
"""
        subprocess.run(["node", "-e", script, str(clock)], capture_output=True, check=True)

    def test_chandelier_badges_replace_old_tp_be(self):
        src = MONITOR_HTML.read_text(encoding="utf-8")
        today = "2026-11-18"
        script = (
            "function fmt(v) { return v == null ? '—' : Number(v).toFixed(2); }\n"
            + "const VisualMarketClock = { shanghaiDay: () => '2026-11-18' };\n"
            + "function escAttr(s) { return String(s || ''); }\n"
            + _extract_fn(src, "localDay") + "\n"
            + _extract_fn(src, "chandelierPriceNotice") + "\n"
            + _extract_fn(src, "condBadges") + "\n"
            + f"const p = {{ exit_mode: 'chandelier', atr_n: 0.5, stop_loss: 9.25, ch_asof: '{today}', "
            + "ch_stop: 10.1, ch_armed: 1, ch_close: 10.6, ch_reason: '吊灯回撤', ch_held: 4, ch_expire: 0 };\n"
            + "process.stdout.write(condBadges(p, 10.5));"
        )
        proc = subprocess.run(["node", "-e", script], capture_output=True, check=True)
        html = proc.stdout.decode("utf-8")
        for token in ("盘中止损", "保本已启用", "收盘线", "持有4日"):
            self.assertIn(token, html)
        for gone in ("止盈", "加速", "涨停", "badge on"):
            self.assertNotIn(gone, html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
