# -*- coding: utf-8 -*-
"""交易页表单、风控列和交易页/监控页现价快照的 JS 回归测试。

背景 (bug): commit 9f6e9f9 给 LiveMarket 加了时段门控后, 盘后/午休 tick() 直接
return, 一个行情请求都不发, 交易记录「现价」整列 —; 且交易页翻页/筛选后
loadTrades 不重订阅, 当前页平仓标的盘中也无现价。

回归点:
  * trades.html loadTrades 必须调用 refreshQuotes (翻页/筛选后重订阅);
  * trades.refreshQuotes / monitor.loadQuotes 必须带盘外 /api/quotes 快照兜底,
    且经 liveQuotes.accept('quote', …, 'embedded') 走统一通道;
  * 两页的 active/streamActive 门控必须保留 (盘中续刷仍受控, 盘后不得持续轮询),
    且时段口径只来自共享的 market-clock.js。

运行:
    venv/Scripts/python.exe -m unittest visual/test/test_trades_quotes_js.py -v
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
_TRADES_HTML = _VISUAL_DIR / "static" / "trades.html"
_MONITOR_HTML = _VISUAL_DIR / "static" / "monitor.html"

for p in (str(_VISUAL_DIR), str(Path(__file__).resolve().parent)):
    if p not in sys.path:
        sys.path.insert(0, p)

from js_test_util import require_node, run_node  # noqa: E402


def _extract_fn(src: str, name: str) -> str:
    """按大括号配对抽取函数源码 (保留 async 前缀)。"""
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        raise AssertionError(f"未找到 function {name}")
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


class TradesQuotesStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trades = _TRADES_HTML.read_text(encoding="utf-8")
        cls.monitor = _MONITOR_HTML.read_text(encoding="utf-8")

    def test_load_trades_resubscribes_quotes(self):
        body = _extract_fn(self.trades, "loadTrades")
        self.assertIn("refreshQuotes", body, "翻页/筛选后必须重订阅现价")

    def test_trades_refresh_quotes_has_snapshot_fallback(self):
        body = _extract_fn(self.trades, "refreshQuotes")
        self.assertIn("setSymbols", body)
        self.assertIn("fetchQuoteSnapshot", body)
        snap = _extract_fn(self.trades, "fetchQuoteSnapshot")
        self.assertIn("/api/quotes", snap, "需要不受门控的直连快照兜底")
        self.assertIn("accept('quote', s, q, 'embedded')", snap, "须走统一 accept 通道")

    def test_monitor_load_quotes_has_snapshot_fallback(self):
        body = _extract_fn(self.monitor, "loadQuotes")
        self.assertIn("setSymbols", body)
        self.assertIn("/api/quotes", body, "需要盘外快照兜底")
        self.assertIn('accept("quote", s, q, "embedded")', body, "须走统一 accept 通道")

    def test_session_gates_kept(self):
        # 门控保留: 盘中由 LiveMarket 续刷, 盘后靠快照兜底而非持续轮询。
        # 断言"有门控"而不是某个函数名 —— 名字会演进, 断的是不变量。
        for label, src in (("trades", self.trades), ("monitor", self.monitor)):
            with self.subTest(page=label):
                self.assertIn("new VisualMarketClock.MarketClock(", src)
                self.assertIn("marketClock.start()", src)
                self.assertRegex(src, r"active: \(\) =>[^\n]*canAutoRefresh\(\)",
                                 "现价轮询必须按时段时钟门控")
                self.assertRegex(src, r"streamActive: \(\) =>[^\n]*canStreamQuotes\(\)",
                                 "建流门槛与取数门槛必须分开")
                self.assertNotIn("inAshareSession", src,
                                 "各页不得再自己拼时段判断 (唯一口径在 market-clock.js)")
        # 交易页还要求已登录 (未登录时连快照兜底也不该发)
        self.assertIn("active: () => !!state.user && canAutoRefresh()", self.trades)


class TradesQuotesBehaviorTest(unittest.TestCase):
    """用 stub 全局跑真实抽取函数, 断言快照兜底的请求/灌入行为。"""

    @classmethod
    def setUpClass(cls):
        require_node()
        cls.trades = _TRADES_HTML.read_text(encoding="utf-8")
        cls.monitor = _MONITOR_HTML.read_text(encoding="utf-8")

    def test_financing_checkbox_preserves_saved_rate_and_handles_unavailable_fees(self):
        functions = ("financingOption", "pctToInput", "readFinancingRate", "legSummaryHtml", "escHtml")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const state = {fees: null, legs: [{}]};
const DEFAULT_FEES_UI = {financing_rate: 0.0699};
assert.match(financingOption(null), /disabled.*费率未加载/s);
const saved = financingOption({financing_rate: 0.05}, 0);
assert.match(saved, /value="0.05" checked.*年利率 5%/s);
assert.doesNotMatch(saved, /disabled/);
state.fees = {};
assert.match(financingOption(null), /value="0.0699".*年利率 6.99%/s);
state.fees = {financing_rate: 0.07};
assert.match(financingOption(null), /value="0.07".*年利率 7%/s);
const reverted = financingOption({financing_rate: null, _originalFinancingRate: 0.05}, 0);
assert.match(reverted, /value="0.05"/);
assert.doesNotMatch(reverted, /checked/);
assert.match(financingOption({financing_rate: 0}), /value="0" checked.*年利率 0%/s);
assert.match(legSummaryHtml({side: 'buy', financing_rate: 0}, 0), /融资买入/);
assert.equal(readFinancingRate({checked: true, value: '0'}), 0);
assert.equal(readFinancingRate({checked: false, value: '0.0699'}), null);
console.log('ok');
"""
        self.assertEqual(run_node(script), "ok")

    def test_batch_live_price_rounds_current_cycle_before_adding_closed_pnl(self):
        functions = ("positionCost", "batchPnlAtPrice")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const row = {status:'open', entry_price:2.5, quantity:200, pnl:-15.03, gross_pnl:0,
  position_cost:500, valuation:{settled_pnl:-10.02, net_outlay:505.005}};
