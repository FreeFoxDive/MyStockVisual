'use strict';
const assert = require('node:assert/strict');
const L = require('../static/js/chan-live.js');
const R = require('../static/js/review-replay.js');
const C = require('../static/js/chart-indicators.js');
const day = '2026-03-09';
const date = m=>day+' '+String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
const row = m=>({time:date(m),open:10,low:9,high:15,close:11+m%4,volume:2,amount:20});
const feed = (a,b)=>Array.from({length:b-a+1},(_,i)=>row(a+i));
const symbol = '600000.SH';
const sessions = R.sessions.cn;
const frame = (a,b)=>({symbol, sessions, bars:feed(a,b), status:'ok', phase:'end',
  asOf:date(b),adjust:'forward',previousClose:'2026-03-06 15:00'});
const bar = m=>({...row(m),date:date(m)});
const chart = (last,now,period='30m')=>({symbol,period,meta:{server_time:date(now),adjust:'forward'},
  klines:[{...bar(570),date:'2026-03-06 15:00'}, bar(last)], warmup_closes:[9,10,11,14,12,13],
  macd_params:{fast:4,slow:11,signal:3}});

function replacementAndCalibration() {
  const data=chart(600,601);
  const initial=JSON.stringify(data);
  for (let end=601;end<=630;end++) {
    const f=frame(601,end);
    const a=L.merge(data,f), b=L.merge(data,f);
    assert.deepEqual(a,b);
    assert.equal(a.status,end===630?'pending':'forming');
    assert.equal(a.bars.length,3);
    assert.equal(a.bars[2].volume,(end-600)*2);
    assert.equal(a.preview.date,date(630));
    assert.equal(a.preview.through,date(end));
    assert.equal(a.preview.close,row(end).close);
    assert(a.forming && a.preview.partial);
    const all=data.warmup_closes.map(close=>({close})).concat(data.klines,a.preview);
    const expected=C.calculate(all,'30m',{macd:true},data.macd_params);
    for (const name of ['macd_hist','macd_dif','macd_dea'])
      assert.equal(a.preview[name],expected[name].at(-1),name);
    assert.equal(JSON.stringify(data),initial);
  }
  const duplicate=frame(601,612);
  duplicate.bars.push({...row(606),high:19,volume:5},row(620));
  const preview=L.merge(data,duplicate);
  assert.equal(preview.preview.high,19);
  assert.equal(preview.preview.volume,27);
  assert.equal(preview.preview.count,12);
  const partial=chart(600,607);
  partial.klines.push({...bar(630),high:20,volume:80});
  assert.match(L.merge(partial,{...duplicate,status:'busy'}).message,/截至 10:07/,'不能显示未来收盘时刻');
  assert.equal(L.merge(partial,duplicate).bars.length,3);
  assert.equal(L.merge(partial,duplicate).bars.at(-1).high,19);
  assert.equal(L.merge(partial,frame(601,606)).preview,null,'旧分钟不改更新的原生柱');
  partial.meta.server_time=date(630);
  partial.meta.bars_asof=date(607);
  assert(L.merge(partial,frame(601,630)).forming,'缓存返回时的新时钟不能关闭旧柱');
  partial.meta.bars_asof=date(630);
  const closed=L.merge(partial,frame(601,630));
  assert(!closed.forming && !closed.preview);
  assert.equal(closed.bars.at(-1).volume,80);
  const late=L.merge(data,frame(601,632));
  assert.deepEqual(late.bars.slice(-2).map(b=>[b.date,b.partial,b.volume]),
    [[date(630),true,60],[date(660),true,4]]);
  assert.equal(L.merge(partial,frame(601,632)).bars.at(-1).volume,4);
}

