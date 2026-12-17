// 同一页面从桌面缩到手机，保留已创建的图表，验证重新布局时不会被旧画布撑宽。
(async () => {
  const frame = document.getElementById('viewport');
  const get = selector => frame.contentDocument.querySelector(selector);
  const all = selector => [...frame.contentDocument.querySelectorAll(selector)];
  const visible = el => el?.getBoundingClientRect().width > 0;
  const tick = () => new Promise(resolve => requestAnimationFrame(resolve));
  const assert = (ok, message) => {
    if (!ok) throw Error(frame.src + ' ' + frame.width + 'px ' + message);
  };
  async function waitFor(test, message) {
    const deadline = performance.now() + 4000;
    while (!test() && performance.now() < deadline) await tick();
    assert(test(), message);
  }
  async function checkMenu() {
    const button = get('#toolbar-user');
    const menu = get('#user-menu');
    async function checkPosition() {
      await tick();
      await tick();
      const box = menu.getBoundingClientRect();
      assert(visible(menu) && box.left >= 0 && box.right <= frame.contentDocument.documentElement.clientWidth,
        '用户菜单在屏幕内，实际范围 ' + box.left + ' 到 ' + box.right);
      for (const link of all('#user-menu a')) {
        const r = link.getBoundingClientRect();
        assert(link.contains(frame.contentDocument.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)),
          '菜单链接可点击');
      }
    }
    button.click();
    // 快速连续缩放时保持展开，按钮换行后菜单应跟随它重新定位。
    for (const width of [390, 320, 600, 480]) {
      frame.width = width;
      await checkPosition();
      const badge = get('#quota-badge');
      if (badge && (width === 320 || width === 600)) {
        // 额度晚于菜单返回。保持视口不变，模拟徽章出现以及刷新失败后收起。
        badge.textContent = '麦蕊剩余 201234';
        badge.style.display = '';
        await checkPosition();
        badge.style.display = 'none';
        await checkPosition();
      }
    }
    const link = menu.querySelector('a');
    link.focus();
    link.dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
    assert(!visible(menu) && frame.contentDocument.activeElement === button, 'Esc 关闭并归还焦点');
  }
  async function checkPage(page, ready) {
    localStorage.setItem('visual-theme', JSON.stringify({theme: 'dark', auto: false}));
    frame.width = 1280;
    frame.height = 800;
    const loaded = new Promise(resolve => { frame.onload = resolve; });
    frame.src = '/' + page + '.html';
    await loaded;
    const doc = frame.contentDocument, win = frame.contentWindow, root = doc.documentElement;
    await waitFor(() => visible(get(ready)), '未加载 ' + ready);
    if (page === 'login') {
      await waitFor(() => doc.activeElement === get('#login-username'), '初始用户名焦点');
      get('label[for=login-password]').click();
      assert(doc.activeElement === get('#login-password') && get('#auth-err[role=alert]'), '密码标签和错误提示');
    }
    if (page === 'monitor') {
      const checkbox = get('#mon-switch');
      checkbox.focus();
      assert(doc.activeElement === checkbox && win.getComputedStyle(get('#mon-switch + .track')).outlineStyle !== 'none',
        '监控开关可聚焦，轨道有焦点指示');
    }
    if (page === 'analysis') {
      const heading = get('th[data-key=pnl]');
      assert(win.getComputedStyle(heading).cursor === 'pointer' &&
        win.getComputedStyle(get('th:not([data-key])')).cursor !== 'pointer', '只有可排序表头显示手型');
      heading.querySelector('button').click();
      assert(heading.getAttribute('aria-sort') === 'descending', '首次点击盈亏降序');
      heading.querySelector('button').click();
      assert(heading.getAttribute('aria-sort') === 'ascending' && all('th[aria-sort]').length === 1, '再次点击切换方向');
    }
    const theme = get('#btn-theme, #theme-btn');
    assert(root.dataset.theme === 'dark' && theme.querySelector('svg') && theme.ariaLabel?.includes('浅色'),
      '恢复深色主题，图标提示切到浅色');
    const darkIcon = theme.innerHTML;
    theme.click();
    assert(root.dataset.theme === 'light' && theme.ariaLabel?.includes('深色') && theme.innerHTML !== darkIcon,
      '切换主题时同步图标与名称');

    for (const width of [1920, 1366, 1280, 1024, 768, 480, 390, 320]) {
      frame.width = width;
      await tick();
      await waitFor(() => win.innerWidth === width && all('.chart').every(el =>
        Math.abs(el.clientWidth - el.querySelector('canvas')?.clientWidth) <= 1), '画布随容器缩窄');
      assert(root.scrollWidth <= root.clientWidth + 1,
        '仅表格内部应横向滚动，页面宽度 ' + root.scrollWidth + '/' + root.clientWidth);
      const title = get('#toolbar .title');
      if (title) assert(title.clientHeight < 2 * parseFloat(win.getComputedStyle(title).fontSize), '标题保持横排');
      const user = get('#toolbar.account-toolbar .user');
      if (user && width === 320) {
        assert(user.scrollWidth > user.clientWidth && user.title.includes('OfflineAccountTesting_0123456789'),
          '限宽同时保留完整用户名');
      }
      if (page === 'admin' && width <= 480) {
        assert(get('#factors button').getBoundingClientRect().top >= get('#fac-updated').getBoundingClientRect().bottom,
          '因子库操作区换行');
      }
      if (page === 'screener') assert(visible(get('#hist-select')) && visible(get('#btn-load')), '历史记录和载入操作可见');
    }
    if (page === 'trades' || page === 'analysis') {
      await checkMenu();
      // 短用户名换到行首时，菜单比触发按钮宽，不能继续向左展开。
      get('#toolbar-user').textContent = '👤 admin';
      await checkMenu();
    }
  }

  let result = {ok: true};
  try {
    await checkPage('trades', '#trade-tbody td');
    await checkPage('analysis', '#compare-chart canvas');
    await checkPage('admin', '#fac-updated');
    await checkPage('quant', '#wk-bind form');
    await checkPage('screener', '#result-tbody a');
    await checkPage('monitor', '#mon-switch + .track');
    await checkPage('weekly', '#weekly .wk-scroll');
    await checkPage('login', '#login-password');
  } catch (error) {
    result = {error: String(error.stack || error)};
  }
  await fetch('/result', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(result)});
})();
