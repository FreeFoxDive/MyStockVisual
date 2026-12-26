'use strict';
const assert=require('node:assert/strict');
global.window=global;
const capture=require('../static/js/review-capture.js');
const editor=require('../static/js/review-editor.js');
global.Drawings=require('../static/js/drawings.js');
global.ReviewReplay=require('../static/js/review-replay.js');
global.ChanAnalysis=require('../static/js/chan-analysis.js');
global.ChanLines=require('../static/js/chan-lines.js');
global.ChartIndicators=require('../static/js/chart-indicators.js');
global.BarReadouts=require('../static/js/bar-readouts.js');
require('../static/js/chan-review.js');
require('../static/js/chan-tooltip.js');
require('../static/js/review-pack.js');
require('../static/js/review-chart.js');

// 同一段行情中，第 5 笔对第 1 笔有双指标背离，对第 3 笔无背离。
const prices=[13,12,13,14,15,16,15,14,13,12,14,16,17,18,17,16,15,14,16,18,19,20,19,18,17,16,17,18];
const bars=prices.map((p,i)=>({time:'2007-06-14 09:'+(31+i),open:p,close:p,low:p-.2,high:p+.2,
  volume:50,amount:600,macd_hist:i<8?5:i<15?1:2,macd_dif:i<8?5:i<15?1:2}));
const map=Drawings.buildDateIndexMap(bars.map(b=>({date:b.time})),'1m');
const line=ChanLines.settings({start:bars[0].time,rule:'new'});
const shape=(a,b,rectKind='zhongshu')=>capture.freezeDrawing(Drawings.createDrawing('rect',
  [{t:bars[a].time,p:15},{t:bars[b].time,p:17}],{rectKind}),map,'1m',Drawings.periodBucket);
const clip=(start,drawings=[shape(9,13)],end=27)=>capture.payload({period:'1m',symbol:'000001.SH',
    name:'示例',adjust:'forward',bars,drawings,chanLines:[line],offset:0,total:bars.length},
    {start,end},{draw:true});

// 用真实的复盘坐标投影和引擎。让容器宽高为零，仅略过 ECharts 绘制。
global.document={getElementById:()=>({})};
global.ResizeObserver=class{observe(){}};
global.addEventListener=()=>{};
const chart=ReviewChart.create({parentElement:{addEventListener(){}}});
const build=ChanReview.build;
let view,regions;
ChanReview.build=(...args)=>{
  regions=args[3];
  const views=build(...args);
  view=views[0];
  return views;
};
const show=(doc,progress=doc.bars.length,blind=false)=>{
  const ctx={period:doc.period,progress,blind,practice:blind?'p1':''};
  const frame=ReviewReplay.visible(doc,progress,doc.period);
  ctx.lastBar=frame.bars.at(-1);
  const active=doc.objects.filter(o=>o.type==='pivot' && !o.hidden && editor.canShow(o,ctx,frame.bars.at(-1)?.time));
  chart.set(doc,frame,doc.period,blind,null,true,active);
};
const result=()=>[view.result.comparisons[4].reference.number,
  view.result.signals.find(s=>s.unit==='pen' && s.current.number===5)?.kind];

