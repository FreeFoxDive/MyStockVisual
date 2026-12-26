'use strict';
const assert=require('node:assert/strict');
global.Drawings=require('../static/js/drawings.js');
global.ChanAnalysis=require('../static/js/chan-analysis.js');
global.ChanLines=require('../static/js/chan-lines.js');
require('../static/js/chan-overlay.js');
require('../static/js/chan-tooltip.js');
require('../static/js/chan-panel.js');

const P={grid:{left:0,right:640,top:10,bottom:320},x:i=>10+i*12,y:p=>440-17*p};
const pane={top:340,bottom:440,y:v=>390-40*v};
const colors={bg:'#fff',text:'#234',up:'#d3202a',down:'#0c7a30'};
const line=ChanLines.create('demo','2026-02-02','forward',0);

// 同一延伸段内依次出现面积、DIF、双指标、预估，随后撤销预估，再确认新笔和整段。
function sample(n=52,zones=false) {
  const prices=[11,10];
  const vertices=zones?[14,12,16,13,15,11,14,12,17,14,15,10,11]:[14,12,16,13,18,15,20,17,22,22.5,18,21,16,16.7];
  for (const [j,v] of vertices.entries()) {
    const a=prices.at(-1), len=(zones?j===12:j===9||j===13)?1:4;
    for (let i=1;i<=len;i++) prices.push(a+(v-a)*i/len);
  }
  const bars=prices.slice(0,n).map((p,i)=>({
    date:new Date(Date.UTC(2026,1,i+1)).toISOString().slice(0,10),low:p,high:p,
    macd_hist:zones ? Math.sin(i)/10 : i<6 ? .3 : i<14 ? .2 : i<22 ? .25 : i<30 ? .16 :
      i<35 ? .015 : [.05,.08,.09][i-35] ?? .25,
    macd_dif:zones ? Math.cos(i)/10 : [.65,.76,.60,.50,.33][Math.floor(i/8)] ?? .2
  }));
  return ChanLines.view(line,bars,'1d',n===38);
}
// 每段走三笔，每笔四根原始 K。让确认、回试、升级依次发生在不同的真实柱上。
function centerPath(prices,mirror=false) {
  const rows=[11,10];
  for (const end of prices.slice(1)) {
    const start=rows.at(-1);
    for (const f of [.875,.125,1]) {
      const a=rows.at(-1),b=start+(end-start)*f;
      for (let i=1;i<=4;i++) rows.push(a+(b-a)*i/4);
    }
  }
  rows.push(rows.at(-1)+Math.sign(rows.at(-2)-rows.at(-1)));
  const bars=rows.map((n,i)=>{
    const p=mirror?30-n:n;
    return {date:new Date(Date.UTC(2026,1,i+1)).toISOString().slice(0,10),high:p,low:p};
  });
  return ChanLines.view(ChanLines.effective(line,{signals:false}),bars,'1d');
}
function panel(v,item=v.result.centers[0],localStyle=false) {
  const el={querySelectorAll:()=>[]};
  ChanPanel.render(el,{open:true,line:v.line,lines:[v.line],v,adjust:v.line.adjust,localStyle,
    focus:item?{kind:'center',item}:null});
  return el.innerHTML;
}
// 记录真正提交到 Canvas 的路径、文字和颜色，同时保留原始分析对象用于命中断言。
function paint(v,opts={},project=P) {
  const stack=[],drawn=[],hits=[];
  let path;
  const c={globalAlpha:1,save(){stack.push({...this});},restore(){Object.assign(this,stack.pop());},
    setLineDash(d){this.dash=d;},measureText:t=>({width:t.length*8}),
    beginPath(){path={};},moveTo(x,y){path={x,y};},lineTo(x2,y2){Object.assign(path,{x2,y2});},
    arc(x,y,r,a,b){path={x,y,r,a,b};},rect(){},roundRect(){},clip(){},closePath(){},fill(){},
    stroke(){drawn.push({...path,dash:this.dash,width:this.lineWidth,alpha:this.globalAlpha,ink:this.strokeStyle});},
    strokeRect(...rect){drawn.push({box:this.strokeStyle,rect,width:this.lineWidth,dash:this.dash,alpha:this.globalAlpha});},
    fillRect(x,y,w,h){drawn.push({x,y,w,h,fill:this.fillStyle});},
    fillText(text,x,y){drawn.push({text,x,y,ink:this.fillStyle,alpha:this.globalAlpha});}
  };
  ChanOverlay.paint(c,project,v,{...colors,hits,...opts});
  return {drawn,hits,arcs:drawn.filter(o=>o.r===13).sort((a,b)=>a.x-b.x),
    labels:drawn.filter(o=>o.text), signalHits:hits.filter(h=>h.kind==='signal')};
}
const pick=(hits,h)=>ChanOverlay.hit(hits,(h.x+h.x2)/2,(h.y+h.y2)/2,6);
// 从 Canvas 的真实圆心和起止角取点，避免测试重复命中区域的计算。
function onArc(a,fraction) {
  const angle=a.a+(a.b-a.a)*fraction;
  return [a.x+a.r*Math.cos(angle),a.y+a.r*Math.sin(angle)];
}
const cases={
  denseArcs() {
    const v=sample(52), dense={...P,x:i=>100+i*.5,y:p=>200-p*2.5};
    const {arcs,signalHits,hits}=paint(v,{},dense);
    const pen=n=>v.result.signals.find(s=>s.unit==='pen' && s.current.number===n);
    assert.ok(!signalHits.some(h=>h.box && h.item===pen(5)),'密集时笔 5 无短签，只能点弧线');
    assert.deepEqual(onArc(arcs[1],.5),[110.5,140]);
    for (const radius of [6,14]) {
      assert.equal(ChanOverlay.hit(hits,110.5,140,radius)?.item,pen(5),'点笔 5 的拱顶不能选到笔 7');
      assert.equal(ChanOverlay.hit(hits,...onArc(arcs[2],.5),radius)?.item,pen(7));
    }
    for (const [i,a] of arcs.entries()) {
      for (const t of [0,.2,.5,.8,1]) {
        const hit=ChanOverlay.hit(hits,...onArc(a,t),6);
        assert.equal(hit?.item,pen(3+2*i),'同侧多条弧线重叠时选中指针下的那一笔');
        assert.ok(hit.dist<1e-8);
      }
    }
  },
  arcEdges() {
    const v=sample(51,true), {arcs,hits,signalHits}=paint(v);
    for (const [i,n] of [[0,3],[1,6],[3,12]]) {
      const a=arcs[i], only=signalHits.filter(h=>!h.box && h.item.unit==='pen' && h.item.current.number===n);
      for (const t of [0,.25,.5,.75,1]) {
        const hit=ChanOverlay.hit(hits,...onArc(a,t),.25);
        assert.equal(hit?.item.current.number,n,'顶弧和底弧的两翼与中心都可点');
      }
      assert.equal(ChanOverlay.hit(only,...onArc(a,1.3),6),null,'不命中弧线以外的同圆延长段');
      const tip=onArc(a,1);
      const beyond=onArc(a,1.08);
      const dist=Math.hypot(tip[0]-beyond[0],tip[1]-beyond[1]);
      assert.equal(ChanOverlay.hit(only,...beyond,2),null);
      assert.ok(Math.abs(ChanOverlay.hit(only,...beyond,3)?.dist-dist)<1e-8,'弧线外按最近端点计算容差');
    }
    const shared=arcs[2];
    assert.equal(ChanOverlay.hit(hits,...onArc(shared,.25),6)?.item.unit,'pen');
    assert.equal(ChanOverlay.hit(hits,...onArc(shared,.75),6)?.item.unit,'segment');
    const edge=paint(sample(38),{},{...P,y:p=>344-15*p});
    assert.equal(ChanOverlay.hit(edge.hits,...onArc(edge.arcs.at(-1),.5),.25)?.item.kind,'estimate',
      '贴边侧移的预估弧线按实际绘制位置命中');
  },
  sequence() {
    for (const n of [38,39,40,52,38]) {
      const v=sample(n), r=v.result, original=JSON.stringify(r);
      const {arcs,hits,signalHits,labels}=paint(v);
      const group=ChanOverlay.signalGroups(r).get(r.signals[0]);
      assert.deepEqual(group.map(s=>s.current.number),n===39?[3,5,7]:[3,5,7,9]);
      assert.equal(r.segments[0].confirmed,n===52);
      assert.equal(arcs.length,group.length);
      assert.equal(signalHits.filter(h=>h.box).length,group.length);
      for (const h of signalHits) assert.equal(pick(hits,h).item,h.item);
      const latest=n<40?2:3;
      assert.equal(arcs[latest].alpha,1);
      assert.ok(arcs.slice(0,latest).every(a=>a.alpha<1 && a.width<arcs[latest].width));
      assert.equal(arcs.some(a=>a.dash.length),n===38);
      assert.equal(labels.some(o=>o.text==='笔9·预'),n===38);
      assert.equal(labels.find(o=>o.text==='笔'+group[latest].current.number+'·双').ink,colors.bg);
      assert.ok(labels.some(o=>o.text==='笔3·积') && labels.some(o=>o.text==='笔5·DIF'));
      assert.equal(JSON.stringify(r),original);
    }
    const v=sample(38), r=v.result;
    const active=paint(v,{focus:{kind:'signal',item:r.signals[0]}});
    const label=t=>active.labels.find(o=>o.text===t);
    assert.equal(label('笔3·积').alpha,1);
    assert.equal(label('笔3·积').ink,colors.up);
    assert.equal(label('笔7·双').ink,colors.bg,'选择历史笔时最新确认仍然是实底');
    assert.ok(label('笔5·DIF').alpha<1);
    r.segments=[];
    const groups=()=>ChanOverlay.signalGroups(r).get(r.signals[0]);
    assert.equal(groups().length,4);
    r.pens[5].start={i:22}; // 截断连续笔，未成段时两组也各保留最新的一条。
    assert.equal(groups().length,2);
  },
  joint() {
    const v=sample(51,true), {signals}=v.result;
    const {arcs,hits,signalHits,labels}=paint(v);
    assert.equal(arcs.length,4);
    assert.ok(arcs.every(a=>a.alpha===1),'跨段各自突出，不只突出整张图最后一条');
    assert.equal(arcs.filter(a=>a.ink===colors.up && a.b<0).length,2);
    assert.equal(arcs.filter(a=>a.ink===colors.down && a.a>0).length,2);
    assert.ok(labels.some(o=>o.text==='笔9·积') && labels.some(o=>o.text==='段3·双'));
    for (const h of signalHits) assert.equal(pick(hits,h).item,h.item);
    assert.equal(signalHits.filter(h=>h.box).length,signals.length);
    const edge=P.x(37)+24;
    const beside=paint(v,{panelRect:[edge,15,640,310]}).signalHits.filter(h=>h.item.current.end.i===37 && h.box);
    assert.equal(beside.length,2);
    assert.ok(beside.every(h=>h.x2<edge),'同点双签一起避开面板');
    const selected=signals.at(-1);
    assert.equal(ChanOverlay.signalGroups(v.result).has(selected),false);
    const opts={focus:{kind:'signal',item:selected},macd:pane};
    const {drawn}=paint(v,opts);
    const bands=drawn.filter(o=>o.y===pane.top);
    assert.deepEqual(bands.map(o=>o.fill),['#9870dd',v.line.color]);
    assert.deepEqual(drawn.filter(o=>o.r===6.5).map(o=>o.dash),[[2,3],[]]);
    assert.deepEqual(drawn.filter(o=>o.r && o.y>pane.top).map(o=>o.y),
      [pane.y(selected.referenceDif),pane.y(selected.dif)]);
    const bars=drawn.filter(o=>o.y===pane.y(0) && o.x===o.x2);
    assert.ok(bars.length && bars.every(o=>o.y2<o.y));
    v.line.show.signals=false;
    assert.ok(paint(v,opts).drawn.every(o=>o.y!==pane.top && o.r!==6.5 && o.r!==13));
  },
  narrow() {
    const v=sample(38), focus={kind:'signal',item:v.result.signals[0]};
    const narrow={...P,grid:{...P.grid,right:175},x:i=>i*3+5};
    const occupied=[[0,10,175,55]], opts={focus,occupied,selected:true,macd:pane};
    const {arcs,signalHits,hits}=paint(v,opts,narrow);
    assert.equal(arcs.length,4);
    assert.equal(arcs[0].alpha,1);
    assert.ok(arcs[1].alpha<1);
    assert.ok(signalHits.filter(h=>h.box).every(h=>h.x>=0 && h.x2<=175 && h.y>=55));
    for (const h of signalHits) assert.equal(pick(hits,h).item,h.item);
    const full=[[0,10,175,320]];
    const blocked=paint(v,{occupied:full},narrow);
    assert.ok(blocked.signalHits.every(h=>!h.box));
    assert.equal(blocked.signalHits.length,4);
    for (const h of blocked.signalHits) assert.equal(pick(blocked.hits,h).item,h.item);
    const shared=[];
    paint(v,{occupied:shared});
    assert.equal(paint(v,{occupied:shared,reserved:0,selected:true}).signalHits.filter(h=>h.box).length,4);
    const edge=paint(v,{},{...P,y:p=>344-15*p});
    assert.ok(edge.arcs.at(-1).x>P.x(37)+12,'最高价贴边时让出价格和端点圈');
    assert.ok(edge.labels.some(o=>o.text==='笔9·预'),'侧面充足时保留完整编号和类型');
    const prices=v.bars.slice();
    prices[36]={...prices[36],high:24};
    const frozen=paint({...v,chartBars:prices});
    assert.ok(frozen.signalHits.filter(h=>h.box).every(h=>h.x>P.x(36) || h.x2<P.x(36) ||
      h.y2<P.y(24) || h.y>P.y(prices[36].low)),'标签避开冻结后更新的主图蜡烛');
  },
  handle() {
    const v=sample(), edge={...P,x:i=>(i-1)*12,y:()=>319};
    let defer;
    const {hits,drawn}=paint(v,{edit:true,selected:true,deferHandle:f=>{defer=f;}},edge);
    const start=hits.find(h=>h.kind==='start' && !h.box);
    assert.deepEqual([start.x,start.y],[7,313]);
    assert.ok(!drawn.some(o=>o.r===5));
    assert.ok(hits.filter(h=>h.box && h.bias<0).every(h=>h.x>=14 || h.y2<=306));
    defer();
    assert.equal(drawn.at(-1).r,5);
    assert.equal(drawn.at(-1).ink,v.line.color);
    const other={kind:'pen',x:10,y:310,x2:14,y2:310,bias:0};
    assert.equal(ChanOverlay.hit([...hits,other],10,310,6).kind,'start');
    const toolbar=paint(v,{edit:true,selected:true,handleLeft:55},edge);
    assert.equal(toolbar.hits.find(h=>h.selectedStart).x,62);
    assert.ok(!paint(v,{edit:true,selected:true},{...P,x:i=>P.x(i)-100}).hits.some(h=>h.kind==='start'));
    const frozen={...v,map:i=>i-2};
    assert.ok(!paint(frozen,{edit:true,selected:true},{...P,x:i=>i*2}).hits.some(h=>h.kind==='start'));
  },
  boxes() {
    const v=sample(51,true), c=v.result.centers[0], z=v.result.overlaps[0];
    v.line.show.overlaps=true;
    const own=v.line.boxes={[ChanLines.boxKey(v,c)]:{color:'#123abc'},[ChanLines.boxKey(v,z)]:{color:'#654def'}};
    assert.deepEqual(paint(v).drawn.filter(o=>o.box).map(o=>o.box),['#654def','#123abc']);
    own[ChanLines.boxKey(v,z)].hidden=true;
    assert.ok(!paint(v,{focus:{kind:'overlap',item:z}}).hits.some(h=>h.item===z));
    v.line.levels=[1];
    const hidden=paint(v);
    assert.ok(!hidden.drawn.some(o=>o.box));
    assert.ok(!hidden.hits.some(h=>h.item===c || h.item===z));
    assert.equal(ChanOverlay.levelColor(4),'#2bbdd4');
  },
  centerEvidence() {
    for (const mirror of [false,true]) {
      const v=centerPath([10,16,12,20,17,21,18,22],mirror);
      const [a,b]=v.result.centers,detail=panel(v);
      const tip=ChanTooltip.format([v],43,{plain:true,blind:true});
      assert.match(detail,/核心 ZD–ZG .*外围 DD–GG/);
      assert.match(detail,/第三构件兼离开段/);
      assert.ok(detail.includes('终点 '+(mirror?10:20)+' · '+v.bars[50].date));
      assert.ok(detail.includes('离开确认于 '+v.bars[62].date));
      assert.ok(detail.includes('中枢确认于 '+v.bars[50].date));
      assert.match(detail,/笔 10　回试段/);
      assert.match(panel(v,b),/待下级走势成组/);
      assert.ok(!a.penRelations.some(p=>p.number===10),'展示回试不能改变原枢成员');
      assert.match(tip,/笔11 回试段[\s\S]*有效离开 · 第63根[\s\S]*笔11 构成段/);
      assert.match(tip,mirror?/高点 13 < 下沿 14/:/低点 17 > 上沿 16/);
      assert.doesNotMatch(tip,/2026-/);
      const touch=centerPath([10,16,12,20,16,18],mirror);
      const text=ChanTooltip.format([touch],43,{plain:true});
      assert.match(text,mirror?/高点 14 = 下沿 14 · 回到中枢/:/低点 16 = 上沿 16 · 回到中枢/);
      assert.match(panel(touch),/延伸中[\s\S]*逐次延伸确认时间/);
    }
    const near=centerPath([10,16,12,20,16.0000001,18]);
    assert.match(ChanTooltip.format([near],43,{plain:true}),/低点 16\.0000001 > 上沿 16/);
    const v=centerPath([10,16,10,16,10,16,10,16,10,21,16]);
    assert.match(panel(v),/9（暂列）[\s\S]*回试段10[\s\S]*待确认/);
    assert.match(panel(v,v.result.centers[1]),/候选[\s\S]*下级突破待回试确认/);
    assert.ok(paint(v).labels.some(o=>o.text.includes('候选待回试')));
    const tip=ChanTooltip.format([v],40,{plain:true});
    assert.match(tip,/上1级中枢 1 · 候选[\s\S]*暂不升级/);
  },
  centerDiff() {
    const {bars}=sample(51,true);
    const old={...line,rule:'old'};
    const edit=predicate=>bars.map((b,i)=>predicate(i)?{...bars[i-1],date:b.date}:b);
    const both=ChanLines.view(line,bars,'1d',false,true);
    assert.equal(both.diff.centers.here.length+both.diff.centers.there.length,0);
    assert.ok(paint(both).drawn.find(o=>o.box).alpha<1);
    // 只减少第10笔的独立柱数。核心相同，当前规则尚未确认、另一规则已确认。
    const changed=ChanLines.view(old,edit(i=>i===39),'1d',false,true);
    assert.deepEqual(changed.diff.centers.here.map(z=>z.state),['forming']);
    assert.deepEqual(changed.diff.centers.there.map(z=>z.state),['pendingRetest']);
    assert.match(panel(changed),/中枢差异依据[\s\S]*老笔 · 基础中枢 1 · 候选[\s\S]*新笔 · 基础中枢 1 · 待回试/);
    const rows=edit(i=>i%4===3);
    const v=ChanLines.view(old,rows,'1d',false,true);
    const other=ChanLines.view(line,rows,'1d');
    const key=ChanLines.boxKey(other,other.result.centers[0]);
    const {hits,drawn}=paint(v);
    assert.equal(v.result.centers.length,0);
    assert.deepEqual(drawn.filter(o=>o.box).map(o=>[o.box,o.dash]),[['#c856a5',[5,4]]]);
    assert.ok(!hits.some(h=>h.kind==='center'),'另一规则不产生可选中枢');
    const tip=()=>ChanTooltip.format([v],20,{plain:true});
    assert.match(tip(),/对照新笔 · 基础中枢 1 · 已确认[\s\S]*11 – 16/);
    for (const settings of [{boxes:{[key]:{hidden:true}}},{levels:[1]},{show:{...old.show,centers:false}}]) {
      v.line={...old,...settings};
      assert.ok(!paint(v).drawn.some(o=>o.box));
      assert.doesNotMatch(tip(),/基础中枢/);
      assert.doesNotMatch(panel(v),/中枢差异依据/);
    }
    assert.deepEqual(v.result,ChanLines.view(old,rows,'1d').result,'对照不写入主线分析');
  },
  selectedCenterDiff() {
    const {bars}=sample(51,true);
    const rows=bars.map((b,i)=>i===39?{...bars[i-1],date:b.date}:b);
    const v=ChanLines.view(line,rows,'1d',false,true);
    const [main]=v.diff.centers.here,[other]=v.diff.centers.there;
    assert.deepEqual([main.state,other.state],['pendingRetest','forming']);
    const {drawn,hits}=paint(v,{focus:{kind:'center',item:main}});
    const [pink,selected]=drawn.filter(o=>o.box);
    assert.deepEqual(pink.rect,selected.rect,'同一价位和时间应保持相同的投影');
    assert.deepEqual([pink.box,pink.dash,selected.dash],['#c856a5',[5,4],[]]);
    assert.ok(pink.width>=selected.width+2,'选中实线两侧各保留至少 1px 的对照虚线');
    assert.ok(hits.some(h=>h.item===main) && !hits.some(h=>h.item===other));
    const key=ChanLines.boxKey(v,main);
    v.line={...line,boxes:{[key]:{hidden:true}}};
    const visible=paint(v,{focus:{kind:'center',item:main}}).drawn.filter(o=>o.box);
    assert.deepEqual(visible.map(o=>[o.box,o.width]),[['#c856a5',3]],'隐藏主框后对照线恢复常规宽度');
  },
  alternateOnlyLevels() {
    const {bars}=sample(51,true);
    const rows=bars.map((b,i)=>i%4===3?{...bars[i-1],date:b.date}:b);
    const old={...line,rule:'old'};
    const v=ChanLines.view(old,rows,'1d',false,true);
    assert.equal(v.result.centers.length,0);
    assert.deepEqual(v.diff.centers.there.map(z=>z.level),[1]);
    assert.match(panel(v),/data-act="level-1" aria-pressed="true">基础中枢/);
    v.line=ChanLines.effective(old,{'level-1':false});
    assert.match(panel(v,null,true),/data-act="level-1" aria-pressed="false">基础中枢/);
    assert.ok(!paint(v).drawn.some(o=>o.box));
    v.line=ChanLines.effective(v.line,{'level-1':true});
    assert.ok(paint(v).drawn.some(o=>o.box==='#c856a5'));
    assert.doesNotMatch(panel(ChanLines.view(old,rows,'1d')),/data-act="level-1"/);
  },
  compactCenters() {
    for (const signals of [true,false]) {
      const v=sample(51,true);
      v.line=ChanLines.effective(v.line,{signals});
      assert.equal(ChanTooltip.format([v],34,{plain:true,maxLines:0}),'');
      for (const maxLines of [1,4,10,20]) {
        const tip=ChanTooltip.format([v,v,v,v],34,{plain:true,blind:true,maxLines});
        assert.ok(tip.split('\n').length<=maxLines);
        assert.doesNotMatch(tip,/2026-/);
        if (maxLines>=4) assert.match(tip,/基础中枢 1[\s\S]*中枢确认  第51根/);
      }
    }
  }
};
module.exports=name=>cases[name]();
