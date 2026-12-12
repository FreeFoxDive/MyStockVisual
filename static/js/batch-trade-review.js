/* 批次核对使用编辑器笔序（最新一笔在前）和本次编辑期间的稳定标识。 */
(function (global) {
  'use strict';

  const legFields = [
    ['side', '方向'], ['date', '日期'], ['time', '时间'], ['price', '价格'],
    ['quantity', '数量'], ['reason', '理由'], ['note', '备注'],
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

  function legValue(leg, key) {
    switch (key) {
      case 'price': return numberText(leg.price);
      case 'quantity': return numberText(leg.quantity, true);
      default: return text(leg[key]);
    }
  }

  function display(key, value) {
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
      if (value || !['time', 'reason', 'note'].includes(key)) {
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
        lines.push(`${label} ${display(key, oldValue)} → ${display(key, newValue)}`);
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
    return changes;
  }

  function conversion(before, body, modelLabel) {
    const lines = [`原 ${before.legs.length} 笔明细将移除。`];
    if (body.type === 'reverse_repo') {
      lines.push(`逆回购代码 ${body.symbol}`,
        `成交利率 ${numberText(body.entry_price)}% · 本金 ${numberText(body.quantity)} 元`,
        `买入日期 ${body.entry_date} · 计息天数 ${body.repo_days} 天`);
      if (text(body.entry_reason)) lines.push('理由 ' + display('reason', text(body.entry_reason)));
    } else {
      const closed = body.status === 'closed';
      lines.push(`股票 ${stockText(body)} · ${closed ? '已平仓' : '持仓中'}`,
        `数量 ${display('quantity', numberText(body.quantity))} · 模型 ${modelText({...body, model_label: modelLabel})}`);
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

  global.BatchTradeReview = {diff, conversion, render};
})(typeof window !== 'undefined' ? window : globalThis);
