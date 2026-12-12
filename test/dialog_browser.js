/* Shared modal behavior against the same loopback fixtures as the batch editor. */
(async function () {
  const frame = document.getElementById('viewport');
  const get = selector => frame.contentDocument.querySelector(selector);
  const assert = (ok, message) => { if (!ok) throw new Error(frame.src + ' ' + message); };
  async function waitFor(predicate, label) {
    const until = performance.now() + 3500;
    while (!predicate() && performance.now() < until) await new Promise(r => setTimeout(r, 20));
    assert(predicate(), label);
  }
  async function load(page, ready, width, height, theme) {
    frame.width = width;
    frame.height = height;
    const loaded = new Promise(resolve => { frame.onload = resolve; });
    frame.src = '/' + page + '.html';
    await loaded;
    await waitFor(() => get(ready)?.getClientRects().length, ready);
    frame.contentDocument.documentElement.dataset.theme = theme;
  }
  function centered() {
    const card = get('dialog[open] .modal');
    if (!card) return false;
    const rect = card.getBoundingClientRect();
    return Math.abs(rect.left + rect.right - frame.width) < 2 &&
      Math.abs(rect.top + rect.bottom - frame.height) < 2 && rect.top > 0 && rect.left > 10 &&
      card.scrollWidth <= card.clientWidth && card.scrollHeight <= card.clientHeight + 1;
  }
  function key(key, shiftKey = false) {
    frame.contentDocument.activeElement.dispatchEvent(new frame.contentWindow.KeyboardEvent(
      'keydown', {key, shiftKey, bubbles: true, cancelable: true}));
  }
  function checkForm(trigger, mask, field) {
    const opener = get(trigger);
    opener.focus({preventScroll: true});
    const y = frame.contentWindow.scrollY;
    opener.click();
    assert(centered() && get(mask).open, mask + ' 居中');
    assert(get(field) === frame.contentDocument.activeElement, field + ' 焦点');
    get(mask).click();
    assert(get(mask).open, '遮罩不丢弃表单');
    get(mask + ' .modal-close').click();
    assert(!get(mask).open && frame.contentDocument.activeElement === opener &&
      frame.contentWindow.scrollY === y, '关闭后恢复焦点和页面位置');
  }
  async function cancel(selector, label) {
    get(selector).click();
    const popup = get('#visual-dialog');
    assert(centered() && popup.querySelector('.primary').textContent === label, label);
    assert(frame.contentDocument.activeElement === popup.querySelector('.modal-cancel'), '取消优先');
    await waitFor(() => !popup.querySelector('.primary').disabled, '连点保护后允许确认');
    popup.querySelector('.primary').focus();
    key('Tab');
    assert(frame.contentDocument.activeElement === popup.querySelector('.modal-close'), 'Tab 循环');
    key('Tab', true);
    assert(frame.contentDocument.activeElement === popup.querySelector('.primary'), 'Shift+Tab 循环');
    key('Escape');
    assert(!popup.open && !frame.contentDocument.documentElement.classList.contains('modal-open'), 'Esc 取消');
  }
  async function checkMonitorRefresh(selector, other, method, url) {
    const win = frame.contentWindow;
    const original = win.fetch.bind(win);
    const writes = [];
    let finish;
    win.fetch = (path, options) => {
      if (!['DELETE', 'PUT'].includes(options?.method)) return original(path, options);
      writes.push(options.method + ' ' + path);
      return new Promise(resolve => {
        finish = status => resolve(win.Response.json({ok: status === 200}, {status}));
      });
    };
    try {
      const old = get(selector);
      old.click();
      await win.loadOverview();
      assert(!old.isConnected, '确认中已替换按钮');
      const ok = get('#visual-dialog .primary');
      await waitFor(() => !ok.disabled, '监控操作允许确认');
      ok.click();
      await waitFor(() => writes.length === 1, '确认提交监控操作');
      assert(get(selector).disabled && !get(other).disabled, '只锁定目标操作');
      await win.loadOverview();
      assert(get(selector).disabled, '请求未完成时再次刷新仍锁定');
      get(selector).click();
      old.click();
      assert(!get('#visual-dialog').open && writes.length === 1, '新旧按钮都不能重复触发');
      finish(503);
      await waitFor(() => !get(selector).disabled, '失败后允许重试');
      get(selector).click();
      await waitFor(() => !ok.disabled, '重试可以确认');
      ok.click();
      await waitFor(() => writes.length === 2, '重试只提交一次');
      assert(writes.every(write => write === method + ' ' + url), '请求方法与记录 ID 不变');
      finish(200);
      await waitFor(() => !get(selector).disabled, '完成后释放锁');
    } finally {
      win.fetch = original;
    }
  }
  let result = {ok: true};
  try {
    await load('admin', '#admin-tbody button', 1280, 800, 'light');
    checkForm('[onclick="openAddUserModal()"]', '#admin-modal-mask', '#au-username');
    checkForm('[onclick="openResetModal(7)"]', '#admin-modal-mask', '#au-reset-password');
    const win = frame.contentWindow;
    const original = win.fetch.bind(win);
    const sent = [];
    win.fetch = (url, options) => {
      if (options?.method !== 'DELETE') return original(url, options);
      sent.push(url);
      return Promise.resolve(win.Response.json({error: '失败 <b>离线</b>'}, {status: 409}));
    };
    await cancel('[onclick="deleteUser(7)"]', '确认删除');
    assert(!sent.length && get('#visual-message').textContent.includes('<test>') && !get('#visual-message test'),
      '取消不提交，用户名按纯文本显示');
    get('[onclick="deleteUser(7)"]').click();
    const ok = get('#visual-dialog .primary');
    ok.click();
    assert(ok.disabled && !sent.length && get('#visual-dialog').open, '用户删除确认拦截连点');
    await waitFor(() => !ok.disabled, '删除可确认');
    ok.click();
    ok.click();
    await waitFor(() => get('#visual-dialog[open][data-tone=error]'), '删除错误提示');
    assert(sent.join() === '/api/admin/users/7' && get('#visual-message').textContent.includes('<b>离线</b>') &&
      !get('#visual-message b') && centered(), '只请求一次，错误文本安全显示');
    key('Escape');
    await cancel('[onclick="rebuildFactors(true)"]', '强制重建');

    await load('quant', '#model-tbody button', 768, 1024, 'dark');
    checkForm('[onclick="openModelModal(1)"]', '#model-modal-mask', '#m-name');
    await cancel('[onclick="deleteModel(1)"]', '确认删除');
    get('[onclick="openIgnoreModal()"]').click();
    frame.width = 390;
    frame.height = 330;
    await waitFor(centered, '键盘压缩可视区域后仍居中');
    const body = get('#ignore-modal-mask .modal-body');
    body.scrollTop = body.scrollHeight;
    assert(body.scrollTop > 0 && get('#ignore-modal-mask .primary').getBoundingClientRect().bottom <= 330,
      '长表单只滚动内容');
    key('Escape');
    await load('monitor', '#tl-tbody button', 390, 844, 'light');
    await cancel('#tl-tbody button', '停止监控');
    await cancel('#pa-tbody .danger', '确认删除');
    await checkMonitorRefresh('#tl-tbody button', '#pa-tbody .danger', 'PUT', '/api/trendline-monitors/sample');
    await checkMonitorRefresh('#pa-tbody .danger', '#tl-tbody button', 'DELETE', '/api/alerts/12');
    await load('screener', '#factor-rebuild', 390, 844, 'dark');
    await cancel('#factor-rebuild', '确认重建');
  } catch (error) {
    result = {error: String(error.stack || error)};
  }
  await fetch('/result', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(result)});
})();