assert.deepEqual(batchPnlAtPrice(row, 2.5), {gross:0, netPnl:-15.03});
// 本轮盈利 4.995 元取到 5.00 元，再与前一轮 -10.02 元相加。
assert.deepEqual(batchPnlAtPrice(row, 2.55), {gross:10, netPnl:-5.02});
assert.deepEqual(batchPnlAtPrice(row, null), {gross:0, netPnl:-15.03});
assert.deepEqual(batchPnlAtPrice({...row, status:'closed'}, 2.55), {gross:0, netPnl:-15.03});
const legacy = {status:'open', entry_price:10, quantity:100, pnl:20, fees:10};
assert.deepEqual(batchPnlAtPrice(legacy, 11), {gross:130, netPnl:120});
console.log('ok');
"""
        self.assertEqual(run_node(script), "ok")

    def test_financing_tip_distinguishes_zero_interest_from_fees_off(self):
        functions = ("hasFinancing", "financingInterestForDisplay", "fmtMoney", "fmtFee", "pnlClass", "buildPnlTip")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const state = {deductFees: true};
const trade = {type: 'batch', fee_breakdown: {buy_comm: 5, financing_interest: 0},
  legs: [{side:'buy', financing_rate:null}, {side:'buy', financing_rate: 0.0699}]};
assert.ok(hasFinancing(trade));
assert.ok(hasFinancing({type: 'simple', financing_rate: 0}));
assert.ok(!hasFinancing({type: 'reverse_repo', financing_rate: 0.0699}));
assert.ok(!hasFinancing({type: 'batch', legs: [{side:'buy'}]}));
assert.match(buildPnlTip(trade, null, 5, null, null), /融资利息.*0.00.*费用合计.*5.00/s);
// 刻意制造与旧字段不同的显示值，确保优先使用服务端金额，零也不能被当作缺省。
trade.fee_breakdown = {buy_comm: 5, financing_interest: 0.005, total: 5.005,
  financing_interest_display: 0, total_display: 5};
assert.equal(financingInterestForDisplay(trade.fee_breakdown), 0);
assert.equal(financingInterestForDisplay({financing_interest: 0.005}), 0.005);
assert.match(buildPnlTip(trade, 0, 5.005, -5, 0), /融资利息.*0.00.*费用合计.*5.00/s);
state.deductFees = false;
const tip = buildPnlTip(trade, 0, 0, 0, 0);
assert.match(tip, /未扣除/);
assert.doesNotMatch(tip, /费用合计|融资利息/);
console.log('ok');
"""
        self.assertEqual(run_node(script), "ok")

    def test_financing_rollover_only_reloads_open_trades_without_quotes(self):
        functions = ("refreshTradeMetrics", "hasFinancing", "showTrades")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const document = {hidden:false}, canAutoRefresh = () => false;
