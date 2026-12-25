# -*- coding: utf-8 -*-
"""持仓风控线 (止盈/保本/止损) 前端测试: 静态结构断言 + 取价/建线行为镜像。

覆盖点:
  * 工具栏三个档位数值 + 面板栏「风控线」勾选框 (非持仓时动态隐藏, 不占位);
  * 取价口径: 取最新一笔有风控价的持仓, 排除已平仓与逆回购, 多笔不跨交易拼线;
  * 主图虚线: 与现价线同款样式, 配色走 --risk-* 亮暗两套变量;
  * markLine 只接受单个对象 (传数组会被整段忽略), 故风控线与现价线合并进同一个
    markLine 的 data, 并用真实 ECharts 渲染断言 4 条标注都画得出来;
  * 现价线调用点全部改走 buildKlineMarkLines, 保证 data 项顺序与 index 一致。

运行:
    venv/Scripts/python.exe -u visual/test/test_risk_lines_js.py
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
INDEX_HTML = _VISUAL_DIR / "static" / "index.html"
INDICATORS = "const ChartIndicators = require(" + json.dumps(str(INDEX_HTML.parent / "js/chart-indicators.js")) + ");\n"
THEME_CSS = _VISUAL_DIR / "static" / "css" / "theme.css"
ECHARTS_JS = _VISUAL_DIR / "static" / "vendor" / "echarts-5.5.0.min.js"


def _extract_fn(src: str, name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        raise AssertionError(f"index.html 中找不到 function {name}")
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
    """抽取 `const NAME = ...;` (数组字面量按方括号配平, 标量取到分号)。"""
    m = re.search(r"const\s+" + re.escape(name) + r"\s*=\s*", src)
    if not m:
        raise AssertionError(f"index.html 中找不到 const {name}")
    if src[m.end()] == "[":
        start = m.end()
        depth = 0
        for i in range(start, len(src)):
            if src[i] == "[":
                depth += 1
            elif src[i] == "]":
                depth -= 1
                if depth == 0:
                    return src[m.start():i + 1] + ";"
        raise AssertionError(f"const {name} 方括号不配对")
    end = src.index(";", m.end())
    return src[m.start():end] + ";"


class RiskLinesStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")
        cls.css = THEME_CSS.read_text(encoding="utf-8")

    def test_toolbar_has_no_risk_values_but_holding_badge(self):
        """风险数值不再占工具栏 (只在图上与徽章悬停里), 代码/名称旁改标「持仓中」。"""
        group = self.src[self.src.index('class="info-group"'):self.src.index('class="toolbar-right"')]
        self.assertIn('id="info-holding"', group, "缺少持仓中徽章")
        badge = group[group.index('id="info-holding"'):]
        badge = badge[:badge.index("</span>")]
        self.assertIn("持仓中", badge)
        self.assertIn('style="display:none"', badge, "非持仓须隐藏")
        # 徽章用主题变量 (亮暗自动适配), 与交易记录页 .badge.open 同一观感
        css = self.src[self.src.index(".info-group .hold-badge"):]
        css = css[:css.index("}")]
        self.assertIn("rgba(var(--up-rgb), 0.12)", css)
        self.assertIn("var(--up-text)", css)
        # 旧的风控数值标记/样式必须清干净, 否则又变成两处维护
        for gone in ("info-tp", "info-be", "info-sl", "risk-val", "risk-label",
                     ".info-group .risk-tp", ".info-group .risk-be", ".info-group .risk-sl"):
            self.assertNotIn(gone, self.src, f"{gone} 应已移除")
        # 图上线仍要三条: RISK_ITEMS 只保留线与标签需要的字段
        items = _extract_const(self.src, "RISK_ITEMS")
        for gone in ("boxId", "valId"):
            self.assertNotIn(gone, items, f"RISK_ITEMS 不再需要 {gone}")

    def test_price_tag_prefixed(self):
        """四个签都自带名称: 避让把谁推开十几像素也能一眼对上 (现价签原本只有裸价格)。"""
        body = _extract_fn(self.src, "buildLastPriceLine")
        self.assertIn("'现价 ' + fmtPrice3(price)", body)

    def test_all_price_tags_share_fg_token(self):
        """现价签与风控签共用 --risk-fg: 亮色白字 / 暗色深字, 两主题下四签同色。"""
        self.assertIn("'last', colors.riskFg, chip)",
                      _extract_fn(self.src, "buildLastPriceLine"),
                      "现价签: 字色走 --risk-fg, 底色走签专用的 --up-chip/--down-chip")
        self.assertIn("it.key, C().riskFg)", _extract_fn(self.src, "buildRiskLineItems"))
        # 画线层左缘框签 (水平线价签/监控名称签) 同色, 免得同一列两种字色
        self.assertIn("C().riskFg", _extract_fn(self.src, "paintTag"))
        self.assertNotIn("'#fff'", _extract_fn(self.src, "paintTag"))

    def test_symbol_link_replaces_guba_tag(self):
        """「股吧 ↗」独立标签去掉, 代码·名称整体成一个链接: 点代码复制, 点名称跳股吧。"""
        group = self.src[self.src.index('class="info-group"'):self.src.index('class="toolbar-right"')]
        self.assertNotIn("info-guba", self.src, "独立股吧标签应已移除")
        link_start = group.index("<a")
        link = group[link_start:group.index("</a>", link_start)]
        self.assertIn('id="info-sym"', link)
        self.assertIn('id="info-code"', link, "代码在链接内")
        self.assertIn('id="info-name"', link, "名称在链接内")
        self.assertIn('title="点击复制代码"', link, "代码保留自己的复制提示 (就近生效)")
        self.assertIn("noopener", link, "外链安全属性")
        # 初始标记不带 href/title: 首屏渲染前 (或首拉失败时) 点名称不得开一个空白 # 页,
        # 两者都等 updateSymbolLink 拿到股吧地址后再挂上
        self.assertNotIn('href="', link)
        self.assertNotIn('title="去股吧"', link)
        self.assertIn("el.href = url", _extract_fn(self.src, "updateSymbolLink"))
        self.assertIn("el.title = '去股吧'", _extract_fn(self.src, "updateSymbolLink"))
        # 持仓徽章在链接之外: 点它不该跳股吧
        self.assertNotIn("info-holding", link)
        self.assertLess(group.index("</a>"), group.index('id="info-holding"'),
                        "徽章应在链接闭合之后 (链接的兄弟节点)")
        # 样式: 默认不画下划线, 悬停只给名称加; 且只在真有 href 时才暗示可点
        css = self.src[self.src.index(".info-group .sym-link"):]
        css = css[:css.index(":hover") + 200]
        self.assertIn("text-decoration: none", css)
        self.assertIn(".info-group .sym-link[href]:hover .name", css)
        self.assertNotIn(".sym-link:hover #info-code", css)
        # 窄屏不再连代码/名称一起藏 (原来是藏「股吧」标签)
        self.assertNotIn("#toolbar #info-guba", self.src)
        for tag in ("#toolbar .oh, #toolbar #info-time", "#toolbar #info-code,"):
            self.assertIn(tag, self.src, f"{tag} 的响应式规则应保留")

    def test_toggle_is_dynamic_label(self):
        anchor = self.src.index('id="lbl-risk"')
        tag = self.src[self.src.rindex("<label", 0, anchor):self.src.index(">", anchor)]
        self.assertIn('style="display:none"', tag, "非持仓须隐藏勾选框")
        self.assertNotIn("extra-ind", tag, "extra-ind 由 CSS 控制显隐, 内联 display 会被覆盖")
        chk_anchor = self.src.index('id="chk-risk"')
        chk_tag = self.src[self.src.rindex("<input", 0, chk_anchor):self.src.index(">", chk_anchor)]
        self.assertIn("checked", chk_tag, "风控线默认开启")

    def test_config_key_wired_both_ends(self):
        self.assertIn("risk: document.getElementById('chk-risk').checked",
                      _extract_fn(self.src, "buildConfig"))
        self.assertIn("cfg.risk !== false", _extract_fn(self.src, "applyConfig"))

    def test_chart_colors_mapped(self):
        chart_map = self.src[self.src.index("const CHART_VAR_MAP"):]
        chart_map = chart_map[:chart_map.index("};")]
        for key, var in (("riskTp", "--risk-tp"), ("riskBe", "--risk-be"),
                         ("riskSl", "--risk-sl"), ("riskFg", "--risk-fg")):
            self.assertIn(f"{key}: '{var}'", chart_map, key)
        # 亮暗两套数值都定义在 theme.css (canvas 侧从计算值读取)
        light = self.css[self.css.index(":root {"):self.css.index('[data-theme="dark"]')]
        dark = self.css[self.css.index('[data-theme="dark"]'):]
        for var in ("--risk-tp", "--risk-be", "--risk-sl", "--risk-fg"):
            self.assertIn(f"{var}:", light, f"亮色缺 {var}")
            self.assertIn(f"{var}:", dark, f"暗色缺 {var}")
        # 字色跟主题正文同向: 亮色黑字 / 暗色白字 (用户指定)。暗色底色为此压深,
        # 用 WCAG 对比度实算而不是"平均亮度大小"的粗略判据。
        dark_fg = re.search(r"--risk-fg:\s*(#[0-9a-f]{6})", dark).group(1)
        light_fg = re.search(r"--risk-fg:\s*(#[0-9a-f]{6})", light).group(1)
        self.assertEqual(light_fg.lower(), "#000000", "亮色价格签为黑字")
        self.assertEqual(dark_fg.lower(), "#ffffff", "暗色价格签为白字")
        for var in ("--risk-tp", "--risk-be", "--risk-sl"):
            fill = re.search(re.escape(var) + r":\s*(#[0-9a-f]{6})", dark).group(1)
            self.assertGreaterEqual(self._contrast(dark_fg, fill), 4.5,
                                    f"暗色 {var}={fill} 配白字对比不足 4.5:1")

    @staticmethod
    def _contrast(fg: str, bg: str) -> float:
        """WCAG 相对亮度对比度 (1~21)。"""
        def lum(h):
            ch = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
            return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
        a, b = lum(fg), lum(bg)
        hi, lo = max(a, b), min(a, b)
        return (hi + 0.05) / (lo + 0.05)

    def test_all_markline_sites_use_builder(self):
        # 4 处调用点 + buildKlineMarkLines/refreshPriceTagLayout 各一处; buildLastPriceLine
        # 仅剩定义与 buildKlineMarkLines 内部调用
        self.assertEqual(self.src.count("buildKlineMarkLines("), 6)
        self.assertEqual(self.src.count("buildLastPriceLine("), 2)

    def test_sync_called_where_trades_change(self):
        reset = _extract_fn(self.src, "resetSidePanelData")
        self.assertIn("setTrades(null)", reset, "换股清空交易记录须同步持仓状态")
        current = _extract_fn(self.src, "loadCurrent")
        self.assertIn("loadTrades(STATE.symbol)", current)
        self.assertNotIn("loadTrades(", _extract_fn(self.src, "fetchIntraday"), "分时刷新复用交易标记")
        load = _extract_fn(self.src, "loadTrades")
        self.assertNotIn("STATE.trades = ", load, "交易记录写入须经 setTrades 统一刷新")
        self.assertIn("view=chart", load)
        self.assertIn("updateChart(false)", load, "拿到交易记录后须重绘已显示的图")


class RiskLinesBehaviorTest(unittest.TestCase):
    """用真实 index.html 源码跑 pickOpenRiskPrices / buildRiskLines。"""

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    history_helpers = ("historyRequest", "historyViewIsCurrent", "syncHistoryLoading",
                       "runHistoryTask", "commitOlderHistory", "rebaseDrawingDraft")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_compact_history_keeps_indicators_trade_dates_and_symbol_identity(self):
        script = INDICATORS + "\n".join(_extract_fn(self.src, name) for name in (
            "chartWarmup", "effectiveMaBoll", "annualMaEnabled", "matchBarIndex",
            "normalizeChartSymbol", "chartWindowKey", "loadOlderKlines",
            "readOlderKlinePage", "prependOlderKlinePage", "rebuildHistoryIndicators",
            *self.history_helpers,
        )) + """
