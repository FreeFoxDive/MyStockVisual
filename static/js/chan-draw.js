/* 独立缠论工具。普通画线保存手动复制的折线及下钻生成的子周期矩形。 */
(function(root) {
  'use strict';
  const $=id=>document.getElementById('chan-'+id);
  const next={'1M':'1w','1w':'1d','1d':'30m','60m':'30m','30m':'5m','15m':'5m','5m':'1m'};
  const label=p=>({'1M':'月线','1w':'周线','1d':'日线'})[p]||p?.replace('m',' 分钟');
  // 页面内的未保存草稿按账号、标的和周期隔离，包含删除最后一条线后的空数组。
  const drafts=new Map(), stack=[], profiles=new Map(), selections=new Map();
  const info=message=>showToast(message,{type:'warn'});
  const adjust=()=>STATE.klineData?.meta?.adjust||STATE.adjust;
  const nameOf=s=>[s.user_id,s.symbol,s.period].join(':');
  const ready=()=>store?.ready && STATE.draw._loadedUserId===store.user_id &&
    STATE.symbol===store.symbol && STATE.period===store.period &&
    STATE.klineData?.symbol===store.symbol && STATE.klineData?.period===store.period;
  let store,profile,selected,focus,drag,compare=false,reposition,request,restoreFrom,localStyle=false;
  let views=new Map(),hits=[],frame,stop,subscription,cache,paused;
  let locating=null,sidePinned=false;
  const selectedLine=()=>store?.lines.find(l=>l.id===selected);
  const selectedView=()=>views.get(selected);
  const basis=()=>ChanPanel.basis[adjust()];
  const last=()=>store?.lines.at(-1);
  const latest=()=>last()?.adjust===adjust() ? last() : null;
  const visible=()=>STATE.draw.visible && STATE.draw.chanVisible!==false;
  function needsFuture() {
    const data=STATE.klineData;
    if (STATE.draw.chanVisible===false || !STATE.period.endsWith('m') || data.segment_window) return false;
    const end=data.klines?.at(-1)?.date;
    // 暂停最新线的订阅不应同时收起其余冻结线的预判位置。
    return store.lines.some(l=>l.adjust===adjust() && !l.hidden &&
      (l===last() || (l.snapshot?.partialCount>0 && l.snapshot.rows.at(-1)[0]>end)));
  }
  const dirty=()=>{cache=null;};
  // 选择是当前设备的浏览位置，不改变画线顺序，也不触发整组画线写入。
  const selectionKey=()=> 'visual:chan:selected:'+nameOf(store)+':'+adjust();
  function remember(id) {
    if (!id || !store) return;
    const key=selectionKey();
    selections.set(key,id);
    try { root.localStorage?.setItem(key,id); } catch (_) {}
  }
  function preferredLine() {
    const key=selectionKey();
    let id=selections.get(key);
    if (!id) try { id=root.localStorage?.getItem(key); } catch (_) {}
    return store.lines.find(l=>l.id===id && l.adjust===adjust())
      || store.lines.findLast(l=>l.adjust===adjust()) || last();
  }
  function deselect() {
    selected=focus=drag=null;compare=localStyle=false;
    // 取消定位冻结线后，释放分页任务，让最新跟踪线重新判断自己的起点。
    if (locating && locating!==latest()) {stopHistory();dirty();}
    locating=null;sidePinned=false;
    if ($('panel')) $('panel').hidden=true;
    if (STATE.draw) STATE.draw.chanSelected=false;
  }
  function cancel() { drag=null;reposition=null; }
  function deactivate(keepPreview=false) {
    // 全图显隐只暂停订阅，不写入画线。停订前保存尚未重绘的分钟预判，切图时释放。
    if (!keepPreview) paused=null;
    else if (subscription && ready()) paused=freeze(latest());
    stop?.();stop=subscription=cache=frame=null;
  }
  function setVisible(show) {
    const dr=STATE.draw;
    if (dr.chanVisible===show) return;
    dr.chanVisible=show;
    dr.chanFuture=ready() && needsFuture();
    if (show) return;
    // 面板开关不改各条线的 hidden 和快照，重新勾选后仍按原设置显示。
    if (dr.tool==='chan') setDrawTool('select');
    if (selected) selectDrawing(null);
    suspend();
  }
  function suspend() {
    // 返回父周期的行情可能尚未加载完，重新显示时不能再抢走普通画线的选区。
    restoreFrom=null;
    locating=null;stopHistory();
    hits=[];
    deactivate(true);
    panel();
  }
  // 分笔和快照都从起点前两根开始。首屏已覆盖起点时不再取页，只借用能与首柱对齐的已收盘快照。
  const startLookback=2;
  function atStartEdge(line,bars) {
    return bars.slice(0,startLookback).some(b=>b.date===line.start);
  }
  function withSavedContext(line,bars,data) {
    if (!data.minute_history || data.history_extended || !line.snapshot || !atStartEdge(line,bars)) return bars;
    const first=bars[0], saved=ChanLines.restore(line.snapshot);
    const join=ChanLines.indexOf(saved,first.date,STATE.period);
    if (join<=0 || join>startLookback || saved[join].gapBefore ||
        saved[join].high!==first.high || saved[join].low!==first.low) return bars;
    const prefix=saved.slice(0,join);
    return prefix.some(b=>b.partial || b.incomplete) ? bars : prefix.concat(bars);
  }
  function liveView(line,live,diff=false) {
    // 缺口导致预判无法接到主图时，与起点缺失一样保留原快照。
    if (ChanLines.cutoff(line.snapshot)>live.through) return null;
    // 起点刚好落在页首且下一页失败时，不能用缺少左侧分型的结果替换快照。
    if (line.snapshot && needsStartContext(line,STATE.klineData)) return null;
    const bars=withSavedContext(line,live.bars,STATE.klineData);
    return ChanLines.view(line,bars,STATE.period,live.forming||live.indicatorsPending,diff,STATE.klineData);
  }
  function currentFeed(line=latest(),prior) {
    const data=STATE.klineData;
    if (!line || line.hidden || data.segment_window) return ChanLive.merge(data,null);
    let live=ChanLive.merge(data,frame);
    if (paused?.adjust===line.adjust && ChanLines.cutoff(paused.snapshot)<=live.through) paused=null;
    for (const source of [line,prior,paused]) {
      if (source?.adjust===line.adjust) live=ChanLines.resume(live,source.snapshot,data);
    }
    return live;
  }
  function freeze(line,live) {
    // 笔规则、样式和撤销操作都可能使上一帧的视图失效。只按当前跟踪资格和最新行情取快照。
    // 暂停跟踪、起点尚未补齐或行情无效时，保留原快照。
    if (!line || line!==latest() || line.hidden || STATE.klineData.segment_window) return line;
    const v=liveView(line,live || currentFeed());
    return v && v.result.invalidAt==null ? {...line,snapshot:ChanLines.snapshot(v)} : line;
  }
  function beforeAdjust() {
    if (!ready()) return;
    stopHistory();
    const line=latest();
    // 切走后若在另一种复权下新建，上一条应停在最后一次可见的行情。
    if (line && !store.conflict) {
      const frozen=freeze(line);
      if (frozen!==line) commit([...store.lines.slice(0,-1),frozen]);
    }
    if (selected) selectDrawing(null);
    cancel();
    request?.abort();
  }
  function leave() {
    request?.abort();request=null;
    deselect();cancel();deactivate();
    stopHistory();
    store=profile=null;views.clear();hits=[];
    STATE.draw.chanFuture=false;
    $('back').hidden=$('state').hidden=true;
  }
  function sync(s) {
    if (s.conflict || s.saveError) {
      if (s===store && ready()) {
        const conflict=s.conflict;
        if (conflict) deactivate();
        redrawDrawings();
        showToast(conflict || '缠论折线未保存，修改已暂存于本页。'+s.saveError,{
          type:'err',actionLabel:conflict?'重新读取':'重试保存',
          onAction:()=>{
            if (s!==store || !ready() || s.conflict!==conflict) return;
            if (conflict) load(true); else s.retry();
          },
        });
      } else if (STATE.draw._loadedUserId===s.user_id) {
        info(s.symbol+' '+label(s.period)+' 缠论折线未保存 · '+(s.conflict||s.saveError));
      }
      return;
    }
    if (!s.unsaved && drafts.get(nameOf(s))===s) drafts.delete(nameOf(s));
    if (s===store) redrawDrawings();
    channel?.postMessage({key:nameOf(s),revision:s.revision});
  }
  const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('visual-chan-lines'):null;
  function syncProfile(p) {
    if (p.conflict || p.saveError) {
      if (p!==profile || !ready()) return;
      const conflict=p.conflict;
      showToast(conflict || '缠论全局配置未保存，已暂存于本页。'+p.saveError,{
        type:'err',actionLabel:conflict?'重新读取':'重试保存',onAction:()=>{
          if (p!==profile || !ready() || conflict!==p.conflict) return;
          if (conflict) refreshProfile(p,true); else p.retry();
        },
      });
    } else if (!p.unsaved) channel?.postMessage({owner:p.user_id,styleRevision:p.revision});
    if (p===profile) redrawDrawings();
  }
  function acceptProfile(p,data,force=false) {
    if (!force && (p.unsaved || (p.ready && p.revision>=data.revision))) return;
    Object.assign(p,{revision:data.revision,preferences:data.preferences,ready:true,unsaved:false,
      conflict:null,saveError:null,uncertain:null});
    if (p===profile) {
      STATE.draw.undo=STATE.draw.undo.filter(op=>op.op!=='chan' || !op.preferences);
      dirty();
    }
  }
  async function refreshProfile(p,force=false) {
    const before=p.tail;
    try {
      const data=await p.snapshot();
      if (before!==p.tail || data.revision<p.revision) return;
      acceptProfile(p,data,force);
      if (p===profile) redrawDrawings();
    } catch (e) { if (p===profile) info('读取缠论配置失败 · '+e.message); }
  }
  if (channel) channel.onmessage=e=>{
    const s=store,p=profile;
    if (p && p.user_id===e.data?.owner) p.tail.then(()=>{
      if (p===profile && !p.unsaved && e.data.styleRevision>p.revision) refreshProfile(p);
    });
    if (s && e.data?.key===nameOf(s)) s.tail.then(()=>{
      if (s===store && s.ready && !s.unsaved && e.data.revision>s.revision) load(true);
    });
  };
  async function load(force=false) {
    const {symbol,period,draw}=STATE;
    if (!draw?._loadedUserId || period==='intraday') return;
    const s=new ChanLines.Store(symbol,period,draw._loadedUserId,sync);
    const key=nameOf(s);
    if (!force && store && nameOf(store)===key) return;
    leave();
    if (force) draw.undo=draw.undo.filter(o=>o.op!=='chan');
    store=s;
    if (!profiles.has(s.user_id)) profiles.set(s.user_id,ChanLines.accountStore(s.user_id,syncProfile));
    const p=profile=profiles.get(s.user_id);
    // 每次读图一并读取账号配置。切图期间的迟到响应不能冲掉后续修改。
    s.onRead=data=>acceptProfile(p,data.style || {revision:0,preferences:{}});
    if (stack.length && (stack.at(-1).symbol!==symbol || stack.at(-1).owner!==s.user_id ||
        stack.at(-1).child!==period || !STATE.klineData?.segment_window)) stack.length=0;
    $('back').hidden=!stack.length;
    if (stack.length) $('back').textContent='↩ 返回'+label(stack.at(-1).period)+' · '+stack.at(-1).title;
    try {
      const draft=drafts.get(key);
      await draft?.tail;
      if (s!==store) return;
      if (draft?.unsaved && !(force && draft.conflict)) {
        store=draft;
        draft.loading=null;
        if (draft.conflict) sync(draft);
        else draft.retry();
      } else {
        await s.read();
        if (s!==store) return;
        if (draft && drafts.get(key)===draft) drafts.delete(key);
      }
      // 不同复权可以交错删除和撤销。保留本次加载的创建顺序，不能按删除时的下标插回。
      store.order=new Map(store.lines.map((line,i)=>[line.id,i]));
      if (p.conflict) syncProfile(p); else if (p.saveError) p.retry();
      if (store.lines.some(l=>l.adjust!==adjust())) info('已隐藏其他复权方式的缠论线，当前为'+basis());
      STATE.draw.chanFuture=needsFuture();
      if (STATE.draw.chanFuture && !STATE._drawnKlineWindow?.futureBars) updateChart(false);
      redrawDrawings();
    } catch (e) {
      if (s===store) {s.error=e.message;redrawDrawings();}
    }
  }
  function commit(lines,edit) {
    const s=store;
    try {
      // 删除或撤销可直接换掉跟踪者，甚至发生在重新订阅首帧之前。
      // 只交接可续接的行情，原冻结线的起点、规则和撤销前的快照各自保留。
      const prior=latest(), next=lines.at(-1), data=STATE.klineData;
      if ((!edit || edit.removed) && prior && next && prior!==next && next.adjust===prior.adjust &&
          !next.hidden && !data.segment_window && s.period.endsWith('m')) {
        const live=currentFeed(next,prior);
        if (live.preview && live.through>ChanLines.cutoff(next.snapshot)) {
          const v=liveView(next,live);
          if (v && v.result.invalidAt==null) lines[lines.length-1]={...next,snapshot:ChanLines.snapshot(v)};
        }
      }
      const previousTarget=s.loading?.line || locating || prior;
      s.save(lines);
      // 修改笔规则、样式会替换折线对象，仍可复用正在补齐的行情和退避计时。
      if (locating) locating=sameHistoryTarget(locating,selectedLine()) ? selectedLine() : null;
      const target=locating||latest();
      if (!sameHistoryTarget(previousTarget,target)) stopHistory();
      else if (s.loading) s.loading.line=target;
      drafts.set(nameOf(s),s);
      if (!latest() || latest().hidden) deactivate();
      STATE.draw.chanFuture=needsFuture();
      if (edit) {
        if (edit.added) s.order.set(edit.added.id,s.order.size);
        STATE.draw.undo.push({op:'chan',...edit,selected,scope:nameOf(s)});
        if (STATE.draw.undo.length>50) STATE.draw.undo.shift();
      }
      for (const [id,v] of views) if (!lines.includes(v.source)) views.delete(id);
      dirty();redrawDrawings();return true;
    } catch (e) { info(e.message); return false; }
  }
  function canUndo(op) {
    // 图层显隐不改变同一复权下缠论与普通画线的撤销顺序。
    if (!ready() || nameOf(store)!==op.scope) return false;
    if (op.preferences) return !profile.conflict;
    return !store.conflict && (op.added || op.removed || op.changed)?.adjust===adjust();
  }
  function undo(op) {
    if (!canUndo(op)) return;
    if (op.preferences) return setPreferences(op.preferences,false);
    // 只撤销目标线的变动。整组回滚会丢掉另一复权下后来新建的线和冻结行情。
    const lines=store.lines.slice();
    if (op.removed) {
      const rank=store.order.get(op.removed.id);
      const at=lines.findIndex(l=>store.order.get(l.id)>rank);
      const insert=at<0?lines.length:at;
      const prior=lines[insert-1], frozen=op.previous;
      // 删除最新线会临时恢复前一条的跟踪资格。撤销时只收回这次补齐的行情，
      // 保留此后独立修改的样式和笔规则。起点已重选的线须使用自己的新快照。
      if (frozen && prior?.id===frozen.id && prior.start===frozen.start)
        lines[insert-1]={...prior,snapshot:frozen.snapshot};
      lines.splice(insert,0,op.removed);
    } else {
      const at=lines.findIndex(l=>l.id===(op.added || op.changed).id);
      if (at<0) return;
      if (op.added) lines.splice(at,1);
      else {
        const restored={...lines[at]};
        for (const [key,value] of Object.entries(op.changed.before)) {
          if (value===undefined) delete restored[key];
          else restored[key]=value;
        }
        lines[at]=restored;
      }
    }
    if (!commit(lines)) {STATE.draw.undo.push(op);return;}
    if (lines.some(l=>l.id===op.selected && l.adjust===adjust())) remember(op.selected);
    selectDrawing(null);
  }
  function setPreferences(values,undo=true) {
    if (profile.conflict) return syncProfile(profile);
    const before=profile.preferences;
    try { profile.save(values); }
    catch (e) { info(e.message); return; }
    if (undo) {
      STATE.draw.undo.push({op:'chan',preferences:before,scope:nameOf(store)});
      if (STATE.draw.undo.length>50) STATE.draw.undo.shift();
    }
    dirty();redrawDrawings();
  }
  function syncSubscription() {
    // 分钟帧属于当前账号、标的和周期。增删折线只改变行情的接收者，不清空预判或重复取数。
    const s=store;
    const eligible=()=>s===store && !s.conflict && ready() && !!latest() && !latest().hidden &&
      visible() && !STATE.klineData.segment_window;
    if (!eligible() || !['5m','15m','30m','60m'].includes(s.period)) {
      if (subscription) deactivate();
      return;
    }
    if (subscription) return;
    const token=subscription={};
    const active=()=>subscription===token && eligible();
    stop=ChanLive.subscribe({symbol:s.symbol,period:s.period,user_id:s.user_id,adjust:adjust(),active,getChart:()=>STATE.klineData},
      f=>{if (active()) {frame=f; dirty();redrawDrawings();}});
  }
  function historyProgress(message='',retry=null) {
    const el=$('history-progress');
    if (!el?.firstElementChild) return;
    el.hidden=!message;
    el.firstElementChild.textContent=message;
    const button=el.lastElementChild;
    button.hidden=!retry;
    button.onclick=retry;
  }
  function stopHistory() {
    if (!store) return;
    if (store.historyTimer!=null) clearTimeout(store.historyTimer);
    store.historyTimer=null;store.historyDelay=0;
    historyProgress();
    store.waitingForChart=false;
    const pending=STATE._historyPending;
    if (pending?.chan && pending.data===store.loading?.data) cancelHistoryLoading();
    store.loading=null;
  }
  function resumeHistory() {
    if (!store?.waitingForChart) return;
    store.waitingForChart=false;
    if (ready() && visible()) {dirty();redrawDrawings();}
  }
  function sameHistoryTarget(previous,line) {
    return previous && line && !line.hidden && previous.id===line.id &&
      previous.start===line.start && previous.adjust===line.adjust;
  }
  function needsStartContext(line,data) {
    return data.minute_history && data.history_cursor && data.history_extended && !data.segment_window &&
      data.has_more && line===latest() && atStartEdge(line,data.klines);
  }
  function startPage(line,data) {
    if (!line || line.hidden || line.adjust!==adjust()) return;
    if (needsStartContext(line,data)) return 'before';
    const bars=data.klines;
    const side=line.start<bars[0]?.date ? 'before' : line.start>bars.at(-1)?.date ? 'after' : null;
    if (!side || ChanLines.indexOf(bars,line.start,STATE.period)>=0) return;
    // 下钻窗口只在明确定位时沿相应方向翻页，不启动行情跟踪。
    if (data.segment_window) return line===locating && data.segment_more?.[side] ? side : null;
    return side==='before' && data.has_more ? side : null;
  }
  async function fillHistory(s,task) {
    const {data,side}=task;
    const minute=data.minute_history && data.history_cursor && !data.segment_window;
    let failure;
    const needed=()=>s===store && s.loading===task && ready() && visible() && data===STATE.klineData &&
      task.line===(locating||latest()) && startPage(task.line,data)===side;
    // 跟踪线与手动定位共用原有分页和复权接缝检查。没有进展时退避，不能永久封住该线。
    try {
      if (minute) {
        const edge=data.klines[0].date;
        await loadMinuteHistoryTo(data,task.line.start,{
          active:needed,
          lookback:task.line===latest()?startLookback:0,
          needsPage:candidate=>startPage(task.line,candidate)===side,
          progress:n=>historyProgress('缠论补齐中 · 已加载 '+n.toLocaleString()+' 根'),
          onError:e=>{failure=e;},
        });
        if (edge!==data.klines[0].date) s.historyDelay=0;
        return;
      }
      while (needed() && !(data._historyQuotaRetryAt>Date.now())) {
        const at=side==='before'?0:-1, edge=data.klines.at(at).date;
        if (data.segment_window) await loadSegmentKlinePage(side);
        else await loadOlderKlines(false);
        if (data.klines.at(at)?.date===edge) break;
        s.historyDelay=0;
      }
    } catch (e) {
      if (minute) failure=e;
      else if (needed()) info('历史补齐失败 · '+e.message);
    } finally {
      if (s===store && s.loading===task) {
        if (minute) historyProgress();
        if (needed() && minute && STATE._foregroundLoading) {
          s.waitingForChart=true;
        } else if (needed()) {
          s.historyDelay=Math.min(60000,(s.historyDelay||750)*2);
          const retryAt=data.segment_window?data._segmentRetryAt?.[side]:data._historyRetryAt;
          const delay=Math.max(s.historyDelay,Math.max(data._historyQuotaRetryAt||0,retryAt||0)-Date.now());
          const retry=()=>{
            if (s!==store || s.historyTimer!==timer) return;
            clearTimeout(timer);
            s.historyTimer=null;
            if (minute) historyProgress();
            if (ready() && visible()) { dirty();redrawDrawings(); }
          };
          const timer=s.historyTimer=setTimeout(retry,delay);
          if (minute) {
            const quota=data._historyQuotaRetryAt>Date.now();
            const at=new Date(Date.now()+delay).toLocaleTimeString('zh-CN',{hour12:false});
            const reason=quota?'行情额度暂忙':failure?.message || '等待历史行情';
            historyProgress('缠论 · '+reason+' · '+at+' 重试',quota?null:retry);
          }
        }
        s.loading=null;dirty();redrawDrawings();
      }
    }
  }
  function ensureStart(data,active) {
    if (locating && (locating!==selectedLine() || locating.hidden || locating.adjust!==adjust())) locating=null;
    if (locating && !startPage(locating,data)) {
      const i=ChanLines.indexOf(data.klines,locating.start,STATE.period);
      locating=null;
      // 找不到同一时间槽时保持当前视窗和已存起点。定位仅调整缩放，不修改或解冻线。
      if (i>=0) {
        const zoom=chartModel()?.getComponent('dataZoom',0)?.option;
        const span=Math.min(data.klines.length-1,Math.max(4,Math.min(80,zoom?.endValue-zoom?.startValue||60)));
        const startValue=Math.max(0,Math.min(data.klines.length-1-span,i-Math.round(span/4)));
        STATE.chart.dispatchAction({type:'dataZoom',startValue,endValue:startValue+span},{silent:true});
        root.scheduleChartZoomSync?.(false);
      } else info('当前行情未覆盖原起点，已保留起点和历史快照');
    }
    const line=locating||active,side=startPage(line,data);
    if (!side) {stopHistory();return;}
    const s=store;
    // 缓存首屏可以先画快照，但不能让补页占用 _historyPending 使联网首屏被丢弃。
    if (data.minute_history && STATE._foregroundLoading) {s.waitingForChart=true;return;}
    if (s.loading && (s.loading.data!==data || s.loading.line!==line)) stopHistory();
    if (s.loading || s.historyTimer!=null) return;
    const task=s.loading={line,data,side};
    Promise.resolve().then(()=>fillHistory(s,task));
  }
  const identity=m=>[m.unit,m.level,m.kind,m.type].join('/');
  function focused(v) {
    if (!v) return null;
    const groups=ChanPanel.items(v.result);
    if (focus && groups[focus.kind]) {
      if (focus.kind==='signal' && !v.line.show.signals) return null;
      const item=groups[focus.kind].find(m=>focus.box ? ChanLines.boxKey(v,m)===focus.box :
        v.bars[ChanPanel.at(m)]?.date===focus.date &&
        identity(m)===focus.sub && (!m.start || v.bars[m.start.i]?.date===focus.start));
      return item ? {kind:focus.kind,item} : null;
    }
    for (const kind of ['signal','segment','pen','fractal','merged','center','overlap','turn']) {
      if (kind==='signal' && !v.line.show.signals) continue;
      const list=groups[kind];
      if (list.length) return {kind,item:list.at(-1)};
    }
    return null;
  }
  function choose(kind,item) {
    const v=selectedView(), bars=v?.bars;
    focus=bars && item ? {kind,date:bars[ChanPanel.at(item)]?.date,sub:identity(item),
      box:kind==='center'||kind==='overlap'?ChanLines.boxKey(v,item):undefined,
      start:item.start?bars[item.start.i]?.date:undefined}:null;
    redrawDrawings();
  }
  function select(id,hit) {
    if (selected!==id) {selectDrawing(null);compare=false;}
    selected=id; STATE.draw.chanSelected=true;
    if (selectedLine()?.adjust===adjust()) remember(id);
    if (hit && hit.kind!=='start') choose(hit.kind,hit.item);
    else focus=null;
    applyDrawPanLock(); redrawDrawings();
  }
  function prepare(ctx) {
    const data=STATE.klineData, bars=ctx.bars, tail=bars.at(-1), active=latest();
    const regions=ctx.pivots ?? Drawings.zhongshuRegions(STATE.draw.drawings || [],ctx);
    // 拖动和撤销可以原地修改端点，不能只比对画线数组的引用。
    const pivotKey=regions.length ? JSON.stringify(regions) : '';
    const stamp=[adjust(),bars.length,bars[0].date,tail.date,tail.high,tail.low,tail.close,tail.macd_hist,
      tail.partial,tail.incomplete,tail.gapBefore,tail.through,data.tail_incomplete,
      tail.macd_dif,ChanLive.indicatorsPending(data),data.meta?.server_time,data.meta?.period_close,data.meta?.bars_asof,
      !!data.segment_window,compare?selected:'',Math.floor(Date.now()/60000)].join('/');
    if (cache?.bars===bars && cache.stamp===stamp) {
      if (cache.pivotKey!==pivotKey) {
        for (const v of views.values()) ChanLines.applyPivots(v,regions);
        cache.pivotKey=pivotKey;
      }
      return;
    }
    if (store.basis && store.basis!==adjust() && store.lines.some(l=>l.adjust!==adjust()))
      info('已隐藏其他复权方式的缠论线，当前为'+basis());
    store.basis=adjust();
    STATE.draw.chanFuture=needsFuture();
    const live=currentFeed();
    cache={bars,stamp,live,pivotKey};
    const period=STATE.period;
    const rebuilt=new Map();
    for (const [offset,line] of store.lines.entries()) {
      if (line.adjust!==adjust() || line.hidden) continue;
      const follow=line===active && !data.segment_window;
      const diff=compare&&selected===line.id;
      const previous=views.get(line.id);
      let v;
      if (follow) v=liveView(line,live,diff);
      if (!v) {
        const snap=line.snapshot;
        v=previous?.source===line && !previous.live && !!previous.diff===diff?previous:
          ChanLines.view(line,ChanLines.restore(snap),period,snap?.forming,diff,data);
        if (v) v.missing=follow;
      } else v.live=true;
      if (!v) continue;
      v.source=line;
      v.line=ChanLines.effective(line,profile.preferences);
      v.ordinal=offset+1;
      v.frozen=line!==active;
      // 冻结线只和原生图对齐，预判位置及中枢取证时刻不能随另一条线的订阅状态改变。
      v.chartBars=v.live ? live.bars : live.nativeBars || live.bars;
      v.map=ChanLines.align(v.bars,v.chartBars,period,data);
      ChanLines.applyPivots(v,regions);
      rebuilt.set(line.id,v);
    }
    views=rebuilt;
    ensureStart(data,active);
    if (restoreFrom && restoreFrom.period===period && restoreFrom.symbol===STATE.symbol && restoreFrom.owner===store.user_id) {
      const back=restoreFrom, src=views.get(back.id);
      if (!store.loading) {
        restoreFrom=null;
        const same=src && src.line.adjust===back.adjust && src.result[back.kind+'s'].find(u=>u.confirmed &&
          src.bars[u.start.i].date===back.a && src.bars[u.end.i].date===back.b && u.start.p===back.pa && u.end.p===back.pb);
        if (same) select(back.id,{kind:back.kind,item:same});
        else info('原结构已变化或历史不足，下级标注已保留');
      }
    }
  }
  function panel() {
    const button=$('state'), el=$('panel');
    const line=selectedLine(), active=latest(), v=selectedView();
    button.hidden=true;
    const problem=profile?.conflict?'配置冲突 · 重新读取':profile?.saveError?'配置未保存 · 重试保存':
      store?.conflict?'同步冲突 · 重新读取':store?.saveError?'未保存 · 重试保存':'';
    if (!STATE.draw.enabled || !visible() || (!store?.lines.length && !problem)) {el.hidden=true;return;}
    if (!line || STATE.draw.tool!=='select') {
      el.hidden=true;
      if (STATE.draw.tool==='select'&&!STATE.draw.selectedId) {
        button.textContent='缠论 '+store.lines.length+'　'+(problem || (!active?'复权不同 · 暂停':active.hidden?'最新线隐藏':
          store.loading?'补齐中':views.get(active.id)?.missing?'历史不足':STATE.klineData.segment_window?'历史区间':cache?.live.message||'跟踪中'));
        button.hidden=false;
      }
      return;
    }
    let status=line.adjust!==adjust()?'复权不匹配，切回'+ChanPanel.basis[line.adjust]+'后恢复':
      line.hidden?'已隐藏':v?.missing||!v?'起点行情缺失，保留历史快照':
      line!==active?'保留冻结时的行情':STATE.klineData.segment_window?'历史区间 · 暂停实时跟踪':
      cache?.live.message || (v.result.forming?'未收盘 · 尾部结构待确认':'已按当前行情分析');
    if (problem) status=profile.conflict || store.conflict || '修改未保存，已暂存于本页，收起面板后可重试保存';
    if (focus && !focused(v)) focus=null;
    ChanPanel.render(el,{lines:store.lines,line:v?.line || line,v,open:true,focus:focused(v),active:!!v?.live,compare,
      preferences:profile.preferences,localStyle,numbers:STATE.draw.polyNumbers!==false,
      status,adjust:adjust(),target:label(next[STATE.period])});
  }
  function quote(P,ctx) {
    const q=marketStore.quotes[STATE.symbol];
    if (!q?.last_price || !MINUTE_PERIODS.includes(STATE.period) || STATE.klineData.segment_window) return;
    const day=chartQuoteDay(q), live=cache.live;
    if (day && day<live.through.slice(0,10)) return;
    const time=ChanLive.quoteTime(STATE.klineData,live,VisualMarketStore.stamp(q.timestamp));
    if (!time) return;
    const x=P.x(Math.max(ctx.n,live.bars.length)-.2);
    if (x>P.grid.right+Math.abs(P.x(1)-P.x(0))) return;
    return {price:q.last_price,time,x};
  }
  function panelBounds() {
    const el=$('panel');
    if (el?.hidden || !el?.offsetWidth) return;
    const x=el.offsetLeft,y=el.offsetTop;
    return [x,y,x+el.offsetWidth,y+el.offsetHeight];
  }
  function avoidStartHandle() {
    const el=$('panel');
    if (drag) return;
    if (el.style?.maxHeight) Object.assign(el.style,{top:'',bottom:'',maxHeight:''});
    if (!selected || sidePinned || el.hidden) return;
    const handle=hits.findLast(h=>h.id===selected && h.kind==='start' && !h.box);
    if (!handle) return;
    const {x,y}=handle;
    const covers=([l,t,r,b]=[])=>l<x+10 && r>x-10 && t<y+10 && b>y-10;
    if (!covers(panelBounds())) return;
    // 窄屏由 CSS 在上、下切换。若两侧都挡住，临时把面板限制在手柄上方或下方。
    const side=el.dataset.side || 'right';
    el.dataset.side=side==='left'?'right':'left';
    if (covers(panelBounds())) {
      el.dataset.side=side;
      const above=y,below=STATE.chart.getHeight()-y;
      Object.assign(el.style,{top:above>=below?'8px':'auto',bottom:above>=below?'auto':'8px',
        maxHeight:Math.max(0,Math.floor(Math.max(above,below)-22))+'px'});
    }
  }
  function handleLeft(P,v) {
    const palette=document.getElementById('draw-palette');
    if (!palette?.offsetWidth) return;
    const y=Math.max(P.grid.top+7,Math.min(P.grid.bottom-7,P.y(v.bars[v.result.start].low)+12));
    if (palette.offsetTop<=y+7 && palette.offsetTop+palette.offsetHeight>=y-7)
      return palette.offsetLeft+palette.offsetWidth+4;
  }
  function paint(c,P,ctx,snapshot=false,boxes=STATE.draw._hoverBoxes,deferHandle) {
    if (!snapshot) hits=[];
    if (!ready() || !store.lines.length || !visible()) {
      if (!snapshot) panel();
      if (ready() && restoreFrom?.period===STATE.period && restoreFrom.symbol===STATE.symbol && !store.lines.length) {
        restoreFrom=null;info('原缠论线已删除，下级标注已保留');
      }
      return;
    }
    syncSubscription();prepare(ctx);
    if (!snapshot) panel();
    const panelRect=snapshot?undefined:panelBounds();
    // 共用主图标题和均线图例的占位，避免密集的中枢、指标标签覆盖读数。
    const colors=C(),occupied=(boxes||[]).map(b=>[b.left,b.top,b.right,b.bottom]);
    if (!snapshot && STATE._tagSlots) {
      for (const b of priceTagBoxes(c,P)) occupied.push([b.left,b.top,b.right,b.bottom]);
    }
    const reserved=occupied.length;
    const axis=STATE.draw._chanMacd;
    const rect=axis>0 && chartModel()?.getComponent('grid',axis)?.coordinateSystem?.getRect();
    const macd=rect?{top:rect.y,bottom:rect.y+rect.height,y:value=>STATE.chart.convertToPixel({yAxisIndex:axis},value)}:null;
    const ordered=[...views.values()].sort((a,b)=>Number(a.line.id===selected)-Number(b.line.id===selected));
    for (const v of ordered) {
      const isSelected=!snapshot && selected===v.line.id;
      // 冻结快照可以向左外推笔段以便裁切，但起点必须落在主图同一个真实时间槽。
      const anchor=!snapshot && STATE.draw.enabled && ctx.bars[v.map(v.result.start)];
      const edit=!!anchor && ChanLines.slot(anchor.date,v.period)===ChanLines.slot(v.line.start,v.period);
      c.save();
      if (!snapshot && selectedView()?.line.show.dim && !isSelected) c.globalAlpha=.25;
      ChanOverlay.paint(c,P,v,{selected:isSelected,focus:isSelected&&focus?focused(v):null,
        bg:colors.bg,text:colors.tipText,up:colors.upText||colors.up,down:colors.downText||colors.down,occupied,reserved,macd,
        panelRect,deferHandle:isSelected?deferHandle:null,
        handleLeft:isSelected && edit ? handleLeft(P,v) : undefined,
        hits:!snapshot&&STATE.draw.enabled?hits:null,edit,numbers:STATE.draw.polyNumbers,
        quote:v.live&&!v.missing&&!snapshot?quote(P,ctx):null});
      c.restore();
    }
    if (boxes) for (let i=reserved;i<occupied.length;i++) {
      const [left,top,right,bottom]=occupied[i];
      boxes.push({left,top,right,bottom});
    }
    if (snapshot) return;
    if (drag && drag.index!=null) {
      c.save();c.strokeStyle=colors.tipText;c.setLineDash([3,4]);c.beginPath();
      c.moveTo(P.x(drag.index),P.grid.top);c.lineTo(P.x(drag.index),P.grid.bottom);c.stroke();c.restore();
    }
    if (panelRect) {
      avoidStartHandle();
      if (panelBounds()?.some((v,i)=>v!==panelRect[i])) redrawDrawings();
    }
  }
  function saveLine(line,delta) {
    // 只记录本次真正写入的字段。行情会在两次手动操作之间自动更新。
    const before={};
    for (const key of Object.keys(delta)) if (!Object.is(line[key],delta[key])) before[key]=line[key];
    if (!Object.keys(before).length) return true;
    const change={...line,...delta};
    const changed={id:line.id,adjust:line.adjust,before};
    return commit(store.lines.map(l=>l===line?change:l),{changed});
  }
  function place(index) {
    if (store?.conflict) return sync(store);
    if (!ready()) {
      if (store?.error) load(true);
      info('正在读取缠论线，请稍后再点'); return;
    }
    const data=STATE.klineData,bars=data.klines;
    if (!bars[index]) {info('请在已有 K 线上选择起点');return;}
    const start=bars[index].date;
    if (reposition) {
      const l=store.lines.find(l=>l.id===reposition);
      if (!l || l.adjust!==adjust()) return;
      if (moveStart(l,start)) {setDrawTool('select');select(l.id);}
      return;
    }
    const line=ChanLines.create(Drawings.uid(),start,adjust(),0);
    const live=currentFeed();
    const v=liveView(line,live);
    if (!v || v.result.invalidAt!=null) {info('起点行情不完整，请补齐后重试');return;}
    line.snapshot=ChanLines.snapshot(v);
    const all=store.lines.slice(),current=last();
    // 创建顺序决定跟踪资格，编辑起点或改样式均不改变顺序。
    if (current) all[all.length-1]=freeze(current,live);
    if (commit([...all,line],{added:line})) {
      setDrawTool('select');select(line.id);
      $('panel').dataset.side=index>Math.round(drawMapper()?.idxAt(STATE.chart.getWidth()*.6))?'left':'right';
    }
  }
  function moveStart(line,start) {
    const period=STATE.period;
    let bars,forming;
    // 操作可能早于下一次重绘。暂停跟踪或不能续接的线仍按它自己的冻结行情重算。
    const live=line===latest() && !line.hidden && !STATE.klineData.segment_window ? currentFeed() : null;
    if (live && live.through>=ChanLines.cutoff(line.snapshot)) {
      bars=live.bars;forming=live.forming||live.indicatorsPending;
    } else {
      const from=ChanLines.indexOf(STATE.klineData.klines,start,period);
      const frozen=ChanLines.restore(line.snapshot);
      if (!frozen.length || ChanLines.slot(start,period)>ChanLines.slot(frozen.at(-1).date,period)) {
        info('起点不能晚于冻结时间');return false;
      }
      const join=ChanLines.indexOf(STATE.klineData.klines,frozen[0].date,period);
      // 新起点也可能恰好落在旧快照最左侧的两根预热柱。只补缺少的前驱，不覆盖冻结行情。
      const begin=Math.max(0,from-startLookback);
      bars=from>=0 && join>begin ? STATE.klineData.klines.slice(begin,join).concat(frozen) : frozen;
      forming=line.snapshot.forming;
    }
    const changed=bars && ChanLines.view({...line,start},bars,period,forming,false,STATE.klineData);
    if (!changed) {info('起点与历史快照之间缺少行情');return false;}
    focus=null;
    return saveLine(line,{start,snapshot:ChanLines.snapshot(changed)});
  }
  function pick(info,radius) {
    return ready() && visible() && ChanOverlay.hit(hits,info.px,info.py,radius);
  }
  function down(info,ordinary,radius) {
    const h=pick(info,radius);
    const start=h?.kind==='start' && h.id===selected;
    if (!h || (!start && ordinary && (ordinary.hit.part.startsWith('h') ||
        (!ordinary.hit.rect && (h.box || h.dist>=ordinary.hit.dist))))) return false;
    select(h.id,h);
    if (h.kind==='start') {
      // 只补偿按下位置和手柄圆心的偏差，不能把工具栏挤开的距离带入新落点。
      const center=!h.box && Number.isFinite(h.x) ? info.P?.idxAt(h.x) :
        ChanLines.indexOf(STATE.klineData.klines,selectedLine().start,STATE.period);
      drag={id:h.id,x:info.px,offset:Number.isFinite(center-info.idxF)?center-info.idxF:0};
    }
    return true;
  }
  function move(info) {
    if (!drag) return false;
    const index=Math.abs(drag.x-info.px)<=3 ? null :
      Math.min(info.ctx.n-1,Math.max(0,Math.round(info.idxF+drag.offset)));
    if (index!==drag.index) {
      drag.index=index;
      redrawDrawings();
    }
    return true;
  }
  function up(e) {
    if (!drag) return false;
    // 末次移动可能被浏览器合并，松手位置才是最终落点。
    const final=e && drawPointer(e);
    if (final) move(final);
    const {index,id}=drag;
    drag=null;
    const date=STATE.klineData?.klines[index]?.date;
    if (date && selected===id && ChanLines.slot(date,STATE.period)!==ChanLines.slot(selectedLine().start,STATE.period))
      moveStart(selectedLine(),date);
    redrawDrawings(); return true;
  }
  function copy(v,type) {
    const d=ChanLines.poly(v,type),dr=STATE.draw;
    if (!d) return info(v.result[type].some(u=>u.confirmed)?
      '已确认结构之间有行情缺口，请补齐数据后再复制':'还没有可复制的已确认端点');
    if (dr.drawings.length>=500 || new Blob([JSON.stringify([...dr.drawings,d])]).size>512*1024)
      return info('副本超过普通画线容量，未执行复制');
    if (d.points.some(p=>ChanLines.indexOf(STATE.klineData.klines,p.t,STATE.period)<0))
      return info('请先加载覆盖所有端点的行情');
    dr.drawings.push(d);
    dr.undo.push({op:'add',id:d.id});
    if (dr.undo.length>50) dr.undo.shift();
    selectDrawing(d.id);scheduleSave();redrawDrawings();
    showToast('已复制为普通折线，原缠论线保留');
  }
  function remove() {
    const l=selectedLine();
    if (!l) return false;
    const prev=store.lines.at(-2);
    const previous=l===last() && prev?.snapshot ?
      {id:prev.id,start:prev.start,snapshot:prev.snapshot} : null;
    if (commit(store.lines.filter(other=>other!==l),{removed:l,previous})) {
      selectDrawing(null);
    }
    return true;
  }
  function locateCenter(v) {
    const z=ChanPanel.targetCenter(v.result,focused(v));
    if (!z) return;
    const a=v.map(z.from),b=v.map(z.to),n=STATE.klineData.klines.length;
    if (!Number.isFinite(a+b) || b<0 || a>=n) return info('当前行情未覆盖中枢区间，请先加载对应历史');
    choose('center',z);
    if (ChanLines.boxStyle(v,z).hidden && !editBox(v,z,'reveal')) return;
    const pad=Math.max(3,Math.ceil((b-a+1)/6));
    let startValue=Math.max(0,a-pad),endValue=Math.min(n-1,b+pad);
    // 侧栏会覆盖画布。按实际遮挡比例给该侧留出空间，窄屏底部面板不参与横向换算。
    const panel=$('panel'),rect=panel.getBoundingClientRect?.();
    const grid=rect && drawMapper()?.grid;
    if (grid) {
      const origin=STATE.chart.getDom().getBoundingClientRect().left;
      const left=panel.dataset.side==='left',width=grid.right-grid.left;
      const covered=(left?rect.right-origin-grid.left:grid.right+origin-rect.left)+12;
      if (covered>0 && covered<width*.55) {
        const extra=span=>Math.ceil(span*covered/(width-covered));
        if (left) startValue=Math.min(startValue,Math.max(0,a-extra(endValue-a+1)));
        else endValue=Math.max(endValue,Math.min(n-1,b+extra(b-startValue+1)));
      }
    }
    STATE.chart.dispatchAction({type:'dataZoom',startValue,endValue});
  }
  // 一个框的颜色和隐藏互相独立。只有「显示并定位」会同时打开此线的图层与级别。
  function editBox(v,z,op,color) {
    const l=v.source, key=ChanLines.boxKey(v,z), own={...l.boxes?.[key]};
    const delta={};
    if (op==='reveal') {
      const {line}=v, overrides={...l.overrides};
      if (!line.show.centers) overrides.centers=true;
      if (line.levels.includes(z.level)) overrides['level-'+z.level]=true;
      if (!line.show.centers || line.levels.includes(z.level)) delta.overrides=overrides;
      delete own.hidden;
    } else if (op==='box-toggle') {
      if (own.hidden) delete own.hidden;
      else own.hidden=true;
    } else if (op==='box-reset') {
      if (!own.color) return;
      delete own.color;
    } else if (op==='box-color' && /^#[0-9a-f]{6}$/i.test(color) && color!==own.color) own.color=color;
    else return;
    if (l.boxes?.[key] || Object.keys(own).length) {
      const boxes={...l.boxes};
      if (Object.keys(own).length) boxes[key]=own;
      else delete boxes[key];
      delta.boxes=Object.keys(boxes).length?boxes:undefined;
    }
    return saveLine(l,delta);
  }
  function styleAction(key,l,v) {
    if (key==='scope-global' || key==='scope-local') {
      localStyle=key==='scope-local';redrawDrawings();return;
    }
    if (key.startsWith('follow-')) {
      if (localStyle) {
        const {show,levels,width,color,overrides}=ChanLines.follow(l,key==='follow-all'?null:key.slice(7));
        saveLine(l,{show,levels,width,color,overrides});
      }
      return;
    }
    const target=localStyle ? v.line : ChanLines.effective(ChanLines.defaults,profile.preferences);
    let field,value;
    if (key.startsWith('pin-') && localStyle) {
      field=key.slice(4);value=ChanLines.styleValue(target,field);
    } else if (key.startsWith('color-')) {
      field='color';value=ChanLines.colors[Number(key.slice(6))];
    } else if (key==='width') {
      field='width';value=target.width===2?1:2;
    } else if (key.startsWith('layer-') || key.startsWith('level-')) {
      field=key.startsWith('layer-')?key.slice(6):key;
      value=!ChanLines.styleValue(target,field);
    } else return;
    if (localStyle) {
      if (l.overrides?.[field]!==value) saveLine(l,{overrides:{...l.overrides,[field]:value}});
    } else if (profile.preferences[field]!==value) setPreferences({...profile.preferences,[field]:value});
  }
  function action(key) {
    const l=selectedLine(),v=selectedView();
    if (!l || !ready()) return;
    if (key==='side') {
      const el=$('panel');el.dataset.side=el.dataset.side==='left'?'right':'left';
      sidePinned=true;redrawDrawings();
    } else if (key==='close') selectDrawing(null);
    else if (key==='delete') remove();
    else if (key==='hidden') {
      saveLine(l,{hidden:!l.hidden,snapshot:freeze(l).snapshot});
    } else if (key==='locate-start') {
      locating=l;sidePinned=false;dirty();redrawDrawings();
    } else if (key==='relocate') {
      setDrawTool('chan');reposition=l.id;showToast('点选新的分析起点，Esc 取消');
    } else if (key==='new'||key==='old') {
      if (l.rule!==key) {focus=null;saveLine(l,{rule:key});}
    } else if (key==='locate-center' && v) locateCenter(v);
    else if (key==='show-overlaps' && v?.result.overlaps.length) {
      choose('overlap',v.result.overlaps.at(-1));
      saveLine(l,{overrides:{...l.overrides,overlaps:true}});
    }
    else if (key.startsWith('box-') && v) {
      const f=focused(v);
      if (f?.kind==='center'||f?.kind==='overlap') editBox(v,f.item,key);
    } else if (key.startsWith('signal-') && v?.line.show.signals) {
      const s=v.result.signals[Number(key.slice(7))];
      if (s) choose('signal',s);
    } else if (key==='compare') {compare=!compare;dirty();redrawDrawings();}
    else if (key.startsWith('copy-') && v) copy(v,key.slice(5));
    else if (key==='drill' && v) drill(v);
    else if (v) styleAction(key,l,v);
  }
  root.addEventListener?.('online',()=>{if (ready()) {store.retry();profile.retry();}});
  function init() {
    $('state').onclick=()=>{
      if (!ready()) return;
      if (profile.conflict) refreshProfile(profile,true);
      else if (profile.saveError) profile.retry();
      else if (store.conflict) load(true);
      else if (store.saveError) store.retry();
      else if (last()) select(preferredLine().id);
    };
    $('back').onclick=back;
    const panel=$('panel');
    panel.addEventListener?.('toggle',e=>{
      if (e.target.dataset.detail==='layers' && !e.target.open && localStyle) {
        localStyle=false;redrawDrawings();
      }
    },true);
    panel.onclick=e=>{const key=e.target.closest('[data-act]')?.dataset.act;if (key) action(key);};
    panel.onchange=e=>{
      if (!ready()) return;
      const type=e.target.dataset.select;
      if (type==='line') {select(store.lines[e.target.value].id);return;}
      const v=selectedView();
      if (!v) return;
      if (type==='box-color') {
        const f=focused(v);
        if (f?.kind==='center'||f?.kind==='overlap') editBox(v,f.item,type,e.target.value);
        return;
      }
      const kind=panel.querySelector('[data-select=kind]').value;
      const list=ChanPanel.items(v.result)[kind];
      const initial=kind==='center'?ChanPanel.targetCenter(v.result)||list.at(-1):list.at(-1);
      choose(kind,type==='kind'?initial:list[e.target.value]);
    };
  }
  async function drill(v) {
    const s=store, {period,symbol,user_id:owner}=s,target=next[period],f=focused(v);
    if (!target || !f || !['pen','segment'].includes(f.kind) || !f.item.confirmed || request) return;
    const {start,end}=f.item,a=v.bars[start.i].date,b=v.bars[end.i].date;
    const zoom=chartModel()?.getComponent('dataZoom',0)?.option;
    const entry={period,symbol,owner,child:target,adjust:v.line.adjust,id:v.line.id,a,b,pa:start.p,pb:end.p,
      kind:f.kind,title:ChanPanel.itemTitle(f.kind,f.item),data:STATE.klineData,
      zoom:zoom && {startValue:zoom.startValue,endValue:zoom.endValue}};
    if (target.endsWith('m') && a.slice(0,10)<minuteHistoryStart(symbol)) return info('分钟区间已超出行情源最近 365 天的范围');
    const req=request=new AbortController();
    const current=()=>{
      if (store!==s || !ready() || s.conflict || req.signal.aborted || selectedLine()!==v.source) return false;
      if (s.unsaved) throw Error('缠论折线尚未同步，请先重试保存');
      const now=selectedView(),check=focused(now);
      if (check?.kind!==entry.kind) return false;
      const u=check.item;
      if (!u.confirmed || now.bars[u.start.i].date!==a || now.bars[u.end.i].date!==b ||
          u.start.p!==entry.pa || u.end.p!==entry.pb || u.number!==f.item.number)
        throw Error('来源已变化，请重新选择已确认的结构');
      return true;
    };
    try {
      flushPendingSave();
      await Promise.all([s.tail,...pendingDrawingWrites(symbol)]);
      if (!current()) return;
      if ([period,target].some(p=>drawingDrafts.has(owner+':'+symbol+':'+p)))
        throw Error('画线尚未同步，请重新加载或重试保存');
      let data=await fetchSegmentKlines(symbol,target,entry.adjust,period,[a,b],false,req.signal,false,true);
      if (!current()) return;
      const bounds=Drawings.drillBounds(data);
      const {rectangle,created}=await s.drill({...bounds,line_id:entry.id,kind:entry.kind,number:f.item.number,
        start:a,end:b,direction:f.item.dir},req.signal);
      if (!current()) return;
      const [first,last]=drillRectangleDates(rectangle);
      if (ChanLines.slot(first,target)!==ChanLines.slot(bounds.first,target) ||
          ChanLines.slot(last,target)!==ChanLines.slot(bounds.last,target)) {
        // 已手调的子框按当前位置跳转，不用父周期的起止 K 线重新覆盖。
        data=await fetchSegmentKlines(symbol,target,entry.adjust,period,[first,last],true,req.signal,false,true);
        if (!current()) return;
      }
      stack.push(entry);request=null;
      switchPeriod(target,{data,ownerId:owner,addedId:created?rectangle.id:null});
      if (data.meta?.adjust!==entry.adjust)
        info(ChanPanel.basis[entry.adjust]+' → '+(ChanPanel.basis[data.meta?.adjust]||'复权未知')+'，仅按时间定位区间');
    } catch (e) {if (!req.signal.aborted) info('下钻失败 · '+e.message);}
    finally {if (request===req) request=null;}
  }
  function back() {
    const entry=stack.pop();
    if (!entry || entry.owner!==store?.user_id || entry.symbol!==STATE.symbol || entry.child!==STATE.period) return;
    restoreFrom=visible()?entry:null;
    switchPeriod(entry.period,{data:entry.data,ownerId:entry.owner});
    if (Number.isInteger(entry.zoom?.startValue)) STATE.chart.dispatchAction({type:'dataZoom',...entry.zoom});
    if (!entry.data.segment_window) fetchData({silent:true,retainPanels:true});
  }
  function capture() {
    if (!ready() || !visible()) return [];
    const slot=t=>ChanLines.slot(t,STATE.period);
    return store.lines.filter(l=>l.adjust===adjust()&&!l.hidden).map(l=>{
      const config=ChanLines.settings(ChanLines.effective(l,profile.preferences));
      if (STATE.draw.polyNumbers===false) config.show.numbers=false;
      const v=views.get(l.id);
      if (v) config.start=v.bars[v.result.start].date;
      // 临时传给截取工具。复用画面上的实际投影，不按相邻日期猜测缺失、休市或未对齐的槽。
      if (v && STATE.period.endsWith('m')) {
        const tail=STATE.klineData.klines.length-1;
        for (let i=v.result.closed+1;i<v.bars.length;i++) {
          const at=v.map(i), bar=v.bars[i];
          if (at>=tail && bar.through)
            (config.previewTimes ||= []).push([at-tail,bar.date,bar.through]);
        }
      }
      if (l!==last()) {
        config.until=l.snapshot?.rows?.at(-1)?.[0];
        const gaps=ChanLines.frozenGaps(l.snapshot,v);
        if (gaps.length) config.frozenGaps=gaps;
        // 选区和预读边界尚未确定，先交给截取工具，按最终写入稿件的行情做差分。
        if (config.until) {
          const {rows,partialCount=0}=l.snapshot;
          const joins=ChanLines.frozenJoins(l.snapshot,STATE.period,v);
          if (joins) config.frozenJoins=joins;
          const origin=slot(config.start);
          config.frozenPrefix=rows.slice(0,2).map(r=>r[0]).filter(t=>slot(t)<origin);
          if (rows.length>partialCount) config.frozenOverrides=rows.slice(0,rows.length-partialCount)
            .map(([date,high,low,hist,dif])=>[date,high,low,hist??null,dif??null]);
        }
        // 未完成柱在盘中可能改价、换标或补齐指标。各周期都用冻结时的输入，
        // through 只描述分钟柱的实际进度，不能用它判断是否需要保留行情。
        if (l.snapshot?.partialCount>0) {
          const {rows,partialCount,macdPending,through}=l.snapshot;
          const first=rows.length-partialCount, times=new Map(through);
          config.partialFrom=rows[first][0];
          if (macdPending) config.macdPending=true;
          config.frozenBars=rows.slice(first).map(([date,high,low,hist,dif],i)=>{
            const row=[date,high,low,hist??null,dif??null];
            if (times.has(first+i)) row.push(times.get(first+i));
            return row;
          });
        }
      }
      return config;
    });
  }
  function tip(idx) {
    if (!ready() || !visible() || store.basis!==adjust()) return '';
    return ChanTooltip.format(views.values(),idx);
  }
  function pivotMembers(id) {
    if (!ready() || !visible() || store.basis!==adjust()) return [];
    const rows=[];
    for (const v of views.values()) {
      const pens=v.pivotPens?.get(id);
      if (pens?.length) rows.push({number:v.ordinal,color:v.line.color,pens});
    }
    return rows;
  }
  root.ChanDraw={load,leave,deselect,cancel,dirty,paint,init,place,pick,down,move,up,remove,canUndo,undo,capture,tip,beforeAdjust,
    pivotMembers,setVisible,resumeHistory,historyRetryPending:()=>store?.historyTimer!=null && ready() && visible(),
    quoteChanged:()=>{if (last()&&visible()) redrawDrawings();},
    suspend,hasSelection:()=>!!selected};
})(globalThis);