let now = 100000, day = '2026-12-17';
Date.now = () => now;
const todayISO = () => day, listQuery = () => '?deduct_fees=1';
const batch = {id: 2, type: 'batch', status: 'open', legs: [{side: 'buy', financing_rate: 0.0699}]};
const state = {deductFees:true, tradesRequest: 4};
const calls = [];
const renderTable = () => {};
let fail = true;
const api = async path => {
  calls.push(path);
  if (fail) throw new Error('offline');
  return {trades:[{...batch, fee_breakdown: {financing_interest: 6.99}}], total:1};
};
(async () => {
  showTrades({trades:[batch], total:1});
  await refreshTradeMetrics();
  day = '2026-12-18';
  document.hidden = true;
  await refreshTradeMetrics();
  document.hidden = false;
  state.deductFees = false;
  await refreshTradeMetrics();
  state.deductFees = true;
  state.trades = [{...batch, status:'closed'}, {type:'simple', status:'open'}];
  await refreshTradeMetrics();
  assert.deepEqual(calls, []);
  state.trades = [batch];
  await refreshTradeMetrics();
  fail = false;
  await refreshTradeMetrics();
  assert.equal(calls.length, 1);
  assert.equal(state.tradesAsOf, '2026-12-17');
  now += 60000;
  await refreshTradeMetrics();
  assert.equal(state.trades[0].fee_breakdown.financing_interest, 6.99);
  assert.equal(state.tradesAsOf, day);
  now += 60000;
  await refreshTradeMetrics();
  assert.deepEqual(calls, ['/api/trades?deduct_fees=1', '/api/trades?deduct_fees=1']);
  console.log('ok');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        self.assertEqual(run_node(script), "ok")

    def test_batch_side_change_clears_only_old_side_presets(self):
        functions = ("escHtml", "reasonOptions", "setLegSide", "legSummaryHtml", "legRowHtml", "renderLegs",
                     "financingOption", "pctToInput")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const state = {reasons: {entry: ['一买', '其他'], exit: ['二卖', '其他']}};
const list = {};
const document = {getElementById: () => list};
const todayISO = () => '2026-12-08';
function updateLegsSummary() {}
function refreshChandelierPreview() {}
function updateBatchReviewButton() {}
for (const [from, to, reason, expected] of [
  ['buy', 'sell', '一买', ''],
  ['sell', 'buy', ' 二卖 ', ''],
  ['buy', 'sell', '其他', '其他'],
  ['sell', 'buy', '自定义说明', '自定义说明'],
  ['buy', 'buy', '一买', '一买'],
  ['buy', 'sell', '', ''],
]) {
  const financing = from === 'buy' ? 0.0699 : null;
  state.legs = [{side: from, reason, note: '备注', financing_rate: financing}];
  setLegSide(0, to);
  assert.deepEqual(state.legs[0], {side: to, reason: expected, note: '备注',
    financing_rate: to === 'sell' ? null : financing});
  assert.equal(list.innerHTML.includes('data-leg-field="financing_rate"'), to === 'buy');
  assert.ok(list.innerHTML.includes('data-leg-field="reason" value="' + expected + '"'));
  const preset = to === 'buy' ? '一买' : '二卖';
  const opposite = to === 'buy' ? '二卖' : '一买';
  assert.ok(list.innerHTML.includes('<option>' + preset + '</option>'));
  assert.ok(!list.innerHTML.includes('<option>' + opposite + '</option>'));
}
console.log('ok');
"""
        self.assertEqual(run_node(script), "ok")

    def test_late_reasons_fill_existing_batch_pickers(self):
        functions = ("escHtml", "reasonOptions", "selectSavedReason", "loadReasons", "legSummaryHtml", "legRowHtml",
                     "financingOption")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const state = {reasons: {entry: [], exit: []}, legs: []};
const todayISO = () => '2026-12-08';
const fields = {'t-entry-reason': {}, 't-exit-reason': {}};
const pickers = [];
const document = {
  getElementById: id => fields[id],
  querySelectorAll: () => pickers,
};
let respond;
const api = () => new Promise(resolve => { respond = resolve; });
(async () => {
  const loading = loadReasons();
  state.legs = [{side: 'sell', reason: '减仓'}, {side: 'buy', reason: '首仓'}];
  for (const [idx, leg] of state.legs.entries()) {
    const html = legRowHtml(leg, idx);
    const key = html.match(/data-reasons="(entry|exit)"/)[1];
    pickers.push({dataset: {reasons: key}});
  }
  respond({entry: ['一买'], exit: ['一卖']});
  await loading;
  assert.equal(pickers[0].innerHTML, '<option value="">选预设</option><option>一卖</option>');
  assert.equal(pickers[1].innerHTML, '<option value="">选预设</option><option>一买</option>');
  assert.deepEqual(state.legs.map(leg => leg.reason), ['减仓', '首仓']);
  console.log('ok');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        self.assertEqual(run_node(script), "ok")

    def test_replace_first_batch_leg_reason_with_another_preset(self):
        functions = ("escHtml", "reasonOptions", "legSummaryHtml", "legRowHtml", "setLegField",
                     "selectLegReason", "collectLegs", "financingOption")
        script = "\n".join(_extract_fn(self.trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const second = {side: 'buy', price: 11, quantity: 100, date: '2026-12-03', reason: '加仓'};
const first = {side: 'buy', price: 10, quantity: 100, date: '2026-12-02', reason: '一买'};
const state = {reasons: {entry: ['一买', '二买', '三买'], exit: ['一卖']}, legs: [second, first]};
const todayISO = () => '2026-12-08';
function updateLegsSummary() {}

const firstHtml = legRowHtml(first, 1);
assert.ok(firstHtml.includes('data-leg-field="reason" value="一买"'));
assert.ok(firstHtml.includes('<option>二买</option>'));
assert.ok(firstHtml.includes('onchange="selectLegReason(1,this)"'));
const inputs = state.legs.map(leg => Object.fromEntries(
  ['price', 'quantity', 'date', 'time', 'reason', 'note'].map(field => [field, {value: leg[field] ?? ''}])
));
const rows = inputs.map((fields, idx) => ({
  getAttribute: () => String(idx),
  querySelector: selector => fields[selector.split('"')[1]],
}));
const document = {querySelectorAll: () => rows};
const picker = {value: '', parentElement: rows[1]};
const options = ['', ...state.reasons.entry];
for (const expected of state.reasons.entry) {
  picker.value = options[options.indexOf(picker.value) + 1];
  selectLegReason(1, picker);
  assert.equal(first.reason, expected);
  assert.equal(picker.value, expected);
  assert.deepEqual(collectLegs().map(leg => leg.reason), ['加仓', expected]);
}
assert.ok(firstHtml.includes('onblur="this.selectedIndex = 0"'));

inputs[1].reason.value = '自定义理由';
setLegField(1, 'reason', inputs[1].reason.value);
assert.deepEqual(collectLegs().map(leg => leg.reason), ['加仓', '自定义理由']);
inputs[1].reason.value = '';
setLegField(1, 'reason', '');
assert.deepEqual(collectLegs().map(leg => leg.reason), ['加仓', null]);
console.log('ok');
"""
        self.assertEqual(run_node(script), "ok")

    def test_update_waits_for_both_trade_responses_and_retries_reads(self):
        refresh = _extract_fn(self.trades, "refreshTradePage")
        script = refresh + """
const assert = require('node:assert/strict');
const state = {}, pending = [], rendered = [];
const banner = { hidden: true, firstChild: { textContent: '' } };
const document = { getElementById: () => banner };
const api = path => new Promise((resolve, reject) => pending.push({path, resolve, reject}));
const statQuery = () => '?range=1m', listQuery = () => '?offset=0';
const showStats = data => rendered.push(['stats', data]);
const showTrades = data => rendered.push(['list', data]);
const refreshQuotes = () => rendered.push(['quotes']);
(async () => {
  const obsolete = refreshTradePage(true), current = refreshTradePage(true);
  pending[2].resolve(20);
  await Promise.resolve();
  assert.deepEqual(rendered, []);
  pending[3].resolve(21);
  await current;
  pending[0].resolve(10); pending[1].resolve(11);
  await obsolete;
  assert.deepEqual(rendered, [['stats', 20], ['list', 21], ['quotes']]);
  const failed = refreshTradePage(true);
  pending[4].reject(new Error('network'));
  await failed;
  assert.equal(banner.hidden, false);
  const retry = refreshTradePage();
  pending[6].resolve(30); pending[7].resolve(31);
  await retry;
  assert.equal(banner.hidden, true);
  assert.equal(pending.filter(x => x.path.startsWith('/api/trades')).length, 8);
  console.log('ok');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        self.assertEqual(run_node(script), "ok")

    def test_hold_chart_after_first_trade_and_return_to_empty(self):
        echarts = _VISUAL_DIR / "static" / "vendor" / "echarts-5.5.0.min.js"
        functions = (
            "refreshTradePage", "showStats", "chartTheme", "neutralColor", "textColor",
            "upColor", "downColor", "fmtAmount", "escHtml", "pieColors",
            "modelColors", "modelColorIndex", "modelColor", "uniqueModelIds",
            "modelShortName", "modelTagsForIds", "renderModelTagsHtml",
            "positionCost", "buildOpenPositionRows", "buildOpenHoldRows", "holdEmptyChart",
            "holdPieSectorLabel", "holdPieSectorLabelLine", "holdPieDataItem",
            "renderHoldLegend", "holdCenterGraphic", "renderHoldChart",
        )
        script = "\n".join([
            "const echarts = require(process.argv[1]); {",
            *(_extract_fn(self.trades, name) for name in functions),
            r"""
const assert = require('node:assert/strict');
const chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width: 500, height: 400 });
const state = { holdChart: chart, quotes: {}, models: [] };
const legend = { style: {}, innerHTML: '', querySelectorAll: () => [] };
const banner = { hidden: true, firstChild: { textContent: '' } };
const nodes = { 'hold-pie-legend': legend, 'trade-refresh-error': banner };
const document = { getElementById: id => nodes[id] };
const getComputedStyle = () => ({ getPropertyValue: () => '' });
const renderStatCards = () => {}, renderPnlChart = () => {};
const renderSymbolChart = () => {}, renderModelChart = () => {}, renderHoldModelTable = () => {};
const showTrades = () => {}, refreshQuotes = () => {};
const statQuery = () => '', listQuery = () => '';
const symbol = '600000.SH';
let positions = [];
const api = async path => path === '/api/trades/stats' ? { open_positions: positions } : { trades: [] };