const assert = require('node:assert/strict');
const ANNUAL_MA_PERIOD = 250;
const {sma: clientSma, boll: clientBoll} = ChartIndicators;
const document = {getElementById: id => id === 'chk-annual-ma' ? { checked: true } : null};
const all = Array.from({length: 1006}, (_, i) => i + 1);
const bars = all.slice(-300).map(close => ({close}));
const STATE = {symbol: normalizeChartSymbol('002935'), period: '1d', adjust: 'forward',
  draw: {}, maPeriods: [5, 10, 250], bollParams: {n: 250, k: 2}};
STATE.klineData = {symbol: '002935.SZ', period: '1d', meta: {adjust: 'forward'}, request_count: 1006,
  has_more: true, klines: bars, warmup_closes: all.slice(-549, -300)};
bars[0].date = '2026-11-25';
const out = effectiveMaBoll(bars);
assert.deepEqual(out.ma[2], clientSma(all, 250).slice(-300));
assert.equal(out.annualMa, null);
assert.deepEqual(out.boll, Object.fromEntries(Object.entries(clientBoll(all, 250, 2))
  .map(([key, values]) => [key, values.slice(-300)])));
STATE.maPeriods = [5, 10, 20];
assert.equal(effectiveMaBoll(bars).annualMa[0], 582.5);
assert.deepEqual(chartWarmup(STATE.klineData, 1), all.slice(-548, -299));
assert.equal(matchBarIndex(['2026-11-25'], '2026-11-24', '1d'), -1);
assert.equal(matchBarIndex(['2026-11-27'], '2026-11-23', '1w'), 0);
assert.equal(matchBarIndex(['2026-11-27'], '2026-11-20', '1w'), -1);
assert.equal(matchBarIndex(['2026-11-30'], '2026-11-02', '1M'), 0);
assert.equal(matchBarIndex(['2026-11-30'], '2026-10-30', '1M'), -1);
const older = [{date: '2026-11-24', close: 706}];
const fetch = async url => {
  const query = new URLSearchParams(url.split('?')[1]);
  assert.equal(query.get('symbol'), '002935.SZ');
  assert.equal(query.get('before'), '2026-11-25');
  assert.equal(query.get('warmup'), '249');
  return {ok: true, json: async () => ({symbol: '002935.SZ', period: '1d', meta: {adjust: 'forward'},
    has_more: true, warmup_closes: all.slice(-550, -301)})};
};
function unpackChartRows() { return older; }
function renderFetchedKline() {}
function fetchPremium() {}
loadOlderKlines().then(() => {
  assert.deepEqual(STATE.klineData.klines[0], older[0]);
  assert.deepEqual(effectiveMaBoll(STATE.klineData.klines).annualMa.slice(0, 2), [581.5, 582.5]);
  assert.equal(matchBarIndex(STATE.klineData.klines.map(bar => bar.date), '2026-11-24', '1d'), 0);
});
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_history_merge_only_retains_contiguous_windows(self):
        script = INDICATORS + "\n".join(_extract_fn(self.src, name) for name in (
            "chartWindowKey", "chartWarmup", "mergeKlineWindows", "loadOlderKlines",
            "readOlderKlinePage", "prependOlderKlinePage", "rebuildHistoryIndicators",
            *self.history_helpers,
        )) + """
const assert = require('node:assert/strict');
const STATE = {symbol: '002935.SZ', period: '1m', adjust: 'forward', draw: {}};
const bars = (start, count = 300) => Array.from({length: count}, (_, i) => ({date: String(start + i).padStart(3, '0'), close: start + i}));
const windowData = (start, has_more) => ({symbol: STATE.symbol, period: STATE.period, meta: {adjust: 'forward'},
  request_count: 1200, has_more, klines: bars(start), warmup_closes: [-2, -1]});
const previous = windowData(1, false);
const recent = windowData(601, true);
mergeKlineWindows(previous, recent, 1200);
assert.deepEqual(recent.klines, bars(601));
assert.equal(recent.has_more, true);
assert.deepEqual(recent.warmup_closes, [-2, -1]);
const overlapping = windowData(201, true);
mergeKlineWindows(previous, overlapping, 1200);
assert.deepEqual(overlapping.klines, bars(1, 500));
assert.equal(overlapping.has_more, false);
STATE.klineData = recent;
const fetch = async url => {
  assert.equal(new URLSearchParams(url.split('?')[1]).get('before'), '601');
  return {ok: true, json: async () => windowData(301, true)};
};
function unpackChartRows(data) { return data.klines; }
const document = {getElementById: () => null};
function renderFetchedKline() {}
function fetchPremium() {}
loadOlderKlines().then(() => assert.deepEqual(recent.klines, bars(301, 600)));
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_long_history_retries_replaces_partial_bar_and_survives_refresh(self):
        script = INDICATORS + "\n".join(_extract_fn(self.src, name) for name in (
            "chartWindowKey", "unpackChartRows", "mergeKlineWindows", "loadOlderKlines",
            "readOlderKlinePage", "prependOlderKlinePage", "rebuildHistoryIndicators",
            *self.history_helpers,
        )) + """
const assert = require('node:assert/strict');
const STATE = {symbol: '300413.SZ', period: '1M', adjust: 'forward', draw: {}};
const identity = {symbol: STATE.symbol, period: STATE.period, meta: {adjust: 'forward'}};
const partial = {date: '2022-09-30', close: 10, volume: 9};
const recent = {date: '2022-10-31', close: 11, volume: 50};
const current = {...identity, history_cursor: true, history_remote: true,
  has_more: true, klines: [partial, recent], warmup_closes: []};
STATE.klineData = current;
const fields = ['date', 'close', 'volume'];
const page = {...identity, fields, rows: [['2022-08-31', 9, 31]],
  anchor_time:partial.date, anchor_close:10, anchor_row: ['2022-09-30', 10, 36], history_remote: true, history_extended: true,
  history_end: '2022-08-31', has_more: false};
