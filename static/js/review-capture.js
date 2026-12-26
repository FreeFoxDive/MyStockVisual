/* 全屏截取使用一次同步快照。其后选区、渲染和发往新页的数据均不再读取行情状态。 */
(function () {
  'use strict';

  const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));
  const bound = (x, y, w, h) => ({ x: clamp(x, 0, w), y: clamp(y, 0, h) });
  const ordered = (a, b) => [Math.min(a, b), Math.max(a, b)];
  const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    n => n.toString(16).padStart(2, '0')).join('');

  // 分别按横纵方向的实际像素比换算。只裁出框内范围，未裁底图始终不离开本页。
  function pixels(box, frame) {
    const sx = frame.canvas.width / frame.width, sy = frame.canvas.height / frame.height;
    const x = Math.floor(box.x1 * sx), y = Math.floor(box.y1 * sy);
    return {
      x, y, w: Math.min(frame.canvas.width, Math.ceil(box.x2 * sx)) - x,
      h: Math.min(frame.canvas.height, Math.ceil(box.y2 * sy)) - y,
    };
  }

  function realWindow(projection, n) {
    if (!projection || n < 1) return null;
    const { left, right } = projection.grid;
    const start = Math.max(0, Math.ceil(projection.idxAt(left) - 1e-6));
    const end = Math.min(n - 1, Math.floor(projection.idxAt(right) + 1e-6));
    return start <= end ? { start, end } : null;
  }

  function intervalBox(frame, from, to) {
    const { mapper, range, bottom } = frame;
    if (!range) return null;
    const [a, b] = ordered(from, to);
    if (a > range.end || b < range.start) return null;
    const start = clamp(a, range.start, range.end);
    const end = clamp(b, range.start, range.end);
    const x1 = Math.max(mapper.grid.left, mapper.x(start - .5));
    const x2 = Math.min(mapper.grid.right, mapper.x(end + .5));
    return { start, end, x1, x2, y1: mapper.grid.top, y2: bottom };
  }

  function pickInterval(frame, x1, x2) {
    return intervalBox(frame, Math.round(frame.mapper.idxAt(x1)), Math.round(frame.mapper.idxAt(x2)));
  }

  function shift(box, dx, dy, frame) {
    if (box.start != null) {
      const delta = clamp(Math.round(frame.mapper.idxAt(dx) - frame.mapper.idxAt(0)),
        frame.range.start - box.start, frame.range.end - box.end);
      return intervalBox(frame, box.start + delta, box.end + delta);
    }
    dx = clamp(dx, -box.x1, frame.width - box.x2);
    dy = clamp(dy, -box.y1, frame.height - box.y2);
    return { x1: box.x1 + dx, y1: box.y1 + dy, x2: box.x2 + dx, y2: box.y2 + dy };
  }

  // 原图中未进入加载窗口的日期不能按相对偏移猜位置。只有显式的未来锚点可越过末柱。
  function freezeDrawing(drawing, map, period, bucket) {
    const points = [];
    for (const point of drawing.points) {
      const index = point.t == null ? map.dates.length - 1 + point.off
        : map.map[point.t] ?? map.bucket?.[bucket(point.t, period)];
      if (!Number.isFinite(index) || !Number.isFinite(point.p)) return null;
      const future = point.t == null && point.off > 0;
      points.push({ index: index + (point.subBar || 0), price: point.p, future });
    }
    const type = ({
      trend: 'line', ray: 'ray', hline: 'horizontal', vline: 'vertical', poly: 'polyline',
      fib: 'fibonacci', arrow: 'arrow', channel: 'channel', regression: 'regression',
      rect: drawing.rectKind === 'normal' ? 'rect' : 'pivot',
      position: drawing.dir || (points[1]?.price >= points[0]?.price ? 'long' : 'short'), text: 'text',
    })[drawing.type];
    if (!type || !points.length) return null;
    const { color, width, dash } = drawing.style;
    const style = { color, width, dash: dash ? 'dashed' : 'solid', opacity: 1, size: 14 };
    // 只保留编辑所需字段。监控、原图 id 和跨周期引用一概不复制。
    return { type, points, style, text: type === 'text' ? drawing.text || '' : '' };
  }

  // 统计圈不能像普通矩形一样裁短。先给完整的圈分配副本 ID，再分别绑定红绿参照。
  function captureMacd(frame, box) {
    if (!frame.macdEllipses?.length) return [];
    const drawings = typeof module==='object' ? require('./drawings.js') : Drawings;
    const key = t => drawings.periodBucket(t,frame.period) ?? t;
    const bars = frame.bars.slice(box.start-frame.offset, box.end-frame.offset+1);
    const index = new Map(bars.map((b,i)=>[key(b.time),i]));
    const adjust = ['none','hfq'].includes(frame.adjust) ? frame.adjust : 'forward';
    const copies = new Map();
    for (const o of frame.macdEllipses) {
      if (o.adjust!==adjust) continue;
      const a=index.get(key(o.start)), b=index.get(key(o.end));
      if (a==null || b==null || b<a) continue;
      // 连续段从首柱按已揭示行情推演，不能把尚未揭示的最终段尾写入锚点或可见进度。
      const last = o.mode==='wave' ? a : b;
      copies.set(o.id, {id:newKey(),type:'macdEllipse',period:frame.period,adjust,
        start:bars[a].time,end:bars[last].time,progress:last+1,mode:o.mode,color:o.color,
        ...(o.reverse?{reverse:true}:{}),refs:{}});
    }
    for (const o of frame.macdEllipses) {
      const copy=copies.get(o.id);
      if (!copy) continue;
      for (const color of ['red','green']) {
        const ref=o.refs?.[color];
        if (ref) copy.refs[color]=copies.get(ref)?.id ?? '@missing';
        // 自动参照完整时继续动态比较。若缺数或被裁掉，不能让副本跳到更早的圈。
        else if (o.autoRefs?.[color] && !copies.has(o.autoRefs[color])) copy.refs[color]='@missing';
      }
    }
    return [...copies.values()];
  }

  function clipObjects(frame, box, warmup, chanLines) {
    const { start, end } = box;
    const { mapper, bars, offset } = frame;
    const output = [];
    // 原图末端的留白可能已有连续的分钟合成柱。只把已投影的时间绑定到中枢锚点，
    // 不向复盘行情插入合成柱，纯预测区仍相对最后一个已知槽定位。
    const slots = new Map(), liveTimes = new Map(), frozenTimes = new Map();
    if (end === frame.total-1) for (const line of chanLines) {
      for (const [delta,date,through] of line.previewTimes || []) {
        slots.set(end+delta,date);
        if (!line.until) liveTimes.set(date,through);
        else if (!frozenTimes.has(date) || frozenTimes.get(date)>through) frozenTimes.set(date,through);
      }
    }
    let last = end;
    while (slots.has(last+1)) last++;
    const anchor = ({ index, price }, pivot) => {
      const base = Math.min(Math.floor(index), pivot ? last : end);
      const p = { time: base>end ? slots.get(base) : bars[base - offset].time, price, index: index - start };
      if (index > base) p.offset = index - base;
      return p;
    };
    function emit(o, points, reference = false) {
      // 在区间内部另设回放起点时，尚未发生的锚点不能借图层或参考线透露走势。
      const pivot = o.type === 'pivot';
      const right = Math.max(...points.map(p => p.index));
      const progress = 1 + Math.min(pivot ? last : end, Math.ceil(right)) - start;
      const copy = { ...o, id: newKey(), period: frame.period, points: points.map(p=>anchor(p,pivot)), progress };
      if (pivot) {
        copy.sourcePivot = true;
        const date = slots.get(start+progress-1);
        const through = liveTimes.get(date) ?? frozenTimes.get(date);
        if (through) copy.pivotThrough = through;
      }
      if (reference) { copy.reference = true; copy.locked = true; }
      // 左裁的锁定中枢仍以可见锚点绘制。判断预热区内的笔时沿用原框宽度，
      // 仅保存相对选区首柱的左边界，预热区之前的数据与坐标均不带入。
      if (reference && o.type === 'pivot' && warmup > 0)
        copy.pivotLeft = Math.max(-warmup, Math.min(...o.points.map(p => p.index)) - start);
      output.push(copy);
    }
    function segment(o, a, b, ray) {
      if (a.index > b.index) [a, b] = [b, a];
      if (a.index === b.index || (b.index <= start && !ray)) return;
      // 在原始投影空间做交点计算，保留对数坐标的几何意义。
      const at = i => ({
        index: i,
        price: mapper.priceAt(mapper.y(a.price)
          + (mapper.y(b.price) - mapper.y(a.price)) * (i - a.index) / (b.index - a.index)),
      });
      const right = ray ? end : b.index;
      if (right <= start) return;
      emit({ ...o, type: 'line' }, [at(Math.max(a.index, start)), at(right)], true);
    }
    for (const o of frame.drawings) {
      const pts = o.points;
      if (pts.some(p => p.future ? end !== frame.total - 1 : p.index > end)) continue;
      if (pts.every(p => p.index >= start)) {
        emit(o, pts);
      } else if (o.type === 'horizontal') {
        emit(o, [{ ...pts[0], index: start }], true);
      } else if (o.type === 'rect' || o.type === 'pivot') {
        if (pts.some(p => p.index > start))
          emit(o, pts.map(p => ({ ...p, index: Math.max(p.index, start) })), true);
      } else if (['line', 'arrow', 'ray', 'polyline'].includes(o.type)) {
        for (let i = 1; i < pts.length; i++) segment(o, pts[i - 1], pts[i], o.type === 'ray');
      }
    }
    return output.concat(captureMacd(frame,box));
  }

  function payload(frame, box, flags, period) {
    const a = box.start - frame.offset, b = box.end - frame.offset;
    const start = frame.bars[a].time, end = frame.bars[b].time;
    const { symbol, name } = frame;
    const { draw, ...indicators } = flags;
    if (!indicators.ma) indicators.annualMa = false;
    if (period) {
      return { type: 'history', symbol, name, start: start.slice(0, 10), end: end.slice(0, 10), period,
        studies: { indicators, maPeriods: frame.maPeriods, bollParams: frame.bollParams, logScale: frame.logScale } };
    }
    const slot = t => ChanLines.slot(t, frame.period);
    const chanLines = draw ? (frame.chanLines || []).filter(l =>
      slot(l.start) <= slot(end) && (!l.until || slot(l.until) >= slot(start))) : [];
    let low = Math.max(0, a - 249);
    let index;
    if (chanLines.length) {
      // 周、月 K 线会改标到期内最新交易日。选区、预热与回放统一按所属周期定位。
      index = new Map(frame.bars.map((bar,i) => [slot(bar.time), i]));
      for (const line of chanLines) {
        const origin = index.get(slot(line.start));
        if (origin == null || a - origin > 4998) throw Error('缠论起点超出复盘预热区，请扩大选区或取消画线图层');
        low = Math.min(low, Math.max(0, origin - 2));
      }
    }
    let high = Math.min(frame.bars.length, b + 513);
    // 续接会核对缓存最后一根的收盘价。未收盘末柱只在用户选中时保留为快照，
    // 否则用上一根已收盘柱作接缝，续接时再读取末柱。
    if (frame.incomplete && frame.offset + high === frame.total && high > b + 1) high--;
    // 冻结断点只去掉预热区左侧已结束的部分，跨页或尚未读入的时间锚点仍要保留。
    // 只有旧版的下标范围需要按稿件重定位。
    const base = frame.offset + low, first = chanLines.length && slot(frame.bars[low].time);
    for (const [i,line] of chanLines.entries()) {
      const copy = chanLines[i] = {...line};
      const boundary = line.frozenPrefix?.length ? slot(line.frozenPrefix[0]) : first;
      if (line.frozenOverrides) {
        // 只有原样保存在预热、选区或预读区的收盘柱才可省略。续播重取的槽可能发生更正。
        copy.frozenOverrides = line.frozenOverrides.filter(([time,h,l,hist,dif])=>{
          const key=slot(time), j=index.get(key);
          if (key<boundary) return false;
          if (j==null || j<low || j>=high || (frame.incomplete && frame.offset+j===frame.total-1)) return true;
          const bar=frame.bars[j];
          return bar.high!==h || bar.low!==l || bar.macd_hist!==hist || bar.macd_dif!==dif || bar.macd_pending;
        });
        if (!copy.frozenOverrides.length) delete copy.frozenOverrides;
      }
      if (line.frozenGaps) {
        copy.frozenGaps = line.frozenGaps.filter(([left,right])=>
          right ? slot(right)>boundary : slot(left)>=boundary);
        if (!copy.frozenGaps.length) delete copy.frozenGaps;
      } else if (line.missingRanges) {
        copy.missingRanges = line.missingRanges
          .map(([a,b])=>[Math.max(0,a-base),Math.min(high-low,b-base)])
          .filter(([a,b])=>a<b);
        if (!copy.missingRanges.length) delete copy.missingRanges;
      }
    }
    const firstDay = frame.bars[low].time.slice(0, 10), lastDay = frame.bars[high - 1].time.slice(0, 10);
    const within = days => days && Object.fromEntries(Object.entries(days)
      .filter(([day]) => day >= firstDay && day <= lastDay));
    return {
      type: 'interval', source: 'chart', symbol, name, period: frame.period,
      capturedAt: frame.capturedAt, adjust: frame.adjust, start, end,
      bars: frame.bars.slice(a, b + 1), warmup: frame.bars.slice(low, a),
      warmupCloses: low===0 && a<249 ? frame.warmupCloses?.slice(a-249) : undefined,
      future: frame.bars.slice(b + 1, high), objects: draw ? clipObjects(frame, box, a-low, chanLines) : [],
      ...(chanLines.length?{chanLines:chanLines.map(({previewTimes,...line})=>line),
        chanMode:'source',chanVersion:ChanAnalysis.VERSION}:{}),
      indicators, maPeriods: frame.maPeriods, bollParams: frame.bollParams, macdParams: frame.macdParams,
      logScale: frame.logScale, timestamp_phase: frame.timestamp_phase,
      timestamp_phases: within(frame.timestamp_phases), trading_sessions: within(frame.trading_sessions),
      incomplete: frame.incomplete && box.end === frame.total - 1,
    };
  }

  function presetFlags(original, preset, overrides) {
    const flags = { ...original };
    if (preset === 'bare') Object.keys(flags).forEach(k => { flags[k] = false; });
    if (preset === 'indicators') flags.draw = false;
    for (const k of ['ma', 'volume', 'macd', 'draw'])
      if (typeof overrides?.[k] === 'boolean') flags[k] = overrides[k];
    return flags;
  }

  // ECharts 5.5 自带的 excludeComponents 同样使用这一组视图开关。
  // 同步导出离屏画布，避免 getDataURL 的解码回调读到下一帧的画线和侧栏。
  function cleanCanvas(chart, ratio) {
    const hidden = [];
    const zr = chart.getZr();
    try {
      chart.dispatchAction({ type: 'hideTip' });
      chart.dispatchAction({ type: 'updateAxisPointer', currTrigger: 'leave' });
      finishKlineUpdateAnimations(chart);
      for (const mainType of ['markPoint', 'markLine']) {
        chart.getModel().eachComponent({ mainType }, model => {
          const group = chart.getViewOfComponentModel(model).group;
          if (!group.ignore) { group.ignore = true; hidden.push(group); }
        });
      }
      zr.painter.refresh(true);
      return chart.renderToCanvas({ pixelRatio: ratio, backgroundColor: C().bg });
    } finally {
      hidden.forEach(group => { group.ignore = false; });
      zr.painter.refresh(true);
    }
  }

  function paintFrame(ctx, mapper, draw) {
    const boxes = [];
    paintLabels(ctx, STATE.draw._labels, boxes);
    if (!draw) return;
    paintLegend(ctx, draw, boxes);
    if (!STATE.draw.visible || !mapper) return;
    globalThis.ChanDraw?.paint(ctx,mapper,draw,true,boxes);
    globalThis.MacdDraw?.exportPaint(ctx);
    const { left, top, right, bottom } = mapper.grid;
    const tags = [], labels = [], titles = [];
    ctx.save();
    ctx.beginPath();
    ctx.rect(left, top, right - left, bottom - top);
    ctx.clip();
    if (STATE.draw.autoLines) paintAutoLines(ctx, mapper, boxes);
    const regions = Drawings.zhongshuRegions(STATE.draw.drawings, draw);
    for (const d of STATE.draw.drawings)
      paintDrawing(ctx, { ...d, monitor: null }, mapper, draw, false, tags,
        labels, regions, titles, STATE.draw.polyNumbers);
    boxes.push(...labels);
    paintTagLayer(ctx, tags, mapper, boxes);
    if (titles.length) paintDrillRectTitles(ctx, titles, mapper, draw, regions, boxes);
    ctx.restore();
  }

  function freeze() {
    const { chart, symbol, period } = STATE;
    const intra = period === 'intraday';
    const data = intra ? STATE.intradayData : STATE.klineData;
    const raw = intra ? data?.bars : data?.klines;
    if (!chart || !chartModel() || !raw?.length || data.symbol !== symbol
        || (!intra && (period !== data.period || STATE._drawnKlineWindow?.key !== chartWindowKey(data))))
      throw new Error('请等待当前标的图表加载完成后再截取');
    const width = chart.getWidth(), height = chart.getHeight();
    if (!width || !height) throw new Error('图表尺寸无效，请重新打开页面');
    // 大屏、高倍缩放时限制单个画布的像素总量，避免手机浏览器超出画布内存上限。
    const ratio = Math.min(2, Math.sqrt(6000000 / (width * height)), 8192 / Math.max(width, height));
    const canvas = cleanCanvas(chart, ratio);
    const mapper = !intra && drawMapper();
    const draw = !intra && drawCtx();
    const ctx = canvas.getContext('2d');
    ctx.save();
    ctx.scale(canvas.width / width, canvas.height / height);
    paintFrame(ctx, mapper, draw);
    ctx.restore();
    const panels = [];
    for (const [id, depthOnly] of [['side-panel', false], ['depth-dock', true]]) {
      const w = document.getElementById(id)?.offsetWidth;
      if (!w || (!depthOnly && !sidePanelOn())) continue;
      const panel = document.createElement('canvas');
      panel.width = Math.round(w * canvas.width / width);
      panel.height = canvas.height;
      drawSidePanelShot(panel.getContext('2d'), sidePanelShotModel(w, height, { depthOnly }), canvas.width / width);
      panel.style.width = (panel.width / canvas.width * 100) + '%';
      panel.style.left = depthOnly ? 'auto' : '0';
      panels.push({ panel, depthOnly });
    }
    const range = realWindow(mapper, raw.length);
    const frame = { symbol, period, name: data.name || '', capturedAt: new Date().toISOString(),
      width, height, canvas, mapper, panels, range, total: raw.length };
    if (!range) return frame;
    const bottom = Math.max(mapper.grid.bottom, ...(STATE._gridRects || []).map(r => r.bottom));
    const chanLines=draw ? (globalThis.ChanDraw?.capture()||[]) : [];
    const offset = Math.max(0, range.start - (chanLines.length ? 5000 : 249));
    const limit = Math.min(raw.length, range.end + 1 + 512);
    const effective = effectiveMaBoll(raw);
    const phases = { ...data.timestamp_phases }, sessions = { ...data.trading_sessions };
    const bars = raw.slice(offset, limit).map((bar, i) => {
      const at = offset + i;
      // 看盘合并过的各页可能有不同的时间戳口径，也可能包含半日市。
      const day = bar.date.slice(0, 10);
      if (bar.observed_phase) phases[day] = bar.observed_phase;
      else if (bar.timestamp_phase) phases[day] ||= bar.timestamp_phase;
      if (bar.trading_sessions) sessions[day] = bar.trading_sessions;
      const copy = { time: bar.date };
      // 只发送行情和技术指标，不把交易明细或界面对象混进可保存快照。
      for (const [k, v] of Object.entries(bar)) {
        if (/^(?:open|high|low|close|volume|amount|ma\d+|macd_(?:dif|dea|hist)|rsi\d+|kdj_[kdj]|atr\d+|ema13|impulse|obv|maobv|vol_ma\d+|wr14|cci14|bias\d+|dmi_(?:pdi|mdi|adx))$/.test(k))
          copy[k] = Number.isFinite(v) ? v : null;
      }
      STATE.maPeriods.forEach((n, j) => { copy['ma' + n] = effective.ma[j][at]; });
      if (effective.annualMa) copy.ma250 = effective.annualMa[at];
      for (const key of ['mid', 'low', 'up']) copy['boll_' + key] = effective.boll[key][at];
      return copy;
    });
    const flags = { ma: true, annualMa: annualMaEnabled(), draw: STATE.draw.visible, volumeMa: true };
    for (const key of ['volume', 'boll', 'macd', 'kdj', 'rsi', 'atr', 'obv', 'wr', 'cci', 'bias',
      'dmi', 'gap', 'impulse', 'channel', 'cross', 'patterns']) {
      flags[key] = document.getElementById('chk-' + key).checked;
    }
    flags.impulse = flags.impulse && isElderPeriod(period);
    flags.channel = flags.channel && isElderPeriod(period);
    const drawings = draw ? STATE.draw.drawings
      .map(d => freezeDrawing(d, draw.dateMap, period, Drawings.periodBucket)).filter(Boolean) : [];
    // 按原始柱的行情时间和交易所收盘时刻判断，例如周一收盘后周柱仍未完成。
    // 不带实时合成帧，与本次截取的原生 K 线保持一致。
    const { forming, indicatorsPending, bars:native } = ChanLive.merge(data);
    const incomplete = forming || indicatorsPending;
    if (limit===raw.length) {
      if (indicatorsPending) bars.at(-1).macd_pending=true;
      // 仅跟随截取时的末柱；续播换成正式柱时不再使用原来的观察时间。
      if (forming && native.at(-1).through) bars.at(-1).through=native.at(-1).through;
    }
    return Object.assign(frame, {
      bottom: Math.min(bottom, height), bars, offset, drawings, flags, incomplete, chanLines,
      macdEllipses: draw ? globalThis.MacdDraw?.snapshot() || [] : [],
      adjust: data.meta?.adjust || STATE.adjust,
      maPeriods: [...STATE.maPeriods], bollParams: { ...STATE.bollParams },
      macdParams: data.macd_params && { ...data.macd_params }, logScale: STATE.logScale,
      warmupCloses: offset===0 ? data.warmup_closes?.slice(-249) : undefined,
      timestamp_phase: data.timestamp_phase, timestamp_phases: phases, trading_sessions: sessions,
    });
  }

  function crop(frame, box, identity) {
    const { x, y, w, h } = pixels(box, frame);
    if (!w || !h) throw new Error('请拖动选择截图范围');
    const output = document.createElement('canvas');
    output.width = w;
    output.height = h;
    const ctx = output.getContext('2d');
    ctx.drawImage(frame.canvas, x, y, w, h, 0, 0, w, h);
    if (identity) for (const { panel, depthOnly } of frame.panels)
      ctx.drawImage(panel, (depthOnly ? frame.canvas.width - panel.width : 0) - x, -y);
    const image = output.toDataURL('image/png');
    output.width = 0;
    if (!image.startsWith('data:image/png;base64,')) throw new Error('生成图片失败，请缩小选区');
    return { type: 'image', image, period: frame.period, capturedAt: frame.capturedAt, objects: [],
      ...(identity ? { symbol: frame.symbol, name: frame.name } : {}) };
  }

  function connect(child, token, owner, makePayload, complete, fail) {
    const origin = location.origin;
    let sent = false;
    const timeout = setTimeout(() => abort('复盘页未响应，请重新打开'), 18000);
    const watch = setInterval(() => { if (child.closed) abort('复盘页已关闭'); }, 750);
    function close() {
      clearTimeout(timeout);
      clearInterval(watch);
      window.removeEventListener('message', receive);
    }
    function abort(message) {
      close();
      fail(message);
    }
    function receive(event) {
      if (event.origin !== origin || event.source !== child || event.data?.token !== token) return;
      const msg = event.data;
      if (msg.type === 'review-ready' && !sent) {
        if (msg.user_id !== owner) return abort('登录账号已变更，请刷新后重新截取');
        try {
          const payload = makePayload();
          sent = true;
          child.postMessage({ type: 'review-data', token, user_id: owner, payload }, origin);
        } catch (err) { abort(err.message); }
      } else if (msg.type === 'review-received' && sent) {
        close();
        complete();
      } else if (msg.type === 'review-error') {
        abort(msg.message || '复盘页未能接收选区');
      }
    }
    window.addEventListener('message', receive);
    return close;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { realWindow, intervalBox, pickInterval, pixels, shift, freezeDrawing,
      clipObjects, payload, presetFlags, connect, crop, cleanCanvas };
    return;
  }

  const $ = id => document.getElementById('rc-' + id);
  const modal = document.getElementById('review-capture');
  const stage = $('stage'), mark = $('box');
  const controls = ['ma', 'volume', 'macd', 'draw'];
  let session = null;

  function error(message, offerSave = false) {
    $('error').textContent = message || '';
    $('error').hidden = !message;
    $('save').hidden = !offerSave || !!$('period').value;
  }

  function resize() {
    if (!session) return;
    const { frame } = session;
    const parent = $('workspace');
    const ratio = Math.min(parent.clientWidth / frame.width, parent.clientHeight / frame.height);
    stage.style.width = frame.width * ratio + 'px';
    stage.style.height = frame.height * ratio + 'px';
  }

  function applyPreset() {
    const { frame, overrides } = session;
    session.flags = presetFlags(frame.flags, $('preset').value, overrides);
    for (const k of controls) $(k).checked = !!session.flags[k];
  }

  function refresh() {
    const { box, frame, image, owner, busy } = session;
    const valid = !!box && (!image || (box.x2 - box.x1 >= 2 && box.y2 - box.y1 >= 2));
    mark.hidden = !valid;
    $('open').disabled = !valid || !owner || busy;
    $('download').disabled = !valid || !owner || busy;
    $('save').disabled = !valid || !owner || busy;
    $('open').textContent = busy ? '正在交接…' : image ? '打开标注页 ↗'
      : $('period').value ? '查询历史 K 线 ↗' : '打开复盘页 ↗';
    const visible = !image || $('identity').checked;
    for (const { panel } of frame.panels) panel.hidden = !visible;
    if (!valid) {
      $('status').textContent = image ? '拖动框选截图范围' : '请框选有 K 线的区域';
      return;
    }
    Object.assign(mark.style, {
      left: (box.x1 / frame.width * 100) + '%', top: (box.y1 / frame.height * 100) + '%',
      width: ((box.x2 - box.x1) / frame.width * 100) + '%',
      height: ((box.y2 - box.y1) / frame.height * 100) + '%',
    });
    if (image) {
      const { w, h } = pixels(box, frame);
      $('status').textContent = w + ' × ' + h + ' 像素';
    } else {
      const dates = [box.start, box.end].map(i => frame.bars[i - frame.offset].time);
      $('status').textContent = dates.join(' — ') + '  ·  ' + (1 + box.end - box.start) + ' 根';
    }
  }

  function resetMode(image, reset = false) {
    const prev = session.image;
    const { frame, ranges } = session;
    if (prev != null) ranges[prev] = session.box;
    session.image = image;
    session.drag = null;
    session.box = (!reset && ranges[image]) || (image
      ? { x1: 0, y1: 0, x2: frame.width, y2: frame.height }
      : intervalBox(frame, frame.range.start, frame.range.end));
    $('image').setAttribute('aria-pressed', String(image));
    $('interval').setAttribute('aria-pressed', String(!image));
    $('settings').hidden = $('period').hidden = image;
    $('privacy').hidden = $('download').hidden = !image;
    $('period').value = '';
    $('draw').disabled = $('draw').parentElement.hidden = false;
    $('guide').textContent = image ? '在画面上拖动框选，拖动四角可裁剪'
      : '图表已定格，在主图或副图横向拖选；换周期按起止日期查找历史数据';
    mark.replaceChildren();
    for (const side of image ? ['nw', 'ne', 'sw', 'se', 'w', 'e', 'n', 's', 'move'] : ['w', 'e', 'move']) {
      const grip = document.createElement('span');
      grip.className = 'rc-grip';
      grip.dataset.handle = side;
      grip.style.left = side === 'move' ? '50%' : side.includes('e') ? '100%' : side.includes('w') ? '0' : '50%';
      grip.style.top = side === 'move' ? '50%' : side.includes('n') ? '0' : side.includes('s') ? '100%' : '50%';
      grip.style.cursor = side === 'move' ? 'move' : side + '-resize';
      mark.append(grip);
    }
    error('');
    refresh();
  }

  function atPointer(e) {
    const rect = stage.getBoundingClientRect(), { width, height } = session.frame;
    return bound((e.clientX - rect.left) * width / rect.width,
      (e.clientY - rect.top) * height / rect.height, width, height);
  }

  function dragTo(e) {
    const { frame, image, drag } = session;
    if (!drag || drag.id !== e.pointerId) return;
    const { x, y } = atPointer(e);
    const { orig, side } = drag;
    if (side === 'move') {
      session.box = shift(orig, x - drag.x, y - drag.y, frame);
    } else if (!image) {
      if (side) {
        const delta = Math.round(frame.mapper.idxAt(x) - frame.mapper.idxAt(drag.x));
        session.box = intervalBox(frame,
          orig.start + (side === 'w' ? delta : 0), orig.end + (side === 'e' ? delta : 0));
      } else session.box = pickInterval(frame, x, drag.x);
    } else {
      let [x1, x2] = ordered(x, drag.x), [y1, y2] = ordered(y, drag.y);
      if (side) {
        [x1, x2] = ordered(side.includes('w') ? x : orig.x1, side.includes('e') ? x : orig.x2);
        [y1, y2] = ordered(side.includes('n') ? y : orig.y1, side.includes('s') ? y : orig.y2);
      }
      session.box = { x1, x2, y1, y2 };
    }
    refresh();
  }

  function cancelDrag() {
    if (!session?.drag) return;
    session.box = session.drag.orig;
    session.drag = null;
    refresh();
  }

  stage.addEventListener('pointerdown', e => {
    if (!e.isPrimary) { cancelDrag(); return; }
    if (session.busy || e.button !== 0) return;
    e.preventDefault();
    stage.focus({ preventScroll: true });
    const side = e.target.dataset.handle;
    session.drag = { ...atPointer(e), side, orig: session.box, id: e.pointerId };
    stage.setPointerCapture(e.pointerId);
    if (!side) dragTo(e);
  });
  stage.addEventListener('pointermove', e => { if (session?.drag) dragTo(e); });
  stage.addEventListener('pointerup', e => {
    if (session?.drag?.id !== e.pointerId) return;
    dragTo(e);
    session.drag = null;
  });
  stage.addEventListener('lostpointercapture', e => {
    if (session?.drag?.id === e.pointerId) cancelDrag();
  });
  stage.addEventListener('pointercancel', cancelDrag);

  function busy(value) {
    session.busy = value;
    for (const id of ['identity', 'interval', 'image', 'preset', 'reset', 'period', ...controls])
      $(id).disabled = value || (id === 'interval' && !session.frame.range) || (id === 'draw' && !!$('period').value);
    refresh();
  }

  function makePayload() {
    ReviewIO.assertOwner(session.owner);
    const { frame, box, image, flags } = session;
    if (image) return crop(frame, box, $('identity').checked);
    const doc = { ...payload(frame, box, flags, $('period').value), startBlind: $('blind').checked };
    // 超过复盘包头部上限时保留选区并提示，避免先打开一份无法保存的稿件。
    if (doc.chanLines) ReviewPack.metadata(doc);
    return doc;
  }

  function confirmed() {
    const { device, overrides, image, owner } = session;
    const choice = { preset: $('preset').value, overrides };
    if (!image) {
      ReviewIO.request('reviews/preferences', owner, 'PUT', { preferences: { [device]: choice } })
        .catch(() => showToast('已完成截取，未能保存本机截取偏好'));
    }
    close();
  }

  function openReview() {
    if (!session || $('open').disabled) return;
    error('');
    const token = newKey();
    const child = window.open('/review.html#capture=' + token, '_blank');
    if (!child) {
      error('请允许本站打开新标签页并重试，选区已保留。', true);
      return;
    }
    busy(true);
    session.disconnect = connect(child, token, session.owner, makePayload, confirmed, message => {
      if (!session) return; // 交接过程中账号变化会同步关闭弹窗。
      busy(false);
      error(message, true);
    });
  }

  async function saveFallback() {
    const current = session;
    if (!$('save').disabled && current) {
      busy(true);
      try {
        const saved = await ReviewIO.save(makePayload(), current.owner);
        if (session !== current) return;
        confirmed();
        showToast('已保存到本机复盘库', { actionLabel: '查看',
          onAction: () => window.open('/review.html#id=' + encodeURIComponent(saved.id), '_blank', 'noopener') });
      } catch (err) {
        if (session !== current) return;
        busy(false);
        error(err.message, true);
      }
    }
  }

  function close() {
    if (!session) return;
    session.disconnect?.();
    session.resize.disconnect();
    for (const canvas of stage.querySelectorAll('canvas')) { canvas.remove(); canvas.width = 0; }
    modal.close();
    session = null;
  }

  async function start() {
    if (session) return;
    let current;
    try {
      const frame = freeze();
      const device = isPhoneUi() ? 'capturePhone' : 'captureDesktop';
      current = session = {
        frame, device, ranges: {}, overrides: {}, busy: false, resize: new ResizeObserver(resize),
      };
      $('identity').checked = false;
      $('blind').checked = false;
      $('preset').value = 'follow';
      $('period').options[0].textContent = '原周期 · ' + periodLabel(frame.period);
      for (const option of $('period').options) option.disabled = option.value === frame.period;
      for (const { panel } of frame.panels) stage.insertBefore(panel, mark);
      stage.prepend(frame.canvas);
      modal.showModal();
      current.resize.observe($('workspace'));
      resize();
      applyPreset();
      resetMode(!frame.range);
      busy(false);
      stage.focus({ preventScroll: true });
      const { user_id, preferences } = await ReviewIO.request('reviews/preferences');
      if (session !== current) return;
      if (!Number.isSafeInteger(user_id) || user_id <= 0 || (historyOwner && historyOwner !== user_id)
          || (STATE.draw._loadedUserId && STATE.draw._loadedUserId !== user_id))
        throw new Error('登录账号已变更，请刷新后重新截取');
      current.owner = user_id;
      const choice = preferences?.[device];
      if (!current.changed && ['follow', 'bare', 'indicators'].includes(choice?.preset)) {
        $('preset').value = choice.preset;
        current.overrides = choice.overrides || {};
        applyPreset();
      }
      refresh();
    } catch (err) {
      if (current && session !== current) return;
      if (session && modal.open) error(err.message);
      else { close(); showToast(err.message, { type: 'err' }); }
    }
  }

  const captureButton = document.getElementById('btn-review-capture');
  window.addEventListener('visual-review-locked', () => {
    close();
    captureButton.disabled = true;
    $('status').textContent = '';
    $('download').disabled = $('open').disabled = $('save').disabled = true;
  });
  captureButton.addEventListener('click', start);
  $('preset').onchange = () => {
    session.changed = true;
    session.overrides = {};
    applyPreset();
  };
  for (const k of controls) $(k).onchange = () => {
    session.changed = true;
    session.flags[k] = session.overrides[k] = $(k).checked;
  };
  $('identity').onchange = refresh;
  $('period').onchange = () => {
    $('draw').disabled = !!$('period').value;
    $('draw').parentElement.hidden = !!$('period').value;
    error('');
    refresh();
  };
  $('cancel').onclick = close;
  $('interval').onclick = () => resetMode(false);
  $('image').onclick = () => resetMode(true);
  $('reset').onclick = () => resetMode(session.image, true);
  $('open').onclick = openReview;
  $('save').onclick = saveFallback;
  $('download').onclick = () => {
    try {
      const { image } = makePayload();
      const link = document.createElement('a');
      link.href = image;
      link.download = 'K线截图.png';
      link.click();
    } catch (err) { error(err.message); }
  };
  modal.addEventListener('cancel', e => { e.preventDefault(); close(); });
  modal.addEventListener('keydown', e => {
    e.stopPropagation();
    if (e.key === 'Escape') { e.preventDefault(); close(); return; }
    if (e.target !== stage || session.busy) return;
    if (e.key === 'Enter') { e.preventDefault(); openReview(); return; }
    const { box, frame, image } = session;
    const step = image ? (e.shiftKey ? 10 : 1) : frame.mapper.x(1) - frame.mapper.x(0);
    const dirs = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    if (box && dirs[e.key]) {
      e.preventDefault();
      session.box = shift(box, ...dirs[e.key], frame);
      refresh();
    }
  });
})();
