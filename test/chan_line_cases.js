'use strict';
const assert=require('node:assert/strict');
global.window=global;
global.Drawings=require('../static/js/drawings.js');
global.ChanAnalysis=require('../static/js/chan-analysis.js');
global.ChanLines=require('../static/js/chan-lines.js');
global.ChartIndicators=require('../static/js/chart-indicators.js');
global.ReviewReplay=require('../static/js/review-replay.js');
global.ChanLive=require('../static/js/chan-live.js');
global.BarReadouts=require('../static/js/bar-readouts.js');
require('../static/js/chan-overlay.js');
require('../static/js/chan-tooltip.js');
require('../static/js/chan-review.js');
require('../static/js/chan-panel.js');
require('../static/js/review-pack.js');

const dates=i=>new Date(Date.UTC(2026,1,1+i)).toISOString().slice(0,10);
const line=ChanLines.create('first',dates(1),'forward',0);
function sample(turns=[14,12,16,13,15,11,14,12,17,14,15,10]) {
  const prices=[11,10];
  for (const n of turns) {
    const a=prices.at(-1);
    for (let i=1;i<=4;i++) prices.push(a+(n-a)*i/4);
  }
  prices.push(11);
  return prices.map((p,i)=>({date:dates(i),time:dates(i),high:p,low:p,close:p,open:p,volume:17,
    macd_hist:Math.sin(i)/10,macd_dif:Math.cos(i)/10}));
}
const bars=sample(), view=()=>ChanLines.view(line,bars,'1d',false);
const P={grid:{left:0,right:660,top:0,bottom:260},x:i=>10+i*12,y:p=>370-18*p};
const rendered=[];
const canvas=new Proxy({globalAlpha:1,measureText:s=>({width:s.length*8}),fillText:s=>rendered.push(s)},
  {get:(o,k)=>o[k]??(()=>{})});
