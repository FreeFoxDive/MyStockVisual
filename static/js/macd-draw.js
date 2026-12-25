/* 看盘页的统计圈。使用图上实际的 MACD 序列，让图层、详情和截取共用同一数据口径。 */
(function(root) {
  'use strict';
  const drafts=new Map();
  let store,ui,mode='range',picker,channel;
  const key=s=>[s.user_id,s.symbol,s.period].join(':');
  const adjust=()=>STATE.klineData?.meta?.adjust||(STATE.period.endsWith('m')?'forward':STATE.adjust);
  const current=s=>s && s===store && s.user_id===STATE.draw._loadedUserId &&
    s.symbol===STATE.symbol && s.period===STATE.period;
  const ready=()=>current(store)&&store.ready&&STATE.klineData?.symbol===store.symbol&&
    STATE.klineData.period===store.period;
  const items=()=>store.items.filter(item=>item.adjust===adjust());
  const info=msg=>showToast(msg,{type:'warn'});
  function sync(s) {
    if (s.conflict||s.saveError) {
      if (current(s)) {
        const conflict=s.conflict;
        showToast(conflict||'MACD 椭圆未保存，修改已暂存于本页。'+s.saveError,{
          type:'err',actionLabel:conflict?'重新读取':'重试保存',
          onAction:()=>{if (current(s)) conflict?load(true):s.retry();},
        });
      }
    } else if (!s.unsaved) {
      if (drafts.get(key(s))===s) drafts.delete(key(s));
      channel?.postMessage({key:key(s),revision:s.revision});
    }
  }
  function suspend() {
    ui?.suspend();
    if (picker) picker.hidden=true;
  }
  function leave() {suspend();store=null;}
  const hasMore=data=>data.segment_window ? data.segment_more?.before : data.has_more;
  async function fillHistory(s,data,basis) {
    // 同周期切复权会沿用 store。按实际行情窗口去重，旧窗口的迟到请求不能挡住新窗口。
    const history=s.history ||= new WeakMap();
    const active=()=>current(s)&&STATE.klineData===data&&adjust()===basis&&(!STATE.adjust||STATE.adjust===basis);
    const minute=data.minute_history&&!data.segment_window;
    // 同一帧的缠论补页在微任务中启动，先让它登记共享任务。
    if (minute) await Promise.resolve();
    while (active()&&hasMore(data)) {
      if (minute && (STATE._foregroundLoading || data._historyQuotaRetryAt>Date.now() ||
          globalThis.ChanDraw?.historyRetryPending?.() ||
          !STATE.draw.visible || !document.getElementById('chk-macd').checked)) return;
      const previous=history.get(data);
      if (previous?.basis===basis && previous.loading) return;
      const target=MacdEllipses.historyTarget(items(),data.klines,s.period,data.segment_window);
      if (!target) return;
      const first=data.klines[0].date;
      if (previous?.basis===basis && previous.first===first && previous.target===target) return;
      const request={basis,first,target,loading:true};
      history.set(data,request);
      try {
        const pending=STATE._historyPending;
        if (minute && pending?.chan && pending.data===data) {
          await pending.done;
          // 共享任务不消耗统计圈自己的尝试。缠论收尾时才会登记退避并重绘，
          // 等那次绘制再判断缺口，取消任务则直接重新检查当前窗口。
          if (history.get(data)!==request) return;
          history.delete(data);
          if (!pending.controller?.signal.aborted) return;
          continue;
        } else await loadOlderKlines(false);
      } catch(e) {
        if (active()) info('MACD 椭圆历史未补齐 · '+e.message);
        return;
      } finally {
        request.loading=false;
      }
      if (history.get(data)!==request) return;
      if (active() && data.klines[0]?.date===first) {
        // 未前进时保留去重键，避免每次鼠标移动都重试。用户仍可用原有补页按钮重试。
        if (!hasMore(data)) redrawDrawings();
        return;
      }
      history.delete(data);
    }
  }
  async function load(force=false) {
    const {symbol,period,draw}=STATE;
    if (!draw._loadedUserId||period==='intraday') return;
    const s=new MacdEllipses.Store(symbol,period,draw._loadedUserId,sync);
    const id=key(s);
    if (!force&&store&&key(store)===id) return;
    leave();
    store=s;
    if (force) draw.undo=draw.undo.filter(op=>op.op!=='macd');
    try {
      const draft=drafts.get(id);
      await draft?.tail;
      if (!current(s)) return;
      if (draft?.unsaved&&!(force&&draft.conflict)) {
        store=draft;
        if (draft.conflict) sync(draft);else draft.retry();
      } else {
        await s.read();
        if (!current(s)) return;
        if (draft&&drafts.get(id)===draft) drafts.delete(id);
      }
      redrawDrawings();
    } catch(e) {
      if (current(s)) {
        s.error=e.message;
        showToast('MACD 椭圆读取失败',{type:'warn',actionLabel:'重试',onAction:()=>{if (current(s)) load(true);}});
      }
    }
  }
  function save(next) {
    try {
      store.save(next);
      drafts.set(key(store),store);
      return true;
    } catch(e) {info(e.message);return false;}
  }
  function commit(next,prev) {
    if (!ready()||!STATE.draw.visible||(prev||next).adjust!==adjust()) return false;
    const list=store.items.slice(),i=prev?list.findIndex(it=>it.id===prev.id):list.length;
    if (i<0||prev&&list[i]!==prev) return false;
    list.splice(i,prev?1:0,...(next?[next]:[]));
    if (!save(list)) return false;
    const undo=STATE.draw.undo;
    undo.push({op:'macd',prev,next,i,scope:key(store)});
    if (undo.length>50) undo.shift();
    return true;
  }
  function undo(op) {
    if (!canUndo(op)) return;
    const list=store.items.slice();
    const i=op.next?list.findIndex(it=>it.id===op.next.id):Math.min(op.i,list.length);
    if (i<0) return;
    list.splice(i,op.next?1:0,...(op.prev?[op.prev]:[]));
    if (!save(list)) {STATE.draw.undo.push(op);return;}
    ui.clear();redrawDrawings();
  }
  function canUndo(op) {
    return ready()&&op.scope===key(store)&&(op.prev||op.next).adjust===adjust();
  }
  function init() {
    if (ui) return;
    const host=document.getElementById('chart-wrap');
    ui=MacdEllipseUI.create({host,commit,notify:info,refresh:()=>redrawDrawings(),finish:()=>setDrawTool('select')});
    picker=document.createElement('div');
    picker.className='me-tools me-new';picker.hidden=true;
    picker.innerHTML='<div><strong>MACD 圈选</strong><select aria-label="新椭圆统计方式">'+
      '<option value="range">区间同色</option><option value="wave">连续同色段</option><option value="both">红绿分算</option></select>'+
      '<span>零轴上方选红柱，下方选绿柱</span></div>';
    picker.querySelector('select').onchange=e=>{
      mode=e.target.value;
      picker.querySelector('span').textContent=mode==='wave'?'点选波段内任意一根柱':
        mode==='both'?'横向拖选，红绿柱分别累计':'零轴上方选红柱，下方选绿柱';
    };
    host.appendChild(picker);
    if (root.BroadcastChannel) {
      channel=new BroadcastChannel('visual-macd-ellipses');
      channel.onmessage=e=>{
        if (ready()&&e.data?.key===key(store)&&!store.unsaved&&e.data.revision>store.revision) load(true);
      };
    }
  }
  function prepare() {
    if (!STATE.draw.visible) {info('请先显示画线');return false;}
    if (!ready()||store.conflict) {
      if (store?.conflict) sync(store);
      else {
        if (store?.error||!store) load(true);
        info('正在读取 MACD 椭圆，请稍后再试');
      }
      return false;
    }
    const check=document.getElementById('chk-macd');
    if (!check.checked) {check.checked=true;onConfigChange();}
    mode='range';picker.querySelector('select').value=mode;
    picker.querySelector('span').textContent='零轴上方选红柱，下方选绿柱';
    return true;
  }
  function frameData() {
    const data=STATE.klineData,live=ChanLive.merge(data);
    return {bars:data.klines,period:STATE.period,adjust:adjust(),items:items(),calendar:data,hasMore:hasMore(data),
      forming:live.forming,pending:live.indicatorsPending};
  }
  function paint(g,P,exporting=false) {
    if (!ui) return;
    const axis=STATE.draw._chanMacd;
    const rect=axis>0&&chartModel()?.getComponent('grid',axis)?.coordinateSystem?.getRect();
    if (!P||!ready()||!STATE.draw.visible||!rect||!document.getElementById('chk-macd').checked) {
      if (!exporting) suspend();
      return;
    }
    const grid={left:rect.x,top:rect.y,right:rect.x+rect.width,bottom:rect.y+rect.height};
    if (!exporting) {
      picker.hidden=!STATE.draw.enabled||STATE.draw.tool!=='macdEllipse'||ui.dragging();
      if (!picker.hidden) {
        picker.style.right=Math.max(P.W-grid.right,8)+'px';
        picker.style.top=Math.max(4,grid.top-picker.offsetHeight-4)+'px';
      }
    }
    if (!store.items.length&&!STATE.draw.enabled&&!exporting) {ui.suspend();return;}
    const f=frameData();
    if (!exporting && f.items.length && f.hasMore) fillHistory(store,STATE.klineData,f.adjust);
    const tools=!exporting && STATE.draw.enabled && document.getElementById('draw-palette');
    if (tools?.offsetWidth && tools.offsetTop+tools.offsetHeight>grid.top) {
      f.palette={left:tools.offsetLeft,right:tools.offsetLeft+tools.offsetWidth,
        top:tools.offsetTop,bottom:tools.offsetTop+tools.offsetHeight};
    }
    const colors=C();
    ui.paint(g,{...f,grid,x:P.x,idx:P.idxAt,y:value=>STATE.chart.convertToPixel({yAxisIndex:axis},value),
      mode,up:colors.up,down:colors.down,dark:STATE.theme==='dark',occupied:STATE.draw._hoverBoxes,
      inset:STATE.draw.enabled?54:0},exporting);
  }
  function snapshot() {
    if (!ready()||!STATE.draw.visible) return [];
    const f=frameData();
    // 在过滤缺数圈和裁切选区之前记下实际参照。仅供截取时核对，不写入原图或复盘包。
    const views=MacdEllipses.analyze(f.items,f.bars,f);
    return views.filter(v=>!v.incompleteWave).map(v=>{
      const {item,first,last}=v, autoRefs={};
      for (const side of ['red','green']) {
        if (!item.refs?.[side] && v[side]?.refId) autoRefs[side]=v[side].refId;
      }
      return {...item,refs:{...item.refs},autoRefs,start:f.bars[first].date,end:f.bars[last].date};
    });
  }
  function owns(e) {
    const {tool,visible,enabled,draft}=STATE.draw;
    if (!ready()||!enabled||!visible||draft||!['macdEllipse','select'].includes(tool)) return false;
    return !!ui?.owns(e.offsetX,e.offsetY,tool==='macdEllipse',e.event?.pointerType==='touch');
  }
  function down(e) {
    if (!owns(e)) return false;
    if (STATE.draw.selectedId||STATE.draw.chanSelected||STATE.draw.boxSelected) selectDrawing(null);
    return ui.down(e.offsetX,e.offsetY,STATE.draw.tool==='macdEllipse',e.event?.pointerType==='touch',mode);
  }
  function tip(index) {
    const text=ready()&&STATE.draw.visible&&ui?.tip(index);
    return text?'<div class="me-tip">'+escHtml(text).replaceAll('\n','<br>')+'</div>':'';
  }
  root.addEventListener?.('online',()=>{if (ready()) store.retry();});
  root.MacdDraw={load,leave,prepare,init,paint,undo,canUndo,owns,down,tip,suspend,snapshot,
    exportPaint:g=>paint(g,drawMapper(),true),
    clear:()=>ui?.clear(),cancel:()=>ui?.cancel(),remove:()=>ui?.remove(),
    selected:()=>ui?.selected(),dragging:()=>ui?.dragging(),
    move:e=>ui?.move(e.offsetX,e.offsetY),up:e=>ui?.up(e?.offsetX,e?.offsetY),
    quoteChanged(){if (ready()&&store.items.length&&STATE.draw.visible) redrawDrawings();}};
})(globalThis);