let time = 5000, calls = 0, deliver;
Date.now = () => time;
const fetch = async url => {
  const query = new URL(url, 'http://localhost').searchParams;
  assert.equal(query.get('history'), 'remote');
  assert.equal(query.get('before'), partial.date);
  assert.equal(query.has('anchor_close'), false);
  assert.equal(query.get('verify'), 'client');
  calls++;
  if (calls === 1) return {ok: false, status: 429};
  if (calls === 2) await new Promise(resolve => { deliver = resolve; });
  return {ok: true, json: async () => page};
};
function showToast() {}
const document = {getElementById: () => null};
function renderFetchedKline() {}
function fetchPremium() {}
(async () => {
  await loadOlderKlines(true);
  assert.equal(calls, 0);
  await loadOlderKlines();
  assert.deepEqual(current.klines, [partial, recent]);
  assert.equal(current.has_more, true);
  time += 2000;
  const pending = loadOlderKlines();
  STATE.period = '1d';
  deliver();
  await pending;
  assert.deepEqual(current.klines, [partial, recent]);
  STATE.period = '1M';
  await loadOlderKlines();
  await loadOlderKlines();
  assert.equal(calls, 3);
  assert.deepEqual(current.klines.map(bar => bar.volume), [31, 36, 50]);
  assert.equal(current.has_more, false);
  const refreshed = {...identity, klines: [partial, {...recent, close: 12}], history_cursor: true};
  mergeKlineWindows(current, refreshed, 300);
  assert.deepEqual(refreshed.klines.map(bar => bar.volume), [31, 36, 50]);
  assert.equal(refreshed.klines[2].close, 12);
  assert.equal(refreshed.history_end, '2022-08-31');
  const rebased = {...identity, klines: [{...partial, close: 9}, recent], history_cursor: true};
  assert.equal(mergeKlineWindows(current, rebased, 300), false);
  assert.equal(rebased.klines.length, 2);
})().catch(error => { console.error(error); process.exit(1); });
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_history_refresh_reloads_on_adjustment_change_and_keeps_view(self):
        script = INDICATORS + "\n".join(_extract_fn(self.src, name) for name in (
            "chartWindowKey", "chartWarmup", "unpackChartRows", "mergeKlineWindows", "fetchData",
            "readOlderKlinePage", "prependOlderKlinePage", "rebuildHistoryIndicators",
            "restoreHistoryWindow", "klineZoomWindow",
            "historyRequest", "cancelHistoryLoading",
        )) + """
const assert = require('node:assert/strict');
const bar = (date, close) => ({date, open: close, high: close, low: close, close, volume: 100});
const first = '2020-01-01', second = '2020-02-01', third = '2020-03-01', fourth = '2020-04-01';
const identity = {symbol: '300413.SZ', period: '1d', meta: {adjust: 'forward'}, history_cursor: true};
const previous = {...identity, klines: [bar(first, 1), bar(second, 2), bar(third, 3), bar(fourth, 4)],
  history_extended: true, history_warmup: []};
const STATE = {symbol: identity.symbol, period: identity.period, adjust: 'forward', klineData: previous, _requestSeq: 0};
const MINUTE_PERIODS = [], DAILY_COUNT = 1006, marketClock = {state:{phase: 'trading'}};
const liveQuotes = {get: () => null};
const document = {getElementById: () => ({})};
const localStorage = {setItem() {}};
const noOp = () => {};
const cancelPremium = noOp, gapsEnabledForPeriod = noOp, markClosedDailyBar = noOp, finishMinuteViewRequest = noOp,
  syncAdjustMeta = noOp, ensureQuoteStream = noOp, adoptKlineQuoteStamp = noOp,
  applyPremiumToKlines = noOp, reconcileLiveBars = noOp, _cleanLocalStorage = noOp,
  updateInfo = noOp, fetchPremium = noOp;
let renders = 0, notices = 0, fail = true, release, requestStarted;
const renderFetchedKline = () => { renders++; };
const showToast = () => { notices++; };
const fetchKlineWithRetry = async () => ({...identity, has_more: true, history_remote: true,
  klines: [bar(third, 30), bar(fourth, 40)]});
const result = json => ({ok: true, json: async () => json});
async function fetch(url, options) {
  assert.notEqual(options.method, 'POST');
  const query = new URL(url, 'http://localhost').searchParams;
  assert.equal(query.get('before'), third);
  assert.equal(query.has('anchor_close'), false);
  assert.equal(query.get('verify'), 'client');
  assert.equal(query.get('history'), 'remote');
  if (fail) return {ok: false, status: 503};
  await new Promise(resolve => { release = resolve; requestStarted(); });
  const bars = [bar(first, 10), bar(second, 20)], fields = Object.keys(bars[0]);
  return result({...identity, anchor_time:third, anchor_close:30, history_warmup: [], history_extended: true,
    history_end: first, has_more: false, fields, rows: bars.map(row => fields.map(field => row[field]))});
}
(async () => {
  await fetchData({silent: true});
  assert.equal(STATE.klineData, previous);
  assert.equal(notices, 1);
  assert.equal(renders, 0);
  fail = false;
  const started = new Promise(resolve => { requestStarted = resolve; });
  const pending = fetchData({silent: true});
  await started;
  assert.equal(STATE.klineData, previous);
  release();
  await pending;
  const loaded = STATE.klineData.klines;
  assert.deepEqual(loaded.map(row => row.close), [10, 20, 30, 40]);
  assert.deepEqual(loaded.map(row => row.obv), [0, 100, 200, 300]);
  assert.equal(renders, 1);
  const dates = loaded.map(row => row.date);
  const [left, right] = klineZoomWindow(dates, 0, '1d', {dates, futureBars: 0}, {startValue: 0, endValue: 1});
  assert.deepEqual([dates[left], dates[right]], [first, second]);
})().catch(error => { console.error(error); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_close_confirmation_refreshes_current_daily_chart_and_retries(self):
        script = "\n".join(_extract_fn(self.src, name) for name in (
            "closeBarQuoteKey", "markClosedDailyBar", "refreshClosedDailyBar", "chartWindowKey", "klineRenderKey",
        )) + """
const assert = require('node:assert/strict');
const day = '2026-11-25';
const marketClock = {state: {phase: 'closed', today: day}};
const document = {hidden: false};
const STATE = {symbol: '002935.SZ', period: '1d', adjust: 'forward'};
const provisional = {symbol: STATE.symbol, period: '1d', klines: [{date: day, close: 10}],
  meta: {adjust: 'forward', source: 'daily_chart', session_phase: 'closed', today_quote_timestamp: 100,
    server_time: day + ' 15:01:00'}};
STATE.klineData = provisional;
let quote = {quote_status: 'close_pending', quote_trade_date: day};
const liveQuotes = {get: () => quote};
let calls = 0, now = 1000;
Date.now = () => now;
function fetchData(options) {
  assert.deepEqual(options, {silent: true});
  calls++;
  if (calls === 1) return;
  const data = {...provisional, meta: {...provisional.meta, today_quote_timestamp: null}};
  markClosedDailyBar(data, closeBarQuoteKey(quote, day));
  STATE.klineData = data;
}
refreshClosedDailyBar();
assert.equal(calls, 0);
quote = {...quote, quote_status: 'close_confirmed', _revision: 10};
markClosedDailyBar(provisional, closeBarQuoteKey(quote, day));
assert.equal(provisional._closeBarQuoteKey, undefined);
refreshClosedDailyBar();
refreshClosedDailyBar();
assert.equal(calls, 1);
now += 60000;
refreshClosedDailyBar();
assert.equal(calls, 2);
assert.notEqual(klineRenderKey(provisional), klineRenderKey(STATE.klineData));
now += 60000;
refreshClosedDailyBar();
assert.equal(calls, 2);
const stored = {...provisional, quote, meta: {...provisional.meta, today_quote_timestamp: null}};
markClosedDailyBar(stored, null);
assert.equal(stored._closeBarQuoteKey, closeBarQuoteKey(quote, day));
quote = {...quote, _revision: 11};
refreshClosedDailyBar();
assert.equal(calls, 3);
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_after_hours_quote_poll_tracks_current_close_until_confirmed(self):
        script = _extract_fn(self.src, "refreshHeldQuote") + """
const assert = require('node:assert/strict');
const STATE = {symbol: '002935.SZ', _marketLoadedSymbol: '002935.SZ'};
const marketClock = {state: {phase: 'closed', today: '2026-11-25'}};
const document = {hidden: false};
let quote, calls = [], now = 100000;
Date.now = () => now;
const liveQuotes = {get: () => quote, poll: (...args) => calls.push(args)};
refreshHeldQuote(true);
quote = {snapshot_received_at: 1, quote_status: 'close_pending'};
now += 59000;
refreshHeldQuote();
now += 1000;
refreshHeldQuote();
quote = {snapshot_received_at: 1, quote_status: 'close_confirmed', quote_trade_date: '2026-11-25'};
now += 60000;
refreshHeldQuote();
assert.deepEqual(calls, [['quote', ['002935.SZ'], true, false], ['quote', ['002935.SZ'], true, true]]);
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True)

    def _run(self, payload):
        script = (
            _extract_const(self.src, "RISK_ITEMS") + "\n"
            + _extract_fn(self.src, "openPositions") + "\n"
            + _extract_fn(self.src, "pickOpenRiskPrices") + "\n"
            + _extract_fn(self.src, "priceLineLabel") + "\n"
            + _extract_fn(self.src, "priceLineItem") + "\n"
            + _extract_fn(self.src, "chartQuoteScale") + "\n"
            + _extract_fn(self.src, "buildRiskLineItems") + "\n"
            + "const ENV = { on: true };\n"
            + "function riskOn() { return ENV.on; }\n"
            + "function C() { return { riskTp: '#c97a00', riskBe: '#1565c0', riskSl: '#7b3fa0', riskFg: '#f0f0f0' }; }\n"
            + "function fmtPrice3(v) { return Number(v).toFixed(3); }\n"
            + "const STATE = { risk: null, _tagSlots: null };\n"
            + "const p = JSON.parse(process.argv[1]);\n"
            + "const out = { picked: p.picks.map(t => pickOpenRiskPrices(t)), lines: [] };\n"
            + "for (const c of p.lines) {\n"
            + "  STATE.risk = c.risk; ENV.on = c.on;\n"
            + "  out.lines.push(buildRiskLineItems().map(l => ({ text: l.label.formatter,"
            + "    color: l.lineStyle.color, fg: l.label.color, dash: l.lineStyle.type,"
            + "    pos: l.label.position, ys: l.yAxis })));\n"
            + "}\n"
            + "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(
            ["node", "-e", script, json.dumps(payload)],
            capture_output=True, check=True,
        )
        return json.loads(proc.stdout.decode("utf-8"))

    def _picks(self, cases):
        return self._run({"picks": cases, "lines": []})["picked"]

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_pick_requires_open_position(self):
        picks = self._picks([
            [],
            None,
            [{"id": 1, "status": "closed", "entry_date": "2026-01-01",
              "take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8}],
            # 逆回购 status 恒为 open, 与监控页一致地排除
            [{"id": 2, "status": "open", "type": "reverse_repo", "entry_date": "2026-02-01",
              "take_profit": 11.2}],
            [{"id": 3, "status": "open", "type": "batch", "entry_date": "2026-02-01",
              "take_profit": None, "breakeven": None, "stop_loss": None}],
        ])
        for i, got in enumerate(picks):
            self.assertIsNone(got, f"case {i} 不该产出风控价")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_pick_returns_all_filled_levels(self):
        picks = self._picks([[
            {"id": 1, "status": "open", "type": "simple", "entry_date": "2026-01-01",
             "take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8},
        ]])
        self.assertEqual(picks[0], {"take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8})

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_pick_prefers_latest_entry_and_never_mixes_trades(self):
        older = {"id": 1, "status": "open", "entry_date": "2026-01-01",
                 "take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8}
        newer = {"id": 2, "status": "open", "entry_date": "2026-03-01",
                 "take_profit": 12.5, "breakeven": 11.0, "stop_loss": None}
        picks = self._picks([[older, newer]])
        self.assertEqual(picks[0], {"take_profit": 12.5, "breakeven": 11.0},
                         "多笔持仓取最新一笔, 不得跨交易补止损")
        # 同日按 id 大者优先 (列表顺序不影响结果)
        same_day = [
            {"id": 5, "status": "open", "entry_date": "2026-03-01", "stop_loss": 9.0},
            {"id": 7, "status": "open", "entry_date": "2026-03-01", "stop_loss": 8.5},
        ]
        self.assertEqual(self._picks([same_day])[0], {"stop_loss": 8.5})

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_pick_parses_strings_and_drops_invalid(self):
        picks = self._picks([[
            {"id": 1, "status": "open", "entry_date": "2026-01-01",
             "take_profit": "11.20", "breakeven": None, "stop_loss": 0},
        ]])
        self.assertEqual(picks[0], {"take_profit": 11.2}, "字符串价转数值; 0/空值不产出档位")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_lines_shape_and_colors(self):
        lines = self._run({"picks": [], "lines": [
            {"risk": {"take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8}, "on": True},
        ]})["lines"][0]
        self.assertEqual([l["text"] for l in lines], ["止盈 11.200", "保本 10.050", "止损 9.800"])
        self.assertEqual([l["color"] for l in lines], ["#c97a00", "#1565c0", "#7b3fa0"])
        self.assertEqual([l["ys"] for l in lines], [11.2, 10.05, 9.8])
        for line in lines:
            self.assertEqual(line["dash"], "dashed", "样式与现价线一致")
            self.assertEqual(line["pos"], "insideStartBottom", "避让现价签")
            self.assertEqual(line["fg"], "#f0f0f0", "字色走 --risk-fg (暗色浅底翻深字)")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_lines_only_filled_levels_and_respect_toggle(self):
        out = self._run({"picks": [], "lines": [
            {"risk": {"take_profit": 11.2}, "on": True},
            {"risk": {"take_profit": 11.2}, "on": False},
            {"risk": None, "on": True},
        ]})["lines"]
        self.assertEqual([l["ys"] for l in out[0]], [11.2], "只画填了值的档位")
        self.assertEqual(out[1], [], "开关关闭不出线")
        self.assertEqual(out[2], [], "无持仓不出线")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_index_last_price_uses_previous_session_on_both_charts(self):
        functions = ("chartQuoteDay", "chartPriceSnapshot", "priceLineLabel", "priceLineItem",
                     "buildLastPriceLine", "chartQuoteScale", "buildRiskLineItems", "buildKlineMarkLines", "updateLivePriceLine")
        script = "\n".join(_extract_fn(self.src, name) for name in functions) + """
