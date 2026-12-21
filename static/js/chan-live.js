/* 实时缠论预判。只向分析层提供视图，不写回正式 K 线或复盘稿件。 */
(function (root) {
  'use strict';
  const node = typeof module !== 'undefined';
  const replay = node ? require('./review-replay.js') : root.ReviewReplay;
  const indicators = node ? require('./chart-indicators.js') : root.ChartIndicators;
  const aggregate = new Set(['5m','15m','30m','60m']);
  const zones = {cn:'Asia/Shanghai', hk:'Asia/Hong_Kong', us:'America/New_York'};
  const messages = {
    busy:'日内额度暂忙', missing:'分钟数据缺失', denied:'暂无日内走势权限',
    unavailable:'分钟行情暂不可用', idle:'', gap:'分钟数据不全，等待补齐',
  };
  const clocks = {};
  function exchangeTime(symbol, ms) {
    const market = replay.marketOf(symbol);
    const clock = clocks[market] ||= new Intl.DateTimeFormat('sv-SE', {
      timeZone:zones[market], year:'numeric', month:'2-digit', day:'2-digit',
      hour:'2-digit', minute:'2-digit', hourCycle:'h23',
    });
    return clock.format(ms);
  }
  function observedAt(data) {
    // 接口返回北京时间，可能带秒及微秒。仅展示到分钟，比较报价时保留毫秒。
    const stamp = (data.meta?.bars_asof || data.meta?.server_time)?.match(
      /^\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d(?:\.\d{1,3})?)?/);
    return stamp ? Date.parse(stamp[0].replace(' ','T') + '+08:00') : NaN;
  }
  function asOf(data) {
    const t = observedAt(data);
    return exchangeTime(data.symbol, Number.isFinite(t) ? t : Date.now());
  }
  function quoteTime(data,live,ms) {
    if (!Number.isFinite(ms) || ms<=0) return;
    const local=exchangeTime(data.symbol,ms);
    // 比较实际截止时间。合成取已完成分钟，原生收盘柱取结束时刻，未收盘柱取快照时刻。
    if (local<live.through || (live.forming && !live.preview && !data.klines.at(-1)?.through &&
        ms<observedAt(data))) return;
    return local.slice(11)+':'+String(new Date(ms).getUTCSeconds()).padStart(2,'0');
  }
  const minute = time => Number(time.slice(11,13))*60 + Number(time.slice(14,16));
  const stamp = (day, m) => day + ' ' + String(Math.floor(m/60)).padStart(2,'0') + ':' + String(m%60).padStart(2,'0');
  const phase = (data, bar) => bar?.observed_phase || data.timestamp_phases?.[bar?.date?.slice(0,10)]
    || bar?.timestamp_phase || data.timestamp_phase || 'end';
  function endTime(data, bar) {
    if (phase(data,bar) !== 'start') return bar.date;
    const day = bar.date.slice(0,10), at = minute(bar.date);
    const spans = bar.trading_sessions || data.trading_sessions?.[day] || replay.sessions[replay.marketOf(data.symbol)];
    const session = spans.find(([from,to])=>at>=from && at<to);
    return stamp(day, Math.min(at+parseInt(data.period,10),session?.[1] ?? 1440));
  }
  function forming(data, bar) {
    // 下钻窗口可向右试探补页并不意味着末柱已收盘，起始标签尤其会早于实际收盘时刻。
    if (!bar) return false;
    if (bar.partial || data.tail_incomplete) return true;
    const now = asOf(data);
    if (data.period.endsWith('m')) return endTime(data,bar) > now;
    if (data.meta?.period_close) return data.meta.period_close > now;
    // 旧缓存缺交易所日历时保守处理周月末，正式响应将提供实际最后交易日。
    const day = new Date(bar.date.slice(0,10)+'T00:00:00Z');
    if (!Number.isFinite(day.getTime())) return false;
    if (data.period==='1M') day.setUTCMonth(day.getUTCMonth()+1,0);
    if (data.period==='1w') day.setUTCDate(day.getUTCDate()+5-(day.getUTCDay()||7));
    if (data.period!=='1d') while (!(day.getUTCDay()%6)) day.setUTCDate(day.getUTCDate()-1);
    const close = replay.sessions[replay.marketOf(data.symbol)].at(-1)[1];
    return stamp(day.toISOString().slice(0,10),close)>now;
  }
  function indicatorsPending(data) {
    const a = data._lastQuoteStamp, b = data._lastTailQuoteStamp;
    if (data.period!=='1d' || !a || !b || a.date!==b.date || b.final) return false;
    return a.ts>0 && b.ts>0 && a.ts!==b.ts ? a.ts>b.ts : a.rev>0 && b.rev>0 && a.rev>b.rev;
  }

  // 只取上一个正式柱结束以后的、截至服务器时间应当已经齐全的分钟。
  // 忽略未走过的槽，迟到更正替换相同分钟。缺口和正常未走完的时段分开处理。
  function elapsedMinutes(data, frame, base) {
    const {sessions, bars, asOf:until} = frame, day = until.slice(0,10);
    const last = base.bars.at(-1);
    const edge = endTime(data,last);
    if (last.date.slice(0,10)>day || (until<edge && !base.forming)) return {};
    const nativeEnd = base.forming ? endTime(data,base.bars.at(-2) || last) : edge;
    const first = base.forming ? base.bars.length-1 : base.bars.length;
    if ((base.forming && last.date.slice(0,10)<day) ||
        (first && nativeEnd.slice(0,10)<day && nativeEnd!==frame.previousClose)) {
      return {gap:'前一交易日行情未补齐'};
    }
    let from = first && nativeEnd.slice(0,10)===day ? minute(nativeEnd) : 0;
    if (!first) {
      // 新上市或只有一根原生柱时不能在它之前补画其他时段。
      const end=minute(edge), span=sessions.find(([a,b])=>a<end && end<=b);
      if (!span) return {gap:messages.gap};
      const step=parseInt(data.period,10);
      from=span[0]+Math.floor((end-span[0]-1)/step)*step;
    }
    const through = minute(until);
    const byTime = new Map(bars.map(b=>[b.time,b])), rows = [];
    for (const [start,stop] of sessions) {
      for (let m=Math.max(from,start)+1; m<=Math.min(stop,through); m++) {
        const row = byTime.get(stamp(day, frame.phase==='start' ? m-1 : m));
        if (!row || row.partial || ![row.open,row.high,row.low,row.close].every(x=>Number.isFinite(x)&&x>0)) {
          return {gap:messages.gap};
        }
        rows.push(row);
      }
    }
    return {first, rows, day, through};
  }
  function synthesize(data, frame, base) {
    const {first,rows,day,through,gap} = elapsedMinutes(data,frame,base);
    if (gap) return {...base,status:'gap',message:gap};
    if (!rows?.length) return base;
    const {sessions}=frame, last=base.bars.at(-1);
    const combined = replay.resample(rows,{symbol:data.symbol,period:'1m',timestamp_phase:frame.phase,
      trading_sessions:{[day]:sessions}}, data.period);
    if (!combined.length || combined.slice(0,-1).some(b=>b.partial)) {
      return {...base, status:'gap', message:messages.gap};
    }
    const step = parseInt(data.period,10);
    const startLabel = (data.timestamp_phases?.[day] || phase(data,last))==='start';
    const drafts = combined.map(b=>{
      const end = minute(b.time);
      const [open] = sessions.find(([a,z])=>a<end && end<=z);
      const start = open + Math.floor((end-open-1)/step)*step;
      const date = startLabel ? stamp(day,start) : b.time;
      return {...b,date,time:date,partial:true,through:stamp(day,Math.min(end,through)),
        observed_phase:startLabel?'start':'end',trading_sessions:sessions};
    });
    // 合成只覆盖到整分 00 秒，原生快照可能已包含这一分钟内的新成交。
    // 使用实际数据截止时间比较，不用请求返回时间。相同分钟（含恰好整分）保留原生柱。
    const preview = drafts.at(-1);
    if (base.forming && (preview.date<last.date || preview.through<=base.through)) return base;
    const result = base.bars.slice(0,first).concat(drafts);
    const seed = data.history_warmup?.map(row=>({close:row[3]}))
      || data.warmup_closes?.map(close=>({close})) || [];
    // 同一根形成中的柱每分钟均从已收盘前缀续算一次，副图开关不参与计算。
    const values = indicators.calculate(seed.concat(result),data.period,{macd:true},data.macd_params);
    for (let i=0;i<drafts.length;i++) {
      for (const key of ['macd_dif','macd_dea','macd_hist']) drafts[i][key] = values[key][seed.length+first+i];
    }
    const status = combined.at(-1).partial ? 'forming' : 'pending';
    return {...base, nativeBars:base.bars, bars:result, forming:true, preview, through:preview.through, status,
      message:status==='pending' ? '等待正式周期校准' : '分钟合成预判'};
  }

  function merge(data, frame) {
    const bars = data?.klines || [], last=bars.at(-1);
    const partial=!!last && forming(data,last);
    const through=last && data.period.endsWith('m') ?
      (partial ? last.through || asOf(data) : endTime(data,last)) : last?.date || '';
    const pending=!!last && indicatorsPending(data);
    const base = {bars, preview:null, through, status:'native', message:'',
      forming:partial, indicatorsPending:pending};
    if (partial && data.period.endsWith('m') && !last.through) {
      // 保留原生柱时间键用于投影，仅为尚未走完的桶附上实际观察时刻。
      const end=endTime(data,last);
      if (through.slice(0,10)===end.slice(0,10) && through<end &&
          minute(end)-minute(through)<=parseInt(data.period,10)) {
        base.bars=bars.slice();
        base.bars[base.bars.length-1]={...last,through};
      }
    }
    if (pending) {
      // 报价只更新价格。保留尾柱参与价格结构，但不能用此前的副图指标判断新高低。
      // 只改分析输入，避免污染原生行情及随后到达的同值指标帧。
      base.bars=bars.slice();
      base.bars[base.bars.length-1]={...last,macd_pending:true,macd_hist:null,macd_dif:null,macd_dea:null};
      base.message='尾柱 MACD 待更新';
    }
    if (!last || data.segment_window || !aggregate.has(data.period)
        || (data.meta?.adjust || 'forward')!=='forward' || !frame || frame.symbol!==data.symbol
        || frame.adjust!=='forward' || (frame.period && frame.period!==data.period)) return base;
    const valid = f => f?.status==='ok' && f.asOf && f.sessions?.length && f.bars?.length;
    let view = valid(frame) ? synthesize(data,frame,base)
      : {...base, status:frame.status, message:messages[frame.status] || ''};
    const old = frame.previous;
    if (view.message && !view.preview && valid(old) && old.symbol===frame.symbol && old.adjust===frame.adjust
        && (!old.period || old.period===data.period) && old.user_id===frame.user_id
        && old.asOf.slice(0,10)===frame.asOf?.slice(0,10) && old.asOf<=frame.asOf) {
      const prior = synthesize(data,old,base);
      if (prior.preview) view={...prior, status:view.status, message:view.message};
    }
    if (view.message && view.through) {
      const sameDay=view.through.slice(0,10)===frame.asOf?.slice(0,10);
      view.message += ' · 截至 '+view.through.slice(sameDay?11:0,16);
    }
    return view;
  }

  // 后台页不请求。每一轮完成后再排下一轮，切股、切周期或账号变化后丢弃迟到帧。
  function subscribe(options, onChange) {
    const {symbol,period,user_id,adjust='forward',active=()=>true,getChart} = options;
    if (!aggregate.has(period) || adjust!=='forward') return ()=>{};
    const doc=root.document;
    const query=new URLSearchParams({symbol});
    if (user_id!=null) query.set('user_id',String(user_id));
    const url='/api/chan-preview?'+query;
    let stopped=false, timer, inflight, previous, calendar, offset=3;
    const available=()=>!stopped && !doc?.hidden && active();
    const schedule=ms=>{ if (!stopped && !doc?.hidden) timer=setTimeout(poll,ms); };
    async function poll() {
      if (stopped || doc?.hidden || inflight) return;
      if (!active()) return schedule(15000);
      const wall=exchangeTime(symbol,Date.now()), day=wall.slice(0,10);
      const spans=calendar?.day===day ? calendar.spans : replay.sessions[replay.marketOf(symbol)];
      if (!spans.some(([a,b])=>minute(wall)>=a && minute(wall)<b)) return schedule(60000);
      const controller=inflight=new AbortController();
      const timeout=setTimeout(()=>controller.abort(),15000);
      let frame;
      try {
        const response=await root.fetch(url,{signal:controller.signal,cache:'no-store',credentials:'same-origin'});
        if (inflight!==controller) return;
        if (response.status===401 || response.status===409) return cancel();
        if (!response.ok) throw Error(response.status===429?'busy':'unavailable');
        frame=await response.json();
        if (inflight!==controller) return;
        if (frame.symbol!==symbol || (user_id!=null && frame.user_id!==user_id)
            || frame.adjust!=='forward' || !frame.asOf || !Array.isArray(frame.sessions)) return cancel();
      } catch (err) {
        frame={symbol,user_id,adjust,status:err.message==='busy'?'busy':'unavailable',asOf:wall};
      } finally {
        clearTimeout(timeout);
      }
      if (inflight!==controller) return;
      inflight=null;
      if (!available()) return schedule(15000);
      if (frame.sessions) calendar={day:frame.asOf.slice(0,10),spans:frame.sessions};
      if (!previous || frame.asOf>=previous.asOf) {
        // 不将 HTTP 成功但当前图上存在缺口的帧用作下一次降级基准。
        const data=getChart?.(), bars=data?.klines;
        const complete=frame.status==='ok' && frame.bars?.length && frame.sessions?.length &&
          (!bars?.length || !elapsedMinutes(data,frame,{bars,forming:forming(data,bars.at(-1))}).gap);
        onChange({...frame,period,previous});
        if (complete) previous=frame;
      }
      // 额度紧张时错开整分钟的请求，仍然每分钟最多一次，不发起额外重试。
      if (frame.status==='busy') offset=3+Math.floor(Math.random()*50);
      schedule((60+offset-(frame.second ?? new Date().getSeconds()))*1000);
    }
    function pause() {
      clearTimeout(timer);
      inflight?.abort();
      inflight=null;
    }
    function visibility() {
      pause();
      if (!doc.hidden) poll();
    }
    function cancel() {
      stopped=true;
      pause();
      doc?.removeEventListener('visibilitychange',visibility);
    }
    doc?.addEventListener('visibilitychange',visibility);
    poll();
    return cancel;
  }
  const api={subscribe,merge,exchangeTime,indicatorsPending,quoteTime};
  if (node) module.exports=api;
  else root.ChanLive=api;
})(globalThis);
