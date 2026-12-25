"""主页 K 线重绘时的指标参考线、补页视窗与周期复位。"""

import json
import sys
import unittest
from pathlib import Path

VISUAL = Path(__file__).resolve().parents[1]
INDICATORS = "const ChartIndicators = require(" + json.dumps(str(VISUAL / "static/js/chart-indicators.js")) + ");\n"
sys.path.insert(0, str(VISUAL / "test"))
from js_test_util import run_node  # noqa: E402
from test_draw_repaint_js import _extract_fn  # noqa: E402


# 真实 loadOlderKlines → renderFetchedKline → updateChart → ECharts 5.5。
# 屏蔽与平移无关的侧栏、标签及网络请求，分页游标仍由主页生成。
PROBE = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = process.argv[1];
const realEcharts = require(path.join(root, 'vendor', 'echarts-5.5.0.min.js'));
globalThis.ChartIndicators = require(path.join(root, 'js', 'chart-indicators.js'));
globalThis.BarReadouts = require(path.join(root, 'js', 'bar-readouts.js'));
const Drawings = require(path.join(root, 'js', 'drawings.js'));
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
for (const name of [
  'loadOlderKlines', 'unpackChartRows', 'renderFetchedKline', 'klineRenderKey', 'sameKlineBars',
  'readOlderKlinePage', 'prependOlderKlinePage', 'rebuildHistoryIndicators',
  'historyRequest', 'historyViewIsCurrent', 'syncHistoryLoading', 'cancelHistoryLoading',
  'runHistoryTask', 'commitOlderHistory', 'rebaseDrawingDraft',
  'toggleFullKlineHistory', 'historyPageWithQuotaRetry',
  'chartWindowKey', 'klineZoomWindow', 'segmentZoomWindow', 'finishKlineUpdateAnimations', 'hideTooltipBeforeRebuild', 'updateChart',
  'applyFutureSlots', 'buildFutureZoneMarkArea', 'mergeFutureZone', 'buildKlineSignalMarks',
  'buildOhlcPoint', 'isHaltBar', 'haltCandleStyle', 'buildVolPoint', 'calcGridLayout', 'fmtVolume', 'barTooltip', 'placeBarTooltip',
  'renderIntraday', 'intradaySessionSlots', 'intradayPad', 'intradayBarAtOrBefore', 'intradayBarAt', 'intradayAvgLabel',
  'chartQuoteDay', 'syncIntradayPrevClose',
  'requestBarPatchDraw', 'patchLastBarOnChart', 'patchIndicatorLastPoints', 'buildMacdHistPoint',
  'initChart', 'chartModel', 'switchPeriod', 'resetKlineZoom', 'klineDataZoomOptions', 'scheduleChartZoomSync',
  'canLoadSegmentAfter', 'drawCtx', 'drawSupported', 'drawMapper', 'priceYMapper',
]) {
  const source = html.match(new RegExp('^(?:async )?function ' + name + '\\([\\s\\S]*?^}', 'm'));
  if (!source) throw new Error('Missing homepage function ' + name);
  vm.runInThisContext(source[0]);
}
const noop = () => {};
const overlay = {hidden: true, firstElementChild: {}}, fullButton = {};
Object.assign(globalThis, {
  STATE: {}, window: { Drawings, addEventListener: noop }, Drawings,
  document: { createElement: () => null, getElementById: id => id === 'chart-history-loading' ? overlay
    : id === 'btn-full-history' ? fullButton : ({ checked: id === 'chk-volume' }) },
  C: () => ({ up: '#f00', down: '#090', halt: '#888' }), panelGridLeft: () => 60, panelGridRight: () => 20,
  sidePanelOn: () => false, INTRADAY_EMPTY_CANDLE: '-', marketStore: { quotes: {} },
  effectiveMaBoll: () => ({ ma: [] }), maLineColors: () => [],
  isChipPeriod: () => false, drawNeedsFuture: () => STATE.draw.autoLines,
  isPhoneUi: () => false, mainRowOffsets: () => ({ title: 0 }), MAIN_TITLE_FONT: '',
  applySidePanels: noop, chipBandFor: noop, fmtPrice3: noop, buildTradeMarkers: noop, TradeBars: {group: () => new Map()},
  buildGapMarkArea: noop, buildKlineMarkLines: noop, drawPanLocked: noop,
  layoutPriceTagSlots: noop,
  markFirstChart: noop, cacheGridRects: noop, refreshPriceTagLayout: noop,
  spanPx: noop, chartTitleText: noop, loadDrawings: noop, redrawDrawings: noop, fetchPremium: noop,
  refreshZhongshuTooltip: noop, clearZhongshuTooltip: noop,
  initDrawEvents: noop, bindChartWheelPan: noop, requestAnimationFrame: setImmediate,
});
const nextFrame = () => new Promise(resolve => setImmediate(resolve));
const ANNUAL_MA_NAME = 'MA250';
let onKeyDown;
document.addEventListener = (type, listener) => { if (type === 'keydown') onKeyDown = listener; };
vm.runInThisContext(html.match(/^  const PERIOD_KEYS = [\s\S]*?^  \}\);/m)[0]);
const ALL_PERIODS = Object.values(PERIOD_KEYS);

function viewport() {
  const model = STATE.chart.getModel();
  const axis = model.getComponent('xAxis', 0).axis;
  const dates = axis.scale.getOrdinalMeta().categories;
  const [left, right] = axis.scale.getExtent();
  const bars = model.getSeriesByIndex(0).getData();
  return {
    first: dates[left], last: dates[Math.min(right, dates.length - 1)],
    future: Math.max(0, right - dates.length + 1),
    slots: right - left + 1, candles: bars.count(), width: bars.getLayout('candleWidth'),
  };
}

function dragSlider(chart, heightFraction, destination, resize = false) {
  const zr = chart.getZr();
  zr.storage.getDisplayList(true);
  const zoom = chart.getModel().getComponent('dataZoom', 1);
  const view = chart.getViewOfComponentModel(zoom);
  const { filler, handles } = view._displayables;
  const element = resize ? handles[0] : filler;
  const box = element.getBoundingRect();
  const [x, y] = element.transformCoordToGlobal(box.x + box.width / 2, box.y + box.height * heightFraction);
  const selected = filler.shape;
  const dx = destination === 'left' ? -selected.x - 2
    : destination === 'right' ? view._size[0] - selected.x - selected.width + 2 : destination;
  // 通过 ZRender 实际命中测试，选区背景、移动区和端点均由生产配置决定。
  for (const [type, pointerX] of [['mousedown', x], ['mousemove', x + dx / 2], ['mousemove', x + dx], ['mouseup', x + dx]]) {
    zr.handler.dispatch(type, { zrX: pointerX, zrY: y, which: 1, preventDefault() {}, stopPropagation() {} });
  }
}

