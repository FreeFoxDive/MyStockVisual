// 交易记录、量化分析共用的管理员入口。普通用户只显示用户名。
function initUserMenu(user) {
  const wrap = document.getElementById('user-wrap');
  const button = document.getElementById('toolbar-user');
  const menu = document.getElementById('user-menu');
  button.textContent = '👤 ' + user.username;
  button.title = user.username + (user.is_admin ? ' · 管理后台' : '');
  button.disabled = !user.is_admin;
  wrap.hidden = false;
  if (!user.is_admin) return;

  function positionMenu() {
    if (menu.hidden) return;
    // 按钮换到行首时向右展开；空间仍不足时保留两侧边距。
    const { left, right } = wrap.getBoundingClientRect();
    const width = menu.offsetWidth;
    const x = right - width < 8 ? left : right - width;
    const end = document.documentElement.clientWidth - width - 8;
    menu.style.left = Math.max(8, Math.min(x, end)) - left + 'px';
  }

  function setOpen(open) {
    menu.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
    if (open) positionMenu();
  }
  button.setAttribute('aria-controls', menu.id);
  setOpen(false);
  button.addEventListener('click', () => setOpen(menu.hidden));
  document.addEventListener('click', event => {
    if (!menu.hidden && !wrap.contains(event.target)) setOpen(false);
  });
  wrap.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || menu.hidden) return;
    setOpen(false);
    button.focus();
  });
  window.addEventListener('resize', positionMenu);
  // 交易页额度异步返回时，按钮可能换行，而视口和工具栏的尺寸都没变。
  const badge = document.getElementById('quota-badge');
  if (badge && typeof ResizeObserver !== 'undefined') new ResizeObserver(positionMenu).observe(badge);
}