function nativeCutoff() {
  // 原生快照已覆盖这一分钟的部分成交，合成帧只覆盖截至整分的已完成分钟。
  for (const phase of ['start','end']) {
    const data=chart(phase==='start'?570:600,609);
    data.timestamp_phase=phase;
    data.klines.push({...bar(phase==='start'?600:630),high:19,volume:70});
    const original=JSON.stringify(data.klines);
    const older=frame(601,607);
    for (const seconds of [':47.821356',':00.000001',':00','']) {
      data.meta.bars_asof=date(607)+seconds;
      const result=L.merge(data,older);
      assert.equal(result.preview,null,'same minute cannot replace a newer native quote');
      assert.deepEqual([result.bars.at(-1).high,result.bars.at(-1).volume],[19,70]);
      assert.equal(result.bars.at(-1).through,date(607));
      assert.equal(L.merge(data,{...older,status:'busy',previous:older}).preview,null,
        'an old fallback frame must follow the same rule');
    }
    data.meta.bars_asof=date(607)+':47';
    const next=frame(601,608);
    next.bars.at(-1).high=20;
    assert.equal(L.merge(data,next).preview.high,20,'a later completed minute may take over');
    delete data.meta.bars_asof;
    data.meta.server_time=date(607)+':47';
    assert.equal(L.merge(data,older).preview,null,'server_time fallback uses the same ordering');
    data.symbol='AAPL';
    data.meta.server_time=date(607+12*60)+':47';
    assert.equal(L.merge(data,{...older,symbol:'AAPL',sessions:R.sessions.us}).preview,null,
      'compare in exchange time');
    assert.equal(L.merge(data,{...next,symbol:'AAPL',sessions:R.sessions.us}).preview.high,20);
    assert.equal(JSON.stringify(data.klines),original);
  }
}

function quoteOrdering() {
  // 原生柱为开盘标签时，09:30 的 5 分钟柱覆盖到 09:35。美股冬夏令时分别核对。
  for (const [ticker,d,start] of [
    ['600000.SH',day,'01:35'],['00700.HK',day,'01:35'],
    ['AAPL',day,'13:35'],['AAPL','2026-03-06','14:35'],
  ]) {
    const end=Date.parse(d+'T'+start+'Z');
    const data={symbol:ticker,period:'5m',timestamp_phase:'start',klines:[{date:d+' 09:30'}],
      meta:{bars_asof:new Date(end+8*3600000).toISOString().slice(0,19).replace('T',' ')}};
    const live=L.merge(data);
    assert.equal(live.through,d+' 09:35');
    assert.equal(L.quoteTime(data,live,end-1),undefined);
    assert.equal(L.quoteTime(data,live,end),'09:35:00');
    assert.equal(L.quoteTime(data,live,end+12000),'09:35:12');
    assert.equal(L.quoteTime(data,live,NaN),undefined);
    // 快照在同一个未收盘槽内，按交易所实际时间精确比较到毫秒。
    data.meta.bars_asof=new Date(end+8*3600000-26750).toISOString().slice(0,23);
    const partial=L.merge(data);
    assert.equal(partial.through,d+' 09:34');
    assert.equal(L.quoteTime(data,partial,end-26751),undefined);
    assert.equal(L.quoteTime(data,partial,end-26750),'09:34:33');
  }
}

function missingAndIsolated() {
  const data=chart(600,602);
  const f=frame(601,612);
  f.bars.splice(2,1);
  assert.equal(L.merge(data,f).status,'gap');
  f.previous=frame(601,602);
  const prior=L.merge(data,f);
  assert.equal(prior.status,'gap');
  assert.equal(prior.preview.volume,4);
  assert.match(prior.message,/10:02/);
  for (const status of ['busy','denied','unavailable','missing']) {
    const stale=L.merge(data,{...f,status});
    assert.equal(stale.preview.through,date(602));
    assert.equal(stale.status,status);
  }
  for (const disallow of [{user_id:3},{period:'5m'},{symbol:'AAPL'},{adjust:'hfq'}]) {
    assert.equal(L.merge(data,{...f,previous:{...f.previous,...disallow}}).preview,null);
  }
  const full=frame(601,612);
  for (const foreign of [{symbol:'AAPL'},{adjust:'none'},{period:'5m'}]) {
    assert.equal(L.merge(data,{...full,...foreign}).bars,data.klines);
  }
  for (const options of [{segment_window:{}},{meta:{adjust:'hfq'}},{period:'1m'}])
    assert.equal(L.merge({...data,...options},full).bars,data.klines);
  const old=chart(600,602);
  old.klines=[{...bar(600),date:'2026-03-05 15:00'}];
  assert.equal(L.merge(old,frame(571,581)).status,'gap');
  assert.match(L.merge(old,frame(571,581)).message,/2026-03-05 15:00/);
  old.klines[0].date='2026-03-06 15:00';
  const auction={...row(570),high:29,volume:400};
  const nextDay={...frame(571,581),bars:[auction,...feed(571,581)],phase:'end_with_auction'};
  const result=L.merge(old,nextDay);
  assert.equal(result.preview.date,date(600));
  assert.equal(result.preview.volume,22);
  assert.equal(result.preview.high,15);
  assert.equal(L.merge(old,{...nextDay,asOf:'2026-03-10 09:41',previous:nextDay}).preview,null);
  const first=chart(630,605);
  first.klines=[bar(630)];
  assert.equal(L.merge(first,frame(571,607)).bars.length,1);
  assert.equal(L.merge(first,frame(601,607)).preview.volume,14);
  const dayAfter={...nextDay,asOf:'2026-03-10 09:41',previousClose:date(900)};
  assert.equal(L.merge(first,dayAfter).status,'gap');
}

