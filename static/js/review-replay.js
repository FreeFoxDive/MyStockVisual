/* The chart receives only the revealed prefix. Never calculate studies from an unfinished bucket's future bars. */
(function (root) {
  'use strict';
  const minutes = p => /^\d+m$/.test(p) ? parseInt(p, 10) : 0;
  function periods(p) {
    if (!minutes(p)) return [p];
    return ['1m','5m','15m','30m','60m'].filter(q => minutes(q) % minutes(p) === 0).concat('1d');
  }
  // Exchange-local minutes. Older snapshots lack the dated exchange calendar.
  const sessions = {cn:[[570,690],[780,900]], hk:[[570,720],[780,960]], us:[[570,960]]};
  function marketOf(symbol) {
    const s = String(symbol || '').trim().toUpperCase();
    if (s.endsWith('.HK')) return 'hk';
    if (s.endsWith('.US')) return 'us';
    const code = s.split('.')[0];
    if (/^[A-Z]{1,6}$/.test(code)) return 'us';
    return /^\d{5}$/.test(code) ? 'hk' : 'cn';
  }
  function tradingDay(doc, date, market, step) {
    const spans = doc.trading_sessions?.[date] || sessions[market];
    const start = (doc.timestamp_phases?.[date] || doc.timestamp_phase) === 'start';
    const count = spans.reduce((n,[open,close])=>n+Math.ceil((close-open)/step),0);
    return {date, spans, start, count, auction:market==='cn' && !start};
  }
  function group(m, day, step, size) {
    // An auction affects daily OHLCV without occupying a regular trading slot.
    if (day.auction && m===570) return {end:size?m:0, slot:null, required:size?0:day.count};
    // Locate a minute inside the labelled interval. Like TradeBars.minuteInterval,
    // anchor each bucket at its session's open and clip both periods at the close.
    const tick = day.start ? m : m-1;
    let offset = 0;
    for (const [open,close] of day.spans) {
      if (tick>=open && tick<close) {
        const from = size ? open + Math.floor((tick-open)/size)*size : open;
        const end = size ? Math.min(from+size,close) : 0;
        const i = Math.floor((tick-from)/step);
        const label = day.start ? from+i*step : Math.min(from+(i+1)*step,close);
        const slot = label===m ? offset+i : -1;
        return {end, slot, required:size ? Math.ceil((end-from)/step) : day.count};
      }
      if (!size) offset += Math.ceil((close-open)/step);
    }
    return null; // Exclude premarket, breaks and postmarket trades.
  }
  function resample(rows, doc, target) {
    if (target === doc.period) return rows.slice();
    if (!periods(doc.period).includes(target)) throw Error('无法拆分到更小周期');
    const step = minutes(doc.period), size = minutes(target), market = marketOf(doc.symbol);
    let day, lastEnd, current, regular, incomplete;
    const out = [];
    for (const b of rows) {
      const date = b.time.slice(0,10);
      if (day?.date!==date) {
        day = tradingDay(doc,date,market,step);
        lastEnd = undefined;
      }
      const m = Number(b.time.slice(11,13))*60 + Number(b.time.slice(14,16));
      const bucket = group(m,day,step,size);
      if (!bucket) continue;
      const {end,slot,required} = bucket;
      if (lastEnd!==end) {
        const time = size ? date + ' ' + String(Math.floor(end/60)).padStart(2,'0') +
          ':' + String(end%60).padStart(2,'0') : date;
        current = {time, open:b.open, high:b.high, low:b.low, volume:0, amount:0, count:0};
        out.push(current);
        lastEnd = end;
        regular = 0;
        incomplete = false;
      }
      current.high = Math.max(b.high,current.high);
      current.low = Math.min(b.low,current.low);
      current.close = b.close;
      current.through = b.time;
      current.count++;
      // Checking order as well as count prevents a duplicate masking a gap.
      if (slot!==null) {
        incomplete ||= slot!==regular;
        regular++;
      }
      incomplete ||= !!b.partial;
      current.partial = incomplete || regular!==required;
      for (const k of ['volume','amount']) {
        current[k] = current[k] == null || b[k] == null ? null : current[k] + b[k];
      }
    }
    return out;
  }
  const chart = typeof module !== 'undefined' ? require('./chart-indicators.js') : root.ChartIndicators;
  const drawings = typeof module !== 'undefined' ? require('./drawings.js') : root.Drawings;
  // Cache columns outside the editable document. Keep original snapshots small and
  // never replace a captured chart's values with those of a shorter window.
  const nativeStudies = new WeakMap();

  function overlay(doc, bars, key, values, custom = key.startsWith('boll_') && chart.isCustomBoll(doc.bollParams)) {
    // 补页自带的是默认参数。自定义曲线按看盘窗口重算，预热不足的旧快照仍可用原图值。
    for (let i=0;i<bars.length;i++) {
      if ((!custom || values[i]==null) && Object.hasOwn(bars[i],key)) values[i]=bars[i][key];
    }
    return values;
  }

  function cacheColumns(doc, extra) {
    const all = (doc.warmup || []).concat(doc.bars,doc.future || [],extra);
    if (doc.finalBar) all[(doc.warmup?.length || 0)+doc.bars.length-1]=doc.finalBar;
    const values = chart.calculate(all, doc.period, undefined, doc.macdParams, doc.bollParams, doc.warmupCloses);
    if (doc.source==='snapshot') {
      // 导入包也可能是看盘截取。保留原图携带的精确指标及预热空值。
      for (const key of Object.keys(values)) overlay(doc,all,key,values[key]);
    }
    nativeStudies.set(doc, values);
    return values;
  }
  async function prepare(doc, uid, signal, extra = []) {
    if (!doc.datasetId && !['online','snapshot'].includes(doc.source)) return;
    signal?.throwIfAborted();
    cacheColumns(doc,extra);
  }

  function crosses(a,b) {
    return a.map((value,i)=>{
      if (!i || ![a[i-1],value,b[i-1],b[i]].every(Number.isFinite)) return 0;
      if (a[i-1]<=b[i-1] && value>b[i]) return 1;
      if (a[i-1]>=b[i-1] && value<b[i]) return -1;
      return 0;
    });
  }

  const fields = {
    macd:['macd_dif','macd_dea','macd_hist'], rsi:['rsi6','rsi12','rsi24'], kdj:['kdj_k','kdj_d','kdj_j'],
    obv:['obv','maobv'], atr:['atr14'], dmi:['dmi_pdi','dmi_mdi','dmi_adx'], cci:['cci14'], wr:['wr14'],
    impulse:['impulse','ema13','macd_hist'], channel:['ema13','atr14'], bias:['bias6','bias12','bias24'],
  };
  function studies(bars, doc, period = doc.period) {
    const opts = doc.indicators || {};
    const native = period===doc.period;
    const snapshot = native && ['chart','snapshot'].includes(doc.source);
    const seed = native ? doc.warmupCloses : undefined;
    // 只有回到原始截取终点这一帧使用旧末柱，其余前缀都能复用收盘后的递推结果。
    const original = doc.finalBar && bars.length===(doc.warmup?.length || 0)+doc.bars.length;
    let cached = native && !original && nativeStudies.get(doc);
    // “看全部”可能连续读取几十页，只在实际展示新数据时重算一次。
    if (cached===null || (cached && cached.ma5.length<bars.length)) cached=cacheColumns(doc,[]);
    const values = {};
    // 合成周期只对已经揭示的柱计算，未收盘柱不会提前使用未来价格。
    const cols = cached || chart.calculate(bars,period,opts,native ? doc.macdParams : null,doc.bollParams,seed);
    const get = key => {
      if (cached && cached[key]) return cached[key].slice(0,bars.length);
      // Only a chart snapshot carries authoritative indicator values. Old
      // online drafts may contain stale, page-local values (including nulls).
      return snapshot ? overlay(doc,bars,key,cols[key]) : cols[key];
    };
    const prices = chart.priceWindow(bars,seed);
    const ma = n => snapshot ? overlay(doc,bars,'ma'+n,prices.ma(n),true) : prices.ma(n);
    const maPeriods = doc.maPeriods || [5,10,20];
    const customMa = chart.isCustomMa(maPeriods);
    if (opts.ma) for (const n of maPeriods) values['ma'+n] = customMa ? ma(n) : get('ma'+n);
    if (opts.annualMa) values.ma250 ??= ma(250);
    if (opts.volume && opts.volumeMa !== false) {
      for (const n of [5,10,20]) values['vol_ma'+n] = get('vol_ma'+n);
    }
    if (opts.boll) for (const part of ['mid','up','low']) values['boll_'+part] = get('boll_'+part);
    for (const [name, keys] of Object.entries(fields)) {
      if (opts[name]) for (const key of keys) values[key] ||= get(key);
    }
    if (opts.cross) {
      if (opts.ma && maPeriods.length>1)
        values.crossMa = crosses(values['ma'+maPeriods[0]],values['ma'+maPeriods.at(-1)]);
      if (opts.macd && values.macd_dif)
        values.crossMacd = crosses(values.macd_dif,values.macd_dea);
    }
    return values;
  }
  function visible(doc, count, period) {
    const split = Math.min(doc.bars.length,count);
    const now = count>split ? doc.bars.concat((doc.future || []).slice(0,count-split)) : doc.bars.slice(0,split);
    if (count>split && doc.finalBar) now[split-1]=doc.finalBar;
    else if (count===doc.bars.length && doc.incomplete)
      now[split-1]={...now[split-1],partial:true};
    const bars = period===doc.period ? now : resample(now,doc,period);
    if (!bars.length) return {bars,values:{}};
    const past = resample(doc.warmup || [],doc,period).filter(b=>b.time<bars[0]?.time);
    const values = studies(past.length ? past.concat(bars) : bars,doc,period);
    if (past.length) for (const key of Object.keys(values)) values[key] = values[key].slice(past.length);
    return {bars,values};
  }
  const unpack = data => data.rows.map(row => Object.fromEntries(data.fields.map((k,i)=>[k==='date'?'time':k,row[i]])));
  const rawBar = ({time,open,high,low,close,volume,amount}) => ({time,open,high,low,close,volume,amount});
  async function more(doc, uid, signal) {
    const boundary = doc.finalBar || doc.bars.at(-1);
    const prev = doc.future?.at(-1) || boundary;
    if (doc.datasetId) return root.ReviewHistory.more(doc.datasetId,prev.time,signal,doc.localHistory);
    if (doc.localHistory || !['chart','online'].includes(doc.source)) return {bars:[],hasMore:false};
    const args = new URLSearchParams({symbol:doc.symbol,period:doc.period,adjust:doc.adjust || 'forward',
      segment_after:prev.time,verify:'client'});
    if (minutes(doc.period)) args.set('history','full');
    if (prev.partial || (doc.incomplete && !doc.future?.length && !doc.finalBar)) args.set('review_incomplete','1');
    const prior = doc.future?.at(-2) || (doc.future?.length ? boundary : doc.bars.at(-2)) || doc.warmup?.at(-1);
    if (!prior && ['1w','1M'].includes(doc.period)) args.set('single','1');
    const data = await root.ReviewIO.request('kline?'+args,uid,'GET',undefined,signal);
    if (data.period !== doc.period || data.meta?.adjust !== (doc.adjust || 'forward')) throw Error('周期或复权方式变化，已停止回放');
    if (data.rows?.length || data.anchor_row) chart.checkSeam(data,prev,prior);
    const bars = unpack(data);
    const finalBar = data.anchor_row && unpack({...data, rows:[data.anchor_row]})[0];
    if (finalBar && finalBar.time!==prev.time) {
      const bucket = drawings.periodBucket(prev.time,doc.period);
      if (!bucket || finalBar.time<prev.time || drawings.periodBucket(finalBar.time,doc.period)!==bucket)
        throw Error('补页收盘柱与原周期不一致，已停止回放');
    }
    if (doc.source==='chart') {
      if (finalBar) chart.shiftObv([finalBar,...bars],prior?.obv,data.previous_obv);
      else chart.shiftObv(bars,prev.obv,data.anchor_obv);
      if (chart.isCustomBoll(doc.bollParams)) {
        for (const bar of finalBar ? [finalBar,...bars] : bars) {
          delete bar.boll_mid; delete bar.boll_up; delete bar.boll_low;
        }
      }
    }
    let cursor = finalBar?.time || prev.time;
    for (const b of bars) {
      if (b.time<=cursor) throw Error('行情接缝重复，已停止回放');
      cursor = b.time;
    }
    const result = {bars:doc.source==='online' ? bars.map(rawBar) : bars, hasMore:data.has_more,
      finalBar:finalBar && doc.source==='online' ? rawBar(finalBar) : finalBar,
      phases:data.timestamp_phases,sessions:data.trading_sessions};
    const last = result.bars.at(-1) || result.finalBar;
    if (last && data.tail_incomplete) last.partial=true;
    return result;
  }
  function applyPage(doc, {bars,finalBar,phases,sessions}) {
    if (!finalBar && !bars.length) return false;
    const future = doc.future ||= [];
    if (finalBar) {
      // 只有截取区间本身需要保留原始末柱。预读或续播的末柱直接更新，不重复追加。
      if (future.length) future[future.length-1]=finalBar;
      else doc.finalBar=finalBar;
      if (nativeStudies.has(doc)) nativeStudies.set(doc,null);
    }
    if (phases) doc.timestamp_phases={...doc.timestamp_phases,...phases};
    if (sessions) doc.trading_sessions={...doc.trading_sessions,...sessions};
    future.push(...bars);
    return true;
  }
  const api = {periods,resample,visible,unpack,more,applyPage,studies,prepare,rawBar};
  if (typeof module !== 'undefined') module.exports = api;
  else root.ReviewReplay = api;
})(globalThis);
