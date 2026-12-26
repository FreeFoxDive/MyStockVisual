'use strict';
const assert=require('node:assert/strict');
global.Drawings=require('../static/js/drawings.js');
global.ChanAnalysis=require('../static/js/chan-analysis.js');
global.ChanLines=require('../static/js/chan-lines.js');
global.ChartIndicators=require('../static/js/chart-indicators.js');
global.ReviewReplay=require('../static/js/review-replay.js');
global.BarReadouts=require('../static/js/bar-readouts.js');
global.MacdEllipses=require('../static/js/macd-ellipses.js');
const evidence=require('../static/js/chan-macd-evidence.js');
require('../static/js/chan-overlay.js');
require('../static/js/chan-review.js');
require('../static/js/chan-tooltip.js');
require('../static/js/chan-panel.js');

// 第 5 笔只突破第 1 笔。中枢覆盖第 3 笔后才能出现「双」。
// 第 5 笔内共两片同向柱，终点在 21，确认在 22，末片延续到 23，24 才变色。
const rect={id:'manual',left:9,right:13,low:10,high:17};
function sample(dir=1,rule='new'){
  const prices=[11,10];
  for (const target of [14,12,16,13,15,11,14]) {
    const prev=prices.at(-1);
    for(let j=1;j<=4;j++) prices.push(prev+(target-prev)*j/4);
  }
  const hist={2:2,3:4,4:3,5:1,10:4,11:3,12:2,13:1,18:1,20:2,21:1,22:1,23:1};
  const dif={4:6,5:4,12:7,13:5,20:3,21:2,22:9};
  const bars=prices.map((p,i)=>{
    const time='2026-12-22 09:'+String(31+i);
    const price=dir>0?p:30-p;
    return {time,date:time,low:price,high:price,close:price,open:price,volume:50,
      macd_hist:dir*(hist[i]??-1),macd_dif:dir*(dif[i]??0)};
  });
  const line={...ChanLines.create('sample',bars[1].date,'forward',0),rule};
  return {bars,line};
}
const signal=v=>v.result.signals.find(s=>s.unit==='pen'&&s.current.number===5);
const reading=v=>v.result.comparisons[4];
function view(line,bars) {
  const v=ChanLines.view(line,bars,'1m');
  ChanLines.applyPivots(v,[rect]);
  return v;
}

function pivots() {
  for(const d of [1,-1]) for (const rule of ['new','old']) {
    const {line,bars}=sample(d,rule);
    const v=ChanLines.view(line,bars,'1m'),base=v.result;
    assert.equal(evidence.compare(v,reading(v)).reference.pen.number,3);
    assert.equal(signal(v),undefined);
    ChanLines.applyPivots(v,[rect]);
    const before=structuredClone(v.result),s=signal(v),e=evidence.compare(v,s);
    assert.deepEqual([s.kind,s.reference.number,s.referenceArea,s.area,s.confirmedAt],['double',1,10,4,22]);
    assert.equal(ChanOverlay.signalName(s,v),'双⁺⁺');
    assert.deepEqual(e.weaker,{area:true,dif:true,difPeak:true,histPeak:true});
    const b=e.current;
    assert.deepEqual([b.span,b.count,b.dif,b.difPeak,b.histPeak,b.tailShare],[4,3,2*d,3*d,2,2/6]);
    assert.equal(e.closedAt,24);
    assert.equal(evidence.compare(v,reading(v)).reference.pen.number,1);
    assert.equal(e.reference.fullArea,10);
    assert.equal(b.fullArea,6);
    // 比较两片同色波与原手画计算器，禁止跨中间的反色柱重复求和。
    const color=d>0?'red':'green';
    const circles=[18,20].map(i=>({mode:'wave',id:'c'+i,start:bars[i].date,color}));
    const manual=MacdEllipses.analyze(circles,bars,{period:'1m'});
    assert.deepEqual(b.waves.map(w=>[w.first,w.last,w.area]),manual.map(w=>[w.first,w.last,w[color].area]));
    assert.deepEqual(b.waves.map(w=>w.insideArea),[1,3]);
    assert.deepEqual(v.result,before);
    ChanLines.applyPivots(v,[]);
    assert.equal(v.result,base);
    assert.equal(evidence.compare(v,reading(v)).reference.pen.number,3);
    assert.equal(signal(v),undefined);
  }
}

