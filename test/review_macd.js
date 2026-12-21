/* 同一组统计圈从原图到选区、逐根回放、盲练和本机复盘包。 */
'use strict';
const assert = require('node:assert/strict');
global.window = global;
const capture = require('../static/js/review-capture.js');
const editor = require('../static/js/review-editor.js');
const replay = require('../static/js/review-replay.js');
const macd = require('../static/js/macd-ellipses.js');
require('../static/js/review-pack.js');
const bar=(time,macd_hist)=>({time,macd_hist,open:10,close:11,high:12,low:9,volume:1,amount:11});
const bars=Array.from({length:28},(_,i)=>bar('2026-03-'+String(i+1).padStart(2,'0'),1));
const time=n=>bars[n-1].time;
const circle=(id,a,b,props={})=>({id,start:time(a),end:time(b),mode:'range',color:'red',adjust:'forward',refs:{},...props});
const source={
  period:'1d',symbol:'600000.SH',adjust:'forward',drawings:[],total:bars.length,offset:3,bars:bars.slice(3),
  macdEllipses:[
    circle('live-left',8,12),circle('live-green',10,14,{mode:'both'}),
    circle('live-current',16,24,{mode:'both',reverse:true,refs:{green:'live-green',red:'live-left'}}),
    circle('live-right',22,26),circle('live-adjust',11,13,{adjust:'none'})
  ]
};
const cut=(f=source,draw=true)=>capture.payload(f,{start:9,end:23},{macd:true,draw});
bars[9].macd_hist=-10;
bars[15].macd_hist=-6;
const snap=cut();
assert.equal(snap.objects.length,2);
assert.equal(cut(source,false).objects.length,0);
const [ref,current]=snap.objects;
assert.equal(ref.start,time(10));
assert.equal(current.end,time(24));
assert.equal(current.reverse,true);
assert.deepEqual([ref.progress,current.progress],[5,15]);
assert.deepEqual(current.refs,{red:'@missing',green:ref.id});
assert.equal(JSON.stringify(snap.objects).includes('live-'),false);
assert.equal(JSON.stringify(snap.objects).includes('macd_hist'),false);
assert.notEqual(cut().objects[0].id,ref.id);
assert.equal(source.macdEllipses[2].refs.red,'live-left');
const ordinary={type:'ellipse',id:'ordinary',points:[{time:time(14),price:10},{time:time(24),price:12}]};
function visible(doc,n,ctx={}) {
  const {bars,values}=replay.visible(doc,n,doc.period);
  const frame=bars.map((b,i)=>({...b,macd_hist:values.macd_hist[i]}));
  const items=doc.objects.filter(o=>o.type==='macdEllipse' && editor.canShow(o,
    {period:doc.period,adjust:'forward',macd:true,progress:n,...ctx},bars.at(-1)?.time));
  return macd.analyze(items,frame,{period:doc.period,calendar:doc,forming:!!bars.at(-1)?.partial});
}
function compare(doc) {
  assert.equal(visible(doc,14).length,1);
  const [,c]=visible(doc,15);
  assert.equal(c.red.area,8);
  assert.equal(c.red.reason,'参照未截入');
  assert.equal(c.red.change,null);
  assert.equal(c.green.refId,ref.id);
  assert.equal(c.green.status,'confirmed');
  assert.equal(c.green.change,-40);
  assert.equal(visible(doc,15,{macd:false}).length,0);
  assert.equal(visible(doc,15,{adjust:'none'}).length,0);
  assert.equal(visible(doc,15,{blind:true,practice:'new'}).length,0);
}
compare(snap);
const practice={...ref,id:'mine',practice:'p1',progress:14,refs:{green:'deleted'}};
const session={...snap,objects:[...snap.objects,ordinary,practice],
  attempts:[{key:'p1',period:'1d',cursor:15,start:14}],practiceMode:{key:'p1',blind:true,cursor:15}};
const ctx={blind:true,practice:'p1'};
assert.equal(visible(session,14,ctx).length,1);
assert.equal(visible(session,13,ctx).length,0);
assert.equal(visible(session,15,{...ctx,practice:'p2'}).length,0);

// 提前缓存的反色柱不能反向影响此前逐根回放的图层、锚点或判断。
function waveSnap(newColor) {
  const rows=bars.map((b,i)=>({...b,macd_hist:i<12?4:i===12?-1:i===24?newColor:1}));
  return capture.payload({...source,bars:rows,offset:0,
    macdEllipses:[circle('p',9,12),circle('w',14,newColor>0?28:24,{mode:'wave'})]},
    {start:0,end:27},{draw:true,macd:true});
}
const wave=waveSnap(-1);
assert.equal(visible(wave,13).length,1);
assert.equal(visible(wave,24)[1].red.status,'candidate');
assert.equal(visible(wave,25)[1].red.status,'confirmed');
assert.equal(visible(wave,24)[1].red.status,'candidate');
const future=waveSnap(1);
const readings=doc=>visible(doc,24).map(({first,last,red})=>[first,last,red.area,red.change,red.status]);
assert.deepEqual(readings(wave),readings(future));
assert.equal(visible(future,25)[1].red.status,'candidate');

