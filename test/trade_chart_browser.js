/* Two same-origin iframes share a real, isolated trade database and an offline market. */
(async function () {
  const chartFrame = document.getElementById('chart');
  const formFrame = document.getElementById('form');
  const day = document.body.dataset.day;
  const check = (ok, message) => { if (!ok) throw new Error(message); };
  const waitFor = async (fn, message) => {
    const until = performance.now() + 8000;
    do {
      const value = await fn();
      if (value) return value;
      await new Promise(resolve => setTimeout(resolve, 60));
    } while (performance.now() < until);
    throw new Error(message);
  };
  const api = async () => (await (await fetch('/api/trades?symbol=600000.SH&view=chart')).json()).trades;
  const instance = () => {
    const el = chartFrame.contentDocument.getElementById('chart-container');
    return el && chartFrame.contentWindow.echarts?.getInstanceByDom(el);
  };
  async function verifyBar(label, time, period, oldLabel) {
    const target = period === 'intraday' ? label : day + ' ' + label;
    const option = await waitFor(() => {
      const opt = instance()?.getOption();
      const points = opt?.series?.find(s => s.name === 'K线')?.markPoint?.data || [];
      const buys = points.filter(p => p.tradeSide === 'buy' && opt.xAxis[0].data[p.coord[0]] === target);
      return buys.length === 1 && opt;
    }, period + ' 的 ' + target + ' 应恰好有一个 B');
    const axis = option.xAxis[0].data;
    const index = axis.indexOf(target);
    const tip = option.tooltip[0].formatter([{dataIndex: index}]);
    for (const word of ['买入', day + ' ' + time, '100 股', '10 元']) {
      check(tip.includes(word), period + ' 柱提示缺少 ' + word + '：' + tip);
    }
    if (oldLabel) {
      const old = axis.indexOf(day + ' ' + oldLabel);
      check(old >= 0 && !option.tooltip[0].formatter([{dataIndex:old}]).includes('买入'), '旧柱仍有成交提示');
      check(!option.series[0].markPoint.data.some(p => p.tradeSide && p.coord[0] === old), '旧柱残留标记');
    }
    const chart = instance();
    chart.dispatchAction({type:'showTip', seriesIndex:0, dataIndex:index});
    await waitFor(() => chart.getDom().textContent.includes(day + ' ' + time), period + ' 实际悬浮框未显示 ' + time);
  }
  function checkMinutes(intraday = false) {
    const opt = instance().getOption();
    const axis = opt.xAxis[0].data;
    const idx = time => axis.indexOf((intraday ? '' : day + ' ') + time);
    const at = label => opt.series[0].markPoint.data.filter(p => p.coord[0] === idx(label)).map(p => p.label.formatter);
    const tip = i => opt.tooltip[0].formatter([{dataIndex:i}]);
    const both = tip(idx('10:02'));
    check(at('10:02').join('') === 'BS' && at('15:00').join('') === 'S', '同柱同向合并、方向分开及收盘标记');
    const lines = ['101 股', '102 股', '103 股'].map(q => both.indexOf(q));
    check(lines[0] >= 0 && lines[0] < lines[1] && lines[1] < lines[2] && both.includes('10.1254 元'),
      '同秒交易按原笔序逐笔展示精确成交价');
    check(both.includes(day + ' 10:01:00') && tip(idx('15:00')).includes(day + ' 15:00:00'), '整分与收盘边界');
    const allDisplayed = axis.map((_, i) => tip(i)).join(' ');
    check(![' 107 股', ' 112 股', ' 198 股'].some(q => allDisplayed.includes(q)), '无柱、午休与无时间记录不可吸附到邻柱');
  }
  async function checkLongTooltip(intraday) {
    const chart = instance();
    const win = chartFrame.contentWindow;
    const canvas = chart.getDom().querySelector('canvas');
    const rect = canvas.getBoundingClientRect();
    const opt = chart.getOption();
    const index = opt.xAxis[0].data.indexOf((intraday ? '' : day + ' ') + '10:06');
    const [x, y] = chart.convertToPixel({seriesIndex:0}, [index, 11]);
    // 直接在真实画布上悬停或点选，覆盖图表的事件路由、轴映射及 HTML 提示。
    for (const type of intraday ? ['mousedown','mouseup','click'] : ['mousemove']) {
      canvas.dispatchEvent(new win.MouseEvent(type, {
        clientX:Math.round(rect.left + x), clientY:Math.round(rect.top + y), bubbles:true,
      }));
    }
    const list = await waitFor(() => chart.getDom().querySelector('.trade-tip-scroll'),
      (intraday ? '手机点选' : '桌面悬浮') + '未显示可滚动的长明细 ' + [x,y,chart.getWidth(),chart.getHeight()]);
    check(list.children.length === 80 && list.clientHeight < list.scrollHeight, '80 笔完整可滚动');
    check(win.getComputedStyle(list).pointerEvents === 'auto' &&
      win.getComputedStyle(list.closest('.trade-axis-tooltip')).pointerEvents === 'none', '只有长清单接收手势');
    list.scrollTop = list.scrollHeight;
    check(list.scrollTop > 0 && list.lastElementChild.textContent.includes('1079 股') &&
      list.lastElementChild.getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1, '能查看最后一笔');
  }
  let result;
  try {
    const records = await api();
    const simple = records.find(row => row.type === 'simple');
    check(simple.entry_time === '10:03:27' && records.find(row => row.type === 'batch').legs[0].time === '09:57:12',
      '初始图表接口应返回单笔及每条批次明细的秒级时间');
    await verifyBar('10:04', '10:03:27', '1m');
    checkMinutes();
    await checkLongTooltip(false);
    const edit = await waitFor(() => formFrame.contentDocument.querySelector(
      '.row-actions button[onclick="openModal(' + simple.id + ')"]'), '交易页未载入');
    edit.click();
    const doc = formFrame.contentDocument;
    const input = doc.getElementById('t-entry-time');
    check(input.value === '10:03:27', '编辑器显示已存时间');
    await waitFor(() => doc.activeElement.id === 't-symbol-input', '单笔编辑器未完成打开与聚焦');
    input.closest('.trade-time-field').querySelector('.minute-lookup').click();
    const choice = await waitFor(() => doc.querySelector('.minute-options [data-minute="10:04"]'),
      '真实未复权价格查询未给出 10:04 成交分钟');
    check(choice.textContent.includes('10:04–10:05'), '按价查找应显示与图表相同的柱区间');
    choice.click();
    check(input.value === '10:04', '选择区间回填成交分钟');
    input.focus();
    input.value = '100415';
    input.dispatchEvent(new formFrame.contentWindow.Event('input', {bubbles:true}));
    input.blur();
    check(input.value === '10:04:15', '六位快捷输入应精确到秒');
    doc.getElementById('trade-save').click();
    await waitFor(async () => (await api()).find(row => row.id === simple.id).entry_time === '10:04:15',
      '编辑器未向 SQLite 保存新时间');
    await verifyBar('10:05', '10:04:15', '1m', '10:04');
    const button = id => chartFrame.contentDocument.getElementById('btn-' + id);
    button('full-history').click();
    await waitFor(() => instance().getOption().xAxis[0].data.includes(day + ' 09:58'), '补页缺少历史柱');
    check(instance().getOption().tooltip[0].formatter([{dataIndex:0}]).includes('09:57:12'), '补页未显示新载入的成交');
    await verifyBar('10:05', '10:04:15', '1m', '10:04');
    button('5m').click();
    await waitFor(() => instance()?.getOption()?.xAxis[0].data.includes(day + ' 10:10'), '5 分钟数据未载入');
    await verifyBar('10:05', '10:04:15', '5m');
    chartFrame.width = 390;
    await waitFor(() => chartFrame.contentWindow.innerWidth === 390, '手机视口尺寸');
    button('intraday').click();
    await verifyBar('10:05', '10:04:15', 'intraday');
    checkMinutes(true);
    await checkLongTooltip(true);
    button('1m').click();
    await verifyBar('10:05', '10:04:15', '1m', '10:04');
    const stock = chartFrame.contentDocument.getElementById('symbol-input');
    stock.value = '000002.SZ';
    button('refresh').click();
    await waitFor(() => {
      const opt = instance()?.getOption();
      return stock.value === '000002.SZ' && opt?.xAxis?.[0]?.data.includes(day + ' 10:05') &&
        !opt.series[0].markPoint?.data?.some(p => p.tradeSide);
    }, '切到无成交标的应清除所有旧 B/S');
    const clean = instance().getOption();
    check(!clean.tooltip[0].formatter([{dataIndex:0}]).includes('10:01:05'), '切股后残留上一只标的成交提示');
    result = {ok:true};
  } catch (error) {
    const opt = instance()?.getOption();
    result = {ok:false, error:String(error), axes:opt?.xAxis?.[0].data?.slice(0,8),
      points:opt?.series?.[0].markPoint?.data?.map(p=>[p.coord, p.value]),
      lookup:formFrame.contentDocument.querySelector('.minute-picker')?.textContent,
      toast:formFrame.contentDocument.querySelector('#toast')?.textContent};
  }
  await fetch('/trade-result', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(result)});
})();