function replay() {
  const {line,bars}=sample();
  const doc={source:'chart',period:'1m',bars,chanLines:[line]};
  const build=(n,box=rect)=>ChanReview.build(doc,bars.slice(0,n),'1m',[box])[0];
  for(const n of [23,24,25,24,23]) {
    const v=build(n),s=signal(v);
    const e=evidence.compare(v,s);
    assert.equal(s.confirmedAt,22);
    assert.equal(e.current.area,4);
    assert.equal(e.comparable,n===25);
    assert.equal(e.current.fullArea,n===25?6:null);
    assert.equal(e.current.observedArea,n===23?5:6);
    assert.equal(e.current.state,n===25?'ready':'open');
    assert.equal(e.suffix,'⁺⁺','端点后 DIF 拉高不改变笔内峰值');
    const tip=ChanTooltip.format([v],19,{plain:true,blind:true});
    assert.match(tip,/第23根/);
    assert.doesNotMatch(tip,/2026-|09:/);
    assert.equal(tip.includes('第25根'),n===25);
  }
  const late={...rect,progress:27};
  assert.equal(signal(build(26,late)),undefined);
  const after=build(27,late);
  assert.equal(signal(after).confirmedAt,26,'晚画中枢不能把历史提示提前到笔确认或柱群收完');
  const blind=ChanTooltip.format([after],19,{plain:true,blind:true});
  assert.match(blind,/第27根/);
  assert.doesNotMatch(blind,/2026-|09:/);
  assert.equal(signal(build(26,late)),undefined);
}

function frozen() {
  const {line,bars}=sample(),rows=bars.slice(0,25);
  rows[24]={...rows[24],partial:true};
  const live=view(line,rows),snapshot=ChanLines.snapshot(live);
  assert.equal(evidence.compare(live,signal(live)).comparable,false,'临时变色不足以确认柱群');
  assert.ok(snapshot.rows.every(row=>row.length===5));
  rows[24].partial=false;
  const full=view(line,rows);
  assert.equal(evidence.compare(full,signal(full)).comparable,true);
  const saved=view({...line},ChanLines.restore(snapshot));
  saved.frozen=true;
  saved.chartBars=bars;
  const e=evidence.compare(saved,signal(saved));
  assert.equal(e.comparable,false);
  assert.equal(e.current.fullArea,null);
  assert.deepEqual(ChanLines.snapshot(saved),snapshot);
  const doc={source:'snapshot',period:'1m',bars,chanLines:[{...line,until:bars[23].time},line]};
  const [clipped,tracking]=ChanReview.build(doc,bars,'1m',[rect]);
  assert.equal(evidence.compare(clipped,signal(clipped)).current.state,'frozen');
  assert.equal(evidence.compare(tracking,signal(tracking)).current.fullArea,6);
}

function corrections() {
  const {bars,line}=sample();
  const first=view(line,bars);
  assert.equal(ChanOverlay.signalName(signal(first),first),'双⁺⁺');
  assert.equal(evidence.compare(first,signal(first)).comparable,true);
  // 原地更正指标。已被中枢跳过的笔 3 仍有可能与笔 5 共用红柱。
  for(let i=14;i<=17;i++) bars[i].macd_hist=1;
  const shared=view(line,bars),changed=evidence.compare(shared,signal(shared));
  assert.equal(signal(shared).reference.number,1);
  assert.deepEqual(changed.current.sharedWith,[3]);
  assert.equal(changed.current.fullArea,null);
  assert.equal(changed.current.area,5);
  assert.match(ChanTooltip.format([shared],19,{plain:true}),/共享柱群/);
  assert.deepEqual(draw(shared,signal(shared)).ranges,[]);
  // 零柱切断共享。两个峰值依次追平，主判仍是双指标。
  bars[16].macd_hist=0;
  bars[20].macd_dif=6;
  const one=view(line,bars);
  assert.equal(evidence.compare(one,signal(one)).current.fullArea,7);
  assert.equal(ChanOverlay.signalName(signal(one),one),'双⁺');
  bars[20].macd_hist=4;
  const neither=view(line,bars);
  assert.equal(ChanOverlay.signalName(signal(neither),neither),'双');
  assert.equal(signal(neither).confirmedAt,22);
}