function dragChart(chart, slider) {
  if (slider) return dragSlider(chart, 0.5, -40);
  const event = { which: 1, preventDefault() {}, stopPropagation() {} };
  const mouse = (type, x) => chart.getZr().trigger(type, { offsetX: x, offsetY: 200, event });
  mouse('mousedown', 150);
  mouse('mousemove', 180);
  mouse('mousemove', 190);
  mouse('mouseup', 190);
}

async function probe(period, position, panels = []) {
  globalThis.getIndicatorPanels = () => panels;
  const chart = realEcharts.init(null, null, { renderer: 'svg', ssr: true, width: 1100, height: 600 });
  try {
    const minutes = period.endsWith('m');
    const minuteOverview = position === 'resetMinuteOverview';
    const step = minutes ? parseInt(period, 10) * 60000 : (period === '1w' ? 7 : 1) * 86400000;
    const date = i => new Date(period === '1M' ? Date.UTC(1940, i, 1)
      : Date.UTC(2000, 0, 1) + i * step).toISOString().slice(0, minutes ? 16 : 10);
    const all = Array.from({ length: minuteOverview ? 1500 : 900 }, (_, i) => ({
      date: date(i),
      open: 10, close: 11, low: 9, high: 12, volume: 80,
    }));
    const symbol = '300413.SZ', meta = { adjust: 'forward' };
    const initialCount = position === 'resetNearLeft' ? 245 : 300;
    const data = { symbol, period, meta, klines: all.slice(-initialCount), request_count: 900, has_more: true };
    const historyModes = [];
    if (minuteOverview) Object.assign(data, { minute_history: true, history_cursor: true, history_remote: true,
      request_count: 1200, minute_recent_start: all[300].date });
    Object.assign(STATE, { chart, symbol, period, adjust: 'forward', klineData: data,
      draw: { autoLines: ['future', 'resetFuture', 'liveAppendFuture'].includes(position) }, _periodSwitching: true, _initResized: true,
      _drawnKlineWindow: null, _klineZoomRevision: 0 });
    let deliver, requests = 0;
    globalThis.fetch = async url => {
      requests++;
      const q = new URL(url, 'http://localhost').searchParams;
      const end = all.findIndex(bar => bar.date === q.get('before'));
      const mode = q.get('history');
      historyModes.push(mode);
      const page = all.slice(Math.max(mode === 'local' && minuteOverview ? 300 : 0, end - Number(q.get('limit'))), end);
      const fields = Object.keys(page[0]);
      await new Promise(resolve => { deliver = resolve; });
      return { ok: true, json: async () => ({ symbol, period, meta, fields,
        has_more: end > page.length, rows: page.map(b => fields.map(f => b[f])),
        ...(minuteOverview ? { anchor_time:all[end].date, anchor_close:all[end].close,
          history_remote: true, history_extended: true } : {}) }) };
    };
    if (position === 'latePrevClose') {
      const day = '2026-12-18';
      // 固定窗口缺少 09:30，首根实际成交落在 09:31。
      const bars = [{ time: '09:31', open: 10, close: 10, high: 10, low: 10, volume: 100 }];
      STATE.intradayData = { symbol, date: day, timestamp_phase: 'end_with_auction', bars };
      let notify;
      Object.assign(globalThis, {
        VisualMarketStore: { watch: (_, fn) => { notify = fn; } },
        updateQuoteDisplay: noop, updateLiveStockInfo: noop, updateLivePriceLine: noop, patchTodayBarOhlcv: noop,
      });
      vm.runInThisContext(html.match(/^VisualMarketStore\.watch\(\(\) => marketStore\.last[\s\S]*?^\}\);/m)[0]);
      const quote = (quote_trade_date, prev_close) => {
        const value = marketStore.quotes[symbol] = { quote_trade_date, prev_close };
        notify({ kind: 'quote', symbol, value });
      };
      const series = () => chart.getModel().getSeriesByName('成交量')[0];
      const color = () => series().option.data[1].itemStyle.color;
      const zoom = () => chart.getModel().getComponent('dataZoom', 0).option.end;
      renderIntraday(STATE.intradayData);
      chart.dispatchAction({ type: 'dataZoom', start: 0, end: 40 });
      const before = zoom(), initial = color();
      quote('2026-12-17', 10.5);
      const stale = color();
      quote(day, 10.5);
      const updated = color(), current = series();
      quote(day, 10.5);
      const stable = current === series();
      // 同日缓存缺昨收，快照已先到，后续可能只有空增量。
      STATE.intradayData = { ...STATE.intradayData, prev_close: undefined };
      renderIntraday(STATE.intradayData, true);
      return { initial, stale, updated, stable, cached: color(), before, after: zoom() };
    }
    if (position === 'openingVolume') {
      const day = '2026-12-18';
      const flat = (time, price) => ({ time, open: price, close: price, low: price, high: price, volume: 100 });
      const bars = [flat('09:30', 10), flat('09:31', 10.1)];
      const colors = () => chart.getModel().getSeriesByName('成交量')[0].option.data.map(p => p?.itemStyle.color);
      const result = [];
      for (const prev_close of [10.5, 9.5, 10]) {
        if (period === 'intraday') {
          STATE.intradayData = { symbol, date: day, timestamp_phase: 'end_with_auction', prev_close, bars };
          renderIntraday(STATE.intradayData);
          result.push(colors().slice(0, 2));
        } else {
          data.klines = [
            { ...flat('15:00', prev_close), date: '2026-12-17 15:00' },
            ...bars.map(b => ({ ...b, date: day + ' ' + b.time })),
          ];
          renderFetchedKline(data);
          result.push(colors().slice(1));
        }
      }
      return result;
    }
    if (position === 'volumeColors') {
      // 普通涨跌按开收判断，开收相等才看前收。末三根取比亚迪 2026-12-18 的实际价量。
      const bar = (time, open, close, volume = 100) => ({
        time, open, close, volume, low: Math.min(open, close), high: Math.max(open, close),
      });
      const bars = [
        bar('14:53', 74.50, 74.50), bar('14:54', 74.55, 74.55),
        bar('14:55', 74.51, 74.53), bar('14:56', 74.60, 74.56),
        bar('14:57', 74.51, 74.52), bar('14:58', 74.52, 74.52, 35),
        bar('14:59', 74.52, 74.52, 0), bar('15:00', 74.45, 74.45, 10935),
      ];
      const colors = () => chart.getModel().getSeriesByName('成交量')[0].option.data
        .slice(-bars.length).map(p => p?.itemStyle.color);
      if (period === 'intraday') {
        STATE.intradayData = { symbol, bars };
        renderIntraday(STATE.intradayData);
        const full = colors();
        STATE.intradayData.bars = bars.filter(b => b.time !== '14:59');
        renderIntraday(STATE.intradayData);
        return { full, gap: colors().slice(-2) };
      }
      data.klines = bars.map((b, i) => ({ ...b, date: date(i) }));
      renderFetchedKline(data);
      const full = colors();
      if (period !== '1d') return { full };
      const patched = [];
      for (const price of [74.60, 74.45]) {
        Object.assign(data.klines.at(-1), { open: price, close: price, low: price, high: price });
        if (!patchLastBarOnChart()) throw new Error('日 K 量柱未更新');
        patched.push(colors().at(-1));
      }
      return { full, patched };
    }
    if (position.startsWith('reset')) {
      // 让主页的真实 dblclick / dataZoom 监听器绑定到这个 SSR 图表。
      globalThis.echarts = { init: () => chart };
      initChart();
    }
    if (position.startsWith('liveAppend')) {
      data.klines.pop(); // 先显示昨收，再收到开盘首柱。
      renderFetchedKline(data);
      if (position === 'liveAppendHistory') chart.dispatchAction({ type: 'dataZoom', startValue: 50, endValue: 129 });
      const before = viewport();
      data.klines.push({ ...all.at(-1), macd_dif: 0.8, kdj_k: 75 });
      requestBarPatchDraw();
      await nextFrame();
      const point = name => chart.getModel().getSeriesByName(name)[0].option.data.at(-1);
      return {before, after: viewport(), today: all.at(-1).date, dif: point('DIF'), k: point('K')};
    }
    if (position === 'indicatorRefresh') {
      // Node 默认跳过动画，打开浏览器动画路径以便观察 ZRender 的实际线段。
      realEcharts.env.node = false;
      STATE._periodSwitching = false;
      data.klines.forEach((bar, i) => {
        const v = i % 2 ? 90 : 10;
        Object.assign(bar, { kdj_k: v, rsi6: v, wr14: v, cci14: (v - 50) * 3,
          macd_dif: v - 50, obv: v - 50, bias6: v - 50, premium: v - 50 });
      });
      const snapshot = () => {
        const lines = chart.getZr().storage.getDisplayList(true).filter(el => el.type === 'ec-line');
        const k = chart.getModel().getSeriesByName('K')[0];
        return { count: lines.length, complete: lines.every(el => el.shape.percent === 1 && !el.animators.length),
          curveAnimation: k.isAnimationEnabled(), lastK: k.option.data.at(-1) };
      };
      renderFetchedKline(data);
      const first = snapshot();
      data.klines.at(-1).kdj_k = 75;
      if (!patchLastBarOnChart()) throw new Error('日 K 更新没有走末根补丁');
      const tick = snapshot();
      updateChart(false); // 同一窗口异步补齐筹码或交易记录。
      const refresh = snapshot();
      requestBarPatchDraw();
      STATE.symbol = '000001.SZ'; // 待执行的补丁遇到换股，画布上仍保留旧图。
      STATE.klineData = { ...data, symbol: STATE.symbol, klines: [...data.klines.slice(0, -1),
        { ...data.klines.at(-1), kdj_k: 99 }] };
      await nextFrame();
      return { first, tick, refresh, switching: snapshot() };
    }
    if (position === 'indicatorCorrection') {
      data.klines.at(-1).kdj_k = 65;
      renderFetchedKline(data);
      STATE.hoveredGrid = 2; // 成交量下的 KDJ 面板
      globalThis.escHtml = String;
      globalThis.haltLabel = () => '';
      const receive = k => {
        const klines = data.klines.map(bar => Object.fromEntries(Object.entries(bar).reverse()));
        klines.at(-1).kdj_k = k;
        STATE.klineData = { ...data, klines };
        return renderFetchedKline(STATE.klineData);
      };
      const readings = () => {
        const opt = chart.getOption();
        const tooltip = opt.tooltip[0].formatter([{ dataIndex: data.klines.length - 1 }]);
        const k = opt.series.find(s => s.name === 'K').data.at(-1);
        return { k, tooltipMatches: tooltip.replace(/<[^>]+>/g, '').includes('K ' + k.toFixed(2)) };
      };
      const duplicate = receive(65);
      STATE.klineData.klines.at(-1).kdj_k = 79;
      requestBarPatchDraw();
      await nextFrame();
      const patched = readings();
      const corrected = receive(65); // 与上次完整响应相同，与刚画出的末根不同。
      const restored = readings();
      return { duplicate, patched, corrected, restored, repeated: receive(65) };
    }
    renderFetchedKline(data);
    if (position === 'full') {
      const initial = viewport();
      const pending = toggleFullKlineHistory();
      const visible = !overlay.hidden && fullButton.textContent === '取消加载';
      deliver();
      await nextFrame();
      const during = viewport();
      deliver();
      await pending;
      const full = viewport();
      await toggleFullKlineHistory();
      return { initial, visible, during, full, requests, hidden: overlay.hidden,
        button: fullButton.textContent, first: all[0].date, last: all.at(-1).date };
    }
    if (position === 'polyHistory') {
      // 首屏为 600..899。第 1 页还取不到第 250 根上的起点，第 2 页才取到。
      const points = [[250, 9.5], [850, 11.5], [870, 10.5]].map(([i, p]) => ({t: date(i), p}));
      const drawing = Drawings.createDrawing('poly', points);
      const snapshot = () => {
        const P = drawMapper(), ctx = drawCtx();
        const segments = Drawings.geom(drawing, P, ctx).segments;
        const hit = Drawings.hitTest(drawing, P, ctx, P.x(ctx.dateMap.map[date(850)]), P.y(11.5));
        return {segments, handle: hit?.part};
      };
      const frames = [snapshot()];
      for (let page = 0; page < 2; page++) {
        const pending = loadOlderKlines();
        deliver();
        await pending;
        frames.push(snapshot());
      }
      return frames;
    }
    if (position.startsWith('reset')) {
      const initial = viewport();
      const clickHandler = html.match(new RegExp('<button id="btn-' + period + '"[^>]*?onclick="([^"]+)"'))[1];
      const clickPeriod = () => vm.runInThisContext(clickHandler);
      const key = Object.keys(PERIOD_KEYS).find(key => PERIOD_KEYS[key] === period);
      const pressKey = tagName => onKeyDown({ key, target: { tagName }, preventDefault: noop });
      const zoomTo = (left, right) => chart.dispatchAction({ type: 'dataZoom', startValue: left, endValue: right });
      const overview = () => chart.getZr().trigger('dblclick', { offsetX: 200, offsetY: 150 });
      if (minuteOverview) {
        zoomTo(0, 39);
        await nextFrame();
        const page = STATE._historyPending.done;
        deliver();
        await page;
        const partial = data.klines.length;
        overview();
        const local = STATE._historyPending?.done;
        if (local) deliver();
        await local;
        await nextFrame();
        overview();
        await nextFrame();
        return { partial, covered: viewport(), historyModes, firstRecent: all[300].date };
      }
      if (position === 'resetGesture') {
        const gestures = [];
        const settle = () => new Promise(resolve => setTimeout(resolve, 180));
        for (const slider of [false, true]) {
          zoomTo(80, 145);
          dragChart(chart, slider);  // 第二次 mousemove 可能还在 ECharts 节流队列里。
          pressKey('BODY');         // 松手后立即按快捷键，旧动作不能把已恢复的图拖回去。
          const immediate = viewport();
          await settle();
          const settled = viewport();
          dragChart(chart, slider);
          await settle();
          gestures.push({ immediate, settled, nextDrag: viewport() });
        }
        return { initial, gestures, requests };
      }
      if (position === 'resetNearLeft') {
        // 上一次缩放已排入 rAF，旧拖动还有延迟事件。复位后仍在左侧 8% 的分页阈值内。
        zoomTo(25, 65);
        dragChart(chart, false);
        clickPeriod();
        await new Promise(resolve => setTimeout(resolve, 180));
        return { initial, restored: viewport(), requests };
      }
      zoomTo(0, 39);
      await nextFrame();  // 左缘平移触发普通补页，返回前即点当前周期。
      const firstPage = STATE._historyPending.done;
      overview();         // 全景请求排队等普通页，复位后也不能再启动第二个请求。
      clickPeriod();
      const duringPage = viewport();
      deliver();
      await firstPage;
      await nextFrame();
      const afterPage = viewport();
      if (requests !== 1) throw new Error('恢复首屏后仍发起了排队的全景补页请求');
      zoomTo(120, 170);
      overview();
      const panoramaPage = STATE._historyPending.done;
      pressKey('BODY');
      deliver();
      await panoramaPage;
      await nextFrame();
      const afterPendingOverview = viewport();
      overview();         // 此时 900 根已全部加载，双击应正常展开全景。
      await nextFrame();
      const panorama = viewport();
      pressKey('INPUT');  // 输入框中的数字保留给输入。
      const afterInput = viewport();
      clickPeriod();
      await nextFrame();
      return { initial, duringPage, afterPage, afterPendingOverview, panorama, afterInput,
        restored: viewport(), loaded: data.klines.length, requests };
    }
    if (position === 'roundTrip') {
      const settle = () => new Promise(resolve => setTimeout(resolve,
        chart.getModel().getComponent('dataZoom', 1).get('throttle') + 30));
      const initial = viewport();
      dragSlider(chart, 0.5, 50, true);
      await settle();
      const resized = viewport(), trips = [];
      for (const fraction of [0.2, 0.8]) {
        dragSlider(chart, fraction, 'left');
        await settle();
        const atLeft = viewport();
        const pending = loadOlderKlines();
        deliver();
        await pending;
        const afterPage = viewport();
        dragSlider(chart, fraction, 'right');
        await settle();
        trips.push({ atLeft, afterPage, atRight: viewport() });
      }
      return { initial, resized, trips };
    }
    const pages = [];
    for (const pageSize of [300, 600]) {
      // 在左缘请求历史，响应在途时继续平移。两页分别使用主图和滑块。
      const span = period === '1m' ? 159 : 49;
      const pan = right => chart.dispatchAction({ type: 'dataZoom', dataZoomIndex: pages.length,
        startValue: right - span, endValue: right });
      pan(span + 15);
      const pending = loadOlderKlines();
      const right = { left: span + 5, nearTail: pageSize - 2, tail: pageSize - 1,
        future: pageSize + 2 }[position];
      const start = viewport();
      if (position === 'drag') dragChart(chart, pages.length > 0);
      else pan(right);
      const before = viewport();
      deliver();
      await pending;
      const after = viewport();
      // ECharts 的 inside dataZoom 会延迟派发最后一次 mousemove。
      // 等超过默认 100ms 节流时间，补页后的图也必须保持同样柱宽。
      if (position === 'drag') await new Promise(resolve => setTimeout(resolve, 180));
      pages.push({ loaded: chart.getModel().getComponent('xAxis').axis.scale.getOrdinalMeta().categories.length,
        animation: chart.getModel().get('animation'), start, before, after, settled: viewport() });
    }
    return pages;
  } finally {
    realEcharts.env.node = true;
    chart.dispose();
  }
}
(async () => {
  const results = {};
  for (const p of ['1d', '1w', '1M', '1m', '5m', '15m', '30m', '60m']) results[p] = await probe(p, 'left');
  for (const pos of ['nearTail', 'tail', 'future', 'drag']) results[pos] = await probe('1d', pos);
  const roundTrips = {};
  for (const period of ['1d', '1w', '1M', '5m']) roundTrips[period] = await probe(period, 'roundTrip');
  const resets = {};
  for (const period of ALL_PERIODS.filter(p => p !== 'intraday')) resets[period] = await probe(period, 'reset');
  resets.future = await probe('1d', 'resetFuture');
  const nearLeft = await probe('1m', 'resetNearLeft');
  const gestureReset = await probe('1d', 'resetGesture');
  const indicators = await probe('1d', 'indicatorRefresh', ['kdj', 'rsi', 'wr', 'cci', 'macd', 'obv', 'bias', 'premium']);
  const correction = await probe('1d', 'indicatorCorrection', ['kdj']);
  const polyHistory = await probe('30m', 'polyHistory');
  const liveAppend = {};
  for (const pos of ['liveAppend', 'liveAppendFuture', 'liveAppendHistory']) {
    liveAppend[pos] = await probe('1d', pos, ['macd', 'kdj']);
  }
  const full = await probe('1d', 'full');
  const minuteOverview = await probe('1m', 'resetMinuteOverview');
  const volume = {};
  for (const period of ['intraday', '1m', '1d']) volume[period] = await probe(period, 'volumeColors');
  volume.opening = await probe('intraday', 'openingVolume');
  volume.overnight = await probe('1m', 'openingVolume');
  volume.late = await probe('intraday', 'latePrevClose');
  console.log(JSON.stringify({ pages: results, roundTrips, resets, nearLeft, gestureReset, indicators, correction, polyHistory, liveAppend, full, minuteOverview, volume }));
})().catch(error => { console.error(error.stack); process.exit(1); });
"""


class KlineHistoryZoomTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = json.loads(run_node(PROBE, str(VISUAL / "static")))

    def test_volume_colors_match_across_intraday_klines_and_live_patch(self):
        red, green, gray = "#f00", "#090", "#888"
        volume = self.results["volume"]
        for period in ("intraday", "1m", "1d"):
            with self.subTest(period=period):
                self.assertEqual(volume[period]["full"], [red, red, red, green, red, red, gray, green])
        self.assertEqual(volume["intraday"]["gap"], [None, green])
        self.assertEqual(volume["1d"]["patched"], [red, green])

    def test_intraday_opening_volume_matches_overnight_minute_chart(self):
        volume = self.results["volume"]
        red, green = "#f00", "#090"
        # 低开、高开、平开。第二根始终比当日首根高，不能继续用昨收。
        self.assertEqual(volume["overnight"], [[green, red], [red, red], [red, red]])
        self.assertEqual(volume["opening"], volume["overnight"])

    def test_intraday_opening_volume_uses_only_matching_quote_and_keeps_zoom(self):
        late = self.results["volume"]["late"]
        self.assertEqual([late["initial"], late["stale"], late["updated"], late["cached"]],
                         ["#f00", "#f00", "#090", "#090"])
        self.assertTrue(late["stable"], "相同昨收的后续快照不应重建分时图")
        self.assertEqual(late["before"], late["after"])

    def test_full_refresh_shows_reference_lines_without_animation(self):
        frames = self.results["indicators"]
        for step, frame in frames.items():
            with self.subTest(step=step):
                self.assertEqual(frame["count"], 13)  # KDJ/WR/CCI 各两条，RSI 三条，其余各一条零轴
                self.assertTrue(frame["complete"])
                self.assertEqual(frame["curveAnimation"], step == "first")
                self.assertEqual(frame["lastK"], 90 if step == "first" else 75)

    def test_full_history_only_expands_after_the_last_page(self):
        result = self.results["full"]
        self.assertTrue(result["visible"])
        self.assertTrue(result["hidden"])
        self.assertEqual(result["button"], "全历史")
        self.assertEqual(result["requests"], 2)
        self.assertEqual(result["during"], result["initial"])
        self.assertEqual(result["full"]["first"], result["first"])
        self.assertEqual(result["full"]["last"], result["last"])

    def test_double_click_minute_overview_fills_recent_window_after_remote_page(self):
        result = self.results["minuteOverview"]
        self.assertEqual(result["partial"], 600)
        self.assertEqual(result["covered"]["candles"], 1200)
        self.assertEqual(result["covered"]["first"], result["firstRecent"])
        self.assertEqual(result["historyModes"], ["remote", "local"])

    def test_history_timeout_rate_limit_cancel_and_late_response(self):
        html = (VISUAL / "static" / "index.html").read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(html, name) for name in (
            "historyRequest", "historyViewIsCurrent", "syncHistoryLoading", "cancelHistoryLoading",
            "runHistoryTask", "loadOlderKlines", "commitOlderHistory", "toggleFullKlineHistory",
            "historyPageWithQuotaRetry", "readOlderKlinePage", "prependOlderKlinePage",
            "rebuildHistoryIndicators", "mergeKlineWindows", "chartWindowKey", "unpackChartRows",
            "shiftSegmentObv", "updateHistoryObv",
        ))
        run_node(INDICATORS + script + r"""
