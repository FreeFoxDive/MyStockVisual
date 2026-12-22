/* 缠论笔的只读 MACD 对照。只消费当前帧的最终比较对，不创建椭圆、不产生交易信号。 */
(function(root) {
  'use strict';
  const node=typeof module!=='undefined';
  const {sumSide}=node?require('./macd-ellipses.js'):root.MacdEllipses;
  const finite=Number.isFinite;
  const labels={ready:'已收完',open:'延续中',left:'左侧截断',frozen:'冻结未收完',
    pending:'MACD 待更新',missing:'数据不足',shared:'共享柱群',empty:'无同向柱',
    unconfirmed:'笔待确认',noRef:'无参照'};
  const frames=new WeakMap();

  // 同一份已分析的结构在切换中枢时可复用笔极值。最终的参照与上标始终按本次输入决定。
  function frame(v) {
    const {result:r,bars}=v, last=bars.at(-1);
    let f=frames.get(r);
    if (!f || f.bars!==bars || f.n!==bars.length || f.frozen!==!!v.frozen ||
        f.closed!==r.closed || f.pending!==last?.macd_pending ||
        f.hist!==last?.macd_hist || f.dif!==last?.macd_dif) {
      f={r,bars,n:bars.length,closed:r.closed,frozen:!!v.frozen,pending:last?.macd_pending,
        hist:last?.macd_hist,dif:last?.macd_dif,peaks:new Map(),details:new Map()};
      frames.set(r,f);
    }
    return f;
  }

  // 主图只计算已露出信号的笔内极值，无需搜索完整柱群。DIF 沿整笔取方向极值，
  // 不限柱色，下笔保留谷值原符号。没有同色柱和缺数都不能把柱峰当作 0。
  function peaks(f,pen) {
    if (f.peaks.has(pen)) return f.peaks.get(pen);
    const d=pen.dir;
    let histPeak=null,difPeak=null,count=0,problem='',missingDif=false;
    for (let i=pen.start.i;i<=pen.end.i;i++) {
      const b=f.bars[i];
      if (b?.macd_pending) problem='pending';
      if (!b || b.incomplete || b.macd_pending || !finite(b.macd_hist)) problem ||= 'missing';
      else if (d*b.macd_hist>0) {
        count++;
        histPeak=Math.max(histPeak??0,d*b.macd_hist);
      }
      if (!b || b.incomplete || b.macd_pending || !finite(b.macd_dif)) missingDif=true;
      else if (difPeak===null || (b.macd_dif-difPeak)*d>0) difPeak=b.macd_dif;
    }
    const result={histPeak:problem?null:histPeak,difPeak:missingDif?null:difPeak,
      count:problem?null:count,problem};
    f.peaks.set(pen,result);
    return result;
  }

  function eligible(m) {
    const {current:c,reference:a}=m;
    return c?.confirmed && a?.confirmed && c.dir===a.dir && (c.end.p-a.end.p)*c.dir>0;
  }
  const weakerPeak=(a,b,d)=>finite(a)&&finite(b)?(b-a)*d<0:null;
  function marks(a,b,d) {
    return {difPeak:weakerPeak(a.difPeak,b.difPeak,d),histPeak:weakerPeak(a.histPeak,b.histPeak,1)};
  }
  const plus=w=>'⁺'.repeat(Number(!!w.difPeak)+Number(!!w.histPeak));
  function suffix(v,s) {
    if (!v?.result || !v.bars || s?.unit!=='pen' || !s.confirmed || !eligible(s) ||
        !['area','dif','double'].includes(s.kind)) return '';
    const f=frame(v);
    return plus(marks(peaks(f,s.reference),peaks(f,s.current),s.current.dir));
  }

  // 一次扫描当前折线可见的柱子。左界与五列冻结快照相同，不能从预热历史、
  // 图表原始全量或回放未来借用分界。断点两侧各自判断，缺口本身不是零柱。
  function indexWaves(f) {
    const {r,bars}=f, from=Math.max(0,(r.start??0)-2);
    const closed=r.closed??bars.length-1-Number(!!r.forming);
    const breaks=new Set(),skip=new Set(),groups=[], hits=new Map();
    for (const g of r.gaps||[]) (g.skip?skip:breaks).add(g.at);
    const broken=i=>breaks.has(i)||bars[i]?.gapBefore;
    const problem=i=>bars[i]?.macd_pending?'pending':
      skip.has(i)||bars[i]?.incomplete||!finite(bars[i]?.macd_hist)?'missing':'';
    let wave=null;
    for (let i=from;i<bars.length;i++) {
      const dir=problem(i)?0:Math.sign(bars[i].macd_hist);
      if (!dir) { wave=null; continue; }
      if (wave?.dir!==dir || broken(i)) {
        wave={dir,first:i,last:i,peak:0,owners:[]};
        groups.push(wave);
      }
      wave.last=i;
      wave.peak=Math.max(wave.peak,dir*bars[i].macd_hist);
    }
    const open=f.frozen?'frozen':'open';
    for (const w of groups) {
      const l=w.first, b=w.last+1;
      const left=l===from?'left':broken(l)?'missing':problem(l-1);
      const right=b>=bars.length?open:broken(b)?'missing':problem(b)||
        (b>closed || bars[b].partial?open:'');
      w.state=left||right||'ready';
      w.boundary=right?null:b;
      w.area=sumSide(bars,l,w.last,w.dir).sum;
    }
    // 检查所有同向笔，含第三笔和当前候选笔。一个群可以跨数笔，中间的反向笔不认领它。
    let first=0;
    for (const pen of r.pens) {
      const list=[];
      while (first<groups.length && groups[first].last<pen.start.i) first++;
      for (let j=first;j<groups.length && groups[j].first<=pen.end.i;j++) {
        const w=groups[j];
        if (w.dir!==pen.dir) continue;
        w.owners.push(pen.number);
        list.push(w);
      }
      hits.set(pen,list);
    }
    return hits;
  }

  function details(f,pen,area,dif) {
    if (f.details.has(pen)) return f.details.get(pen);
    const {bars}=f, d=pen.dir, start=pen.start.i, end=pen.end.i;
    const {histPeak,difPeak,count,problem}=peaks(f,pen);
    f.hits ||= indexWaves(f);
    const waves=(f.hits.get(pen)||[]).map(w=>({...w,
      insideArea:sumSide(bars,Math.max(start,w.first),Math.min(end,w.last),d).sum}));
    const sharedWith=[...new Set(waves.flatMap(w=>w.owners).filter(n=>n!==pen.number))];
    const state=problem || (!waves.length?'empty':
      ['pending','missing','left'].find(k=>waves.some(w=>w.state===k)) ||
      (sharedWith.length?'shared':waves.at(-1).state));
    const ready=state==='ready', observed=ready||state==='open'||state==='frozen';
    const last=waves.at(-1)?.last;
    // 所有相交群之间的反向柱和零柱对求和贡献为零。多片一次求和可保留手画圈精度。
    const observedArea=observed?sumSide(bars,waves[0].first,last,d).sum:null;
    const fullArea=ready?observedArea:null;
    const tailArea=ready?sumSide(bars,end+1,last,d).sum:null;
    const result={pen,span:end-start,count,area,dif,difPeak,histPeak,waves,state,
      status:labels[state],observedArea,fullArea,tailArea,tailShare:fullArea>0?tailArea/fullArea:null,
      closedAt:ready?waves.at(-1).boundary:null,sharedWith};
    f.details.set(pen,result);
    return result;
  }

  function compare(v,m) {
    if (!v?.result?.pens || !v.bars || !m?.current || (m.unit && m.unit!=='pen')) return null;
    const {current:c,reference:a}=m;
    if (v.result.pens[c.number-1]!==c || (a && v.result.pens[a.number-1]!==a)) return null;
    const f=frame(v);
    const current=details(f,c,m.area,m.dif);
    const reference=a?details(f,a,m.referenceArea,m.referenceDif):null;
    // 主判直接跟随既有信号，避免在展示层重写面积阈值或预估规则。
    const signal=m.unit?m:v.result.signals.find(s=>s.unit==='pen' && s.current===c);
    const kind=signal?.kind;
    const weaker=eligible(m)?{
      area:finite(m.area)&&m.referenceArea>0?kind==='area'||kind==='double':null,
      dif:finite(m.dif)&&finite(m.referenceDif)?kind==='dif'||kind==='double':null,
      ...marks(reference,current,c.dir)
    }:{area:null,dif:null,difPeak:null,histPeak:null};
    const state=!reference?'noRef':reference.state!=='ready'?reference.state:
      current.state!=='ready'?current.state:!c.confirmed||!a.confirmed?'unconfirmed':'ready';
    return {reference,current,weaker,suffix:(weaker.area||weaker.dif)?plus(weaker):'',
      comparable:state==='ready',state,status:labels[state],
      closedAt:state==='ready'?Math.max(reference.closedAt,current.closedAt):null};
  }

  const api={compare,suffix};
  if (node) module.exports=api;
  else root.ChanMacdEvidence=api;
})(globalThis);