// 周一未收盘，续播时改标周五。退回截取帧必须恢复当时的候选。
const week={...source,offset:0,total:2,period:'1w',incomplete:true,
  bars:[bar('2026-03-06',1),bar('2026-03-09',.8)],
  macdEllipses:[circle('p',2,2),circle('c',13,13)]};
const weekly=capture.payload(week,{start:0,end:1},{draw:true,macd:true});
assert.equal(weekly.objects[1].start,'2026-03-09');
replay.applyPage(weekly,{finalBar:bar('2026-03-13',1.2),bars:[bar('2026-03-20',-1)]});
function recheck(doc) {
  assert.equal(visible(doc,2)[1].red.status,'candidate');
  assert.equal(visible(doc,3)[1].red.area,1.2);
  assert.equal(visible(doc,3)[1].red.status,'none');
  assert.equal(visible(doc,2)[1].red.area,.8);
}
recheck(weekly);
const minute=n=>bar('2026-03-06 09:'+String(n),n);
const partial=replay.resample([minute(31),minute(32)],{period:'1m'},'5m')[0];
assert.ok(partial.partial && !partial.incomplete);
const gap=replay.resample([minute(31),minute(33)],{period:'1m'},'5m')[0];
assert.ok(gap.partial && gap.incomplete);

// 原生逐根回放整根缺失，不能把 09:34～36 当成完整的两根柱。
const intraday={period:'1m',symbol:'600000.SH',source:'chart',indicators:{macd:true},adjust:'forward',
  bars:[31,32,33,34,36].map((n,i)=>({...minute(n),macd_hist:i<3?2:1})),
  objects:[[31,33],[34,36]].map(([a,b],i)=>circle(String(i),1,2,{type:'macdEllipse',period:'1m',
    start:minute(a).time,end:minute(b).time}))};
assert.equal(visible(intraday,4).length,1);
const broken=visible(intraday,5)[1].red;
assert.deepEqual([broken.reason,broken.change,broken.status],['数据不足',null,'none']);
intraday.bars.splice(4,0,{...minute(35),macd_hist:1});
assert.equal(visible(intraday,6)[1].red.status,'confirmed');

// 缺失 09:46～50 整桶，前后两桶本身都完整。起始标签的分钟源合成后按结束标签核对。
for (const phase of ['start','end']) {
  const inputs=[10,14,10,10,10].flatMap((close,i)=>Array.from({length:5},(_,j)=>({
    ...minute((phase==='start'?30:31)+5*i+j),close})));
  const doc={...intraday,timestamp_phase:phase,bars:inputs.filter((_,i)=>i<15 || i>=20)};
  const items=[[35,40],[45,55]].map(([a,b],i)=>circle(String(i),1,2,{
    start:minute(a).time,end:minute(b).time}));
  const read=()=>{
    const {bars,values}=replay.visible(doc,doc.bars.length,'5m');
    assert.ok(bars.every(b=>!b.incomplete && !b.partial));
    return macd.analyze(items,bars.map((b,i)=>({...b,macd_hist:values.macd_hist[i]})),
      {period:'5m',calendar:doc})[1].red;
  };
  assert.equal(read().reason,'数据不足');
  doc.bars=inputs;
  assert.equal(read().status,'confirmed');
}