const symbol = '000001.SH', day = '2026-11-25';
const daily = { symbol, period: '1d', klines: [
  { date: '2026-11-24', close: 3548.369 }, { date: day, close: 3476.47 }
] };
const intraday = { symbol, date: day, bars: [{ close: 3476.4492 }, { close: 3476.4697 }] };
const STATE = { symbol, period: '1d', klineData: daily, intradayData: intraday };
const marketStore = { quotes: {} };
const VisualMarketStore = { stamp: seconds => seconds * 1000 };
const C = () => ({ up: 'red', down: 'green', upChip: 'redChip', downChip: 'greenChip', halt: 'gray' });
const fmtPrice3 = String, riskOn = () => false;
const chartModel = () => true, layoutPriceTagSlots = () => {};
const log = [];
function record(markLine) {
  const item = markLine.data[0];
  log.push([item.yAxis, item.lineStyle.color, item.label.backgroundColor]);
}
STATE.chart = { setOption: patch => record(patch.series[0].markLine) };
function draw(period) {
  STATE.period = period;
  record(buildKlineMarkLines(period === '1d' ? daily.klines : intraday.bars));
}
draw('1d');
draw('intraday');  // 末分钟上涨，全天收跌。无快照时两图共用日K昨收。
const quote = { timestamp: 1795590003, last_price: 3476.47, prev_close: 3548.3694 };
// 换成日K暂缺当日 bar 的场景。快照到达、周期切换和签位重排都必须按快照昨收。
daily.klines.pop();
daily.klines.unshift({ date: '2026-11-23', close: 3400 });
marketStore.quotes[symbol] = quote;
updateLivePriceLine(quote, symbol);
draw('1d');
draw('intraday');
updateLivePriceLine({ ...quote, last_price: 3550 }, symbol);
updateLivePriceLine({ ...quote, last_price: quote.prev_close }, symbol);
marketStore.quotes[symbol] = { ...quote, timestamp: quote.timestamp - 86400 };
draw('intraday');  // 昨天的快照和未对齐的日K都不能提供今天的基准。
intraday.prev_close = quote.prev_close;
draw('intraday');
console.log(JSON.stringify(log));
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, check=True)
        self.assertEqual(json.loads(proc.stdout), [
            [3476.47, "green", "greenChip"], [3476.4697, "green", "greenChip"],
            *([[3476.47, "green", "greenChip"]] * 3),
            [3550, "red", "redChip"], [3548.3694, "gray", "gray"],
            [3476.4697, "gray", "gray"], [3476.4697, "green", "greenChip"],
        ])

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_hfq_last_price_uses_adjusted_y_axis_and_quote_direction(self):
        functions = ("chartQuoteDay", "adjustedCloseState", "chartPriceSnapshot", "priceLineLabel", "priceLineItem",
                     "chartQuoteScale", "buildLastPriceLine", "buildRiskLineItems",
                     "buildKlineMarkLines", "updateLivePriceLine")
        script = "\n".join(_extract_fn(self.src, name) for name in functions) + """
const assert = require('node:assert/strict');
const symbol = '000001.SZ', date = '2026-11-25';
const daily = { date, open: 50, close: 50 };
const prev = { date: '2026-11-24', close: 51 };
const STATE = {
  symbol, intradayData: { symbol, date, prev_close: 10.2 },
  klineData: { symbol, meta: { adjust: 'hfq', source: 'alphafeed' } },
};
const marketStore = { quotes: {} };
const C = () => ({ up: 'red', down: 'green', upChip: 'redChip', downChip: 'greenChip', halt: 'gray' });
const fmtPrice3 = String, riskOn = () => false;
const chartModel = () => true, layoutPriceTagSlots = () => {};
const down = { quote_trade_date: date, open: 10, last_price: 9.9, prev_close: 10.2 };
const up = { ...down, last_price: 10.3 };
const stale = { ...down, quote_trade_date: '2026-11-24' };
let marker;
STATE.chart = { setOption: patch => { marker = patch.series[0].markLine.data[0]; } };
for (const period of ['1d', '1w', '1M']) {
  STATE.period = STATE.klineData.period = period;
  const bars = STATE.klineData.klines = [prev, period === '1d' ? daily : { ...daily, open: 40 }];
  for (const quote of [undefined, stale]) {
    const line = buildLastPriceLine(bars, quote).data[0];
    assert.equal(line.yAxis, 50);
    assert.equal(line.lineStyle.color, period === '1d' ? 'green' : 'gray');
  }
  if (period !== '1d') {
    STATE._adjustedDaily = { symbol: '000002.SZ', source: 'alphafeed', bar: daily };
    assert.equal(buildLastPriceLine(bars, down).data[0].yAxis, 50);
    STATE._adjustedDaily = { symbol, source: 'akshare', bar: daily };
    assert.equal(buildLastPriceLine(bars, down).data[0].yAxis, 50);
    STATE._adjustedDaily = { symbol, source: 'alphafeed', bar: daily };
  }
  for (const [quote, price, color, chip] of [
    [down, 49.5, 'green', 'greenChip'], [up, 51.5, 'red', 'redChip'],
    [{ ...down, last_price: down.prev_close }, 51, 'gray', 'gray'],
    [{ ...down, prev_close: null }, 49.5, ...(period === '1d' ? ['green', 'greenChip'] : ['gray', 'gray'])],
  ]) {
    marketStore.quotes[symbol] = quote;
    updateLivePriceLine(quote, symbol);
    assert.deepEqual([marker.yAxis, marker.label.formatter, marker.lineStyle.color, marker.label.backgroundColor],
      [price, '现价 ' + price, color, chip]);
    assert.deepEqual(buildLastPriceLine(bars).data[0], marker);
  }
  delete marketStore.quotes[symbol];
  assert.equal(bars.at(-1).close, 50, '快照只更新现价线');
}
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_hfq_closed_bar_rejects_stale_snapshot_and_keeps_exact_close(self):
        functions = ("chartQuoteDay", "adjustedCloseState", "chartPriceSnapshot", "chartQuoteScale", "sessionKlineQuoteTime")
        script = "globalThis.ChanLive = require(" + json.dumps(str(INDEX_HTML.parent / "js/chan-live.js")) + ");\n"
        script += "\n".join(_extract_fn(self.src, name) for name in functions) + """
const assert = require('node:assert/strict');
const symbol = '600000.SH', day = '2026-12-25';
const timestamp = time => Date.parse(day + 'T' + time + '+08:00') / 1000;
const VisualMarketStore = { stamp: t => t * 1000 };
const meta = { source: 'alphafeed', adjust: 'hfq', session_phase: 'closed',
  bars_asof: day + ' 15:10:00', period_close: day + ' 15:00' };
const bars = [{ date: '2026-12-24', close: 50 }, { date: day, open: 50, close: 49.5 }];
const STATE = { symbol, period: '1d', klineData: { symbol, period: '1d', meta, klines: bars } };
const old = { quote_trade_date: day, timestamp: timestamp('14:57:00'), quote_status: 'close_pending',
  open: 10, last_price: 10.4, prev_close: 10 };
for (const status of ['close_pending', 'last_quote', 'live', undefined]) {
  assert.deepEqual(chartPriceSnapshot(bars, { ...old, quote_status: status }), { price: 49.5, change: -0.5 });
}
const final = { ...old, quote_status: 'close_confirmed', timestamp: timestamp('15:00:00'), last_price: 9.9 };
bars[1].open = 50.003;
assert.equal(chartPriceSnapshot(bars, final).price, 49.5, '已收盘时以实际收盘价为准');
bars[1].open = 50;
bars[1].close = 52;
meta.bars_asof = day + ' 14:59:59';
assert.equal(chartPriceSnapshot(bars, final).price, 49.5, '盘中柱允许收盘快照纠正');
meta.session_phase = 'break';
meta.bars_asof = day + ' 11:30:00';
assert.equal(chartPriceSnapshot(bars, { ...old, timestamp: timestamp('11:30:00'),
  quote_status: 'midday', last_price: 10.1 }).price, 50.5);
