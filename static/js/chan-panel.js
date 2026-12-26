/* 用与图元相同的分析结果解释转折和比较对象。仅生成现有数据的视图。 */
(function(root) {
  'use strict';
  const titles={merged:'合并',fractal:'分型',pen:'笔',segment:'线段',center:'中枢',overlap:'笔重叠',signal:'背驰',turn:'指标拐点'};
  const layers={merged:'合并 K 线',fractals:'分型',pens:'笔',segments:'线段',centers:'中枢',overlaps:'笔重叠',
    signals:'背驰',turns:'柱峰 / DIF',numbers:'编号',dim:'淡化其他线'};
  const basis={forward:'前复权',hfq:'后复权',none:'不复权'};
  const fmt=n=>Number.isFinite(n)?String(+n.toFixed(6)):'—';
  const barTime=b=>b?.through || b?.date || '—';
  const esc=s=>String(s??'').replace(/[&<>"']/g,m=>'&#'+m.charCodeAt(0)+';');
  const note=s=>'<div class="ch-note">'+esc(s)+'</div>';
  const row=s=>'<div class="ch-row ch-rows">'+s+'</div>';
  function btn(key,label,active,disabled=false) {
    return `<button type="button" data-act="${esc(key)}"${active==null?'':' aria-pressed="'+!!active+'"'}${disabled?' disabled':''}>${esc(label)}</button>`;
  }
  const byResult=new WeakMap();
  function items(r) {
    if (!byResult.has(r)) byResult.set(r,{pen:r.pens,segment:r.segments,center:r.centers,overlap:r.overlaps,
      signal:r.signals,fractal:r.fractals,merged:r.merged.filter(m=>m.to>m.from&&m.to>=r.start),turn:r.turns});
    return byResult.get(r);
  }
  function itemTitle(kind,m) {
    const n=m.number;
    if (kind==='center'||kind==='overlap') return ChanOverlay.levelName(m.level)+' '+n;
    if (kind==='fractal') return m.type==='top'?'顶分型':'底分型';
    if (kind==='merged') return '合并 '+(m.to-m.from+1)+' 根';
    if (kind==='turn') return (m.kind==='hist'?'柱体':'DIF')+(m.type==='top'?'峰':'谷');
    if (kind==='signal') {
      const unit=m.unit==='pen'?'笔':m.level===1?'段':'上'+(m.level-1)+'级走势';
      return unit+m.current.number+(m.current.dir>0?' ↑':' ↓')+' · '+
        ({double:'双指标背离',estimate:'面积 ×2 预估',dif:'DIF 背离',area:'面积背离'})[m.kind];
    }
    return titles[kind]+' '+n+(m.dir>0?' ↑':' ↓');
  }
  function at(m) {return m.i??m.end?.i??m.current?.end.i??m.to}
  function targetCenter(r,focus) {
    if (focus?.kind==='center' && focus.item.level>0) return focus.item;
    return r.centers.findLast(z=>z.level===1 && z.confirmed) || r.centers.at(-1);
  }
  function centerStatus(v,focus) {
    const {result:r,line}=v;
    const z=targetCenter(r,focus);
    if (!z) {
      const done=r.segments.filter(u=>u.confirmed).length;
      const reason=done<3?'中枢需连续三段重叠，已确认 '+done+' 段':'尚无连续三个已确认线段形成共同区间';
      const overlap=r.overlaps.length && !line.show.overlaps ?
        btn('show-overlaps','查看笔重叠区 · '+r.overlaps.length) : '';
      return note(reason)+(overlap?row(overlap):'');
    }
    const count=r.centers.filter(z=>z.confirmed).length;
    const {hidden}=ChanLines.boxStyle(v,z);
    const total='中枢 '+count+' 已确认'+(count<r.centers.length?' · '+(r.centers.length-count)+' 候选':'');
    return row('<span class="ch-space">'+total+'</span>'+btn('locate-center',hidden?'显示并定位中枢':'定位中枢'));
  }
  function boxControls(v,z) {
    const {line}=v, own=line.boxes?.[ChanLines.boxKey(v,z)], name=z.level?'中枢':'笔重叠';
    const enabled=z.level?line.show.centers && !line.levels.includes(z.level):line.show.overlaps;
    const color=own?.color || ChanOverlay.levelColor(z.level);
    const picker='<label class="ch-row ch-ink">框色<input type="color" data-select="box-color" '+
      'aria-label="'+name+'颜色" value="'+esc(color)+'"></label>';
    let html=row(btn('box-toggle',own?.hidden?'恢复此'+name:'隐藏此'+name)+picker+
      btn('box-reset','默认色',null,!own?.color));
    if (!enabled) html+=note('当前图层或级别已关闭，逐框设置在打开后生效。');
    if (z.level===1 && z.confirmed) html+=note(!enabled || own?.hidden?
      '此中枢已排除，笔背驰按其余有效中枢重算。':'隐藏此中枢会重新计算笔背驰。');
    return html;
  }
  function signalLinks(v,kind,item) {
    const {line,result:r}=v;
    if (!line.show.signals || !r.signals.length) return '';
    const selected=kind==='signal'?item:null;
    const link=(s,latest)=>{
      const name=s.unit==='pen'?'笔':s.level===1?'段':'上'+(s.level-1)+'级';
      const label=name+s.current.number+(s.current.dir>0?'↑':'↓')+ChanOverlay.signalName(s);
      return '<button type="button" data-act="signal-'+r.signals.indexOf(s)+'" aria-pressed="'+
        (s===selected)+'" class="'+(s===latest?'ch-latest':!s.confirmed?'ch-estimate':'')+'">'+label+'</button>';
    };
    let html='';
    if (selected) {
      const same=r.signals.filter(s=>s.current.end.i===selected.current.end.i);
      if (same.length>1) html+=row('同一折点'+same.map(s=>link(s)).join(''));
    }
    const pen=kind==='pen'?item:selected?.unit==='pen'?selected.current:null;
    const seg=kind==='segment'?item:selected?.level===1?selected.current:
      pen && r.segments.find(m=>m.firstPen<=pen.number && pen.number<=m.lastPen);
    const group=seg?r.signals.filter(s=>s.unit==='pen' && s.current.number>=seg.firstPen && s.current.number<=seg.lastPen):
      selected && ChanOverlay.signalGroups(r).get(selected);
    if (!group?.length || (!seg && group.length===1)) return html;
    const latest=group.findLast(s=>s.confirmed);
    const count=dir=>group.filter(s=>s.confirmed && s.current.dir===dir).length;
    const pending=group.filter(s=>!s.confirmed).length;
    const listed=group.length===1 && (group[0]===selected || (html && group[0].current.end.i===selected.current.end.i));
    return html+note((seg?'段 '+seg.number:'未归段')+' · 笔信号　顶 '+count(1)+'　底 '+count(-1)+
      (pending?'　预估 '+pending:'')+(latest?'　最新确认 笔'+latest.current.number:''))+
      (listed?'':row(group.map(s=>link(s,latest)).join('')));
  }
  function describe(v,focus,canDrill) {
    const {bars,result:r}=v,{kind,item:m}=focus;
    const time=i=>Number.isInteger(i)?barTime(bars[i]):'待确认';
    const point=p=>time(p.i)+'  '+fmt(p.p);
    const band=o=>fmt(o.low)+' – '+fmt(o.high);
    const original=o=>'<details><summary>查看原始 K 线</summary><div class="ch-list">'+
      bars.slice(o.from,o.to+1).map(b=>note(barTime(b)+'　低 '+fmt(b.low)+'　高 '+fmt(b.high))).join('')+'</div></details>';
    const lines=[];
    let extra='';
    if (kind==='overlap') {
      lines.push('构成笔 '+m.formingUnits.join('、')+'　交集 '+band(m),
        '中间笔 '+time(m.from)+' 至 '+time(m.to),'只标记三笔重叠，不参与中枢升级或背驰判断');
    } else if (kind==='center') {
      const unit=m.level===1?'线段':'下级走势';
      lines.push(ChanOverlay.centerState(m)+' · '+time(m.from)+' 至 '+time(m.to),
        '核心 ZD–ZG '+band(m)+'　外围 DD–GG '+fmt(m.outerLow)+' – '+fmt(m.outerHigh),
        (m.entry?'进入 '+m.entry:'无独立进入')+'　构成'+unit+' '+m.formingUnits.join('、'),
        '延伸 '+(m.extensions.map((n,i)=>n+(m.extensionAt?.[i]===null?'（暂列）':'')).join('、')||'无')+
        '　离开 '+(m.exit??'未确定'),...ChanTooltip.centerEvidence(m,time));
      if (m.exit!=null) lines.push('离开确认于 '+time(m.exitAt));
      if (m.extensionAt?.length) extra+='<details><summary>逐次延伸确认时间</summary><div class="ch-list">'+
        m.extensions.map((n,i)=>note(unit+' '+n+' · '+time(m.extensionAt[i]))).join('')+'</div></details>';
      if (m.sources) {
        lines.push('来源 '+ChanOverlay.levelName(m.level-1)+' '+m.sources.join('、'));
        m.basis.forEach((b,i)=>lines.push('走势 '+m.formingUnits[i]+'　'+time(b.from)+' 至 '+time(b.to),
          '　　　　'+band(b)));
      }
      extra+='<details><summary>逐笔归属与价格关系</summary><div class="ch-list">'+
        m.penRelations.map(p=>note('笔 '+p.number+'　'+p.role+' · '+p.relation)).join('')+
        (m.retestRelations || []).map(p=>note('笔 '+p.number+'　回试段 · '+p.relation)).join('')+'</div></details>';
    } else if (kind==='signal') {
      const name=m.unit==='pen'?'笔':m.level===1?'段':'走势';
      lines.push(m.structure==='指标比较'?'仅指标比较，尚无结构背驰依据':m.structure+' · '+ChanOverlay.levelName(m.level),
        '参照 '+name+m.reference.number+'　'+point(m.reference.start)+' → '+point(m.reference.end),
        '当前 '+name+m.current.number+'　'+point(m.current.start)+' → '+point(m.current.end),
        '同向面积 '+fmt(m.referenceArea)+' → '+fmt(m.area),
        '终点 DIF '+fmt(m.referenceDif)+' → '+fmt(m.dif));
      if (m.kind==='estimate') lines.push('预估于 '+time(m.current.end.i)+'　两倍面积 '+fmt(m.area*2)+'，可能撤销');
      if (Number.isFinite(m.shrink)) lines.push((m.shrink<0?'放大 ':'缩小 ')+(Math.abs(m.shrink)*100).toFixed(1)+'%');
    } else if (kind==='fractal'||kind==='merged') {
      const g=kind==='fractal'?r.merged[m.m]:m;
      if (kind==='fractal') lines.push('极值 '+point(m));
      if (g) {
        lines.push(time(g.from)+' 至 '+time(g.to),'高 '+fmt(g.high)+'　'+time(g.highI),'低 '+fmt(g.low)+'　'+time(g.lowI));
        extra=original(g);
      }
    } else if (kind==='turn') lines.push(time(m.i)+'　'+fmt(m.value));
    else {
      lines.push('起 '+point(m.start),'止 '+point(m.end));
      if (kind==='pen') lines.push('极值间原始 K 线 '+m.rawGap+' 根 · 合并后间距 '+m.mergedGap);
      else {
        lines.push('笔 '+m.firstPen+' 至 '+m.lastPen+' · '+(m.gap?'特征序列有缺口':'无特征缺口')+(m.candidate?' · 笔破坏候选':''));
        if (m.features.length) lines.push('特征笔 '+m.features.join('、'));
        if (m.reverseFeatures.length) lines.push('反向特征笔 '+m.reverseFeatures.join('、'));
        if (m.breakAt!=null) lines.push('笔破坏 '+time(m.breakAt));
      }
      if (canDrill && m.confirmed) extra=row(btn('drill','下钻至 '+canDrill));
    }
    const pen=kind==='pen'?m:kind==='signal' && m.unit==='pen'?m.current:null;
    const reading=pen && r.comparisons?.[pen.number-1];
    if (reading && v.line.show.signals) {
      const signal=kind==='signal'?m:r.signals.find(s=>s.unit==='pen' && s.current===pen);
      const detail=root.ChanTooltip?.penRows(v,signal||reading,time,true);
      if (detail) {
        const ref=reading.reference;
        const title=(ref?'参照笔 '+ref.number+' → ':'无参照 · ')+'当前笔 '+pen.number;
        const badge=signal?' · '+ChanOverlay.signalName(signal,v):'';
        if (signal?.confirmed && (signal.confirmedTime || signal.confirmedAt!==pen.confirmedAt))
          lines.push(kind==='pen'?'信号确认 '+(signal.confirmedTime||time(signal.confirmedAt)):'笔确认 '+time(pen.confirmedAt));
        extra+='<details class="ch-macd"><summary>MACD 力度对照</summary><div class="ch-tip">'+
          '<b>'+esc(title+badge)+'</b>'+
          (detail.suffix?note('每个 ⁺ 代表一项峰值走弱'):'')+
          detail.rows.map(({title,value,kind})=>'<div class="ch-line '+kind+'"><span>'+esc(title)+'</span><b>'+
            esc(value)+'</b></div>').join('')+'</div></details>';
      }
    }
    if (reading?.pivotNote) lines.push(reading.pivotNote+' · '+
      (reading.reference?'参照笔 '+reading.reference.number:'无可用同向参照'));
    if (m.reason && m.reason!==m.pendingReason) lines.push(m.reason);
    if (kind!=='merged') lines.push(m.confirmed?(kind==='center'?'中枢确认于 ':'确认于 ')+
      (m.confirmedTime || time(m.confirmedAt)):'尚未确认');
    return '<strong>'+esc(itemTitle(kind,m))+'</strong>'+
      (kind==='center'||kind==='overlap'?boxControls(v,m):'')+lines.map(note).join('')+extra+
      (['signal','segment','pen'].includes(kind)?signalLinks(v,kind,m):'');
  }
  function appearance({line,v,preferences={},localStyle=false,numbers=true}) {
    const account=ChanLines.effective(ChanLines.defaults,preferences);
    const target=localStyle?line:account;
    const value=ChanLines.styleValue;
    const pinned=line.overrides || {};
    const levels=new Set(v.result.centers.map(z=>z.level));
    for (const z of v.diff?.centers?.there || []) levels.add(z.level);
    // 该图尚未形成某个级别时，已有偏好仍可以撤回。
    for (const key of Object.keys({...preferences,...pinned}))
      if (key.startsWith('level-')) levels.add(Number(key.slice(6)));
    for (const n of line.levels) levels.add(n);
    let html='<details data-detail="layers"><summary>图层、级别与样式</summary>'+
      '<div class="ch-scope" role="group" aria-label="设置作用范围">'+
      btn('scope-global','账号全局',!localStyle)+btn('scope-local','仅当前线',localStyle)+'</div>';
    html+=localStyle?note('改动只作用于当前线。点「固定」可锁定现值。'):
      note('全局改哪项，旧线同步哪项。单独设置优先。');
    html+=note('隐藏中枢会重算笔背驰，笔重叠仅影响显示。');
    if (!numbers) html+=note('编号已被工具栏「1·2」总开关隐藏');
    const colors=ChanLines.colors.map((color,i)=>`<button type="button" class="ch-dot" data-act="color-${i}" aria-label="笔色 ${i+1}" style="background:${color}" aria-pressed="${target.color===color}"></button>`).join('');
    const setting=(key,name,button)=>{
      const own=Object.hasOwn(pinned,key);
      const old=!own && value(line,key)!==value(account,key);
      const source=own?'单独设置':old?'旧线原值':'跟随全局';
      let status='';
      if (localStyle) {
        status='<span class="ch-note">'+source+'</span>';
        const reset=own||old;
        const action=reset?'跟随全局':'固定';
        status+='<button type="button" data-act="'+(reset?'follow-':'pin-')+key+
          '" aria-label="'+name+' · '+action+'">'+action+'</button>';
      } else if (old || own) {
        const actual=key==='color'?'<i class="ch-key" style="background:'+line.color+'"></i>':
          key==='width'?(line.width===2?'粗':'细'):value(line,key)?'开':'关';
        status='<span class="ch-note">'+source+' · '+actual+'</span>';
      }
      return '<div class="ch-pref"><span class="ch-row">'+button+'</span>'+status+'</div>';
    };
    html+=setting('color','笔色',colors)+setting('width','加粗',btn('width','笔加粗',target.width===2));
    for (const [key,name] of Object.entries(layers))
      html+=setting(key,name,btn('layer-'+key,name,target.show[key]));
    for (const n of [...levels].sort((a,b)=>a-b)) {
      const key='level-'+n,name=ChanOverlay.levelName(n);
      html+=setting(key,name,btn(key,name,value(target,key)));
    }
    if (localStyle) html+=row(btn('follow-all','全部跟随全局'));
    return html+'</details>';
  }
  function render(el, state) {
    const {lines,line,v,focus,compare,status,target,adjust,active,open}=state;
    el.hidden=!open;
    if (!open) return;
    // 鼠标移动也会重绘画布。分析和选择未变时无需重建几千个候选项。
    const key=[lines,line,v,v?.result,focus?.kind,focus?.item,compare,status,target,adjust,active,
      state.preferences,state.localStyle,state.numbers];
    if (key.every((value,i)=>value===el._chanKey?.[i])) return;
    el._chanKey=key;
    const options=lines.map((l,i)=>`<option value="${i}" ${l.id===line.id?'selected':''}>#${i+1}　${esc(l.start)} · ${basis[l.adjust]}${l.hidden?' · 已隐藏':''}</option>`).join('');
    const flag=active?'跟踪':'冻结';
    let html='<header class="ch-row"><b class="ch-space">缠论折线</b>'+btn('side','换边')+btn('close','收起')+'</header>';
    html+='<section><div class="ch-row"><select aria-label="选择缠论折线" data-select="line">'+options+'</select>'+
      btn('hidden',line.hidden?'显示':'隐藏')+btn('delete','删除')+'</div>'+note(status)+'</section>';
    if (line.adjust===adjust && !line.hidden) {
      html+='<section><div class="ch-row">'+btn('new','新笔',line.rule==='new')+btn('old','老笔',line.rule==='old')+
        btn('compare','差异对照',compare,!v)+btn('locate-start','定位起点')+btn('relocate','重选起点')+'</div>';
      if (v) {
        const r=v.result;
        html+=note(flag+'至 '+barTime(v.bars.at(-1))+' · '+r.pens.length+' 笔 · '+r.segments.length+' 段');
        if (r.pens.length) html+=centerStatus(v,focus);
        if (!r.pens.length) html+=note('等待满足间距和极值条件的有效分型');
        html+='<div><span class="ch-key" style="background:'+line.color+'"></span>笔　<span class="ch-key" style="background:#da8627"></span>线段　○ 候选　● 确认</div>';
        if (v.diff) {
          const {pens,segments,centers}=v.diff;
          html+=note('原色为当前规则，粉色虚线为另一规则。仅当前 / 仅另一规则')+
            note('笔 '+pens.here.length+' / '+pens.there.length+'　段 '+segments.here.length+' / '+segments.there.length);
          if (centers && line.show.centers) {
            const visible=z=>!ChanLines.boxStyle(v,z).hidden;
            const here=centers.here.filter(visible), there=centers.there.filter(visible);
            const describeBox=(rule,z)=>note((rule==='old'?'老笔':'新笔')+' · '+itemTitle('center',z)+
              ' · '+ChanOverlay.centerState(z)+'　'+fmt(z.low)+' – '+fmt(z.high))+
              note('外围 '+fmt(z.outerLow)+' – '+fmt(z.outerHigh)+'　构成 '+z.formingUnits.join('、'))+
              note(barTime(v.bars[z.from])+' 至 '+barTime(v.bars[z.to])+
                (z.confirmed?' · 确认 '+barTime(v.bars[z.confirmedAt]):''))+
              (z.extensionAt || []).map((at,i)=>note('延伸 '+z.extensions[i]+' · '+(at==null?'暂列':barTime(v.bars[at])))).join('')+
              ChanTooltip.centerEvidence(z,i=>barTime(v.bars[i])).map(note).join('');
            html+=note('可见中枢（含判定变化） '+here.length+' / '+there.length);
            if (here.length || there.length) html+='<details><summary>中枢差异依据</summary><div class="ch-list">'+
              here.map(z=>describeBox(line.rule,z)).join('')+there.map(z=>describeBox(centers.rule,z)).join('')+
              '</div></details>';
          }
        }
        html+='</section>';
        const groups=line.show.signals?items(r):{...items(r),signal:[]};
        const kind=focus?.kind || Object.keys(groups).find(k=>groups[k].length);
        if (kind) {
          const list=groups[kind], n=focus?list.indexOf(focus.item):list.length-1;
          const select=(name,options)=>'<select aria-label="'+(name==='kind'?'结构类型':'结构位置')+'" data-select="'+name+'">'+options+'</select>';
          const choice=(value,title,selected)=>'<option value="'+value+'" '+(selected?'selected':'')+'>'+esc(title)+'</option>';
          const title=item=>{
            const box=kind==='center'||kind==='overlap';
            const hidden=box && ChanLines.boxStyle(v,item).hidden;
            return (hidden?'已隐藏 · ':'')+itemTitle(kind,item)+' · '+barTime(v.bars[at(item)]);
          };
          html+='<section><div class="ch-row">'+select('kind',Object.keys(groups).filter(k=>groups[k].length).map(k=>choice(k,titles[k],k===kind)).join(''))+
            select('item',list.map((item,i)=>choice(i,title(item),i===n)).join(''))+'</div>';
          if (n>=0) html+='<div class="ch-rows ch-evidence">'+describe(v,{kind,item:list[n]},target)+'</div>';
          html+='</section>';
        }
        html+='<section>'+appearance(state);
        html+=row(btn('copy-pens','按笔复制',null,!r.pens.some(u=>u.confirmed))+btn('copy-segments','按线段复制',null,!r.segments.some(u=>u.confirmed)))+note('只复制已确认端点，副本为普通折线');
      }
      html+='</section>';
    }
    if (html===el._chanMarkup) return;
    const expanded=Array.from(el.querySelectorAll('details[open]'),d=>d.querySelector('summary').textContent);
    const scroll=el.scrollTop;
    el.innerHTML=html;el._chanMarkup=html;
    for (const d of el.querySelectorAll('details')) d.open=expanded.includes(d.querySelector('summary').textContent);
    el.scrollTop=scroll;
  }
  root.ChanPanel={render,items,at,itemTitle,basis,targetCenter};
})(globalThis);
