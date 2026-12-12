// Visual 共用弹窗。用 dialog 的顶层和 inert 隔离背景，关闭入口统一走页面自己的清理逻辑。
window.VisualDialog = (() => {
  'use strict';
  const stack = new Map();
  const viewport = window.visualViewport;
  const root = document.documentElement;
  const confirmDelayMs = 400;
  let origin;

  function fit(event) {
    if (!viewport || !stack.size) return;
    for (const dialog of stack.keys()) {
      const style = dialog.style;
      style.left = viewport.offsetLeft + 'px';
      style.top = viewport.offsetTop + 'px';
      style.width = viewport.width + 'px';
      style.height = viewport.height + 'px';
      dialog.classList.toggle('compact', viewport.height < 460);
    }
    if (event?.type === 'resize') {
      const field = document.activeElement;
      if (field?.matches('input, textarea, select') && field.closest('dialog[open]')) {
        field.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
    }
  }
  viewport?.addEventListener('resize', fit);
  viewport?.addEventListener('scroll', fit);

  function focusable(dialog) {
    return Array.from(dialog.querySelectorAll('button, input, select, textarea, summary, a[href], [tabindex]'))
      .filter(el => el.tabIndex >= 0 && !el.matches(':disabled') && el.getClientRects().length);
  }

  // 弹窗中的列表重绘可能移除焦点节点，按键会直接发给 body，绕过弹窗冒泡。
  document.addEventListener('keydown', event => {
    if (!stack.size) return;
    const top = Array.from(stack.keys()).at(-1);
    if (top.contains(event.target)) return;
    event.stopImmediatePropagation();
    onKey(event, top);
    event.preventDefault();
  }, true);

  function onKey(event, dialog = event.currentTarget) {
    event.stopPropagation(); // 不要触发图表的周期、画线、删除等快捷键
    if (event.isComposing || event.defaultPrevented) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      if (!event.repeat) stack.get(dialog)?.dismiss();
    } else if (event.key === 'Tab') {
      if (dialog.hasAttribute('aria-busy')) {
        event.preventDefault();
        return;
      }
      const items = focusable(dialog);
      const index = items.indexOf(document.activeElement);
      if (index < 0 || (event.shiftKey ? index === 0 : index === items.length - 1)) {
        event.preventDefault();
        (event.shiftKey ? items.at(-1) : items[0])?.focus();
      }
    }
  }

  function decorate(dialog) {
    const title = dialog.querySelector('h2');
    title.id ||= dialog.id + '-title';
    title.tabIndex = -1;
    dialog.setAttribute('aria-labelledby', title.id);
    const header = document.createElement('div');
    header.className = 'modal-header';
    title.before(header);
    const x = document.createElement('button');
    x.type = 'button';
    x.className = 'modal-close';
    x.setAttribute('aria-label', '关闭');
    x.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    x.onclick = () => stack.get(dialog)?.dismiss();
    header.append(title, x);
    dialog.addEventListener('keydown', onKey);
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      stack.get(dialog)?.dismiss();
    });
  }

  function open(id, dismiss, focus = 'input') {
    const dialog = document.getElementById(id);
    if (dialog.open) return;
    if (!dialog.querySelector('.modal-header')) decorate(dialog);
    if (!stack.size) {
      origin = [window.scrollX, window.scrollY];
      root.classList.add('modal-open');
    }
    stack.set(dialog, {
      dismiss: () => { if (!dialog.hasAttribute('aria-busy')) dismiss(); },
      previous: document.activeElement,
    });
    fit();
    // 先聚焦标题，避免浏览器自动唤起手机键盘或滚到表单底部。
    const title = dialog.querySelector('h2');
    title.autofocus = true;
    dialog.showModal();
    dialog.querySelectorAll('.modal-body').forEach(el => { el.scrollTop = 0; });
    let target = title;
    if (focus === 'input' && !matchMedia('(pointer: coarse)').matches) {
      target = focusable(dialog).find(el => el.matches('input, select, textarea')) || title;
    } else if (focus instanceof HTMLElement) target = focus;
    target.focus({ preventScroll: true });
    // 页面原有非阻塞通知也须在顶层可见。
    const toast = document.getElementById('toast-box');
    if (toast) dialog.append(toast);
  }

  function close(id) {
    const dialog = document.getElementById(id);
    const entry = stack.get(dialog);
    if (!entry) return;
    endSave(id);
    stack.delete(dialog);
    const parent = Array.from(stack.keys()).at(-1);
    const toast = dialog.querySelector('#toast-box');
    if (toast) (parent || document.body).append(toast);
    dialog.close();
    if (!parent) {
      root.classList.remove('modal-open');
      window.scrollTo({ left: origin[0], top: origin[1], behavior: 'instant' });
    }
    if (entry.previous?.isConnected && (!parent || parent.contains(entry.previous))) {
      entry.previous.focus({ preventScroll: true });
    }
  }

  // 表单请求期间锁定这一份草稿。刷新列表可能比关闭弹窗晚，不能锁住下一次打开的表单。
  function beginSave(id) {
    const dialog = document.getElementById(id);
    if (!dialog.open || dialog.hasAttribute('aria-busy')) return false;
    dialog.setAttribute('aria-busy', 'true');
    dialog.querySelector('.modal').inert = true;
    dialog.focus({ preventScroll: true });
    return true;
  }

  function endSave(id) {
    const dialog = document.getElementById(id);
    dialog.removeAttribute('aria-busy');
    dialog.querySelector('.modal').inert = false;
  }

  const icons = {
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.2"/>',
    warning: '<path d="M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3zM12 9v4m0 3v.2"/>',
    danger: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
    error: '<circle cx="12" cy="12" r="9"/><path d="M12 8v5m0 3v.2"/>',
  };

  let pending;
  // 只有静态骨架和图标使用 HTML，标的、用户名、服务端错误均按纯文本显示。
  function ask({ title, message, action, tone = 'info' }) {
    let dialog = document.getElementById('visual-dialog');
    if (!dialog) {
      dialog = document.createElement('dialog');
      dialog.id = 'visual-dialog';
      dialog.className = 'modal-mask';
      dialog.setAttribute('aria-describedby', 'visual-message');
      dialog.innerHTML = '<div class="modal"><h2><span class="modal-icon" aria-hidden="true"></span><span></span></h2>' +
        '<div class="modal-body" id="visual-message"></div>' +
        '<div class="modal-footer actions"><button class="modal-cancel">取消</button>' +
        '<button class="primary"></button></div></div>';
      document.body.append(dialog);
    }
    // 连点不产生第二个确认。其他请求返回的错误要等当前弹窗关闭再展示。
    if (dialog.open) return action ? Promise.resolve(false) : pending.then(() => error(title, message));
    dialog.dataset.tone = tone;
    dialog.querySelector('.modal-icon').innerHTML = '<svg viewBox="0 0 24 24">' + icons[tone] + '</svg>';
    dialog.querySelector('h2 span:last-child').textContent = title;
    dialog.querySelector('#visual-message').textContent = message;
    const cancel = dialog.querySelector('.modal-cancel');
    const ok = dialog.querySelector('.primary');
    cancel.hidden = !action;
    ok.textContent = action || '知道了';
    pending = new Promise(resolve => {
      // 触发按钮与确认按钮可能重叠，留出连点保护时间，取消和 Esc 始终可用。
      ok.disabled = tone === 'danger' || tone === 'warning';
      const timer = ok.disabled ? setTimeout(() => { ok.disabled = false; }, confirmDelayMs) : null;
      function finish(accepted) {
        if (!dialog.open || (accepted && ok.disabled)) return;
        clearTimeout(timer);
        close(dialog.id);
        resolve(accepted);
      }
      ok.onclick = () => finish(true);
      cancel.onclick = () => finish(false);
      open(dialog.id, cancel.onclick, action ? cancel : ok);
    });
    return pending;
  }

  function error(title, message) {
    return ask({ title, message, tone: 'error' });
  }

  return { open, close, ask, error, beginSave, endSave };
})();