function assertEmpty() {
  assert.match(chart.renderToSVGString(), /暂无持仓/);
  assert.equal(chart.getOption().series.length, 0);
  assert.equal(legend.innerHTML, '');
  assert.equal(legend.style.display, 'none');
}

function assertPosition(value) {
  assert.equal(state.holdChart, chart);
  const svg = chart.renderToSVGString();
  assert.doesNotMatch(svg, /暂无持仓/);
  const [pie] = chart.getOption().series;
  assert.equal(pie.type, 'pie');
  assert.deepEqual(pie.data.map(row => [row.symbol, row.value]), [[symbol, value]]);
  assert.equal(legend.style.display, '');
  assert.match(legend.innerHTML, /浦发银行/);
  return svg;
}

(async () => {
  await refreshTradePage();
  assertEmpty();

  positions = [{ symbol, name: '浦发银行', entry_price: 10, quantity: 10 }];
  await refreshTradePage(true);
  assert.match(assertPosition(100), /现价未取到/);
  assert.equal(banner.hidden, true);

  state.quotes[symbol] = { last_price: 13 };
  renderHoldChart();
  const quoted = assertPosition(130);
  assert.match(quoted, /1 笔/);
  assert.match(quoted, /\+30\.00%/);
  assert.doesNotMatch(quoted, /现价未取到/);

  delete state.quotes[symbol];
  renderHoldChart();
  const unquoted = assertPosition(100);
  assert.match(unquoted, /现价未取到/);
  assert.doesNotMatch(unquoted, /1 笔/);

  positions = [];
  await refreshTradePage(true);
  assertEmpty();
})().then(() => console.log('ok'))
  .catch(error => { console.error(error); process.exitCode = 1; })
  .finally(() => chart.dispose());
}
""",
        ])
        self.assertEqual(run_node(script, str(echarts)), "ok")

    def test_snapshot_fallback_behavior(self):
        script = """
