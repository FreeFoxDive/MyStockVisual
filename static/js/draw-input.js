/* Drawing gestures own the native event before ECharts/zrender sees it. */
(function(root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.DrawInput = factory();
})(typeof self !== 'undefined' ? self : this, function() {
  'use strict';
  function bind(el, api) {
    let active = null, suppressUntil = 0, mouseReleased = false;
    const listeners = [];
    const on = (type, fn) => {
      el.addEventListener(type, fn, {capture: true, passive: false});
      listeners.push([type, fn]);
    };
    const stop = e => { e.preventDefault(); e.stopImmediatePropagation(); };
    // 复盘编辑区与属性面板共用父节点。原生控件的操作不属于图表，也不应被
    // 上一次画线的兼容事件去重窗口吞掉（尤其是键盘或触屏触发的 click）。
    const control = e => !active && e.target?.closest?.('button,select,input,textarea,[data-draw-control]');
    const eventAt = e => {
      const r = el.getBoundingClientRect();
      return {offsetX: (e.clientX - r.left) * el.clientWidth / r.width,
        offsetY: (e.clientY - r.top) * el.clientHeight / r.height, event: e};
    };
    const release = id => {
      try {
        if (el.hasPointerCapture(id)) el.releasePointerCapture(id);
      } catch (err) { /* pointer already gone */ }
    };
    function cancel(opts) {
      if (!active) return;
      const old = active;
      active = null;
      // 第二指要把后续 touch 交给图表做捏合，不能再挡 500ms。
      suppressUntil = opts && opts.handoff ? 0 : Date.now() + 500;
      api.cancel();
      release(old.id);
    }
    on('pointerdown', e => {
      if (control(e)) return;
      if (active && e.pointerId !== active.id) {
        cancel({handoff: true}); // 取消未确认的落点，放行捏合。
        return;
      }
      if (e.button !== 0 || e.isPrimary === false) return;
      // 新手势及其兼容鼠标/触摸事件不属于上一次捕获。
      suppressUntil = 0;
      mouseReleased = false;
      if (!api.enabled()) return;
      const ev = eventAt(e);
      if (!api.owns(ev)) return;
      try { el.setPointerCapture(e.pointerId); }
      catch (err) { return; } // InvalidPointerId: 不接管，留给图表。
      stop(e);
      active = {id: e.pointerId, key: api.key(), deferred: e.pointerType === 'touch' && api.creating()};
      suppressUntil = Date.now() + 500;
      if (active.deferred) api.move(ev);
      else api.down(ev);
    });
    on('pointermove', e => {
      if (!active) return;
      stop(e);
      if (e.pointerId !== active.id) return;
      if (!api.enabled() || api.key() !== active.key) { cancel(); return; }
      api.move(eventAt(e));
    });
    on('pointerup', e => {
      if (!active) return;
      stop(e);
      if (e.pointerId !== active.id) return;
      if (!api.enabled() || api.key() !== active.key) { cancel(); return; }
      const old = active;
      const ev = eventAt(e);
      api.move(ev);
      if (old.deferred) api.down(ev); // Touch can refine the point until release.
      active = null; // 先结束手势，up 里切工具时 cancel 才是空操作。
      suppressUntil = Date.now() + 500;
      mouseReleased = e.pointerType === 'mouse';
      release(old.id);
      api.up(ev, old.deferred);
    });
    on('pointercancel', e => { if (active && e.pointerId === active.id) { stop(e); cancel(); } });
    on('lostpointercapture', e => { if (active && e.pointerId === active.id) cancel(); });
    // 指针捕获会把 dblclick 发到图表外层，折线需在这里定稿。
    on('dblclick', e => { if (!control(e) && api.enabled() && api.doubleClick?.()) stop(e); });
    // zrender listens to mouse/touch as well as pointer events on some browsers.
    // Block their compatibility stream so one gesture cannot create two points.
    ['mousedown', 'mousemove', 'mouseup', 'click', 'touchstart', 'touchmove', 'touchend', 'touchcancel'].forEach(type => {
      on(type, e => {
        if (control(e)) return;
        // 鼠标松手后立刻放行无按键的悬停，让 zrender 跟踪下一折点。
        // 触屏、笔和取消操作仍保留完整的兼容事件去重窗口。
        const hover = mouseReleased && type === 'mousemove' && !e.buttons && !e.sourceCapabilities?.firesTouchEvents;
        if (active || (!hover && Date.now() < suppressUntil)) stop(e);
      });
    });
    return {cancel, dispose() { cancel(); listeners.forEach(([type, fn]) => el.removeEventListener(type, fn, true)); }};
  }
  return {bind};
});
