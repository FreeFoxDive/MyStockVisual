/* Test both hand-off paths with genuine ECharts canvases and browser-native postMessage. */
(async () => {
  const w = document.getElementById('host').contentWindow;
  const el = id => w.document.getElementById(id);
  const assert = (ok, msg) => { if (!ok) throw Error(msg); };
  const wait = async (label, fn) => {
    for (let i = 0; i < 200; i++) {
      if (fn()) return;
      await new Promise(resolve => setTimeout(resolve, 30));
    }
    throw Error(label + ': ' + [el('rc-error')?.textContent, el('toast-box')?.textContent].join(' '));
  };
  function drag(x, y, x2, y2) {
    const stage = el('rc-stage');
    const rect = stage.getBoundingClientRect();
    const mapper = w.drawMapper();
    stage.setPointerCapture = () => {}; // 合成 PointerEvent 没有物理设备 ID。
    const event = (type, cx, cy) => stage.dispatchEvent(new w.PointerEvent(type, {
      isPrimary:true, pointerId:1, button:0, bubbles:true, cancelable:true,
      clientX:rect.left + cx / mapper.W * rect.width, clientY:rect.top + cy / mapper.H * rect.height,
    }));
    event('pointerdown', x, y);
    event('pointermove', x2, y2);
    event('pointerup', x2, y2);
  }
  const report = data => fetch('/capture-report', {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data),
  });
  try {
    await wait('图表加载失败', () => w.drawCtx?.()?.n === 15 && w.drawMapper()?.W > 50
      && w.getSelected && w.document.readyState === 'complete');
    await wait('等待原图画线', () => { w.selectDrawing('existing'); return w.getSelected(); });
    await wait('等待原图统计圈', () => w.MacdDraw?.snapshot()?.length===4);
    w.selectDrawing(null);
    const {user_id} = await w.ReviewIO.request('reviews/preferences');
    for (const k of ['impulse','channel','cross','volume','macd']) el('chk-'+k).checked = true;
    const mapper = w.drawMapper();
    const chart = w.echarts.getInstanceByDom(el('chart-container'));
    // 对照私有标记所在的画布实际像素，不能仅检查传出的元数据。
    chart.setOption({series:[{name:'K线', markPoint:{animation:false, data:[
      {tradeSide:'buy',coord:[7,10.5], symbol:'circle',symbolSize:50,
        label:{show:false},itemStyle:{color:'#ff00ff'}},
    ]}, markLine:{animation:false, data:[{yAxis:10.9,lineStyle:{color:'#ff00ff',width:5}}]}}]});
    const markers = canvas => {
      const rgba = canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
      for (let i=0; i<rgba.length; i+=4) {
        if (rgba[i]===255 && rgba[i+1]===0 && rgba[i+2]===255) return true;
      }
      return false;
    };
    assert(markers(chart.renderToCanvas({pixelRatio:2})), '未放入模拟交易标记');
    el('btn-review-capture').click();
    // Freeze and restore are synchronous. Verify before the next quote repaint
    // can replace the artificial test markers while IndexedDB opens.
    assert(markers(chart.renderToCanvas({pixelRatio:2})), '截图后主页标记没有还原');
    await wait('首次截取失败', () => !el('rc-open').disabled);
    assert(!markers(el('rc-stage').firstElementChild), '成交标记或风控线进入底图');
    assert(el('rc-interval').getAttribute('aria-pressed') === 'true', '日线应默认区间');
    const last = w.drawCtx().bars[10];
    const oldClose = last.close;
    last.close = 111;
    drag(mapper.x(10), mapper.grid.bottom + 8, mapper.x(4), mapper.grid.top + 5);
    assert(el('rc-status').textContent.includes('7 根'), el('rc-status').textContent);
    let child;
    w.addEventListener('message', e => {
      if (e.data?.type === 'review-ready') child = e.source;
    });
    const page = id => child.document.getElementById(id);
    async function exchange(historyOnly=false) {
      child = null;
      el('rc-open').click();
      await wait('新页未收到选区', () => child && !el('review-capture').open);
      assert(!child.location.hash && !child.opener,'交接后未解除原页关联');
      if (!historyOnly) assert(!page('desk').hidden,'未打开编辑器');
    }
    async function saveAndRead() {
      page('save').click();
      await wait('保存失败', () => child.location.hash.startsWith('#id='));
      assert(/^#id=L[a-f0-9]{32}$/.test(child.location.hash),'未使用本地稿件编号');
      const result = await w.ReviewIO.open(child.location.hash.slice(4),user_id);
      child.close();
      return result.doc;
    }
    await exchange();
    assert(page('scrub').value === '7' && page('scrub').max === '11','播放起点错误');
    assert(page('symbol').textContent.includes('600000.SH'),'复盘标的错误');
    const series = child.echarts.getInstanceByDom(page('chart')).getOption().series;
    const line = key => series.find(s=>s.name===key);
    assert(series.filter(s=>/^[+-]\dATR$/.test(s.name)).length===6,'未绘制 ATR 通道');
    assert(line('K').data[0].itemStyle?.color,'动力系统未着色');
    assert(line('VOL_MA5').data[0]===1000,'未带入成交量均线');
    assert(line('K').markPoint.data.some(p=>p.name==='金叉'),'缺少 MA 金叉');
    assert(line('MACD_DIF').markPoint.data.some(p=>p.name==='金叉'),'缺少 MACD 金叉');
    const tooltip=child.echarts.getInstanceByDom(page('chart')).getOption().tooltip[0].formatter;
    assert(tooltip([{axisIndex:line('MACD').yAxisIndex,dataIndex:4}]).includes('● 背驰'),'复盘未带入统计圈背驰');
    const data = await saveAndRead();
    assert(data.bars.length === 7 && data.warmup.length === 4 && data.future.length === 4, '区间划分');
    assert(data.bars[6].close === oldClose, '报价改变了冻结行情');
    last.close = oldClose;
    assert(data.objects[0]?.reference && data.objects[0].points[0].time === '2026-10-05',
      '跨边界画线未裁剪 ' + JSON.stringify(data.objects));
    assert(data.objects[0].id !== 'existing', '复用原画线 ID');
    const complete=data.objects.filter(o=>o.type==='macdEllipse');
    assert(complete.length===2 && complete[1].refs.red===complete[0].id &&
      !JSON.stringify(complete).includes('live-'),'统计圈需排除跨界部分并重建引用');
    el('btn-review-capture').click();
    await wait('次周期截取失败', () => !el('rc-open').disabled);
    drag(mapper.x(10), mapper.grid.bottom, mapper.x(4), mapper.grid.top + 5);
    el('rc-period').value = '1m';
    el('rc-period').dispatchEvent(new w.Event('change'));
    await exchange(true);
    const historyInput = key => page('rh').querySelector('[data-id="' + key + '"]').value;
    assert(page('rh').open && historyInput('symbol') === '600000.SH' && historyInput('period') === '1m',
      '次周期查询未带入标的或周期');
    assert(historyInput('start') === '2026-10-05' && historyInput('end') === '2026-10-11',
      '次周期查询未带入起止日期');
    child.close();
    el('btn-review-capture').click();
    await wait('再次截取失败', () => !el('rc-open').disabled);
    el('rc-image').click();
    drag(302, 310, 202, 210);
    const expected = el('rc-status').textContent;
    assert(/^20[01] × 20[01] 像素$/.test(expected), expected);
    document.getElementById('host').width = 390;
    await wait('转屏适配', () => el('rc-stage').clientWidth <= 390);
    assert(el('rc-status').textContent === expected,'转屏改变选区');
    await exchange();
    assert(child.document.body.classList.contains('photo'),'截图错误进入了回放模式');
    const doc = await saveAndRead();
    assert(!doc.symbol && !doc.name, '截图未移除标的');
    const img = new Image();
    img.src = doc.image;
    await img.decode();
    assert(expected === img.width + ' × ' + img.height + ' 像素', '底图未裁剪');
    el('btn-review-capture').click();
    await wait('窄屏截取失败', () => !el('rc-open').disabled);
    el('rc-image').click();
    w.open = () => null;
    el('rc-open').click();
    assert(el('review-capture').open && !el('rc-save').hidden, '弹窗拦截应保留选区');
    el('rc-save').click();
    await wait('截图保存失败', () => !el('review-capture').open);
    const list = await w.ReviewIO.request('reviews', user_id);
    assert(list.items.filter(x => x.kind === 'image').length === 2,'拦截重试保存失败');
    const prefs=await w.ReviewIO.request('reviews/preferences');
    assert(prefs.preferences.captureDesktop?.preset==='follow','截取偏好未在本机保存');
    assert(!w.document.querySelector('#rc-stage canvas'), '取消后仍保留画布');
    el('btn-review-capture').click();
    el('rc-image').click();
    assert(el('rc-download').disabled && el('rc-open').disabled, '账号未确认时允许了导出');
    await wait('确认账号后仍无法下载截图', () => !el('rc-download').disabled);
    w.dispatchEvent(new w.Event('visual-review-locked'));
    assert(!el('review-capture').open && !w.document.querySelector('#rc-stage canvas'),
      '账号切换后仍保留截取浮层或画布');
    assert(['btn-review-capture','rc-open','rc-save','rc-download'].every(id=>el(id).disabled),
      '账号切换后仍可截取或导出');
    await report({ok:true});
  } catch (err) {
    await report({error:String(err), stack:err.stack, hint:el('rc-error')?.textContent});
  }
})();