const results = {};
(async () => {
  // ── trades.html refreshQuotes: 持仓 + 当前页平仓, 快照灌入 accept ──
  {
    const rec = { apiPaths: [], accepts: [], setSymbols: [], refresh: 0 };
    const state = {
      stats: { open_positions: [{ symbol: '600000.SH' }, { symbol: '600000.SH' }] },
      trades: [{ symbol: '000001.SZ', status: 'closed' }, { symbol: '000002.SZ', status: 'open' }],
    };
    const liveQuotes = {
      setSymbols: s => rec.setSymbols.push(s),
      refresh: () => rec.refresh++,
      accept: (kind, s, q, src) => rec.accepts.push([s, src]),
    };
    const api = async path => {
      rec.apiPaths.push(path);
      return { '600000.SH': { last_price: 10.5 }, '000001.SZ': { last_price: 12 } };
    };
    %(trades_refresh)s
    %(trades_snapshot)s
    await refreshQuotes(false);
    await refreshQuotes(true);
    results.trades = rec;
  }
  // ── trades.html: 无标的时直连请求不应发生 ──
  {
    const rec = { apiPaths: [], accepts: [] };
    const state = { stats: { open_positions: [] }, trades: [] };
    const liveQuotes = {
      setSymbols: () => {}, refresh: () => {},
      accept: (kind, s, q, src) => rec.accepts.push([s, src]),
    };
    const api = async path => { rec.apiPaths.push(path); return {}; };
    %(trades_refresh)s
    %(trades_snapshot)s
    await refreshQuotes(true);
    results.tradesEmpty = rec;
  }
  // ── trades.html: 快照请求失败不外抛, 不灌入 ──
  {
    const rec = { apiPaths: [], accepts: [], threw: false };
    const state = { stats: { open_positions: [{ symbol: '600000.SH' }] }, trades: [] };
    const liveQuotes = {
      setSymbols: () => {}, refresh: () => {},
      accept: (kind, s, q, src) => rec.accepts.push([s, src]),
    };
    const api = async path => { rec.apiPaths.push(path); throw new Error('boom'); };
    %(trades_refresh)s
    %(trades_snapshot)s
    try { await refreshQuotes(false); } catch (e) { rec.threw = true; }
    results.tradesFail = rec;
  }
  // ── monitor.html loadQuotes: 持仓快照兜底 ──
  {
    const marketClock = {live: () => false};
    const rec = { apiPaths: [], accepts: [], setSymbols: [] };
    const liveQuotes = {
      setSymbols: s => rec.setSymbols.push(s), refresh: () => {},
      accept: (kind, s, q, src) => rec.accepts.push([s, src]),
    };
    const api = async path => {
      rec.apiPaths.push(path);
      return { '600519.SH': { last_price: 1700 } };
    };
    %(monitor_load)s
    await loadQuotes([{ symbol: '600519.SH' }]);
    await loadQuotes([]);
    results.monitor = rec;
  }
})().then(() => console.log(JSON.stringify(results)))
    .catch(e => { console.error(e && e.stack || e); process.exit(1); });
""" % {
            "trades_refresh": _extract_fn(self.trades, "refreshQuotes"),
            "trades_snapshot": _extract_fn(self.trades, "fetchQuoteSnapshot"),
            "monitor_load": _extract_fn(self.monitor, "loadQuotes"),
        }
        data = json.loads(run_node(script))

        t = data["trades"]
        self.assertEqual(len(t["apiPaths"]), 2)
        for path in t["apiPaths"]:
            self.assertTrue(path.startswith("/api/quotes?symbols="), path)
            self.assertIn("600000.SH", path)
            self.assertIn("000001.SZ", path)
        self.assertEqual(t["setSymbols"], [
            ["600000.SH", "600000.SH", "000001.SZ"],
            ["600000.SH", "600000.SH", "000001.SZ"],
        ], "订阅列表 = 持仓 + 当前页平仓 (open 标的不入)")
        self.assertEqual(t["refresh"], 1, "仅 fresh=true 时触发 liveQuotes.refresh")
        self.assertEqual(t["accepts"], [
            ["600000.SH", "embedded"], ["000001.SZ", "embedded"],
            ["600000.SH", "embedded"], ["000001.SZ", "embedded"],
        ])

        te = data["tradesEmpty"]
        self.assertEqual(te["apiPaths"], [], "空订阅不发请求")
        self.assertEqual(te["accepts"], [])

        tf = data["tradesFail"]
        self.assertFalse(tf["threw"], "快照失败不能外抛中断 refreshQuotes")
        self.assertEqual(tf["accepts"], [])

        m = data["monitor"]
        self.assertEqual(len(m["apiPaths"]), 1, "空持仓不发请求")
        self.assertTrue(m["apiPaths"][0].startswith("/api/quotes?symbols="))
        self.assertEqual(m["setSymbols"], [["600519.SH"], []])
        self.assertEqual(m["accepts"], [["600519.SH", "embedded"]])

    def test_monitor_live_overview_only_updates_subscription(self):
        """盘中重复刷新、增减持仓只更新订阅，盘外重试跨开盘时停止。"""
        script = _extract_fn(self.monitor, "loadQuotes") + """
