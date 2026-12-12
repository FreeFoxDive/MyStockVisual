/* 单笔与批次共用的交易所当地时间输入和分钟候选。 */
(function (global) {
  'use strict';

  function normalize(raw) {
    const value = raw.trim();
    if (!value) return '';
    const match = /^(\d{2})(\d{2})(\d{2})?$/.exec(value)
      || /^(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?$/.exec(value);
    if (!match || +match[1] > 23 || +match[2] > 59 || +(match[3] || 0) > 59) return null;
    return match.slice(1).filter(Boolean).map(part => part.padStart(2, '0')).join(':');
  }

  function attach(form, api, selectedStock) {
    let active;
    const cache = new Map();

    function closePicker() {
      if (active) active.panel.remove();
      active = null;
    }

    function clearError(input) {
      input.removeAttribute('aria-invalid');
      input.closest('.trade-time-field').querySelector('small')?.remove();
    }

    function format(input) {
      clearError(input);
      const value = normalize(input.value);
      if (value === null) {
        input.setAttribute('aria-invalid', 'true');
        const error = document.createElement('small');
        error.setAttribute('role', 'alert');
        error.textContent = '请输入有效时间，如 0935 或 09:35:12';
        input.closest('.trade-time-field').append(error);
        return false;
      }
      if (input.value !== value) {
        input.value = value;
        input.dispatchEvent(new Event('input', {bubbles: true}));
      }
      return true;
    }

    function validate(type, status) {
      closePicker();
      const fields = type === 'batch' ? form.querySelectorAll('#legs-list [data-trade-time]')
        : form.querySelectorAll(status === 'closed' ? '#t-entry-time, #t-exit-time' : '#t-entry-time');
      for (const input of fields) {
        if (format(input)) continue;
        const row = input.closest('.leg-row');
        if (row) row.open = true;
        input.focus();
        return false;
      }
      return true;
    }

    function loadDay(symbol, date) {
      const key = symbol + '/' + date;
      const now = Date.now();
      const cached = cache.get(key);
      if (cached && cached.until > now) return cached.promise;
      // 最近两天覆盖不同时区的当日；跨分钟可重新查询刚产生的柱。
      const recent = date >= new Date(now - 2 * 86400000).toISOString().slice(0, 10);
      const until = recent ? (Math.floor(now / 60000) + 1) * 60000 : Infinity;
      const query = new URLSearchParams({symbol, date});
      const promise = api('/api/trades/minute-bars?' + query).catch(error => {
        if (cache.get(key)?.promise === promise) cache.delete(key);
        throw error;
      });
      cache.set(key, {until, promise});
      if (cache.size > 48) cache.delete(cache.keys().next().value);
      return promise;
    }

    function current(picker) {
      return active === picker && picker.input.isConnected && !form.disabled
        && selectedStock()?.symbol === picker.symbol && picker.dateInput.value === picker.date;
    }

    function matchesPrefix(clock, prefix) {
      return clock.replace(':', '').startsWith(prefix);
    }

    function render(picker) {
      if (!current(picker) || !picker.intervals) return;
      const price = Number(picker.priceInput.value);
      const prefix = picker.filter.value.trim().replace(':', '');
      const matches = picker.intervals.filter(bar => bar.low <= price && price <= bar.high
        && (matchesPrefix(bar.start, prefix) || (bar.includeEnd && matchesPrefix(bar.end, prefix))));
      const fragment = document.createDocumentFragment();
      for (const bar of matches) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.minute = bar.start;
        if (bar.includeEnd) button.dataset.sessionClose = bar.end;
        button.textContent = (bar.auction ? bar.start + ' 集合竞价' : bar.start + '–' + bar.end)
          + '　' + bar.low + '–' + bar.high + ' 元';
        fragment.append(button);
      }
      picker.options.replaceChildren(fragment);
      picker.status.textContent = !(price > 0) ? '请输入成交价'
        : matches.length ? '匹配 ' + matches.length + ' 个分钟区间'
        : '没有匹配的分钟，可调整筛选或手填时间';
    }

    async function openPicker(button) {
      closePicker();
      if (form.disabled) return;
      const field = button.closest('.trade-time-field');
      const input = field.querySelector('[data-trade-time]');
      const row = field.closest('.leg-row');
      const scope = row || field.closest('fieldset.panel');
      const dateInput = scope.querySelector(row ? '[data-leg-field="date"]' : 'input[type=date]');
      const priceInput = scope.querySelector(row ? '[data-leg-field="price"]' : 'input[id$="-price"]');
      const date = dateInput.value;
      const stock = selectedStock();
      const panel = document.createElement('section');
      panel.className = 'minute-picker trade-edit-only';
      panel.setAttribute('aria-label', '按成交价找分钟');
      panel.innerHTML = '<header><strong>选择成交分钟</strong><button type="button" class="minute-close">收起</button></header>'
        + '<input type="text" aria-label="筛选成交分钟" placeholder="按时间缩小范围，如 10:3" autocomplete="off">'
        + '<div class="minute-status" role="status"></div><div class="minute-options"></div>';
      if (row) row.querySelector('.leg-fields').after(panel);
      else field.append(panel);
      const picker = {panel, input, scope, priceInput, dateInput, date, symbol: stock?.symbol,
        filter: panel.querySelector('input'), status: panel.querySelector('.minute-status'),
        options: panel.querySelector('.minute-options')};
      active = picker;
      panel.querySelector('.minute-close').onclick = () => { closePicker(); button.focus(); };
      picker.filter.oninput = () => render(picker);
      picker.options.onclick = event => {
        const choice = event.target.closest('button[data-minute]');
        if (!choice || !current(picker)) return;
        const minute = choice.dataset.minute, close = choice.dataset.sessionClose;
        const old = normalize(input.value);
        const keep = old?.slice(0, 5) === minute || (close && (old === close || old === close + ':00'));
        const prefix = picker.filter.value.trim().replace(':', '');
        input.value = keep ? old : (close && !matchesPrefix(minute, prefix) ? close : minute);
        input.dispatchEvent(new Event('input', {bubbles: true}));
        closePicker();
        input.focus();
      };
      panel.scrollIntoView({block: 'nearest'});
      const stockText = form.querySelector('#t-symbol-input').value;
      if (!stock || stockText !== stock.name + ' (' + stock.symbol + ')' || !date || !(Number(priceInput.value) > 0)) {
        picker.status.textContent = '请先选定股票并填写交易日期、成交价';
        return;
      }
      picker.status.textContent = '正在查找当日分钟行情…';
      try {
        const result = await loadDay(stock.symbol, date);
        if (!current(picker)) return;
        picker.intervals = [];
        for (const bar of result.bars) {
          const range = TradeBars.minuteInterval(stock.symbol, date, bar.time, {
            period: '1m', phase: result.phase, sessions: result.sessions,
          });
          if (range) picker.intervals.push({...bar, ...range});
        }
        render(picker);
      } catch (error) {
        if (current(picker)) picker.status.textContent = error.message + '，可手填时间';
      }
    }

    form.addEventListener('click', event => {
      const button = event.target.closest('.minute-lookup');
      if (button) openPicker(button);
    });
    form.addEventListener('focusout', event => {
      if (event.target.matches('[data-trade-time]')) format(event.target);
    });
    form.addEventListener('focusin', event => {
      if (active && !active.scope.contains(event.target)) closePicker();
    });
    form.addEventListener('input', event => {
      const target = event.target;
      if (target.matches('[data-trade-time]')) clearError(target);
      if (active && (target === active.dateInput || target.id === 't-symbol-input')) closePicker();
      else if (active && target === active.priceInput) render(active);
    });
    return {validate, reset() {
      closePicker();
      form.querySelectorAll('[data-trade-time][aria-invalid]').forEach(clearError);
    }};
  }

  global.TradeTimeInput = {attach, normalize};
})(globalThis);