STATE.period = STATE.klineData.period = '1M';
STATE._adjustedDaily = {symbol,source:meta.source,bar:{open:50,date:day}};
meta.session_phase = 'closed';
meta.bars_asof = day + ' 15:01:00';
meta.period_close = '2026-12-31 15:00';
bars[1].close = 50.25;
assert.equal(chartPriceSnapshot(bars,old).price,50.25);
assert.equal(chartPriceSnapshot(bars,final).price,49.5);
meta.adjust = 'forward';
assert.equal(chartPriceSnapshot(bars, old).price, old.last_price);
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_merged_markline_renders_in_real_echarts(self):
        """markLine 必须是单个对象: 早期实现返回 [风控..., 现价] 数组, ECharts 5 会把
        整个 markLine 忽略 —— 一条线都画不出来。这里用真实 ECharts 渲染 SVG 断言
        4 条标注都出现, 且各自的配色/档位对得上。"""
        payload = {
            # 三档风控价都落在 K 线区间内 (区间外的线 ECharts 本就不渲染)
            "bars": [{"open": 10, "close": 10.5, "low": 9.7, "high": 12.2},
                     {"open": 10.5, "close": 11.2, "low": 9.6, "high": 12.4}],
            "live": 11.3,
            "risk": {"take_profit": 12.0, "breakeven": 10.05, "stop_loss": 9.8},
        }
        script = (
            _extract_const(self.src, "RISK_ITEMS") + "\n"
            + _extract_fn(self.src, "priceLineLabel") + "\n"
            + _extract_fn(self.src, "priceLineItem") + "\n"
            + _extract_fn(self.src, "chartQuoteDay") + "\n"
            + _extract_fn(self.src, "chartPriceSnapshot") + "\n"
            + _extract_fn(self.src, "buildLastPriceLine") + "\n"
            + _extract_fn(self.src, "chartQuoteScale") + "\n"
            + _extract_fn(self.src, "buildRiskLineItems") + "\n"
            + _extract_fn(self.src, "buildKlineMarkLines") + "\n"
            + "function riskOn() { return true; }\n"
            + "function C() { return { up: '#ef5350', down: '#26a69a',"
            + " riskTp: '#c97a00', riskBe: '#1565c0', riskSl: '#7b3fa0', riskFg: '#f0f0f0' }; }\n"
            + "function fmtPrice3(v) { return Number(v).toFixed(3); }\n"
            + "const echarts = require(process.argv[2]);\n"
            + "const p = JSON.parse(process.argv[1]);\n"
            + "const STATE = { symbol: 'X', risk: p.risk, _tagSlots: null };\n"
            + "const markLine = buildKlineMarkLines(p.bars, { last_price: p.live, prev_close: 10.5 });\n"
            + "const chart = echarts.init(null, null,"
            + " { renderer: 'svg', ssr: true, width: 600, height: 400 });\n"
            + "chart.setOption({ xAxis: { type: 'category',"
            + "   data: p.bars.map((_, i) => 'd' + i) },"
            + " yAxis: { type: 'value', scale: true },"
            + " series: [{ name: 'K线', type: 'candlestick',"
            + "   data: p.bars.map(b => [b.open, b.close, b.low, b.high]), markLine }] });\n"
            + "const svg = chart.renderToSVGString();\n"
            + "chart.dispose();  // SSR 下 zrender 动画循环会让 node 永不退出\n"
            + "process.stdout.write(JSON.stringify({ isArray: Array.isArray(markLine),"
            + " items: markLine.data.length, silent: markLine.silent, svg,"
            + " fgs: markLine.data.map(d => d.label.color),"
            + " texts: markLine.data.map(d => d.label.formatter) }));"
        )
        proc = subprocess.run(
            ["node", "-e", script, json.dumps(payload), str(ECHARTS_JS)],
            capture_output=True, check=True,
        )
        out = json.loads(proc.stdout.decode("utf-8"))
        svg = out.pop("svg")
        self.assertFalse(out["isArray"], "series.markLine 传数组会被 ECharts 整段忽略")
        self.assertEqual(out["items"], 4, "风控三条 + 现价线合并进一个 markLine")
        self.assertTrue(out["silent"])
        for text in ("止盈 12.000", "保本 10.050", "止损 9.800"):
            self.assertEqual(svg.count(text), 1, f"{text} 未画出")
        for color in ("#c97a00", "#1565c0", "#7b3fa0"):
            self.assertGreaterEqual(svg.count(color), 1, f"{color} 未用上")
        # 现价高于昨收 → 涨色
        self.assertGreaterEqual(svg.count("#ef5350"), 1, "现价线未画")
        # 四个签的字色必须同源 (亮色白字 / 暗色深字都由 --risk-fg 给), 不再现价签固定白字
        self.assertTrue(any("现价" in t for t in out["texts"]), "现价签文案丢了")
        self.assertEqual(set(out["fgs"]), {"#f0f0f0"}, f"四个签字色应一致: {out['fgs']}")


    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_position_badge_wiring(self):
        """syncPosition 的 DOM 接线: 徽章显隐 + 悬停文案 + 风控线开关显隐。

        口径: 「持仓中」徽章只看有没有 open 持仓 (不要求填风控价);
        「风控线」勾选框仍要求填了风控价 (没有价位就没有线可开关)。
        """
        payload = {"cases": [
            {"trades": None},
            {"trades": [{"id": 1, "status": "closed", "entry_date": "2026-01-01",
                         "take_profit": 11.2}]},
            {"trades": [{"id": 2, "status": "open", "type": "reverse_repo",
                         "entry_date": "2026-02-01", "take_profit": 11.2}]},
            # 持仓但没填风控价: 徽章显示, 开关不显示
            {"trades": [{"id": 3, "status": "open", "type": "simple", "entry_date": "2026-03-01",
                         "cost_price": 10.2, "quantity": 1000, "hold_days": 12}]},
            {"trades": [{"id": 4, "status": "open", "type": "simple", "entry_date": "2026-03-05",
                         "cost_price": 10.2, "quantity": 1000, "hold_days": 12,
                         "take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8}]},
        ]}
        script = (
            _extract_const(self.src, "RISK_ITEMS") + "\n"
            + "".join(_extract_fn(self.src, n) + "\n"
                      for n in ("openPositions", "pickOpenPosition", "pickOpenRiskPrices",
                                "holdingTip", "syncPosition"))
            + "const nodes = { 'info-holding': { style: {}, title: '' }, 'lbl-risk': { style: {} } };\n"
            + "function document$getElementById(id) { return nodes[id] || null; }\n"
            + "const document = { getElementById: document$getElementById };\n"
            + "function fmtPrice3(v) { return Number(v).toFixed(2); }\n"
            # syncPosition 末尾会请顶栏重算信息行能不能放下一行 (徽章显隐会改宽度) —— 本用例只测接线
            + "function scheduleFitInfoRow() {}\n"
            + "const STATE = { trades: null, risk: null, position: null };\n"
            + "const out = [];\n"
            + "for (const c of JSON.parse(process.argv[1]).cases) {\n"
            + "  STATE.trades = c.trades; syncPosition();\n"
            + "  out.push({ risk: STATE.risk, posId: STATE.position && STATE.position.id,"
            + " badge: nodes['info-holding'].style.display, tip: nodes['info-holding'].title,"
            + " toggle: nodes['lbl-risk'].style.display });\n"
            + "}\n"
            + "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(
            ["node", "-e", script, json.dumps(payload)],
            capture_output=True, check=True,
        )
        out = json.loads(proc.stdout.decode("utf-8"))

        self.assertIsNone(out[0]["posId"], "无交易记录不显示徽章")
        self.assertEqual(out[0]["badge"], "none")
        self.assertEqual(out[0]["toggle"], "none")
        self.assertEqual(out[0]["tip"], "")
        self.assertIsNone(out[1]["posId"], "已平仓不算持仓")
        self.assertEqual(out[1]["badge"], "none")
        self.assertIsNone(out[2]["posId"], "逆回购 status 恒为 open, 但不算持仓")
        self.assertEqual(out[2]["badge"], "none")

        self.assertEqual(out[3]["posId"], 3, "持仓即显示徽章, 不要求填风控价")
        self.assertEqual(out[3]["badge"], "")
        self.assertEqual(out[3]["toggle"], "none", "没风控价就没有线可开关")
        self.assertIsNone(out[3]["risk"])
        for token in ("持仓中", "买入均价 10.20", "1000 股", "建议持有 12 交易日"):
            self.assertIn(token, out[3]["tip"], f"悬停文案缺 {token}")

        self.assertEqual(out[4]["risk"], {"take_profit": 11.2, "breakeven": 10.05, "stop_loss": 9.8})
        self.assertEqual(out[4]["badge"], "")
        self.assertEqual(out[4]["toggle"], "", "有风控价时勾选框可见")
        for token in ("买入均价 10.20", "止盈 11.20", "保本 10.05", "止损 9.80"):
            self.assertIn(token, out[4]["tip"], f"悬停文案缺 {token}")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_hold_days_null_is_not_shown(self):
        """回归: 后端未关联模型时 hold_days 返回 null, 不能落进 Number(null)===0
        显示成「持有 0 天」(口径也不是已持有天数, 是模型建议的持仓交易日)."""
        script = (
            _extract_const(self.src, "RISK_ITEMS") + "\n"
            + _extract_fn(self.src, "holdingTip") + "\n"
            + "function fmtPrice3(v) { return Number(v).toFixed(2); }\n"
            + "const p = JSON.parse(process.argv[1]);\n"
            + "process.stdout.write(JSON.stringify([holdingTip(p.nullDays), holdingTip(p.days)]));"
        )
        payload = {"nullDays": {"cost_price": 10.2, "quantity": 1000, "hold_days": None},
                   "days": {"cost_price": 10.2, "quantity": 1000, "hold_days": 5}}
        proc = subprocess.run(["node", "-e", script, json.dumps(payload)],
                              capture_output=True, check=True)
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertNotIn("天", out[0], f"null 不该出现天数: {out[0]}")
        self.assertEqual(out[0], "持仓中 · 买入均价 10.20 · 1000 股")
        self.assertIn("建议持有 5 交易日", out[1])
        self.assertNotIn("持有 5 天", out[1], "不是已持有天数")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_badge_uses_latest_open_position(self):
        """多笔持仓时徽章跟最新一笔 (与图上风控价的取数同源, 都走 openPositions)。"""
        payload = {"cases": [{"trades": [
            {"id": 1, "status": "open", "entry_date": "2026-01-01", "cost_price": 9.0,
             "quantity": 100},
            {"id": 2, "status": "open", "entry_date": "2026-03-01", "cost_price": 10.2,
             "quantity": 1000, "stop_loss": 9.8},
        ]}]}
        script = (
            _extract_const(self.src, "RISK_ITEMS") + "\n"
            + "".join(_extract_fn(self.src, n) + "\n"
                      for n in ("openPositions", "pickOpenPosition", "pickOpenRiskPrices",
                                "holdingTip", "syncPosition"))
            + "const nodes = { 'info-holding': { style: {}, title: '' }, 'lbl-risk': { style: {} } };\n"
            + "const document = { getElementById: (id) => nodes[id] || null };\n"
            + "function fmtPrice3(v) { return Number(v).toFixed(2); }\n"
            # syncPosition 末尾会请顶栏重算信息行能不能放下一行 (徽章显隐会改宽度) —— 本用例只测接线
            + "function scheduleFitInfoRow() {}\n"
            + "const STATE = { trades: null, risk: null, position: null };\n"
            + "STATE.trades = JSON.parse(process.argv[1]).cases[0].trades;\n"
            + "syncPosition();\n"
            + "process.stdout.write(JSON.stringify({ posId: STATE.position.id,"
            + " tip: nodes['info-holding'].title, risk: STATE.risk }));"
        )
        proc = subprocess.run(["node", "-e", script, json.dumps(payload)],
                              capture_output=True, check=True)
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out["posId"], 2, "徽章取最新一笔持仓")
        self.assertIn("买入均价 10.20", out["tip"])
        self.assertEqual(out["risk"], {"stop_loss": 9.8}, "风控价取最新一笔带风控价的")


class PositionTradesSyncTest(unittest.TestCase):
    """交易记录/持仓在两条加载路径上的同步。

    回归 1: 分时换股不拉交易记录 → 「持仓中」徽章与图上风控线还是上一只股票的。
    回归 2: 迟到响应的竞态 —— 旧请求失败不能清掉新请求刚拿到的持仓。
    """

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def test_intraday_path_loads_trades_and_switch_clears(self):
        self.assertIn("setTrades(null)", _extract_fn(self.src, "resetSidePanelData"),
                      "换股先作废上一只的持仓")
        current = _extract_fn(self.src, "loadCurrent")
        self.assertLess(current.index("loadTrades(STATE.symbol)"), current.index("fetchIntraday()"))
        self.assertIn("resetSidePanelData()", current)

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_foreground_refreshes_until_today_is_verified(self):
        script = _extract_fn(self.src, "refreshChandelierSnapshot") + """
const symbol = '000001.SZ', t = {status:'open', exit_mode:'chandelier', atr_n:1, ch_asof:'2026-11-17'};
const STATE = {symbol, _marketLoadedSymbol:symbol, trades:[t]};
const document = {hidden:false}, marketClock = {state:{isTradingDay:true}};
const calls = [], loadTrades = s => calls.push(s), localDay = () => '2026-11-18';
let now = 1e12;
Date.now = () => now;
refreshChandelierSnapshot();
refreshChandelierSnapshot();
now += 60000; t.ch_asof = localDay(); refreshChandelierSnapshot();
now += 60000; t.ch_basis_verified = true; refreshChandelierSnapshot();
process.stdout.write(JSON.stringify(calls));
"""
        out = subprocess.run(["node", "-e", script], capture_output=True, check=True)
        self.assertEqual(json.loads(out.stdout), ["000001.SZ"] * 2)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_stale_response_does_not_clobber_new_data(self):
        script = (
            _extract_fn(self.src, "loadTrades") + "\n"
            + "const calls = []; const pending = [];\n"
            + "function setTrades(v) { calls.push(v); }\n"
            + "function fetch() { return new Promise((res) => pending.push(res)); }\n"
            + "const STATE = { _tradesSeq: 0, symbol: 'B', trades: null };\n"
            + "(async () => {\n"
            + "  const p1 = loadTrades('B');\n"
            + "  const p2 = loadTrades('B', true);\n"
            + "  pending[1]({ ok: true, json: () => Promise.resolve({ trades: [{ id: 9 }] }) });\n"
            + "  await p2;\n"
            + "  const afterNew = calls.length;\n"
            + "  pending[0]({ ok: false });\n"          # 旧请求迟到且失败
            + "  await p1;\n"
            + "  const out = { calls, afterNew };\n"
            + "  process.stdout.write(JSON.stringify(out));\n"
            + "})();"
        )
        proc = subprocess.run(["node", "-e", script], capture_output=True, check=True)
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out["calls"], [[{"id": 9}]],
                         "迟到的失败响应不得清掉新请求拿到的持仓")
        self.assertEqual(out["afterNew"], 1)


class MarkLineLayoutRenderTest(unittest.TestCase):
    """真实 ECharts + 真实签位逻辑: 现价与风控价几乎同价时, 两个签必须错开。

    走的就是生产路径: 建图 → 用真实投影算签位 → 只推一次 markLine (增量 setOption,
    同 updateLivePriceLine)。早期实现四签同列重叠, 就是这里要盯住的回归点。
    """

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def _run(self, payload):
        fns = ["stackTags", "tagLabelPos", "priceLineLabel", "priceLineItem",
               "chartQuoteDay", "chartPriceSnapshot", "buildLastPriceLine", "chartQuoteScale", "buildRiskLineItems",
               "buildKlineMarkLines", "spanPx", "cacheGridRects", "chartModel", "priceYMapper",
               "tagBars", "tagColumnCtx", "layoutPriceTagSlots"]
        script = (
            "".join(_extract_const(self.src, n) + "\n"
                    for n in ("TAG_PITCH", "TAG_HUG", "TAG_MAX_SHIFT", "TAG_BOX_H"))
            + _extract_const(self.src, "RISK_ITEMS") + "\n"
            + "".join(_extract_fn(self.src, n) + "\n" for n in fns)
            + "const echarts = require(process.argv[2]);\n"
            + "const p = JSON.parse(process.argv[1]);\n"
            + "function riskOn() { return true; }\n"
            + "function C() { return { up: '#ef5350', down: '#26a69a', riskTp: '#c97a00',"
            + " riskBe: '#1565c0', riskSl: '#7b3fa0' }; }\n"
            + "function fmtPrice3(v) { return String(+Number(v).toFixed(3)); }\n"
            + "const GRIDS = [{ top: '12%', height: '60%', left: '8%', right: '2%' }];\n"
            + "const STATE = { symbol: 'X', period: '1d', risk: p.risk, _tagSlots: null,"
            + " _gridRects: null, klineData: { meta: { adjust: 'forward' }, klines: p.bars } };\n"
            + "const chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width: 600, height: 400 });\n"
            + "STATE.chart = chart;\n"
            + "chart.setOption({ grid: GRIDS[0], xAxis: { type: 'category',"
            + " data: p.bars.map((_, i) => 'd' + i) }, yAxis: { type: 'value', scale: true },"
            + " series: [{ name: 'K线', type: 'candlestick',"
            + " data: p.bars.map(b => [b.open, b.close, b.low, b.high]) }] });\n"
            + "cacheGridRects(GRIDS);   // 与实际 grid 一致, 否则列边界与 ECharts 对不上\n"
            + "const shots = [];\n"
            + "for (const tick of p.ticks) {\n"
            + "  const quote = { last_price: tick.live, prev_close: p.bars[0].close };\n"
            + "  layoutPriceTagSlots(p.bars, quote);\n"
            + "  // SSR 没有动画循环可 flush lazyUpdate, 这里同步提交 (合并语义与线上一致)\n"
            + "  chart.setOption({ series: [{ name: 'K线', markLine: buildKlineMarkLines(p.bars, quote) }] },"
            + " { silent: true });\n"
            + "  const svg = chart.renderToSVGString();\n"
            + "  const labels = {};\n"
            + "  for (const [t, name] of Object.entries(tick.labels)) {\n"
            + "    const i = svg.indexOf('>' + t + '<');\n"
            + "    if (i < 0) { labels[name] = null; continue; }\n"
            + "    const head = svg.slice(0, i);\n"
            + "    const tr = [...head.matchAll(/transform=\"translate\\((-?[0-9.]+) (-?[0-9.]+)\\)\"/g)].pop();\n"
            + "    const ly = [...head.matchAll(/<text[^>]*\\sy=\"(-?[0-9.]+)\"/g)].pop();\n"
            + "    labels[name] = (tr && ly) ? +(Number(tr[2]) + Number(ly[1])).toFixed(2) : null;\n"
            + "  }\n"
            + "  const model = chart.getModel(), series = model.getSeriesByName('K线')[0];\n"
            + "  const marker = model.getComponent('markLine').constructor.getMarkerModelFromSeries(series, 'markLine');\n"
            + "  const lines = marker.getData();\n"
            + "  const liveY = lines.getItemLayout(lines.count() - 1)?.[0]?.[1];\n"
            + "  const quoteY = chart.convertToPixel({ yAxisIndex: 0 }, tick.live);\n"
            + "  shots.push({ labels, slots: STATE._tagSlots, liveY, quoteY });\n"
            + "}\n"
            + "chart.dispose();\n"
            + "process.stdout.write(JSON.stringify(shots));"
        )
        proc = subprocess.run(["node", "-e", script, json.dumps(payload), str(ECHARTS_JS)],
                              capture_output=True, check=True)
        return json.loads(proc.stdout.decode("utf-8"))

    def _payload(self, live_price):
        # 三档风控价都在 K 线区间内 (区间外的线 ECharts 本就不渲染); 11.02/10.98 只差
        # 0.04 (~3px) → 两个风控签天然叠在一起, 必须靠错位分开。
        risk = {"take_profit": 12.0, "breakeven": 11.02, "stop_loss": 10.98}
        names = {"保本 11.02": "保本签", "止损 10.98": "止损签", "止盈 12": "止盈签"}
        return {
            "bars": [{"open": 10, "close": 10.5, "low": 9.7, "high": 12.2},
                     {"open": 10.5, "close": 11.2, "low": 9.6, "high": 12.4}],
            "risk": risk,
            "ticks": [{"live": live_price,
                       "labels": dict({self._price_label(live_price): "现价签"}, **names)}],
        }

    @staticmethod
    def _price_label(price):
        """与镜像里的现价签口径一致: 「现价 <最多 3 位小数, 去尾随 0>」"""
        return "现价 " + f"{price:.3f}".rstrip("0").rstrip(".")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_forward_etf_live_line_moves_at_thousandth_tick(self):
        for risk in (None, {"stop_loss": 0.812}):
            with self.subTest(risk=risk):
                shots = self._run({
                    "bars": [{"open": 0.822, "close": 0.823, "low": 0.81, "high": 0.835}],
                    "risk": risk,
                    "ticks": [{"live": price, "labels": {}} for price in (0.823, 0.824)],
                })
                for shot in shots:
                    self.assertAlmostEqual(shot["liveY"], shot["quoteY"])
                self.assertLess(shots[1]["liveY"], shots[0]["liveY"])

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_close_levels_are_pushed_apart(self):
        # 现价 11.05, 保本 11.02, 止损 10.98 三档挤在 0.07 内 → 不错开就是几个签叠在一起
        shots = self._run(self._payload(11.05))
        labels = shots[0]["labels"]
        for name in ("现价签", "保本签", "止损签", "止盈签"):
            self.assertIsNotNone(labels[name], f"{name} 未渲染")
        ys = sorted(labels.values())
        for a, b in zip(ys, ys[1:]):
            self.assertGreaterEqual(round(b - a, 1), 14, f"标签盒重叠 (盒高 14): {ys}")
        # 现价签钉在自己的线上 (最高优先级, 不许被挪走)
        slot = shots[0]["slots"]["last"]
        self.assertFalse(slot.get("dropped"))
        self.assertLess(abs(slot["centerY"] - slot["lineY"]), 20)
        # 让位的是与邻居挤在一起的保本签
        self.assertGreater(abs(shots[0]["slots"]["breakeven"]["centerY"]
                               - shots[0]["slots"]["breakeven"]["lineY"]), 1)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_labels_follow_price_when_it_moves(self):
        """现价波动 → 下一 tick 重新错开 (不能只在建图时算一次)。"""
        payload = self._payload(11.05)
        risk_names = {"保本 11.02": "保本签", "止损 10.98": "止损签", "止盈 12": "止盈签"}
        payload["ticks"] = [
            {"live": 11.05, "labels": dict({self._price_label(11.05): "现价签"}, **risk_names)},
            {"live": 12.04, "labels": dict({self._price_label(12.04): "现价签"}, **risk_names)},  # 贴到止盈上
        ]
        shots = self._run(payload)
        for shot in shots:
            ys = sorted(v for v in shot["labels"].values() if v is not None)
            self.assertEqual(len(ys), 4, f"每 tick 四签都要在: {shot['labels']}")
            for a, b in zip(ys, ys[1:]):
                self.assertGreaterEqual(round(b - a, 1), 14, f"有 tick 又叠上了: {ys}")
        # 第二 tick 主动权交给止盈价 (它和现价挤在一起)
        first, second = shots[0]["slots"], shots[1]["slots"]
        self.assertGreater(abs(first["breakeven"]["centerY"] - first["breakeven"]["lineY"]), 1)
        self.assertGreater(abs(second["take_profit"]["centerY"] - second["take_profit"]["lineY"]), 1)
        # 现价签在两个 tick 都跟着自己的线走 (及时调整)
        for shot in shots:
            self.assertLess(abs(shot["slots"]["last"]["centerY"]
                                - shot["slots"]["last"]["lineY"]), 20)


    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_symbol_link_wiring(self):
        """股吧地址口径 + 无代码时摘掉链接 (名称不可点、无提示)。"""
        payload = {"cases": [
            {"symbol": "000001.SH", "is_index": True},
            {"symbol": "399001.SZ", "is_index": True},
            {"symbol": "510300.SH", "is_etf": True},
            {"symbol": "002472.SZ"},
            {"symbol": "", "is_index": True},
        ]}
        script = (
            "".join(_extract_fn(self.src, n) + "\n" for n in ("gubaUrl", "updateSymbolLink"))
            + "const nodes = { 'info-sym': { href: '#', title: '', removed: [],"
            + " removeAttribute(a) { this.removed.push(a); delete this[a]; } } };\n"
            + "const document = { getElementById: (id) => nodes[id] || null };\n"
            + "const out = [];\n"
            + "for (const c of JSON.parse(process.argv[1]).cases) {\n"
            + "  nodes['info-sym'].href = '#'; nodes['info-sym'].title = ''; nodes['info-sym'].removed = [];\n"
            + "  updateSymbolLink(c);\n"
            + "  out.push({ url: gubaUrl(c.symbol, !!c.is_index, !!c.is_etf),"
            + "    href: nodes['info-sym'].href, title: nodes['info-sym'].title,"
            + "    removed: nodes['info-sym'].removed.slice() });\n"
            + "}\n"
            + "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(["node", "-e", script, json.dumps(payload)],
                              capture_output=True, check=True)
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out[0]["url"], "https://guba.eastmoney.com/list,zssh000001.html",
                         "沪市指数 zs+市场前缀")
        self.assertEqual(out[1]["url"], "https://guba.eastmoney.com/list,zssz399001.html",
                         "深市指数 zssz")
        self.assertEqual(out[2]["url"], "https://guba.eastmoney.com/list,sh510300.html",
                         "ETF 小写市场前缀")
        self.assertEqual(out[3]["url"], "https://guba.eastmoney.com/list,002472.html",
                         "个股裸 6 位")
        for i in (0, 1, 2, 3):
            self.assertEqual(out[i]["href"], out[i]["url"], "有代码就写进 href")
            self.assertEqual(out[i]["title"], "去股吧")
            self.assertEqual(out[i]["removed"], [])
        self.assertEqual(out[4]["url"], "", "无代码没有股吧页")
        self.assertEqual(out[4]["removed"], ["href", "title"], "无股吧页要摘掉 href/title")
        # 点代码要阻止跳转, 否则复制被链接导航盖掉
        self.assertIn("ev.preventDefault()", self.src)
        self.assertIn("ev.stopPropagation()", self.src)


    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_chandelier_chart_lines(self):
        today = "2026-11-18"
        script = (
            _extract_const(self.src, "RISK_ITEMS") + "\n"
            + "const VisualMarketClock = { shanghaiDay: () => '2026-11-18' };\n"
            + _extract_fn(self.src, "localDay") + "\n"
            + _extract_fn(self.src, "openPositions") + "\n"
            + _extract_fn(self.src, "pickOpenRiskPrices") + "\n"
            + _extract_fn(self.src, "priceLineLabel") + "\n"
            + _extract_fn(self.src, "priceLineItem") + "\n"
            + _extract_fn(self.src, "chartQuoteScale") + "\n"
            + _extract_fn(self.src, "buildRiskLineItems") + "\n"
            + "function riskOn() { return true; }\n"
            + "function C() { return { riskTp: '#c97a00', riskBe: '#1565c0', riskSl: '#7b3fa0', riskFg: '#f0f0f0' }; }\n"
            + "function fmtPrice3(v) { return Number(v).toFixed(2); }\n"
            + "const STATE = { risk: null, riskItems: null, _tagSlots: null };\n"
            + f"const t = [{{ id: 1, status: 'open', entry_date: '2026-11-16', exit_mode: 'chandelier', atr_n: 0.5, stop_loss: 9.25, ch_asof: '{today}', ch_stop: 10.1, ch_armed: 1, ch_close: 10.6, ch_reason: '吊灯回撤' }}];\n"
            + "STATE.risk = pickOpenRiskPrices(t);\n"
            + "const items = buildRiskLineItems().map(x => x.label.formatter);\n"
            + "process.stdout.write(JSON.stringify(items));"
        )
        proc = subprocess.run(["node", "-e", script], capture_output=True, check=True)
        labels = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(labels, ["保本止损 10.10", "吊灯回撤 10.60"])

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_chandelier_hides_unverified_levels_until_intraday_refresh(self):
        functions = ("openPositions", "pickOpenPosition", "pickOpenRiskPrices", "holdingTip", "syncPosition",
                     "refreshChandelierSnapshot", "priceLineLabel", "priceLineItem", "chartQuoteScale", "buildRiskLineItems")
        script = _extract_const(self.src, "RISK_ITEMS") + "\n" + "\n".join(
            _extract_fn(self.src, name) for name in functions) + """
const assert = require('node:assert/strict');
const day = '2026-11-18', prior = '2026-11-17', symbol = '000001.SZ';
const STATE = {symbol, _marketLoadedSymbol:symbol};
const localDay = () => day, fmtPrice3 = v => v.toFixed(3), riskOn = () => true, C = () => ({});
const badge = {style:{}}, toggle = {style:{}}, marketClock = {state:{isTradingDay:true}};
const document = {hidden:false, getElementById:id => id === 'info-holding' ? badge : toggle};
const scheduleFitInfoRow = () => {};
const old = {status:'open', entry_date:prior, exit_mode:'chandelier', atr_n:0.5, entry_price:10,
  stop_loss:9.25, ch_asof:day, ch_stop:9.25, ch_basis_entry:9.8, ch_close:9.8, ch_reason:'吊灯回撤'};
const verified = {...old, ch_basis_verified:1, ch_basis_entry:5, ch_stop:4.625, ch_close:4.9};
const prices = () => buildRiskLineItems().map(line => line.yAxis);
function show(record) {
  STATE.trades = [record, {status:'open', entry_date:'2026-11-01', stop_loss:8}];
  syncPosition();
}
for (const type of ['simple', 'batch']) {
  show({...old, type}); // 旧接口未返回核验字段
  assert.deepEqual(prices(), [9.25, 9.8]);
  show({...old, type, ch_asof:null, ch_basis_verified:null});
  assert.deepEqual(prices(), type === 'simple' ? [9.25] : []);
  assert.doesNotMatch(badge.title, /价格口径待核验/);
  for (const ch_basis_verified of [false, 0, null]) {
    for (const ch_asof of [day, prior]) {
      show({...old, type, ch_basis_verified, ch_asof});
      assert.deepEqual(prices(), []);
      assert.equal(STATE.riskItems, null);
      assert.equal(toggle.style.display, 'none');
      assert.match(badge.title, /价格口径待核验/);
      assert.doesNotMatch(badge.title, /9.250|9.800|监控基准|盘中止损|吊灯回撤|沿用/);
    }
    const opening = type === 'batch' ? {ch_entry_date:day} : {entry_date:day};
    show({...old, type, ch_basis_verified, ...opening});
    assert.deepEqual(prices(), [9.25]);
    assert.match(badge.title, /试算.*建仓当日不检查止损/);
  }
}
show({...old, type:'batch', ch_basis_verified:0});
let reads = 0, now = 1e12;
Date.now = () => now;
function loadTrades(s) {
  assert.equal(s, symbol);
  reads++;
  show({...verified, type:'batch'});
}
refreshChandelierSnapshot();
assert.deepEqual(prices(), [4.625, 4.9]);
assert.equal(toggle.style.display, '');
assert.match(badge.title, /当日监控基准 5.000.*盘中止损 4.625.*吊灯回撤 4.900/);
assert.doesNotMatch(badge.title, /待核验|9.250|9.800/);
now += 60000;
refreshChandelierSnapshot();
assert.equal(reads, 1);
show({...old, exit_mode:'', ch_basis_verified:0});
assert.deepEqual(prices(), [9.25]); // 普通三价风控独立于吊灯快照
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_batch_chandelier_current_cycle_and_intraday_basis(self):
        functions = ("openPositions", "pickOpenPosition", "pickOpenRiskPrices", "holdingTip",
                     "priceLineLabel", "priceLineItem", "chartQuoteScale", "buildRiskLineItems")
        script = _extract_const(self.src, "RISK_ITEMS") + "\n" + "\n".join(
            _extract_fn(self.src, name) for name in functions) + """