const assert = require('node:assert/strict');
const schedule = setTimeout;
const delays = [];
globalThis.setTimeout = (callback, ms) => { delays.push(ms); return schedule(callback, ms >= 30000 ? 5 : ms); };
const overlay = {hidden: true, firstElementChild: {}}, button = {};
const document = {getElementById: id => id === 'chart-history-loading' ? overlay : button};
const fields = ['date', 'open', 'close', 'high', 'low', 'volume', 'obv'];
const dates = ['09:31', '09:32', '09:33', '09:34'].map(time => '2026-11-25 ' + time);
const row = i => [dates[i], i + 1, i + 1, i + 1, i + 1, 100, i * 100];
const view = symbol => ({symbol, period: '1m', meta: {adjust: 'forward'}, minute_history: true,
  history_cursor: true, history_remote: true, has_more: true, klines: unpackChartRows({fields, rows: [row(3)]})});
let zooms = 0, notices = [], renders = 0;
const STATE = {symbol: '600001.SH', period: '1m', adjust: 'forward', chart: {dispatchAction() { zooms++; }}};
STATE.klineData = view(STATE.symbol);
const showToast = (message, options) => notices.push({message, options});
const renderFetchedKline = () => { renders++; };
const fetchPremium = () => {}, rebaseDrawingDraft = () => {}, scheduleChartZoomSync = () => {};
const ok = json => ({ok: true, json: async () => json});
const page = (start, end, more) => ok({symbol: STATE.symbol, period: STATE.period, meta: {adjust: STATE.adjust},
  anchor_time: dates[end], anchor_close: end + 1,
  fields, rows: dates.slice(start, end).map((_, i) => row(start + i)), history_extended: true,
  has_more: more, history_remote: true, history_warmup: [], history_end: more ? undefined : dates[0]});