async function captureFrozenFrame(rows,line,snapshot) {
  const symbol='600001.SH',period='1m';
  const saved=[{...line,snapshot},{...line,id:'b'}];
  global.BroadcastChannel=undefined;
  global.document={getElementById:()=>({dataset:{}})};
  global.STATE={symbol,period,draw:{visible:true,enabled:false,_loadedUserId:5,undo:[]},
    klineData:{symbol,period,klines:rows,meta:{adjust:'forward'}},_drawnKlineWindow:{futureBars:3}};
  global.redrawDrawings=()=>{};
  global.fetch=async()=>Response.json({symbol,period,user_id:5,revision:1,lines:saved});
  require('../static/js/chan-draw.js');
  await ChanDraw.load();
  const chanLines=ChanDraw.capture();
  ChanDraw.leave();
  return {symbol,period,offset:0,total:rows.length,drawings:[],chanLines,
    bars:rows.map(({date,...b})=>({...b,time:date}))};
}
const cases={
  boxIdentity(){
    const l=ChanLines.effective(line,{overlaps:true});
    const at=n=>ChanLines.view(l,bars.slice(0,n),'1d');
    const first=at(14), early=at(31), candidate=at(39), full=at(51);
    const key=ChanLines.boxKey(early,early.result.overlaps[0]);
    const center=ChanLines.boxKey(full,full.result.centers[0]);
    assert.equal(key,ChanLines.boxKey(first,first.result.overlaps[0]));
    assert.equal(center,ChanLines.boxKey(candidate,candidate.result.centers[0]));
    assert.equal(center,'new|1|2026-02-02|2026-02-14|2026-02-26');
    const boxes={[key]:{hidden:true},[center]:{color:'#aCb012'}};
    early.line=full.line={...l,boxes};
    assert.ok(ChanLines.boxStyle(early,early.result.overlaps[0]).hidden);
    assert.ok(!ChanLines.boxStyle(early,early.result.overlaps[1]).hidden);
    assert.ok(!ChanLines.boxStyle(full,full.result.overlaps[0]).hidden,'同编号换组，不能继承旧框的隐藏');
    assert.deepEqual(ChanLines.boxStyle(full,full.result.centers[0]),{hidden:false,color:'#aCb012'});
    const old=ChanLines.view({...l,boxes,rule:'old'},bars,'1d');
    assert.equal(ChanLines.boxStyle(old,old.result.centers[0]).color,undefined);
    const prefix=[{...bars[0],date:'2026-01-31'}];
    const shifted=ChanLines.view({...l,boxes},prefix.concat(bars),'1d');
    assert.equal(ChanLines.boxKey(shifted,shifted.result.centers[0]),center,'补左侧行情不改变标识');
    // 10 个线段依次折返，基础枢右沿不断延长，直到出现上一级。
    const turns=[];
    for (let i=0;i<10;i++) turns.push(...(i%2?[11.5,14.5,10]:[14.5,11.5,16]));
    const rows=sample(turns);
    const before=ChanLines.view(l,rows.slice(0,51),'1d'), after=ChanLines.view(l,rows,'1d');
    assert.ok(after.result.centers[0].to>before.result.centers[0].to);
    assert.equal(ChanLines.boxKey(after,after.result.centers[0]),ChanLines.boxKey(before,before.result.centers[0]));
    assert.equal(ChanLines.boxKey(after,after.result.centers[1]),['new',2,dates(1),dates(37),dates(73)].join('|'));
    for (const period of ['1w','1M']) {
      const get=offset=>{
        const data=bars.map((b,i)=>({...b,date:new Date(period==='1w'?Date.UTC(2026,0,5+7*i+offset):
          Date.UTC(2026,i,1+offset)).toISOString().slice(0,10)}));
        const v=ChanLines.view({...l,start:data[1].date},data,period);
        return ChanLines.boxKey(v,v.result.centers[0]);
      };
      assert.equal(get(0),get(4),'周期内换日期标签不换框');
    }
  },
  boxPivots(){
    // 第 10 笔低于第 8 笔，高于第 6 笔，只有选到第 8 笔为参照才产生面积背离。
    const data=sample([14,12,16,13,15,11,14,12,17,11.5,15,10]);
    const v=ChanLines.view(line,data,'1d'), base=v.result;
    const key=ChanLines.boxKey(v,base.centers[0]);
    const hidden={...line,boxes:{[key]:{hidden:true,color:'#aabbcc'}}};
    const pen=n=>v.result.comparisons[n-1];
    const signal=n=>v.result.signals.find(s=>s.unit==='pen' && s.current.number===n);
    const show=(l,regions=[])=>{v.line=l; ChanLines.applyPivots(v,regions);};
    assert.equal(pen(10).reference,null);
    const snap=ChanLines.snapshot(v);
    for (const l of [hidden,ChanLines.effective(line,{centers:false}),ChanLines.effective(line,{'level-1':false}),
      ChanLines.effective({...line,overrides:{'level-1':true}},{centers:false})]) {
      show(l);
      assert.equal(pen(10).reference.number,8);
      assert.equal(signal(10).kind,'area');
      assert.equal(signal(10).confirmedAt,42);
      assert.equal(v.result.centers,base.centers);
      assert.equal(v.result.overlaps,base.overlaps);
      assert.equal(v.result.signals.at(-1),base.signals.at(-1),'高级别信号不受笔参照变化影响');
      assert.deepEqual(ChanLines.snapshot(v),snap);
    }
    const rect={id:'manual',left:29,right:33,low:10,high:16};
    show(hidden,[rect]);
    assert.equal(pen(10).reference.number,6);
    assert.equal(pen(10).pivotNote,'跳过手动中枢');
    assert.equal(signal(10),undefined);
    assert.equal(pen(11).pivotNote,undefined,'隐藏自动中枢引起的参照变化不能标成跳过手动中枢');
    show(hidden,[]);
    assert.equal(signal(10).reference.number,8,'删除最后一个手画框不能恢复已隐藏中枢');
    const seventh={...rect,left:25,right:29};
    show(line,[seventh]);
    assert.equal(signal(9).confirmedAt,50);
    show(hidden,[seventh]);
    assert.equal(signal(9).reference.number,5);
    assert.equal(signal(9).confirmedAt,38,'移除自动归属后，确认时间只看剩余证据');
    show(ChanLines.effective({...line,overrides:{centers:true}},{centers:false}));
    assert.equal(v.result,base);
    show({...line,boxes:{[key]:{color:'#faba00'}}});
    assert.equal(v.result,base,'换色不改变笔比较');
    assert.equal(ChanLines.view(line,data,'1d').result,base);
    const split=data.concat(data).map((b,i)=>({...b,date:dates(i),gapBefore:i===data.length}));
    const gap=ChanLines.view(hidden,split,'1d');
    ChanLines.applyPivots(gap,[]);
    assert.equal(gap.result.comparisons[9].reference.number,8);
    assert.equal(gap.result.comparisons[12].reference,null,'不跨缺口');
    assert.equal(gap.result.comparisons[21].reference,null,'另一中枢继续有效');
    // 第 11 笔在手画框内。只有隐藏自动框后，未完成的第 13 笔才能用第 9 笔预估。
    const rows=sample([14,12,16,13,15,11,14,12,17,14,15,10,18]).slice(0,-1);
    rows.forEach((b,i)=>{b.macd_hist=i<49 ? .2 : [0,0,.02,.03,.033][i-49];});
    const live=ChanLines.view(hidden,rows,'1d',true);
    const manual=[{...rect,left:41,right:45}];
    ChanLines.applyPivots(live,manual);
    const estimate=()=>live.result.signals.find(s=>s.kind==='estimate');
    assert.deepEqual([estimate().reference.number,estimate().current.number,estimate().estimatedArea],[9,13,.166]);
    live.line=line;
    ChanLines.applyPivots(live,manual);
    assert.equal(estimate(),undefined);
  },
  async boxReplay(){
    const period='1m', data=sample().map((b,i)=>({...b,
      date:new Date(Date.UTC(2026,2,9,9,31+i)).toISOString().slice(0,16).replace('T',' ')}));
    const l=ChanLines.create('a',data[1].date,'forward',0);
    const v=ChanLines.view(l,data,period), key=ChanLines.boxKey(v,v.result.centers[0]);
    const overlap=ChanLines.boxKey(v,v.result.overlaps[0]);
    l.show.overlaps=true;
    l.boxes={[key]:{hidden:true},[overlap]:{color:'#125534'}};
    const frame=await captureFrozenFrame(data,l,ChanLines.snapshot(v));
    const capture=require('../static/js/review-capture.js');
    const doc=capture.payload(frame,{start:8,end:50},{draw:true,macd:true});
    const reopened=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    assert.deepEqual(reopened.chanLines[0].boxes,l.boxes);
    for (const count of [43,31,43]) {
      const views=ChanReview.build(reopened,reopened.bars.slice(0,count),period);
      assert.deepEqual(views.map(item=>item.frozen),[true,false]);
      for (const entry of views) {
        assert.ok(ChanLines.boxStyle(entry,entry.result.centers[0]).hidden);
        if (count===43) {
          assert.equal(entry.result.comparisons[9].reference.number,8);
          assert.equal(ChanLines.boxStyle(entry,entry.result.overlaps[0]).color,'#125534');
        }
      }
    }
    const valid=doc.chanLines[0];
    // 旧包只保存图层显隐。冻结行情与跟踪行情分别使用截取当时的样式。
    const legacy=doc.chanLines.map(({boxes,...cfg})=>cfg);
    legacy[0].levels=[1];
    const old=await ReviewPack.importPack(await ReviewPack.exportPack({...doc,chanLines:legacy}));
    const [a,b]=ChanReview.build(old,old.bars,period);
    assert.equal(a.result.comparisons[9].reference.number,8);
    assert.equal(b.result.comparisons[9].reference,null);
    for (const boxes of [null,[],{bad:{hidden:true}},{[key]:{}},{[key]:{hidden:false}},
      {[key]:{color:'red;'}},{[key]:{hidden:true,extra:1}},{[key.replace('09:32','09:99')]:{hidden:true}}])
      assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...valid,boxes}]}),/缠论/);
  },
  async frozenPrefix(){
    const capture=require('../static/js/review-capture.js'), period='1m';
    const data=sample().map((b,i)=>({...b,
      date:new Date(Date.UTC(2026,5,1,9,31+i)).toISOString().slice(0,16).replace('T',' ')}));
    for (const [origin,savedLeft,chartLeft] of [[1,0,1],[1,1,0],[2,0,2],[2,0,1],[2,1,0]]) {
      const l=ChanLines.create('a',data[origin].date,'forward',0);
      const original=ChanLines.view(l,data.slice(savedLeft),period);
      const frame=await captureFrozenFrame(data.slice(chartLeft),l,ChanLines.snapshot(original));
      const doc=capture.payload(frame,{start:origin-chartLeft,end:frame.total-1},{draw:true,macd:true});
      const pack=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
      for (const n of [pack.bars.length,1,pack.bars.length]) {
        const [v,active]=ChanReview.build(pack,ReviewReplay.visible(pack,n,period).bars,period);
        const expected=ChanLines.view(l,data.slice(savedLeft,origin+n),period);
        assert.deepEqual(v.result,expected.result,'冻结线只使用原有的前驱');
        assert.deepEqual(active.result,ChanLines.view(l,data.slice(chartLeft,origin+n),period).result);
        assert.equal(v.map(v.result.start),0);
        assert.equal(v.map(v.pivotAt({anchorAt:n-1}).at),n-1);
        assert.equal(pack.warmup.length,origin-chartLeft);
      }
      const invalid=frozenPrefix=>assert.throws(()=>ReviewPack.metadata({...doc,
        chanLines:[{...doc.chanLines[0],frozenPrefix}]}),/缠论/);
      invalid([data[origin].date]); invalid([data[0].date,data[0].date]); invalid('bad');
    }
  },
  async frozenCalendar(){
    const capture=require('../static/js/review-capture.js'), period='1m',symbol='AAPL.US';
    const rows=sample().map((b,i)=>({...b,date:new Date(i<25?Date.UTC(2026,10,27,12,36+i)
      :Date.UTC(2026,10,30,9,31+i-25)).toISOString().slice(0,16).replace('T',' ')}));
    const l=ChanLines.create('a',rows[1].date,'forward',0);
    const original=ChanLines.view(l,rows,period,false,false,{symbol,period,trading_sessions:{'2026-11-27':[[570,780]]}});
    assert.equal(original.result.centers[0].confirmed,true);
    const frame=await captureFrozenFrame(rows,l,ChanLines.snapshot(original));
    const doc=capture.payload({...frame,symbol},{start:0,end:50},{draw:true});
    const pack=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    const [frozen,active]=ChanReview.build(pack,pack.bars,period);
    assert.deepEqual(frozen.result,original.result);
    assert.deepEqual(active.result.gaps,[{at:25,skip:false}]);
    // 若跨日接缝或盘中实际少了一槽，不能沿用另一对柱的连续性。
    for (const k of [12,24,25]) {
      const [missing]=ChanReview.build(pack,pack.bars.filter((_,i)=>i!==k),period);
      assert.deepEqual(missing.result.gaps,[{at:k,skip:false}]);
    }
    const a=rows[24].date,b=rows[25].date;
    for (const bad of [true,[[b,a]],[[a,b],[a,b]],[[a]],[[a,'2026-12-01 10:00']]])
      assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...doc.chanLines[0],frozenJoins:bad}]}),/缠论/);
  },
  async frozenAuction(){
    const capture=require('../static/js/review-capture.js'), period='1m';
    const rows=sample().map((b,i)=>({...b,date:new Date(i<25?Date.UTC(2026,2,9,14,36+i)
      :Date.UTC(2026,2,10,9,31+i-25)).toISOString().slice(0,16).replace('T',' ')}));
    const l=ChanLines.create('a',rows[1].date,'forward',0);
    const original=ChanLines.view(l,rows,period);
    const actual=rows.slice();
    actual.splice(25,0,{...rows[25],date:'2026-03-10 09:30',high:30});
    const frame=await captureFrozenFrame(actual,l,ChanLines.snapshot(original));
    const doc=capture.payload(frame,{start:0,end:51},{draw:true});
    const pack=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    for (const n of [25,26,27,52,26,52]) {
      const [v,active]=ChanReview.build(pack,pack.bars.slice(0,n),period);
      assert.deepEqual(v.result,ChanLines.view(l,rows.slice(0,n>25?n-1:n),period).result);
      assert.equal(active.bars.length,n);
      assert.equal(v.map(24),24);
      if (n>26) {
        assert.equal(v.map(25),26);
        assert.equal(v.pivotAt({anchorAt:26}).at,25);
      }
    }
    const [missing]=ChanReview.build(pack,pack.bars.filter((_,i)=>i!==26),period);
    assert.deepEqual(missing.result.gaps,[{at:25,skip:false}]);
  },
  async frozenCorrections(){
    const period='1m', data=sample().map((b,i)=>({...b,
      date:new Date(Date.UTC(2026,2,9,9,31+i)).toISOString().slice(0,16).replace('T',' ')}));
    const l=ChanLines.create('a',data[1].date,'forward',0);
    data[0].macd_dif=null;
    const revised=structuredClone(data);
    revised[0].macd_dif=2;  // 起点前的预热数据
    revised[13].macd_hist=null;
    revised[21].high=16;   // 09:52 更正，原已确认的 11–16 中枢消失
    const original=ChanLines.view(l,data,period), snap=ChanLines.snapshot(original);
    assert.deepEqual(original.result.centers.map(z=>[z.low,z.high,z.confirmed]),[[11,16,true]]);
    assert.equal(ChanLines.view(l,revised,period).result.centers.length,0);
    const capture=require('../static/js/review-capture.js');
    const frame=await captureFrozenFrame(revised,l,snap);
    const doc=capture.payload(frame,{start:8,end:50},{draw:true,macd:true});
    const [{frozenOverrides,...config},active]=doc.chanLines;
    assert.deepEqual(frozenOverrides,[0,13,21].map(i=>snap.rows[i]));
    assert.ok(!active.frozenOverrides && !config.partialFrom);
    const local=await ReviewPack.restore(ReviewPack.metadata(doc),[...ReviewPack.blocks(doc)]);
    const pack=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    for (const d of [doc,local,pack]) {
      assert.equal(d.chanVersion,2);
      for (const count of [43,6,13,14,43]) {
        const visible=ReviewReplay.visible(d,count,period).bars;
        const [old,live]=ChanReview.build(d,visible,period);
        assert.deepEqual(old.result,ChanLines.view(l,data.slice(0,8+count),period).result);
        assert.deepEqual(live.result,ChanLines.view(l,revised.slice(0,8+count),period).result);
        assert.equal(old.bars[0].macd_dif,null);
        assert.equal(live.bars[0].macd_dif,2);
        assert.equal(old.bars.length,8+count);
      }
      assert.equal(d.bars[13].high,16,'不改原稿');
    }
    const incomplete=doc.bars.slice(0,14);
    incomplete[13]={...incomplete[13],partial:true};
    assert.equal(ChanReview.build(doc,incomplete,period)[0].bars.at(-1).high,16,'不能提前读完整收盘柱');
    const future=[...frozenOverrides[2]];
    Object.defineProperty(future,1,{get(){throw Error('读到未揭示的价格');}});
    ChanReview.build({...doc,chanLines:[{...config,frozenOverrides:[future]}]},doc.bars.slice(0,13),period);
    const {chanVersion,...legacy}=doc;
    const prior=await ReviewPack.importPack(await ReviewPack.exportPack({...legacy,chanLines:[config]}));
    assert.equal(prior.chanVersion,undefined);
    assert.equal(ChanReview.build(prior,prior.bars,period)[0].result.centers.length,0);
    const [a,b]=frozenOverrides, invalid=line=>assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[line]}),/缠论/);
    for (const bad of [[],[a,a],[b,a],[[...b,0]],[['bad',1,1,null,null]],[[b[0],1,2,null,null]],
      [[b[0],1,1,NaN,null]],[['2026-03-09 10:22',1,1,null,null]]]) invalid({...config,frozenOverrides:bad});
    invalid({...active,frozenOverrides});
    invalid({...config,partialFrom:b[0],frozenOverrides});
    for (const version of [0,'2',3]) assert.throws(()=>ReviewPack.metadata({...doc,chanVersion:version}),/缠论/);
    const huge=Array.from({length:20000},(_,i)=>[
      new Date(Date.UTC(2026,2,9,9,31+i)).toISOString().slice(0,16).replace('T',' '),12.1,11,0.123456,0.654321]);
    assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...config,frozenOverrides:huge,
      until:huge.at(-1)[0]}]}),/超过复盘包容量/);
  },
  manualPivots(){
    // 第 5 笔高于第 1 笔、低于第 3 笔。参照变化应使面积与 DIF 结论一起改变。
    for (const d of [1,-1]) {
      const rows=sample().slice(0,23).map((b,i)=>{
        const p=d>0?b.high:30-b.high;
        return {...b,high:p,low:p,macd_hist:d*(i<=5?2:1),macd_dif:d*(i<=5?.8:.4)};
      });
      const v=ChanLines.view(line,rows,'1d'),base=v.result;
      const rect={id:'a',left:9,right:13,low:10,high:17};
      const tip=i=>ChanTooltip.format([v],i,{plain:true});
      const signal=()=>v.result.signals.find(s=>s.current.number===5 && s.unit==='pen');
      assert.equal(base.comparisons[4].reference.number,3);
      assert.equal(signal(),undefined);
      ChanLines.applyPivots(v,[rect,{...rect,id:'b'}]);
      assert.deepEqual(v.pivotPens.get('a'),[3]);
      assert.deepEqual(v.pivotPens.get('b'),[3]);
      assert.equal(v.result.comparisons[2].reference.number,1);
      assert.match(tip(11),/手动中枢内/);
      assert.match(tip(19),/跳过手动中枢[\s\S]*对比笔1[\s\S]*双指标/);
      assert.deepEqual([signal().kind,signal().reference.number,signal().referenceArea,signal().area,
        signal().referenceDif,signal().dif,signal().confirmedAt],['double',1,10,5,d*.8,d*.4,22]);
      assert.equal(ChanLines.view(line,rows,'1d').result,base,'手画中枢不得污染增量计算缓存');
      assert.equal(base.comparisons[4].reference.number,3);
      assert.equal(v.result.pens,base.pens);
      assert.equal(v.result.overlaps,base.overlaps);
      const first={...rect,id:'first',left:1,right:5};
      ChanLines.applyPivots(v,[first,rect]);
      assert.equal(v.result.comparisons[4].reference,null);
      assert.match(tip(19),/无参照/);
      assert.equal(signal(),undefined);
      ChanLines.applyPivots(v,[rect,{...rect,id:'fifth',left:17,right:21}]);
      assert.equal(v.result.comparisons[4].reference.number,3,'中枢内仍取最近同向笔');
      assert.equal(signal(),undefined);
      ChanLines.applyPivots(v,[]);
      assert.equal(v.result,base);
      assert.doesNotMatch(tip(19),/手动中枢/);
      // 预估也切换参照，面积乘二后仍缩小才出信号。
      const forming=rows.slice(0,22);
      for (let j=0;j<5;j++) forming[17+j].macd_hist=d*[0,0,.2,.5,.7][j];
      const live=ChanLines.view(line,forming,'1d',true);
      ChanLines.applyPivots(live,[rect]);
      const estimate=live.result.signals.find(s=>s.current.number===5);
      assert.deepEqual([estimate.kind,estimate.reference.number,estimate.confirmed,estimate.confirmedAt],
        ['estimate',1,false,null]);
      assert.ok(Math.abs(estimate.estimatedArea-2.8)<1e-9);
      ChanLines.applyPivots(live,[]);
      assert.ok(!live.result.signals.some(s=>s.current.number===5));
    }
  },
  pivotBounds(){
    const rect={id:'r',left:9,right:13,low:12,high:16};
    const hit=r=>Drawings.inZhongshu(9,12,13,16,{...rect,...r});
    assert.ok(!hit({right:11,high:14}),'恰好一半不计入');
    assert.ok(!hit({left:13,right:20}),'只接触端点不计入');
    assert.ok(!hit({right:12,low:15.5}),'投影重叠但未实际穿过');
    assert.ok(hit({right:10,high:15}) && hit({right:12,high:13}));
    const src=sample().slice(0,23), ctx={n:src.length,dateMap:Drawings.buildDateIndexMap(src,'1d')};
    const raw={type:'rect',id:'r',points:[{t:dates(13),p:12},{t:dates(9),p:16}]};
    assert.deepEqual(Drawings.zhongshuRegions([raw,{...raw,rectKind:'normal'}],ctx),[rect]);
    const frozen=ChanLines.view(line,ChanLines.restore(ChanLines.snapshot(ChanLines.view(line,src,'1d'))),'1d');
    frozen.map=ChanLines.align(frozen.bars,src.slice(4),'1d');
    ChanLines.applyPivots(frozen,[{...rect,left:5,right:9}]);
    assert.equal(frozen.result.comparisons[4].reference.number,1);
    frozen.map=()=>NaN;
    ChanLines.applyPivots(frozen,[rect]);
    assert.equal(frozen.result.comparisons[4].reference.number,3);
    const full=view(), base=full.result;
    ChanLines.applyPivots(full,[rect]);
    assert.equal(full.result.centers,base.centers);
    assert.equal(full.result.comparisons[4].reference.number,3,'已确认自动中枢内的笔保留结构归属');
    assert.deepEqual(full.result.signals,base.signals,'不干预线段和中枢升级');
    const repeated=src.concat(src).map((b,i)=>({...b,date:dates(i),gapBefore:i===src.length}));
    const gap=ChanLines.view(line,repeated,'1d');
    ChanLines.applyPivots(gap,[rect]);
    assert.deepEqual(gap.result.comparisons.slice(5,8).map(m=>m.reference?.number),[undefined,undefined,6]);
    const parts=bars.concat(bars).map((b,i)=>({...b,date:dates(i),gapBefore:i===bars.length}));
    const long=ChanLines.view(line,parts,'1d'),original=long.result.signals;
    ChanLines.applyPivots(long,[rect]);
    assert.deepEqual(long.result.signals,original,'手动画框不改变缺口两侧的笔、段信号次序');
  },
  snapshots(){
    const source=sample();
    source.at(-2).partial=source.at(-1).partial=true;
    const v=ChanLines.view(line,source,'1d',true);
    const frozen=JSON.parse(JSON.stringify(ChanLines.snapshot(v)));
    assert.equal(frozen.partialCount,2);
    source.at(-1).high=120;
    const saved=ChanLines.restore(frozen);
    const same=ChanLines.view(line,saved,'1d',true);
    assert.deepEqual(same.result,v.result);
    assert.equal(ChanLines.indexOf([{date:'2026-06-19'}],'2026-06-16','1w'),0);
    assert.equal(ChanLines.indexOf([{date:'2026-06-30'}],'2026-06-01','1M'),0);
    assert.equal(ChanLines.indexOf(saved,'1990-01-01','1d'),-1);
    assert.equal(ChanLines.align(saved,bars.slice(10),'1d')(17),7);
    assert.ok(Number.isNaN(ChanLines.align(saved,[{date:'2027-07-01'}],'1d')(17)));
    assert.equal(ChanLines.view(line,bars.slice(3),'1d'),null);
    const offset=ChanLines.create('second',dates(13),'forward',1);
    const old=ChanLines.view(offset,bars,'1d',false);
    const clone=ChanLines.view(offset,ChanLines.restore(ChanLines.snapshot(old)),'1d',false);
    assert.deepEqual(clone.result.pens.map(x=>clone.bars[x.start.i].date),old.result.pens.map(x=>bars[x.start.i].date));
  },
  copies(){
    const src=view();
    assert.ok(src.result.segments.some(s=>s.confirmed));
    for(const type of ['pens','segments']){
      const poly=ChanLines.poly(src,type);
      const units=src.result[type].filter(x=>x.confirmed);
      assert.equal(poly.points.length,units.length+1);
      assert.equal(poly.points.at(-1).t,bars[units.at(-1).end.i].date);
      assert.equal(new Set(poly.points.map(p=>p.nodeId)).size,poly.points.length);
      poly.points[0].p=108;
      assert.notEqual(src.result[type][0].start.p,108);
      assert.ok(!poly.snapshot && !poly.monitor);
    }
    const source=sample();
    source.splice(0,7,...[5,3,4,4,6,8,7].map((p,i)=>({...source[i],low:p,high:p})));
    const cmp=ChanLines.view(line,source.slice(0,7),'1d',false,true);
    assert.ok(cmp.diff.pens.here.length);
    assert.equal(cmp.line.rule,'new');
    assert.equal(ChanLines.poly(ChanLines.view(line,bars.slice(0,5),'1d'),'pens'),null);
    const gap=sample();
    gap[18].partial=true;
    const split=ChanLines.view(line,gap,'1d');
    assert.ok(split.result.pens.some(p=>p.confirmed && p.start.i>18));
    assert.equal(ChanLines.poly(split,'pens'),null,'never join confirmed parts across missing bars');
  },
  tooltip(){
    const v=view();
    const plain=(i,blind=false)=>ChanTooltip.format([v],i,{plain:true,blind});
    assert.equal(plain(0),'');
    const middle=plain(11);
    assert.match(middle,/笔 3 ↑ 已确认.*价差 \+4/);
    assert.match(middle,/2026-02-10 12.*→ 2026-02-14 16/);
    assert.match(middle,/对比笔1.*顶背离 · 面积/);
    assert.match(middle,/红柱面积.*0.189 → 0.083.*−56.0%/);
    assert.match(middle,/终点 DIF.*0.028 → 0.091/);
    assert.match(middle,/基础中枢 1 · 已确认.*11 – 16/);
    assert.match(middle,/笔3 构成段 · 区间内/);
    assert.doesNotMatch(plain(13),/顶分型/);
    v.line={...v.line,show:{...v.line.show,fractals:true}};
    assert.match(plain(13),/笔 3 ↑[\s\S]*笔 4 ↓[\s\S]*未创新低[\s\S]*顶分型/);
    assert.match(plain(34),/线段 3 ↑ · 笔 7–9[\s\S]*段3 对比段1.*盘整顶背驰 · 双指标/);
    assert.deepEqual([...plain(34).matchAll(/信号确认于\s+(\S+)/g)].map(m=>m[1]),[dates(38),dates(50)],
      '笔9的指标比较早于段3的盘整背驰');
    // 手画框先让笔7失去参照资格，笔9入枢后才恢复比较，两个信号此时同时确认。
    ChanLines.applyPivots(v,[{id:'prior',left:25,right:29,low:10,high:16}]);
    assert.equal(plain(34).match(/确认于/g).length,1,'shared signal confirmation shown once');
    assert.ok(plain(34).includes('以上信号均确认于  '+dates(50)));
    ChanLines.applyPivots(v,[]);
    assert.match(plain(34),/Δ \+0\.151/);
    assert.match(plain(2),/无参照/);
    assert.match(plain(47),/底背离 · DIF/);
    assert.match(plain(47),/基础中枢 1 · 已确认 · 待回试[\s\S]*笔12 回试段/);
    const html=ChanTooltip.format([v],11);
    assert.match(html,/class="bar-tip-section ch-tip"/);
    assert.match(html,/ch-line signal/);
    v.ordinal=3; v.frozen=true; v.map=i=>i-7;
    assert.match(plain(4,true),/缠论 #3 · 新笔 · 冻结[\s\S]*第3根.*第7根/);
    assert.doesNotMatch(plain(4,true),/2026-/);
    v.bars=bars.map(b=>({...b,date:'<bad>'}));
    assert.doesNotMatch(ChanTooltip.format([v],4),/<bad>/);
    v.line={...line,levels:[1],show:{...line.show,signals:false}};
    assert.doesNotMatch(plain(4),/中枢|背离|柱面积|DIF/);
    v.line.hidden=true;
    assert.equal(plain(4),'');
  },
  tooltipEstimate(){
    const v=view(),p=v.result.pens[2];
    const current={...p,confirmed:false,confirmedAt:null};
    const estimate={...v.result.signals.find(s=>s.current===p),current,confirmed:false,
      kind:'estimate',estimatedArea:.04,area:.02,referenceArea:.1,shrink:.6};
    v.result={...v.result,pens:[current],signals:[estimate],segments:[],centers:[]};
    const text=ChanTooltip.format([v],11,{plain:true});
    assert.match(text,/待确认[\s\S]*顶背离预估 · 面积 ×2[\s\S]*0.100 → 0.040.*−60.0%/);
    assert.doesNotMatch(text,/已确认|确认于/);
  },
  centers(){
    assert.equal(ChanLines.settings({}).show.merged,false);
    const source=sample();
    source[3]={...source[2],date:dates(3)};
    const v=ChanLines.view(line,source,'1d');
    const hits=()=>{
      const h=[];ChanOverlay.paint(canvas,P,v,{hits:h,edit:true});return h;
    };
    assert.ok(!hits().some(h=>h.kind==='merged'));
    assert.doesNotMatch(ChanTooltip.format([v],2),/合并/);
    v.line=ChanLines.settings({...line,show:{merged:true}});
    assert.ok(hits().some(h=>h.kind==='merged'));
    assert.match(ChanTooltip.format([v],2),/合并 2 根/);
    const panel={querySelectorAll:()=>[]};
    const showPanel=v=>{
      ChanPanel.render(panel,{open:true,line,lines:[line],v,adjust:line.adjust,status:''});
      return panel.innerHTML;
    };
    const partial=n=>ChanLines.view(line,bars.slice(0,n),'1d');
    assert.match(showPanel(partial(31)),/中枢需连续三段重叠，已确认 1 段[\s\S]*查看笔重叠区/);
    assert.match(showPanel(partial(39)),/中枢 0 已确认 · 1 候选/);
    assert.match(ChanTooltip.format([partial(39)],11),/基础中枢 1 · 候选/);
    assert.match(showPanel(view()),/中枢 1 已确认/);
    ChanOverlay.paint(canvas,P,partial(39));
    assert.ok(rendered.includes('基础中枢 1 · 候选'));
    ChanOverlay.paint(canvas,P,view());
    assert.ok(rendered.includes('基础中枢 1'));
  },
  penOverlaps(){
    const local={...line,show:{...line.show,overlaps:true,pens:false,segments:false}};
    const get=n=>ChanLines.view(local,bars.slice(0,n),'1d');
    const shape=v=>{
      const hits=[];
      ChanOverlay.paint(canvas,P,v,{hits,edit:true});
      return hits.filter(h=>h.kind==='overlap' && h.box && h.bias>0);
    };
    const describe=v=>v.result.overlaps.map(o=>[o.formingUnits,o.from,o.to,o.low,o.high,o.confirmed]);
    const first=[[1,2,3],5,9,12,14,true];
    assert.deepEqual(describe(get(14)),[[[1,2,3],5,9,12,14,false]]);
    assert.deepEqual(describe(get(15)),[first]);
    const early=get(31);
    assert.deepEqual(describe(early),[first,[[4,5,6],17,21,13,15,true]]);
    const [hit]=shape(early);
    assert.deepEqual([hit.x,hit.x2,hit.y,hit.y2],[P.x(5),P.x(9),P.y(14),P.y(12)]);
    assert.equal(ChanOverlay.hit([hit],P.x(7),P.y(13),2).kind,'overlap');
    assert.doesNotMatch(ChanTooltip.format([early],3),/笔重叠/);
    assert.match(ChanTooltip.format([early],7),/笔重叠 1[\s\S]*笔 1、2、3/);
    assert.doesNotMatch(ChanTooltip.format([early],11),/笔重叠/);
    assert.deepEqual(ChanPanel.items(early.result).center,[]);
    // 第三个线段出现时，候选中枢覆盖的旧辅助框同步退出；回退后恢复。
    assert.deepEqual(describe(get(39)),[]);
    assert.deepEqual(describe(get(31)),describe(early));
    const v=get(51), r=v.result;
    assert.deepEqual(describe(v),[[[10,11,12],41,45,14,15,true]]);
    assert.deepEqual(r.centers.map(z=>[z.level,z.from,z.to,z.low,z.high]),[[1,1,37,11,16]]);
    assert.equal(ChanPanel.items(r).center.length,1);
    assert.equal(ChanPanel.items(r).overlap.length,1);
    assert.deepEqual(shape(v).map(h=>[h.x,h.x2]),[[P.x(41),P.x(45)]]);
    const panel={querySelectorAll:()=>[]};
    ChanPanel.render(panel,{open:true,line:local,lines:[local],v,adjust:line.adjust,status:'',
      focus:{kind:'overlap',item:r.overlaps[0]}});
    assert.match(panel.innerHTML,/构成笔 10、11、12/);
    assert.doesNotMatch(panel.innerHTML,/无独立进入|延伸 无|逐笔归属/);
    const hidden={...v,line:{...local,show:{...local.show,centers:false}}};
    assert.deepEqual(shape(hidden).map(h=>h.item),r.overlaps,'hiding a level does not create extra overlaps');
    assert.doesNotMatch(ChanTooltip.format([hidden],7),/中枢|笔重叠/);
    assert.deepEqual(shape({...v,line}),[]);
    const doc={period:'1d',source:'chart',chanMode:'source',chanLines:[ChanLines.settings(local)]};
    for (const n of [31,39,51,31]) {
      const [replay]=ChanReview.build(doc,bars.slice(0,n),'1d');
      assert.deepEqual(describe(replay),describe(get(n)));
    }
  },
  overlay(){
    const v=view(), hits=[];
    ChanOverlay.paint(canvas,P,v,{hits,edit:true,selected:true});
    const handle=hits.find(x=>x.kind==='start');
    assert.equal(ChanOverlay.hit(hits,handle.x,handle.y,5).kind,'start');
    assert.ok(hits.some(x=>x.kind==='pen') && hits.some(x=>x.kind==='segment'));
    const original=JSON.stringify(v.result);
    v.line={...line,show:{...line.show,pens:false,segments:false,fractals:false,signals:false}};
    const off=[];
    ChanOverlay.paint(canvas,P,v,{hits:off});
    assert.ok(off.every(h=>!['pen','segment','fractal','signal'].includes(h.kind)));
    assert.equal(JSON.stringify(v.result),original);
    assert.equal(ChanOverlay.hit(hits,800,800,3),null);
    const a=v.result.pens[0],b=v.result.pens[2];
    v.line.show.signals=true;
    v.result.signals=[{reference:a,current:b,kind:'double',confirmed:true}];
    const bands=[];
    canvas.fillRect=(x,y,w,h)=>{if(y===280)bands.push([x,w]);};
    ChanOverlay.paint(canvas,P,v,{focus:{kind:'signal',item:v.result.signals[0]},macd:{top:280,bottom:310,y:p=>p}});
    assert.equal(bands.length,2);
    assert.equal(bands[1][0]-bands[0][0],12*(b.start.i-a.start.i));
    v.line.show.signals=false;
    ChanOverlay.paint(canvas,P,v,{focus:{kind:'signal',item:v.result.signals[0]},macd:{top:280,bottom:310,y:p=>p}});
    assert.equal(bands.length,2,'hidden signal clears the focused MACD comparison');
  },
  replay(){
    const doc={type:'interval',source:'chart',period:'1d',title:'sample',symbol:'600001.SH',warmup:bars.slice(0,1),
      bars:bars.slice(1),objects:[],chanLines:[ChanLines.settings(line)],chanMode:'source'};
    const meta=ReviewPack.metadata(doc);
    assert.equal(meta.chanLines[0].rule,'new');
    assert.ok(!meta.chanLines[0].snapshot);
    assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...line,snapshot:bars}]}));
    assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...line,color:'red;'}]}));
    const config={...doc,get bars(){throw Error('unrevealed bars');},get future(){throw Error('future');}};
    for (const n of [5,17,32,48,16,32,5]) {
      const shown=bars.slice(1,n);
      const [v]=ChanReview.build(config,shown,'1d');
      assert.deepEqual(v.result,ChanLines.view(line,bars.slice(0,n),'1d').result);
      assert.equal(v.map(1),0);
    }
    const delayed={...doc,chanLines:[{...line,start:dates(19),until:dates(33)}]};
    assert.deepEqual(ChanReview.build(delayed,bars.slice(1,18),'1d'),[]);
    assert.equal(ChanReview.build(delayed,bars.slice(1),'1d')[0].bars.at(-1).date,dates(33));
    assert.deepEqual(ChanReview.build(doc,bars.slice(1),'1w'),[]);
    assert.deepEqual(ChanReview.build({...doc,chanMode:'off'},bars,'1d'),[]);
  },
  async pendingIndicators(){
    const prices=[11,10,11.5,13,14.5,16,15,14,13,12,13,14,15,16];
    const hist=[0,20,20,20,20,20,0,0,0,4,6,6,11,13];
    const rows=prices.map((p,i)=>({date:dates(i),high:p,low:p,close:p,open:p,
      macd_hist:hist[i],macd_dif:i===5?.8:.65}));
    const symbol='600001.SH',period='1d',date=rows.at(-1).date;
    const data={symbol,period,klines:rows,meta:{adjust:'forward',server_time:date+' 10:30'},
      _lastQuoteStamp:{date,ts:1000},_lastTailQuoteStamp:{date,ts:1000}};
    global.BroadcastChannel=undefined;
    const dom={};
    global.document={getElementById:id=>dom[id]??={dataset:{}}};
    global.STATE={symbol,period,klineData:data,chart:{getWidth:()=>660},
      draw:{visible:true,enabled:false,_loadedUserId:5,undo:[]}};
    global.marketStore={quotes:{}};
    global.C=()=>({});
    global.drawMapper=()=>null;
    global.redrawDrawings=global.applyDrawPanLock=global.setDrawTool=()=>{};
    global.selectDrawing=()=>ChanDraw.deselect();
    let saved;
    global.fetch=async(url,o)=>{
      if (!o) return Response.json({symbol,period,user_id:5,revision:1,lines:[line]});
      saved=JSON.parse(o.body).lines;
      return Response.json({revision:2});
    };
    require('../static/js/chan-draw.js');
    const paint=()=>{
      ChanDraw.paint(canvas,P,{bars:rows,n:rows.length});
      return ChanDraw.tip(rows.length-1);
    };
    await ChanDraw.load();
    assert.doesNotMatch(paint(),/背离预估/);
    rows.at(-1).high=17;
    data._lastQuoteStamp.ts=1010;
    // 若误用旧的 6、11、13，价格刚突破前高即会产生预估。价格本身仍应更新。
    const pending=paint();
    assert.match(pending,/17[\s\S]*MACD 待更新/);
    assert.doesNotMatch(pending,/背离预估/);
    assert.equal(rows.at(-1).macd_hist,13,'must not overwrite chart indicators');
    const doc={type:'interval',symbol,period,source:'chart',incomplete:true,chanMode:'source',
      chanLines:ChanDraw.capture(),bars:rows.map(({date,...b})=>({time:date,...b}))};
    doc.bars.at(-1).macd_pending=true;
    const replay=d=>ChanReview.build(d,ReviewReplay.visible(d,d.bars.length,period).bars,period);
    const packed=async d=>ReviewPack.importPack(await ReviewPack.exportPack(d));
    for (const d of [doc,await packed(doc)]) for (const chanMode of ['source','new','old']) {
      const [v]=replay({...d,chanMode});
      assert.equal(v.result.pens.at(-1).end.p,17);
      assert.equal(v.result.comparisons.at(-1).area,null);
      assert.equal(v.result.comparisons.at(-1).dif,null);
      assert.deepEqual(v.result.signals,[]);
    }
    // 已刷新过的同值指标应恢复预估。下次报价刚到就新建折线，模拟尚未重绘时冻结。
    data._lastTailQuoteStamp.ts=1010;
    assert.match(paint(),/背离预估/);
    data._lastQuoteStamp.ts=1011;
    rows.at(-1).high=18;
    ChanDraw.place(1);
    await new Promise(resolve=>setImmediate(resolve));
    for (const l of saved) {
      assert.equal(l.snapshot.rows.at(-1)[1],18);
      assert.deepEqual(l.snapshot.rows.at(-1).slice(3),[null,null]);
      const frozen=ChanLines.view(l,ChanLines.restore(l.snapshot),period,true);
      assert.deepEqual(frozen.result.signals,[]);
      assert.equal(ChanLines.snapshot(frozen).macdPending,true);
    }
    assert.doesNotMatch(paint(),/背离预估/);
    data._lastTailQuoteStamp.ts=1011;
    assert.equal(paint().match(/背离预估/g)?.length,1,'timestamp-only synchronization refreshes just the live line');
    const synced={...doc,chanLines:ChanDraw.capture(),bars:rows.map(({date,...b})=>({time:date,...b}))};
    const [frozen,current]=replay(await packed(synced));
    assert.deepEqual(frozen.result.signals,[]);
    assert.equal(current.result.signals[0].kind,'estimate');
    assert.throws(()=>ReviewPack.metadata({...synced,chanLines:[{...synced.chanLines[1],macdPending:true}]}));
    data._lastQuoteStamp.ts=1020;
    assert.doesNotMatch(paint(),/背离预估/);
    data._lastTailQuoteStamp.ts=1020;
    rows.at(-1).macd_hist=18;
    assert.doesNotMatch(paint(),/背离预估/);
    ChanDraw.leave();
  },
  minuteGaps(){
    const prices=[11,10,11.5,13,14.5,16,15,14,13,12,13,14,15,17,16];
    const minute=i=>new Date(Date.UTC(2026,2,9,9,31+i)).toISOString().slice(0,16).replace('T',' ');
    const sample=(n,missing)=>Array.from({length:prices.length*n},(_,i)=>{
      const j=Math.floor(i/n),p=prices[j];
      const time=minute(i+(missing && j>=11?n:0));
      return {time,high:p,low:p,open:p,close:p,macd_hist:j<=5?20:5,macd_dif:j<=5?.8:.6};
    });
    const meta={period:'1m',symbol:'600001.SH',source:'chart',chanMode:'new'};
    const replay=(doc,period,count=doc.bars.length)=>{
      const visible=ReviewReplay.visible(doc,count,period).bars;
      return ChanReview.build(doc,visible,period)[0];
    };
    for (const n of [1,5]) {
      const period=n+'m', full={...meta,bars:sample(n,false)}, missing={...meta,bars:sample(n,true)};
      const knownGood=replay(full,period).result;
      assert.equal(knownGood.pens[2].confirmed,true);
      assert.equal(knownGood.signals[0].kind,n===1?'double':'area');
      // 原生 09:42 整根缺失，或 5 分钟图缺 10:26 至 10:30 整桶。每根现有柱都完整。
      for (const count of [15*n,11*n,14*n,15*n]) {
        const v=replay(missing,period,count);
        assert.ok(v.bars.every(b=>!b.partial && !b.incomplete));
        assert.deepEqual(v.result.gaps,count===11*n?[]:[{at:11,skip:false}]);
        assert.equal(v.result.pens.length,2);
        assert.deepEqual(v.result.signals,[]);
        assert.doesNotMatch(ChanTooltip.format([v],13,{plain:true}),/背离|背驰|笔 3/);
      }
      // 时间戳修正而柱值不变，旧的有、无缺口两种缓存都要正确失效。
      const broken=replay(missing,period).bars, complete=replay(full,period).bars;
      const l=ChanLines.create('raw',broken[0].date,'forward',0);
      const read=()=>ChanLines.view(l,broken,period,false,true,meta);
      assert.deepEqual(read().result.signals,[]);
      const snap=JSON.parse(JSON.stringify(ChanLines.snapshot(read())));
      assert.deepEqual(snap.gaps,[[11,false]]);
      for (let i=0;i<broken.length;i++) broken[i].date=complete[i].date;
      assert.deepEqual(read().result,knownGood);
      const frozen=ChanLines.view(l,ChanLines.restore(snap),period);
      assert.equal(frozen.result.pens.length,2);
      assert.deepEqual(frozen.result.signals,[]);
      assert.deepEqual(ChanLines.snapshot(frozen),snap);
      const prefix=ChanLines.restore(snap).slice(0,12);
      const quote={time:'10:32',x:200,price:14}, previews=[];
      const ctx=Object.create(canvas);
      ctx.setLineDash=dash=>{ctx.dash=dash;};
      ctx.lineTo=(x,y)=>{if (x===quote.x && y===P.y(quote.price)) previews.push(ctx.dash);};
      ChanOverlay.paint(ctx,P,ChanLines.view(l,prefix,period),{quote});
      assert.deepEqual(previews,[],'no preview from a pen before the missing slot');
      rendered.length=0;
      ChanOverlay.paint(ctx,P,read(),{quote});
      assert.deepEqual(previews,[[2,4]],'draw a dashed line to the latest quote');
      assert.ok(!rendered.some(t=>t.includes('现价预览')),'keep the latest bar clear of the quote label');
    }
    const all=sample(1,true),cfg=ChanLines.settings({start:all[1].time});
    const doc={...meta,chanMode:'source',chanLines:[cfg],warmup:all.slice(0,11),bars:all.slice(11)};
    assert.deepEqual(replay(doc,'1m').result.gaps,[{at:11,skip:false}],'check the warmup seam');
    // 上一桶缺了末根，当前桶也未走完。两桶均为 partial，但只允许当前桶参与预判。
    const broken=sample(5,false).filter((_,i)=>i!==54);
    const partial=replay({...meta,bars:broken},'5m',55).result;
    assert.deepEqual(partial.gaps,[{at:10,skip:true}]);
    assert.equal(partial.merged.at(-1).from,11);
    assert.equal(partial.merged.at(-2).gap,true);
    assert.equal(partial.forming,true);
  },
  minuteSessions(){
    const first='2026-03-06 ', second='2026-03-09 ';
    const read=(a,b,period,calendar)=>{
      const rows=[{date:first+a,high:2,low:2},{date:b.length>5?b:first+b,high:1,low:1}];
      const l=ChanLines.create('session',rows[0].date,'forward',0);
      return ChanLines.view(l,rows,period,false,false,calendar);
    };
    const cn={symbol:'000001.SZ'};
    assert.deepEqual(read('11:30','13:01','1m',cn).result.gaps,[]);
    assert.deepEqual(read('11:29','13:00','1m',{...cn,timestamp_phase:'start'}).result.gaps,[]);
    assert.deepEqual(read('15:00',second+'09:31','1m',cn).result.gaps,[]);
    assert.deepEqual(read('14:59',second+'09:31','1m',cn).result.gaps,[{at:1,skip:false}]);
    assert.deepEqual(read('12:00','14:00','60m',{symbol:'00700.HK'}).result.gaps,[]);
    const half=read('13:00',second+'10:30','60m',{symbol:'AAPL',trading_sessions:{'2026-03-06':[[570,780]]}});
    assert.deepEqual(half.result.gaps,[]);
    const snap=ChanLines.snapshot(half);
    assert.deepEqual(snap.gaps,[]);
    assert.deepEqual(ChanLines.view(half.line,ChanLines.restore(snap),'60m').result.gaps,[],
      'do not reinterpret a frozen half-day with a different calendar');
    const offset={...line,start:minuteAt(8)};
    function minuteAt(i) {return first+'09:'+String(31+i);}
    const rows=sample().slice(0,20).map((b,i)=>({...b,date:minuteAt(i<11?i:i+1),incomplete:i===15}));
    const v=ChanLines.view(offset,rows,'1m');
    const saved=ChanLines.snapshot(v);
    assert.deepEqual(saved.gaps,[[5,false],[9,true]],'gap positions are relative to the snapshot start');
    const restored=ChanLines.view(offset,ChanLines.restore(saved),'1m');
    assert.deepEqual(ChanLines.snapshot(restored).gaps,saved.gaps);
    delete saved.gaps;
    assert.deepEqual(ChanLines.view(offset,ChanLines.restore(saved),'1m').result.gaps,[{at:5,skip:false}],
      'check older snapshots that predate gap metadata');
  },
  async pagedFrozenGaps(){
    // 0..20 的稿件只预读到 532，冻结线在后续页 571 处原本断开。
    const prices=[13,12,13,14,15,16,15,14,13,12,14,16,17,18,17,16,15,14,16,18,19,20,19,18,17,16,17,18];
    const data=Array.from({length:605},(_,i)=>{
      const p=prices[i-560]??13;
      const time=new Date(Date.UTC(2026,5,1+Math.floor(i/240),9,31+i%240+(i%240>=120?90:0)))
        .toISOString().slice(0,16).replace('T',' ');
      return {time,high:p+.2,low:p-.2,open:p,close:p,macd_hist:i%3+1,macd_dif:i%3};
    });
    const rows=data.map(({time,...b})=>({date:time,...b}));
    const period='1m',l=ChanLines.create('a',rows[0].date,'forward',0);
    // 截取时全图和冻结线完全相同，但 533 之后不在稿件内。续播时行情源会更正历史。
    const before=ChanLines.view(l,rows,period);
    const same=await captureFrozenFrame(rows,l,ChanLines.snapshot(before));
    const capture=require('../static/js/review-capture.js');
    const roundtrip=async doc=>ReviewPack.importPack(await ReviewPack.exportPack(doc));
    const paged=await roundtrip(capture.payload(same,{start:0,end:20},{draw:true,macd:true}));
    const views=(d,n)=>ChanReview.build(d,ReviewReplay.visible(d,n,period).bars,period);
    const changes=structuredClone(data);
    changes[573].high=30; changes[570].macd_dif=42;
    ReviewReplay.applyPage(paged,{bars:changes.slice(533)});
    for (const d of [paged,await roundtrip(paged)]) {
      const [saved,tracking]=views(d,605);
      assert.deepEqual(saved.result,before.result);
      assert.equal(saved.bars[570].macd_dif,0);
      assert.equal(tracking.bars[570].macd_dif,42);
      assert.equal(tracking.result.pens[2].end.p,30);
      assert.equal(views(d,533)[0].bars.length,533);
    }
    // 被排除的未收盘尾柱在续播时也会重新读取。
    const skippedTail=await roundtrip(capture.payload({...same,incomplete:true},{start:0,end:600},{draw:true}));
    assert.equal(skippedTail.future.length,3);
    ReviewReplay.applyPage(skippedTail,{bars:[{...data.at(-1),high:31}]});
    assert.deepEqual(views(skippedTail,605).map(v=>v.bars.at(-1).high),[data.at(-1).high,31]);
    const frozenRows=rows.map((b,i)=>i===12 || i===570 ? {...b,macd_dif:42} : b);
    const original=ChanLines.view(l,frozenRows.filter((_,i)=>i!==571),period);
    assert.equal(original.result.pens.length,5);
    const frame=await captureFrozenFrame(rows,l,ChanLines.snapshot(original));
    const doc=await roundtrip(capture.payload(frame,{start:0,end:20},{draw:true,macd:true}));
    assert.equal(doc.future.length,512);
    ReviewReplay.applyPage(doc,{bars:data.slice(533)});
    const [frozen,live]=views(doc,605);
    assert.equal(frozen.bars[570].macd_dif,42,'预读区之外的冻结差异应在续播时恢复');
    assert.equal(live.bars[570].macd_dif,0);
    assert.equal(frozen.result.pens.length,5);
    assert.equal(live.result.pens.length,6);
    assert.deepEqual(frozen.result.gaps,[{at:571,skip:true}]);
    assert.deepEqual(views(doc,571)[0].result.gaps,[]);
    assert.equal(views(await roundtrip(doc),605)[0].result.pens.length,5);
    // 第二次截取时缺口还未补齐，随后两次翻页才分别补入区间的后半段和单点。
    const time=i=>data[i].time;
    const source=rows.filter((_,i)=>i<=530 || i>=536)
      .map(b=>b.date===time(571)?{...b,incomplete:true}:b);
    const gaps=ChanLines.frozenGaps(ChanLines.snapshot(ChanLines.view(l,source,period)));
    assert.deepEqual(gaps,[[time(530),time(536)],[time(571)]]);
    const config={...frame.chanLines[0],frozenGaps:gaps};
    const partial=await roundtrip(capture.payload({...frame,bars:data.slice(0,533),chanLines:[config]},
      {start:0,end:20},{draw:true}));
    const skipped=(d,n)=>views(d,n)[0].result.gaps.filter(g=>g.skip).map(g=>g.at);
    assert.deepEqual(skipped(partial,533),[531,532]);
    ReviewReplay.applyPage(partial,{bars:data.slice(533,571)});
    assert.deepEqual(skipped(partial,571),[531,532,533,534,535]);
    ReviewReplay.applyPage(partial,{bars:data.slice(571)});
    assert.deepEqual(skipped(partial,605),[531,532,533,534,535,571]);
    assert.deepEqual(skipped(partial,532),[531]);
    assert.ok(!partial.future.some(b=>b.incomplete || b.gapBefore));
    // 预热区被截断后，单点跟随新下标，开区间落在预热区之前，只保留相交部分。
    // 旧稿没有起点前驱记录，模拟重定位时不能移植原起点（第 0 根）的空前驱列表。
    const {frozenPrefix,...legacyConfig}=config;
    const anchored={...legacyConfig,start:time(355),frozenGaps:[[time(12)],[time(352),time(355)],...gaps]};
    const clipped=capture.payload({...frame,chanLines:[anchored]},{start:602,end:604},{draw:true});
    assert.deepEqual(clipped.chanLines[0].frozenOverrides.map(r=>r[0]),[time(570)]);
    assert.deepEqual(clipped.chanLines[0].frozenGaps,anchored.frozenGaps.slice(1));
    assert.deepEqual(skipped(await roundtrip(clipped),3),[0,1,178,179,180,181,182,218]);
    // 原图仍未补入任何柱时，断点不能吞掉实际柱。
    const empty={...doc,chanLines:[config],future:doc.future.filter(b=>b.time<=time(530)||b.time>=time(536))};
    const [unfilled]=views(empty,600);
    assert.deepEqual(unfilled.result.gaps,[{at:531,skip:false},{at:566,skip:true}]);
    assert.equal(unfilled.bars[531].date,time(536));
    assert.ok(!unfilled.bars[530].incomplete && !unfilled.bars[531].incomplete);
  },
  async frozenGapReplay(){
    // 原图冻结时缺少 09:42，截取时已经补齐。跟踪线应当重算，旧线仍须断开。
    const prices=[11,10,11.5,13,14.5,16,15,14,13,12,13,13.5,14,15,17,16];
    const rows=prices.map((p,i)=>({date:'2026-03-09 09:'+(31+i),open:p,high:p,low:p,close:p,
      macd_hist:i<=5?20:5,macd_dif:i<=5?.8:.6}));
    const period='1m',l=ChanLines.create('a',rows[0].date,'forward',0);
    const missing=rows.filter((_,i)=>i!==11);
    const snapshot=ChanLines.snapshot(ChanLines.view(l,missing,period));
    assert.deepEqual(snapshot.gaps,[[11,false]]);
    const legacy={...snapshot}; delete legacy.gaps;
    const restored=ChanLines.view(l,ChanLines.restore(legacy),period);
    assert.deepEqual(ChanLines.missingRanges(legacy,rows,period,restored),[[11,12]]);
    const anchors=[[rows[10].date,rows[12].date]];
    assert.deepEqual(ChanLines.frozenGaps(legacy,restored),anchors);
    const frame=await captureFrozenFrame(rows,l,snapshot);
    const {chanLines}=frame;
    assert.deepEqual(chanLines[0].frozenGaps,anchors);
    assert.ok(!chanLines[1].frozenGaps && !chanLines[1].missingRanges);
    const capture=require('../static/js/review-capture.js');
    const doc=capture.payload(frame,{start:9,end:15},{draw:true,macd:true});
    const reopened=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    for (const count of [7,2,7]) {
      const shown=ReviewReplay.visible(reopened,count,period).bars;
      const [frozen,live]=ChanReview.build(reopened,shown,period);
      assert.equal(frozen.result.signals.length,0);
      assert.deepEqual(frozen.result.gaps,count===7?[{at:11,skip:true}]:[]);
      assert.deepEqual(live.result.gaps,[]);
      if (count===7) assert.equal(live.result.signals[0].kind,'double');
      assert.ok(!shown.some(b=>b.incomplete));
    }
    const {frozenGaps,...oldConfig}=doc.chanLines[0];
    const old={...oldConfig,missingRanges:[[11,12]]};
    const oldPack=await ReviewPack.importPack(await ReviewPack.exportPack({...doc,chanLines:[old]}));
    assert.deepEqual(ChanReview.build(oldPack,ReviewReplay.visible(oldPack,7,period).bars,period)[0].result.gaps,
      [{at:11,skip:true}]);
    const invalid=config=>assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[config]}),/缠论/);
    for (const missingRanges of ['bad',[[2,2]],[[3,5],[4,6]],[[3,4],[1,2]],[[1,17]],[[1,2,3]]])
      invalid({...oldConfig,missingRanges});
    const [a,b,c]=rows.slice(10,13).map(b=>b.date);
    for (const bad of ['bad',[],[[]],[[a,b,c]],[[b,a]],[[b,b]],[[a,c],[b]],[[b],[b]],[[a,c],[b,c]],
        [['2026-02-30 09:31']],[['2026-03-09']],[['2026-03-09 09:49']]])
      invalid({...oldConfig,frozenGaps:bad});
    invalid({...old,frozenGaps});
    invalid({...chanLines[1],frozenGaps});
    // 截取去掉选区外的缺口，预热窗口与稿件下标统一，不能写回源配置。
    const ranges=[[1,4],[7,9],[14,20],[30,32]], source={...oldConfig,missingRanges:ranges};
    const clipped=capture.payload({...frame,offset:6,total:22,chanLines:[source]},
      {start:6,end:21},{draw:true,macd:true});
    assert.deepEqual(clipped.chanLines[0].missingRanges,[[1,3],[8,14]]);
    assert.equal(source.missingRanges,ranges);
  },
  async frozenGapBuckets(){
    // 周、月柱的日期会由期初交易日改成期末交易日。开区间端点按所属周期保留。
    const capture=require('../static/js/review-capture.js');
    for (const [period,labels,actual] of [
      ['1w',['01-05','01-12','01-19','01-26','02-02'],['01-09','01-16','01-23','01-30','02-06']],
      ['1M',['01-05','02-02','03-02','04-01','05-06'],['01-30','02-27','03-31','04-30','05-29']]
    ]) {
      const times=labels.map(s=>'2026-'+s);
      const data=actual.map(s=>({time:'2026-'+s,open:10,low:9,high:12,close:11}));
      const config={start:times[0],until:times[4],rule:'new',frozenOverrides:[[times[0],13,9,null,.2]],
        frozenGaps:[[times[0],times[2]],[times[3]]]};
      const frame={symbol:'600001.SH',period,bars:data,offset:0,total:5,chanLines:[config],drawings:[]};
      const doc=capture.payload(frame,{start:0,end:4},{draw:true});
      const restored=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
      const [v]=ChanReview.build(restored,restored.bars,period);
      assert.deepEqual([v.bars[0].date,v.bars[0].high,v.bars[0].macd_dif],[times[0],13,.2]);
      const duplicate={...config,frozenOverrides:[...config.frozenOverrides,[data[0].time,14,9,null,.2]]};
      assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[duplicate]}),/缠论/);
      assert.deepEqual(v.result.gaps,[{at:1,skip:true},{at:3,skip:true}]);
      for (const i of [0,2,4]) assert.ok(!v.bars[i].incomplete);
      const sameBucket=[[times[0],data[0].time]];
      assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...config,frozenGaps:sameBucket}]}),/缠论/);
    }
  },
  pivotTime(){
    // 5 分钟图中，第 24 根合成柱在 11:26–11:30 逐根更新。框在 11:27 画出。
    const prices=[11,10];
    for(const target of [22,12,25,14,22.5,19]) {
      const p=prices.at(-1);
      for(let j=1;j<=4;j++) prices.push(p+(target-p)*j/4);
    }
    const source=Array.from({length:120},(_,i)=>{
      const p=prices[Math.floor(i/5)];
      const time=new Date(Date.UTC(2026,2,9,9,31+i)).toISOString().slice(0,16).replace('T',' ');
      return {time,open:p,close:p,low:p,high:p,amount:100,volume:10};
    });
    const doc={period:'1m',symbol:'000001.SH',chanMode:'new',bars:source.slice(0,115),future:source.slice(115)};
    const rect={id:'rect',left:9,right:13,low:11,high:26,progress:117};
    const duplicate={...rect,id:'next',progress:119};
    for (const n of [116,117,120,116,119]) {
      const visible=ReviewReplay.visible(doc,n,'5m').bars;
      const [v]=ChanReview.build(doc,visible,'5m',[duplicate,rect]);
      const s=v.result.signals.find(m=>m.current.number===5);
      if (n<117) {
        assert.equal(s,undefined);
        assert.equal(v.result.comparisons[4].reference.number,3);
      } else {
        assert.equal(s.confirmedAt,23);
        assert.equal(s.confirmedTime,source[116].time);
        assert.match(ChanTooltip.format([v],19,{plain:true}),/信号确认于 +2026-03-09 11:27/);
        const masked=ChanTooltip.format([v],19,{plain:true,blind:true});
        assert.match(masked,/信号确认于 +第24根/);
        assert.doesNotMatch(masked,/2026-|11:/);
      }
    }
    // 午间跨桶。框延伸到下午，生效时间始终为上午编辑时的原始进度。
    const forecast={...rect,low:11,high:13,right:25};
    for (let i=0;i<10;i++) {
      const p=prices[24+Math.floor(i/5)], time='2026-03-09 13:'+String(1+i).padStart(2,'0');
      doc.future.push({time,open:p,high:p,low:p,close:p,amount:100,volume:10});
    }
    for (const n of [116,117,120,121,129,130,119,121]) {
      const visible=ReviewReplay.visible(doc,n,'5m').bars;
      const [v]=ChanReview.build(doc,visible,'5m',[forecast]);
      const s=v.result.signals.find(m=>m.current.number===5);
      if (n<117) assert.equal(s,undefined);
      else assert.deepEqual([s.reference.number,s.confirmedAt,s.confirmedTime],[1,23,source[116].time]);
    }
    // 5 分钟原稿截于 11:27。续播补上正式的 11:25 起始标签或 11:30 结束标签后，
    // 15 分钟图上的落笔仍在上午的第 24 根，不能被推到下午第 25 根。
    for (const phase of ['end','start']) {
      const first=phase==='start'?30:35;
      const five=Array.from({length:72},(_,i)=>{
        const p=prices[Math.floor(i/3)], slot=i%48;
        const time=new Date(Date.UTC(2026,2,9+Math.floor(i/48),9,first+5*slot+(slot>=24?90:0)))
          .toISOString().slice(0,16).replace('T',' ');
        return {time,open:p,close:p,high:p,low:p};
      });
      const finalBar={...five.at(-1)};
      five.at(-1).through='2026-03-10 11:27';
      const snapshot={...doc,bars:five,period:'5m',timestamp_phase:phase,incomplete:true,finalBar,
        future:[{...finalBar,time:phase==='start'?'2026-03-10 13:00':'2026-03-10 13:05'}]};
      for (const n of [72,73,72,71,73]) {
        const visible=ReviewReplay.visible(snapshot,n,'15m').bars;
        const [v]=ChanReview.build(snapshot,visible,'15m',[{...forecast,progress:72,anchorAt:23}]);
        const s=v.result.signals.find(m=>m.current.number===5);
        if (n<72) {
          assert.equal(s,undefined);
          assert.equal(v.result.comparisons[4].reference.number,3);
          continue;
        }
        assert.deepEqual([s.reference.number,s.confirmedAt,s.confirmedTime],[1,23,five.at(-1).through]);
        assert.match(ChanTooltip.format([v],19,{plain:true}),/信号确认于 +2026-03-10 11:27/);
        const masked=ChanTooltip.format([v],19,{plain:true,blind:true});
        assert.match(masked,/信号确认于 +第24根/);
        assert.doesNotMatch(masked,/2026-|11:|13:/);
      }
    }
    // 编辑进度尚未揭示时，不能读取将来才会回放到的原始行。
    const prefix=ReviewReplay.visible(doc,115,'5m').bars;
    const guarded={...doc,get future(){throw Error('unrevealed edit progress');}};
    const [early]=ChanReview.build(guarded,prefix,'5m',[forecast]);
    assert.equal(early.result.comparisons[4].reference.number,3);
    // 竞价只在分钟图上独立成柱。跳过的非交易行不占柱，半日市末桶和次日重新分桶。
    const calendar={...doc,period:'5m',trading_sessions:{'2026-03-09':[[570,610]]},
      timestamp_phases:{'2026-03-09':'end','2026-03-10':'start'}};
    const rows=['09:20','09:30','09:35','09:40','10:05','10:10','10:15','09:30','09:35']
      .map((t,i)=>({...source[i],time:(i<7?'2026-03-09 ':'2026-03-10 ')+t}));
    for (const [target,expected] of [
      ['15m',[-1,0,1,1,2,2,2,3,3]],
      ['1d', [-1,0,0,0,0,0,0,1,1]],
    ]) {
      const aggregated=ReviewReplay.resample(rows,calendar,target);
      assert.deepEqual(rows.map((_,i)=>ReviewReplay.bucketIndex(aggregated,i)),expected);
      assert.equal(ReviewReplay.bucketIndex(aggregated,rows.length),-1);
    }
  },
  replayTime(){
    const doc={symbol:'600001.SH',period:'1m',source:'chart',chanMode:'new',
      bars:Array.from({length:35},(_,i)=>{
        const p=[11,10,11,12,13,14,15][Math.floor(i/5)];
        const time=new Date(Date.UTC(2026,2,9,9,31+i)).toISOString().slice(0,16).replace('T',' ');
        return {time,open:p,close:p,high:p,low:p};
      })};
    for (const count of [34,35,32,34]) {
      const shown=ReviewReplay.visible(doc,count,'5m').bars;
      const views=ChanReview.build(doc,shown,'5m');
      const i=shown.length-1, stamp=doc.bars[count-1].time;
      assert.equal(views[0].bars[i].date,'2026-03-09 10:05','preserve bucket key for alignment');
      const tip=ChanTooltip.format(views,i,{plain:true});
      assert.ok(tip.includes('→ '+stamp+' 15'));
      if (count<35) assert.doesNotMatch(tip,/10:05/);
      const blind=ChanTooltip.format(views,i,{plain:true,blind:true});
      assert.match(blind,/→ 第7根 15/);
      assert.doesNotMatch(blind,/2026-|10:/);
    }
  },
  async frozenMinuteProgress(){
    const stamp=n=>new Date(Date.UTC(2026,2,9,9,n)).toISOString().slice(0,16).replace('T',' ');
    const period='5m', symbol='600001.SH';
    const read=(doc,n)=>ChanReview.build(doc,ReviewReplay.visible(doc,n,period).bars,period);
    for (const phase of ['start','end']) {
      const bars=[11,10,11,12,13,14,15].map((p,i)=>({time:stamp((phase==='start'?30:35)+5*i),
        open:p,close:p,low:p,high:p,macd_hist:1,macd_dif:2}));
      const tail=bars.at(-1);
      tail.through=stamp(61);
      const live={start:bars[0].time,rule:'new'}, frozen={...live,until:tail.time,partialFrom:tail.time};
      const saved=[tail.time,22,15,101,102,stamp(63)];
      const doc={type:'interval',source:'chart',symbol,period,timestamp_phase:phase,bars,
        incomplete:true,chanMode:'source',chanVersion:2};
      for (const field of ['frozenBars','frozenMinutes']) {
        const packed=await ReviewPack.importPack(await ReviewPack.exportPack({...doc,
          chanLines:[{...frozen,[field]:[saved]},live]}));
        const {through,...finalBar}=tail;
        ReviewReplay.applyPage(packed,{finalBar:{...finalBar,high:24},
          bars:[{...finalBar,time:stamp(phase==='start'?65:70)}]});
        for (const n of [7,8,7]) {
          const [old,active]=read(packed,n);
          const b=old.bars[6];
          assert.deepEqual([b.high,b.macd_hist,b.macd_dif,b.through],n===7?[15,1,2,through]:[22,101,102,stamp(63)]);
          assert.equal(active.bars[6].high,n===7?15:24);
          assert.ok(b.partial);
          const tip=ChanTooltip.format([old],6,{plain:true,blind:true});
          assert.match(tip,n===7?/→ 第7根 15/:/→ 第7根 22/);
          assert.doesNotMatch(tip,/2026-|10:/);
        }
      }
      // 同槽实际进度已追平就可采用冻结值。任一方缺少截止时间时需等待正式柱。
      const price=(raw,copy)=>read({...doc,bars:bars.slice(0,-1).concat(raw),
        chanLines:[{...frozen,frozenBars:[copy]}]},7)[0].bars[6].high;
      assert.equal(price({...tail,through:stamp(63)},saved),22);
      assert.equal(price({...tail,through:stamp(64)},saved),22);
      assert.equal(price({...tail,through:undefined},saved),15);
      assert.equal(price(tail,saved.slice(0,5)),15);
      const guarded=[...saved];
      Object.defineProperty(guarded,1,{get(){throw Error('不能读取未揭示的冻结价格');}});
      assert.equal(price(tail,guarded),15);
    }
  },
  async sync(){
    let writes=0, calls=0;
    global.fetch=async(url,o)=>{
      if (!o) return Response.json({symbol:'600001.SH',user_id:8,period:'1d',lines:[],revision:0});
      const body=JSON.parse(o.body);
      assert.equal(body.revision,writes++);
      await new Promise(resolve=>setTimeout(resolve,4));
      return writes===2?Response.json({error:'race'},{status:409}):Response.json({revision:writes});
    };
    await assert.rejects(new ChanLines.Store('600001.SH','1d',7).read(),/账号/);
    const s=await new ChanLines.Store('600001.SH','1d',8,()=>calls++).read();
    assert.throws(()=>s.save(new Array(501).fill(line)),/上限/);
    assert.throws(()=>s.save([{...line,text:'中'.repeat(320000)}]),/上限/);
    s.save([line]);s.save([]);await s.save([line]);
    assert.equal(writes,2);assert.equal(calls,2);assert.equal(s.revision,1);
    assert.throws(()=>s.save([]),/重新读取/);
  },
  async drill(){
    // 使用真实控制器、分析器和图层。模拟页面生命周期、行情服务和浏览器控件。
    global.BroadcastChannel=undefined;
    const dom={};
    global.document={getElementById:id=>dom[id]??={dataset:{},querySelectorAll:()=>[]}};
    const el=id=>document.getElementById('chan-'+id);
    const data={symbol:'600001.SH',period:'1d',klines:bars,meta:{adjust:'forward',server_time:'2026-06-06 16:00'}};
    let saved=[{...line,snapshot:ChanLines.snapshot(view())}],rev=1,request,load,arrival,rectangle;
    const style={revision:0,preferences:{}};
    const drills=[];
    const alerts=[];
    global.fetch=async(url,o)=>{
      if (url==='/api/chan-lines/preferences') {
        const body=JSON.parse(o.body);
        assert.equal(body.revision,style.revision);
        style.preferences=body.preferences;
        return Response.json({revision:++style.revision});
      }
      if (url==='/api/chan-lines/drill') {
        const body=JSON.parse(o.body);
        drills.push(body);
        const created=!rectangle;
        rectangle??={id:'child',type:'rect',coverBars:true,rectKind:'normal',chanSourceKey:'key',
          points:[{t:body.first,p:body.high},{t:body.last,p:body.low}]};
        return Response.json({rectangle,created});
      }
      if (o) {saved=JSON.parse(o.body).lines;return Response.json({revision:++rev});}
      return Response.json({symbol:data.symbol,user_id:5,period:STATE.period,style,lines:STATE.period==='1d'?saved:[],revision:rev});
    };
    const dr={enabled:true,visible:true,_loadedUserId:5,tool:'select',undo:[]};
    global.STATE={draw:dr,period:'1d',symbol:data.symbol,adjust:'forward',klineData:data,chart:{dispatchAction(){}}};
    global.chartModel=()=>({getComponent:()=>({option:{startValue:4,endValue:38}})});
    global.marketStore={quotes:{}};
    global.MINUTE_PERIODS=['30m'];
    global.C=()=>({});
    global.showToast=msg=>alerts.push(msg);
    global.redrawDrawings=global.applyDrawPanLock=global.flushPendingSave=global.fetchData=()=>{};
    global.selectDrawing=()=>ChanDraw.deselect();
    global.setDrawTool=t=>{STATE.draw.tool=t;ChanDraw.cancel();};
    global.pendingDrawingWrites=()=>[];
    global.drawingDrafts=new Map();
    global.drillRectangleDates=d=>d.points.map(p=>p.t).sort();
    global.minuteHistoryStart=()=>dates(-1);
    const child=['10:00','10:30','11:00','11:30','13:30','14:00'].map((time,i)=>({
      date:dates(1)+' '+time,high:[40,18,22,12,15,50][i],low:[1,11,9,7,12,2][i]}));
    global.fetchSegmentKlines=async(...args)=>{
      request=args;
      const [first,last]=args[5]?args[4]:[child[1].date,child[4].date];
      return {...data,period:'30m',klines:child,segment_window:{first,last}};
    };
    global.switchPeriod=(period,opts)=>{
      arrival=opts;
      ChanDraw.leave(); STATE.period=period;STATE.klineData=opts.data;
      load=ChanDraw.load();
    };
    require('../static/js/chan-draw.js');
    const paint=()=>ChanDraw.paint(canvas,P,{bars,n:bars.length});
    const run=key=>el('panel').onclick({target:{closest:()=>({dataset:{act:key}})}});
    ChanDraw.init();await ChanDraw.load();paint();
    el('state').onclick();paint();assert.ok(!el('panel').hidden);
    assert.equal(ChanDraw.capture().length,1);
    data.meta.adjust='hfq';paint();
    assert.equal(ChanDraw.capture().length,0);assert.match(el('panel').innerHTML,/复权不匹配/);
    data.meta.adjust='forward';paint();
    assert.equal(ChanDraw.capture().length,1);
    const firstSeg=view().result.segments[0];
    const pt={px:P.x(firstSeg.start.i)+(P.x(firstSeg.end.i)-P.x(firstSeg.start.i))*.5,
      py:(P.y(firstSeg.start.p)+P.y(firstSeg.end.p))*.5};
    el('panel').querySelector=()=>({value:'segment'});
    el('panel').onchange({target:{dataset:{select:'item'},value:'0'}});
    paint();assert.match(el('panel').innerHTML,/下钻至/);
    drawingDrafts.set('5:600001.SH:30m',{});
    run('drill');await new Promise(resolve=>setImmediate(resolve));
    assert.equal(STATE.period,'1d');assert.equal(drills.length,0);
    assert.match(alerts.at(-1),/尚未同步/);drawingDrafts.clear();
    run('drill');await new Promise(resolve=>setImmediate(resolve));await load;
    assert.equal(STATE.period,'30m');assert.deepEqual(request[4],[dates(firstSeg.start.i),dates(firstSeg.end.i)]);
    assert.equal(request[8],true); assert.equal(el('back').hidden,false);
    assert.equal(arrival.addedId,'child');
    assert.deepEqual(drills[0],{user_id:5,symbol:data.symbol,source_period:'1d',revision:1,
      line_id:line.id,kind:'segment',number:1,start:request[4][0],end:request[4][1],
      first:child[1].date,last:child[4].date,high:22,low:7,direction:firstSeg.dir});
    assert.throws(()=>Drawings.drillBounds({...arrival.data,segment_window:{first:'missing',last:child[1].date}}));
    assert.throws(()=>Drawings.drillBounds({...arrival.data,klines:child.map((b,i)=>i===2?{...b,low:null}:b)}));
    rectangle=Drawings.normalize(rectangle);
    assert.equal(rectangle.chanSourceKey,'key');
    rectangle.points[0].t=child[2].date;
    el('back').onclick();await load;paint();
    assert.equal(STATE.period,'1d');assert.ok(dr.chanSelected,'a visible return restores the source segment');
    run('drill');await new Promise(resolve=>setImmediate(resolve));await load;
    assert.equal(STATE.period,'30m');assert.equal(arrival.addedId,null);
    assert.equal(request[5],true);assert.deepEqual(request[4],[child[2].date,child[4].date]);
    // 已点返回，但父周期尚未加载完。此时隐藏缠论也应取消待恢复的选中态。
    el('back').onclick();ChanDraw.setVisible(false);await load;paint();
    ChanDraw.setVisible(true);paint();
    assert.equal(STATE.period,'1d');
    assert.ok(!dr.chanSelected && el('panel').hidden,'showing Chan must not replay a pending selection');
    assert.equal(el('back').hidden,true);
    assert.ok(ChanDraw.pick(pt,10));
    const start={px:P.x(1),py:P.y(bars[1].low)+12};
    const count=dr.undo.length;
    assert.equal(ChanDraw.down(start,null,5),true);
    ChanDraw.move({px:P.x(5),idxF:5,ctx:{n:bars.length}});
    ChanDraw.move({px:P.x(1)+2,idxF:1.17,ctx:{n:bars.length}});
    ChanDraw.up();paint();
    assert.equal(ChanDraw.capture()[0].start,dates(1),'returning to the starting handle cancels a drag');
    assert.equal(dr.undo.length,count,'no undo record for an unchanged position');
    assert.equal(ChanDraw.down(start,null,5),true);
    global.drawPointer=e=>e;
    ChanDraw.move({px:P.x(5),idxF:5,ctx:{n:bars.length}});
    ChanDraw.up({...start,idxF:1,ctx:{n:bars.length}});paint();
    assert.equal(dr.undo.length,count,'release overrides the last dispatched movement');
    assert.match(ChanDraw.tip(11),/基础中枢 1/);
    run('level-1');paint();
    assert.doesNotMatch(ChanDraw.tip(11),/基础中枢/);
    run('layer-centers');paint();
    assert.match(el('panel').innerHTML,/显示并定位中枢/);
    let zoom;
    STATE.chart.dispatchAction=o=>{zoom=o;};
    run('locate-center');paint();
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(style.preferences,{'level-1':false,centers:false},'locating a center never changes global defaults');
    assert.deepEqual(saved[0].overrides,{'level-1':true,centers:true});
    assert.ok(zoom.type==='dataZoom' && zoom.startValue<=1 && zoom.endValue>=37);
    assert.match(ChanDraw.tip(11),/基础中枢 1/);
    assert.equal(ChanDraw.capture()[0].show.merged,false);
    run('layer-merged');paint();
    assert.equal(ChanDraw.capture()[0].show.merged,true);
    ChanDraw.undo(dr.undo.pop());paint();
    assert.equal(ChanDraw.capture()[0].show.merged,false);
    dr.polyNumbers=false;paint();
    assert.match(el('panel').innerHTML,/1·2/);
    assert.equal(ChanDraw.capture()[0].show.numbers,false);
    dr.polyNumbers=true;paint();
    assert.equal(ChanDraw.capture()[0].show.numbers,true);
    dr.visible=false;
    assert.equal(ChanDraw.tip(11),'');
    dr.visible=true;
    assert.equal(ChanDraw.down(start,null,5),true);
    assert.equal(ChanDraw.move({px:P.x(5),idxF:5,ctx:{n:bars.length}}),true);
    assert.equal(ChanDraw.up(),true);paint();
    assert.equal(ChanDraw.capture()[0].start,dates(5));
    run('relocate');ChanDraw.place(3);paint();
    assert.equal(ChanDraw.capture()[0].start,dates(3));
    assert.equal(ChanDraw.capture()[0].rule,'new');
    run('hidden');paint();
    assert.deepEqual(ChanDraw.capture(),[]);
    run('hidden');paint();
    assert.equal(ChanDraw.capture()[0].start,dates(3));
    bars.at(-1).high=19;
    paint();ChanDraw.beforeAdjust();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(saved[0].snapshot.rows.at(-1)[1],19);
    data.meta.adjust='hfq';paint();
    assert.deepEqual(ChanDraw.capture(),[]);
    assert.equal(dr.chanSelected,false);
    assert.equal(el('panel').hidden,true);
    ChanDraw.leave();
  }
};
module.exports=async name=>cases[name]();