const assert = require('node:assert/strict');
const localDay = () => '2026-11-18', fmtPrice3 = v => v.toFixed(3), riskOn = () => true, C = () => ({});
const STATE = {};
const older = {id: 2, type: 'simple', status: 'open', entry_date: '2026-11-10', stop_loss: 8};
const batch = {id: 1, type: 'batch', status: 'open', entry_date: '2026-10-01', ch_entry_date: '2026-11-17',
  entry_price: 12, cost_price: 15, quantity: 200, exit_mode: 'chandelier', atr_n: 1, stop_loss: 10.5,
  ch_asof: localDay(), ch_stop: 8.5, ch_basis_entry: 10, ch_held: 1, ch_reason: '吊灯回撤', ch_close: 9};
function view(trade) {
  const rows = [older, trade];
  const position = pickOpenPosition(rows);
  assert.equal(position.id, 1); // 清仓重开后，当前连续持仓晚于另一笔单笔交易
  STATE.risk = pickOpenRiskPrices(rows);
  return {tip: holdingTip(position), labels: buildRiskLineItems().map(line => line.label.formatter)};
}
const current = view(batch);
assert.deepEqual(current.labels, ['盘中止损 8.500', '吊灯回撤 9.000']);
assert.match(current.tip, /持仓成交均价 12.000.*当日监控基准 10.000/);
assert.doesNotMatch(current.tip, /15.000|10.500/);
assert.doesNotMatch(view({...batch, ch_basis_entry: 12}).tip, /当日监控基准/);
for (const delta of [{ch_asof: null}, {ch_asof: '2026-11-17'}, {ch_asof: '2026-11-19'}, {ch_stop: null}]) {
  const missing = view({...batch, ...delta});
  assert.deepEqual(missing.labels, []); // 不能显示试算线、过期快照或另一笔交易的风控线
  assert.match(missing.tip, /等待当日监控价/);
  assert.doesNotMatch(missing.tip, /沿用|盘中止损|当日监控基准/);
}
const opening = view({...batch, ch_entry_date: localDay(), ch_asof: null});
assert.deepEqual(opening.labels, ['试算价（建仓当日不检查止损） 10.500']);
assert.match(opening.tip, /试算初始止损 10.500.*建仓当日不检查止损/);
assert.doesNotMatch(opening.tip, /当日监控基准|等待当日监控价/);
assert.equal(pickOpenPosition([older, {...batch, atr_n: null}]).id, 2);
assert.equal(pickOpenPosition([older, {...batch, weekly_strategy: 'stock'}]).id, 2);
assert.match(holdingTip({...batch, exit_mode: ''}), /买入均价 15.000/);
const simple = {...batch, type: 'simple', ch_asof: '2026-11-17'};
assert.equal(pickOpenRiskPrices([simple]).stop_loss, 8.5);
assert.match(holdingTip(simple), /沿用 2026-11-17/);
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_chandelier_opening_day_stays_a_preview_after_snapshot(self):
        functions = ("openPositions", "pickOpenRiskPrices", "holdingTip", "priceLineLabel",
                     "priceLineItem", "chartQuoteScale", "buildRiskLineItems")
        script = "\n".join(_extract_fn(self.src, name) for name in functions) + """
const assert = require('node:assert/strict');
const first = '2026-11-20', next = '2026-11-23';
let day;
const STATE = {}, localDay = () => day, fmtPrice3 = v => v.toFixed(3), riskOn = () => true, C = () => ({});
const opening = {status:'open', exit_mode:'chandelier', atr_n:1, entry_date:first, stop_loss:10.5};
const snapshot = {ch_asof:first, ch_stop:10.48, ch_held:0, ch_reason:'吊灯回撤', ch_close:11};
function view(position) {
  STATE.risk = pickOpenRiskPrices([position]);
  return {tip:holdingTip(position), labels:buildRiskLineItems().map(line => line.label.formatter)};
}
for (const trade of [
  {...opening, type:'simple'},
  {...opening, type:'batch'},
  {...opening, type:'batch', entry_date:'2026-11-02', ch_entry_date:first},
]) {
  day = first;
  for (const [info, price] of [[{}, '10.500'], [snapshot, '10.480']]) {
    const {tip, labels} = view({...trade, ...info});
    assert.deepEqual(labels, ['试算价（建仓当日不检查止损） ' + price]);
    assert.ok(tip.includes('试算初始止损 ' + price));
    assert.match(tip, /建仓当日不检查止损，下一交易日起监控/);
    assert.doesNotMatch(tip, /盘中止损|保本止损|吊灯回撤|等待当日监控价/);
  }
  day = next;
  const waiting = view({...trade, ...snapshot});
  assert.doesNotMatch(waiting.tip, /试算|不检查止损/);
  if (trade.type === 'batch') {
    assert.deepEqual(waiting.labels, []);
    assert.match(waiting.tip, /等待当日监控价/);
  } else {
    assert.match(waiting.tip, /盘中止损.*沿用 2026-11-20/);
  }
  const current = view({...trade, ...snapshot, ch_asof:next, ch_held:1});
  assert.deepEqual(current.labels, ['盘中止损 10.480', '吊灯回撤 11.000']);
  assert.match(current.tip, /盘中止损 10.480.*持有 1 日/);
  assert.doesNotMatch(current.tip, /试算|不检查止损/);
}
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_hfq_unusable_anchor_retries_and_late_response_cannot_replace_new_source(self):
        fns = ("chartQuoteDay", "chartQuoteScale", "refreshAdjustedDailyAnchor")
        script = "\n".join(_extract_fn(self.src, n) for n in fns) + """