// 走看盘控制器的真实快照，验证筛掉残缺波段或锚点时仍保留比较暂停状态。
async function omittedReference() {
  const scope={symbol:intraday.symbol,period:'1m',user_id:9};
  const items=[[31,32],[34,34],[37,38]].map(([start,end],i)=>circle(['live-a','live-b','live-c'][i],1,1,{
    start:minute(start).time,end:minute(end).time,mode:i===1?'wave':'range'}));
  const rows=[5,5,-1,1,1,-1,2,2].map((macd_hist,i)=>({...bar(minute(31+i).time,macd_hist),date:minute(31+i).time}));
  const data={...scope,meta:{adjust:'forward',server_time:'2026-03-06 10:00:00'}};
  Object.assign(global,{MacdEllipses:macd,ChanLive:require('../static/js/chan-live.js'),
    STATE:{...scope,klineData:data,draw:{visible:true,undo:[],_loadedUserId:scope.user_id}},
    redrawDrawings(){},showToast:msg=>assert.fail(msg)});
  require('../static/js/macd-draw.js');
  const load=async()=>{
    const previous=global.fetch;
    global.fetch=async()=>Response.json({...scope,items,revision:1});
    try {await MacdDraw.load(true);}
    finally {global.fetch=previous;}
  };
  const cut=(missing,start=0)=>{
    data.klines=rows.filter((_,i)=>i+31!==missing);
    const bars=data.klines.map(({date,...b})=>b);
    return capture.payload({...scope,bars,offset:0,total:bars.length,drawings:[],macdEllipses:MacdDraw.snapshot()},
      {start,end:bars.length-1},{draw:true,macd:true});
  };
  await load();
  for (const missing of [35,34]) {
    const doc=cut(missing);
    assert.equal(doc.objects.length,2);
    const assertBlocked=d=>{
      const n=d.bars.length;
      assert.equal(visible(d,n-1).length,1);
      const last=visible(d,n).at(-1).red;
      assert.equal(last.status,'none');
      assert.equal(last.reason,'参照未截入');
      assert.equal(last.area,4);
      assert.equal(last.change,null);
      assert.equal(visible(d,n-1).length,1);
      assert.deepEqual(visible(d,n,{blind:true,practice:'mine'}),[]);
      assert.deepEqual(d.objects.at(-1).refs,{red:'@missing'});
      assert.ok(!JSON.stringify(d.objects).includes('live-'));
    };
    assertBlocked(doc);
    assertBlocked(await ReviewPack.importPack(await ReviewPack.exportPack(doc)));
    // 复盘可显式切回自动，也可手动选中 A。原图仍保持自动。
    const [a,c]=doc.objects;
    for (const refs of [{},{red:a.id}]) {
      const edited={...doc,objects:[a,{...c,refs}]};
      assert.equal(visible(edited,doc.bars.length).at(-1).red.change,-60);
    }
    assert.deepEqual(MacdDraw.snapshot().at(-1).refs,{});
    const restored=cut();
    assert.equal(restored.objects.length,3);
    assert.deepEqual(restored.objects.at(-1).refs,{});
    assert.equal(visible(restored,8).at(-1).red.change,100);
  }
  // B 被选区左端裁掉，较早但完整的 A 仍在选区内，不能让 C 跳过原参照 B。
  items[0]={...items[0],start:minute(32).time,end:minute(32).time};
  items[1]={...items[1],start:minute(31).time,end:minute(35).time,mode:'range'};
  await load();
  const clipped=cut(undefined,1);
  assert.deepEqual(clipped.objects.at(-1).refs,{red:'@missing'});
  assert.equal(visible(clipped,7).at(-1).red.reason,'参照未截入');
  // 红绿分算中只有红侧参考缺失，绿侧原有自动和手动选择均保留。
  items[0]={...items[0],start:minute(31).time,end:minute(33).time,mode:'both'};
  items[1]={...items[1],start:minute(34).time,end:minute(35).time};
  rows[2].macd_hist=-5;
  rows[7].macd_hist=-2;
  for (const refs of [{},{green:items[0].id}]) {
    items[2]={...items[2],mode:'both',refs};
    await load();
    const doc=cut(35);
    const [a,c]=doc.objects;
    assert.deepEqual(c.refs,{red:'@missing',...(refs.green?{green:a.id}:{})});
    const result=visible(doc,7).at(-1);
    assert.equal(result.red.reason,'参照未截入');
    assert.equal(result.green.change,-60);
    assert.equal(result.green.status,'confirmed');
  }
  MacdDraw.leave();
}

(async()=>{
  await omittedReference();
  for(const doc of [session,weekly]) {
    const reopened=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    assert.deepEqual(reopened.objects,doc.objects);
    await replay.prepare(reopened);
    if (doc===weekly) recheck(reopened);
    else {
      compare(reopened);
      assert.deepEqual(reopened.practiceMode,session.practiceMode);
      assert.equal(visible(reopened,14,ctx)[0].green.reason,'参照失效');
    }
  }
  for (const change of [{mode:'bad'},{refs:{red:42}},{refs:{blue:'unknown'}},{end:'2000-01-01'},
    {area:100},{adjust:'raw'},{start:'2026-02-31'},{points:[]},{reverse:1}]) {
    assert.throws(()=>ReviewPack.metadata({...snap,objects:[{...ref,...change}]}),/MACD/);
  }
  assert.throws(()=>ReviewPack.metadata({type:'image',objects:[ref]}),/MACD/);
})().catch(e=>{console.error(e);process.exitCode=1;});