const stall = signal => new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
let fetch = (_, {signal}) => stall(signal);
(async () => {
  const timed = loadOlderKlines();
  assert.equal(overlay.hidden, false);
  await timed;
  assert.equal(overlay.hidden, true);
  assert.match(notices.at(-1).message, /超时/);
  assert.equal(STATE.klineData.klines.length, 1);
  fetch = async () => ok({...await page(2, 3, true).json(), anchor_close: 999});
  notices.at(-1).options.onAction();
  await STATE._historyPending.done;
  assert.equal(overlay.hidden, true);
  assert.equal(STATE.klineData.klines.length, 1);
  assert.match(notices.at(-1).message, /无法对齐/);

  let counts = 0, blocked;
  const cursors = [];
  fetch = async (url, opts) => {
    assert.notEqual(opts.method, 'POST');
    const params = new URL(url, 'http://localhost').searchParams;
    cursors.push(params.get('before'));
    assert.equal(params.get('history'), 'full');
    if (++counts <= 2) return {ok: false, status: 429, json: async () => ({})};
    if (counts === 3) return page(2, 3, true);
    blocked();
    return stall(opts.signal);
  };
  const waiting = new Promise(resolve => { blocked = resolve; });
  const full = toggleFullKlineHistory();
  await waiting;
  assert.equal(button.textContent, '取消加载');
  await toggleFullKlineHistory();
  await full;
  assert.deepEqual(delays.filter(ms => ms === 60000), [60000, 60000]);
  assert.deepEqual(cursors, [dates[3], dates[3], dates[3], dates[2]]);
  assert.deepEqual(STATE.klineData.klines.map(b => b.date), dates.slice(2));
  assert.equal(zooms, 0);
  assert.equal(overlay.hidden, true);

  fetch = async (url, opts) => {
    assert.notEqual(opts.method,'POST');
    assert.equal(new URL(url, 'http://localhost').searchParams.get('before'), dates[2]);
    return page(0, 2, false);
  };
  await toggleFullKlineHistory();
  assert.equal(zooms, 1);
  assert.deepEqual(STATE.klineData.klines.map(b => b.date), dates);
  const recent = view(STATE.symbol);
  mergeKlineWindows(STATE.klineData, recent, 1200);
  assert.deepEqual(recent.klines.map(b => b.date), dates);
  assert.equal(recent.has_more, false);

  const previous = STATE.klineData = view(STATE.symbol);
  let oldResponse;
  fetch = () => new Promise(resolve => { oldResponse = resolve; });
  const old = loadOlderKlines();
  cancelHistoryLoading();
  STATE.symbol = '600002.SH';
  const next = STATE.klineData = view(STATE.symbol);
  fetch = (_, {signal}) => stall(signal);
  const pending = loadOlderKlines();
  oldResponse(page(2, 3, true));
  await old;
  assert.equal(overlay.hidden, false);
  await pending;
  assert.equal(overlay.hidden, true);
  assert.equal(previous.klines.length, 1);
  assert.equal(next.klines.length, 1);
  assert.equal(renders, 2);
})().catch(error => { console.error(error); process.exit(1); });
""")

    def test_large_minute_indicator_history_local_only_with_continuous_obv(self):
        html = (VISUAL / "static" / "index.html").read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(html, name) for name in (
            "rebuildHistoryIndicators", "unpackChartRows", "shiftSegmentObv",
        ))
        run_node(INDICATORS + script + r"""