// 只记录副图内横向的高亮与主图文字，矩形边缘和柱群边缘分开核对。
function draw(v,s) {
  const labels=[],ranges=[],rects=[],hits=[];
  const P={grid:{left:0,right:720,top:4,bottom:230},x:i=>20+20*i,y:p=>410-22*p};
  const macd={top:250,bottom:450,y:x=>350-x*8};
  let path;
  const c=new Proxy({globalAlpha:1,measureText:t=>({width:t.length*8}),fillText:t=>labels.push(t),
    fillRect(x,y,w,h){if(y===macd.top&&h===200) rects.push([x,x+w]);},
    moveTo(x,y){path=[x,y];},lineTo(x,y){
      if(path && path[1]===y&&y>macd.top&&y<macd.bottom-2) ranges.push([path[0],x]);
      path=[x,y];
    }},{get:(o,k)=>o[k]??(()=>{})});
  ChanOverlay.paint(c,P,v,{macd,hits,focus:s?{kind:'signal',item:s}:null});
  return {labels:labels.join(''),ranges,rects,hits};
}
function display() {
  const {bars,line}=sample();
  const v=view(line,bars),before=structuredClone(v.result),s=signal(v);
  const selected=draw(v,s);
  assert.match(selected.labels,/笔5·双⁺⁺/);
  assert.ok(selected.hits.some(h=>h.box && h.item===s));
  assert.deepEqual(selected.rects,[[30,130],[350,450]]);
  const covers=(a,b)=>selected.ranges.some(([l,r])=>l<20+a*20 && r>20+b*20 && r<20+(b+1)*20);
  assert.ok(covers(2,5)&&covers(18,18)&&covers(20,23),'完整柱群覆盖矩形外的末两根，且逐片高亮');
  assert.deepEqual(draw(v).ranges,[]);
  const open=view(line,bars.slice(0,24));
  assert.deepEqual(draw(open,signal(open)).ranges,[]);
  const tip=ChanTooltip.format([v],19,{plain:true});
  for(const key of ['对比笔1','终点 DIF','DIF 峰值','红柱峰值','完整柱群','终点后占比'])assert.ok(tip.includes(key),key);
  const el={querySelectorAll:()=>[]};
  for(const [kind,item] of [['pen',s.current],['signal',s]]){
    ChanPanel.render(el,{open:true,line,lines:[line],v,focus:{kind,item},adjust:line.adjust,status:''});
    assert.match(el.innerHTML,/MACD 力度对照/);
    assert.match(el.innerHTML,/33\.33%/);
  }
  assert.deepEqual(v.result,before,'选择、渲染与面板不改已分析的信号和参照');
}

function boundaries() {
  const {line,bars}=sample();
  const inspect=(rows=bars,forming=false)=>{
    const v=ChanLines.view(line,rows,'1m',forming);
    ChanLines.applyPivots(v,[rect]);
    return evidence.compare(v,reading(v));
  };
  // 左右都有延伸时，分子中只能算终点以后的两根。
  bars[16].macd_hist=bars[17].macd_hist=1;
  const {current:b}=inspect();
  assert.deepEqual([b.area,b.fullArea,b.tailArea,b.tailShare],[5,8,2,0.25]);
  assert.deepEqual(b.waves.map(w=>[w.first,w.last]),[[16,18],[20,23]]);
  const clipped=bars.slice(0,25);
  clipped[24].macd_hist=0;
  assert.equal(inspect(clipped,true).current.state,'open');
  assert.equal(inspect(clipped).current.fullArea,8,'已收盘的零柱是有效分界');
  clipped[24].macd_pending=true;
  assert.equal(inspect(clipped).current.state,'pending');
  clipped[24].macd_pending=false;
  assert.equal(inspect(clipped).current.state,'ready');
  for (const problem of [{gapBefore:true},{incomplete:true},{macd_hist:null}]) {
    const rows=bars.map((b,i)=>i===24?{...b,...problem}:b);
    const e=inspect(rows);
    assert.equal(e.current.state,'missing');
    assert.equal(e.current.fullArea,null);
    assert.equal(e.current.tailShare,null);
    assert.equal(e.current.area,5);
  }
  // 起点外有额外的历史时，分析范围左侧和冻结快照应采用同一边界。
  const history=[{...bars[0],date:'2026-12-22 09:29'},{...bars[0],date:'2026-12-22 09:30'},...bars];
  history[1].macd_hist=history[2].macd_hist=history[3].macd_hist=1;
  const f=ChanLines.view(line,history,'1m');
  const first=evidence.compare(f,f.result.comparisons[0]);
  assert.equal(first.state,'noRef');
  assert.equal(first.current.state,'left');
  assert.equal(first.current.fullArea,null);
  assert.equal(first.suffix,'');
}

function absent() {
  const {line,bars}=sample();
  for(let i=17;i<=21;i++) bars[i].macd_hist=0;
  bars[20].macd_dif=6;
  const v=view(line,bars),s=signal(v),e=evidence.compare(v,s);
  assert.deepEqual([e.current.count,e.current.histPeak,e.current.state,e.weaker.histPeak],[0,null,'empty',null]);
  assert.equal(ChanOverlay.signalName(s,v),'双','原判仍可按零面积比较，但没有柱峰就不加上标');
  bars[20].macd_hist=2;
  bars[19].macd_dif=null;
  const bad=view(line,bars),e2=evidence.compare(bad,signal(bad));
  assert.equal(e2.current.difPeak,null);
  assert.equal(e2.weaker.difPeak,null);
  assert.equal(e2.weaker.histPeak,true);
  assert.equal(e2.current.fullArea,2,'缺失 DIF 不影响有效的柱群面积');
  assert.equal(ChanOverlay.signalName(signal(bad),bad),'双⁺');
  bars[19].macd_dif=0;
  bars[20].macd_hist=null;
  const missing=view(line,bars),e3=evidence.compare(missing,signal(missing));
  assert.equal(e3.current.state,'missing');
  assert.equal(e3.weaker.histPeak,null);
  assert.equal(e3.weaker.area,null);
  assert.equal(ChanOverlay.signalName(signal(missing),missing),'DIF');
}

