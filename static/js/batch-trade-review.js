/* 批次核对使用编辑器笔序（最新一笔在前）和本次编辑期间的稳定标识。 */
(function (global) {
  'use strict';

  const legFields = [
    ['side', '方向'], ['date', '日期'], ['time', '时间'], ['price', '价格'],
    ['quantity', '数量'], ['financing_rate', '资金'], ['reason', '理由'], ['note', '备注'],
  ];
  const riskFields = [['take_profit', '止盈价'], ['breakeven', '保本价'], ['stop_loss', '止损价']];
  const tradeTypes = {simple: '单笔买卖', batch: '批次', reverse_repo: '逆回购'};

  function text(value) {
    return value == null ? '' : String(value).trim();
  }

  function numberText(value, integer = false) {
    const raw = text(value);
    if (!raw || Number.isNaN(value)) return '';
    // 数量与 collectLegs() 一致，用 parseInt 后的整数提交。
    const number = integer ? parseInt(raw, 10) : Number(raw);
    return Number.isFinite(number) ? String(number) : raw;
  }

  // 编辑器倒序展示成交。还款先后不明时按原笔号提示，不能按缺时间的默认排序推定。
  function financingTimeIssue(legs) {
    const days = new Map();
    for (let i = legs.length - 1; i >= 0; i--) {
      const leg = legs[i];
      if (!leg.date) continue;
      if (!days.has(leg.date)) days.set(leg.date, []);
      days.get(leg.date).push(i);
    }
    for (const date of [...days.keys()].sort()) {
      const day = days.get(date);
      const financed = day.filter(i => legs[i].side === 'buy' && legs[i].financing_rate != null);
      if (!financed.length) continue;
      // 当天无卖出时，只有融资买入之间的先后影响未来还款顺序。
      const sold = day.some(i => legs[i].side === 'sell');
      const relevant = sold ? day : financed;
      const missing = relevant.filter(i => !text(legs[i].time));
      if (!missing.length || missing.length === relevant.length) continue;
      const numbers = missing.map(i => `第 ${legs.length - i} 笔`).join('、');
      const reason = sold ? '有融资买入和卖出' : '有多笔融资买入';
      return {
        index: missing[0],
        message: `${date} ${reason}，请补齐${numbers}的成交时间，以明确融资还款顺序。`,
      };
    }
    return null;
  }

  // 镜像 trades._ordered_batch_legs 和 batch_position。编辑器最新笔在前，
  // 先恢复原笔序，再按日期时间核算；同一时刻按原笔序，不重排草稿。
  function batchPosition(legs) {
    if (!legs.length) return null;
    const days = new Map();
    for (const leg of [...legs].reverse()) {
      const time = global.TradeTimeInput.normalize(leg.time || '');
      const price = Number(leg.price);
      const quantity = parseInt(leg.quantity, 10);
      if (!leg.date || time === null || !(quantity > 0) || !(price > 0) || !Number.isFinite(price)) return null;
      if (!days.has(leg.date)) days.set(leg.date, []);
      days.get(leg.date).push({time, stamp: (time || '00:00').padEnd(8, ':00'),
        price, delta: leg.side === 'buy' ? quantity : -quantity});
    }
    let held = 0, total = 0, average = 0;
    for (const date of [...days.keys()].sort()) {
      const recorded = days.get(date);
      let ordered = [...recorded].sort((a, b) => a.stamp.localeCompare(b.stamp));
      // 仅缺少时间且按午夜排会超卖时，保留未填时间的笔位，重排其余有时间的笔。
      let balance = held;
      if (ordered.some(leg => (balance += leg.delta) < 0) && recorded.some(leg => !leg.time)) {
        const timed = ordered.filter(leg => leg.time).values();
        ordered = recorded.map(leg => leg.time ? timed.next().value : leg);
      }
      for (const {price, delta} of ordered) {
        if (held + delta < 0) return null;
        // 只按真实成交加权，不含费用。减仓不改变均价，平仓后成本归零。
        held += delta;
        if (delta > 0) {
          total += price * delta;
          average = total / held;
        } else {
          total = held * average;
        }
      }
    }
    return {quantity: held, entry_price: Number(average.toFixed(4))};
  }

  function legValue(leg, key) {
    switch (key) {
      case 'price': return numberText(leg.price);
      case 'quantity': return numberText(leg.quantity, true);
      case 'financing_rate': return leg.side === 'buy' ? numberText(leg.financing_rate) : '';
      default: return text(leg[key]);
    }
  }

  function display(key, value, side) {
    if (key === 'financing_rate') {
      if (side === 'sell') return '不适用';
      return value ? `融资买入（年利率 ${Number((Number(value) * 100).toFixed(6))}%）` : '自有';
    }
    if (!value) return '未填';
    if (key === 'side') return value === 'buy' ? '买入' : value === 'sell' ? '卖出' : value;
    if (key === 'quantity') return value + ' 股';
    if (key === 'price') return value + ' 元';
    if (key === 'reason' || key === 'note') return '「' + value + '」';
    return value;
  }

  function legDescription(leg) {
    const fields = [];
    for (const [key, label] of legFields) {
      const value = legValue(leg, key);
      if (value || !['time', 'reason', 'note', 'financing_rate'].includes(key)) {
        fields.push(label + ' ' + display(key, value));
      }
    }
    return fields.join(' · ');
  }

  function changedLegFields(before, after) {
    const lines = [];
    for (const [key, label] of legFields) {
      const oldValue = legValue(before, key);
      const newValue = legValue(after, key);
      if (oldValue !== newValue) {
        lines.push(`${label} ${display(key, oldValue, before.side)} → ${display(key, newValue, after.side)}`);
      }
    }
    return lines;
  }

  function stockText(trade) {
    return [text(trade.name), text(trade.symbol).toUpperCase()].filter(Boolean).join(' ') || '未选';
  }

  function modelText(trade) {
    const id = numberText(trade.model_id);
    if (!id) return '无';
    return [text(trade.model_label), '#' + id].filter(Boolean).join(' ');
  }

  function changedTradeFields(before, after) {
    const lines = [];
    if (before.type !== after.type) {
      lines.push(`类型 ${tradeTypes[before.type]} → ${tradeTypes[after.type]}`);
    }
    if (stockText(before) !== stockText(after)) {
      lines.push(`股票 ${stockText(before)} → ${stockText(after)}`);
    }
    if (numberText(before.model_id) !== numberText(after.model_id)) {
      lines.push(`模型 ${modelText(before)} → ${modelText(after)}`);
    }
    const oldN = numberText(before.atr_n), newN = numberText(after.atr_n);
    if (oldN !== newN) {
      lines.push(`N（ATR） ${oldN || '未填'} → ${newN || '关闭吊灯'}`);
    }
    if (newN) return lines; // 派生价由服务端计算，不把隐藏的三价误报成删除。
    for (const [key, label] of riskFields) {
      const oldValue = numberText(before[key]);
      const newValue = numberText(after[key]);
      if (oldValue !== newValue) {
        lines.push(`${label} ${display('price', oldValue)} → ${display('price', newValue)}`);
      }
    }
    return lines;
  }

  function diff(before, after) {
    const changes = [];
    const tradeLines = changedTradeFields(before, after);
    if (tradeLines.length) changes.push({title: '交易设置', lines: tradeLines});

    const remaining = new Map(before.legs.map((leg, index) => [leg._reviewKey, {
      leg, number: before.legs.length - index,
    }]));
    after.legs.forEach((leg, index) => {
      const number = after.legs.length - index;
      const old = remaining.get(leg._reviewKey);
      if (!old) {
        changes.push({title: `新增第 ${number} 笔`, lines: [legDescription(leg)]});
        return;
      }
      remaining.delete(leg._reviewKey);
      const lines = changedLegFields(old.leg, leg);
      if (lines.length) changes.push({title: `第 ${number} 笔`, lines});
    });
    for (const {leg, number} of remaining.values()) {
      changes.push({title: `删除原第 ${number} 笔`, lines: [legDescription(leg)]});
    }
    if (changes.length && Number(after.atr_n) > 0) {
      if (!tradeLines.length) changes.unshift({title: '交易设置', lines: tradeLines});
      if (numberText(before.atr_n) === numberText(after.atr_n)) {
        tradeLines.push('保留 N（ATR） ' + numberText(after.atr_n));
      }
      const position = batchPosition(after.legs);
      if (position) tradeLines.push(position.quantity
        ? `持仓成交均价 ${position.entry_price} 元（不含费用）`
        : '已平仓，不触发吊灯监控');
    }
    return changes;
  }

  function conversion(before, body, modelLabel) {
    const lines = [`原 ${before.legs.length} 笔明细将移除。`];
    const financed = before.legs.filter(leg => leg.side === 'buy' && leg.financing_rate != null).length;
    if (financed) lines.push(`其中 ${financed} 笔融资买入的原计息记录也将移除。`);
    if (before.atr_n != null && body.atr_n == null) {
      lines.push(`N（ATR） ${numberText(before.atr_n)} → 关闭吊灯`);
    }
    if (body.type === 'reverse_repo') {
      lines.push(`逆回购代码 ${body.symbol}`,
        `成交利率 ${numberText(body.entry_price)}% · 本金 ${numberText(body.quantity)} 元`,
        `买入日期 ${body.entry_date} · 计息天数 ${body.repo_days} 天`);
      if (text(body.entry_reason)) lines.push('理由 ' + display('reason', text(body.entry_reason)));
    } else {
      const closed = body.status === 'closed';
      lines.push(`股票 ${stockText(body)} · ${closed ? '已平仓' : '持仓中'}`,
        `数量 ${display('quantity', numberText(body.quantity))} · 模型 ${modelText({...body, model_label: modelLabel})}`);
      lines.push('资金 ' + display('financing_rate', numberText(body.financing_rate)));
      const sides = closed ? [['entry', '买入'], ['exit', '卖出']] : [['entry', '买入']];
      for (const [key, label] of sides) {
        const stamp = [body[key + '_date'], body[key + '_time']].filter(Boolean).join(' ');
        lines.push(`${label}价 ${display('price', numberText(body[key + '_price']))} · ${label}日期 ${stamp || '未填'}`);
        const reason = text(body[key + '_reason']);
        const note = text(body[key + '_note']);
        if (reason) lines.push(label + '理由 ' + display('reason', reason));
        if (note) lines.push(label + '理由补充 ' + display('note', note));
      }
      if (body.atr_n != null) {
        lines.push('N（ATR） ' + numberText(body.atr_n));
      } else if (riskFields.some(([key]) => numberText(body[key]))) {
        lines.push(riskFields.map(([key, label]) => label + ' ' + display('price', numberText(body[key]))).join(' · '));
      } else {
        lines.push('风控价格 未填');
      }
    }
    return [{title: '批次 → ' + tradeTypes[body.type], lines}];
  }

  function render(changes, container) {
    container.replaceChildren();
    for (const {title, lines} of changes) {
      const section = document.createElement('section');
      section.className = 'batch-change';
      const heading = document.createElement('strong');
      heading.textContent = title;
      section.append(heading);
      for (const line of lines) {
        const p = document.createElement('p');
        p.textContent = line;
        section.append(p);
      }
      container.append(section);
    }
  }

  global.BatchTradeReview = {batchPosition, financingTimeIssue, diff, conversion, render};
})(typeof window !== 'undefined' ? window : globalThis);