const assert = require('node:assert/strict');
let live = true, requests = 0;
const marketClock = {live: () => live};
const subscriptions = [];
const liveQuotes = {setSymbols: symbols => subscriptions.push(symbols)};
const api = async () => { requests++; return {}; };
global.setTimeout = fn => { live = true; fn(); };
(async () => {
  const positions = [{symbol: '600519.SH'}];
  await loadQuotes(positions);
  await loadQuotes(positions);
  await loadQuotes([...positions, {symbol: '510300.SH'}]);
  await loadQuotes([]);
  assert.deepEqual(subscriptions, [['600519.SH'], ['600519.SH'], ['600519.SH','510300.SH'], []]);
  assert.equal(requests, 0);
  live = false;
  await loadQuotes(positions);
  assert.equal(requests, 1);
  console.log('ok');
})().catch(error => { console.error(error); process.exit(1); });
"""
        self.assertEqual(run_node(script), "ok")

    def test_monitor_load_quotes_retries_when_empty(self):
        """盘后首帧为空 (预算/锁抖动) 时短重试, 有数据即返回; 全空最多 3 次。"""
        script = """
const results = {};
const marketClock = {live: () => false};
global.setTimeout = (fn) => { fn(); return 0; };
(async () => {
  {
    const rec = { apiPaths: [], accepts: [] };
    let calls = 0;
    const liveQuotes = { setSymbols: () => {}, accept: (k, s, q, src) => rec.accepts.push([s, src]) };
    const api = async path => { rec.apiPaths.push(path); calls += 1;
      return calls === 1 ? {} : { '600519.SH': { last_price: 1700 } }; };
    %(monitor_load)s
    await loadQuotes([{ symbol: '600519.SH' }]);
    results.retry = rec;
  }
  {
    const rec = { apiPaths: [], accepts: [] };
    const liveQuotes = { setSymbols: () => {}, accept: (k, s, q, src) => rec.accepts.push([s, src]) };
    const api = async path => { rec.apiPaths.push(path); return {}; };
    %(monitor_load)s
    await loadQuotes([{ symbol: '600519.SH' }]);
    results.empty = rec;
  }
  {
    const rec = { apiPaths: [], setSymbols: [] };
    const liveQuotes = { setSymbols: s => rec.setSymbols.push(s), accept: () => {} };
    const api = async path => { rec.apiPaths.push(path); return {}; };
    %(monitor_load)s
    await loadQuotes([]);
    results.emptyList = rec;
  }
})().then(() => console.log(JSON.stringify(results)))
  .catch(e => { console.error(e && e.stack || e); process.exit(1); });
""" % {"monitor_load": _extract_fn(self.monitor, "loadQuotes")}
        data = json.loads(run_node(script))

        r = data["retry"]
        self.assertEqual(len(r["apiPaths"]), 2, "首帧空 → 重试一次后拿到数据")
        self.assertEqual(r["accepts"], [["600519.SH", "embedded"]])

        e = data["empty"]
        self.assertEqual(len(e["apiPaths"]), 3, "持续为空最多重试 3 次")
        self.assertEqual(e["accepts"], [])

        el = data["emptyList"]
        self.assertEqual(el["apiPaths"], [], "空持仓不发请求")
        self.assertEqual(el["setSymbols"], [[]])


class RiskCellJsTest(unittest.TestCase):
    """交易列表「止盈/保本/止损」列: 持仓中且三者全空要显示「未设风控」(不能只显示 —)。"""

    @classmethod
    def setUpClass(cls):
        cls.trades = _TRADES_HTML.read_text(encoding="utf-8")

    def test_risk_cell_states(self):
        script = """
const results = {};
const VisualLive = { price: v => (v == null ? '—' : String(v)) };
%(fmt_price)s
%(risk_set_status)s
%(fmt_gap)s
%(format_risk)s
results.openEmpty = formatRiskPrices({ status: 'open' }, 10.0);
results.closedEmpty = formatRiskPrices({ status: 'closed' }, null);
results.ok = formatRiskPrices(
  { status: 'open', take_profit: 12.0, breakeven: 10.5, stop_loss: 9.5 }, 10.2);
results.warn = formatRiskPrices(
  { status: 'open', take_profit: 12.0, breakeven: 13.0, stop_loss: 9.5 }, 10.2);