function phasesAndSessions() {
  const afternoon=chart(690,781);
  const lunch={...frame(781,792),bars:[...feed(690,700),...feed(781,792)]};
  assert.equal(L.merge(afternoon,lunch).preview.volume,24);
  assert.equal(L.merge(afternoon,lunch).preview.date,date(810));
  for (const size of [5,15,30,60]) {
    const begin=chart(570,603,size+'m');
    begin.timestamp_phase='start';
    const end=570+size+3;
    const f={...frame(570+size,end-1),asOf:date(end),phase:'start'};
    if (size<60) begin.meta.server_time=date(end);
    else begin.meta.server_time=date(632);
    const view=L.merge(begin,f);
    assert.equal(view.preview.date,date(570+size));
    assert.equal(view.preview.volume,6);
    assert.equal(view.preview.through,date(end));
    assert.equal(view.preview.close,row(end-1).close);
  }
  const us=chart(930,960,'60m');
  us.symbol='AAPL';
  us.meta.server_time='2026-03-10 03:31';
  const last={...frame(931,960),symbol:'AAPL',sessions:R.sessions.us};
  assert.equal(L.merge(us,last).preview.date,date(960));
  assert.equal(L.merge(us,last).preview.volume,60);
  const hk=chart(690,691,'60m');
  hk.symbol='00700.HK';
  const early={...frame(691,720),symbol:hk.symbol,sessions:[[570,720]]};
  assert.equal(L.merge(hk,early).preview.volume,60);
  assert.equal(L.merge(hk,early).status,'pending');
  assert.equal(L.exchangeTime('AAPL',Date.parse('2026-03-09T13:32Z')),'2026-03-09 09:32');
  assert.equal(L.exchangeTime('AAPL',Date.parse('2026-03-06T14:32Z')),'2026-03-06 09:32');
}

function cutoffs() {
  for (const [period,end] of [['1d','2026-03-09 15:00'],['1w','2026-03-13 15:00'],['1M','2026-03-31 15:00']]) {
    const data={symbol,period,klines:[{date:day}],meta:{period_close:end,server_time:date(689)}};
    assert.equal(L.merge(data).forming,true);
    data.meta.server_time=end;
    assert.equal(L.merge(data).forming,false);
    data.meta.bars_asof=date(689);
    assert.equal(L.merge(data).forming,true,'缓存时钟不能确认为收盘');
    data.meta.bars_asof=end;
    assert.equal(L.merge(data).forming,false);
    if (period==='1d') {
      data._lastQuoteStamp={date:day,ts:777,rev:99};
      data._lastTailQuoteStamp={date:day,ts:776,rev:100};
      assert(L.merge(data).indicatorsPending);
      data._lastTailQuoteStamp.ts=777;
      assert(!L.merge(data).indicatorsPending);
    }
  }
  const m=chart(602,601,'1m');
  assert(L.merge(m).forming);
  m.meta.server_time=date(602);
  assert(!L.merge(m).forming);
  m.timestamp_phase='start';
  assert(L.merge(m).forming);
  m.meta.server_time=date(603);
  assert(!L.merge(m).forming);
}

