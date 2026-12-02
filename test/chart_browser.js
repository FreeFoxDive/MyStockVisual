// Loaded only by test_chart_browser.py into the real application page.
window.addEventListener('load', async () => {
  const stage = sessionStorage.getItem('browser-stage') || 'first';
  const a = '600000.SH', b = '600001.SH';
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  async function waitFor(condition, label) {
    for (let i = 0; i < 120; i++) {
      if (condition()) return;
      await pause(50);
    }
    throw Error('timeout: ' + label);
  }
  if (window.top !== window) {
    await waitFor(() => STATE.draw.drawings[0]?.points.length === 5 && STATE.draw.polyNumbers === false,
      'reload continued drawing and segment setting');
    document.documentElement.dataset.polyReloaded = 'true';
    return;
  }
  function switchChart(symbol) {
    document.querySelector('#symbol-input').value = symbol;
    document.querySelector('#btn-refresh').click();
  }
  function hasLine(id) { return STATE.draw.drawings[0]?.id === id; }
  function report(result) {
    return fetch('/browser-result', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(result) });
  }
  function key(key, doc = document, options = {}) {
    doc.body.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...options }));
  }
  function checkPeriodOrder(doc) {
    const buttons = [...doc.querySelectorAll('.period-group button')];
    assert(buttons.map(button => button.id.slice(4)).join() === 'intraday,1d,1w,1M,5m,30m,1m,15m,60m',
      'period button order');
  }
  async function editSavedPolyline() {
    const symbol = '600002.SH';
    switchChart(symbol);
    await waitFor(() => hasLine('saved-poly') && STATE.klineData?.symbol === symbol && drawMapper(), 'loaded polyline');
    checkPeriodOrder(document);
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
      return { type, x: pos.clientX, y: pos.clientY, button: 'left', clickCount };
    }
    function mouseClicks(pos, ...counts) {
      return counts.flatMap(count => ['mousePressed', 'mouseReleased'].map(type => mouseButton(type, pos, count)));
    }

    clickPoint(3, 9.8);
    assert(STATE.draw.selectedId === drawing.id && STATE.draw.selectedPoint === null, 'select line body');
    key('Delete');
    assert(JSON.stringify(drawing.points) === original && hasLine(drawing.id), 'body Delete must keep polyline');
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
    pointer('pointerup', touch, 'touch');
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
    const digits = [], fillText = canvas.fillText;
    canvas.fillText = function(value, ...args) {
      if (this.textAlign === 'center' && /^\d+$/.test(value)) digits.push(value);
      fillText.call(this, value, ...args);
    };
    _renderDrawingsNow();
    assert(digits.includes('1') && digits.includes('2'), 'original segment numbers visible');
    STATE.chart.dispatchAction({ type: 'dataZoom', startValue: 1, endValue: 12 });
    digits.length = 0;
    _renderDrawingsNow();
    assert(digits.includes('2'), 'segment numbers reproject on zoom');
    toggle.click();
    digits.length = 0;
    _renderDrawingsNow();
    delete canvas.fillText;
    assert(!digits.length, 'segment number toggle affects canvas');
    toggleDrawMode();

    STATE.klineData.klines.forEach((bar, i) => { bar.macd_hist = i < 6 ? 0.5 : -0.5; });
    STATE.hoveredGrid = 0;
    const tip = document.createElement('div');
    document.body.append(tip);
    for (const theme of ['light', 'dark']) {
      applyTheme(theme);
      tip.innerHTML = STATE.chart.getOption().tooltip[0].formatter([{ dataIndex: 5 }]);
      const row = prefix => [...tip.querySelectorAll('div')].find(el => el.textContent.startsWith(prefix));
      const indicator = getComputedStyle(row('MACD DIF'));
      for (const [prefix, color] of [['MACD 红柱面积', C().up], ['MACD 绿柱面积', C().down]]) {
        const area = row(prefix), computed = getComputedStyle(area);
        assert(computed.fontSize === indicator.fontSize && computed.fontFamily === indicator.fontFamily
            && computed.lineHeight === indicator.lineHeight, 'shared tooltip typography');
        const probe = document.createElement('span');
        probe.style.color = color;
        tip.append(probe);
        assert(computed.color === getComputedStyle(probe).color, 'MACD area follows histogram color');
      }
    }
    tip.remove();

    const ctx = drawCtx(), originalDrawings = STATE.draw.drawings;
    const accentLine = Drawings.createDrawing('poly', [9.5, 10.4, 9.9, 10.6, 9.4].map((p, i) =>
      Drawings.pointFromIdx(2 + i * 2, p, ctx.dateMap, ctx.n)));
    const savedHist = ctx.bars.map(bar => bar.macd_hist);
    [3, -2, 5, -4, 1, -1, 1, -2, 0].forEach((hist, i) => { ctx.bars[i + 2].macd_hist = hist; });
    const accents = [], stroke = canvas.stroke;
    canvas.stroke = function(...args) {
      if (this.lineWidth === accentLine.style.width + 6) accents.push(this.strokeStyle);
      stroke.apply(this, args);
    };
    try {
      STATE.draw.drawings = [accentLine];
      _renderDrawingsNow();
      const colorProbe = document.createElement('canvas').getContext('2d');
      const normalized = color => { colorProbe.strokeStyle = color; return colorProbe.strokeStyle; };
      assert(accents.join() === [C().up, C().down].map(normalized).join(), 'only divergent segments get MACD accents');
    } finally {
      delete canvas.stroke;
      STATE.draw.drawings = originalDrawings;
      ctx.bars.forEach((bar, i) => { bar.macd_hist = savedHist[i]; });
      redrawDrawings();
    }

    flushPendingSave();
    await pushPanelConfig();
    await waitFor(() => !drawingWrites.has(symbol + ':1d'), 'saved continuation');
    const frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;left:-1400px;width:520px;height:640px';
    frame.src = '/?symbol=' + symbol;
    document.body.append(frame);
    await waitFor(() => frame.contentDocument?.documentElement?.dataset.polyReloaded === 'true',
      'reload continued drawing and segment setting');
    const doc = frame.contentDocument, viewport = doc.getElementById('period-viewport');
    checkPeriodOrder(doc);
    doc.getElementById('period-scroll-right').click();
    await waitFor(() => viewport.scrollLeft > 0, 'narrow period scroller');
    key('6', doc);
    assert(doc.getElementById('btn-5m').classList.contains('active'), '5 minute shortcut');
    key('8', doc);
    assert(doc.getElementById('btn-30m').classList.contains('active'), '30 minute shortcut');
    frame.remove();
  }
  try {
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
    await editSavedPolyline();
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