console.log(JSON.stringify(results));
""" % {
            "risk_set_status": _extract_fn(self.trades, "riskSetStatus"),
            "fmt_price": _extract_fn(self.trades, "fmtPrice"),
            "fmt_gap": _extract_fn(self.trades, "fmtGapPct"),
            "format_risk": _extract_fn(self.trades, "formatRiskPrices"),
        }
        data = json.loads(run_node(script))

        self.assertEqual(data["openEmpty"]["html"], "未设风控")
        self.assertTrue(data["openEmpty"]["warn"])
        self.assertEqual(data["closedEmpty"]["html"], "—")
        self.assertFalse(data["closedEmpty"]["warn"])
        self.assertIn("止盈", data["ok"]["html"])
        self.assertFalse(data["ok"]["warn"])
        self.assertTrue(data["warn"]["warn"], "止盈/保本顺序不合法仍要高亮")

    def test_chandelier_risk_cell(self):
        d = "2026-11-18"
        script = """
const results = {};
const VisualMarketClock = { shanghaiDay: () => '2026-11-18' };
%(today_iso)s
const VisualLive = { price: v => (v == null ? '—' : String(v)) };
function escHtml(s) { return String(s || ''); }
%(fmt_price)s
%(risk_set_status)s
%(fmt_gap)s
%(format_risk)s
results.today = formatRiskPrices({
  status: 'open', exit_mode: 'chandelier', atr_n: 0.5,
  stop_loss: 9.25, breakeven: 10.1,
  ch_asof: '%(today)s', ch_close: 10.6, ch_reason: '吊灯回撤'
}, 10.8);
results.closed = formatRiskPrices({
  status: 'closed', exit_mode: 'chandelier', atr_n: 0.5,
  stop_loss: 9.25, breakeven: 10.1,
  ch_asof: '%(today)s', ch_close: 10.6, ch_reason: '吊灯回撤'
}, 10.8);
const batch = {type: 'batch', status: 'open', exit_mode: 'chandelier', atr_n: 0.5,
  stop_loss: 9.25, breakeven: 10.1, ch_asof: '2026-11-17', ch_close: 9.25,
  ch_reason: '仍是止损', ch_armed: 0};
results.legacy = formatRiskPrices(batch, 10.8);
const unverified = {...batch, ch_asof: '%(today)s', ch_entry_date:'2026-11-16',
  ch_stop: 9.25, ch_basis_entry: 10, ch_basis_verified: 0};
results.pending = [0, false, null].map(v => formatRiskPrices({...unverified, ch_basis_verified:v}, 5.30));
results.opening = formatRiskPrices({...unverified, ch_entry_date:'%(today)s'}, 5.30);
results.adjusted = formatRiskPrices({...unverified, ch_basis_verified:1, ch_stop:4.625,
  ch_close:4.625, ch_initial_stop:4.625, ch_breakeven:5.15, ch_basis_entry:5, ch_entry_scale:.5}, 5.30);
results.waiting = formatRiskPrices({...batch, ch_entry_date: '2026-11-16', entry_price: 11}, 9);
results.active = formatRiskPrices({...batch, ch_asof: '%(today)s', entry_price: 11,
  ch_basis_entry: 10, ch_initial_stop: 9.25, ch_breakeven: 10.30,
  stop_loss: 10.25, breakeven: 11.3, ch_stop: 9.25}, 10.8);
results.armed = formatRiskPrices({...batch, ch_armed: 1, ch_reason: '保本', ch_close: 10.1}, 10.8);
results.closedBatch = formatRiskPrices({...batch, status: 'closed'}, 10.8);
console.log(JSON.stringify(results));
""" % {
            "today": d,
            "today_iso": _extract_fn(self.trades, "todayISO"),
            "risk_set_status": _extract_fn(self.trades, "riskSetStatus"),
            "fmt_price": _extract_fn(self.trades, "fmtPrice"),
            "fmt_gap": _extract_fn(self.trades, "fmtGapPct"),
            "format_risk": _extract_fn(self.trades, "formatRiskPrices"),
        }
        data = json.loads(run_node(script))
        self.assertFalse(data["today"]["warn"])
        self.assertIn("初始止损", data["today"]["html"])
        self.assertIn("收盘线", data["today"]["html"])
        self.assertNotIn("止盈", data["today"]["html"])
        self.assertNotIn("收盘线", data["closed"]["html"])
        self.assertNotIn("仍是止损", data["legacy"]["html"])
        self.assertIn("与止损线相同", data["legacy"]["html"])
        self.assertIn("保本未启用", data["legacy"]["html"])
        self.assertIn("沿用 2026-11-17", data["legacy"]["html"])
        for price in data["pending"]:
            self.assertEqual(price, {"html": "价格口径待核验", "warn": False})
        self.assertIn("试算价", data["opening"]["html"])
        self.assertNotIn("收盘线", data["opening"]["html"])
        self.assertIn("4.625", data["adjusted"]["html"])
        self.assertNotIn("9.25", data["adjusted"]["html"])
        self.assertIn("吊灯价位待更新", data["waiting"]["html"])
        self.assertNotIn("初始止损", data["waiting"]["html"])
        self.assertIn("监控基准", data["active"]["html"])
        self.assertIn("9.25", data["active"]["html"])
        self.assertNotIn("10.25", data["active"]["html"])
        self.assertNotIn("11.3", data["active"]["html"])
        self.assertIn("保本已启用", data["armed"]["html"])
        self.assertFalse(data["closedBatch"]["warn"])
        self.assertIn("已平仓", data["closedBatch"]["html"])
        self.assertIn("初始止损", data["closedBatch"]["html"])
        self.assertNotIn("收盘线", data["closedBatch"]["html"])

    def test_pending_chandelier_refresh_uses_local_trades_and_respects_page_changes(self):
        script = _extract_fn(self.trades, "refreshTradeMetrics") + """