const assert = require('node:assert/strict');
const symbol = '000001.SZ', day = '2026-11-18';
const quote = {quote_trade_date:day, open:10, last_price:10.5};
const marketStore = {quotes:{[symbol]:quote}}, document = {hidden:false};
const STATE = {symbol, period:'1w', klineData:{symbol, period:'1w', meta:{adjust:'hfq', source:'alphafeed'}}};
let now = 100000, calls = 0, redraws = 0, finish;
Date.now = () => now;
const updateChart = () => redraws++;
async function fetch() {
  const source = STATE.klineData.meta.source;
  const open = [0, 50, 40][calls++];
  if (calls === 3) await new Promise(resolve => { finish = resolve; });
  return {ok:true, json:async()=>({symbol, meta:{adjust:'hfq',source}, bars:[{date:day,open,close:open}]})};
}
(async()=>{
  await refreshAdjustedDailyAnchor();
  assert.equal(redraws,0);
  assert.equal(chartQuoteScale(),null);
  now += 59999;
  await refreshAdjustedDailyAnchor();
  assert.equal(calls,1);
  now++;
  await refreshAdjustedDailyAnchor();
  assert.equal(chartQuoteScale(),5);
  assert.equal(redraws,1);
  STATE.klineData.meta.source = 'akshare';
  const incoming = refreshAdjustedDailyAnchor();
  STATE.klineData.meta.source = 'alphafeed';
  finish();
  await incoming;
  assert.equal(chartQuoteScale(),5);
  assert.equal(redraws,1);
  STATE._adjustedDaily = null;
  Object.assign(quote,{quote_status:'close_confirmed',last_price:10,volume:200});
  fetch = async () => ({ok:true,json:async()=>({symbol,meta:{adjust:'hfq',source:'alphafeed'},
    bars:[{date:day,open:0,close:48,volume:200}]})});
  await refreshAdjustedDailyAnchor();
  assert.equal(chartQuoteScale(),4.8,'同量的确认收盘价可在缺开盘价时换算');
  assert.equal(redraws,2);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_hfq_chart_uses_same_day_scale_in_all_periods(self):
        fns = ("chartQuoteDay", "chartQuoteScale", "priceLineLabel", "priceLineItem", "buildRiskLineItems",
               "refreshAdjustedDailyAnchor")
        script = "\n".join(_extract_fn(self.src, n) for n in fns) + """
const assert = require('node:assert/strict');
const symbol = '000001.SZ', day = '2026-11-18';
const daily = {date:day,open:50,close:51};
const q = {quote_trade_date:day, open:10, last_price:10.5};
const marketStore = {quotes:{[symbol]:q}};
const STATE = {symbol,period:'1d',risk:{stop_loss:9.5,close_line:9.8},
  riskItems:[{key:'stop_loss',label:'盘中止损'},{key:'close_line',label:'吊灯回撤'}],
  klineData:{symbol,period:'1d',meta:{adjust:'hfq',source:'alphafeed'},klines:[daily]}};
const riskOn=()=>true, C=()=>({}), fmtPrice3=String, document={hidden:false};
const ys=()=>buildRiskLineItems().map(x=>x.yAxis);
let loads=0, redraws=0;
const fetch=async url=>{loads++; return {ok:true,json:async()=>({symbol,meta:{adjust:'hfq',source:'alphafeed'},bars:[daily]})};};
function updateChart(){redraws++;}
(async()=>{
  assert.deepEqual(ys(),[47.5,49]); // 最新价与后复权K线尾价为不同采样时刻
  assert.equal(buildRiskLineItems()[0].label.formatter,'盘中止损 9.5');
  q.quote_trade_date = '2026-11-17'; assert.deepEqual(ys(),[]);
  q.quote_trade_date = day;
  STATE.period=STATE.klineData.period='1w'; STATE.klineData.klines=[{date:day,open:35,close:51}];
  assert.deepEqual(ys(),[]);
  const risk = STATE.risk;
  STATE.risk = null;
  await refreshAdjustedDailyAnchor();
  assert.equal(chartQuoteScale(),5);
  STATE.risk = risk;
  assert.deepEqual(ys(),[47.5,49]);
  STATE.period=STATE.klineData.period='1M'; await refreshAdjustedDailyAnchor(); assert.deepEqual(ys(),[47.5,49]);
  assert.equal(loads,1); assert.equal(redraws,1);
  STATE.period='intraday'; assert.deepEqual(ys(),[9.5,9.8]);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(["node", "-e", script], capture_output=True, check=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
