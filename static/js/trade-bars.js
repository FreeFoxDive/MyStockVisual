/* 成交时间采用交易所当地的墙钟时间。分钟行情标记与录入时的价格反查共用此区间。 */
(function (root) {
  'use strict';

  const mainland = /(?:^\d{6}$|\.(?:SH|SZ|BJ)$)/i;
  const cnSessions = [['09:30', '11:30'], ['13:00', '15:00']];
  const minutePeriods = {'1m': 1, '5m': 5, '15m': 15, '30m': 30, '60m': 60};

  function minutes(hm) {
    return Number(hm.slice(0, 2)) * 60 + Number(hm.slice(3, 5));
  }

  function hhmm(m) {
    return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  }

  function minuteInterval(symbol, day, label, {period = '1m', phase = 'end', sessions} = {}) {
    if (!day || !/^\d\d:\d\d$/.test(label)) return null;
    const step = minutePeriods[period];
    if (!step) return null;
    const isCN = mainland.test(symbol);
    const spans = sessions || (isCN ? cnSessions : []);
    if (!spans.length) return null;
    // 09:30 独立竞价柱记录开盘集合竞价成交。09:30:00 已进入连续交易首分钟。
    if (isCN && step === 1 && phase === 'end_with_auction' && label === '09:30') {
      return {start: '09:25', end: '09:26', auction: true, includeEnd: false};
    }
    const stamp = minutes(label);
    for (const [opened, closed] of spans) {
      const open = minutes(opened), close = minutes(closed);
      let start, end;
      if (phase === 'start') {
        if (stamp < open || stamp >= close) continue;
        start = stamp;
        end = Math.min(start + step, close);
      } else {
        if (stamp <= open || stamp > close) continue;
        // 港美股半日市、最后一根不足整周期的分钟柱，以实际收市截断。
        start = open + Math.floor((stamp - open - 1) / step) * step;
        end = Math.min(start + step, close);
        if (end !== stamp) continue;
      }
      return {start: hhmm(start), end: hhmm(end), auction: false, includeEnd: end === close};
    }
    return null;
  }

  function periodDay(date, period) {
    if (period === '1M') return date.slice(0, 7);
    if (period === '1w') {
      const day = new Date(date + 'T00:00:00Z');
      if (!Number.isFinite(day.getTime())) return '';
      day.setUTCDate(day.getUTCDate() - (day.getUTCDay() + 6) % 7);
      return day.toISOString().slice(0, 10);
    }
    return date;
  }

  function group(trades, symbol, period, bars, {day, phase, sessionsByDay = {}} = {}) {
    const grouped = new Map();
    if (!trades?.length || !bars?.length) return grouped;
    const minute = !!minutePeriods[period];
    const byDay = new Map();
    function collect(side, date, time, price, quantity, id) {
      if (!date || price == null || !Number.isFinite(Number(price))) return;
      date = String(date).replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3');
      const key = periodDay(date, period);
      const validTime = /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(time);
      if (minute && !validTime) return;
      const clock = validTime ? time : '';
      const sortTime = clock.length === 5 ? clock + ':00' : clock;
      if (!byDay.has(key)) byDay.set(key, []);
      byDay.get(key).push({side, date, time: clock, sortTime, price, quantity, id});
    }
    for (const t of trades) {
      if (t.type === 'batch') {
        for (const leg of t.legs || []) collect(leg.side, leg.date, leg.time, leg.price, leg.quantity, t.id);
      } else {
        collect('buy', t.entry_date, t.entry_time, t.entry_price, t.quantity, t.id);
        if (t.status === 'closed') collect('sell', t.exit_date, t.exit_time, t.exit_price, t.quantity, t.id);
      }
    }
    for (const legs of byDay.values()) {
      legs.sort((a, b) => a.date.localeCompare(b.date) || a.sortTime.localeCompare(b.sortTime) || a.id - b.id);
    }
    // 同源的新页若带开收盘边界，也补足同日早先只加载到盘中的页。不同源各用各的口径。
    const dayPhases = new Map();
    if (minute) {
      for (const bar of bars) {
        if (bar?.observed_phase) {
          dayPhases.set((day || bar.date.slice(0, 10)) + '/' + bar.timestamp_source, bar.observed_phase);
        }
      }
    }
    // 柱与逐笔均按时间递增；每笔只前进一次，不在 tooltip 的鼠标事件里扫描历史。
    const cursors = new Map();
    bars.forEach((bar, idx) => {
      if (!bar) return; // 分时盘中尚无数据的槽
      const stamp = bar.date || '';
      const date = day || stamp.slice(0, 10);
      const key = periodDay(date, period);
      const legs = byDay.get(key);
      if (!legs) return;
      if (!minute) {
        grouped.set(idx, legs);
        return;
      }
      const label = bar.time || stamp.slice(11, 16);
      const observed = dayPhases.get(date + '/' + bar.timestamp_source);
      const range = minuteInterval(symbol, date, label, {
        period, phase: observed || bar.timestamp_phase || phase || 'end_with_auction', sessions: sessionsByDay[date],
      });
      if (!range || bar.volume === 0) return;
      let cursor = cursors.get(key) || 0;
      const start = range.start + ':00', end = range.end + ':00';
      while (cursor < legs.length && legs[cursor].sortTime < start) cursor++;
      const from = cursor;
      while (cursor < legs.length && (legs[cursor].sortTime < end ||
             (range.includeEnd && legs[cursor].sortTime === end))) cursor++;
      if (cursor > from) grouped.set(idx, legs.slice(from, cursor));
      cursors.set(key, cursor);
    });
    return grouped;
  }

  root.TradeBars = {minuteInterval, group};
})(typeof window === 'undefined' ? globalThis : window);