function preserve() {
  const {line,bars}=sample();
  for(let i=17;i<=21;i++) bars[i].macd_hist=2;
  bars[21].macd_dif=4;
  const peaksOnly=view(line,bars),e=evidence.compare(peaksOnly,reading(peaksOnly));
  assert.deepEqual(e.weaker,{area:false,dif:false,difPeak:true,histPeak:true});
  assert.equal(e.suffix,'');
  assert.equal(signal(peaksOnly),undefined);
  assert.match(ChanTooltip.format([peaksOnly],19,{plain:true}),/仅峰值走弱/);
  bars[21].macd_dif=2;
  const dif=view(line,bars),s=signal(dif);
  assert.equal(ChanOverlay.signalName(s,dif),'DIF⁺⁺');
  const segment={...s,unit:'segment',level:1};
  assert.equal(ChanOverlay.signalName(segment,dif),'DIF');
  assert.equal(evidence.compare(dif,segment),null);
  // 预估仍按原始面积乘二。两项峰值都更低时也不提前加上标。
  bars[17].macd_hist=bars[18].macd_hist=-1;
  [0.5,1.25,1.5].forEach((h,i)=>bars[i+19].macd_hist=h);
  const v=view(line,bars.slice(0,22)),estimate=signal(v);
  assert.equal(estimate.estimatedArea,6.5);
  assert.equal(ChanOverlay.signalName(estimate,v),'预');
  assert.equal(evidence.compare(v,estimate).suffix,'');
  assert.match(ChanTooltip.format([v],19,{plain:true}),/红柱面积预估.*6\.500/);
  v.line.show.signals=false;
  assert.doesNotMatch(ChanTooltip.format([v],19,{plain:true}),/峰值|柱群|终点 DIF/);
}

function precision() {
  const {bars,line}=sample();
  for(const b of bars) b.macd_hist*=0.00123456789;
  const v=view(line,bars);
  const ref=MacdEllipses.analyze([{mode:'wave',id:'r',start:bars[2].date,color:'red'}],bars,{period:'1m'})[0];
  const label=MacdEllipses.formatArea(ref.red.area);
  assert.equal(label,'0.0123457');
  const tip=ChanTooltip.format([v],19,{plain:true});
  assert.match(tip,/完整柱群  0\.0123457 → 0\.00740741/);
  const rows=ChanTooltip.penRows(v,signal(v),String,true).rows;
  assert.ok(rows.some(r=>r.title==='笔内 / 整片' && r.value===label+' / '+label));
  const open=view(line,bars.slice(0,24));
  assert.match(ChanTooltip.format([open],19,{plain:true}),/已计 0\.00740741/);
}

function compact() {
  const {line,bars}=sample();
  const first=view(line,bars),second=view({...line},bars);
  const focus={view:second,kind:'pen',item:second.result.pens[5]};
  const options={plain:true,blind:true,focus,maxLines:20};
  const tip=ChanTooltip.format([first,second],21,options);
  assert.ok(tip.split('\n').length<=20);
  assert.match(tip,/^缠论 #2 .*\n笔 6 ↓/);
  assert.match(tip,/绿柱峰值/);
  assert.match(tip,/折叠/);
  assert.doesNotMatch(tip,/2026-|09:/);
  const full=ChanTooltip.format([first,second],21,{plain:true,blind:true});
  assert.ok(full.split('\n').length>20);
  assert.doesNotMatch(full,/折叠/);
  assert.match(full,/红柱峰值/);
  first.line.show.signals=false;
  const original=ChanTooltip.format([first],21,{plain:true});
  assert.ok(original.includes('笔 5'));
  const brief=ChanTooltip.format([first],21,{plain:true,blind:true,maxLines:1});
  assert.match(brief,/^缠论 #1 · 新笔$/,'关闭力度明细时也必须遵守复盘提示高度');
}

module.exports=key=>({pivots,replay,frozen,corrections,display,boundaries,absent,preserve,precision,compact})[key]();
module.exports.sample=sample;
