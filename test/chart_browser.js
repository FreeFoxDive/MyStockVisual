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
  function switchChart(symbol) {
    document.querySelector('#symbol-input').value = symbol;
    document.querySelector('#btn-refresh').click();
  }
  function hasLine(id) { return STATE.draw.drawings[0]?.id === id; }
  function report(result) {
    return fetch('/browser-result', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(result) });
  }
  try {
    if (location.pathname === '/login.html') {
      localStorage.setItem('visual_search_history', JSON.stringify([{symbol:'999999.SZ', name:'Legacy'}]));
      document.querySelector('#login-username').value = 'chart_' + stage;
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
    const logout = await other.fetch('/api/auth/logout', {method:'POST',
      headers:{'X-CSRF-Token':VisualApi.getCookie('csrf_token')}});
    assert(logout.ok, 'second tab logout');
    other.location.href = '/screener.html';
    await waitFor(() => localStorage.getItem('browser-second-ready'), 'second login in other tab');
    await pendingSave();
    assert(document.querySelector('#toast-box').textContent.includes('登录账号已更换'), 'missing account conflict');
    await report({ok:true});
  } catch (error) {
    await report({error: String(error), stage, path: location.pathname});
  }
});