// 截到中枢左端后只保留可见框。不能把裁短的宽度用于“超过一半”的判断。
async function check(){
  const expected=[1,'double'],outside=[3,undefined];
  const signal=()=>view.result.signals.find(s=>s.unit==='pen' && s.current.number===5);
  const late=clip(0,[{...shape(9,27),points:[{index:9,price:11},{index:27,price:13}]}]);
  for (const n of [23,27,28,27,28]) {
    show(late,n);
    assert.deepEqual(result(),n<28?outside:expected);
    if (n===28) {
      assert.equal(signal().confirmedAt,27,'不能回填到 09:53，只有 09:58 才能看到这个中枢');
      assert.match(ChanTooltip.format([view],19,{plain:true}),/信号确认于 +2007-06-14 09:58/);
    }
  }
  // 预测区的偏移只改变框宽。回放跨过右端，乃至从预读区退回原稿，证据时刻保持不变。
  const forecast=clip(0, [shape(9,13)], 23);
  const box=forecast.objects[0];
  box.points=[{index:9,time:bars[9].time,price:11},
    {index:26,time:bars[23].time,price:13,offset:3}];
  box.progress=24;
  for (const d of [forecast,await ReviewPack.importPack(await ReviewPack.exportPack(forecast))]) {
    for (const n of [23,24,25,27,28,24,23,28]) {
      show(d,n);
      assert.deepEqual(result(),n<24?outside:expected);
      if (n<24) continue;
      assert.equal(regions[0].right,26);
      assert.equal(signal().confirmedAt,23,'预测区的几何右端不应推迟确认');
      assert.match(ChanTooltip.format([view],19,{plain:true}),/信号确认于 +2007-06-14 09:54/);
    }
  }
  const practice={...forecast,objects:[{...box,practice:'p1',points:box.points.slice().reverse()}]};
  for (const n of [24,28,25]) {
    show(practice,n,true);
    const tip=ChanTooltip.format([view],19,{plain:true,blind:true});
    assert.match(tip,/信号确认于 +第24根/);
    assert.doesNotMatch(tip,/2007-|09:/);
  }
  // 旧包可能没有 progress，仍可用两端原有的行情锚点恢复可见时刻。
  const legacyForecast={...forecast,objects:[{...box,progress:undefined}]};
  show(legacyForecast,28);
  assert.equal(signal().confirmedAt,23);

  // 同一槽上的框，冻结线按 11:26、原稿按 11:27 取证。续播用正式柱替换原稿末柱时，
  // 不能把任一条线已经成立的比较挪到 11:30。下午再编辑则要等到编辑时刻。
  const time=t=>'2007-06-14 '+t;
  const morning=bars.slice(0,24).map((b,i)=>({...b,
    time:new Date(Date.UTC(2007,5,14,9,35+5*i)).toISOString().slice(0,16).replace('T',' ')}));
  const tail=morning.at(-1);
  const pivot={id:'projected',left:9,right:26,anchorAt:23,low:11,high:13,progress:24,sourcePivot:true};
  const tracking={...line,start:morning[0].time};
  const frozen={...tracking,until:tail.time,partialFrom:tail.time,
    frozenBars:[[tail.time,tail.high,tail.low,tail.macd_hist,tail.macd_dif,time('11:26')]]};
  const intraday={type:'interval',period:'5m',symbol:'000001.SH',source:'chart',chanMode:'source',
    bars:[...morning.slice(0,-1),{...tail,through:time('11:27')}],incomplete:true,
    chanLines:[frozen,tracking],objects:[],finalBar:tail,future:[{...bars[24],time:time('13:05')}]};
  for(const n of [24,25,24]) {
    const visible=ReviewReplay.visible(intraday,n,'5m').bars;
    const proofs=progress=>build(intraday,visible,'5m',[{...pivot,progress}]).map(v=>
      v.result.signals.find(s=>s.unit==='pen' && s.current.number===5)?.confirmedTime);
    assert.deepEqual(proofs(24),[time('11:26'),time('11:27')]);
    assert.deepEqual(proofs(25),n===24?[undefined,undefined]:[time('13:05'),time('13:05')]);
  }
  // 截取到 11:27，冻结预判和对应的源框到 11:28。正式槽揭示前不能提前改变参照。
  const later=time('11:28'), delayed={...frozen,frozenBars:[[...frozen.frozenBars[0].slice(0,5),later]]};
  const source={...intraday,chanLines:[delayed,tracking],objects:[{id:'late',period:'5m',type:'pivot',
    progress:24,sourcePivot:true,pivotThrough:later,points:[
      {time:morning[9].time,index:9,price:11},{time:tail.time,index:26,offset:3,price:13}]}]};
  const archived=await ReviewPack.importPack(await ReviewPack.exportPack(source));
  for (const n of [24,25,24]) {
    const visible=ReviewReplay.visible(archived,n,'5m').bars;
    const proof=v=>v.result.signals.find(s=>s.unit==='pen' && s.current.number===5)?.confirmedTime;
    const withTime=build(archived,visible,'5m',[{...pivot,pivotThrough:later}]);
    assert.deepEqual(withTime.map(proof),n===24?[undefined,undefined]:[later,later]);
    // 没有单独保存框的时间时，冻结线仍须等待它自己的证据。手工新画的框只依赖当前已见行情。
    const withoutTime=build(archived,visible,'5m',[pivot]);
    assert.deepEqual(withoutTime.map(proof),[n===24?undefined:later,time('11:27')]);
    const [practice]=build(archived,visible,'5m',[{...pivot,sourcePivot:undefined}]);
    assert.equal(proof(practice),time('11:27'));
    show(archived,n);
    assert.equal(regions.length,n===24?0:1);
    assert.deepEqual(result(),n===24?outside:expected);
  }
  // 11:25 之后的第一格已有合成行情。原图取证不能前移，续播也不能改成正式收盘时刻。
  const raw=morning.slice(0,-1);
  const dateMap=Drawings.buildDateIndexMap(raw.map(b=>({date:b.time})),'5m');
  const captureSlot=(lines,off=1,start=0)=>{
    const drawing=Drawings.createDrawing('rect',[{t:null,off,p:13},{t:raw[9].time,p:11}]);
    const shape=capture.freezeDrawing(drawing,dateMap,'5m',Drawings.periodBucket);
    return capture.payload({bars:raw,total:raw.length,offset:0,symbol:intraday.symbol,period:'5m',
      drawings:[shape],chanLines:lines},{start,end:raw.length-1},{draw:true});
  };
  for (const start of [0,10]) {
    const doc=captureSlot([{...frozen,previewTimes:[[1,tail.time,time('11:26')]]}],1,start);
    const restored=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    for (const d of [doc,restored]) {
      show(d);
      assert.deepEqual(result(),outside,'预判槽未揭示时不能按 11:25 的正式柱取证');
      assert.equal(regions.length,0);
      ReviewReplay.applyPage(d,{bars:[tail,...intraday.future]});
      for (const n of [24,25,23,24]) {
        show(d,n-start);
        assert.deepEqual(result(),n===23?outside:expected);
        if (n===23) continue;
        assert.equal(signal().confirmedAt,23);
        assert.equal(signal().confirmedTime,time('11:26'));
        assert.match(ChanTooltip.format([view],19-start,{plain:true,blind:true}),
          new RegExp('信号确认于 +第'+(24-start)+'根'));
      }
    }
  }
  const skipped=captureSlot([{...frozen,previewTimes:[[1,tail.time,time('11:26')]]}]);
  ReviewReplay.applyPage(skipped,{bars:intraday.future});
  show(skipped,24);
  assert.deepEqual(result(),outside,'13:05 不能替代缺失的 11:30');
  const projected=captureSlot([{...tracking,previewTimes:[[1,tail.time,time('11:27')]]}],3);
  assert.ok(!('previewTimes' in projected.chanLines[0]));
  assert.equal(projected.objects[0].points[0].offset,2);
  const saved=await ReviewPack.importPack(await ReviewPack.exportPack(projected));
  show(saved);
  assert.deepEqual(result(),outside);
  ReviewReplay.applyPage(saved,{bars:[tail]});
  show(saved,24);
  assert.equal(signal().confirmedTime,time('11:27'));
  for (const patch of [{sourcePivot:false},{practice:'p1'},{pivotThrough:time('11:01')}])
    assert.throws(()=>ReviewPack.metadata({...saved,objects:[{...saved.objects[0],...patch}]}),/中枢/);
  const ordinary=captureSlot([tracking],3);
  show(ordinary);
  assert.equal(signal().confirmedAt,22,'纯留白仍以原图末柱为准');
  // 复盘新建的框按落笔进度取证，与右端是否放在冻结柱上无关。
  const replay={...intraday,bars:morning,incomplete:false,finalBar:undefined};
  for (const right of [22,23,26]) {
    const [v]=build(replay,morning,'5m',[{...pivot,sourcePivot:undefined,anchorAt:Math.min(23,right),right}]);
    const s=v.result.signals.find(s=>s.unit==='pen' && s.current.number===5);
    assert.equal(s.confirmedAt,23);
    assert.equal(s.confirmedTime,time('11:30'),'复盘操作不能继承冻结线的 11:26');
  }
  // 编辑进度可以晚于两个历史锚点，甚至晚于冻结终点。不能把预热根数计入盲练编号。
  const moved=clip(5);
  moved.objects[0].progress=23;
  moved.chanLines=[{...line,until:bars[22].time}];
  show(moved,22);
  assert.deepEqual(result(),outside);
  show(moved);
  assert.equal(signal().confirmedAt,27);
  assert.match(ChanTooltip.format([view],14,{plain:true}),/信号确认于 +2007-06-14 09:58/);
  const masked=ChanTooltip.format([view],14,{plain:true,blind:true});
  assert.match(masked,/信号确认于 +第23根/);
  assert.doesNotMatch(masked,/09:58|2007-/);
  const earlier={...moved.objects[0],id:'prior',progress:20};
  for (const list of [[earlier,...moved.objects],[...moved.objects,earlier]]) {
    chart.updatePivots(list);
    assert.equal(signal().confirmedAt,24,'重复框取最早的充分证据');
  }
  chart.updatePivots([]);
  assert.deepEqual(result(),outside);
  for (const pivot of [shape(9,13),shape(13,9)]) {
    for (const start of [0,9,10,11,12]) {
      const doc=clip(start,[pivot]),[o]=doc.objects;
      show(doc);
      assert.deepEqual(result(),expected,'截取起点 '+start);
      assert.deepEqual([regions[0].left,regions[0].right,regions[0].progress],[9-start,13-start,14-start]);
      assert.ok(o.points.every(p=>p.index>=0 && p.time>=doc.start));
      if (start<=9) {
        assert.equal(o.pivotLeft,undefined);
        continue;
      }
      assert.ok(o.reference && o.locked);
      assert.equal(o.pivotLeft,9-start);
      show(doc,o.progress-1);
      assert.equal(regions.length,0,'未揭示右锚点时不可提前纳入参照');
      show(doc,o.progress);
      assert.equal(regions[0].left,9-start);
      show(doc,o.progress-1);
      assert.equal(regions.length,0);
      show(doc,doc.bars.length,true);
      assert.deepEqual(result(),outside,'盲练不读取原图框');
      show(doc);
      assert.deepEqual(result(),expected);
      chart.updatePivots([]);
      assert.deepEqual(result(),outside);
      chart.updatePivots(doc.objects);
      assert.deepEqual(result(),expected);
    }
  }
  for (const start of [13,14]) {
    const d=clip(start);
    assert.equal(d.objects.length,0,'仅相切或完全未截入时不保留');
    show(d);
    assert.deepEqual(result(),outside);
  }
  const doc=clip(11), [o]=doc.objects;
  const local=await ReviewPack.restore(ReviewPack.metadata(doc),[...ReviewPack.blocks(doc)]);
  show(local);
  assert.deepEqual(result(),expected);
  const reopened=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
  show(reopened);
  assert.deepEqual(result(),expected);
  assert.deepEqual(reopened.objects,doc.objects);
  show({...doc,objects:[{...o,hidden:true}]});
  assert.deepEqual(result(),outside);
  // 旧包没有原框边界，沿用可见部分，不能臆造左端。
  const {pivotLeft,...legacy}=o;
  show({...doc,objects:[legacy]});
  assert.deepEqual(result(),outside);
  for (const patch of [{pivotLeft:0},{pivotLeft:1},{pivotLeft:-12},{pivotLeft:'-2'},
      {type:'rect'},{locked:false},{reference:false},{period:'5m'}]) {
    assert.throws(()=>ReviewPack.metadata({...doc,objects:[{...o,...patch}]}),/中枢/);
  }
  const normal=clip(11,[shape(9,13,'normal')]);
  assert.equal(normal.objects[0].pivotLeft,undefined);
  show(normal);
  assert.deepEqual(result(),outside);
  assert.equal(clip(11,[shape(9,13)],12).objects.length,0,'右端未截入的框不参与');

  // 原图只向复盘传入部分历史。分析用左边界不得早于稿件保留的预热数据。
  const partial=capture.payload({period:'1m',symbol:'000001.SH',bars:bars.slice(8),
    drawings:[shape(0,13),shape(0,13,'normal')],offset:8,total:bars.length},
    {start:11,end:27},{draw:true});
  assert.equal(partial.warmup.length,3);
  assert.equal(partial.objects[0].pivotLeft,-3);
  assert.equal(partial.objects[1].pivotLeft,undefined);
  assert.deepEqual(partial.objects[0].points,partial.objects[1].points);
  assert.doesNotThrow(()=>ReviewPack.metadata(partial));
}
check().catch(e=>{console.error(e);process.exitCode=1;});
