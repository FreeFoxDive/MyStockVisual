(function () {
  'use strict';
  const $ = k => document.getElementById(k);
  const io=ReviewIO, replay=ReviewReplay;
  const state=window.ReviewApp={load,online};
  const periods={'1m':'1 分钟','5m':'5 分钟','15m':'15 分钟','30m':'30 分钟','60m':'60 分钟','1d':'日线','1w':'周线','1M':'月线'};
  const studies={ma:'均线',annualMa:'年线',boll:'BOLL',volume:'成交量',macd:'MACD',kdj:'KDJ',rsi:'RSI',
    volumeMa:'量均线',impulse:'动力系统',channel:'ATR 通道',cross:'金叉死叉',
    atr:'ATR',obv:'OBV',wr:'WR',cci:'CCI',bias:'BIAS',dmi:'DMI',gap:'跳空缺口',patterns:'K 线形态'};
  let doc, meta, image, editor, cursor, start, period, dirty=false, busy=false, blind=false, privacy=false;
  let filterStars=false, nextOffset=0, queryToken=0, loading, stream, toastTimer, timer;
  let view, chart, practice='', exhausted=false, session=0, epoch=0, saving=false, locked=false;
  const isImage=()=>doc?.type==='image';
  const total=()=>doc.bars.length+doc.future.length;
  const allBars=()=>doc.bars.concat(doc.future);
  const account=()=>state.user_id;
  const text=(tag,value,cls='')=>{const e=document.createElement(tag);e.className=cls;e.textContent=value;return e;};
  const revisionMap = items=>new Map(items.map(item=>[item.id,JSON.stringify(item)]));
  const pressed=(button,yes)=>button.setAttribute('aria-pressed',String(yes));
  function toast(message) {
    if (locked) return;
    $('message').textContent=String(message);
    $('message').hidden=false;
    clearTimeout(toastTimer);
    toastTimer=setTimeout(()=>$('message').hidden=true,4300);
  }
  function error(e) {
    if (locked || e.name==='AbortError') return;
    if (e.status===401 || e.status===403 || e.message?.includes('账号已切换')) return lockWorkspace();
    toast(e.message || e);
  }
  const action=f=>async e=>{
    if (locked) return;
    try {
      // 未在核验时保留原始点击的用户手势，供剪贴板和文件选择器使用。
      const pending=io.ready(account());
      if (pending) await pending;
      if (!locked) await f(e);
    } catch(err) {error(err);}
  };
  const click=(key,f)=>$(key).addEventListener('click',action(f));
  const leave=()=> !locked && !saving && (!dirty || confirm('当前修改尚未保存，确定离开吗？'));
  function dirtyNow() {
    if (locked) return;
    dirty=true;epoch++;
    $('status').textContent='有未保存的修改';
  }
  function stop() {
    clearTimeout(timer);timer=null;
    stream?.abort();stream=null;busy=false;
    if (locked) return;
    $('play').textContent='播放';
    $('all').textContent='看全部';
  }
  function lockWorkspace() {
    if (locked) return;
    // 旧页面不重新绑定新账号。阻止仍在进行的读写、解码或回放恢复旧画面。
    locked=true; session++; queryToken++;
    stop(); loading?.abort(); clearTimeout(toastTimer);
    state.user_id=null;
    dirty=saving=false;
    doc=meta=image=view=null;
    const notice=text('main','');
    notice.id='reviewLocked';
    notice.setAttribute('role','alert');
    const reload=text('a','重新打开复盘','button');
    reload.id='reloadReview';
    reload.href='/review.html';
    notice.append(text('h1','复盘已锁定'),text('p','登录状态已变化。请重新打开复盘，核对当前账号。'),reload);
    try {
      for (const dialog of document.querySelectorAll('dialog[open]')) {
        dialog.onclose=null;
        dialog.close();
      }
      editor?.destroy();
      chart?.clear();
    } finally {
      editor=chart=null;
      document.body.replaceChildren(notice);
      document.title='复盘已锁定 · Visual';
      history.replaceState(null,'',location.pathname);
    }
  }
  window.addEventListener('visual-review-locked',lockWorkspace,{once:true});
  function rememberAttempt() {
    if (!practice) return;
    const run=doc.attempts.find(a=>a.key===practice);
    if (run) Object.assign(run,{cursor,start,period});
  }
  function chooseAttempt(key, train) {
    stop();
    rememberAttempt();
    const run=doc.attempts.find(a=>a.key===key);
    if ((run?.key || '')!==practice || (!!run && train)!==blind) dirtyNow();
    practice=run?.key || '';
    blind=!!run && train;
    period=run?.period || doc.period;
    start=run?.start || doc.startAt || doc.bars.length;
    cursor=run?.cursor || start;
    controls();render(false,true);
  }
  function controls() {
    const hidden=blind||privacy;
    document.body.classList.toggle('secret',hidden);
    $('symbol').textContent=hidden ? (blind?'盲练中':'已隐去标的') : (doc.name||'')+' '+(doc.symbol||'');
    $('source').textContent=hidden ? '' : [doc.source==='chart'?'行情截取':doc.source==='online'?'在线行情':doc.source==='snapshot'?'复盘包快照':doc.source,
      ({none:'不复权',forward:'前复权',qfq:'前复权',hfq:'后复权'})[doc.adjust]].filter(Boolean).join(' · ');
    $('blind').textContent=blind?'结束盲练':'盲练';
    pressed($('blind'),blind);pressed($('privacy'),privacy);
    $('privacy').textContent=privacy?'显示身份':'隐藏身份';
    $('title').value=hidden?'':doc.title;
    $('notes').value=hidden?'':doc.notes||'';
    $('tags').value=hidden?'':doc.tags||'';
    $('fav').textContent=doc.favorite?'★':'☆';
    $('attempts').hidden=!doc.attempts.length;
    $('attempt').replaceChildren(new Option('仅原稿',''),...doc.attempts.map((run,i)=>
      new Option('原稿 + 练习 '+(i+1)+' · 第 '+run.cursor+' 根',run.key)));
    $('attempt').value=practice;
    $('resume').disabled=!practice;
    $('period').value=period||'';
    $('drill').hidden=isImage();
    $('blind').hidden=isImage();
  }
  function render(reset=false,follow=false) {
    if (!doc) return;
    const chan=$('chan-mode');
    chan.querySelector('[value=source]').disabled=!doc.chanLines?.length || period!==doc.period;
    chan.value=doc.chanMode ?? (doc.chanLines?.length?'source':'off');
    if (chan.value==='source' && period!==doc.period) chan.value='off';
    const note=$('chan-version-note');
    note.hidden=blind || privacy || chan.value==='off' || (doc.chanVersion??1)>=ChanAnalysis.VERSION;
    const message=note.hidden?'':'旧稿按缠论 v'+ChanAnalysis.VERSION+' 重算'+
      (chan.value==='source'?'，无法恢复当时未保存的冻结行情差异。':'。');
    if (note.textContent!==message) note.textContent=message;
    if (follow) chart.follow();
    if (!image) {
      view=replay.visible(doc,cursor,period);
      $('scrub').max=total();
      $('scrub').value=cursor;
      $('counter').textContent=cursor+' / '+total()+' 根'+(period!==doc.period?' · '+view.bars.length+' 根合成':'');
      $('prev').disabled=cursor<=1;
      $('next').disabled=cursor>=total() && exhausted;
    }
    editor.setContext({period,progress:cursor,practice,blind,image:!!image,lastBar:!image && view?.bars.at(-1),
      adjust:['none','hfq'].includes(doc.adjust)?doc.adjust:'forward', macd:!!doc.indicators?.macd});
    // 初次打开时，先渲染新行情再装入编辑器，避免用上一份复盘的坐标投影。
    const pivots=editor.pivots(view?.bars.at(-1)?.time,reset?doc.objects:undefined);
    chart.set(doc,view,period,blind||privacy,image,reset,pivots);
    editor.redraw();
  }
  function go(n) {
    const previous=cursor;
    cursor=Math.max(1,Math.min(total(),n));
    if (practice && previous!==cursor) {
      rememberAttempt();
      if (!dirty || saving) dirtyNow();
    }
    render(false,true);
  }
  function safeStart(data) {
    const n=data.bars.length;
    return data.startAt || Math.max(1, Math.floor(n*.5));
  }
  async function load(data, saved={}, signal) {
    await io.ready(account());
    if (signal?.aborted) return false;
    if (!leave()) return false;
    stop();
    const token=++session;
    let img=null;
    if (data.type==='image') {
      if (!data.image?.startsWith('data:image/png;base64,')) throw Error('截图底图无效');
      img=new Image();
      img.src=data.image;
      await img.decode();
      if (token!==session) return false;
    } else if(data.type!=='interval' || !data.bars?.length || !periods[data.period]) {
      throw Error('请提供有效的 K 线区间');
    } else if (data.datasetId || data.source==='online' || data.source==='snapshot') {
      await replay.prepare(data,account(),signal);
      if (signal?.aborted || token!==session) return false;
    }
    await io.ready(account());
    if (signal?.aborted || token!==session) return false;
    data.objects ||= [];
    const newAttempt=!!data.startBlind && !img;
    if (newAttempt) {
      const cutoff=data.blindUntil
        ? data.bars.findLastIndex(b=>b.time<=data.blindUntil)+1 : safeStart(data);
      if (!cutoff || (data.blindUntil && data.blindUntil.slice(0,10)>data.bars.at(-1).time.slice(0,10)))
        throw Error('盲练截止时间不在可用区间');
      const key=io.id();
      data.attempts=[...(data.attempts || []),{key,start:cutoff,cursor:cutoff,period:data.targetPeriod || data.period}];
      data.practiceMode={key,blind:true,cursor:cutoff};
      delete data.startBlind;
    }
    delete data.blindUntil;
    data.warmup ||= [];
    data.future ||= [];
    data.indicators ||= {ma:true,volume:true,macd:true};
    data.indicators.volumeMa ??= true;
    data.title ||= [data.name || data.symbol || '',img?'截图标注':periods[data.period]+'复盘',data.bars?.[0].time.slice(0,10)].filter(Boolean).join(' ');
    doc=data;meta={...saved,previous:revisionMap(data.objects)};
    image=img;view=null;
    exhausted=false;practice='';blind=false;privacy=false;
    doc.attempts ||= [];
    period=data.targetPeriod || data.period;
    start=cursor=img ? 0 : data.startAt || data.bars.length;
    if (doc.practiceMode && !img) {
      blind=!!doc.practiceMode.blind;
      practice=doc.practiceMode.key;
      cursor=Math.min(total(),doc.practiceMode.cursor);
      start=doc.attempts.find(a=>a.key===practice)?.start || start;
    }
    $('period').replaceChildren(...replay.periods(doc.period).map(p=>new Option(periods[p],p)));
    $('library').hidden=true;
    $('desk').hidden=$('save').hidden=$('menuBtn').hidden=false;
    document.body.classList.toggle('photo',!!image);
    $('desk').classList.toggle('closed',innerWidth<=1000);
    dirty=!saved.id || newAttempt;
    $('status').textContent=dirty ? (saved.legacy?'尚未保存 · 保存将创建本机副本':'尚未保存') :
      saved.legacy?'服务器只读 · 保存将创建本机副本':'已保存到本机';
    document.title='复盘编辑 · Visual';
    editor.load([]);
    controls();
    render(true);
    editor.load(doc.objects);
    history.replaceState(null,'',location.pathname+(meta.id?'#id='+meta.id:''));
    return true;
  }
  function openHistory(options) {
    if (locked) return;
    stop();ReviewHistory.open(options);
  }
  async function online(q, signal) {
    if (!q.symbol || !q.start || !q.end || q.start>q.end) throw Error('请填写标的和有效日期范围');
    const native=q.period==='1d'?'60m':q.period;
    const params=new URLSearchParams({symbol:q.symbol,start:q.start,end:q.end,period:native});
    let bars=[],data;
    const phases={}, sessions={};
    for (let i=0;i<24;i++) {
      const page=await io.request('review-range?'+params,account(),'GET',undefined,signal);
      if (bars.length && !page.rows.length && !page.has_more) break;
      data ||= page;
      Object.assign(phases,page.timestamp_phases);
      Object.assign(sessions,page.trading_sessions);
      const chunk=replay.unpack(page).map(replay.rawBar);
      if (!chunk.length || (bars.length && chunk.at(-1).time>=bars[0].time)) throw Error('在线历史区间重复，已停止');
      bars=chunk.concat(bars);
      if(!page.has_more) break;
      if (i===23) throw Error('在线行情页数已达上限，请缩短查询区间');
      params.set('before',bars[0].time);
    }
    const split=bars.findIndex(b=>b.time.slice(0,10)>=q.start);
    if (split<0) throw Error('区间没有可用行情');
    const visible=bars.slice(split);
    if ((visible[0].time.slice(0,10)>q.start || visible.at(-1).time.slice(0,10)<q.end) &&
        !confirm('实际覆盖 '+visible[0].time+' 至 '+visible.at(-1).time+'，与所选日期不同。继续吗？')) return false;
    return load({...q.studies,type:'interval',source:'online',symbol:data.symbol,period:native,targetPeriod:q.period,
      adjust:data.adjust,bars:visible,warmup:bars.slice(0,split),timestamp_phase:data.timestamp_phase,
      timestamp_phases:phases,trading_sessions:sessions,incomplete:!!data.tail_incomplete},
      {}, signal);
  }
  async function extend(untilEnd) {
    if (exhausted || busy) return;
    busy=true;
    const current=stream=new AbortController();
    const source=doc;
    try {
      do {
        const res=await replay.more(source,account(),current.signal);
        if(current.signal.aborted || doc!==source) return;
        const extra=res.bars;
        if (total()+extra.length>100000) throw Error('本次已达十万根上限，请按日期打开下一段');
        const correctedVisible = res.finalBar && doc.future.length && cursor===total();
        exhausted=!res.hasMore || !extra.length;
        if (replay.applyPage(doc,res)) {
          io.invalidate(doc);meta.asset=null;
          dirtyNow();
          if (correctedVisible) render(false,true);
          if (res.finalBar && !blind && !privacy) toast('已更新续接柱，收盘 '+res.finalBar.close);
          if (untilEnd) $('all').textContent='停止 · '+total();
        }
        if (!extra.length && !res.finalBar && !blind) toast('已到所选来源的可用边界');
      } while(untilEnd && !exhausted);
    } finally {
      if(stream===current) {stream=null;busy=false;$('all').textContent='看全部';}
    }
  }
  async function forward() {
    if(busy) return;
    const active=doc;
    if(cursor===total()) await extend(false);
    if(active!==doc || cursor>=total()) {stop();return;}
    go(cursor+1);
  }
  function playback() {
    if(timer || busy) {stop();return;}
    $('play').textContent='暂停';
    const tick=async()=>{
      try { await forward(); }
      catch (e) { stop();error(e); }
      if(timer) timer=setTimeout(tick,1000/parseFloat($('speed').value));
    };
    timer=setTimeout(tick,0);
  }
  function toggleBlind() {
    stop();
    if (!blind) {
      if (practice && !confirm('另一次盲练将独立记录。开始新练习吗？')) return;
      rememberAttempt();
      blind=true;practice=io.id();
      start=safeStart(doc);
      cursor=start;
      doc.attempts.push({key:practice,cursor,start,period});
      dirtyNow();
    } else {
      rememberAttempt();
      blind=false;
      dirtyNow();
      toast('已恢复原稿，可在图层中对照练习笔迹');
    }
    controls();render(false,true);
  }
  function composite() {
    const output=chart.background();
    if (!output) throw Error('图表尚未就绪');
    const copy=document.createElement('canvas');
    copy.width=output.width;copy.height=output.height;
    copy.getContext('2d').drawImage(output,0,0);
    editor.renderTo(copy);
    const frame=chart.frame();
    if (!frame) return copy;
    const ratio=copy.width/$('stage').clientWidth;
    const x=Math.max(0,frame.x*ratio),y=Math.max(0,frame.y*ratio);
    const crop=document.createElement('canvas');
    crop.width=Math.min(copy.width,(frame.x+frame.w)*ratio)-x;
    crop.height=Math.min(copy.height,(frame.y+frame.h)*ratio)-y;
    crop.getContext('2d').drawImage(copy,-x,-y);
    return crop;
  }
  function thumbnail() {
    const c=composite();
    const small=document.createElement('canvas');
    small.width=248;small.height=132;
    const r=Math.min(small.width/c.width,small.height/c.height);
    const g=small.getContext('2d');g.drawImage(c,(248-c.width*r)/2,(132-c.height*r)/2,c.width*r,c.height*r);
    const s=small.toDataURL('image/png');
    return s.length<90000?s:'';
  }
  function captureEdits() {
    doc.objects=editor.objects();
    doc.view=chart.view();
    doc.targetPeriod=period;
    rememberAttempt();
    doc.practiceMode=practice ? {key:practice,blind,cursor} : null;
  }
  async function downloadPack() {
    if (saving || !doc) return;
    if ((blind || privacy) && !confirm('复盘包包含完整行情、标的和所有笔记，隐藏身份仅适用于图片。继续导出？')) return;
    stop();
    captureEdits();
    const token=session;
    const blob=await io.exportPack(doc);
    await io.ready(account());
    if (session!==token) return;
    const a=text('a','');
    a.download=(privacy || blind ? '复盘' : doc.title || '复盘')+'.vreview';
    a.href=URL.createObjectURL(blob);
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  }
  async function openPack() {
    const input=$('importPack'), file=input.files[0];
    input.value='';
    if (!file) return;
    loading?.abort();
    const task=loading=new AbortController(), token=session;
    const data=await io.importPack(file,task.signal);
    if (!task.signal.aborted && session===token && await load(data,{},task.signal))
      toast('已打开复盘包，保存后会生成新的本机稿件');
  }
  async function save(copy=false) {
    if (saving) return;
    stop();
    const copyTitle=blind || privacy ? '复盘副本' : doc.title+' · 副本';
    const title=copy ? prompt('副本标题',copyTitle)?.trim() : doc.title.trim();
    if (!title) {if(!copy) toast('请填写复盘标题');return;}
    const oldTitle=doc.title;
    doc.title=title;
    captureEdits();
    const savingEpoch=epoch;
    const opts={...meta,thumbnail:thumbnail(),progress:p=>$('status').textContent='保存 '+Math.round(p*100)+'%'};
    if (copy) delete opts.id;
    saving=true;$('save').disabled=true;
    $('desk').inert=true;
    $('status').textContent='正在保存…';
    try {
      const result=await io.save(doc,account(),opts);
      if (locked) return;
      meta={...result,previous:revisionMap(doc.objects)};
      history.replaceState(null,'','#id='+result.id);
      dirty=savingEpoch!==epoch;
      controls();
      $('status').textContent=dirty?'有未保存的修改':'已保存 · v'+meta.revision;
      toast('已保存到本机 · 我的复盘');
    } catch(e) {
      if (locked) return;
      doc.title=oldTitle;
      $('status').textContent='尚未保存';
      throw e;
    } finally {
      saving=false;
      if (!locked) {$('save').disabled=false;$('desk').inert=false;}
    }
  }

  async function openDraft(id, train=false) {
    loading?.abort();
    const task=loading=new AbortController();
    $('status').textContent='正在打开…';
    const saved=await io.open(id,account(),task.signal);
    if (train) saved.doc.startBlind=true;
    if(!task.signal.aborted) await load(saved.doc,saved,task.signal);
  }
  function card(item) {
    const box=text('article','','record');
    const open=text('button','');
    open.type='button';
    if (item.thumbnail?.startsWith('data:image/png;base64,')) {
      const img=new Image();img.src=item.thumbnail;img.alt='';open.append(img);
    } else open.append(text('span',item.kind==='image'?'截图标注':'区间复盘','cover'));
    open.append(text('h3',(item.favorite?'★ ':'')+item.title),
      text('small',[item.legacy?'服务器只读':'本机',item.symbol,periods[item.period],item.tags || (item.kind==='image'?'截图标注':'区间复盘')].filter(Boolean).join(' · ')));
    open.onclick=action(()=>openDraft(item.id));
    const info=text('footer',new Date(item.updated).toLocaleString('zh-CN'));
    const del=text('button','删除');
    del.onclick=action(async()=>{
      if (!confirm('删除“'+item.title+'”及其中的练习笔迹？已另存的副本不受影响。')) return;
      await io.request('reviews/'+item.id,account(),'DELETE',{confirm:true,revision:item.revision});
      await list();
    });
    if (item.kind==='interval') {
      const train=text('button','盲练');
      train.onclick=action(()=>openDraft(item.id,true));
      info.append(train);
    }
    if (!item.legacy) info.append(del);
    box.append(open,info);
    return box;
  }
  async function list(append=false) {
    const token=++queryToken;
    const args={q:$('search').value.trim(),type:$('kind').value,favorite:filterStars?'1':'0',offset:append?nextOffset:0};
    const data=await io.request('reviews?'+new URLSearchParams(args),account());
    if (token!==queryToken || doc) return;
    if (!append) $('cards').replaceChildren();
    $('cards').append(...data.items.map(card));
    nextOffset=+$('cards').childElementCount;
    $('more').hidden=!data.more;
    $('empty').hidden=nextOffset>0 || !!(args.q||args.type||filterStars);
    $('noMatch').hidden=nextOffset>0 || !$('empty').hidden;
    $('status').textContent='';
  }
  async function home() {
    if(!leave()) return;
    loading?.abort();stop();session++;
    dirty=false;doc=null;meta=null;image=null;view=null;
    editor?.load([]);
    chart?.clear();
    $('desk').hidden=$('save').hidden=$('menuBtn').hidden=true;
    $('library').hidden=false;
    document.title='我的复盘 · Visual';
    history.replaceState(null,'',location.pathname);
    await list();
  }
  function setupPoint() {
    stop();
    $('position').max=total();
    $('position').value=cursor;
    $('dateLabel').hidden=blind||privacy;
    const all=allBars();
    function hint() {
      const v=Number($('position').value);
      $('hint').textContent=all[v-1] ? (blind||privacy?'仅展示已揭示行情':all[v-1].time)+' · '+v+' 根' : '请检查起点';
      $('cutoff').value=blind||privacy?'':(all[v-1]?.time || '').replace(' ','T');
    }
    $('cutoff').type=doc.period.endsWith('m')?'datetime-local':'date';
    $('cutoff').onchange=()=>{
      const until=$('cutoff').value.replace('T',' ');
      $('position').value=all.findLastIndex(b=>b.time<=until)+1;
      hint();
    };
    $('position').oninput=hint;
    hint();
    $('point').returnValue='';
    $('point').onclose=()=>{
      $('position').oninput=$('cutoff').onchange=$('point').onclose=null;
      if($('point').returnValue!=='ok') return;
      start=Number($('position').value);
      if (!practice) doc.startAt=start;
      go(start);dirtyNow();
    };
    $('point').showModal();
  }
  function settings() {
    stop();
    $('checks').replaceChildren(...Object.entries(studies).map(([k,name])=>{
      const label=text('label','');
      const input=document.createElement('input');
      input.type='checkbox';input.checked=!!doc.indicators[k];
      input.onchange=()=>{doc.indicators[k]=input.checked;};
      label.append(input,name);
      return label;
    }));
    $('ma').value=(doc.maPeriods || [5,10,20]).join(',');
    $('log').checked=!!doc.logScale;
    $('padding').value=doc.padding??15;
    $('settings').onclose=()=>{
      doc.maPeriods=[...new Set($('ma').value.split(/[,，\s]+/).map(Number).filter(n=>Number.isInteger(n)&&n>0&&n<=500))].slice(0,8);
      if (!doc.maPeriods.length) doc.maPeriods=[5,10,20];
      doc.logScale=$('log').checked;
      doc.padding=Number($('padding').value);
      render();dirtyNow();
    };
    $('settings').showModal();
  }
  function wire() {
    click('home', home);
    click('theme',()=>{VisualTheme.toggle({buttonId:'theme'});chart.render();});
    click('history',()=>openHistory({}));
    click('import',()=>openHistory({}));
    click('importPackBtn',()=>$('importPack').click());
    $('importPack').onchange=action(openPack);
    click('exportPack',downloadPack);
    click('drill',()=>openHistory({symbol:doc.symbol,start:doc.bars[0].time,end:doc.bars.at(-1).time,period:'1m',
      studies:{indicators:doc.indicators,maPeriods:doc.maPeriods,bollParams:doc.bollParams,logScale:doc.logScale}}));
    click('sideBtn',()=>$('desk').classList.toggle('closed'));
    click('save',()=>save());click('saveAs',()=>save(true));
    click('menuBtn',()=>$('options').hidden=!$('options').hidden);
    document.addEventListener('click',e=>{if(!locked && !e.target.closest('#menuBtn')) $('options').hidden=true;});
    click('privacy',()=>{privacy=!privacy;controls();render();});
    click('download',()=>{
      const a=text('a','');a.href=composite().toDataURL();
      a.download=(privacy||blind?'复盘':doc.title)+'.png';a.click();
    });
    click('copy',async()=>{
      if(!navigator.clipboard?.write || !window.ClipboardItem) throw Error('当前浏览器无法复制图片，请下载 PNG');
      const png=new Promise((resolve,reject)=>composite().toBlob(async b=>{
        try {
          await io.ready(account());
          if (!b) throw Error('无法生成图片');
          resolve(b);
        } catch (err) {reject(err);}
      }));
      await navigator.clipboard.write([new ClipboardItem({'image/png':png})]);
      toast('已复制图片');
    });
    click('help',()=>$('guide').showModal());
    click('minus',()=>chart.scale(.8));click('plus',()=>chart.scale(1.25));click('fit',()=>chart.scale(0));
    click('studies',settings);
    click('fav',()=>{doc.favorite=!doc.favorite;controls();dirtyNow();});
    for (const k of ['title','tags','notes']) $(k).oninput=()=>{doc[k]=$(k).value;dirtyNow();};
    click('prev',()=>{stop();go(cursor-1);});
    click('next',()=>{stop();return forward();});
    click('play',playback);
    click('startAt',setupPoint);
    click('reset',()=>{stop();go(start);});
    click('original',()=>{
      if (practice) dirtyNow();
      stop();rememberAttempt();blind=false;practice='';start=doc.bars.length;period=doc.period;
      controls();go(start);
    });
    $('attempt').onchange=()=>chooseAttempt($('attempt').value,false);
    click('resume',()=>chooseAttempt(practice,true));
    click('blind',toggleBlind);
    click('all',async()=>{
      if(busy) {stop();go(total());return;}
      stop();go(total());
      if(exhausted) return;
      $('all').textContent='停止加载';
      const source=doc;
      await extend(true);
      if(source===doc) {go(total());$('all').textContent='看全部';}
    });
    $('scrub').oninput=()=>{stop();go(+$('scrub').value);};
    $('period').onchange=()=>{stop();period=$('period').value;render(false,true);dirtyNow();};
    $('chan-mode').onchange=()=>{
      doc.chanMode=$('chan-mode').value;
      if (!doc.chanLines?.length && doc.chanMode!=='off') doc.chanVersion=ChanAnalysis.VERSION;
      render();
      dirtyNow();
    };
    let debounce;
    $('search').oninput=()=>{clearTimeout(debounce);debounce=setTimeout(action(()=>list()),260);};
    $('kind').onchange=action(()=>list());
    click('stars',()=>{filterStars=!filterStars;pressed($('stars'),filterStars);return list();});
    click('more',()=>list(true));
    window.addEventListener('beforeunload',e=>{if(dirty || saving){e.preventDefault();e.returnValue='';}});
    window.addEventListener('keydown',e=>{
      if(!doc || document.querySelector('dialog[open]') || e.target.closest('input,textarea,select,[contenteditable]')) return;
      if((e.ctrlKey||e.metaKey) && e.key.toLowerCase()==='s'){e.preventDefault();$('save').click();return;}
      if(!image && !e.ctrlKey && !e.altKey && !e.metaKey) {
        const id={ArrowRight:'next',ArrowLeft:'prev',' ':'play'}[e.key];
        if (id && !(e.key===' ' && e.target.closest('button'))) {e.preventDefault();$(id).click();}
      }
    });
    window.addEventListener('pagehide',stop);
  }
  function receive(token) {
    const sender=window.opener;
    history.replaceState(null,'',location.pathname);
    if(!sender || !token) return home();
    $('status').textContent='正在接收选区…';
    const reply=(type,extra={})=>sender.postMessage({type,token,user_id:account(),...extra},location.origin);
    const close=()=>{
      clearTimeout(timeout);window.removeEventListener('message',receiveMessage);
      window.removeEventListener('visual-review-locked',close);window.opener=null;
    };
    const timeout=setTimeout(()=>{close();toast('未收到选区，请返回行情页重试');home().catch(error);},20000);
    async function receiveMessage(e) {
      if(e.origin!==location.origin || e.source!==sender || e.data?.token!==token || e.data?.type!=='review-data')return;
      close();
      try {
        if(e.data.user_id!==account()) throw Error('登录账号不一致');
        const payload=e.data.payload;
        if(payload.type==='history') {await home();openHistory(payload);}
        else if (!await load(payload)) throw Error('无法接收选区');
        reply('review-received');
      } catch(err) {reply('review-error',{message:err.message});error(err);}
    }
    window.addEventListener('message',receiveMessage);
    window.addEventListener('visual-review-locked',close,{once:true});
    reply('review-ready');
  }
  async function init() {
    const prefs=await io.request('reviews/preferences');
    if (locked) return;
    state.user_id=prefs.user_id;
    VisualTheme.syncButton('theme',false);
    chart=ReviewChart.create($('chart'),$('quote'),()=>editor?.redraw(),i=>editor?.macdTip(i));
    editor=ReviewEditor.create({canvas:$('ink'),toolbar:$('toolbar'),properties:$('properties'),layers:$('layers'),
      project:chart.project,unproject:chart.unproject,background:chart.background,zoom:chart.scale,getBars:chart.getBars,
      preferenceKey:account(),macdFrame:chart.macdFrame,
      onChange() {
        dirtyNow();
        if (view && !locked) chart.updatePivots(editor.pivots(view.bars.at(-1)?.time));
      },
      prepareMacd() {
        stop();
        if (doc && !image && !doc.indicators.macd) {
          doc.indicators.macd=true;
          render();dirtyNow();
        }
      }});
    wire();
    const params=new URLSearchParams(location.hash.slice(1));
    if(params.has('capture')) return receive(params.get('capture'));
    if(/^L?[a-f0-9]{32}$/.test(params.get('id'))) {
      try {await openDraft(params.get('id'));return;} catch(err) {error(err);}
    }
    await home();
  }
  init().catch(error);
})();