const assert = require('node:assert/strict');
const count = 80500;
const klines = Array.from({length: count}, (_, i) => ({open: i, high: i, low: i, close: i, volume: 10}));
const data = {period: '1m', klines, history_warmup: []};
let requests = 0;
const historyRequest = async () => { requests++; assert.fail('unexpected upload'); };
(async () => {
  await rebuildHistoryIndicators(data, new AbortController().signal);
  assert.equal(requests, 0);
  for (const [i, bar] of data.klines.entries()) {
    assert.equal(bar.obv, i * 10);
    assert.equal(bar.maobv, i >= 29 ? (i - 14.5) * 10 : null);
    assert.equal(bar.ma5, i >= 4 ? i - 2 : null);
  }
})().catch(error => { console.error(error); process.exit(1); });
""")

    def test_minute_refresh_recovers_rolled_history_and_preserves_overlap_indicators(self):
        html = (VISUAL / "static" / "index.html").read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(html, name) for name in (
            "fetchData", "chartWarmup", "mergeKlineWindows", "restoreHistoryWindow", "chartWindowKey",
            "readOlderKlinePage", "prependOlderKlinePage", "rebuildHistoryIndicators", "historyRequest",
            "unpackChartRows", "shiftSegmentObv",
        ))
        run_node(INDICATORS + script + r"""
