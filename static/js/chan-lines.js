/* 缠论线与行情之间的边界。冻结的是分析输入，不依赖可变的图表下标。 */
(function (root) {
  'use strict';
  const replay=typeof module!=='undefined' ? require('./review-replay.js') : root.ReviewReplay;
  const layers = {merged:false, fractals:false, pens:true, segments:true, centers:true,
    overlaps:false, signals:true, turns:false, numbers:true, dim:true};
  const colors = ['#109bba','#9870dd','#dc8230','#168c77','#d25996'];
  function settings(line) {
    const show = {...layers};
    for (const key in show) if (typeof line.show?.[key] === 'boolean') show[key] = line.show[key];
    return {start:line.start, rule:line.rule==='old'?'old':'new', show,
      levels:(Array.isArray(line.levels)?line.levels:[]).filter(n=>Number.isInteger(n)&&n>0),
      ...(line.boxes ? {boxes:structuredClone(line.boxes)} : {}),
      width:line.width===2?2:1, color:/^#[0-9a-f]{6}$/i.test(line.color)?line.color:colors[0]};
  }
  function create(id, start, adjust, number) {
    return {id, adjust, ...settings({start,color:colors[number%colors.length]}), version:2};
  }
  // 旧线本来的 show/levels/color/width 是底稿，不能把某次全局渲染结果写回底稿。
  // level-N 表示显示第 N 级，原始 levels 列的则是隐藏级别。
  function styleValue(line,key) {
    if (key==='color'||key==='width') return line[key];
    if (key.startsWith('level-')) return !line.levels.includes(Number(key.slice(6)));
    return line.show[key];
  }
  function applyStyle(line,values) {
    const changed={...line,show:{...line.show}}, hidden=new Set(line.levels);
    for (const [key,value] of Object.entries(values)) {
      if (key==='width' && (value===1||value===2)) changed.width=value;
      else if (key==='color' && typeof value==='string' && /^#[0-9a-f]{6}$/i.test(value)) changed.color=value;
      else if (typeof value!=='boolean') continue;
      else if (/^level-[1-9][0-9]?$/.test(key)) {
        const level=Number(key.slice(6));
        if (value) hidden.delete(level); else hidden.add(level);
      } else if (Object.hasOwn(layers,key)) changed.show[key]=value;
    }
    changed.levels=[...hidden].sort((a,b)=>a-b);
    return changed;
  }
  const defaults=settings({});
  function effective(line,preferences) {
    return applyStyle(line,{...preferences,...line.overrides});
  }
  function follow(line,key) {
    // 在全局从未写过某字段时，主动恢复跟随也要清掉该项旧外观。
    if (key==null) return {...line,...settings({start:line.start,rule:line.rule}),overrides:{}};
    const overrides={...line.overrides};
    delete overrides[key];
    return {...applyStyle(line,{[key]:styleValue(defaults,key)}),overrides};
  }
  function slot(date, period) {
    return root.Drawings.periodBucket(date,period) ?? date;
  }
  // 编号会被新结构复用，右沿也会随候选确认和延伸移动。只认最初三个构件的起始槽。
  // 高级中枢的构件是递归得到的走势，原始位置保存在 basis 中。
  function boxKey(v,z) {
    const units=z.level?v.result.segments:v.result.pens;
    const starts=z.level>1 ? z.basis.map(b=>b.from) : z.formingUnits.map(n=>units[n-1].start.i);
    return [v.line.rule,z.level,...starts.map(i=>slot(v.bars[i].date,v.period))].join('|');
  }
  function boxStyle(v,z) {
    // 对照框沿用另一笔规则的构件和逐框开关，图层与级别则取当前线最终生效的设置。
    const {line}=v, own=line.boxes?.[v.diff?.centers?.keys?.get(z) ?? boxKey(v,z)];
    const enabled=z.level ? line.show.centers && !line.levels.includes(z.level) : line.show.overlaps;
    return {hidden:!enabled || !!line.hidden || own?.hidden===true, color:own?.color};
  }
  function lowerBound(bars, date, period) {
    const key = slot(date,period);
    let lo=0, hi=bars.length;
    while (lo<hi) {
      const mid=(lo+hi)>>>1;
      if (slot(bars[mid].date,period)<key) lo=mid+1;
      else hi=mid;
    }
    return lo;
  }
  function indexOf(bars, date, period) {
    const i=lowerBound(bars,date,period);
    return i<bars.length && slot(bars[i].date,period)===slot(date,period) ? i : -1;
  }
  // 单点表示冻结时已有但不完整的柱；双点表示两根实际柱之间的开区间。
  // 只存断点时间，不依赖截取当天是否已补齐或首包预读到哪里。
  function frozenGaps(snap,view) {
    // 旧快照不带断点时，使用恢复该线时重新检查的结果，行号仍以快照开头为准。
    if (!snap) return [];
    const gaps=snap.gaps ?? view?.result.gaps?.map(g=>[g.at,g.skip]) ?? [];
    return gaps.map(([i,skip])=>skip?[snap.rows[i][0]]:[snap.rows[i-1][0],snap.rows[i][0]]);
  }
  // 连续分钟柱通常恰好相隔一个周期。跨休市、半日市和短尾桶只保存原来相邻的两个槽。
  function regularStep(left,right,step) {
    const minute=t=>Number(t.slice(11,13))*60+Number(t.slice(14,16));
    return left.slice(0,10)===right.slice(0,10) && minute(right)-minute(left)===step;
  }
  function frozenJoins(snap,period,view) {
    if (!period.endsWith('m') || (!snap.gaps && !view)) return;
    const step=parseInt(period,10), joins=[], {rows}=snap;
    const gaps=new Set(snap.gaps?.map(([i])=>i) ?? view.result.gaps.map(g=>g.at));
    for (let i=1;i<rows.length;i++) {
      const a=rows[i-1][0], b=rows[i][0];
      if (!gaps.has(i) && !regularStep(a,b,step)) joins.push([a,b]);
    }
    return joins;
  }
  function frozenMinuteGap(joins,period) {
    const linked=new Map(joins), step=parseInt(period,10);
    return (a,b)=>!regularStep(a.date,b.date,step) && linked.get(a.date)!==b.date;
  }
  // 对此次已揭示的行情重新定位。缺口尚未补齐时 [i,i) 仅在右侧断开，保留实际柱。
  function missingRanges(source,bars,period,view) {
    const gaps=Array.isArray(source)?source:frozenGaps(source,view);
    const ranges=[];
    for (const [left,right] of gaps) {
      const i=lowerBound(bars,left,period);
      if (i===bars.length) break;
      const after=i+Number(slot(bars[i].date,period)===slot(left,period));
      const [a,b]=right ? [after,lowerBound(bars,right,period)] : [i,after];
      if (a<bars.length && (a<b || a>0)) ranges.push([a,b]);
    }
    return ranges;
  }
  function snapshot(view) {
    const {bars,result,period}=view, from=Math.max(0,result.start-2);
    // 保存已判定的断点，无需在每根分钟柱上重复保存时段和起止标签。
    // 空数组表示当时已检查且连续。旧快照没有该字段，恢复时按当前日历检查。
    const gaps=result.gaps?.map(g=>[g.at-from,g.skip]) || [];
    // rows 的日期是周期键。另存未完成柱的实际截止时刻，保留旧版五列和跨桶预判。
    const through=[];
    if (period?.endsWith('m')) for (let i=result.closed+1;i<bars.length;i++) {
      if (bars[i].through) through.push([i-from,bars[i].through]);
    }
    return {forming:result.forming, partialCount:bars.length-1-result.closed,
      ...(gaps.length || period?.endsWith('m')?{gaps}:{}),
      ...(through.length?{through}:{}),
      ...(bars.at(-1)?.macd_pending?{macdPending:true}:{}),
      rows:bars.slice(from).map(b=>[b.date,b.high,b.low,b.macd_hist,b.macd_dif])};
  }
  function restore(snap) {
    if (!Array.isArray(snap?.rows)) return [];
    const bars=snap.rows.filter(r=>Array.isArray(r)&&typeof r[0]==='string'&&Number.isFinite(r[1])&&Number.isFinite(r[2]))
      .map(([date,high,low,macd_hist,macd_dif],i)=>({date,high,low,macd_hist,macd_dif,
        partial:i>=snap.rows.length-snap.partialCount}));
    if (Array.isArray(snap.gaps) && bars.length===snap.rows.length) {
      // 起点左移补入更早的行情时，首行与新前驱之间的连续性需重新判断。
      for (let i=1;i<bars.length;i++) bars[i].gapBefore=false;
      for (const [i,skip] of snap.gaps) bars[i][skip?'incomplete':'gapBefore']=true;
    }
    if (Array.isArray(snap.through) && bars.length===snap.rows.length) {
      for (const [i,time] of snap.through) if (bars[i]?.partial) bars[i].through=time;
    }
    if (bars.length && snap.macdPending) bars.at(-1).macd_pending=true;
    return bars;
  }
  function cutoff(snap) {
    const mark=snap?.through?.at(-1);
    return mark && mark[0]===snap.rows.length-1 ? mark[1] : '';
  }
  // 订阅重启前只有旧的原生行情。按实际截止时间续接已保存的预判尾部，
  // 绝不把 10:05 这样的周期标签当成 10:05 已有成交，也不覆盖已经校准的柱。
  function resume(live,snap,calendar) {
    const last=live.bars.at(-1);
    if (!last || calendar.segment_window || !calendar.period.endsWith('m') ||
        cutoff(snap)<=live.through) return live;
    const saved=restore(snap).slice(-snap.partialCount);
    if (!saved.at(-1)?.through || saved.at(-1).date<last.date) return live;
    const same=saved.find(b=>b.date===last.date);
    const replace=live.forming && same?.through>live.through;
    const extra=saved.filter(b=>b.date>last.date || (replace && b===same));
    // 只能替换末柱或向右接续连续的交易槽，不能跨缺口拼接两次行情。
    if (!extra.length || (live.forming && !replace && !live.preview)) return live;
    const gap=replay.minuteGap(calendar.period,calendar);
    let previous=live.bars.at(replace?-2:-1);
    for (const bar of extra) {
      if (!bar.partial || !bar.through || bar.incomplete || bar.gapBefore ||
          (previous && gap(previous,bar))) return live;
      previous=bar;
    }
    const preview=extra.at(-1), through=preview.through;
    const prefix=replace ? live.bars.slice(0,-1) : live.bars;
    return {...live,bars:prefix.concat(extra),
      nativeBars:live.nativeBars || live.bars,forming:true,through,preview,status:'pending',
      message:'等待行情更新 · 截至 '+through};
  }
  // 旧快照在切换周期、左侧扩展和周/月柱改标后仍以实际交易时间投影。
  function align(source, chart, period, calendar={}) {
    if (chart===source) return i=>i;
    let offset=0;
    const map=new Map(chart.map((b,i)=>[slot(b.date,period),i]));
    const ids=source.map(b=>map.get(slot(b.date,period)));
    const first=ids.findIndex(i=>i!=null);
    if (first<0) return ()=>NaN;
    offset=ids[first]-first;
    // 显隐、重载或等待下一帧时，正式行情可能还没有冻结时的预判柱。
    // 仅从已对齐的图表末柱向右接续未完成的连续交易槽，不推测历史缺口。
    if (period.endsWith('m') && !calendar.segment_window && ids.at(-1)==null) {
      const tail=ids.lastIndexOf(chart.length-1);
      if (tail>=0) {
        const isGap=replay.minuteGap(period,calendar);
        for (let i=tail+1;i<source.length;i++) {
          const b=source[i];
          if (!b.partial || b.incomplete || (b.gapBefore ?? isGap(source[i-1],b))) break;
          ids[i]=ids[i-1]+1;
        }
      }
    }
    return i=>ids[i] ?? (i<first ? offset+i : NaN);
  }
  const analyzers=new WeakMap();
  function centerDiff(v,other) {
    const alternate={...v,line:{...v.line,rule:other.rule},result:other};
    const keys=new Map(other.centers.map(z=>[z,boxKey(alternate,z)]));
    // 两套规则共用同一批 K 线。对齐构件起点后比较价格、状态和证据，避免仅改编号就算成新枢。
    const signature=(source,z)=>JSON.stringify([
      boxKey(source,z),z.to,z.low,z.high,z.outerLow,z.outerHigh,z.state,z.confirmed,z.confirmedAt,
      z.entry!=null,z.extensionAt,z.breakoutAt,z.breakoutDir,z.breakoutPrice,z.retest!=null,z.retestPrice,z.retestAt,
      z.exitAt,z.expansionAt,z.expansionPending,z.basis,z.pendingReason
    ]);
    const here=new Map(v.result.centers.map(z=>[signature(v,z),z]));
    const there=[];
    const aligned={...v,result:other};
    for (const z of other.centers) if (!here.delete(signature(aligned,z))) there.push(z);
    return {here:[...here.values()],there,keys,rule:other.rule};
  }
  function view(line, bars, period, forming, compare=false, calendar, joins) {
    const start=indexOf(bars,line.start,period);
    if (start<0) return null;
    if (!analyzers.has(line)) analyzers.set(line,root.ChanAnalysis.createAnalyzer());
    const isGap=joins ? frozenMinuteGap(joins,period) : replay.minuteGap(period,calendar);
    const calculate=rule=>(rule===line.rule?analyzers.get(line):root.ChanAnalysis.analyze)(bars,{start,rule,forming:!!forming,isGap});
    const result=calculate(line.rule);
    const v={line,bars,result,period};
    if (compare) {
      const other=calculate(line.rule==='old'?'new':'old');
      const key=u=>[u.start.i,u.start.p,u.end.i,u.end.p,+u.confirmed].join(':');
      v.diff={centers:centerDiff(v,other)};
      for (const type of ['pens','segments']) {
        const a=new Set(result[type].map(key)), b=new Set(other[type].map(key));
        v.diff[type]={here:result[type].filter(u=>!b.has(key(u))),there:other[type].filter(u=>!a.has(key(u)))};
      }
    }
    return v;
  }
  // 与原分析的顺序一致，每个连续区间先列笔，再列各级线段。避免手画框改变面板默认定位。
  function replacePenSignals(base,pens) {
    const higher=base.signals.filter(s=>s.unit!=='pen');
    if (!base.gaps?.length || !higher.length) return pens.concat(higher);
    const signals=[];
    let p=0,h=0;
    for (const {at} of base.gaps) {
      while (p<pens.length && pens[p].current.end.i<at) signals.push(pens[p++]);
      while (h<higher.length && higher[h].current.end.i<at) signals.push(higher[h++]);
    }
    return signals.concat(pens.slice(p),higher.slice(h));
  }
  function chartPivotClock(v,map) {
    const chart=v.chartBars || v.bars;
    if (chart===v.bars) return rect=>({at:Math.min(chart.length-1,Math.ceil(rect.right))});
    // 冻结的预判柱可能超出原生图，或在原生图上已变为收盘柱。只在已对齐的槽上沿用冻结时间。
    const frozen=new Map();
    let end=chart.length-1;
    for (let at=v.result.closed+1;at<v.bars.length;at++) {
      const time=v.bars[at].through, i=map(at);
      if (!time || !Number.isFinite(i)) continue;
      frozen.set(i,{at,time});
      end=Math.max(end,i);
    }
    return rect=>{
      const i=Math.min(end,Math.ceil(rect.right));
      if (frozen.has(i)) return frozen.get(i);
      // 右端晚于冻结终点仍按原生图计时，不把新行情加入旧线。
      const b=chart[i];
      if (!b) return {at:-1};
      return {at:lowerBound(v.bars,b.date,v.period),time:b.through || b.date};
    };
  }
  function comparePens(base,centers,bars,members) {
    const comparisons=[];
    const signals=root.ChanAnalysis.divergences(base.pens,'pen',centers,bars,1,comparisons,members);
    return {...base,comparisons,signals:replacePenSignals(base,signals)};
  }
  // 每次从完整结构重算，保留隐藏框供面板恢复。显隐和手画框都不能写进分析缓存或冻结快照。
  function applyPivots(v, regions) {
    const base=v.automatic || v.result;
    v.result=base;
    v.automatic=null;
    v.pivotPens=null;
    if (!base.pens.length) return;
    // 仅已确认基础中枢影响笔。先求可见自动框的参照，避免把隐藏引起的变化误标为跳过手动画框。
    const centers=base.centers.filter(z=>z.level!==1 || !z.confirmed || !boxStyle(v,z).hidden);
    if (centers.length!==base.centers.length) {
      v.automatic=base;
      v.result=comparePens(base,centers,v.bars);
    }
    if (!regions?.length) return;
    const map=v.map || (i=>i), members=new Map(), groups=new Map();
    const pivotAt=v.pivotAt || chartPivotClock(v,map);
    const pivots=regions.map(rect=>({rect,known:pivotAt(rect)}));
    for (const pen of base.pens) {
      const a=map(pen.start.i), b=map(pen.end.i);
      if (!Number.isFinite(a) || !Number.isFinite(b) || b<=a) continue;
      for (const {rect,known} of pivots) {
        if (!known || !root.Drawings.inZhongshu(a,pen.start.p,b,pen.end.p,rect)) continue;
        const prior=members.get(pen.number);
        if (!prior || known.at<prior.at || (known.at===prior.at && known.time<prior.time))
          members.set(pen.number,known);
        if (!groups.has(rect.id)) groups.set(rect.id,[]);
        groups.get(rect.id).push(pen.number);
      }
    }
    if (!members.size) return;
    const result=comparePens(base,centers,v.bars,members);
    for (const m of result.comparisons) {
      const n=m.current.number;
      if (members.has(n)) m.pivotNote='手动中枢内';
      else if (m.reference!==v.result.comparisons[n-1].reference) m.pivotNote='跳过手动中枢';
    }
    v.automatic=base;
    v.pivotPens=groups;
    v.result=result;
  }
  function poly(view, type) {
    const units=view.result[type].filter(u=>u.confirmed);
    if (!units.length) return null;
    // 普通折线无法表达断开的两段，不能把缺数空档的两侧连成一笔。
    if (units.some((u,i)=>i && units[i-1].end.i!==u.start.i)) return null;
    const anchors=[units[0].start,...units.map(u=>u.end)];
    const points=anchors.map(({i,p})=>({t:view.bars[i].date,p,off:0}));
    return root.Drawings.createDrawing('poly',points,{style:{color:view.line.color,width:view.line.width}});
  }
  const DrawingStore=typeof module!=='undefined' ? require('./drawing-store.js') : root.DrawingStore;
  function accountStore(user_id,changed) {
    return new DrawingStore(null,null,user_id,changed,{
      url:'/api/chan-lines/preferences',key:'preferences',label:'缠论全局配置'
    });
  }
  // 离线只读上下文可单独加载分析与样式函数。
  const Store=DrawingStore && class extends DrawingStore {
    constructor(symbol,period,user_id,changed) {
      super(symbol,period,user_id,changed,{url:'/api/chan-lines',key:'lines',label:'缠论折线',
        normalize:line=>({...line,...settings(line)})});
    }
    async drill(source, signal) {
      const {symbol,period:source_period,user_id,revision}=this;
      const response=await fetch('/api/chan-lines/drill',{method:'POST',signal,
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({symbol,source_period,user_id,revision,...source})});
      const data=await response.json().catch(()=>null);
      if (!response.ok || !data?.rectangle?.id) throw Error(data?.error || '保存子周期矩形失败');
      return data;
    }
  };
  const api={colors,settings,create,defaults,styleValue,effective,follow,boxKey,boxStyle,accountStore,slot,indexOf,snapshot,restore,cutoff,resume,frozenGaps,frozenJoins,missingRanges,align,view,applyPivots,poly,Store};
  if (typeof module!=='undefined') module.exports=api;
  else root.ChanLines=api;
})(globalThis);