const assert = require('node:assert/strict');
const document = {hidden:false}, todayISO = () => '2026-11-18', canAutoRefresh = () => true;
let now=100000, query='?offset=0';
Date.now = () => now;
const listQuery = () => query, calls=[], applied=[];
const state = {tradesRequest:4, trades:[{id:1, status:'open', entry_date:'2026-11-16',
  exit_mode:'chandelier', atr_n:.5, ch_asof:todayISO(), ch_basis_verified:0}]};
const verified = {...state.trades[0], ch_basis_verified:1, ch_stop:4.625};
const api = async path => { calls.push(path); return {trades:[verified]}; };
function showTrades(data) { state.trades=data.trades; applied.push(data); }
(async () => {
  const stale = refreshTradeMetrics();
  query='?offset=20';
  await stale;
  assert.equal(applied.length, 0);
  await refreshTradeMetrics();
  assert.equal(calls.length, 1);
  now+=60000;
  await refreshTradeMetrics();
  assert.equal(state.trades[0].ch_stop, 4.625);
  now+=60000;
  await refreshTradeMetrics();
  assert.deepEqual(calls, ['/api/trades?offset=0','/api/trades?offset=20']);
  assert.equal(applied.length, 1);
  console.log('ok');
})().catch(e => {console.error(e); process.exitCode=1;});
"""
        self.assertEqual(run_node(script).strip(), "ok")


class RepoDaysJsTest(unittest.TestCase):
    def test_switching_trade_type_fills_repo_days_and_preserves_explicit_values(self):
        trades = _TRADES_HTML.read_text(encoding="utf-8")
        functions = ("openModal", "onTypeChange", "editingSavedBatch", "isFinishedTrade", "setTradeViewMode", "financingOption",
                     "onRepoTermsChange", "onRepoDaysInput")
        script = "\n".join(_extract_fn(trades, name) for name in functions) + """
const assert = require('node:assert/strict');
const state = { trades: [
  { id: 1, type: 'simple' },
  { id: 2, type: 'batch', legs: [] },
  { id: 3, type: 'reverse_repo', symbol: '204001.SH', entry_date: '2026-12-03', repo_days: 5 },
  { id: 4, type: 'reverse_repo', symbol: '204001.SH', entry_date: '2026-12-03', tenor: 1 },
] };
const fields = new Map();
function field(id) {
  if (!fields.has(id)) fields.set(id, {
    value: '', style: {}, focus() {}, classList: { add() {}, remove() {}, toggle() {} },
  });
  return fields.get(id);
}
const code = field('t-repo-code');
code.options = [{ value: '204001.SH', dataset: { days: '1' } }];
Object.defineProperty(code, 'selectedIndex', { get: () => code.value ? 0 : -1 });
const date = field('t-repo-date');
const days = field('t-repo-days');
const type = { value: 'simple' };
const document = {
  getElementById: field,
  querySelector(selector) {
    if (selector.endsWith(':checked')) return type;
    if (selector === '.autocomplete') return field(selector);
    return { set checked(value) { if (value) type.value = selector.match(/value="([^"]+)"/)[1]; } };
  },
};
const noop = () => {};
const tradeTimePicker = { reset() {} };
const selectSavedReason = noop;
const setTradeDateMaxs = noop, renderModelSelect = noop, refreshChandelierPreview = noop;
const onStatusChange = noop, seedLegsFromSimple = noop, renderLegs = noop;
const batchReviewSnapshot = noop, updateBatchReviewButton = noop;
const VisualDialog = { open: noop, close: noop }, hideSymbolDropdown = noop, repoPreview = noop;
const todayISO = () => '2026-12-04';

for (const id of [1, 2]) {
  openModal(id);
  type.value = 'reverse_repo';
  onTypeChange();
  code.value = '204001.SH';
  onRepoTermsChange();
  assert.equal(days.value, 1);
  date.value = '2026-12-03';
  onRepoTermsChange();
  assert.equal(days.value, 3);
  days.value = '4';
  onRepoDaysInput(days.value);
  date.value = '2026-12-02';
  onRepoTermsChange();
  assert.equal(days.value, '4');
}

openModal(3);
assert.equal(days.value, 5);
date.value = '2026-12-02';
onRepoTermsChange();
assert.equal(days.value, 5);

openModal(4);
assert.equal(days.value, 1);
console.log('ok');
"""
        self.assertEqual(run_node(script), "ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)