const assert = require('node:assert/strict');
const MINUTE_PERIODS = ['1m', '15m'], MINUTE_COUNTS = {'1m': 1200, '15m': 320};
const document = {getElementById: () => ({})}, localStorage = {setItem() {}};
const marketClock = {state: {phase: 'trading'}}, liveQuotes = {get: () => null};
const noop = () => {}, cancelPremium = noop, gapsEnabledForPeriod = noop, beginMinuteViewRequest = noop,
  finishMinuteViewRequest = noop, markClosedDailyBar = noop, syncAdjustMeta = noop, ensureQuoteStream = noop,
  adoptKlineQuoteStamp = noop, applyPremiumToKlines = noop, reconcileLiveBars = noop, _cleanLocalStorage = noop,
  updateInfo = noop, fetchPremium = noop, renderFetchedKline = noop;
const STATE = {symbol: 'AAPL', period: '1m', adjust: 'forward', _requestSeq: 0};
const notices = [], showToast = message => notices.push(message);
const bar = (date, close, volume = 100) => ({date, open: close, high: close, low: close, close, volume});
const view = (klines, options) => ({symbol: STATE.symbol, period: STATE.period, meta: {adjust: STATE.adjust},
  minute_history: true, history_cursor: true, history_remote: true, has_more: true, klines, ...options});
