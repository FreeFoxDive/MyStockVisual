// Loaded only by test_chart_browser.py into the real application page.
window.addEventListener('load', async () => {
  const stage = sessionStorage.getItem('browser-stage') || 'first';
  const a = '600000.SH', b = '600001.SH';
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  function checkAccentPixels() {
    // 在 4 倍画布上分别采样原线和加宽部分，避免抗锯齿影响边界判断。
    const cv = document.createElement('canvas');
    cv.width = 440; cv.height = 80;
    const pen = cv.getContext('2d', { willReadFrequently: true });
    pen.scale(4, 4);
    const P = { x: i => 24 + 30 * i, idxAt: x => (x - 24) / 30, y: p => 20 - p };
    const bars = [{ high: 16, low: 4, open: 14, close: 13 }, { high: 16, low: 4, open: 8, close: 12 }];
    function draw(kind, start, end, offset = null, candles = [], head = 0, tail = 0) {
      pen.clearRect(0, 0, 110, 20);
      paintPolyAccent(pen, [start, 10, end, 10], kind, '#fff', 2, offset, P,
        { bars: candles, n: candles.length }, 12, head, tail);
      const pixels = pen.getImageData(0, 0, cv.width, cv.height).data;
      return (x, y = 10) => pixels[(4 * y * cv.width + 4 * x) * 4 + 3] > 0;
    }
    for (const [start, end] of [[0, 110], [110, 0]]) {
      const bare = draw('double', start, end), crossed = draw('double', start, end, null, bars);
      for (let x = 0; x < 110; x++) {
        assert(bare(x) === crossed(x), 'narrowing preserves phase through wick and body');
      }
    }
    const crossed = draw('double', 0, 110, null, bars);
    for (const x of [24, 54, 56.75]) {
      assert(crossed(x) && !crossed(x, 11), 'wick and body use only the original width');
    }
    assert(crossed(2, 11) && crossed(68, 11), 'pair widens again in empty space');
    const short = draw('double', 0, 9);
    assert(short(1) && !short(4) && short(7), 'short segment fits a pair');
    const single = draw('dif', 0, 15);
    assert(!single(1) && single(7) && !single(13), 'one centered DIF mark on short line');
    // 实体内两档都收窄到原宽。极短实线和虚线末尾的实线节仍应能凭纹长区分。
    for (const [start, end, phase] of [[54, 56.5, null], [48, 56, 4], [44, 54, 3]]) {
      const dif = draw('dif', start, end, phase, bars);
      const area = draw('area', start, end, phase, bars);
      const left = phase == null ? start : start + 10 - phase;
      const mid = (left + end) / 2;
      assert(dif(mid) && area(mid) && !dif(left) && area(left), 'DIF is shorter than area on tiny strokes');
      assert(!dif(mid, 11) && !area(mid, 11), 'tiny strokes stay narrow over candles');
      if (phase != null) assert(!dif(left - 1) && !area(left - 1), 'tiny strokes respect dash gap');
    }
    for (const kind of ['dif', 'area', 'double']) {
      const selected = draw(kind, 0, 28, 59, bars, 6, 10);
      assert(selected(12.75) && !selected(8) && !selected(17.5), 'handle insets preserve the base dash phase');
      for (const length of [9, 110]) {
        const dashed = draw(kind, 0, length, 57, bars);
        assert(dashed(4.75), 'first visible dash contains a mark');
        for (let x = 0; x < length; x++) {
          if ((x + 7) % 10 >= 6) assert(!dashed(x), 'base dash gap stays clear');
        }
      }
    }
  }
  function checkSelectedAccentPixels() {
    const bars = [3, -2, 5, -4, 1, 7, 1].map((macd_hist, i) => ({
      date: '2026-10-0' + (i + 1), open: 1, close: 1, high: 1, low: 1, macd_hist, macd_dif: i === 2 ? 0.5 : 1,
    }));
    const ctx = { bars, n: bars.length, dateMap: Drawings.buildDateIndexMap(bars) };
    const line = Drawings.createDrawing('poly', [5, 10, 7, 13].map((p, i) =>
      Drawings.pointFromIdx(2 * i, p, ctx.dateMap, ctx.n)));
    const cv = document.createElement('canvas');
    const pen = cv.getContext('2d', { willReadFrequently: true });
    for (const dpr of [1, 2, 4]) {
      cv.width = 140 * dpr; cv.height = 90 * dpr;
      pen.scale(dpr, dpr);
      // 第三段的水平、垂直跨度分别是 length 的 0.8 和 0.6 倍。
      for (const length of [19, 20, 22, 25, 27, 28, 29, 30, 31, 32, 33, 34]) {
        const P = { x: i => 12 + length * 0.4 * i, idxAt: x => (x - 12) / (0.4 * length),
          y: p => 80 - length * 0.1 * p, grid: { left: 0, right: 140, top: 0, bottom: 90 } };
        const pixels = kind => {
          bars[5].macd_hist = kind === 'area' ? -1 : 7;
          bars[6].macd_dif = kind === 'dif' ? 0.3 : 1;
          pen.clearRect(0, 0, 140, 90);
          paintDrawing(pen, line, P, ctx, true, [], [], [], [], false);
          return pen.getImageData((P.x(5) - 2) * dpr, (P.y(10) - 2) * dpr, 4 * dpr, 4 * dpr).data;
        };
        const plain = pixels('plain');
        for (const kind of ['dif', 'area']) {
          assert(pixels(kind).some((v, i) => Math.abs(v - plain[i]) > 20),
            kind + ' mark visible between selected handles at ' + length + 'px, DPR ' + dpr);
        }
      }
    }
  }
  const continuedDates = [1, 2, 3, 6, 9, 11, 13].map(day => `2026-10-${String(day).padStart(2, '0')}`);
  const pointDates = points => points.map(point => point.t).join();
  async function waitFor(condition, label) {
    for (let i = 0; i < 120; i++) {
      if (condition()) return;
      await pause(50);
    }
    throw Error('timeout: ' + label);
  }
  const annualCheck = () => document.getElementById('chk-annual-ma');
  const ma250 = () => STATE.chart.getOption().series.find(s => s.name === 'MA250');
  function legendReadouts() {
    const ctx = document.createElement('canvas').getContext('2d');
    const labels = [];
    const hoverBoxes = [];
    ctx.fillText = (text, x, y) => labels.push({
      text: text.trim(), color: ctx.fillStyle, x, y, right: x + ctx.measureText(text).width,
    });
    paintLegend(ctx, null, hoverBoxes);
    return { labels, hoverBoxes };
  }
  function annualLegend(value, color) {
    return legendReadouts().labels.some(label => label.text === `MA250 ${value}` && (!color || label.color === color));
  }
  function candleTooltip(index) {
    STATE.hoveredGrid = 0;
    const tip = document.createElement('div');
    tip.innerHTML = STATE.chart.getOption().tooltip[0].formatter([{ dataIndex: index }]);
    return tip;
  }
  function annualTooltip(index, value, color) {
    return [...candleTooltip(index).querySelectorAll('.trade-tip-field')].some(el =>
      el.textContent === `MA250 ${value}` && (!color || el.querySelector(`b[style="color:${color}"]`)));
  }
  if (window.top !== window && window.frameElement.dataset.chanStart) {
    const frame=window.frameElement;
    try {
      await waitFor(()=>STATE.draw._loadedKey==='600004.SH:1d' && !STATE._foregroundLoading && drawMapper(),
        'phone reload of the saved Chan line');
      if (!STATE.draw.enabled) toggleDrawMode();
      const status=document.getElementById('chan-state');
      await waitFor(()=>!status.hidden,'mobile Chan selector');
      status.click();
      await checkChanStart(4,2,'touch');
      frame.dataset.chanStart='moved';
    } catch (e) { frame.dataset.chanStart=String(e); }
    return;
  }
  if (window.top !== window && !window.frameElement.dataset.drill) {
    await waitFor(() => pointDates(STATE.draw.drawings[0]?.points || []) === continuedDates.join()
      && STATE.draw.polyNumbers === false,
      'reload continued drawing and segment setting');
    assert(isPhoneUi() && annualCheck().checked && ma250(), 'phone starts with its own annual MA enabled');
    assert(annualLegend('10.1') && annualTooltip(0, '10.10'), 'phone shows the seeded annual MA readouts');
    assert(window.innerWidth === 390, '390px phone, got ' + window.innerWidth);
    document.getElementById('chk-chip').checked = true;
    STATE.chips = { buckets: [{ price: 10.1, weight: 1 }] };
    for (const bar of STATE.klineData.klines) {
      Object.assign(bar, { ma5: 10.123, ma10: 10.234, ma20: 10.345, atr14: 0.382, atr20: 0.415 });
    }
    STATE._maCache = null;
    updateChart(false);
    const tip = candleTooltip(0);
    tip.style.cssText = 'position:absolute;width:160px;white-space:normal;word-break:break-word';
    document.body.append(tip);
    const fields = [...tip.querySelectorAll('.trade-tip-field')];
    assert(tip.textContent.includes('ATR14 0.382ATR20 0.415'), 'both ATR windows in the mobile tooltip');
    assert(fields.every(el => getComputedStyle(el).whiteSpace === 'nowrap'
      && el.querySelector('b') && el.offsetWidth <= tip.clientWidth), 'mobile wraps only between fields');
    const atrFields = fields.filter(el => el.textContent.startsWith('ATR'));
    assert(atrFields[0].offsetTop < atrFields[1].offsetTop, 'narrow tooltip can wrap the ATR pair');
    tip.style.width = '246px';
    const priceFields = [...tip.querySelectorAll('.bar-tip-prices .trade-tip-field')];
    const visualOrder = () => [...priceFields].sort((a, b) =>
      a.offsetTop - b.offsetTop || a.offsetLeft - b.offsetLeft).map(el => el.textContent[0]).join('');
    assert(visualOrder() === '开高收低量额', 'two-column tooltip pairs volume with amount');
    tip.style.width = '304px';
    assert(visualOrder() === '开高量收低额', 'three-column tooltip aligns quantity and turnover at the right');
    tip.remove();
    assert(STATE._chip, 'chips reduce the available legend width');
    const { labels, hoverBoxes } = legendReadouts();
    const ma5 = labels.find(label => label.text === 'MA5 10.123');
    const annual = labels.find(label => label.text === 'MA250 10.1');
    assert(ma5 && annual && annual.y > ma5.y && annual.right <= STATE._gridRects[0].right
      && annual.color === C().annualMa, 'wrapped annual MA stays visible in its own color');
    assert(hoverBoxes.some(box => box.left <= annual.x && box.right >= annual.right
      && box.top < annual.y && box.bottom >= annual.y), 'wrapped legend row has its own hit box');
    annualCheck().click();
    loadConfig();
    assert(!annualCheck().checked && !ma250(), 'phone restores its saved annual MA choice');
    annualCheck().click();
    document.documentElement.dataset.polyReloaded = 'true';
    return;
  }
  function switchChart(symbol) {
    document.querySelector('#symbol-input').value = symbol;
    document.querySelector('#btn-refresh').click();
  }
  function hasLine(id) { return STATE.draw.drawings[0]?.id === id; }

  async function checkPeriodReturnAndResize() {
    // 周线还没载入就切回相同的日线，原来的画线也要重新加载。
    switchPeriod('1w');
    switchPeriod('1d');
    await waitFor(() => hasLine('A') && !STATE._foregroundLoading, 'drawings after a rapid period round trip');
    const wrap = document.getElementById('chart-wrap'), flex = wrap.style.flex;
    const height = STATE.chart.getHeight();
    const aligned = () => {
      const grid = chartModel().getComponent('grid', 2).coordinateSystem.getRect();
      return Math.abs(STATE._gridRects[2].top - grid.y) < 1
        && Math.abs(STATE.draw._labels.find(l => l.text === 'MACD').y - grid.y - 15) < 1;
    };
    try {
      wrap.style.flex = '0 0 ' + (height - 100) + 'px';
      await waitFor(() => STATE.chart.getHeight() < height && aligned(), 'panel hit boxes and labels follow container resize');
    } finally {
      wrap.style.flex = flex;
    }
    await waitFor(() => STATE.chart.getHeight() === height && aligned(), 'restore chart height');
  }

  async function checkChipSpacing() {
    const chart = STATE.chart, chip = document.getElementById('chk-chip'), checked = chip.checked;
    const original = { klineData: STATE.klineData, chips: STATE.chips, logScale: STATE.logScale };
    const { startValue, endValue } = chartModel().getComponent('dataZoom', 0).option;
    const series = name => chartModel().getSeriesByName(name)[0];
    const labelY = name => chart.getViewOfSeriesModel(series(name))._endLabel.getComputedTransform()[5];
    const y = (price, yAxisIndex = 0) => chart.convertToPixel({ yAxisIndex }, price);
    async function check(stage) {
      // 等缩放联动和 lazyUpdate 各走一帧，再量真实柱形和标签中心。
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const bars = series('筹码').getData(), gi = STATE._chip.gi;
      const grid = chartModel().getComponent('grid', gi).coordinateSystem.getRect();
      const step = grid.height / bars.count();
      assert(bars.count() > 1 && Math.abs(y(50, gi) - y(50)) < 0.1, stage + ' aligns the two price axes');
      for (let i = 0; i < bars.count(); i++) {
        const rect = bars.getItemGraphicEl(i).shape;
        const top = grid.y + grid.height - (i + 1) * step;
        assert(rect.width > 0 && Math.abs(rect.y - top) < 0.1 && Math.abs(rect.height - step) < 0.1,
          stage + ' continuous chip bar ' + i);
      }
      const gap = labelY('筹码均本') - labelY('筹码中位价');
      assert(gap >= 13.9, stage + ' separates cost labels');
      if (!STATE.logScale) assert(Math.abs(gap - (y(81) - y(85))) < 0.1, 'linear labels drop log offsets');
    }
    try {
      // 去掉第一根后对数轴从 1–100 缩到 10–100，必须重新采样。
      const klines = original.klineData.klines.map((k, i) => ({ ...k, low: i ? 11 : 1, high: 100, open: 15, close: 25 }));
      STATE.klineData = { ...original.klineData, klines };
      STATE.chips = { avgCost: 81, medianCost: 85, buckets: [{ price: 0, weight: 1 }, { price: 100, weight: 1 }] };
      chip.checked = STATE.logScale = true;
      updateChart(false);
      await check('initial log');
      const min = resolvedKlineYExtent().min;
      chart.dispatchAction({ type: 'dataZoom', startValue: 4, endValue: klines.length - 1 });
      await check('zoomed log');
      assert(resolvedKlineYExtent().min > min, 'zoom changes the log price range');
      STATE.logScale = false;
      updateChart(false);
      await check('linear');
    } finally {
      chart.dispatchAction({ type: 'dataZoom', startValue, endValue }, { silent: true });
      chip.checked = checked;
      Object.assign(STATE, original);
      updateChart(false);
    }
  }

  async function checkLiveCurveUpdates() {
    const boll = document.getElementById('chk-boll');
    const chip = document.getElementById('chk-chip');
    const cross = document.getElementById('chk-cross'), patterns = document.getElementById('chk-patterns');
    const original = { maPeriods: STATE.maPeriods, bollParams: STATE.bollParams, chips: STATE.chips };
    const last = { ...STATE.klineData.klines.at(-1) };
    const value = name => chartModel().getSeriesByName(name)[0].option.data.at(-1);
    const aligned = () => Math.abs(STATE.chart.convertToPixel({ yAxisIndex: 0 }, 1)
      - STATE.chart.convertToPixel({ yAxisIndex: STATE._chip.gi }, 1)) < 0.1;
    const showBoll = boll.checked, showChip = chip.checked, showCross = cross.checked, showPatterns = patterns.checked;
    const signals = () => chartModel().getSeriesByName('K线')[0].option.markPoint.data
      .filter(m => !m.tradeSide && m.coord[0] === STATE.klineData.klines.length - 1).map(m => m.name).join();
    try {
      boll.checked = chip.checked = cross.checked = patterns.checked = true;
      STATE.chips = { buckets: [{ price: 1, weight: 1 }] };
      STATE.maPeriods = [5, 13, 21];
      STATE.bollParams = { n: 7, k: 2.5 };
      updateChart(false);
      await waitFor(aligned, 'initial chip axis');
      applyServerBars([{ ...last, high: 1.8, close: 1.7, boll_mid: 1.035 }]);
      requestBarPatchDraw();
      await waitFor(() => Math.abs(value('MA13') - (1 + 0.7 / 13)) < 1e-9 && aligned(), 'live MA13 and chip axis');
      assert(signals() === '金叉', 'live MA crossing added');
      const snapshot = () => ['MA5', 'MA13', 'MA21', 'BOLL中轨', 'BOLL上轨', 'BOLL下轨'].map(value).join();
      const live = snapshot();
      updateChart(false);
      assert(live === snapshot(), 'live curves agree with a full render using custom periods');
      for (const [close, expected] of [[0.7, '死叉'], [1, '十字星'], [1.7, '金叉']]) {
        applyServerBars([{ ...last, low: 0.6, high: 1.8, close }]);
        requestBarPatchDraw();
        await waitFor(() => signals() === expected, 'replace previous signal with ' + expected);
      }
      Object.assign(STATE, original);
      updateChart(false);
      applyServerBars([{ ...last, close: 1.7, ma5: 1.123 }]);
      requestBarPatchDraw();
      await waitFor(() => value('MA5') === 1.123, 'indicator correction at the same close');
      assert(legendReadouts().labels.some(label => label.text === 'MA5 1.123'), 'legend uses the corrected MA');
    } finally {
      Object.assign(STATE, original);
      boll.checked = showBoll;
      chip.checked = showChip;
      cross.checked = showCross;
      patterns.checked = showPatterns;
      const bars = STATE.klineData.klines;
      bars[bars.length - 1] = last;
      STATE._maCache = null;
      updateChart(false);
    }
  }

  // 全历史图的高亮有独立画布，检查 option 或 displayList 无法发现留在这里的旧像素。
  function hasHoverPixels() {
    const cv = STATE.chart.getDom().querySelector('canvas[data-zr-dom-id="zr_100000"]');
    return cv && cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data.some(v => v);
  }

  async function checkDrawModeZoom() {
    const chart = STATE.chart, zr = chart.getZr();
    const last = STATE.klineData.klines.length - 1;
    const ma = name => chart.getViewOfSeriesModel(chartModel().getSeriesByName(name)[0])._polyline;
    // 回到首屏的 80 根。异步补齐筹码或交易记录后，同一张图的动画已关闭。
    STATE._drawnKlineWindow = null;
    updateChart(false);
    await waitFor(() => zr.animation.isFinished(), 'settle initial chart');
    function checkPositions(stage) {
      const data = chartModel().getSeriesByIndex(0).getData();
      const candleType = data.getItemGraphicEl(0).type;
      const candles = zr.storage.getDisplayList().filter(el => el.type === candleType);
      assert(data.count() === 40 && candles.length === data.count(), stage + ' has only the 40 visible candles');
      const x = index => chart.convertToPixel({ xAxisIndex: 0 }, index);
      // 用实际绘制的影线和曲线检查，旧动画能改写图形而不改变 option 中的数据。
      for (let i = 0; i < candles.length; i++) {
        const wickX = data.getItemGraphicEl(i).shape.points.at(-1)[0];
        assert(Math.abs(wickX - x(data.getRawIndex(i))) < 1, stage + ' candle ' + i);
      }
      for (const name of ['MA5', 'MA10', 'MA20', 'MA250']) {
        const line = ma(name);
        assert(Math.abs(line.shape.points.at(-2) - x(last)) < 0.1, stage + ' ' + name + ' reaches the last candle');
        assert(!line.currentStates.includes('emphasis'), stage + ' ' + name + ' drops the previous hover');
      }
    }
    for (const draw of [true, false]) {
      // 普通模式由十字线联动高亮。画线模式在两根蜡烛之间直接命中水平的均线。
      const P = drawMapper(), bar = STATE.klineData.klines[last - 10];
      const zrX = P.x(last - (draw ? 10 : 10.5)), zrY = P.y(draw ? (bar.high + bar.close) / 2 : bar.ma5);
      zr.handler.dispatch('mousemove', { zrX, zrY });
      await waitFor(() => zr.storage.getDisplayList().some(el =>
        el.type === 'ec-polyline' && el.currentStates.includes('emphasis')), draw ? 'axis hover' : 'direct MA hover');
      if (draw) {
        chart.dispatchAction({ type: 'dataZoom', startValue: last - 39, endValue: last,
          animation: { duration: 100, easing: 'cubicOut' } });
      }
      toggleDrawMode();
      assert(STATE.draw.enabled === draw && !!STATE._drawnKlineWindow.futureBars === draw, 'toggle prediction space');
      checkPositions('switch');
      await new Promise(resolve => requestAnimationFrame(resolve));
      await waitFor(() => zr.animation.isFinished(), 'settle mode switch');
      checkPositions('settled');
    }
    chart.dispatchAction({ type: 'dataZoom', start: 0, end: 100 });
    await waitFor(() => STATE.draw._verticalLayer, 'restore full history and its vertical line');
  }

  async function checkFullHistorySymbolSwitch() {
    const etf = '512980.SH', stock = '600003.SH';
    const originalFetch = window.fetch;
    let holdEtf = false, holdStock = true, failStock = false, releaseEtf, releaseStock, releaseIntraday;
    const date = i => new Date(Date.UTC(2018, 0, i + 1)).toISOString().slice(0, 10);
    const fields = ['date', 'open', 'close', 'high', 'low', 'volume', 'ma5', 'ma10', 'ma20', 'vol_ma5', 'atr14', 'atr20'];
    window.fetch = async (url, ...args) => {
      const { pathname, searchParams } = new URL(url, location.href);
      const symbol = searchParams.get('symbol');
      if (pathname === '/api/drawings' && symbol === etf) {
        return Response.json({ user_id: 1, revision: 1, drawings: [
          { id: 'etf-vline', type: 'vline', points: [{ t: date(1300), p: 1 }] },
        ] });
      }
      if (pathname === '/api/intraday' && [etf, stock].includes(symbol)) {
        if (symbol === etf) await new Promise(r => { releaseIntraday = r; });
        return Response.json({ symbol, date: date(1500), is_index: false, is_etf: symbol === etf,
          bars: [{ time: '09:31', open: 1, close: 1, high: 1.1, low: 0.9, volume: 100, avg_price: 1 }] });
      }
      if (pathname !== '/api/kline' || ![etf, stock].includes(symbol)) return originalFetch(url, ...args);
      if (symbol === etf && holdEtf) await new Promise(r => { releaseEtf = r; });
      if (symbol === stock && holdStock) await new Promise(r => { releaseStock = r; });
      if (symbol === stock && failStock) return Response.json({ error: 'offline fixture' }, { status: 503 });
      const before = searchParams.has('before');
      if (before) assert(searchParams.get('verify')==='client' && !searchParams.has('anchor_close'),
        'full history checks the page boundary without sending a price');
      const start = symbol === etf && !before ? 1200 : 0;
      const count = symbol === stock ? 100 : before ? 1200 : 300;
      const p = symbol === etf ? 1 : 35;
      const atr = symbol === etf ? 0.05 : 2;
      return Response.json({ symbol, period: '1d', meta: { adjust: 'forward' }, is_etf: symbol === etf,
        anchor_time: searchParams.get('before'), anchor_close: p,
        history_cursor: true, has_more: start > 0, history_end: start ? null : date(0), fields,
        warmup_closes: Array(start ? 249 : 0).fill(p),
        rows: Array.from({ length: count }, (_, i) =>
          [date(start + i), p, p, p + 0.1, p - 0.1, p * 100, p, p, p, p * 100, atr, atr + i / 1000]) });
    };
    try {
      switchChart(etf);
      await waitFor(() => STATE._drawnKlineWindow?.dates.length === 300 && !STATE._foregroundLoading, 'ETF preview');
      assert(annualCheck().checked && ma250().data[0] === 1, 'default annual MA uses the preview warmup closes');
      const originalTheme = STATE.theme;
      for (const theme of ['light', 'dark']) {
        applyTheme(theme);
        updateChart(true);
        const ma10 = STATE.chart.getOption().series.find(s => s.name === 'MA10');
        const { color, width } = ma250().lineStyle;
        assert(ma10.lineStyle.width === 1 && ma10.lineStyle.color === C().dailyMa10
          && width === 2 && color === C().annualMa && color !== ma10.lineStyle.color,
        'daily MA10 and MA250 have distinct colors and widths in ' + theme);
        assert(annualLegend('1', color) && annualTooltip(0, '1.00', color), 'annual MA readouts match the curve color in ' + theme);
        assert(candleTooltip(5).textContent.includes('ATR14 0.050ATR20 0.055'), 'historical ATRs in ' + theme);
      }
      applyTheme(originalTheme);
      updateChart(true);
      annualCheck().click();
      loadConfig();
      assert(!annualCheck().checked && !ma250() && !annualTooltip(0, '1.00'), 'saved desktop setting hides the annual MA');
      const { annualMa, ...legacyConfig } = buildConfig();
      applyConfig(legacyConfig);
      assert(annualCheck().checked, 'older panel settings default to showing the annual MA');
      saveConfig();
      updateChart(false);

      const last = STATE.klineData.klines.at(-1);
      assert(applyServerBars([{ ...last, close: 1.5, atr20: 0.444 }]), 'fixture changes the latest close and ATR20');
      requestBarPatchDraw();
      await waitFor(() => ma250().data.at(-1) === 1.002, 'live annual MA point');
      assert(annualLegend('1.002') && annualTooltip(299, '1.002'), 'live annual MA readouts use the patched close');
      assert(candleTooltip(299).textContent.includes('ATR20 0.444')
        && candleTooltip(5).textContent.includes('ATR20 0.055'), 'live ATR patch leaves earlier bars unchanged');
      applyServerBars([{ ...last, close: 1 }]);
      requestBarPatchDraw();
      await waitFor(() => ma250().data.at(-1) === 1, 'restore fixture close');
      await checkLiveCurveUpdates();

      STATE.maPeriods = [5, 250, 250];
      updateChart(false);
      assert(STATE.chart.getOption().series.filter(s => s.name === 'MA250').length === 1, 'custom MA250 is drawn once');
      assert(ma250().lineStyle.width === 2 && ma250().lineStyle.color === C().annualMa, 'custom daily MA250 uses the annual style');
      STATE.maPeriods = [5, 10, 20];
      updateChart(false);
      document.getElementById('btn-full-history').click();
      await waitFor(() => STATE._drawnKlineWindow?.dates.length === 1500 && !STATE._historyPending, 'ETF full history');
      await waitFor(() => STATE.draw._verticalLayer, 'ETF vertical drawing painted');
      const series = name => STATE.chart.getOption().series.find(s => s.name === name);
      assert(series('MA5').data[0] === 1 && chartModel().getComponent('dataZoom', 0).option.startValue === 0, 'ETF MA in overview');
      assert(ma250().data[248] === null && ma250().data[249] === 1 && ma250().data[1200] === 1,
        'annual MA starts at the 250th bar and stays continuous through the page join');
      await checkDrawModeZoom();
      STATE.chart.dispatchAction({ type: 'highlight', seriesName: 'MA250' });
      await waitFor(hasHoverPixels, 'annual MA hover layer');
      annualCheck().checked = false;
      updateChart(false);
      assert(!hasHoverPixels(), 'removing the highlighted annual MA clears its pixels');
      annualCheck().checked = true;
      updateChart(false);

      holdEtf = true;
      const staleRefresh = fetchData({ silent: true });
      await waitFor(() => releaseEtf, 'old ETF refresh in flight');
      STATE.chart.dispatchAction({ type: 'highlight', seriesName: 'MA5' });
      await waitFor(hasHoverPixels, 'highlight the ETF before switching stocks');
      switchChart(stock);
      await waitFor(() => releaseStock, 'waiting for stock');
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      assert(!chartModel().getSeries().length && !STATE.klineData && !STATE.draw.drawings.length && !STATE.draw._verticalLayer,
        'the pending stock has no ETF series or drawings');
      assert(!hasHoverPixels(), 'no ETF hover pixels during the switch');
      const cv = document.getElementById('draw-overlay');
      assert(!cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data.some(v => v),
        'no old legend or annotation pixels during the switch');
      assert(document.getElementById('info-code').textContent === '600003'
        && document.getElementById('info-price').textContent === '—'
        && document.getElementById('lbl-premium').style.display === 'none', 'quote header cleared');
      releaseStock();
      await waitFor(() => STATE.klineData?.symbol === stock && !STATE._foregroundLoading, 'stock chart');
      releaseEtf();
      await staleRefresh;
      for (const name of ['MA5', 'MA10', 'MA20', 'VOL MA5']) {
        const expected = name === 'VOL MA5' ? 3500 : 35;
        const values = series(name).data;
        assert(values.length === 100 && values.every(v => v === expected), name + ' belongs to the stock');
      }
      assert(ma250().data.every(point => point === null) && annualLegend('—') && annualTooltip(99, '—'),
        'short history shows an unavailable annual MA reading');
      assert(chartModel().getComponent('dataZoom', 0).option.startValue === 20, 'stock opens on its own latest 80 bars');

      openPosCalcModal();
      const entry = document.getElementById('pc-entry');
      const atr = document.getElementById('pc-atr');
      assert(entry.value === '35' && atr.value === '2', 'calculator follows stock entry price and ATR');
      entry.value = '37';
      entry.dispatchEvent(new Event('input', { bubbles: true }));
      holdEtf = false;
      history.back();
      await waitFor(() => STATE.klineData?.symbol === etf && !STATE._foregroundLoading, 'back to ETF');
      assert(series('MA5').data.at(-1) === 1, 'back restores ETF moving averages');
      assert(!posCalcModalOpen(), 'browser back closes the previous symbol calculator');
      openPosCalcModal();
      assert(entry.value === '1' && atr.value === '0.05', 'reopened calculator follows ETF entry price and ATR');
      closePosCalcModal();
      localStorage.removeItem('vk_' + stock + '_1d_forward');
      holdStock = false;
      failStock = true;
      history.forward();
      const retry = () => [...document.querySelectorAll('#toast-box .err')].find(el => el.textContent.includes('offline fixture'))?.querySelector('button');
      await waitFor(retry, 'recoverable stock failure');
      assert(STATE.symbol === stock && !STATE.klineData && !chartModel().getSeries().length, 'failed navigation keeps the old chart cleared');
      failStock = false;
      retry().click();
      await waitFor(() => STATE.klineData?.symbol === stock && !STATE._foregroundLoading, 'retry loads stock');
      assert(series('MA5').data.at(-1) === 35, 'retry draws stock indicators');

      await waitFor(() => STATE.draw._loadedKey === stock + ':1d', 'stock drawings available');
      toggleDrawMode();
      setDrawTool('trend');
      assert(drawPanLocked(), 'drawing owns the next drag');
      document.getElementById('btn-intraday').click();
      await waitFor(() => STATE.intradayData?.symbol === stock && !STATE._intradayLoading, 'stock intraday');
      assert(!STATE.draw.enabled && !drawPanLocked() && document.getElementById('draw-palette').style.display === 'none',
        'intraday closes the palette and releases chart drags');
      setDrawTool('select');
      assert(getComputedStyle(annualCheck().parentElement).display === 'none' && !ma250(), 'intraday omits annual MA');
      localStorage.removeItem('vi_v5_' + etf + '_1m');
      const symbolLink = document.getElementById('info-sym');
      switchChart(etf);
      await waitFor(() => releaseIntraday, 'waiting for ETF intraday');
      assert(!symbolLink.hasAttribute('href'), 'stock forum link clears while the ETF is loading');
      releaseIntraday();
      await waitFor(() => STATE.intradayData?.symbol === etf && !STATE._intradayLoading, 'ETF intraday');
      assert(symbolLink.getAttribute('href') === 'https://guba.eastmoney.com/list,sh512980.html',
        'the new ETF forum link works directly in the intraday view');
      switchChart(stock);
      await waitFor(() => STATE.intradayData?.symbol === stock && !STATE._intradayLoading, 'back to stock intraday');
      assert(symbolLink.getAttribute('href') === 'https://guba.eastmoney.com/list,600003.html',
        'stock intraday restores the regular stock forum link');
      document.getElementById('btn-1d').click();
      await waitFor(() => STATE.klineData?.symbol === stock && !STATE._foregroundLoading, 'back to daily stock');
    } finally {
      releaseEtf?.();
      releaseStock?.();
      releaseIntraday?.();
      window.fetch = originalFetch;
    }
  }
  function report(result) {
    return fetch('/browser-result', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(result) });
  }
  function key(key, doc = document, options = {}) {
    doc.body.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...options }));
  }
  async function checkAlertKeyboardIsolation() {
    const originalFetch = window.fetch;
    const popup = document.getElementById('alerts-modal');
    const wasEnabled = STATE.draw.enabled;
    const period = STATE.period;
    const alert = {id: 7, symbol: STATE.symbol, enabled: true, rule: []};
    window.fetch = async (url, options) => {
      if (url === '/api/alerts') return Response.json({alerts: [alert]});
      if (url === '/api/alerts/7' && options.method === 'PUT') {
        alert.enabled = JSON.parse(options.body).enabled;
        return Response.json({ok: true});
      }
      return originalFetch(url, options);
    };
    try {
      if (!wasEnabled) toggleDrawMode();
      selectDrawing('A');
      assert(STATE.draw.enabled && STATE.draw.selectedId === 'A', 'select a drawing before opening alerts');
      await openAlertsModal();
      const checkbox = popup.querySelector('#alerts-list input');
      checkbox.focus();
      checkbox.click();
      await waitFor(() => !checkbox.isConnected, 'refresh after toggling alert');
      const replacement = popup.querySelector('#alerts-list input');
      assert(!replacement.checked && document.activeElement === replacement, 'alert toggle retains focus after refresh');
      // 即便焦点临时落到 body，文档级快捷键也不能操作背景。
      replacement.blur();
      key('2');
      key('Delete');
      assert(popup.open && STATE.period === period && hasLine('A'), 'background chart protected after focus loss');
      key('Tab');
      assert(popup.contains(document.activeElement), 'Tab restores focus inside top dialog');
      document.activeElement.blur();
      key('Escape');
      assert(!popup.open && STATE.draw.selectedId === 'A', 'Escape closes only the dialog');
    } finally {
      window.fetch = originalFetch;
      if (popup.open) closeAlertsModal();
      if (!wasEnabled && STATE.draw.enabled) toggleDrawMode();
    }
  }
  function chartGesture(x, y, pointerType = 'mouse', afterDown, destination = null) {
    const dom = STATE.chart.getDom(), box = dom.getBoundingClientRect();
    const viewport = STATE.chart.getZr().painter.getViewportRoot();
    const dispatch = (type, px, py) => viewport.dispatchEvent(new PointerEvent(type, {
      clientX: box.left + px, clientY: box.top + py, bubbles: true, button: 0,
      buttons: type === 'pointerup' ? 0 : 1, isPrimary: true, pointerType, pointerId: 1,
    }));
    dom.setPointerCapture = () => {};
    try {
      dispatch('pointerdown', x, y);
      afterDown?.();
      if (destination) dispatch('pointermove', ...destination);
      dispatch('pointerup', ...(destination || [x, y]));
    } finally {
      delete dom.setPointerCapture;
    }
  }
  function checkPeriodOrder(doc) {
    const buttons = [...doc.querySelectorAll('.period-group button')];
    assert(buttons.map(button => button.id.slice(4)).join() === 'intraday,1d,1w,1M,5m,30m,1m,15m,60m',
      'period button order');
  }
  function fullHistoryButtonFits(doc) {
    const button = doc.getElementById('btn-full-history');
    const { left, right, height } = button.getBoundingClientRect();
    return !button.hidden && height > 0 && left >= 0 && right <= doc.documentElement.clientWidth;
  }
  async function checkChanStart(from,to,pointer) {
    const panel=document.getElementById('chan-panel'),bars=STATE.klineData.klines;
    const point=i=>{
      const P=drawMapper();
      const h=ChanDraw.pick({px:P.x(i),py:Math.max(P.grid.top+7,Math.min(P.grid.bottom-7,P.y(bars[i].low)+12))},64);
      if (!h?.selectedStart || h.item.date!==bars[i].date || P.x(i)<P.grid.left) return;
      const origin=STATE.chart.getDom().getBoundingClientRect();
      const el=document.elementFromPoint(origin.left+h.x,origin.top+h.y);
      if (!el || !STATE.chart.getDom().contains(el)) return;
      return {px:h.x,py:h.y};
    };
    await waitFor(()=>!panel.hidden && ChanDraw.capture()[0]?.start===bars[from].date,
      pointer+' restores the saved analysis start');
    const edits=STATE.draw.undo.length;
    STATE.chart.dispatchAction({type:'dataZoom',startValue:20,endValue:36});
    await waitFor(()=>drawMapper().x(from)<drawMapper().grid.left,'original start is off screen');
    panel.dataset.side='left';
    panel.querySelector('[data-act="locate-start"]').click();
    await waitFor(()=>point(from),pointer+' locates the start clear of the inspector');
    assert(STATE.draw.undo.length===edits && ChanDraw.capture()[0].start===bars[from].date,'locating does not edit');
    const {px,py}=point(from), end=drawMapper().x(to);
    chartGesture(px,py,pointer,()=>assert(drawPanLocked(),'start drag locks pan'),[end,py]);
    await waitFor(()=>ChanDraw.capture()[0]?.start===bars[to].date && point(to),
      pointer+' moves the handle and analysis boundary together');
    assert(Math.abs(drawMapper().x(to)-end)<1,'dragging the start does not pan the chart');
  }
  async function checkMinuteChanHistory() {
    const symbol = STATE.symbol, period = '1m', originalFetch = window.fetch;
    const overlay = document.getElementById('chart-history-loading');
    const progress = document.getElementById('chan-history-progress');
    const fields = ['date', 'open', 'high', 'low', 'close', 'volume', 'amount'];
    // 五个交易日，首屏 300 根，已保存的折线起点在首屏之前 845 根。
    const bars = Array.from({ length: 1200 }, (_, i) => {
      const slot = i % 240;
      const time = Date.UTC(2026, 9, 12 + Math.floor(i / 240), 9, 31 + slot + (slot >= 120 ? 90 : 0));
      const date = new Date(time).toISOString().slice(0, 16).replace('T', ' ');
      const p = 10 + Math.sin(i / 5);
      return { date, open: p, high: p + .2, low: p - .2, close: p + .1, volume: 100, amount: 100 * p };
    });
    await waitFor(() => STATE.draw._loadedKey === symbol + ':1d', 'daily drawing owner');
    const saved = new ChanLines.Store(symbol, period, STATE.draw._loadedUserId);
    const line = ChanLines.create('minute-start', bars[55].date, 'forward', 0);
    line.snapshot = ChanLines.snapshot(ChanLines.view(line, bars.slice(0, 300), period, false));
    await saved.read();
    await saved.save([line]);
    assert(!saved.unsaved, 'persist a minute Chan line before opening the chart');

    const pages = [];
    window.fetch = async (url, options) => {
      const { pathname, searchParams: query } = new URL(url, location.href);
      if (pathname !== '/api/kline' || query.get('symbol') !== symbol || query.get('period') !== period)
        return originalFetch(url, options);
      const before = query.has('before');
      // 故意不随 signal 结束，验证切图后已返回的旧行情也不会被应用。
      if (before) await new Promise(release => pages.push({ query, release, signal: options.signal }));
      const rows = (before ? bars.slice(0, 900) : bars.slice(900)).map(bar => fields.map(k => bar[k]));
      return Response.json({ symbol, period, fields, rows, count: rows.length, minute_history: true,
        meta: { adjust: 'forward', source: 'alphafeed', session_phase: 'closed', bars_asof: bars.at(-1).date },
        history_cursor: true, history_remote: true, has_more: true,
        ...(before && { history_extended: true, anchor_time: bars[900].date, anchor_close: bars[900].close,
          history_warmup: [] }) });
    };
    const zoomDates = () => {
      const { startValue, endValue } = chartModel().getComponent('dataZoom', 0).option;
      return [startValue, endValue].map(i => STATE.klineData.klines[i].date).join();
    };
    const errors = [], onError = event => errors.push(event.message);
    const hover = i => {
      STATE.hoveredGrid = 0;
      STATE.chart.dispatchAction({type:'showTip', seriesIndex:0, dataIndex:i});
      assert(STATE.chart.getDom().querySelector('.trade-axis-tooltip time')?.textContent === STATE.klineData.klines[i].date,
        'the visible tooltip corresponds to the current candle');
    };
    window.addEventListener('error', onError);
    try {
      switchPeriod(period);
      await waitFor(() => pages.length && !progress.hidden, 'background Chan history progress');
      const { query, release } = pages[0];
      assert(query.get('history') === 'remote' && query.get('raw') === '1' && query.get('verify') === 'client'
        && query.get('before') === bars[900].date && Number(query.get('limit')) >= 900,
      'use one raw minute page sized for the saved line');
      const box = progress.getBoundingClientRect(), chart = STATE.chart.getDom().getBoundingClientRect();
      assert(overlay.hidden && progress.textContent.trim() && box.width && box.height
        && box.right > chart.left + chart.width / 2 && box.bottom > chart.top + chart.height / 2,
      'minute Chan progress is visible at bottom right without covering the chart');
      const drawing = STATE.draw.enabled;
      if (!drawing) toggleDrawMode();
      const status = document.getElementById('chan-state');
      const oldRule = () => document.querySelector('#chan-panel [data-act="old"]');
      await waitFor(() => !status.hidden, 'select the line while history is loading');
      status.click();
      await waitFor(oldRule, 'change pen rule on the saved snapshot');
      oldRule().click();
      await waitFor(() => oldRule()?.getAttribute('aria-pressed') === 'true', 'apply old pen rule');
      assert(!pages[0].signal.aborted && pages.length === 1 && !progress.hidden,
        'changing a rule keeps the original minute history request');
      if (!drawing) toggleDrawMode();
      STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 100, endValue: 190 });
      const dates = zoomDates();
      hover(150);
      // _keepShow 将重放悬停。补页立即完成时，旧提示框会在定时器运行前被销毁。
      STATE.chart.setOption({animation:false}, {silent:true});
      release();
      await waitFor(() => STATE._drawnKlineWindow?.dates.length === bars.length && progress.hidden
        && !STATE._historyPending, 'finish background Chan history');
      assert(overlay.hidden && pages.length === 1 && STATE.klineData.has_more && zoomDates() === dates
        && ChanDraw.capture()[0]?.start === line.start && ChanDraw.capture()[0].rule === 'old'
        && Number.isFinite(STATE.klineData.klines[55].macd_dif),
      'rebuild indicators up to the line and retain the user zoom without loading all history');
      await pause(20);
      hover(1051);
      document.dispatchEvent(new Event('visibilitychange'));
      await waitFor(() => !STATE._tradesPending, 'refresh trades with a visible tooltip');

      switchPeriod('1d');
      await waitFor(() => STATE.draw._loadedKey === symbol + ':1d' && !STATE._foregroundLoading, 'return to daily');
      switchPeriod(period);
      await waitFor(() => pages.length === 2 && !progress.hidden, 'second Chan history request');
      const pending = STATE._historyPending;
      switchPeriod('1d');
      await waitFor(() => STATE.klineData.period === '1d' && !STATE._foregroundLoading, 'leave pending minute chart');
      const daily = STATE.klineData;
      pages[1].release();
      await pending.done;
      assert(pages[1].signal.aborted && progress.hidden && overlay.hidden && STATE.klineData === daily
        && STATE._drawnKlineWindow.dates[0] === daily.klines[0].date, 'ignore late minute history on the daily chart');
      assert(!errors.length, 'no uncaught errors during hover, refresh and switching periods: '+errors.join());
    } finally {
      window.removeEventListener('error', onError);
      window.fetch = originalFetch;
      for (const page of pages) page.release();
    }
  }
  async function checkChanLines() {
    const symbol = '600004.SH', originalFetch = window.fetch;
    const panel = document.getElementById('chan-panel');
    const status = document.getElementById('chan-state');
    const showChan = document.getElementById('chk-chan');
    const button = name => panel.querySelector('[data-act="' + name + '"]');
    const lines = () => panel.querySelector('[data-select="line"]');
    const reads = [], saves = [], styleSaves = [];
    // 记录实测 Flask / SQLite 响应。行情由离线样本提供。
    window.fetch = async (url, options) => {
      const response = await originalFetch(url, options);
      if (String(url).startsWith('/api/chan-lines')) {
        const payload = await response.clone().json();
        if (payload.symbol === symbol) reads.push(payload);
        if (options?.method === 'PUT') (String(url).endsWith('/preferences') ? styleSaves : saves).push(payload);
      }
      return response;
    };
    function place(index, pointerType) {
      document.querySelector('#draw-palette [data-tool="chan"]').click();
      const P = drawMapper();
      chartGesture(P.x(index), P.y(STATE.klineData.klines[index].close), pointerType);
    }
    function select(index) {
      lines().value = String(index);
      lines().dispatchEvent(new Event('change', {bubbles:true}));
    }
    async function checkChanRecovery() {
      // 模拟重开图表时首包未覆盖起点，第一次左翻被限流。退避期间右端继续收到行情。
      const prior=STATE.klineData, bars=prior.klines, before=bars.slice(0,8), request=window.fetch;
      const data={...prior,klines:bars.slice(8),count:bars.length-8,has_more:true,meta:{...prior.meta}};
      const attempts=[], start=ChanDraw.capture()[0].start;
      window.fetch=async(url,options)=>{
        const u=new URL(url,location.href);
        if (u.pathname!=='/api/kline' || u.searchParams.get('before')!==bars[8].date)
          return request(url,options);
        attempts.push(performance.now());
        if (attempts.length===1)
          return Response.json({error:'offline cooldown'},{status:429,headers:{'Retry-After':'2'}});
        const fields=Object.keys(before[0]);
        return Response.json({symbol,period:'1d',meta:data.meta,has_more:false,
          fields,rows:before.map(b=>fields.map(k=>b[k]))});
      };
      try {
        STATE.klineData=data;
        renderFetchedKline(data);
        await waitFor(()=>attempts.length && panel.textContent.includes('起点行情缺失'), 'keep the original snapshot');
        const tail=bars.at(-1);
        for (const [i,d] of [3,4,5,6,7,10,11].entries()) {
          const date='2026-08-'+String(d).padStart(2,'0'), p=11+Math.abs(i-5);
          data.klines.push({...tail,date,open:p,high:p+.25,low:p-.25,close:p+.1});
        }
        data.count=data.klines.length;
        data.meta.last_trade_date=data.klines.at(-1).date;
        renderFetchedKline(data);
        await waitFor(()=>panel.textContent.includes('跟踪至 2026-08-11') && !data.has_more,
          'tracking recovers automatically after the delayed page');
        assert(attempts.length===2 && attempts[1]-attempts[0]>=1950 && ChanDraw.capture()[0].start===start,
          'respect Retry-After and retain original start');
        const v=ChanLines.view(ChanDraw.capture()[0],data.klines,'1d',false);
        assert(ChanDraw.tip(62).includes('笔 10') && ChanDraw.tip(62)===ChanTooltip.format([v],62),
          'recovered comparison agrees with a fresh analysis including the new candles');
      } finally {
        window.fetch=request;
        STATE.klineData=prior;
        renderFetchedKline(prior);
        await waitFor(()=>panel.textContent.includes('跟踪至 '+bars.at(-1).date), 'return to original history');
      }
    }
    async function checkChanBoxes() {
      const picker = name => panel.querySelector('[data-select="' + name + '"]');
      const set = (name,value) => {
        const el = picker(name);
        el.value = value;
        el.dispatchEvent(new Event('change',{bubbles:true}));
      };
      const boxes = () => Object.values(ChanDraw.capture()[0].boxes || {});
      const pen10 = () => ChanDraw.tip(42).includes('对比笔8');
      assert(!pen10(), 'visible center excludes the prior pen');
      set('box-color','#ad5bd4');
      await waitFor(()=>ChanDraw.tip(36).includes('#ad5bd4') && !button('box-reset').disabled,
        'individual color reaches the chart and tooltip');
      assert(!pen10(), 'color has no effect on divergence');
      button('box-toggle').click();
      await waitFor(()=>picker('item').selectedOptions[0].text.includes('已隐藏') &&
        !ChanDraw.tip(36).includes('基础中枢') && pen10(), 'hide a center and recompute without manual pivots');
      assert(boxes()[0].hidden && boxes()[0].color==='#ad5bd4', 'capture hidden center with its color');
      button('layer-centers').click();
      await waitFor(()=>!ChanDraw.capture()[0].show.centers, 'hide entire center layer');
      button('layer-centers').click();
      await waitFor(()=>ChanDraw.capture()[0].show.centers && pen10(), 'layer toggle preserves per-box exclusion');
      button('box-toggle').click();
      await waitFor(()=>!pen10() && ChanDraw.tip(36).includes('#ad5bd4'), 'recover center and original reference');
      key('z',document,{ctrlKey:true});
      await waitFor(()=>!status.hidden && pen10(), 'undo center recovery');
      status.click();
      await waitFor(()=>!panel.hidden && button('locate-center'), 'return to the hidden center');
      button('locate-center').click();
      await waitFor(()=>picker('box-color')?.value==='#ad5bd4' && !pen10(), 'show and locate the same center');
      button('level-1').click();
      await waitFor(pen10, 'level switch excludes the same center');
      set('kind','signal');
      const tenth=()=>[...picker('item').options].find(o=>o.text.startsWith('笔10 '));
      await waitFor(()=>picker('kind').value==='signal' && tenth(), 'recomputed signal in the structure list');
      set('item',tenth().value);
      await waitFor(()=>panel.textContent.includes('参照 笔8'), 'compare the newly eligible pen');
      button('level-1').click();
      await waitFor(()=>!pen10() && !tenth() && !panel.textContent.includes('参照 笔8'),
        'restoring the center clears obsolete evidence and selection');
      button('layer-overlaps').click();
      await waitFor(()=>ChanDraw.capture()[0].show.overlaps, 'enable overlaps');
      set('kind','overlap');
      await waitFor(()=>panel.textContent.includes('中间笔'), 'pick an overlap');
      set('box-color','#187d65');
      await waitFor(()=>ChanDraw.tip(45).includes('#187d65'), 'color only that overlap');
      button('box-toggle').click();
      await waitFor(()=>ChanDraw.tip(45).includes('笔 11') && !ChanDraw.tip(45).includes('笔重叠') && boxes().length===2 &&
        boxes().some(b=>b.color==='#187d65' && b.hidden), 'keep center and overlap settings separate');
      assert(!pen10() && ChanDraw.tip(36).includes('#ad5bd4'), 'overlap does not alter centers or pen signals');
      button('box-toggle').click();
      await waitFor(()=>ChanDraw.tip(45).includes('#187d65'), 'recover hidden overlap');
      button('box-reset').click();
      await waitFor(()=>boxes().length===1 && ChanDraw.tip(45).includes('笔重叠') &&
        !ChanDraw.tip(45).includes('#187d65'), 'reset only one color');
      button('layer-overlaps').click();
      await waitFor(()=>!ChanDraw.capture()[0].show.overlaps, 'restore overlap default');
      set('kind','signal');
      await waitFor(()=>panel.textContent.includes('参照 段1') && panel.textContent.includes('同一折点'),
        'segment signal has its own reference');
      const pen = [...panel.querySelectorAll('[data-act^="signal-"]')].find(el=>el.textContent==='笔9↑积');
      pen.click();
      await waitFor(()=>panel.textContent.includes('参照 笔7') && panel.textContent.includes('最新确认 笔9'),
        'select the pen at the same vertex');
      assert(panel.textContent.includes('确认于 '+STATE.klineData.klines[40].date), 'show the pen confirmation date');
      // 最右侧顶弧由笔 9 和段 3 共用。按实际绘制的弧翼取点，避开文字和两翼分界。
      for (const [fraction,pointer,current] of [[.75,'mouse','段3'],[.25,'touch','笔9']]) {
        const ctx=document.getElementById('draw-overlay').getContext('2d'),arc=ctx.arc;
        let top;
        ctx.arc=function(x,y,r,a,b,...rest) {
          if (r===13 && b<0 && (!top || x>top.x)) top={x,y,r,a,b};
          arc.call(this,x,y,r,a,b,...rest);
        };
        try {_renderDrawingsNow();} finally {delete ctx.arc;}
        assert(top,'shared top arc is painted');
        const angle=top.a+(top.b-top.a)*fraction;
        const px=top.x+top.r*Math.cos(angle),py=top.y+top.r*Math.sin(angle);
        assert(ChanDraw.pick({px,py},.25)?.kind==='signal','the painted arc is itself clickable');
        chartGesture(px,py,pointer);
        await waitFor(()=>panel.textContent.includes('当前 '+current),pointer+' selects '+current+' via the arc');
      }
      button('layer-signals').click();
      await waitFor(()=>!picker('kind').querySelector('option[value=signal]') && !panel.textContent.includes('参照 笔7'),
        'turn off evidence and clear the old selection');
      button('layer-signals').click();
      await waitFor(()=>ChanDraw.capture()[0].show.signals && ChanDraw.tip(36).includes('盘整顶背驰'), 'restore signals');
    }
    async function checkChanTooltip() {
      assert(button('layer-merged').getAttribute('aria-pressed') === 'false', 'merged candles start hidden');
      assert(panel.textContent.includes('中枢需连续三段重叠'), 'explain why pens alone have no formal center');
      button('show-overlaps').click();
      await waitFor(()=>panel.querySelector('[data-select="kind"]')?.value==='overlap' &&
        panel.textContent.includes('中间笔') && ChanDraw.capture()[0].show.overlaps,
        'inspect a local pen overlap in its own category');
      assert(!panel.querySelector('[data-select="kind"] option[value="center"]'),
        'the helper alone does not populate the formal center list');
      key('z',document,{ctrlKey:true});
      await waitFor(()=>!status.hidden && !ChanDraw.capture()[0].show.overlaps,
        'undo the per-line overlap display');
      status.click();
      await waitFor(()=>!panel.hidden && button('show-overlaps'), 'return to the line after undo');
      const data = STATE.klineData, original = data.klines;
      try {
        // 让同一根 K 线同时位于第九笔、第三段和第一个已确认中枢。
        const prices = [11,11,11,10];
        for (const target of [14,12,16,13,15,11,14,12,17,11.5,15,10,11,10]) {
          const start = prices.at(-1);
          for (let j = 1; j <= 4; j++) prices.push(start + (target - start) * j / 4);
        }
        data.klines = original.map((b,i) => ({...b,open:prices[i],close:prices[i],high:prices[i],low:prices[i],
          macd_hist:Math.sin(i-2)/10,macd_dif:Math.cos(i-2)/10}));
        ChanDraw.dirty();
        renderFetchedKline(data);
        await waitFor(() => button('locate-center') && panel.textContent.includes('中枢 1 已确认'),
          'first completed center can be located');
        button('locate-center').click();
        await waitFor(() => panel.querySelector('[data-select="kind"]')?.value === 'center', 'inspect the center');
        await waitFor(() => drawMapper().x(39.5) + STATE.chart.getDom().getBoundingClientRect().left
          < panel.getBoundingClientRect().left, 'right edge of the center is clear of the inspector');
        await checkChanBoxes();
        toggleDrawMode();
        await waitFor(() => !STATE.draw.enabled && STATE.draw.visible, 'return to reading mode');
        const tip = candleTooltip(36).querySelector('.bar-tip .ch-tip')?.textContent || '';
        assert(['笔 9 ↑','线段 3 ↑','基础中枢 1','11 – 16','构成段','盘整顶背驰 · 双指标','终点 DIF']
          .every(s => tip.includes(s)), 'daily candle tooltip includes pen, center and divergence evidence: ' + tip);
        assert(!candleTooltip(0).querySelector('.ch-tip'), 'no empty section before the analysis start');
      } finally {
        data.klines = original;
        if (!STATE.draw.enabled) toggleDrawMode();
        ChanDraw.dirty();
        renderFetchedKline(data);
        if (panel.hidden) status.click();
        await waitFor(() => !panel.hidden && panel.textContent.includes('中枢需连续三段重叠'), 'restore the daily sample');
      }
    }
    async function checkPenDrill() {
      const back = document.getElementById('chan-back');
      const picker = name => panel.querySelector('[data-select="' + name + '"]');
      const choose = (name, value) => {
        picker(name).value = value;
        picker(name).dispatchEvent(new Event('change', {bubbles:true}));
      };
      choose('kind', 'pen');
      await waitFor(() => picker('item').options[0].text.includes('2026-05-27'), 'pick a confirmed daily pen');
      choose('item', '0');
      const ready = () => !panel.hidden && picker('kind')?.value === 'pen' && picker('item')?.value === '0'
        && button('drill') && panel.textContent.includes('2026-05-19');
      await waitFor(ready, 'first confirmed pen selected');
      let id;
      for (const first of ['2026-05-19 10:00', '2026-05-19 10:30']) {
        const now = Date.now;
        Date.now = () => Date.parse('2026-12-02T10:00:00Z');
        try { button('drill').click(); } finally { Date.now = now; }
        await waitFor(() => STATE.draw._loadedKey === symbol + ':30m' && !back.hidden && drawMapper(),
          'daily Chan pen opens 30-minute chart');
        const [rect] = STATE.draw.drawings;
        assert(STATE.draw.drawings.length === 1 && rect.type === 'rect' && rect.rectKind === 'normal'
          && rect.coverBars && rect.text.includes('缠论第 1 笔'), 'one editable rectangle identifies the parent pen');
        const range = STATE.klineData.segment_window;
        assert(range.first === first && range.last === '2026-05-27 15:00'
          && pointDates(rect.points) === [first, range.last].join()
          && rect.points[0].p === 17.5 && rect.points[1].p === 8.5, 'child bounds use only the inclusive window');
        const P = drawMapper(), ctx = drawCtx(), g = Drawings.geom(rect, P, ctx);
        assert(g && g.x < P.x(ctx.dateMap.map[first]) && g.x + g.w > P.x(ctx.dateMap.map[range.last]),
          'projected rectangle includes both endpoint candles');
        const overlay = document.getElementById('draw-overlay').getContext('2d'), scale = devicePixelRatio || 1;
        await waitFor(() => {
          const strip = overlay.getImageData(Math.round((g.x + g.w / 2) * scale), Math.round(g.y * scale) - 2, 1, 5);
          return strip.data.some((value, i) => i % 4 === 3 && value >= 160);
        }, 'the upper edge is painted on the child drawing canvas');
        if (!id) {
          id = rect.id;
          selectDrawing(id);
          const [handle] = Drawings.handlesOf(rect, P, ctx);
          const magnet = STATE.draw.magnet;
          STATE.draw.magnet = false;
          try {
            chartGesture(handle.x, handle.y, 'mouse', null, [P.x(ctx.dateMap.map['2026-05-19 10:30']), handle.y]);
          } finally { STATE.draw.magnet = magnet; }
          assert(rect.points[0].t === '2026-05-19 10:30', 'move a child rectangle endpoint');
          back.click();
          await waitFor(() => STATE.draw._loadedKey === symbol + ':1d' && back.hidden && ready(),
            'return selects the original daily pen');
          continue;
        }
        assert(rect.id === id, 'drilling again reuses the moved child rectangle');
        // 第二次在子周期隐藏缠论。返回后续画普通折线，再显示缠论不应抢走选区。
        showChan.click();
        back.click();
        await waitFor(() => STATE.draw._loadedKey === symbol + ':1d' && back.hidden && drawMapper(),
          'return to the daily chart with Chan hidden');
        STATE.draw.draft = {tool:'poly',pts:[{idx:12,price:12},{idx:18,price:14}]};
        finalizeDraft();
        document.getElementById('dm-poly-continue').click();
        const daily = drawMapper();
        chartGesture(daily.x(24), daily.y(12));
        const draft = STATE.draw.draft;
        assert(draft?.drawingId === getSelected()?.id && draft.pts.length === 1, 'stage a continuation point');
        showChan.click();
        await waitFor(() => ChanDraw.tip(33), 'repaint the source line after the hidden return');
        assert(!STATE.draw.chanSelected && getSelected()?.id === draft.drawingId && STATE.draw.draft === draft
          && draft.pts.length === 1, 'showing Chan preserves the ordinary selection and continuation point');
        cancelDraft();
        drawUndo();
        await waitFor(() => !status.hidden, 'remove the temporary ordinary polyline');
        status.click();
        await waitFor(() => !panel.hidden && !button('copy-pens').disabled, 'reopen the source line explicitly');
      }
    }
    try {
      switchChart(symbol);
      await waitFor(() => reads.some(r => r.period === '1d') && STATE.klineData?.symbol === symbol
        && STATE.draw._loadedKey === symbol + ':1d' && !STATE._foregroundLoading, 'load independent Chan chart');
      if (!STATE.draw.enabled) toggleDrawMode();
      const day = index => STATE.klineData.klines[index].date;
      const firstStart = day(2), secondStart = day(9), frozenAt = day(59);
      place(2, 'mouse');
      await waitFor(() => !panel.hidden && STATE.draw.chanSelected && !button('copy-pens')?.disabled,
        'single click creates and selects a Chan line');
      assert(button('new').getAttribute('aria-pressed') === 'true' && lines().options[0].text.includes(firstStart),
        'new pen rule and original starting candle');
      assert(showChan.checked && ChanDraw.tip(33), 'Chan lines and their tooltip are on by default');
      await waitFor(()=>saves.length,'first start persisted');
      await checkChanStart(2,4,'mouse');
      await waitFor(()=>saves.length>=2,'desktop drag persisted');
      const phone=document.createElement('iframe');
      phone.style.cssText='position:fixed;inset:0;width:320px;height:720px;border:0;z-index:1000';
      phone.dataset.chanStart='ready';
      phone.src='/?symbol='+symbol+'&period=1d';
      document.body.appendChild(phone);
      try {
        await waitFor(()=>phone.dataset.chanStart!=='ready','reload the saved start on a narrow screen');
        assert(phone.dataset.chanStart==='moved',phone.dataset.chanStart);
        await waitFor(()=>!status.hidden && ChanDraw.capture()[0]?.start===firstStart,
          'touch edit persists and refreshes the original tab');
      } finally { phone.remove(); }
      STATE.chart.dispatchAction({type:'dataZoom',start:0,end:100});
      status.click();
      await waitFor(()=>!panel.hidden && ChanDraw.tip(33),'restore full chart after start gestures');
      showChan.click();
      await waitFor(() => panel.hidden && status.hidden && !STATE.draw.chanSelected && !drawPanLocked(),
        'hiding Chan lines closes the inspector and releases pan');
      assert(STATE.draw.visible && !ChanDraw.tip(33) && !ChanDraw.capture().length,
        'only Chan overlays are hidden from the chart and review capture');
      assert(readCfg(CFG_KEY).chanLines === false, 'remember the Chan visibility setting');
      showChan.click();
      await waitFor(() => !status.hidden && ChanDraw.capture()[0]?.start === firstStart && ChanDraw.tip(33),
        'show the existing line and its tooltip again');
      status.click();
      await waitFor(() => !panel.hidden, 'reopen the Chan inspector');
      await checkChanRecovery();
      await checkChanTooltip();
      styleSaves.length = 0;
      button('old').click();
      await waitFor(() => button('old')?.getAttribute('aria-pressed') === 'true', 'change rule on one line');
      button('compare').click();
      await waitFor(() => panel.textContent.includes('仅当前'), 'compare confirmed pen rules');
      place(9, 'touch');
      await waitFor(() => lines()?.options.length === 2 && lines().value === '1' && saves.length >= 3,
        'touch creates and saves an independent second line');
      assert(button('new').getAttribute('aria-pressed') === 'true' && lines().options[1].text.includes(secondStart),
        'each new line starts with its own rule');
      // 行情完全不变时，手画框的增删、移动、类型切换和撤销仍要让两条线独立重选参照。
      const reference=()=>ChanDraw.tip(33);
      const originalRefs=reference();
      assert(originalRefs.includes('对比笔3') && originalRefs.includes('对比笔2'), 'independent prior pens on both lines');
      STATE.draw.draft={tool:'rect',pts:[{idx:18,price:10.1},{idx:24,price:15.9}]};
      finalizeDraft();
      const pivot=getSelected();
      const manualRefs=()=>reference().includes('对比笔1') && reference().includes('无参照') &&
        reference().match(/跳过手动中枢/g)?.length===2;
      await waitFor(manualRefs, 'manual center changes frozen and live references without a price update');
      assert(ChanDraw.pivotMembers(pivot.id).map(x=>x.pens.join()).join()==='3,2',
        'center tooltip lists the correct pen numbers on each line');
      toggleRectKind();
      await waitFor(()=>reference()===originalRefs, 'normal rectangles are ignored');
      const undo=()=>key('z',document,{ctrlKey:true});
      undo();
      await waitFor(manualRefs, 'undo restores the center');
      const P=drawMapper(), handle=Drawings.handlesOf(pivot,P,drawCtx())[1];
      const magnet=STATE.draw.magnet;
      STATE.draw.magnet=false;
      try {
        chartGesture(handle.x,handle.y,'mouse',null,[P.x(19),P.y(10.3)]);
      } finally { STATE.draw.magnet=magnet; }
      await waitFor(()=>reference()===originalRefs,'moving a center changes its membership');
      undo();
      await waitFor(manualRefs,'undo moving the center');
      deleteSelectedDrawing();
      await waitFor(()=>reference()===originalRefs,'deleting a center restores the original references');
      undo();
      await waitFor(manualRefs,'undo deletion restores both manual references');
      undo();
      await waitFor(()=>reference()===originalRefs && !status.hidden,'remove test center and restore both lines');
      status.click();
      await waitFor(()=>!panel.hidden && lines()?.options.length===2,'return to Chan after editing a center');
      const layers = () => panel.querySelector('[data-detail="layers"]');
      const pressed = name => button(name)?.getAttribute('aria-pressed') === 'true';
      select(0);
      await waitFor(() => lines().value === '0', 'choose frozen daily line');
      layers().open = true;
      assert(pressed('scope-global'), 'the panel opens on account preferences');
      assert(!pressed('layer-fractals') && !pressed('layer-turns') &&
        ChanDraw.capture().every(line=>!line.show.fractals && !line.show.turns),
        'fractals and MACD turns start hidden in the panel and replay snapshot');
      button('layer-fractals').click();
      await waitFor(() => pressed('layer-fractals'), 'enable fractals explicitly');
      button('layer-turns').click();
      await waitFor(() => pressed('layer-turns'), 'enable MACD turns explicitly');
      button('scope-local').click();
      await waitFor(() => pressed('scope-local'), 'edit only the first line');
      button('width').click();
      await waitFor(() => pressed('width') && button('follow-width'), 'override width');
      button('pin-fractals').click();
      await waitFor(() => button('follow-fractals'), 'pin even when global and local are equal');
      layers().open = false;
      await waitFor(() => pressed('scope-global'), 'closing the style panel restores global scope');
      layers().open = true;
      button('layer-fractals').click();
      await waitFor(() => !pressed('layer-fractals'), 'turn off fractals globally');
      button('color-2').click();
      await waitFor(() => styleSaves.length >= 4 && saves.length >= 5, 'save global and independent overrides');
      const [first,second] = ChanDraw.capture();
      assert(first.show.fractals && !second.show.fractals && first.width === 2 && second.width === 1 &&
        first.color === ChanLines.colors[2] && second.color === first.color, 'global edits respect per-line overrides');
      switchPeriod('1w');
      await waitFor(() => reads.some(r => r.period === '1w') && STATE.klineData.period === '1w', 'weekly Chan scope');
      assert(panel.hidden && status.hidden && !ChanDraw.capture().length, 'no daily lines on a weekly chart');
      assert(reads.find(r => r.period === '1w').style.preferences.fractals === false,
        'account preferences are present even with no weekly lines');
      switchPeriod('1d');
      await waitFor(() => reads.filter(r => r.period === '1d').at(-1)?.lines.length === 2
        && STATE.klineData.period === '1d' && !STATE._foregroundLoading, 'persist both lines across period changes');
      const restoredLines = reads.filter(r=>r.period==='1d').at(-1).lines;
      assert(Object.values(restoredLines[0].boxes)[0].color==='#ad5bd4' && !restoredLines[1].boxes,
        'box settings survive reload, rule changes and freezing without leaking to the new line');
      if (!STATE.draw.enabled) toggleDrawMode();
      await waitFor(() => !status.hidden, 'manage saved lines');
      status.click();
      await waitFor(() => !panel.hidden && lines()?.value === '0', 'previous selection restored on return');
      assert(pressed('scope-global') && !pressed('layer-fractals') && pressed('layer-turns') && pressed('color-2'),
        'global preferences survive switching periods');
      layers().open = true;
      button('scope-local').click();
      await waitFor(() => pressed('scope-local') && pressed('layer-fractals') && pressed('width'),
        'frozen line overrides survive switching periods');
      button('follow-fractals').click();
      await waitFor(() => !pressed('layer-fractals') && pressed('width') && !button('follow-fractals'),
        'restore only one field while retaining the other override');
      const changeAdjust = async (basis,checkPending=false) => {
        onAdjustChange(basis);
        if (checkPending) {
          const count=STATE.draw.undo.length;
          key('z', document, {ctrlKey:true});
          assert(count && STATE.draw.undo.length===count, 'do not undo stale chart data during an adjustment request');
        }
        await waitFor(() => !STATE._foregroundLoading && STATE.klineData.meta.adjust === basis &&
          STATE.draw.enabled && drawMapper(), 'switch to ' + basis + ' with drawings loaded');
        _renderDrawingsNow();
      };
      await changeAdjust('none');
      const pending = STATE.draw.undo.length;
      key('z', document, {ctrlKey:true});
      assert(pending && STATE.draw.undo.length === pending && !ChanDraw.capture().length,
        'a hidden per-line style change remains undoable only in its original adjustment');
      place(12,'mouse');
      await waitFor(() => ChanDraw.capture().length === 1 && saves.at(-1)?.count === 3,
        'save another adjustment without replacing either existing line');
      await changeAdjust('hfq',true);
      key('z', document, {ctrlKey:true});
      assert(STATE.draw.undo.length === pending+1 && !ChanDraw.capture().length,
        'Ctrl+Z on an empty adjustment must leave the invisible creation and style edit intact');
      await changeAdjust('forward');
      key('z', document, {ctrlKey:true});
      await waitFor(() => !status.hidden && ChanDraw.capture()[0].show.fractals,
        'undo restores the pinned option, not account preferences');
      await changeAdjust('none');
      assert(ChanDraw.capture().length === 1 && ChanDraw.capture()[0].start === day(12),
        'undoing a forward style cannot erase the newer unadjusted line');
      key('z', document, {ctrlKey:true});
      await waitFor(() => !ChanDraw.capture().length && saves.at(-1)?.count === 2,
        'undo the unadjusted creation independently');
      const stored = await (await originalFetch('/api/chan-lines?symbol=' + symbol + '&period=1d')).json();
      assert(stored.lines.length === 2 && stored.lines.every(l=>l.adjust === 'forward') &&
        stored.lines[0].overrides.fractals && stored.lines[0].overrides.width === 2,
        'server retains both forward lines including the restored override');
      await changeAdjust('forward');
      status.click();
      await waitFor(() => !panel.hidden && lines()?.value === '0', 'restore selected line after undo');
      select(1);
      await waitFor(() => lines().value === '1', 'return to latest line');
      const bars = STATE.klineData.klines, newDay = '2026-08-03';
      STATE.klineData.klines = [...bars, {...bars.at(-1), date:newDay}];
      renderFetchedKline(STATE.klineData);
      await waitFor(() => panel.textContent.includes('跟踪至 ' + newDay), 'latest follows new candle');
      select(0);
      await waitFor(() => panel.textContent.includes('冻结至 ' + frozenAt), 'old line retains its pre-update snapshot');
      assert(button('old').getAttribute('aria-pressed') === 'true', 'old pen choice survives storage');
      select(1);
      await waitFor(() => panel.textContent.includes('跟踪至 ' + newDay), 'selection does not reassign live updates');
      button('delete').click();
      await waitFor(() => !status.hidden && saves.at(-1)?.count === 1, 'delete latest line');
      status.click();
      await waitFor(() => !panel.hidden && lines()?.options.length === 1 && panel.textContent.includes('跟踪至 ' + newDay),
        'previous line catches up after deletion');
      key('z', document, {ctrlKey:true});
      await waitFor(() => !status.hidden && saves.at(-1)?.count === 2, 'undo restores the latest line');
      status.click();
      await waitFor(() => !panel.hidden && lines()?.value === '1', 'restored newest line takes over');
      button('delete').click();
      await waitFor(() => !status.hidden && saves.at(-1)?.count === 1, 'remove restored line');
      status.click();
      await waitFor(() => !panel.hidden && !button('copy-pens').disabled, 'confirmed pens can be copied');
      await checkPenDrill();
      button('copy-pens').click();
      assert(getSelected()?.type === 'poly' && getSelected().points.length >= 3 && ChanDraw.capture().length === 1,
        'copy selects a separately editable ordinary polyline and preserves automatic analysis');
      // 普通折线副本在先，新增缠论线在后。关闭图层不应让 Ctrl+Z 跳过最新操作。
      const copiedId = getSelected().id;
      place(9, 'mouse');
      await waitFor(() => ChanDraw.capture().length === 2 && saves.at(-1)?.count === 2,
        'save a new Chan line after the ordinary polyline');
      showChan.click();
      undo();
      assert(STATE.draw.drawings.some(d => d.id === copiedId), 'undo preserves the earlier ordinary polyline');
      await waitFor(() => !showChan.checked && saves.at(-1)?.count === 1,
        'Ctrl+Z undoes the latest Chan addition while the layer stays hidden');
      showChan.click();
      await waitFor(() => ChanDraw.capture().length === 1 && ChanDraw.capture()[0].start === firstStart,
        'showing the layer again restores only the original Chan line');
      flushPendingSave();
      await Promise.all(pendingDrawingWrites(symbol));
    } finally {
      window.fetch = originalFetch;
      if (STATE.draw.enabled) toggleDrawMode();
    }
  }
  async function checkMacdEllipses() {
    const symbol='600004.SH';
    const panel=document.querySelector('#chart-wrap .me-tools:not(.me-new)');
    const tool=()=>document.querySelector('#draw-palette [data-tool=macdEllipse]').click();
    const snapshot=()=>MacdDraw.snapshot();
    const row=k=>panel.querySelector('[data-side='+k+']');
    function change(el,value) {
      el.value=value;
      el.dispatchEvent(new Event('change',{bubbles:true}));
    }
    const ready=()=>STATE.draw._loadedKey===symbol+':1d'&&STATE.klineData?.symbol===symbol&&
      !STATE._foregroundLoading&&STATE.draw._chanMacd&&drawMapper();
    if (!STATE.draw.enabled) toggleDrawMode();
    try {
      await waitFor(ready,'MACD daily sample');
      const day=i=>STATE.klineData.klines[i].date;
      const y=n=>STATE.chart.convertToPixel({yAxisIndex:STATE.draw._chanMacd},n);
      function circle(first,last,sign=1,type='mouse',afterDown=null) {
        tool();
        assert(STATE.draw.tool==='macdEllipse','statistics tool activates');
        _renderDrawingsNow();
        const P=drawMapper();
        chartGesture(P.x(first),y(sign*.12),type,afterDown,[P.x(last),y(-sign*.12)]);
        _renderDrawingsNow();
      }
      const before=STATE.draw.undo.length;
      circle(34,38,1,'touch',()=>onDrawEscape());
      assert(!snapshot().length&&STATE.draw.undo.length===before,'cancelled touch does not create an ellipse');
      // 选择模式后立即触屏下笔，期间没有机会等待下一帧重绘。
      tool();_renderDrawingsNow();
      change(document.querySelector('.me-new select'),'wave');
      chartGesture(drawMapper().x(36),y(.1),'touch');_renderDrawingsNow();
      assert(snapshot()[0].mode==='wave'&&snapshot()[0].start===day(34)&&snapshot()[0].end===day(38),
        'preselected wave takes effect without a separate redraw');
      drawUndo();_renderDrawingsNow();
      circle(48,34,1,'touch');
      change(panel.querySelector('[data-mode]'),'wave');_renderDrawingsNow();
      assert(snapshot()[0].start===day(46)&&snapshot()[0].end===day(50),'reverse range snaps to the gesture origin');
      drawUndo();drawUndo();_renderDrawingsNow();
      function ellipseHandles() {
        const grid=chartModel().getComponent('grid',STATE.draw._chanMacd).coordinateSystem.getRect();
        const ctx=document.getElementById('draw-overlay').getContext('2d'),arc=ctx.arc,handles=[];
        ctx.arc=function(x,y,r,...args) {
          if (r===4&&x-r>=grid.x&&x+r<=grid.x+grid.width&&y-r>=grid.y&&y+r<=grid.y+grid.height)
            handles.push({x,y});
          arc.call(this,x,y,r,...args);
        };
        try {_renderDrawingsNow();} finally {delete ctx.arc;}
        handles.sort((a,b)=>a.x-b.x);
        assert(handles.length===2&&handles[1].x-handles[0].x>=24-1e-6,
          'MACD range has two separate handles fully inside the pane');
        return handles;
      }
      circle(36,36);
      assert(snapshot().length===1&&snapshot()[0].start===day(36)&&snapshot()[0].end===day(36),
        'a single-bar MACD ellipse initially measures one bar');
      const left=ellipseHandles()[0],P=drawMapper();
      chartGesture(left.x,left.y,'mouse',null,[left.x+P.x(34)-P.x(36),left.y]);
      _renderDrawingsNow();
      assert(snapshot()[0].start===day(34)&&snapshot()[0].end===day(36),
        'dragging the left handle with a mouse extends only the start');
      const right=ellipseHandles()[1];
      chartGesture(right.x,right.y,'touch',null,[right.x+P.x(38)-P.x(36),right.y]);
      _renderDrawingsNow();
      assert(snapshot()[0].start===day(34)&&snapshot()[0].end===day(38),
        'dragging the right handle by touch extends only the end');
      drawUndo();drawUndo();drawUndo();_renderDrawingsNow();
      assert(!snapshot().length&&STATE.draw.undo.length===before,'undo both handle drags and single-bar ellipse');
      circle(34,38);
      assert(snapshot().length===1&&snapshot()[0].start===day(34)&&snapshot()[0].end===day(38),
        'MACD interval snaps to the real first and last bars');
      assert(!panel.hidden&&row('red').textContent.includes('5 根 · 0.9'), 'five complete red columns');
      const a=snapshot()[0].id;
      circle(43,41,-1,'touch');
      assert(snapshot()[1].color==='green'&&row('green').textContent.includes('3 根 · 0.7'),
        'backwards touch crossing zero keeps start direction');
      circle(47,49);
      assert(row('red').textContent.includes('● 背驰')&&row('red').textContent.includes('-22.22%'),
        'auto compares to the last red ellipse, skipping green');
      const c=snapshot()[2].id;
      change(panel.querySelector('[data-ref=red]'),a);
      _renderDrawingsNow();
      assert(snapshot()[2].refs.red===a,'manual reference saved');
      panel.querySelector('[data-shift="2"]').click();
      _renderDrawingsNow();
      assert(snapshot()[2].end===day(50),'fine tune the right endpoint by one actual bar');
      drawUndo();_renderDrawingsNow();
      assert(snapshot()[2].end===day(49),'undo restores anchors');
      chartGesture(drawMapper().x(36),y(.15));
      _renderDrawingsNow();
      assert(MacdDraw.selected()===a,'click selects another ellipse');
      panel.querySelector('[data-remove]').click();
      _renderDrawingsNow();
      chartGesture(drawMapper().x(48),y(.15));
      _renderDrawingsNow();
      assert(MacdDraw.selected()===c&&row('red').textContent.includes('参照失效')&&!row('red').textContent.includes('●'),
        'deleted manual reference does not fall back to an automatic reference');
      drawUndo();_renderDrawingsNow();
      assert(snapshot().length===3&&MacdDraw.tip(48).includes('● 背驰'),'undo deletion restores comparison');
      chartGesture(drawMapper().x(48),y(.15));
      _renderDrawingsNow();
      change(panel.querySelector('[data-mode]'),'both');
      _renderDrawingsNow();
      assert(!row('green').hidden&&row('green').textContent.includes('无绿柱'),'empty side is not 100% divergence');
      change(panel.querySelector('[data-mode]'),'wave');
      _renderDrawingsNow();
      assert(snapshot()[2].start===day(46)&&snapshot()[2].end===day(50),'whole red segment is snapped');
      const bars=STATE.klineData.klines,tail=bars.at(-1), old={...tail};
      try {
        tail.partial=true;tail.macd_hist=.1;
        circle(bars.length-1,bars.length-1);
        assert(MacdDraw.tip(bars.length-1).includes('○ 背驰'),'forming bar is a candidate');
        tail.macd_hist=2;MacdDraw.quoteChanged();
        await waitFor(()=>!MacdDraw.tip(bars.length-1).includes('背驰'),'retract on larger area');
        tail.macd_hist=.1;tail.partial=false;MacdDraw.quoteChanged();
        await waitFor(()=>MacdDraw.tip(bars.length-1).includes('● 背驰'),'confirm on close');
        drawUndo();
      } finally {bars[bars.length-1]=old;}
      toggleDrawMode();
      assert(panel.hidden,'leaving edit mode closes ellipse details');
      const meta=STATE.klineData.meta;
      meta.adjust='none';_renderDrawingsNow();
      assert(snapshot().length===0&&!MacdDraw.tip(48),'other adjustment hides the group and its tooltip');
      assert(!MacdDraw.canUndo(STATE.draw.undo.at(-1)),'hidden adjustment cannot be undone accidentally');
      meta.adjust='forward';_renderDrawingsNow();
      assert(snapshot().length===3,'return from other adjustment restores the group');
      switchPeriod('1w');switchPeriod('1d');
      await waitFor(()=>ready()&&snapshot().length===3,'ellipse snapshot after a period round trip');
      assert(snapshot()[2].id===c&&snapshot()[2].mode==='wave'&&snapshot()[2].refs.red===a,
        'mode, id and manual binding survive server round trip');
      const saved=await fetch('/api/macd-ellipses?symbol='+symbol+'&period=1d').then(r=>r.json());
      assert(saved.items.length===3&&saved.items[2].refs.red===a,'persisted SQLite snapshot');
    } finally {
      if (STATE.draw.enabled) toggleDrawMode();
    }
  }
  async function editSavedPolyline() {
    const symbol = '600002.SH';
    switchChart(symbol);
    await waitFor(() => hasLine('saved-poly') && STATE.klineData?.symbol === symbol && drawMapper(), 'loaded polyline');
    checkPeriodOrder(document);
    assert(fullHistoryButtonFits(document), 'desktop full history button fits');
    toggleDrawMode();
    await waitFor(() => drawMapper() && STATE.draw._input, 'drawing input');
    const drawing = STATE.draw.drawings[0], original = JSON.stringify(drawing.points);
    const dom = STATE.chart.getDom(), target = STATE.chart.getZr().painter.getViewportRoot();
    const menu = document.getElementById('dm-poly-continue');
    const canvas = document.getElementById('draw-overlay').getContext('2d');
    const coords = (idx, price) => {
      const P = drawMapper(), box = dom.getBoundingClientRect();
      return { clientX: box.left + P.x(idx), clientY: box.top + P.y(price) };
    };
    // Synthetic pointers can't acquire native capture. Route them through the real capture adapter.
    dom.setPointerCapture = () => {};
    function pointer(type, pos, pointerType = 'mouse') {
      target.dispatchEvent(new PointerEvent(type, { ...pos, bubbles: true, button: 0, isPrimary: true,
        pointerType, pointerId: pointerType === 'mouse' ? 1 : 2 }));
    }
    function clickPoint(idx, price) {
      const pos = coords(idx, price);
      pointer('pointerdown', pos);
      pointer('pointerup', pos);
    }
    async function mouse(events) {
      const result = await fetch('/browser-mouse', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(events) });
      assert(result.ok, 'native mouse input');
    }
    function mouseButton(type, pos, clickCount = 1) {
      return { type, x: pos.clientX, y: pos.clientY, button: 'left',
        buttons: type === 'mousePressed' ? 1 : 0, clickCount };
    }
    function mouseClicks(pos, ...counts) {
      return counts.flatMap(count => ['mousePressed', 'mouseReleased'].map(type => mouseButton(type, pos, count)));
    }
    function mouseMove(pos, buttons = 0) {
      return { type: 'mouseMoved', x: pos.clientX, y: pos.clientY, buttons };
    }
    async function mouseDrag(start, end) {
      await mouse([mouseMove(start), mouseButton('mousePressed', start),
        mouseMove(end, 1), mouseButton('mouseReleased', end)]);
    }

    // 固定主图范围时，圆心超出 2px 的上下沿折点仍露出一部分。
    const savedPoints = drawing.points, priorLog = STATE.logScale;
    for (const logScale of [false, true]) {
      STATE.logScale = logScale;
      updateChart(false);
      const P = drawMapper();
      const prices = STATE.klineData.klines;
      assert(P.y(Math.max(...prices.map(b=>b.high))) - P.grid.top >= Drawings.HANDLE_R + 5
        && P.grid.bottom - P.y(Math.min(...prices.map(b=>b.low))) >= Drawings.HANDLE_R + 5,
        'automatic edge room on ' + (logScale ? 'log' : 'linear') + ' scale');
    }
    STATE.logScale = priorLog;
    updateChart(false);
    const edgeMap = drawMapper();
    for (const side of ['top', 'bottom']) {
      const edge = edgeMap.grid[side], inward = side === 'top' ? 1 : -1;
      for (const index of [0, 1, 2]) {
        drawing.points = savedPoints.map((pt, i) =>
          i === index ? { ...pt, p: edgeMap.priceAt(edge - inward * 2) } : pt);
        const before = JSON.stringify(drawing.points);
        const idx = Drawings.polyAnchorIdx(drawing.points[index], drawCtx());
        const pos = coords(idx, edgeMap.priceAt(edge + inward * 2));
        for (const kind of ['mouse', 'pen', 'touch']) {
          selectDrawing(null);
          pointer('pointerdown', pos, kind);
          pointer('pointerup', pos, kind);
          assert(STATE.draw.selectedPoint === index && JSON.stringify(drawing.points) === before,
            kind + ' must select original ' + side + ' handle ' + index + ' without moving it');
          positionDrawMenu();
          menu.click();
          assert(STATE.draw.draft?.fromStart === (index === 0), 'continue at the selected end');
          cancelDraft();
        }
        pointer('pointerdown', pos);
        const destination = coords(idx, edgeMap.priceAt(edge + inward * 22));
        pointer('pointermove', destination);
        assert(STATE.draw.drag?.ptIdx === index && drawing.points[index].p !== JSON.parse(before)[index].p,
          'drag the partial handle into the grid');
        pointer('pointercancel', destination);
        assert(JSON.stringify(drawing.points) === before, 'cancelling restores the exact original anchor');
        selectDrawing(null);
        const outside = coords(idx, edgeMap.priceAt(edge - inward * 3));
        pointer('pointerdown', outside, 'touch');
        pointer('pointerup', outside, 'touch');
        assert(!STATE.draw.selectedId && !STATE.draw.drag, 'never capture outside the main grid');
      }
    }
    drawing.points = savedPoints;

    function extremeLabels() {
      const labels = [], originalFill = canvas.fillText;
      canvas.fillText = function(text, x, y) {
        if (/^[高低] [\d.]+$/.test(text)) labels.push({text, x, y, color: this.fillStyle});
        originalFill.call(this, text, x, y);
      };
      try { _renderDrawingsNow(); } finally { delete canvas.fillText; }
      return labels;
    }
    const initialMagnet = STATE.draw.magnet, initialUndo = STATE.draw.undo.length;
    setDrawTool('poly');
    STATE.draw.magnet = false;
    // 直接读取实际画线层，不主动调用重绘。否则会把上一帧残留的标记擦掉，掩盖问题。
    const painted = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    function barCaps(idx, color = C().up) {
      const P = drawMapper(), bar = drawCtx().bars[idx], dpr = window.devicePixelRatio || 1;
      const x = Math.round(P.x(idx) * dpr);
      // 第 7 根旁还有一条已保存的蓝色折线。只认提示色，避免把原线当成残留。
      const rgb = color.match(/[0-9a-f]{2}/gi).map(c => parseInt(c, 16));
      return [P.y(bar.high) - 4, P.y(bar.low) + 4].map(y => {
        const data = canvas.getImageData(x - 1, Math.round(y * dpr) - 1, 3, 3).data;
        return data.some((value, i) => i % 4 === 3 && value > 120
          && rgb.every((channel, k) => Math.abs(data[i - 3 + k] - channel) <= 2));
      });
    }
    // 一次原生输入序列覆盖松手后紧接的 mousemove，不能绕过 draw-input 去重。
    await painted();
    delete dom.setPointerCapture;
    const start = coords(2, 9.4), peak = coords(7, 10.55);
    await mouse([mouseMove(start), ...mouseClicks(start, 1), mouseMove(peak)]);
    await painted();
    assert(STATE.draw.draft?.pts.length === 1 && barCaps(7).every(Boolean),
      'quick hover after release highlights the high bar without another move');
    await mouse(mouseClicks(peak, 1));
    await painted();
    assert(STATE.draw.draft?.pts.length === 2 && !barCaps(7).some(Boolean), 'placing the node removes both caps');
    await mouse([mouseMove(coords(8, 9.55))]);
    await painted();
    assert(barCaps(8, C().down).every(Boolean) && !barCaps(7).some(Boolean), 'only the current low bar is highlighted');
    key('Escape');
    await painted();
    assert(!barCaps(8, C().down).some(Boolean), 'undoing the last draft node leaves no highlight');
    key('Escape');
    dom.setPointerCapture = () => {};
    clickPoint(2, 9.4);
    assert(!extremeLabels().length, 'first point alone has no hint');
    const hover = (i, p) => onDrawMouseMove({offsetX: drawMapper().x(i), offsetY: drawMapper().y(p)});
    hover(5, 10.55);
    await painted();
    assert(barCaps(1).every(Boolean) && !barCaps(5).some(Boolean),
      'mark the actual high four candles away, not the bar under the pointer');
    hover(7, 10.55);
    await painted();
    assert(!barCaps(1).some(Boolean) && barCaps(7).every(Boolean), 'changing candidate removes the previous mark');
    const highs = extremeLabels();
    assert(highs.length === 1 && highs[0].text === '高 10.2' && highs[0].y < drawMapper().y(10.2),
      'one nearby high above the wick: ' + JSON.stringify(highs));
    assert(Math.abs(STATE.draw._pointer.price - 10.55) < 1e-6, 'hint leaves pointer price unchanged');
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 3, endValue: 12 });
    const padded = drawMapper();
    assert(padded.y(10.2) - padded.grid.top >= Drawings.HANDLE_R + 5
      && padded.grid.bottom - padded.y(9.8) >= Drawings.HANDLE_R + 5,
      'automatic price axis reserves the selected handle radius on zoom');
    STATE.chart.setOption({ yAxis: [{ max: 10.2 }] });
    assert(!extremeLabels().length && drawMapper().y(10.2) <= drawMapper().grid.top + 1,
      'hide a label when a fixed axis puts its wick at the top edge');
    STATE.chart.setOption({ yAxis: [{ max: null }] });
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 0, endValue: 12 });
    const zoomed = extremeLabels();
    assert(zoomed.length === 1 && zoomed[0].text === highs[0].text && zoomed[0].x !== highs[0].x,
      'zoom reprojects hint without changing the underlying price ' + JSON.stringify(zoomed));
    STATE.chart.dispatchAction({ type: 'dataZoom', start: 0, end: 100 });
    onDrawMouseMove({offsetX: -1, offsetY: -1});
    await painted();
    assert(!barCaps(7).some(Boolean), 'leaving the grid clears the highlight');
    assert(!extremeLabels().length, 'leaving grid hides label while draft remains');
    STATE.draw.magnet = true;
    hover(7, 10.2);
    assert(extremeLabels()[0]?.text === '高 10.2' && STATE.draw._pointer.price === 10.2,
      'snapped point keeps hint clear of handle');
    const snappedTouch = coords(7, 10.2);
    pointer('pointerdown', snappedTouch, 'touch');
    const touchedHigh = extremeLabels()[0];
    const touchY = drawMapper().y(10.2);
    assert(touchedHigh?.text === '高 10.2' && touchedHigh.y - 8 > touchY - 40 && touchedHigh.y + 8 < touchY - 14,
      'high label fits between touch readout and handle');
    pointer('pointercancel', snappedTouch, 'touch');
    await painted();
    assert(!barCaps(6).some(Boolean), 'touch cancellation clears the snapped bar');
    assert(!extremeLabels().length, 'touch cancel clears the label');
    hover(7, 10.2);
    await painted();
    assert(barCaps(6)[1], 'the far cap remains visible when a snapped handle overlaps the high');
    const hideTool = document.querySelector('[data-act="hide"]');
    hideTool.click();
    await painted();
    hideTool.click();
    await painted();
    assert(!barCaps(6).some(Boolean) && !activePolyExtreme(STATE.draw, drawCtx()),
      'showing the layer again does not revive the previous highlight');
    hover(7, 10.2);
    await painted();
    assert(barCaps(6)[1], 'next move resumes the preview');
    key('Escape');
    await painted();
    assert(!barCaps(6).some(Boolean), 'Escape clears the highlight');
    assert(!extremeLabels().length && !STATE.draw.draft, 'cancelled preview clears label');
    setDrawTool('select');
    selectDrawing(drawing.id);
    pointer('pointerdown', coords(5, 10.6));
    pointer('pointermove', coords(6, 10.5));
    assert(activePolyExtreme(STATE.draw, drawCtx())?.kind === 'high', 'drag middle peak');
    pointer('pointermove', coords(6, 9.45));
    assert(!extremeLabels().length, 'middle point between neighbors has no hint');
    pointer('pointercancel', coords(6, 9.45));
    selectDrawing(null);
    STATE.draw.magnet = initialMagnet;
    assert(STATE.draw.undo.length === initialUndo && JSON.stringify(drawing.points) === original
      && !drawingWrites.has(symbol + ':1d'), 'preview does not write or add undo steps');

    clickPoint(3, 9.8);
    assert(STATE.draw.selectedId === drawing.id && STATE.draw.selectedPoint === null, 'select line body');
    const headContinuation = document.getElementById('dm-poly-head');
    for (const button of [headContinuation, menu]) {
      positionDrawMenu();
      assert(!headContinuation.hidden && !headContinuation.disabled && !menu.disabled,
        'the line body offers both directions');
      button.click();
      assert(STATE.draw.draft?.fromStart === (button === headContinuation) && headContinuation.hidden,
        'continue from either end without hitting a handle');
      cancelDraft();
      clickPoint(3, 9.8);
    }
    key('Delete');
    assert(JSON.stringify(drawing.points) === original && hasLine(drawing.id), 'body Delete must keep polyline');

    const insert = document.getElementById('dm-poly-insert');
    assert(!insert.hidden && !insert.disabled, 'selected segment offers insertion');
    insert.click();
    const midway = drawing.points[1];
    assert(drawing.points.length === 4 && midway.t === '2026-10-04' && midway.subBar === 0.5
      && Math.abs(midway.p - 10) < 1e-8 && STATE.draw.selectedPoint === 1 && !STATE.draw.selectedSegment,
      'insert and select a fractional midpoint');
    assert(insert.hidden, 'point selection hides the segment insertion button');
    flushPendingSave();
    await waitFor(() => !drawingWrites.has(symbol + ':1d'), 'saved midpoint');
    const saved = await fetch('/api/drawings?symbol=' + symbol + '&period=1d', { cache: 'no-store' });
    const restored = Drawings.normalize((await saved.json()).drawings[0]);
    assert(restored.points[1].subBar === 0.5 && Drawings.polyAnchorIdx(restored.points[1], drawCtx()) === 3.5,
      'stored midpoint reloads at the same between-candle position');
    const magnet = STATE.draw.magnet;
    STATE.draw.magnet = false;
    pointer('pointerdown', coords(3.5, 10));
    pointer('pointermove', coords(3.75, 10.15));
    pointer('pointerup', coords(3.75, 10.15));
    STATE.draw.magnet = magnet;
    const dragged = Drawings.polyAnchorIdx(drawing.points[1], drawCtx());
    assert(Math.abs(drawMapper().x(dragged) - drawMapper().x(3.75)) <= 1,
      'drag an inserted point between candles to within one CSS pixel');
    key('z', document, { ctrlKey: true });
    clickPoint(3.5, 10);
    key('Delete');
    assert(JSON.stringify(drawing.points) === original, 'Delete removes the inserted node');
    key('z', document, { ctrlKey: true });
    key('z', document, { ctrlKey: true });
    assert(JSON.stringify(drawing.points) === original, 'undo restores the line before insertion');

    const boxCtx = drawCtx();
    const anchor = (i, p) => Drawings.pointFromIdx(i, p, boxCtx.dateMap, boxCtx.n);
    const forecastLine = Drawings.createDrawing('poly', [anchor(boxCtx.n - 4, 9.4), anchor(boxCtx.n, 10.6)]);
    STATE.draw.drawings = [forecastLine];
    const data = STATE.klineData, segmentMore = data.segment_more;
    data.segment_more = { after: true };
    clickPoint(boxCtx.n - 2, 10);
    assert(!insert.hidden && insert.disabled && insert.title.includes('右侧行情'),
      'the predicted endpoint needs the latest K line before midpoint insertion');
    insertPolyPoint();
    assert(forecastLine.points.length === 2, 'an insertion command cannot bypass the incomplete-history guard');
    data.segment_more = segmentMore;
    positionDrawMenu();
    assert(!insert.disabled, 'midpoint insertion is available once the latest K line is known');
    selectDrawing(null);

    const note = Drawings.createDrawing('text', [anchor(4, 9.7)], { text: 'box' });
    const partial = Drawings.createDrawing('rect', [anchor(7, 10.7), anchor(10, 9.5)]);
    STATE.draw.drawings = [drawing, partial, note];
    const boxTool = document.querySelector('[data-tool="box"]');
    const boxMenu = document.getElementById('draw-box-menu');
    const upper = coords(1.4, 10.95), lower = coords(8.6, 9.15);
    const dragBox = (type, start, end) => {
      pointer('pointerdown', start, type);
      pointer('pointermove', end, type);
      pointer('pointerup', end, type);
    };
    boxTool.click();
    assert(!drawPanLocked() && !STATE.draw.selectedId, 'box tool leaves chart-wide pan enabled');
    dragBox('touch', lower, upper);
    assert(!boxMenu.hidden && STATE.draw.boxSelected?.has(drawing.id) && STATE.draw.boxSelected?.has(note.id)
      && !STATE.draw.boxSelected?.has(partial.id) && document.getElementById('draw-box-count').textContent.includes('2'),
      'reverse touch drag selects both fully enclosed drawings');
    key('Escape');
    assert(boxMenu.hidden && STATE.draw.tool === 'box', 'Escape clears the group');
    pointer('pointerdown', upper, 'touch');
    pointer('pointermove', lower, 'touch');
    pointer('pointercancel', lower, 'touch');
    assert(!STATE.draw.boxDrag && boxMenu.hidden, 'cancelled touch drag publishes no selection');

    // Commit pending chart paints before using viewport coordinates for native hit testing.
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const nativeStart = coords(8.6, 9.15), nativeEnd = coords(1.4, 10.95);
    const hit = document.elementFromPoint(nativeStart.clientX, nativeStart.clientY);
    assert(dom.contains(hit), `native mouse box start hits ${hit?.id || hit?.tagName}`);
    delete dom.setPointerCapture;
    await mouse([mouseMove(nativeStart), mouseButton('mousePressed', nativeStart), { waitFor: 'boxPressed' },
      mouseMove(nativeEnd, 1), { waitFor: 'boxMoved' }, mouseButton('mouseReleased', nativeEnd)]);
    await waitFor(() => !STATE.draw.boxDrag, 'native mouse box release');
    dom.setPointerCapture = () => {};
    const selected = STATE.draw.boxSelected;
    assert(!boxMenu.hidden && selected?.size === 2 && selected.has(drawing.id) && selected.has(note.id),
      `native mouse box selection: ${STATE.draw.drawings.filter(d => selected?.has(d.id)).map(d => d.type).join(', ') || 'empty'}`);
    document.getElementById('draw-box-delete').click();
    assert(STATE.draw.drawings.length === 1 && STATE.draw.drawings[0] === partial && boxMenu.hidden,
      'batch deletion keeps a partially enclosed rectangle');
    key('z', document, { ctrlKey: true });
    assert(STATE.draw.drawings.map(d => d.id).join() === [drawing.id, partial.id, note.id].join(),
      'one undo restores original order');
    dragBox('mouse', upper, lower);
    key('Backspace');
    assert(STATE.draw.drawings.length === 1 && STATE.draw.drawings[0] === partial, 'Backspace deletes the group');
    key('z', document, { ctrlKey: true });

    const missing = { t: '2026-09-30', p: 9.4 };
    const historyPolyline = Drawings.createDrawing('poly', [missing, ...drawing.points]);
    const outsideVertex = Drawings.createDrawing('poly', [anchor(10, 10), missing, ...drawing.points]);
    STATE.draw.drawings = [historyPolyline, outsideVertex, partial];
    dragBox('mouse', upper, lower);
    assert(!boxMenu.hidden && STATE.draw.boxSelected?.size === 1 && STATE.draw.boxSelected.has(historyPolyline.id),
      'an unloaded anchor allows selection only when every positioned vertex is enclosed');
    key('Delete');
    assert(STATE.draw.drawings.length === 2 && STATE.draw.drawings[0] === outsideVertex
      && STATE.draw.drawings[1] === partial, 'group deletion keeps the polyline with a known outside vertex');
    key('z', document, { ctrlKey: true });
    assert(STATE.draw.drawings[0] === historyPolyline, 'undo restores the full polyline with its older anchor');

    STATE.draw.drawings = [drawing];
    const zoom = () => chartModel().getComponent('dataZoom', 0).option;
    const { startValue, endValue } = zoom();
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 2, endValue: 11 });
    const [mainGrid, subGrid] = STATE._gridRects;
    const chartBox = dom.getBoundingClientRect();
    const posIn = (grid, fraction, y) => ({ clientX: chartBox.left + grid.left + (grid.right - grid.left) * fraction,
      clientY: chartBox.top + grid.top + (grid.bottom - grid.top) * y });
    assert(chartModel().getComponent('dataZoom', 1).option.show, 'the zoom slider stays visible in box mode');
    delete dom.setPointerCapture;
    await mouseDrag(posIn(mainGrid, 0.7, 0.3), posIn(mainGrid, 0.45, 0.6));
    assert(zoom().startValue === 2, 'dragging the main grid in box mode does not pan');
    await mouseDrag(posIn(subGrid, 0.7, 0.5), posIn(subGrid, 0.45, 0.5));
    await waitFor(() => zoom().startValue > 2, 'native subchart drag pans in box mode');
    dom.setPointerCapture = () => {};
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue, endValue });
    key('Escape');
    assert(STATE.draw.tool === 'select' && !drawPanLocked(), 'Escape from an empty box tool restores ordinary panning');

    clickPoint(5, 10.6);
    assert(STATE.draw.selectedPoint === 1 && JSON.stringify(drawing.points) === original, 'node selection moves no points');
    const arcs = [], arc = canvas.arc;
    canvas.arc = function(x, y, r, ...args) { arcs.push(r); arc.call(this, x, y, r, ...args); };
    _renderDrawingsNow();
    delete canvas.arc;
    assert(arcs.includes(Drawings.HANDLE_R + 5), 'highlight selected node');
    key('Delete');
    const geom = Drawings.geom(drawing, drawMapper(), drawCtx());
    assert(drawing.points.length === 2 && geom.segments.length === 1 && geom.handles[1]?.x === drawMapper().x(8),
      'delete middle node and reconnect');
    clickPoint(2, 9.4);
    key('Backspace');
    assert(drawing.points.length === 2 && document.getElementById('toast-box').textContent.includes('两个节点'), 'two-point minimum');
    key('z', document, { ctrlKey: true });
    assert(JSON.stringify(drawing.points) === original, 'undo node deletion');

    clickPoint(5, 10.6);
    positionDrawMenu();
    assert(STATE.draw.selectedPoint === 1 && menu.title.includes('尾点'), 'middle node uses tail continuation');
    const tail = drawing.points.at(-1), tailDate = tail.t;
    tail.t = '2026-09-30';
    positionDrawMenu();
    assert(menu.disabled, 'continuation waits for missing history');
    tail.t = tailDate;
    positionDrawMenu();
    assert(!menu.disabled, 'continuation available when tail resolves');

    menu.click();
    clickPoint(10, 10.5);
    const touch = coords(12, 9.6);
    pointer('pointerdown', touch, 'touch');
    assert(STATE.draw.draft.pts.length === 1, 'touch places on release');
    assert(activePolyExtreme(STATE.draw, drawCtx())?.kind === 'low', 'touch continuation finds nearby low');
    pointer('pointerup', touch, 'touch');
    assert(!activePolyExtreme(STATE.draw, drawCtx()) && !extremeLabels().length, 'touch release clears hint');
    assert(STATE.draw.draft.pts.length === 2 && JSON.stringify(drawing.points) === original, 'continue stages points');
    const staged = JSON.stringify(STATE.draw.draft.pts);
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 10, endValue: 14 });
    _renderDrawingsNow();
    assert(!Drawings.geom(drawing, drawMapper(), drawCtx()).segments.length, 'original line is offscreen');
    const extended = { ...drawing, points: drawing.points.concat(JSON.parse(staged)) };
    assert(Drawings.geom(extended, drawMapper(), drawCtx()).segments.length, 'staged line is still visible');
    assert(STATE.draw.selectedId === drawing.id && JSON.stringify(STATE.draw.draft?.pts) === staged
      && menu.textContent === '完成', 'zoom preserves the visible continuation');
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 14, endValue: 18 });
    _renderDrawingsNow();
    assert(!Drawings.geom(extended, drawMapper(), drawCtx()).segments.length, 'entire staged line is offscreen');
    assert(JSON.stringify(STATE.draw.draft?.pts) === staged && menu.getClientRects().length,
      'zoom preserves the offscreen continuation and finish button');
    STATE.chart.dispatchAction({ type: 'dataZoom', start: 0, end: 100 });
    _renderDrawingsNow();
    key('Escape');
    assert(STATE.draw.draft.pts.length === 1, 'Escape removes latest staged point');
    key('Enter');
    assert(drawing.points.length === 4 && !STATE.draw.draft, 'Enter commits continuation');
    key('z', document, { ctrlKey: true });
    assert(JSON.stringify(drawing.points) === original, 'undo entire continuation');

    // Native Chromium input exercises real pointer capture and dblclick delivery.
    delete dom.setPointerCapture;
    menu.click();
    await mouse([...mouseClicks(coords(10, 10.5), 1), ...mouseClicks(coords(12, 9.6), 1, 2)]);
    assert(drawing.points.length === 5 && !STATE.draw.draft, 'double click commits without duplicating last point');
    menu.click();
    await mouse(mouseClicks(coords(13, 10.4), 1));
    menu.click();
    assert(drawing.points.length === 6 && !STATE.draw.draft, 'finish button commits continuation');
    const appendedTail = coords(13, drawing.points.at(-1).p);
    const undoCount = STATE.draw.undo.length;
    await mouse([mouseButton('mousePressed', appendedTail)]);
    assert(STATE.draw.drag?.ptIdx === 5, 'appended tail is being dragged');
    key('z', document, { ctrlKey: true });
    await mouse([mouseButton('mouseReleased', appendedTail)]);
    assert(drawing.points.length === 5 && hasLine(drawing.id) && !STATE.draw.drag
      && STATE.draw.selectedId === drawing.id && STATE.draw.undo.length === undoCount - 1,
      'releasing a captured pointer cannot restore the undone tail');
    document.getElementById('dm-delete').click();
    assert(!hasLine(drawing.id), 'menu deletes the whole line');
    key('z', document, { ctrlKey: true });
    assert(drawing.points.length === 5 && hasLine(drawing.id), 'whole-line deletion can be undone');
    await mouse(mouseClicks(coords(2, 9.4), 1));
    menu.click();
    await mouse(mouseClicks(coords(13, 10.4), 1));
    const visibility = document.querySelector('[data-act="hide"]');
    visibility.click();
    assert(!STATE.draw.draft && !STATE.draw.selectedId && drawing.points.length === 5, 'hide discards pending continuation');
    visibility.click();

    const toggle = document.querySelector('[data-act="polyNumbers"]');
    assert(toggle.getAttribute('aria-pressed') === 'true', 'segment numbers default on');
    const digits = new Map(), fillText = canvas.fillText;
    canvas.fillText = function(value, ...args) {
      if (this.textAlign === 'center' && /^\d+$/.test(value)) digits.set(value, args[0]);
      fillText.call(this, value, ...args);
    };
    _renderDrawingsNow();
    assert(digits.has('1') && digits.has('2'), 'original segment numbers visible');
    const forwardDrawings = STATE.draw.drawings;
    try {
      STATE.draw.drawings = [{ ...drawing, points: drawing.points.slice().reverse() }];
      digits.clear();
      _renderDrawingsNow();
      assert(digits.get('1') < digits.get('2'), 'reverse-drawn line places earlier numbers on the left');
      assert(drawingCrossTooltipHtml(3).includes('折线第 1 段'), 'hover uses the earliest segment number');
    } finally {
      STATE.draw.drawings = forwardDrawings;
    }
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 1, endValue: 12 });
    digits.clear();
    _renderDrawingsNow();
    assert(digits.has('2'), 'segment numbers reproject on zoom');
    toggle.click();
    digits.clear();
    _renderDrawingsNow();
    delete canvas.fillText;
    assert(!digits.size, 'segment number toggle affects canvas');

    STATE.chart.dispatchAction({ type: 'dataZoom', start: 0, end: 100 });
    _renderDrawingsNow();
    const beforePrepend = JSON.stringify(drawing.points);
    const head = drawing.points[0], headDate = head.t;
    await mouse(mouseClicks(coords(2, head.p), 1));
    positionDrawMenu();
    assert(STATE.draw.selectedPoint === 0 && menu.title.includes('首点'), 'first node uses head continuation');
    head.t = '2026-09-30';
    positionDrawMenu();
    assert(menu.disabled, 'head continuation waits for its own anchor');
    head.t = headDate;
    const continuedTail = drawing.points.at(-1), continuedTailDate = continuedTail.t;
    continuedTail.t = '2026-09-30';
    positionDrawMenu();
    assert(!menu.disabled, 'head continuation is available with an unloaded tail');
    continuedTail.t = continuedTailDate;
    menu.click();

    const P = drawMapper(), starts = [], moveTo = canvas.moveTo;
    canvas.moveTo = function(x, y) { starts.push([x, y]); moveTo.call(this, x, y); };
    try {
      onDrawMouseMove({ offsetX: P.x(1), offsetY: P.y(10.5) });
      assert(activePolyExtreme(STATE.draw, drawCtx())?.kind === 'high', 'reverse continuation uses head price');
      paintDraft(canvas, P, drawCtx());
    } finally {
      delete canvas.moveTo;
    }
    assert(starts.length === 1 && starts[0][0] === P.x(2) && starts[0][1] === P.y(head.p),
      'first preview segment starts at the head');

    const nearHead = coords(1, 10.5), newHead = coords(0, 9.5);
    await mouse([...mouseClicks(coords(2, head.p), 1), ...mouseClicks(nearHead, 1), ...mouseClicks(newHead, 1)]);
    assert(pointDates(STATE.draw.draft.pts) === '2026-10-02,2026-10-01' && JSON.stringify(drawing.points) === beforePrepend,
      'head continuation ignores duplicate anchor and stages points in click order');
    key('Escape');
    assert(pointDates(STATE.draw.draft.pts) === '2026-10-02', 'Escape removes the most recently added head point');
    key('Enter');
    assert(pointDates(drawing.points) === continuedDates.slice(1).join() && !STATE.draw.draft,
      'Enter prepends the remaining head point');
    clickPoint(1.5, (drawing.points[0].p + drawing.points[1].p) / 2);
    positionDrawMenu();
    const drill = document.getElementById('dm-poly-drill');
    assert(!drill.hidden && STATE.draw.selectedSegment?.segmentIndex === 0, 'select the newly prepended segment');
    key('z', document, { ctrlKey: true });
    assert(JSON.stringify(drawing.points) === beforePrepend, 'undo restores the line before head continuation');
    positionDrawMenu();
    assert(drill.hidden && !STATE.draw.selectedSegment, 'undo clears the obsolete segment selection');

    await mouse(mouseClicks(coords(2, head.p), 1));
    menu.click();
    await mouse([...mouseClicks(nearHead, 1), ...mouseClicks(newHead, 1, 2)]);
    assert(pointDates(drawing.points) === continuedDates.join() && !STATE.draw.draft,
      'double click commits head points in reverse click order without a duplicate');
    toggleDrawMode();

    STATE.klineData.klines.forEach((bar, i) => { bar.macd_hist = i < 6 ? 0.5 : -0.5; });
    STATE.hoveredGrid = 0;
    const tip = document.createElement('div');
    document.body.append(tip);
    for (const theme of ['light', 'dark']) {
      applyTheme(theme);
      tip.innerHTML = STATE.chart.getOption().tooltip[0].formatter([{ dataIndex: 5 }]);
      const row = prefix => [...tip.querySelectorAll('div')].find(el => el.textContent.startsWith(prefix));
      const indicator = getComputedStyle(row('DIF '));
      for (const [prefix, color] of [['MACD 红柱面积', C().up], ['MACD 绿柱面积', C().down]]) {
        const area = row(prefix), computed = getComputedStyle(area);
        assert(computed.fontSize === indicator.fontSize && computed.lineHeight === indicator.lineHeight,
          'compact indicator and detailed MACD rows share a baseline rhythm');
        const probe = document.createElement('span');
        probe.style.color = color;
        tip.append(probe);
        assert(computed.color === getComputedStyle(probe).color, 'MACD area follows histogram color');
      }
    }
    tip.remove();

    checkAccentPixels();
    checkSelectedAccentPixels();
    const ctx = drawCtx(), originalDrawings = STATE.draw.drawings;
    // 第 3、4 段双背离，第 5 段仅 DIF，第 6 段仅面积。
    const accentLine = Drawings.createDrawing('poly', [9.5, 10.4, 9.9, 10.6, 9.4, 10.7, 9.3].map((p, i) =>
      Drawings.pointFromIdx(2 + i * 2, p, ctx.dateMap, ctx.n)));
    const savedMacd = ctx.bars.map(bar => [bar.macd_hist, bar.macd_dif]);
    [3, -2, 5, -4, 1, -1, 1, -2, 0, 4, 0, -1, 0].forEach((hist, i) => { ctx.bars[i + 2].macd_hist = hist; });
    [0.375, -0.321, -0.125, -0.100, -0.2, -0.3].forEach((dif, i) => { ctx.bars[4 + i * 2].macd_dif = dif; });
    const highlights = [], doubleLabels = [];
    const stroke = canvas.stroke, fillLabel = canvas.fillText;
    canvas.stroke = function(...args) {
      const dash = this.getLineDash().join();
      if ((dash && dash !== '6,4') || this.lineWidth > 3) {
        highlights.push({ color: this.strokeStyle, width: this.lineWidth, dash });
      }
      stroke.apply(this, args);
    };
    canvas.fillText = function(label, ...args) {
      if (String(label).endsWith('双')) doubleLabels.push(label);
      fillLabel.call(this, label, ...args);
    };
    try {
      STATE.draw.drawings = [accentLine];
      const luminance = color => drawingColorLuminance(echarts.color.parse(color)) + 0.05;
      const contrast = (a, b) => Math.max(a, b) / Math.min(a, b);
      for (const theme of ['light', 'dark']) {
        applyTheme(theme);
        for (const color of [...Drawings.PALETTE, C().up, C().down]) {
          for (const width of [1, 2]) for (const dash of [false, true]) {
            accentLine.style = { color, width, dash };
            highlights.length = doubleLabels.length = 0;
            _renderDrawingsNow();
            const patterns = dash ? ['3,27', '6,14', '2,2,2,4'] : ['3,25', '6,14', '5,3,5,9'];
            assert(highlights.every(h => patterns.includes(h.dash) && h.width <= 3), 'no wide glow or extra marks');
            patterns.forEach((pattern, index) => {
              const marks = highlights.filter(h => h.dash === pattern);
              assert(Math.max(...marks.map(h => h.width)) === width + index / 2, 'tier width ' + pattern);
              assert(new Set(marks.map(h => h.color)).size === (index === 2 ? 2 : 1), 'direction colors ' + pattern);
            });
            assert(highlights.every(h => contrast(luminance(h.color), luminance(color)) >= 3
              && contrast(luminance(h.color), luminance(C().bg)) >= 2), 'mark contrast ' + theme + ' ' + color);
            assert(doubleLabels.join() === '双,双', 'only doubles have labels with segment numbers off');
          }
        }
      }
      STATE.draw.polyNumbers = true;
      doubleLabels.length = 0;
      _renderDrawingsNow();
      assert(doubleLabels.join() === '3 双,4 双', 'double labels share the segment number slot');
    } finally {
      STATE.draw.polyNumbers = false;
      delete canvas.stroke;
      delete canvas.fillText;
      STATE.draw.drawings = originalDrawings;
      ctx.bars.forEach((bar, i) => { [bar.macd_hist, bar.macd_dif] = savedMacd[i]; });
      redrawDrawings();
    }

    flushPendingSave();
    annualCheck().click();
    await pushPanelConfig();
    await waitFor(() => !drawingWrites.has(symbol + ':1d'), 'saved continuation');
    const frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;left:-1400px;width:390px;height:640px;border:0';
    frame.src = '/?symbol=' + symbol;
    document.body.append(frame);
    await waitFor(() => frame.contentDocument?.documentElement?.dataset.polyReloaded === 'true',
      'reload continued drawing and segment setting');
    const doc = frame.contentDocument, viewport = doc.getElementById('period-viewport');
    checkPeriodOrder(doc);
    frame.style.width = '1280px';
    await waitFor(() => frame.contentWindow.innerWidth === 1280, 'short desktop viewport');
    doc.getElementById('btn-draw').click();
    const palette = doc.getElementById('draw-palette');
    await waitFor(() => palette.scrollHeight > palette.clientHeight && palette.clientHeight > 0, 'scrollable palette');
    palette.scrollTop = palette.scrollHeight;
    const lastTool = [...palette.querySelectorAll('.dp-btn')].at(-1).getBoundingClientRect();
    assert(lastTool.height >= 30 && lastTool.bottom <= palette.getBoundingClientRect().bottom
      && palette.getBoundingClientRect().bottom <= frame.contentWindow.innerHeight, 'short screen reaches last tool');
    doc.getElementById('btn-draw').click();
    frame.style.width = '320px';
    await waitFor(() => fullHistoryButtonFits(doc), 'full history button fits a phone');
    key('4', doc);
    assert(doc.getElementById('btn-full-history').hidden, 'intraday hides the full history action');
    doc.getElementById('period-scroll-right').click();
    await waitFor(() => viewport.scrollLeft > 0, 'narrow period scroller');
    key('6', doc);
    assert(doc.getElementById('btn-5m').classList.contains('active'), '5 minute shortcut');
    key('8', doc);
    assert(doc.getElementById('btn-30m').classList.contains('active'), '30 minute shortcut');
    frame.remove();
    assert(!annualCheck().checked, 'the phone setting leaves the desktop choice intact');
    annualCheck().click();

    // Simulate a second tab saving a newer version while the current tab is still editing.
    const latest = await (await fetch('/api/drawings?symbol=' + symbol + '&period=1d')).json();
    latest.drawings[0].points[0].p += 0.25;
    const newer = await fetch('/api/drawings', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(latest) });
    assert(newer.ok, 'second tab writes a newer revision');
    if (!STATE.draw.enabled) toggleDrawMode();
    selectDrawing('saved-poly');
    document.getElementById('dm-delete').click();
    flushPendingSave();
    await drawingWrites.get(symbol + ':1d');
    const recovery = document.getElementById('btn-draw-reload');
    assert(!STATE.draw.enabled && !STATE.draw._loadedKey && !recovery.hidden,
      'a revision conflict locks editing and exposes recovery');
    document.querySelector('#toast-box .err')?.remove();
    assert(recovery.getBoundingClientRect().width > 0, 'recovery stays visible after the toast disappears');
    recovery.click();
    await waitFor(() => hasLine('saved-poly') && recovery.hidden, 'reload after the revision conflict');
    assert(STATE.draw.drawings[0].points[0].p === latest.drawings[0].points[0].p,
      'reload restores the server copy with the newer edit');
  }
  async function checkPolylineDrill() {
    const symbol = '510300.SH';
    switchChart(symbol);
    await waitFor(() => STATE.symbol === symbol && hasLine('drill-1d'), 'initial drill chart');
    async function changePeriod(period) {
      switchPeriod(period);
      await waitFor(() => STATE.klineData?.period === period && STATE.draw._loadedKey === symbol + ':' + period,
        'drill source ' + period);
      assert((getComputedStyle(annualCheck().parentElement).display !== 'none') === (period === '1d')
        && !!ma250() === (period === '1d'), 'period switch shows the annual MA on daily candles only');
    }
    const menu = document.getElementById('dm-poly-drill');
    const sourceButton = document.getElementById('dm-rect-source');
    const rectangles = () => STATE.draw.drawings.filter(d => d.type === 'rect' && d.rectKind === 'normal');
    const clickChartAt = chartGesture;
    function selectSegment(pointerType, index = 0) {
      const g = Drawings.geom(STATE.draw.drawings[0], drawMapper(), drawCtx());
      assert(g.segmentIndexes.includes(index), 'requested polyline segment is visible');
      const indexInView = g.segmentIndexes.indexOf(index);
      const [x1, y1, x2, y2] = g.segments[indexInView];
      clickChartAt((x1 + x2) / 2, (y1 + y2) / 2, pointerType);
      positionDrawMenu();
      assert(!menu.hidden && menu.textContent.startsWith('第 ' + g.segmentNumbers[indexInView] + ' 段'),
        'selected segment has a numbered drill button');
    }
    function clickDrill(date = '2026-12-02') {
      const now = Date.now;
      Date.now = () => Date.parse(date + 'T10:00:00Z');
      try { menu.click(); } finally { Date.now = now; }
    }
    async function checkDestination(period) {
      await waitFor(() => STATE.period === period && STATE.draw._loadedKey === symbol + ':' + period
        && STATE.klineData.segment_window, 'drill destination ' + period);
      const data = STATE.klineData;
      assert((getComputedStyle(annualCheck().parentElement).display !== 'none') === (period === '1d')
        && !!ma250() === (period === '1d'), 'annual MA only appears on daily candles');
      if (period === '1d') {
        assert(Math.abs(ma250().data[0] - 10.1) < 1e-10, 'historical daily drill uses its warmup closes');
      }
      const dates = data.klines.map(bar => bar.date);
      const first = dates.indexOf(data.segment_window.first), last = dates.indexOf(data.segment_window.last);
      const zoom = chartModel().getComponent('dataZoom', 0).option;
      assert(zoom.startValue <= first && zoom.endValue >= last && zoom.startValue + zoom.endValue === first + last,
        'drill window is centered around the complete segment');
      await fetchData({ silent: true });
      assert(STATE.klineData === data, 'background refresh preserves the centered historical window');
    }

    function pointOnChart(index, verticalFraction) {
      const P = drawMapper();
      clickChartAt(P.x(index), P.grid.top + (P.grid.bottom - P.grid.top) * verticalFraction);
    }

    function checkSegmentInsideRectangles(outer) {
      const P = drawMapper(), ctx = drawCtx();
      const g = Drawings.geom(outer, P, ctx);
      const idx = Math.round(P.idxAt(g.x + g.w / 2));
      const x = P.x(idx), y = g.y + g.h * 0.37;
      const point = (index, py) => Drawings.pointFromIdx(index, P.priceAt(py), ctx.dateMap, ctx.n);
      const poly = Drawings.createDrawing('poly', [point(idx, y - 11), point(idx, y + 11)]);
      const inner = Drawings.createDrawing('rect', [point(idx - 1, y - 36), point(idx + 1, y + 36)],
        { rectKind: 'normal', text: '框内线段测试' });
      const original = STATE.draw.drawings;
      STATE.draw.drawings = [...original, poly, inner];
      try {
        for (const pointerType of ['mouse', 'touch']) {
          clickChartAt(x + 40, y - 27, pointerType);
          assert(STATE.draw.selectedId === inner.id, pointerType + ' can still select the frame away from the line');
          clickChartAt(x, y, pointerType);
          assert(STATE.draw.selectedId === poly.id && STATE.draw.selectedSegment?.segmentNumber === 1
            && !menu.hidden && menu.textContent.includes('5 分钟'), pointerType + ' can drill from a short segment inside both frames');
        }
        clickChartAt(x + 40, y - 27, 'mouse');
        clickChartAt(x, y - 11, 'mouse');
        assert(STATE.draw.selectedId === poly.id && STATE.draw.selectedPoint === 0,
          'a polyline endpoint can be edited through the frame fill');
      } finally {
        selectDrawing(null);
        STATE.draw.drawings = original;
        redrawDrawings();
      }
    }

    function zoomToBars(startValue, endValue) {
      const zoom = chartModel().getComponent('dataZoom', 0);
      STATE.chart.dispatchAction({ type: 'dataZoom', dataZoomId: zoom.id, startValue, endValue });
    }

    async function checkSegmentPaging(period) {
      const data = STATE.klineData;
      const rectCount = rectangles().length;
      for (const side of ['before', 'after']) {
        const bars = data.klines;
        const previousCount = bars.length;
        const start = side === 'before' ? 0 : previousCount - 4;
        const end = start + 3;
        const expectedDates = [bars[start].date, bars[end].date];
        const tool = side === 'before' ? { '1d': 'poly', '30m': 'rect', '5m': 'text' }[period] : null;
        const magnet = STATE.draw.magnet;
        if (tool) {
          STATE.draw.magnet = false;
          setDrawTool(tool);
          pointOnChart(1, 0.42);
          assert(tool === 'text' ? document.getElementById('draw-text-input').style.display === 'block'
            : Math.round(STATE.draw.draft?.pts[0].idx) === 1, period + ' starts draft before paging');
        }
        zoomToBars(start, end);
        await waitFor(() => data.klines.length === previousCount + 1, period + ' loaded ' + side + ' page');
        if (period === '1w' && side === 'after') {
          expectedDates[1] = '2026-10-23';
          assert(data.segment_window.last === '2026-10-23'
            && !data.klines.some(bar => bar.date === '2026-10-22')
            && data.klines.at(-2).close === 10.5, 'right page replaces the advanced weekly bar and moves the window endpoint');
        }
        const { startValue, endValue } = chartModel().getComponent('dataZoom', 0).option;
        assert([data.klines[startValue].date, data.klines[endValue].date].join() === expectedDates.join(),
          period + ' keeps visible dates after ' + side + ' page');
        assert(data.segment_more[side] === false
          && new Set(data.klines.map(bar => bar.date)).size === data.klines.length, 'page ends without duplicates');
        if (tool) {
          const expected = [bars[1].date];
          if (tool === 'text') {
            const field = document.getElementById('draw-text-field');
            field.value = '补页前落点';
            field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', cancelable: true }));
          } else {
            pointOnChart(endValue, 0.68);
            if (tool === 'poly') {
              assert(STATE.draw.draft?.pts.length === 2, 'polyline has both points after prepending history');
              key('Enter');
            }
            expected.push(bars[end].date);
          }
          const drawing = STATE.draw.drawings.at(-1);
          assert(drawing.type === tool && pointDates(drawing.points) === expected.join(),
            period + ' keeps drawing dates when prepending history: expected ' + expected.join()
              + ', got ' + drawing.type + ' ' + pointDates(drawing.points));
          key('z', document, { ctrlKey: true });
          setDrawTool('select');
          STATE.draw.magnet = magnet;
        }
      }
      assert(rectangles().length === rectCount, 'paging does not add more rectangles');
      switchPeriod(period);
    }

    await changePeriod('1w');
    toggleDrawMode();
    selectSegment('mouse');
    clickDrill();
    await waitFor(() => document.getElementById('toast-box').textContent.includes('测试用历史行情失败'), 'drill failure toast');
    assert(STATE.period === '1w' && location.search.includes('period=1w'), 'drill failure preserves chart and URL');

    const normalFetch = window.fetch;
    let release;
    window.fetch = async (url, ...args) => {
      const response = await normalFetch(url, ...args);
      if (String(url).startsWith('/api/kline?') && String(url).includes('source_period=1w')) {
        await new Promise(resolve => { release = resolve; });
      }
      return response;
    };
    try {
      clickDrill();
      await waitFor(() => release, 'held drill response');
      await changePeriod('30m');
      release();
      await pause(50);
      assert(STATE.period === '30m' && !rectangles().length, 'late drill cannot change the active chart');
    } finally {
      window.fetch = normalFetch;
    }

    await changePeriod('1M');
    selectSegment('mouse');
    assert(menu.textContent === '第 1 段 → 周K', 'monthly segments offer a weekly drill');
    document.querySelector('#toast-box .err')?.remove();
    clickDrill('2028-12-02');
    await waitFor(() => document.getElementById('toast-box').textContent.includes('测试用历史行情失败'), 'monthly drill failure toast');
    assert(STATE.period === '1M' && location.search.includes('period=1M'), 'failed weekly history preserves the monthly chart');
    clickDrill('2028-12-02');
    await checkDestination('1w');
    const [weeklyFrame] = rectangles();
    assert(weeklyFrame?.text === '月K 第 1 段', 'auto rectangle uses the monthly label');
    await checkSegmentPaging('1w');

    const weeklyMagnet = STATE.draw.magnet;
    STATE.draw.magnet = false;
    const weeklyCtx = drawCtx(), weeklyMapper = drawMapper();
    selectDrawing(weeklyFrame.id);
    const [weeklyHandle] = Drawings.handlesOf(weeklyFrame, weeklyMapper, weeklyCtx);
    const weeklyPrices = weeklyFrame.points.map(point => point.p);
    // Start slightly off-center to reproduce the same price drift on any display.
    const dragY = weeklyHandle.y + 0.5;
    chartGesture(weeklyHandle.x, dragY, 'mouse', null,
      [weeklyMapper.x(weeklyCtx.dateMap.map['2026-09-25']), dragY]);
    STATE.draw.magnet = weeklyMagnet;
    const weeklyDates = pointDates(weeklyFrame.points);
    assert(weeklyDates === '2026-09-25,2026-10-22', 'move a weekly frame endpoint');
    assert(weeklyFrame.points.every((point, index) => point.p === weeklyPrices[index]),
      'horizontal handle drag preserves exact rectangle prices');
    await changePeriod('1M');
    selectSegment('mouse');
    document.getElementById('dm-delete').click();
    flushPendingSave();
    await drawingWrites.get(symbol + ':1M');
    const weeklyDrawings = async () => (await (await fetch('/api/drawings?symbol=' + symbol + '&period=1w')).json()).drawings;
    const orphanedWeek = (await weeklyDrawings()).find(d => d.id === weeklyFrame.id);
    assert(orphanedWeek?.text === '原月K 第 1 段不存在' && pointDates(orphanedWeek.points) === weeklyDates,
      'deleting the monthly parent preserves the moved rectangle and marks its title');
    key('z', document, { ctrlKey: true });
    selectSegment('mouse');
    clickDrill('2028-12-02');
    await checkDestination('1w');
    assert(rectangles().length === 1 && rectangles()[0].id === weeklyFrame.id
      && pointDates(rectangles()[0].points) === weeklyDates
      && STATE.klineData.segment_window.first === '2026-09-25'
      && STATE.klineData.segment_window.last === '2026-10-23',
      'undo restores the moved rectangle and re-drilling uses its saved endpoint');

    selectSegment('touch');
    const premiumPanel = document.getElementById('chk-premium');
    const wasPremiumEnabled = premiumPanel.checked;
    premiumPanel.checked = true;
    clickDrill();
    await checkDestination('1d');
    assert(rectangles().length === 1 && rectangles()[0].style.color === '#f56c6c',
      'reverse-drawn rise creates red rectangle: ' + JSON.stringify(STATE.draw.drawings));
    const later = STATE.draw.drawings.find(d => d.id === 'later-vline');
    assert(later && !Drawings.geom(later, drawMapper(), drawCtx()), 'off-window dated drawing is not projected onto history');
    await waitFor(() => STATE.klineData.klines.at(-1).premium === 2.5, 'historical ETF premium loaded');
    assert(document.getElementById('info-premium').textContent.includes('2.50%'), 'ETF premium is shown in the header');
    assert(STATE.chart.getOption().series.some(series => series.name === '溢价率'
      && series.data.at(-1)?.value === 2.5), 'ETF premium is shown in the indicator panel');
    const zoom = () => chartModel().getComponent('dataZoom', 0).option;
    const initialZoom = [zoom().startValue, zoom().endValue].join();
    switchPeriod('1d');
    assert([zoom().startValue, zoom().endValue].join() === initialZoom, 'reset keeps the historical boundary and centered window');
    await checkSegmentPaging('1d');
    assert(Drawings.geom(later, drawMapper(), drawCtx()), 'dated drawing appears once its candle is loaded');
    selectSegment('mouse');
    clickDrill('2028-12-02');
    await waitFor(() => document.getElementById('toast-box').textContent.includes('最近 365 天'), 'minute retention toast');
    assert(STATE.period === '1d' && document.getElementById('toast-box').textContent.includes('最近 365 天'), 'old minute range rejected');
    clickDrill();
    await checkDestination('30m');
    assert(rectangles().length === 1 && rectangles()[0].style.color === '#67c23a', 'fall creates green rectangle');
    const firstMinuteRectangle = rectangles()[0];
    checkSegmentInsideRectangles(firstMinuteRectangle);
    await checkSegmentPaging('30m');
    selectSegment('mouse');
    clickDrill();
    await checkDestination('5m');
    const [untitledRect, innerRect] = rectangles();
    const outerRect = STATE.draw.drawings.find(d => d.id === 'existing-zhongshu');
    assert(rectangles().length === 2 && untitledRect.id === 'existing-normal'
      && outerRect?.rectKind === 'zhongshu' && !outerRect.coverBars && !outerRect.text,
      'a same-interval zhongshu is preserved without adding a normal rectangle');
    function selectRectangle(rect, fractionX, fractionY, pointerType = 'mouse') {
      const g = Drawings.geom(rect, drawMapper(), drawCtx());
      clickChartAt(g.x + g.w * fractionX, g.y + g.h * fractionY, pointerType);
    }
    {
      const original = STATE.draw.drawings;
      const P = drawMapper(), ctx = drawCtx();
      const [first, last] = outerRect.points.map(pt => Drawings.polyAnchorIdx(pt, ctx));
      const top = P.grid.top + 36;
      const point = (idx, y) => Drawings.pointFromIdx(idx, P.priceAt(y), ctx.dateMap, ctx.n);
      const outer = Drawings.createDrawing('rect', [point(first, top), point(last, top + 130)],
        { rectKind: 'normal' });
      const inner = Drawings.createDrawing('rect', [point(first, top + 9), point(first + 1, top + 39)],
        { rectKind: 'normal' });
      const x = P.x(first);
      STATE.draw.drawings = [...original, inner, outer];
      try {
        selectRectangle(outer, 0.6, 0.55, 'touch');
        assert(STATE.draw.selectedId === outer.id, 'outer rectangle selected before tapping inner frame');
        clickChartAt(x + 8, top + 17, 'touch', () => {
          assert(STATE.draw.selectedId === inner.id && !STATE.draw.drag,
            'an outer touch handle halo does not start a drag when tapping inside the inner frame');
        });
        selectRectangle(outer, 0.6, 0.55, 'touch');
        clickChartAt(x, top, 'touch', () => {
          assert(STATE.draw.drag?.id === outer.id && STATE.draw.drag?.ptIdx === 0,
            'direct touch on the selected outer handle still starts a drag');
        });
      } finally {
        selectDrawing(null);
        STATE.draw.drawings = original;
        redrawDrawings();
      }
    }
    for (const pointerType of ['mouse', 'touch']) {
      selectRectangle(outerRect, 0.5, 0.18, pointerType);
      assert(STATE.draw.selectedId === outerRect.id, 'the larger rectangle is selectable outside its nested rectangle');
      selectRectangle(innerRect, 0.5, 0.5, pointerType);
      assert(STATE.draw.selectedId === innerRect.id, pointerType + ' selects the innermost rectangle');
    }
    const menuTitle = document.getElementById('dm-title');
    assert(menuTitle.getBoundingClientRect().width > 0 && menuTitle.textContent === innerRect.text,
      'the edit menu displays the selected rectangle title');
    selectRectangle(outerRect, 0.5, 0.18);
    assert(STATE.draw.selectedId === outerRect.id && menuTitle.hidden && !menuTitle.textContent,
      'selecting the untitled zhongshu clears the previous title');
    selectRectangle(untitledRect, 0.25, 0.5);
    assert(STATE.draw.selectedId === untitledRect.id && menuTitle.hidden && !menuTitle.textContent,
      'an untitled rectangle has no title row');
    selectDrawing(null);
    const realNow = Date.now;
    const interval = 5 * 60000;
    const clock = Math.floor(realNow() / interval) * interval + 1000;
    Date.now = () => clock;
    try {
      await checkSegmentPaging('5m');
      const data = STATE.klineData;
      const count = data.klines.length;
      const lastDate = data.klines.at(-1).date;
      zoomToBars(count - 4, count - 1);
      await pause(150);
      assert(data.klines.length === count && !STATE._historyPending, 'right edge waits until the next candle closes');
      Date.now = () => clock + interval;
      zoomToBars(count - 3, count - 1);
      await waitFor(() => data.klines.length === count + 1, 'right edge can load a newly closed minute candle');
      assert(data.klines.at(-1).date > lastDate
        && data.klines[chartModel().getComponent('dataZoom', 0).option.endValue].date === lastDate,
        'loading a newly closed candle preserves the visible end');
    } finally {
      Date.now = realNow;
    }

    const sourceDates = STATE.klineData.klines.map(bar => bar.date);
    zoomToBars(sourceDates.indexOf('2026-10-08 10:00'), sourceDates.indexOf('2026-10-08 10:15'));
    STATE.draw.drawings.unshift(Drawings.createDrawing('poly', [
      { t: '2026-10-08 10:05', p: 9.4 }, { t: '2026-10-08 10:15', p: 10.6 },
    ], { id: 'drill-5m' }));
    scheduleSave();
    selectSegment('mouse');
    assert(menu.textContent === '第 1 段 → 1 分钟', 'a five-minute segment offers a one-minute drill');
    clickDrill();
    await checkDestination('1m');
    assert(rectangles().length === 1 && rectangles()[0].text === '5 分钟 第 1 段',
      'the one-minute rectangle identifies its five-minute parent');
    await checkSegmentPaging('1m');

    await changePeriod('1w');
    selectSegment('mouse');
    clickDrill();
    await checkDestination('1d');
    assert(rectangles().length === 1 && rectangles()[0].coverBars, 'returning to a marked interval creates no duplicate');
    assert(rectangles()[0].text === '周K 第 2 段', 'daily rectangle uses the chronological number of the reversed segment');

    selectSegment('mouse', 2);
    clickDrill();
    await checkDestination('30m');
    const [first, second] = rectangles();
    assert(rectangles().length === 2 && first.id === firstMinuteRectangle.id && second.text === '日K 第 3 段'
      && first.points[1].t < second.points[0].t, 'a different interval creates its own rectangle and source title');
    const canvas = document.getElementById('draw-overlay').getContext('2d');
    const painted = [], fillText = canvas.fillText;
    canvas.fillText = function(text, ...args) {
      painted.push(text);
      fillText.call(this, text, ...args);
    };
    try {
      _renderDrawingsNow();
    } finally {
      delete canvas.fillText;
    }
    assert(painted.includes(second.text), 'source title is drawn on the chart');

    const readChildren = async () => (await (await fetch('/api/drawings?symbol=' + symbol + '&period=30m')).json()).drawings;
    await changePeriod('1d');
    selectSegment('mouse', 2);
    document.getElementById('dm-poly-insert').click();
    flushPendingSave();
    await drawingWrites.get(symbol + ':1d');
    assert((await readChildren()).find(d => d.id === second.id)?.text === '原日K 第 3 段不存在',
      'inserting a point marks the original segment missing without another drill');
    key('z', document, { ctrlKey: true });
    flushPendingSave();
    await drawingWrites.get(symbol + ':1d');
    assert((await readChildren()).find(d => d.id === second.id)?.text === second.text,
      'undoing the insertion restores the original title');
    const source = STATE.draw.drawings[0];
    const P = drawMapper(), ctx = drawCtx();
    clickChartAt(P.x(ctx.dateMap.map[source.points[0].t]), P.y(source.points[0].p));
    const continueButton = document.getElementById('dm-poly-continue');
    positionDrawMenu();
    assert(STATE.draw.selectedPoint === 0 && continueButton.title.includes('首点'), 'select start of source polyline');
    continueButton.click();
    const magnet = STATE.draw.magnet;
    STATE.draw.magnet = false;
    pointOnChart(ctx.dateMap.map['2026-09-30'], 0.45);
    STATE.draw.magnet = magnet;
    key('Enter');
    assert(source.points[0].t === '2026-09-30', 'prepend onto source polyline');
    await changePeriod('30m');
    assert(rectangles().length === 2 && rectangles()[0].id === first.id && rectangles()[0].text === '日K 第 2 段'
      && rectangles()[1].id === second.id && rectangles()[1].text === '日K 第 4 段',
      'switching periods after prepending updates both segment numbers without re-drilling');
    selectDrawing(first.id);
    assert(!menuTitle.hidden && menuTitle.textContent === '日K 第 2 段' && !sourceButton.hidden,
      'the renamed frame shows the current segment number and return action');
    await changePeriod('1d');
    selectSegment('mouse', 3);
    clickDrill();
    await checkDestination('30m');
    assert(rectangles().length === 2 && rectangles()[1].id === second.id && rectangles()[1].text === '日K 第 4 段'
      && rectangles()[1].sourceDrawingId === source.id, 're-drilling keeps the updated title and the original rectangle');
    await changePeriod('1d');
    selectSegment('mouse', 4);
    clickDrill();
    await checkDestination('30m');
    assert(rectangles().length === 2 && rectangles()[1].id === second.id
      && rectangles()[1].text === '日K 第 4 段' && rectangles()[1].style.color === '#f56c6c',
      'drilling the falling segment over the same interval preserves the original rising segment title and color');

    const edited = rectangles()[1];
    const originalDates = pointDates(edited.points);
    const movedDates = ['2026-10-12 15:00', '2026-10-14 15:00'];
    zoomToBars(3, STATE.klineData.klines.length - 2);
    selectDrawing(edited.id);
    STATE.draw.magnet = false;
    for (const [index, stamp] of movedDates.entries()) {
      const mapper = drawMapper(), ctx = drawCtx();
      const handle = Drawings.handlesOf(edited, mapper, ctx)[index];
      chartGesture(handle.x, handle.y, 'mouse', null, [mapper.x(ctx.dateMap.map[stamp]), handle.y]);
    }
    STATE.draw.magnet = magnet;
    assert(pointDates(edited.points) === movedDates.join(), 'drag both rectangle handles outside the original interval');
    flushPendingSave();
    await drawingWrites.get(symbol + ':30m');
    const frame = document.createElement('iframe');
    frame.dataset.drill = JSON.stringify({ id: edited.id, points: edited.points, index: 3 });
    frame.style.cssText = 'position:fixed; inset:0; width:1500px; height:850px; z-index:1000';
    frame.src = '/?symbol=' + symbol + '&period=1d';
    document.body.appendChild(frame);
    try {
      await waitFor(() => frame.dataset.drillReloaded, 'moved rectangle after opening a fresh chart');
      frame.dataset.reopenChild = 'true';
      frame.src = '/?symbol=' + symbol + '&period=30m';
      await waitFor(() => frame.dataset.sourceReloaded, 'jump to source directly from a fresh child chart');
    } finally {
      frame.remove();
    }
    key('z', document, { ctrlKey: true });
    key('z', document, { ctrlKey: true });
    assert(pointDates(rectangles()[1].points) === originalDates, 'undo restores both moved anchors');

    async function switchDuringDrawingSave(from, to, action) {
      const nativeFetch = window.fetch;
      let release, readStarted = false;
      const targetQuery = '/api/drawings?symbol=' + symbol + '&period=' + to;
      window.fetch = async (url, opts) => {
        if (url === '/api/drawings' && opts?.method === 'PUT' && JSON.parse(opts.body).period === from) {
          await new Promise(resolve => { release = resolve; });
        }
        if (url === targetQuery) readStarted = true;
        return nativeFetch(url, opts);
      };
      try {
        action();
        switchPeriod(to);
        await waitFor(() => release && (STATE.draw._read?.key === symbol + ':' + to || readStarted),
          'switch while a cross-period save is pending');
        assert(!readStarted, 'target drawing read waits for the earlier ' + from + ' save');
        release();
        await waitFor(() => STATE.draw._loadedKey === symbol + ':' + to, 'load after the earlier save');
        assert(readStarted, 'switch loads drawings after the save completes');
      } finally {
        release?.();
        window.fetch = nativeFetch;
      }
    }

    await switchDuringDrawingSave('30m', '1d', () => {});
    function checkChildTitles(drawings, missing, label) {
      const children = drawings.filter(d => d.type === 'rect');
      assert(children.length === 2 && children[0].id === first.id && children[1].id === second.id,
        label + ' preserves both frames in their original order');
      assert(children[0].text === (missing ? '原日K 第 2 段不存在' : '日K 第 2 段')
        && children[1].text === (missing ? '原日K 第 4 段不存在' : '日K 第 4 段'), label + ' updates both titles');
    }
    async function checkCascade(action, label) {
      await action();
      flushPendingSave();
      await drawingWrites.get(symbol + ':1d');
      checkChildTitles(await readChildren(), true, label);
      key('z', document, { ctrlKey: true });
      flushPendingSave();
      await drawingWrites.get(symbol + ':1d');
      checkChildTitles(await readChildren(), false, 'undo ' + label);
    }
    await checkCascade(() => {
      selectDrawing(source.id);
      document.getElementById('dm-delete').click();
    }, 'deleting the source polyline');
    await checkCascade(() => {
      setDrawTool('box');
      setDrawBoxSelection([source.id]);
      document.getElementById('draw-box-delete').click();
    }, 'deleting the box selection');
    setDrawTool('select');
    await checkCascade(async () => {
      document.querySelector('button[data-act="clear"]').click();
      const popup = document.querySelector('#visual-dialog[open]');
      assert(popup && document.activeElement === popup.querySelector('.modal-cancel'), 'clear defaults to cancel');
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: '2', bubbles: true}));
      assert(STATE.period === '1d', 'modal blocks chart shortcuts');
      await waitFor(() => !popup.querySelector('.primary').disabled, 'clear confirmation ready');
      popup.querySelector('.primary').click();
    }, 'clearing the parent chart');

    const sourceUrl = '/api/drawings?symbol=' + symbol + '&period=1d';
    const beforeDelete = await (await fetch(sourceUrl)).json();
    await switchDuringDrawingSave('1d', '30m', () => {
      selectDrawing(source.id);
      document.getElementById('dm-delete').click();
    });
    checkChildTitles(rectangles(), true, 'switching during parent deletion');
    selectDrawing(first.id);
    assert(menuTitle.getBoundingClientRect().width > 0 && menuTitle.textContent === '原日K 第 2 段不存在'
      && sourceButton.hidden, 'the orphaned frame shows the missing segment title and hides the return action');
    const afterDelete = await (await fetch(sourceUrl)).json();
    const restoredPoint = beforeDelete.drawings.find(d => d.id === source.id).points[4];
    restoredPoint.subBar = 0.5;
    restoredPoint.p = 25;
    const restored = await fetch('/api/drawings', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...beforeDelete, revision: afterDelete.revision }) });
    assert(restored.ok, 'restore parent fixture after switching charts');

    const splitDrawings = structuredClone(beforeDelete.drawings);
    const splitPoints = splitDrawings.find(d => d.id === source.id).points;
    splitPoints.splice(4, 0, { ...splitPoints[3], nodeId: 'split-source' });
    const split = await fetch('/api/drawings', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...beforeDelete, drawings: splitDrawings, revision: (await restored.json()).revision }) });
    assert(split.ok, 'split the segment that created a shared rectangle');
    await changePeriod('1d');
    await changePeriod('30m');
    assert(rectangles().find(rect => rect.id === second.id)?.text === '原日K 第 4 段不存在',
      'a secondary link does not take over the shared rectangle title');
    selectDrawing(second.id);
    assert(sourceButton.hidden, 'shared rectangle hides return when its generating segment is gone');
    const reunited = await fetch('/api/drawings', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...beforeDelete, revision: (await split.json()).revision }) });
    assert(reunited.ok, 'restore the generating segment');

    await changePeriod('1d');
    await changePeriod('30m');
    selectDrawing(second.id);
    assert(!sourceButton.hidden && menuTitle.textContent === '日K 第 4 段', 'restored rectangle offers return and its current title');
    const realFetch = window.fetch;
    let releaseReturn, returnSignal;
    window.fetch = async (url, options) => {
      if (url.startsWith('/api/kline?') && url.includes('source_period=30m')) {
        if (!releaseReturn) return new Response(JSON.stringify({ error: '测试用父周期行情失败' }), { status: 503 });
        returnSignal = options.signal;
        await new Promise(resolve => { releaseReturn = resolve; });
      }
      return realFetch(url, options);
    };
    try {
      const childData = STATE.klineData;
      sourceButton.click();
      await waitFor(() => document.getElementById('toast-box').textContent.includes('测试用父周期行情失败'),
        'parent history failure toast');
      assert(STATE.klineData === childData && STATE.draw.selectedId === second.id, 'failed return preserves child and selection');
      releaseReturn = () => {};
      sourceButton.click();
      await waitFor(() => returnSignal, 'parent history request started');
      selectDrawing(first.id);
      assert(returnSignal.aborted, 'selecting another rectangle cancels return');
      releaseReturn();
      await pause(50);
      assert(STATE.klineData === childData && STATE.draw.selectedId === first.id, 'cancelled return preserves the new selection');
    } finally {
      releaseReturn?.();
      window.fetch = realFetch;
    }

    await changePeriod('5m');
    selectDrawing(outerRect.id);
    assert(sourceButton.hidden, 'manually drawn rectangle reused for a drill has no return button');
    await changePeriod('30m');
    selectSegment('mouse', 1);
    clickDrill();
    await checkDestination('5m');

    for (const [child, parent, index, label] of [
      ['5m', '30m', 1, '30 分钟'], ['30m', '1d', 3, '日K'], ['1m', '5m', 0, '5 分钟'],
      ['1d', '1w', 0, '周K'], ['1w', '1M', 0, '月K'],
    ]) {
      if (STATE.period !== child) await changePeriod(child);
      const rectangle = child === '30m' ? rectangles().find(rect => rect.id === second.id)
        : rectangles().find(rect => rect.coverBars);
      selectDrawing(rectangle.id);
      assert(!sourceButton.hidden && sourceButton.textContent === '跳回' + label + '折线', child + ' offers the return action');
      sourceButton.click();
      await checkDestination(parent);
      assert(STATE.draw.selectedId === 'drill-' + parent && STATE.draw.selectedSegment?.segmentIndex === index,
        child + ' selects the generating parent segment');
      const geometry = Drawings.geom(getSelected(), drawMapper(), drawCtx());
      assert(geometry.handles[index] && geometry.handles[index + 1], child + ' keeps both endpoints in view');
      assert(!STATE.draw.undo.length, 'a return creates no undo entry');
      if (parent === '1d') {
        assert(STATE.klineData.segment_window.last === '2026-10-19', 'return fits the full fractional anchor');
        const handle = geometry.handles[index + 1];
        const startY = Math.max(handle.y, drawMapper().grid.top + 1);
        const oldMagnet = STATE.draw.magnet;
        STATE.draw.magnet = false;
        chartGesture(handle.x, startY, 'mouse', () => {
          assert(STATE.draw.drag?.ptIdx === index + 1 && STATE.klineData._segmentFocus,
            'pressing the high endpoint keeps the price axis expanded');
        }, [handle.x, startY + 25]);
        STATE.draw.magnet = oldMagnet;
        const editedPoint = getSelected().points[index + 1];
        assert(editedPoint.p < 25 && editedPoint.p > 12, 'drag moves the endpoint above the candle price range');
        assert(STATE.draw.undo.at(-1)?.op === 'move', 'high endpoint drag creates an undo entry');
        flushPendingSave();
        await drawingWrites.get(symbol + ':1d');
        const savedParent = await (await fetch(sourceUrl)).json();
        assert(savedParent.drawings.find(d => d.id === source.id).points[index + 1].p === editedPoint.p,
          'dragged high endpoint is saved');
        selectDrawing(null);
        assert(!STATE.klineData._segmentFocus, 'deselecting clears the expanded price axis');
      }
    }

    await changePeriod('1d');
    premiumPanel.checked = wasPremiumEnabled;
    toggleDrawMode();
  }

  try {
    if (window.top !== window && window.frameElement.dataset.drill) {
      const expected = JSON.parse(window.frameElement.dataset.drill);
      if (window.frameElement.dataset.reopenChild) {
        await waitFor(() => STATE.draw._loadedKey === '510300.SH:30m' && drawMapper(), 'fresh child chart');
        if (!STATE.draw.enabled) toggleDrawMode();
        selectDrawing(expected.id);
        document.getElementById('dm-rect-source').click();
        await waitFor(() => STATE.draw._loadedKey === '510300.SH:1d', 'jump to source after reload');
        assert(STATE.draw.selectedSegment?.segmentIndex === expected.index
          && STATE.klineData.segment_window.first === '2026-10-15', 'fresh child view returns to the original parent segment');
        window.frameElement.dataset.sourceReloaded = 'true';
        return;
      }
      await waitFor(() => STATE.draw._loadedKey === '510300.SH:1d' && drawMapper(), 'fresh parent chart');
      if (!STATE.draw.enabled) toggleDrawMode();
      const source = STATE.draw.drawings.find(d => d.id === 'drill-1d');
      const geometry = Drawings.geom(source, drawMapper(), drawCtx());
      const [x1, y1, x2, y2] = geometry.segments[geometry.segmentIndexes.indexOf(expected.index)];
      chartGesture((x1 + x2) / 2, (y1 + y2) / 2);
      const now = Date.now;
      Date.now = () => Date.parse('2026-12-02T10:00:00Z');
      try { document.getElementById('dm-poly-drill').click(); } finally { Date.now = now; }
      await waitFor(() => STATE.draw._loadedKey === '510300.SH:30m', 'drill after reload');
      const { first, last } = STATE.klineData.segment_window;
      const rectangles = STATE.draw.drawings.filter(d => d.type === 'rect');
      const edited = rectangles.find(d => d.id === expected.id);
      assert(rectangles.length === 2 && JSON.stringify(edited?.points) === JSON.stringify(expected.points),
        'reloaded drill reuses the exact edited rectangle');
      const dates = STATE.klineData.klines.map(bar => bar.date);
      const zoom = chartModel().getComponent('dataZoom', 0).option;
      assert([first, last].join() === pointDates(expected.points)
        && zoom.startValue + zoom.endValue === dates.indexOf(first) + dates.indexOf(last),
      'drill centers on the moved time range');
      window.frameElement.dataset.drillReloaded = 'true';
      return;
    }
    if (location.pathname === '/login.html') {
      if (stage === 'second') return; // The signed-in tab follows the bookmark via the login page's auth check.
      localStorage.setItem('visual_search_history', JSON.stringify([{symbol:'999999.SZ', name:'Legacy'}]));
      document.querySelector('#login-username').value = 'chart_first';
      document.querySelector('#login-password').value = 'browser-password';
      document.querySelector('button[onclick*="doLogin"]').click();
      return;
    }
    if (location.pathname === '/monitor.html' || location.pathname === '/screener.html') {
      assert(location.pathname === (stage === 'first' ? '/monitor.html' : '/screener.html'), 'bookmark');
      sessionStorage.setItem('browser-bookmark', location.pathname);
      location.href = '/?symbol=' + (stage === 'first' ? a : b);
      return;
    }
    assert(sessionStorage.getItem('browser-bookmark') ===
           (stage === 'first' ? '/monitor.html' : '/screener.html'), 'lost login destination');
    await waitFor(() => historyOwner !== null && STATE.chart?.getOption()?.series?.length, 'history and chart');
    const tags = document.querySelector('#history-tags');
    if (stage === 'second') {
      await waitFor(() => tags.textContent.includes('Second company'), 'second user history');
      assert(!tags.textContent.includes('First') && !tags.textContent.includes('Legacy'), 'account isolation');
      localStorage.setItem('browser-second-ready', '1');
      return;
    }
    const firstTag = tags.querySelector('[title="111111.SZ"]');
    assert(firstTag?.textContent.includes("First 'A' <company>") && !firstTag.querySelector('company'), 'history text');
    const label = 'Annual <report> "2026"';
    const table = cnDataTable([{标题:label, 链接:'https://example.test/report?q="Q4"'},
                               {标题:label, 链接:'ftp://example.test/report'}]);
    assert(table.rows[1].cells[0].textContent === label && table.querySelectorAll('a').length === 1 &&
           table.rows[1].cells[1].firstChild.rel.includes('noopener'), 'announcement links');

    await waitFor(() => hasLine('A'), 'initial drawing');
    await checkPeriodReturnAndResize();
    await checkChipSpacing();
    await checkAlertKeyboardIsolation();
    for (const [id, show] of [
      ['poscalc-modal', openPosCalcModal], ['alerts-modal', openAlertsModal],
      ['param-pop', () => openParamEditor('ma')], ['param-pop', () => openParamEditor('boll')],
    ]) {
      await show();
      const popup = document.getElementById(id);
      const rect = popup.querySelector('.modal').getBoundingClientRect();
      assert(popup.open && Math.abs(rect.left + rect.right - innerWidth) < 2 &&
        Math.abs(rect.top + rect.bottom - innerHeight) < 2, id + ' centered');
      popup.querySelector('.modal-close').click();
      assert(!popup.open, id + ' closes');
    }
    await checkFullHistorySymbolSwitch();
    await checkMinuteChanHistory();
    await checkChanLines();
    await checkMacdEllipses();
    await editSavedPolyline();
    await checkPolylineDrill();
    switchChart(a);
    await waitFor(() => hasLine('A'), 'return from polyline chart');
    switchChart(b);
    await waitFor(() => STATE.draw._failedKey === b + ':1d', 'recoverable drawing failure');
    assert(STATE.draw.drawings.length === 0 && !STATE.draw._loadedKey, 'previous chart leaked');
    scheduleSave();
    flushPendingSave();
    document.querySelector('#toast-box .err .toast-btn').click();
    await waitFor(() => hasLine('B'), 'retry reads B');
    STATE.draw.drawings[0].points[0].p = 12;
    scheduleSave();

    // Hold the first A response. B and then A again complete before we release it.
    let release, intercept = true;
    const nativeFetch = window.fetch.bind(window);
    window.fetch = async (url, ...args) => {
      const response = await nativeFetch(url, ...args);
      if (intercept && String(url).startsWith('/api/drawings?symbol=' + a)) {
        intercept = false;
        await new Promise(resolve => { release = resolve; });
      }
      return response;
    };
    switchChart(a);
    await waitFor(() => release, 'held A response');
    switchChart(b);
    await waitFor(() => hasLine('B') && STATE.draw.drawings[0].points[0].p === 12, 'flush before switching');
    switchChart(a);
    await waitFor(() => hasLine('A'), 'newer A response');
    const latest = STATE.draw.drawings;
    release();
    await pause(100);
    assert(STATE.draw.drawings === latest, 'late drawing response replaced newer state');
    window.fetch = nativeFetch;

    // Pause only the drawing debounce while a separate tab changes the shared cookies.
    const normalTimer = window.setTimeout;
    let pendingSave;
    window.setTimeout = (callback, ms, ...args) => {
      if (callback === saveDrawings) { pendingSave = callback; return 1; }
      return normalTimer(callback, ms, ...args);
    };
    STATE.draw.drawings[0].points[0].p = 77;
    scheduleSave();
    window.setTimeout = normalTimer;
    assert(pendingSave, 'missing debounced save');

    const other = window.open('about:blank', 'second-account');
    assert(other, 'second tab');
    other.sessionStorage.setItem('browser-stage', 'second');
    // Replace the shared session directly so chart requests can keep running during the account switch.
    const [login, chartSession] = await Promise.all([
      other.fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': VisualApi.getCookie('csrf_token') },
        body: JSON.stringify({ username: 'chart_second', password: 'browser-password' }),
      }),
      fetch('/api/auth/me'),
    ]);
    assert(login.ok, 'second tab login');
    assert(chartSession.ok, 'chart stays authenticated during account switch');
    other.location.href = '/login.html?next=/screener.html';
    await waitFor(() => localStorage.getItem('browser-second-ready'), 'second login in other tab');
    await pendingSave();
    assert(document.querySelector('#toast-box').textContent.includes('登录账号已更换'), 'missing account conflict');
    await report({ok:true});
  } catch (error) {
    await report({error: String(error), stage, path: location.pathname});
  }
});
