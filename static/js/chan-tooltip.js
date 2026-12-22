/* 主图与逐根复盘共用。仅从本次分析结果提取悬停柱所覆盖的结构。 */
(function(root) {
  'use strict';
  const esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
  const fmt=n=>!Number.isFinite(n)?'—':n && Math.abs(n)<.0001?String(+n.toPrecision(3)):String(+n.toFixed(6));
  const direction=u=>u.dir>0?'↑':'↓';
  const sign=n=>(n>0?'+':'')+fmt(n);
  const unitName=s=>s.unit==='pen'?'笔':s.level===1?'段':'上'+(s.level-1)+'级走势';
  const status=u=>u.confirmed?'已确认':'待确认';
  const typeName={double:'双指标',area:'面积',dif:'DIF'};
  const macd=(n,peer)=>root.BarReadouts?.macd(n,peer)??fmt(n);
  const pair=(a,b)=>macd(a,b)+' → '+macd(b,a);
  const evidence=typeof module!=='undefined'?require('./chan-macd-evidence.js'):root.ChanMacdEvidence;
  const {formatArea}=typeof module!=='undefined'?require('./macd-ellipses.js'):root.MacdEllipses;
  const pct=(v,digits)=>Number.isFinite(v)?(v<0?'−':v>0?'+':'')+(Math.abs(v)*100).toFixed(digits)+'%':'';

  // 面板和两种悬停共用最终参照。只传下标给当前视图的时间投影，盲练不拼原日期。
  function penRows(v,m,stamp,detailed=false) {
    const e=evidence.compare(v,m);
    if (!e) return null;
    const {reference:a,current:b,weaker}=e, up=m.current.dir>0, color=up?'红柱':'绿柱';
    const rows=[], add=(title,value,kind='')=>rows.push({title,value,kind,pen:m.current});
    const both=fn=>a?fn(a)+' → '+fn(b):fn(b);
    const share=x=>Number.isFinite(x.tailShare)?(x.tailShare*100).toFixed(2)+'%':'—';
    // 笔内指标沿用行情读数，完整面积和分片与手画椭圆共用显示精度。
    const number=(n,other)=>!detailed || (n!==other && fmt(n)===fmt(other))?macd(n,other):fmt(n);
    const values=(x,y,format=number)=>a?format(x,y)+' → '+format(y,x):format(y);
    const change=(x,y,relative)=>!Number.isFinite(x)||!Number.isFinite(y)?'':
      relative?(x>0?pct(y/x-1,detailed?2:1):''):'Δ '+sign(y-x);
    function metric(key,label,relative=false) {
      const x=a?.[key],y=b[key],delta=change(x,y,relative),hit=weaker[key];
      add(label+(hit===true?' ✓':hit===false?' ×':''),values(x,y)+(delta?'  '+delta:''),hit?'ch-hit':'');
    }
    metric('area',color+'面积',true);
    metric('dif','终点 DIF');
    metric('difPeak',up?'DIF 峰值':'DIF 谷值');
    metric('histPeak',color+'峰值',true);
    add('跨度 / '+color+'数',both(x=>x.span+' / '+(x.count??'—'))+' 根','ch-aux');
    if (e.comparable) {
      add('完整柱群',values(a.fullArea,b.fullArea,formatArea)+'  '+change(a.fullArea,b.fullArea,true));
      add('终点后占比',both(share));
      add('柱群收完',stamp(e.closedAt));
    } else {
      for (const x of [a,b]) if (x) {
        const label='笔'+x.pen.number+' 柱群';
        if (x.state==='ready') {
          add(label,formatArea(x.fullArea)+(detailed?' · 终点后占比 '+share(x):''));
        } else {
          const shared=x.sharedWith.length?' · 与笔'+x.sharedWith.join('、')+'共用':'';
          const observed=Number.isFinite(x.observedArea)?' · 已计 '+formatArea(x.observedArea):'';
          add(label,x.status+shared+observed);
        }
      }
    }
    if (detailed) for (const x of [a,b]) {
      if (!x?.waves.length) continue;
      for (const [i,w] of x.waves.entries()) {
        add('笔'+x.pen.number+' · 第'+(i+1)+'片',stamp(w.first)+' → '+stamp(w.last),'ch-aux');
        const full=w.state==='ready' && w.owners.length===1;
        add(full?'笔内 / 整片':'笔内贡献',formatArea(w.insideArea)+(full?' / '+formatArea(w.area):''));
      }
    }
    return {rows,suffix:e.suffix,peakWeaker:weaker.difPeak || weaker.histPeak};
  }

  function describe(v,idx,blind,selected) {
    const {line,result:r,bars}=v,show=line.show,map=v.map || (i=>i);
    const spans=(i,j)=>map(i)<=idx && idx<=map(j);
    const covers=u=>spans(u.start.i,u.end.i);
    const stamp=i=>{
      if (blind) return map(i)<0?'预热区':'第'+(map(i)+1)+'根';
      return bars[i]?.through || bars[i]?.date || '—';
    };
    const rows=[];
    const row=(title,value='',kind='',color)=>rows.push({title,value,kind,color});
    const pens=r.pens.filter(covers);
    const signals=show.signals?r.signals.filter(s=>covers(s.current)):[];
    // 同一端点可能同时落在前后两笔上，复盘时让选中的笔先显示。
    if (selected) {
      pens.sort((a,b)=>Number(b===selected)-Number(a===selected));
      signals.sort((a,b)=>Number(b.current===selected)-Number(a.current===selected));
    }
    const confirmed=signals.filter(s=>s.confirmed && Number.isInteger(s.confirmedAt));
    const confirmation=s=>!blind && s.confirmedTime ? s.confirmedTime : stamp(s.confirmedAt);
    const sameTime=confirmed.length>1 && confirmed.every(s=>confirmation(s)===confirmation(confirmed[0]));
    const compare=(m,s)=>{
      const u=m.current, ref=m.reference;
      const area=u.dir>0?'红柱面积':'绿柱面积';
      const details=(!s || s.unit==='pen') && penRows(v,m,stamp);
      if (!ref) {
        if (details) {
          row('无参照',bars[u.end.i]?.macd_pending?'MACD 待更新':'');
          rows.push(...details.rows);
          return;
        }
        row('无参照 · '+area+' '+macd(m.area),'终点 DIF '+macd(m.dif));
        return;
      }
      let verdict;
      if (s) {
        const side=u.dir>0?'顶':'底';
        const result=s.structure==='指标比较'?side+'背离':s.structure.replace('背驰',side+'背驰');
        verdict=s.kind==='estimate'?side+'背离预估 · 面积 ×2':result+' · '+typeName[s.kind];
      } else if (bars[u.end.i]?.macd_pending) verdict='MACD 待更新';
      else if (!u.confirmed) verdict='待确认';
      else if ((u.end.p-ref.end.p)*u.dir<=0) verdict=u.dir>0?'未创新高':'未创新低';
      else if (m.area==null || !(m.referenceArea>0) || m.dif==null || m.referenceDif==null) verdict='指标不全';
      else verdict=details?.peakWeaker?'仅峰值走弱':'无背离';
      const unit=s?unitName(s):'笔';
      row((s && s.unit!=='pen'?unit+u.number+' ':'')+'对比'+unit+ref.number,verdict+(details?.suffix||''),s?'signal':'');
      if (!details || s?.kind==='estimate') {
        const percent=s && Number.isFinite(s.shrink)?'  '+pct(-s.shrink,1):'';
        row(area+(s?.kind==='estimate'?'预估':''),pair(m.referenceArea,m.estimatedArea??m.area)+percent);
      }
      if (details) rows.push(...details.rows);
      else {
        const delta=Number.isFinite(m.dif) && Number.isFinite(m.referenceDif)?m.dif-m.referenceDif:null;
        const change=delta==null?'':'  Δ '+(delta>0?'+':'')+macd(delta);
        row('终点 DIF',pair(m.referenceDif,m.dif)+change);
      }
      if (!sameTime && s?.confirmed && Number.isInteger(s.confirmedAt)) row('信号确认于',confirmation(s));
    };
    const penTitle=p=>{
      const note=r.comparisons?.[p.number-1]?.pivotNote;
      return '笔 '+p.number+' '+direction(p)+' '+status(p)+(note?' · '+note:'');
    };
    if (show.pens) for (const p of pens) {
      row(penTitle(p),'价差 '+sign(p.end.p-p.start.p),'pen');
      row(stamp(p.start.i)+' '+fmt(p.start.p),'→ '+stamp(p.end.i)+' '+fmt(p.end.p),'points');
      const s=signals.find(s=>s.unit==='pen' && s.current===p);
      const metric=s || r.comparisons?.[p.number-1];
      if (metric && show.signals) compare(metric,s);
    }
    if (show.segments) for (const u of r.segments) {
      if (covers(u)) row('线段 '+u.number+' '+direction(u)+' · 笔 '+u.firstPen+'–'+u.lastPen,
        u.confirmed?'已确认':u.candidate?'笔破坏候选':'延伸中','segment');
    }
    for (const s of signals) {
      if (s.unit==='pen' && show.pens) continue;
      if (s.unit==='pen') row(penTitle(s.current),'','pen');
      compare(s,s);
    }
    if (sameTime) row('以上信号均确认于',confirmation(confirmed[0]));
    if (show.centers) for (const z of r.centers) {
      const style=ChanLines.boxStyle(v,z);
      if (style.hidden) continue;
      const roles=z.penRelations.filter(m=>pens.some(p=>p.number===m.number));
      if (!spans(z.from,z.to) && !roles.length) continue;
      row(ChanOverlay.levelName(z.level)+' '+z.number+' · '+(z.confirmed?'已确认':'候选'),fmt(z.low)+' – '+fmt(z.high),'center',style.color);
      if (roles.length) row(roles.map(m=>'笔'+m.number+' '+m.role+' · '+m.relation).join(' / '));
    }
    if (show.overlaps) for (const z of r.overlaps) {
      if (!spans(z.from,z.to)) continue;
      const style=ChanLines.boxStyle(v,z);
      if (!style.hidden) row('笔重叠 '+z.number+(z.confirmed?'':' · 候选'),
        '笔 '+z.formingUnits.join('、')+'　'+fmt(z.low)+' – '+fmt(z.high),'center',style.color);
    }
    const details=[];
    if (show.fractals) for (const f of r.fractals) if (map(f.i)===idx)
      details.push((f.confirmed?'':'候选')+(f.type==='top'?'顶':'底')+'分型 '+fmt(f.p));
    if (show.merged) {
      const group=r.merged.find(g=>g.from!==g.to && spans(Math.max(g.from,r.start),g.to));
      if (group) details.push('合并 '+(group.to-group.from+1)+' 根');
    }
    if (details.length) row(details.join(' · '));
    return rows;
  }

  function format(views,idx,{plain=false,blind=false,focus,maxLines=Infinity}={}) {
    const blocks=[];
    let count=0;
    for (const v of views) {
      count++;
      if (v.line.hidden) continue;
      const selected=plain && focus?.view===v ? focus.item.current || focus.item : null;
      const rows=describe(v,idx,blind,selected);
      if (!rows.length) continue;
      const heading='缠论 #'+(v.ordinal||count)+' · '+(v.line.rule==='old'?'老笔':'新笔')+
        (v.missing?' · 历史不足':v.frozen?' · 冻结':'');
      if (plain) {
        const block=[{title:heading},...rows];
        if (selected && rows.some(r=>r.pen===selected)) blocks.unshift(block);
        else blocks.push(block);
        continue;
      }
      const color=/^#[0-9a-f]{6}$/i.test(v.line.color)?v.line.color:'currentColor';
      blocks.push('<div class="bar-tip-section ch-tip"><strong style="--ch-ink:'+color+'">'+esc(heading)+'</strong>'+
        rows.map(r=>'<div class="ch-line '+r.kind+'"><span>'+
          (/^#[0-9a-f]{6}$/i.test(r.color)?'<i style="--ch-box:'+r.color+'"></i>':'')+esc(r.title)+'</span>'+
          (r.value?'<b>'+esc(r.value)+'</b>':'')+'</div>').join('')+'</div>');
    }
    if (!plain) return blocks.join('');
    // 复盘画布提示不能滚动。高度不足时先收起其它笔的四项明细，保留对比结论。
    let lines=blocks.flat();
    const first=lines.length>maxLines && lines.find(r=>r.pen)?.pen;
    if (first) {
      const concise=lines.filter(r=>!r.pen || r.pen===first);
      lines=concise.slice(0,Math.max(0,maxLines-1));
      lines.push({title:concise.length>lines.length?'… 更多内容已折叠':'… 其他笔明细已折叠'});
    }
    return lines.map(r=>[r.title,r.value].filter(Boolean).join('  ')).join('\n');
  }
  root.ChanTooltip={format,penRows};
})(globalThis);