const old = bar('2025-12-01 09:31', 1), lastBeforeSleep = bar('2026-11-30 16:00', 5);
const firstAvailable = bar('2025-12-03 09:31', 2), newest = bar('2026-12-03 16:00', 9);
STATE.klineData = view([old, lastBeforeSleep], {history_end: old.date, has_more: false, history_warmup: []});
let recent = [bar('2026-12-03 15:59', 8), newest];
const fetchKlineWithRetry = async () => view(recent.map(row => ({...row})));
const posts = [], gets = [];
const ok = json => ({ok: true, json: async () => json});
async function fetch(url, options) {
  if (options.method === 'POST') posts.push(options);
  const params = new URL(url, 'http://localhost').searchParams;
  gets.push(params.get('before'));
  assert.equal(params.get('history'), 'full');
  const fields = Object.keys(firstAvailable);
  return ok({...view([]), fields, anchor_time:recent[0].date, anchor_close:8, rows: [Object.values(firstAvailable)],
    has_more: false, history_end: firstAvailable.date, history_warmup: [], history_extended: true});
}
(async () => {
  await fetchData({silent: true});
  assert.deepEqual(gets, [recent[0].date]);
  assert.equal(STATE.klineData.klines[0].date, firstAvailable.date);
  assert.equal(STATE.klineData.klines.at(-1).date, newest.date);
  assert.equal(STATE.klineData.history_end, firstAvailable.date);
  assert.equal(STATE.klineData.has_more, false);
  assert.deepEqual(STATE.klineData.klines.map(bar=>bar.close), [2,8,9]);
  assert.equal(posts.length,0);

  STATE.period = '15m';
  const series = Array.from({length: 501}, (_, i) => ({
    ...bar(new Date(Date.UTC(2026, 10, 25, 9, 30 + 15 * i)).toISOString().slice(0, 16).replace('T', ' '), i + 1),
    obv: i * 100, rsi24: 100, maobv: (i - 14.5) * 100,
  }));
  const established = series.slice(0, 500);
  STATE.klineData = view(established, {history_extended: true, history_warmup: []});
  recent = series.slice(201).map(row => ({...row, rsi24: null, maobv: null, obv: 0}));
  recent[498 - 201].volume = 180;
  await fetchData({silent: true});
  const loaded = STATE.klineData.klines;
  assert.equal(loaded[201], established[201]);
  assert.equal(loaded[201].rsi24, 100);
  assert.equal(loaded[201].maobv, 18650);
  assert.equal(loaded[498].volume, 180);
  assert.equal(loaded[498].obv, 49880);
  assert.equal(loaded[500].obv, 50080);
  assert.equal(loaded[500].maobv, 48558);
  assert.equal(posts.length,0);
  await fetchData({silent: true});
  assert.equal(posts.length, 0);
  assert.deepEqual(notices, []);
})().catch(error => { console.error(error); process.exit(1); });
""")

    def test_full_segment_history_probes_expired_right_edge(self):
        html = (VISUAL / "static" / "index.html").read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(html, name) for name in (
            "toggleFullKlineHistory", "canLoadSegmentAfter", "nextSegmentAfterCheck", "extendSegmentHistory",
            "runHistoryTask", "syncHistoryLoading", "historyViewIsCurrent", "historyPageWithQuotaRetry",
            "historyRequest", "chartWindowKey", "unpackChartRows", "shiftSegmentObv",
        ))
        run_node(INDICATORS + script + r"""
const assert = require('node:assert/strict');
const MINUTE_PERIODS = ['5m'];
const document = {getElementById: () => null};
const scheduleChartZoomSync = () => {}, renderFetchedKline = () => {}, fetchPremium = () => {};
const showToast = message => { throw new Error(message); };
let now = 900001, zooms = 0;
Date.now = () => now;
const dates = ['09:30', '09:35', '09:40'].map(time => '2026-12-03 ' + time);
const identity = {symbol: 'AAPL', period: '5m', meta: {adjust: 'forward'}};
const data = {...identity, klines: [{date: dates[0], close: 10}],
  segment_more: {before: false, after: false}, segment_window: {first: dates[0], last: dates[0]},
  _segmentAfterCheckAt: now - 1};
const STATE = {...identity, adjust: 'forward', klineData: data, chart: {dispatchAction() { zooms++; }}};
const cursors = [];
const fetch = async url => {
  const params = new URL(url, 'http://localhost').searchParams;
  assert.equal(params.get('history'), 'full');
  assert.equal(params.has('segment_before'), false);
  cursors.push(params.get('segment_after'));
  const next = dates[cursors.length];
  return {ok: true, json: async () => ({...identity, fields: ['date', 'close'],
    anchor_time:cursors.at(-1), anchor_close:10, rows: next ? [[next, 10]] : [], has_more: cursors.length === 1})};
};
(async () => {
  await toggleFullKlineHistory();
  assert.deepEqual(cursors, dates.slice(0, 2));
  assert.deepEqual(data.klines.map(row => row.date), dates);
  assert.equal(data.segment_more.after, false);
  assert.equal(zooms, 1);
  await toggleFullKlineHistory();
  assert.equal(cursors.length, 2);
  now = data._segmentAfterCheckAt;
  await toggleFullKlineHistory();
  assert.deepEqual(cursors, dates);
  assert.equal(zooms, 3);
})().catch(error => { console.error(error); process.exit(1); });
""")

    def test_segment_partial_tail_corrected_only_by_verified_right_page(self):
        html = (VISUAL / "static" / "index.html").read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(html, name) for name in (
            "extendSegmentHistory", "chartWindowKey", "nextSegmentAfterCheck", "unpackChartRows", "shiftSegmentObv",
        ))
        run_node(INDICATORS + script + r"""
const assert = require('node:assert/strict');
const MINUTE_PERIODS = ['30m'];
const prior='2026-03-09 09:30', tail='2026-03-09 10:00', next='2026-03-09 10:30';
const identity={symbol:'600000.SH',period:'30m',meta:{adjust:'forward'}};
const data={...identity,klines:[{date:prior,close:5},{date:tail,close:2}],
  tail_incomplete:true, segment_more:{before:true,after:true}, segment_window:{first:prior,last:tail}};
const page={...identity,fields:['date','close'],has_more:false,rows:[],timestamp_phase:'start',
  previous_time:prior,previous_close:5,anchor_time:tail,anchor_close:3,
  meta:{adjust:'forward',bars_asof:'2026-03-09 10:30:00'}};
