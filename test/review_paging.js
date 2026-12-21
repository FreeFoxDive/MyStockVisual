/* Exercise the real chart window, capture, review paging and offline file round trip. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const chart = require('../static/js/chart-indicators.js');
const capture = require('../static/js/review-capture.js');
const replay = require('../static/js/review-replay.js');
global.window=global;
require('../static/js/review-pack.js');
const index = fs.readFileSync('static/index.html','utf8');
const review = fs.readFileSync('static/js/review.js','utf8');
const captureSource = fs.readFileSync('static/js/review-capture.js','utf8');
function extract(src,name,context) {
  const fn = src.match(new RegExp('^( *)(?:async )?function '+name+'\\([\\s\\S]*?^\\1\\}', 'm'));
  assert.ok(fn,name);
  return new Function(...Object.keys(context),'return '+fn[0])(...Object.values(context));
}
const bar=(time,close)=>({time,open:close,high:close,low:close,close,volume:close*10,amount:close*100,obv:close});
const fields=['date','open','high','low','close','volume','amount','obv','boll_mid','boll_up','boll_low'];
const row=b=>fields.map(k=>b[k==='date'?'time':k]??null);
const unpack=extract(index,'unpackChartRows',{});
const roundtrip=async doc=>{
  const copy=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
  await replay.prepare(copy,1);
  return copy;
};
function page(doc,previous,replacement,bars,meta={}) {
  const last=doc.future.at(-1) || doc.finalBar || doc.bars.at(-1);
  global.ReviewIO={request:async(path,uid,method,body)=>{
    const q=new URLSearchParams(path.split('?')[1]);
    assert.equal(method,'GET'); assert.equal(body,undefined);
    assert.equal(q.get('segment_after'),last.time);
    assert.equal(q.has('review_incomplete'),!!(last.partial || (!doc.future.length && doc.incomplete && !doc.finalBar)));
    for (const key of q.keys()) assert.ok(['symbol','period','adjust','segment_after','verify','history','review_incomplete','single'].includes(key),key);
    return {period:doc.period,meta:{adjust:'forward'},fields,has_more:false,
      anchor_time:last.time,anchor_close:last.close,anchor_obv:last.obv,
      previous_time:previous?.time,previous_close:previous?.close,previous_obv:5,
      anchor_row:replacement && row(replacement),rows:bars.map(row),...meta};
  }};
}
async function extend(doc,blind=false) {
  const meta={asset:'old'}, seen=[];
  const total=()=>doc.bars.length+doc.future.length;
  const run=extract(review,'extend',{replay,doc,meta,total,account:()=>1,blind,privacy:false,
    stream:null,exhausted:false,busy:false,cursor:total(),$:()=>({}),
    io:{invalidate:d=>{assert.equal(d,doc);seen.push('invalidate');}},
    dirtyNow:()=>seen.push('dirty'),render:()=>seen.push('draw'),toast:()=>seen.push('toast')});
  await run(false);
  assert.equal(meta.asset,null);
  assert.deepEqual(seen.slice(0,2),['invalidate','dirty']);
  if (blind) assert.ok(!seen.includes('toast'));
  return seen;
}
async function rollover(period,dates) {
  const [first,partial,final,next,settled,after]=dates;
  const a=bar(first,10), b=bar(partial,11), c=bar(final,14), d=bar(next,18);
  const doc={type:'interval',source:'chart',period,symbol:'000001.SH',bars:[a],future:[b],
    indicators:{obv:true,boll:true},bollParams:{n:2,k:1}};
  page(doc,a,c,[d]);
  await extend(doc);
  assert.deepEqual(doc.future.map(b=>b.time),[final,next]);
  assert.equal(doc.finalBar,undefined);
  const view=replay.visible(doc,3,period);
  assert.deepEqual(view.values.boll_mid,[null,12,16]);
  assert.deepEqual(view.values.obv,[10,19,23]);
  assert.equal(view.bars[1].volume,140);
  assert.deepEqual(replay.visible(doc,1,period).bars,[a]);
  page(doc,doc.future[0],bar(settled,24),[]);
  assert.ok((await extend(doc,true)).includes('draw'));
  assert.equal(doc.future.length,2);
  const saved=await roundtrip(doc);
  assert.equal(saved.future[1].time,settled);
  assert.deepEqual(replay.visible(saved,3,period).values.boll_mid,[null,12,19]);
  // A new page cannot append the corrected anchor twice, or move it into a later period.
  page(doc,doc.future[0],bar(after,26),[]);
  await assert.rejects(replay.more(doc,1),/原周期/);
  page(doc,doc.future[0],bar(settled,25),[bar(settled,31)]);
  await assert.rejects(replay.more(doc,1),/重复/);
  assert.equal(doc.future[1].close,24);

  // The original selected boundary has different semantics from the preloaded tail.
  const selected={...doc,bars:[a,b],future:[],incomplete:true};
  page(selected,a,c,[d]);
  await extend(selected);
  page(selected,selected.finalBar,bar(settled,24),[bar(after,32)]);
  await extend(selected);
  assert.equal(replay.visible(selected,2,period).bars[1].close,11);
  assert.deepEqual(replay.visible(selected,4,period).values.boll_mid,[null,12,19,28]);
  assert.equal(selected.future[0].obv,38);
  const restored=await roundtrip(selected);
  assert.deepEqual(replay.visible(restored,4,period).values.boll_mid,[null,12,19,28]);
  assert.deepEqual(replay.visible(restored,2,period).values.boll_mid,[null,10.5]);
  assert.deepEqual(replay.visible(restored,3,period).values.boll_mid,[null,12,19]);
  const online={...doc,source:'online',future:[b]};
  await replay.prepare(online,1);
  assert.equal(replay.visible(online,2,period).values.boll_mid[1],10.5);
  page(online,a,c,[]);
  await extend(online);
  assert.equal(replay.visible(online,2,period).values.boll_mid[1],12);
}
function watch(klines,seed,period='1d') {
  const STATE={symbol:'AAPL',period,maPeriods:[3,5,8],bollParams:{n:5,k:1},
    chart:{getWidth:()=>800,getHeight:()=>400},_drawnKlineWindow:{key:'ok'},draw:{visible:false},
    klineData:{klines,symbol:'AAPL',period,warmup_closes:seed}};
  const context={STATE,ChartIndicators:chart,annualMaEnabled:()=>period==='1d',ANNUAL_MA_PERIOD:250};
  const effectiveMaBoll=extract(index,'effectiveMaBoll',context);
  const noop=()=>{};
  const freeze=extract(captureSource,'freeze',{...context,effectiveMaBoll,realWindow:capture.realWindow,
    drawMapper:()=>({grid:{left:0,right:klines.length-1,bottom:400},idxAt:x=>x}),
    chartModel:()=>true,chartWindowKey:()=>'ok',paintFrame:noop,drawCtx:noop,
    cleanCanvas:()=>({width:800,height:400,getContext:()=>({save:noop,scale:noop,restore:noop})}),
    document:{getElementById:()=>({checked:false})},marketClock:{state:{}},isElderPeriod:()=>false});
  return {freeze,values:effectiveMaBoll(klines)};
}
async function compare(seed,end,start,replace) {
  const all=Array.from({length:25},(_,i)=>bar('2026-03-'+String(i+1).padStart(2,'0'),i+1));
  const defaults=chart.boll(all.map(b=>b.close),20,2);
  for (const [i,b] of all.entries()) for (const k of ['mid','up','low']) b['boll_'+k]=defaults[k][i];
  const klines=unpack({fields,rows:all.map(row)});
  const initial=klines.slice(0,end);
  if (replace) initial[end-1]={...initial[end-1],close:50,high:50};
  const frame=watch(initial,seed).freeze();
  const doc=capture.payload(frame,{start,end:end-1},{ma:true,boll:true,annualMa:true});
  assert.equal((doc.warmupCloses?.length || 0)+doc.warmup.length,Math.min(249,seed.length+start));
  page(doc,all[end-2],replace && all[end-1],all.slice(end));
  await extend(doc);
  const expected=watch(klines,seed).values;
  for (const src of [doc,await roundtrip(doc)]) {
    for (const n of [25,end+1,25]) {
      const {values}=replay.visible(src,n-start,'1d');
      for (const key of ['mid','low','up']) assert.deepEqual(values['boll_'+key],expected.boll[key].slice(start,n));
      for (const [j,p] of doc.maPeriods.entries()) assert.deepEqual(values['ma'+p],expected.ma[j].slice(start,n));
      assert.deepEqual(values.ma250,expected.annualMa.slice(start,n));
      if (n>=5) assert.equal(values.boll_mid.at(-1),n-2);
    }
    if (replace) assert.equal(replay.visible(src,end-start,'1d').bars.at(-1).close,50);
  }
}
async function sessions() {
  const first='2026-11-27',next='2026-11-30';
  const packet=(day,to,phase)=>({fields,rows:[row(bar(day+' 09:31',20))],
    timestamp_phases:{[day]:phase},trading_sessions:{[day]:[[570,to]]}});
  const half=packet(first,780,'end'), full=packet(next,960,'start');
  const frame=watch([...unpack(half),...unpack(full)],[],'1m').freeze();
  const doc=capture.payload(frame,{start:0,end:0},{});
  const copy=await roundtrip(doc);
  assert.deepEqual(copy.trading_sessions,{[first]:[[570,780]],[next]:[[570,960]]});
  assert.deepEqual(copy.timestamp_phases,{[first]:'end',[next]:'start'});
  const pages=[{...full,has_more:true,symbol:'AAPL',tail_incomplete:true},half];
  const online=extract(review,'online',{io:{request:async()=>pages.shift()},account:()=>1,replay,load:d=>d});
  const range=await online({symbol:'AAPL',start:first,end:next,period:'1m'});
  assert.deepEqual(range.trading_sessions,copy.trading_sessions);
  assert.ok(range.incomplete);
  const third='2026-12-01';
  page(doc,null,null,[bar(third+' 09:31',22)],{trading_sessions:{[third]:[[570,780]]}});
  await extend(doc);
  assert.deepEqual(doc.trading_sessions,{...copy.trading_sessions,[third]:[[570,780]]});
}
async function unfinishedPage() {
  const a=bar('2026-12-16',10),b=bar('2026-12-17',11),c=bar('2026-12-18',15);
  for (const source of ['chart','online']) {
    const doc={source,type:'interval',period:'1d',symbol:'000001.SH',bars:[a],future:[],
      indicators:{boll:true},bollParams:{n:2,k:1}};
    page(doc,null,null,[b],{tail_incomplete:true});
    await extend(doc);
    const saved=await ReviewPack.restore(ReviewPack.metadata(doc),[...ReviewPack.blocks(doc)]);
    assert.ok(saved.future[0].partial);
    await replay.prepare(saved,1);
    page(saved,bar(a.time,9),bar(b.time,12),[c]);
    await assert.rejects(replay.more(saved,1),/无法对齐/);
    page(saved,a,bar(b.time,12),[c]);
    await extend(saved);
    assert.ok(!saved.future[0].partial);
    assert.deepEqual(replay.visible(saved,3,'1d').values.boll_mid,[null,11,13.5]);
  }
}
(async()=>{
  await rollover('1w',['03-06','03-11','03-13','03-16','03-20','03-27'].map(s=>'2026-'+s));
  await rollover('1M',['01-30','02-11','02-27','03-16','03-31','04-30'].map(s=>'2026-'+s));
  await compare([],24,2,false);
  await compare([],24,2,true);
  await compare(Array.from({length:249},(_,i)=>i+12),3,1,false);
  await sessions();
  await unfinishedPage();
})().catch(e=>{console.error(e);process.exitCode=1;});