function segmentClose() {
  const M=require('../static/js/macd-ellipses.js');
  const data=chart(600,612);
  Object.assign(data,{timestamp_phase:'start',segment_window:{},segment_more:{after:true}});
  data.klines[0].date=date(570);
  const items=data.klines.map((bar,i)=>{
    bar.macd_hist=i?2:5;
    return {id:String(i),mode:'range',color:'red',adjust:'forward',start:bar.date,end:bar.date};
  });
  const status=()=>M.analyze(items,data.klines,{...data,forming:L.merge(data).forming})[1].red.status;
  for (const after of [true,false]) {
    data.segment_more.after=after;
    data.meta.server_time=date(612);
    assert.equal(status(),'candidate','pagination is independent of the 10:30 close');
    data.meta.server_time=date(630);
    assert.equal(status(),'confirmed');
    data.meta.bars_asof=date(612);
    assert.equal(status(),'candidate','later UI clock cannot settle an old snapshot');
    delete data.meta.bars_asof;
  }
  data.segment_more.after=true;
  data.timestamp_phase='end';
  assert(!L.merge(data).forming);
  data.tail_incomplete=true;
  assert(L.merge(data).forming);
}

async function lifecycle() {
  const handlers={};
  const doc=globalThis.document={hidden:true,addEventListener:(e,h)=>handlers[e]=h, removeEventListener:e=>delete handlers[e]};
  const calls=[], timers=new Map();
  let id=0;
  globalThis.setTimeout=(cb,ms)=>{timers.set(++id,{cb,ms});return id;};
  globalThis.clearTimeout=i=>timers.delete(i);
  Date.now=()=>Date.parse('2026-03-09T02:12:05Z');
  globalThis.fetch=(url,opts)=>new Promise(resolve=>calls.push({url,opts,resolve}));
  const events=[];
  let active=true;
  const data=chart(600,612);
  const options={symbol,period:'30m',user_id:9,active:()=>active,getChart:()=>data};
  const cancel=L.subscribe(options,f=>events.push(f));
  const visible=h=>{doc.hidden=h;handlers.visibilitychange();};
  assert.equal(calls.length,0);
  visible(false);
  assert.equal(calls.length,1);
  assert.match(calls[0].url,/chan-preview.+user_id=9/);
  visible(true);
  assert(calls[0].opts.signal.aborted);
  visible(false);
  const response={ok:true,status:200,json:async()=>({...frame(601,612),user_id:9,second:5})};
  calls[0].resolve({ok:false,status:409});
  await new Promise(setImmediate);
  assert.equal(events.length,0);
  calls[1].resolve(response);
  await new Promise(setImmediate);
  assert.equal(events.length,1);
  assert.equal(timers.size,1);
  assert.equal([...timers.values()][0].ms,58000);
  for (const end of [613,614]) {
    visible(false);
    const gapped=frame(601,end);
    gapped.bars.splice(12,1);
    calls.at(-1).resolve({...response,json:async()=>({...gapped,user_id:9,second:5})});
    await new Promise(setImmediate);
    const latest=L.merge(data,events.at(-1));
    assert.equal(latest.status,'gap');
    assert.equal(latest.preview.through,date(612));
  }
  active=false;
  visible(false);
  assert.equal(calls.length,4);
  active=true;
  visible(false);
  assert.equal(calls.length,5);
  cancel();
  calls.at(-1).resolve(response);
  await new Promise(setImmediate);
  assert.equal(events.length,3);
  assert.equal(timers.size,0);
  assert.equal(handlers.visibilitychange,undefined);
  L.subscribe({...options,period:'1m'},()=>assert.fail())();
  L.subscribe({...options,adjust:'hfq'},()=>assert.fail())();
  Date.now=()=>Date.parse('2026-03-09T04:12:00Z');
  L.subscribe(options,()=>assert.fail())();
  assert.equal(calls.length,5,'1m、复权不符、午休不取数');
}

replacementAndCalibration();
nativeCutoff();
quoteOrdering();
missingAndIsolated();
phasesAndSessions();
cutoffs();
segmentClose();
lifecycle().catch(error=>{console.error(error);process.exitCode=1;});