let response;
const historyRequest=async url=>{
  const params=new URL(url,'http://localhost').searchParams;
  assert.equal(params.has('review_incomplete'),params.has('segment_after') && data.tail_incomplete);
  return response;
};
const load=(payload,side='after')=>{
  response={...page,...payload};
  return extendSegmentHistory(data,side,{},()=>true);
};
(async()=>{
  // 空页及向左补页都不能把当前末柱转实心。
  assert.equal(await load({}),0);
  assert.equal(data.tail_incomplete,true);
  assert.equal(await load({anchor_time:prior,anchor_close:5,rows:[['2026-03-06 14:30',3]]},'before'),1);
  assert.equal(data.tail_incomplete,true);
  assert.equal(data.meta.bars_asof,undefined);
  await assert.rejects(load({anchor_row:[tail,3],previous_close:99}),/无法对齐/);
  assert.equal(data.klines.at(-1).close,2);
  await load({anchor_row:[tail,3]});
  assert.equal(data.klines.length,3);
  assert.equal(data.klines.at(-1).close,3);
  assert.equal(data.klines.at(-1).timestamp_phase,'start');
  assert.equal(data.meta.bars_asof,page.meta.bars_asof);
  assert.equal(data.tail_incomplete,false);
  await assert.rejects(load({anchor_row:[tail,9]}),/无法对齐/);
  await load({rows:[[next,4]],tail_incomplete:true});
  assert.equal(data.tail_incomplete,true);
  await load({previous_time:tail,previous_close:3,anchor_row:[next,5],rows:[['2026-03-09 11:00',7]],
    meta:{adjust:'forward',bars_asof:'2026-03-09 11:30:00'}});
  assert.equal(data.tail_incomplete,false);
  assert.equal(data.klines.length,5);
  assert.deepEqual(data.klines.slice(-2).map(b=>b.close),[5,7]);
})().catch(error=>{console.error(error);process.exit(1);});
""")

    def test_segment_reset_excludes_prediction_slots_from_padding(self):
        html = (VISUAL / "static" / "index.html").read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(html, name) for name in ("resetKlineZoom", "segmentZoomWindow"))
        out = run_node(script + r"""
const dates = Array.from({ length: 14 }, (_, bar) => 'bar-' + bar);
const getCategories = () => dates.concat(Array(8).fill(''));
const chartModel = () => ({
  getComponent: type => type === 'xAxis' ? { getCategories } : { option: {} },
});
const chartWindowKey = () => 'drilled';
const klineDataZoomOptions = (_, axis, start, end) => [start, end];
const scheduleChartZoomSync = () => {};
const STATE = {
  symbol: '600001.SH', period: '1d',
  klineData: { symbol: '600001.SH', period: '1d', segment_window: { first: dates[4], last: dates[13] } },
  _drawnKlineWindow: { key: 'drilled', dates, futureBars: 8 },
  chart: { setOption: option => console.log(JSON.stringify(option.dataZoom)) },
};
resetKlineZoom();
""")
        self.assertEqual(json.loads(out), [4, 13])

    def test_indicator_correction_after_live_patch_updates_curve_and_tooltip(self):
        self.assertEqual(self.results["correction"], {
            "duplicate": False, "patched": {"k": 79, "tooltipMatches": True},
            "corrected": True, "restored": {"k": 65, "tooltipMatches": True}, "repeated": False,
        })

    def test_live_daily_bar_follows_right_edge_and_keeps_history_view(self):
        for case, frame in self.results["liveAppend"].items():
            with self.subTest(case=case):
                before, after = frame["before"], frame["after"]
                self.assertEqual(frame["dif"], 0.8)
                self.assertEqual(frame["k"], 75)
                if case == "liveAppendHistory":
                    self.assertEqual(after, before)
                else:
                    self.assertEqual(after["last"], frame["today"])
                    self.assertEqual(after["slots"], before["slots"])
                    self.assertEqual(after["future"], before["future"])

    def test_older_pages_preserve_window_and_candle_width(self):
        for case, pages in self.results["pages"].items():
            for count, page in zip((600, 900), pages):
                with self.subTest(case=case, total=count):
                    self.assertEqual(page["loaded"], count)
                    self.assertFalse(page["animation"], "补页重绘时不应重复播放蜡烛入场动画")
                    before, after = page["before"], page["after"]
                    self.assertEqual(before["future"], 3 if case == "future" else 0)
                    self.assertGreater(before["width"], 0)
                    self.assertEqual(after, before)
                    if case == "drag":
                        self.assertNotEqual(before["first"], page["start"]["first"])
                        self.assertEqual(page["settled"], before)

    def test_polyline_history_reveals_segment_at_real_anchor_without_moving_visible_leg(self):
        first, partial, restored = self.results["polyHistory"]
        self.assertEqual([len(frame["segments"]) for frame in (first, partial, restored)], [1, 1, 2])
        for frame in (partial, restored):
            self.assertEqual(frame["handle"], "h1")
            for before, after in zip(first["segments"][-1], frame["segments"][-1]):
                self.assertAlmostEqual(before, after, places=6)

    def test_drag_either_half_of_slider_to_history_and_back(self):
        for period, case in self.results["roundTrips"].items():
            with self.subTest(period=period):
                resized = case["resized"]
                self.assertLess(resized["slots"], case["initial"]["slots"], "拖动端点应当能主动缩放")
                self.assertGreater(resized["width"], case["initial"]["width"])
                last_left = resized["first"]
                for trip in case["trips"]:
                    left = trip["atLeft"]
                    self.assertLess(left["first"], last_left, "每次左拉都应能进入更早的历史")
                    self.assertEqual(left["slots"], resized["slots"])
                    self.assertEqual(left["width"], resized["width"])
                    self.assertEqual(trip["afterPage"], left)
                    self.assertEqual(trip["atRight"], resized)
                    last_left = left["first"]

    def test_reselect_period_restores_initial_window_without_fetching(self):
        for period, result in self.results["resets"].items():
            with self.subTest(period=period):
                initial = result["initial"]
                self.assertEqual(initial["candles"], 240 if period == "1m" else 80)
                self.assertEqual(initial["future"], 8 if period == "future" else 0)
                for checkpoint in ["duringPage", "afterPage", "afterPendingOverview", "restored"]:
                    self.assertEqual(result[checkpoint], initial, checkpoint)
                self.assertEqual(result["panorama"]["candles"], 900)
                self.assertEqual(result["afterInput"], result["panorama"])
                self.assertEqual(result["loaded"], 900)
                self.assertEqual(result["requests"], 2, "只应有普通补页和双击全景发起的两次请求")

    def test_reset_inside_left_threshold_does_not_trigger_pagination(self):
        result = self.results["nearLeft"]
        self.assertEqual(result["requests"], 0)
        self.assertEqual(result["restored"], result["initial"])

    def test_reset_supersedes_pending_drag_and_allows_next_drag(self):
        result = self.results["gestureReset"]
        initial = result["initial"]
        self.assertEqual(result["requests"], 0)
        for widget, drag in zip(("主图", "滑块"), result["gestures"]):
            with self.subTest(widget=widget):
                self.assertEqual(drag["immediate"], initial)
                self.assertEqual(drag["settled"], initial)
                self.assertLess(drag["nextDrag"]["last"], initial["last"])
                self.assertEqual(drag["nextDrag"]["width"], initial["width"])


if __name__ == "__main__":
    unittest.main()
