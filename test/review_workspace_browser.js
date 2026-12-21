(async () => {
  const host=document.getElementById('host'), win=host.contentWindow;
  const $=id=>win.document.getElementById(id);
  const errors=[];
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,details)=>{if(!ok)throw Error(details);};
  async function rejects(job,status) {
    try {await job;} catch(e) {if(!status || e.status===status) return;throw e;}
    throw Error('操作应当被拒绝');
  }
  async function otherWindow() {
    const frame=document.createElement('iframe');
    frame.width=1024;frame.height=750;
    frame.src='/review.html';
    document.body.appendChild(frame);
    const other=frame.contentWindow;
    await wait(()=>other.ReviewApp?.user_id && !other.document.getElementById('library').hidden,'second tab');
    return other;
  }
  async function wait(fn,headline) {
    for(let i=0;i<120;i++) {if(fn())return;await sleep(18);}
    throw Error(headline+' / '+$('status')?.textContent+' / '+$('message')?.textContent+' / '+errors.join());
  }
  const report=data=>fetch('/workspace-report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  try {
    await wait(()=>$('empty') && !$('empty').hidden,'load');
    win.addEventListener('error',e=>errors.push(e.message+':'+e.lineno));
    win.addEventListener('unhandledrejection',e=>errors.push(String(e.reason)));
    win.confirm=()=>true;
    // Two newest-first market pages, no indicator uploads. The
    // provider's stale per-page studies must never overwrite stitched values.
    const io=win.ReviewIO, replay=win.ReviewReplay;
    const request=io.request, visible=replay.visible;
    let posts=0, pages=0, result;
    const raw=Array.from({length:5520},(_,i)=>{
      const n=571+i%240+(i%240>=120?90:0);
      const stamp='2007-06-'+String(1+Math.floor(i/240)).padStart(2,'0')+' '+
        String(Math.floor(n/60)).padStart(2,'0')+':'+String(n%60).padStart(2,'0');
      return [stamp,i+1,i+2,i+.5,i+1,1,100,null,0];
    });
    io.request=async(path,...args)=>{
      if (path.startsWith('review-range?')) {
        if (++pages===2) check(new URLSearchParams(path.split('?')[1]).get('before')===raw[520][0],'page cursor');
        return {symbol:'000001.SH',period:'1m',adjust:'forward',has_more:pages===1,
          fields:['date','open','high','low','close','volume','amount','ma5','obv'],
          rows:pages===1 ? raw.slice(520) : raw.slice(0,520)};
      }
      if (path==='kline') posts++;
      return request(path,...args);
    };
    replay.visible=(...args)=>result=visible(...args);
    await win.ReviewApp.online({symbol:'000001.SH',period:'1m',start:'2007-06-01',end:'2007-06-23',
      studies:{indicators:{ma:true,obv:true,macd:true}}},new win.AbortController().signal);
    check(result.bars.length===5520 && result.values.ma5[520]===519 &&
      result.values.obv[520]===520 && result.values.maobv[520]===505.5 &&
      Math.abs(result.values.macd_dif[520]-7)<1e-8 && !('ma5' in result.bars[520]),'online indicators at seam');
    $('scrub').value='520';$('scrub').dispatchEvent(new win.Event('input'));
    check(result.values.ma5.length===520 && result.bars.at(-1).time===raw[519][0],'rewind before boundary');
    $('next').click();
    check(result.values.ma5.at(-1)===519 && pages===2 && posts===0,'cached playback');
    replay.visible=visible;io.request=request;
    const uid=win.ReviewApp.user_id;
    await rejects(io.request('reviews',uid,'POST',{title:'local only'}),400);
    await rejects(io.request('kline?symbol=000001.SH&period=1m&verify=client&anchor_close=20',uid),400);
    // A blind rewind into premarket should clear the chart as well as the quote.
    const premarket=['09:29','09:31'].map((t,i)=>({time:'2026-11-27 '+t,
      open:31,high:33,low:30,close:31+i,volume:15,amount:480}));
    await win.ReviewApp.load({type:'interval',symbol:'AAPL.US',period:'1m',targetPeriod:'5m',
      bars:premarket,source:'test',indicators:{obv:true},startBlind:true,blindUntil:premarket[1].time});
    const ec=win.echarts.getInstanceByDom($('chart'));
    check($('quote').textContent.includes('收 32') && ec.getOption().series.length,'first US trading bar');
    $('prev').click();
    check($('quote').textContent.includes('暂无') && !ec.getOption().series.length,'clear premarket blind chart');
    $('next').click();
    check($('quote').textContent.includes('收 32') && ec.getOption().series.length,'resume after premarket');
    const bars=Array.from({length:240},(_,i)=>{
      const n=571+i+(i>=120?90:0);
      return {time:'2007-06-14 '+String(Math.floor(n/60)).padStart(2,'0')+':'+String(n%60).padStart(2,'0'),
        open:4110+i,high:4112+i,low:4108+i,close:4111+i,volume:1000,amount:410000};
    });
    const doc={type:'interval',period:'1m',bars:bars.slice(0,200),future:bars.slice(200),source:'test',
      name:'测试上证',symbol:'000001.SH',adjust:'none',notes:'hidden name',objects:[]};
    function saveAs(expectedTitle,accept=false) {
      const prompt=win.prompt;
      let suggested;
      win.prompt=(_,value)=>{suggested=value;return accept ? value : null;};
      try {
        $('menuBtn').click();
        $('saveAs').click();
      } finally { win.prompt=prompt; }
      check(suggested===expectedTitle,'copy title: '+suggested);
    }
    await win.ReviewApp.load(doc);
    check($('counter').textContent.startsWith('200 / 240'),'release');
    $('next').click();await sleep(20);
    check($('counter').textContent.startsWith('201 / 240'),'next');
    $('prev').click();
    $('startAt').click();
    $('position').value=120;
    $('point').close('ok');
    await wait(()=>$('counter').textContent.startsWith('120 /'),'start');
    $('next').click();await sleep(20);
    check($('quote').textContent.includes('13:01'),'lunch');
    $('period').value='5m';$('period').dispatchEvent(new win.Event('change'));
    check($('counter').textContent.includes('25 根合成'),'resample');
    $('blind').click();await sleep(30);
    check(!$('desk').innerText.includes('2007-') && !$('desk').innerText.includes('000001') &&
      !$('desk').innerText.includes('测试上证') && !$('notes').value,'blind');
    $('save').click();
    await wait(()=>$('status').textContent.includes('v1'),'save');
    $('home').click();
    await wait(()=>$('cards').firstChild,'library');
    $('cards').querySelector('button').click();
    await wait(()=>!$('desk').hidden && $('status').textContent==='已保存到本机','open');
    check($('symbol').textContent==='盲练中','blind reopen');
    $('blind').click();
    check($('notes').value==='hidden name','notes recovered');
    const original=win.location.hash;
    saveAs(doc.title+' · 副本');
    $('privacy').click();
    saveAs('复盘副本');
    check(!$('title').value && !$('notes').value,'cancel keeps identity hidden');
    $('privacy').click();
    check($('title').value===doc.title && win.location.hash===original,'cancel keeps original draft');
    $('notes').value='new note';$('notes').dispatchEvent(new win.Event('input'));
    $('save').click();
    await wait(()=>$('status').textContent.includes('v2'),'update');
    $('home').click();
    await wait(()=>$('cards').querySelector('footer button'),'saved draft');
    $('cards').querySelector('footer button').click();
    await wait(()=>!$('desk').hidden && $('symbol').textContent==='盲练中','direct blind attempt');
    check($('counter').textContent.startsWith('120 /'),'saved cutoff');
    const wantsWarning=()=>{
      const event=new win.Event('beforeunload',{cancelable:true});
      win.dispatchEvent(event);
      return event.defaultPrevented;
    };
    const stayOnPage=()=>{
      let asked=false;
      win.confirm=()=>{asked=true;return false;};
      try {$('home').click();} finally {win.confirm=()=>true;}
      check(asked && !$('desk').hidden,'discarding progress requires confirmation');
    };
    check($('status').textContent.includes('未保存') && wantsWarning(),'new practice from card is unsaved');
    stayOnPage();
    $('next').click();
    await wait(()=>$('counter').textContent.startsWith('121 /'),'step without drawing');
    $('save').click();
    await wait(()=>$('status').textContent.includes('v3'),'save practice with no drawings');
    check(!wantsWarning(),'saved practice is clean');
    const practiceDraft=(await io.open(original.slice(4),uid)).doc;
    check(practiceDraft.attempts.length===2 && practiceDraft.attempts.at(-1).cursor===121 &&
      practiceDraft.practiceMode.cursor===121 && practiceDraft.objects.length===0,'persist practice cursor');
    $('next').click();
    await wait(()=>$('counter').textContent.startsWith('122 /'),'advance saved practice');
    check(wantsWarning() && $('status').textContent.includes('未保存'),'playback alone marks changed progress');
    stayOnPage();
    $('home').click();
    await wait(()=>!$('library').hidden && !$('status').textContent,'leave without saving the second step');
    $('cards').querySelector('button').click();
    await wait(()=>!$('desk').hidden && $('symbol').textContent==='盲练中','restore the saved run');
    check(!wantsWarning() && $('counter').textContent.startsWith('121 /'),'restore last saved progress, no new attempt');
    $('blind').click();
    check($('attempt').options.length===3,'two separate practice attempts');
    $('attempt').selectedIndex=1;
    $('attempt').dispatchEvent(new win.Event('change'));
    $('resume').click();
    check($('symbol').textContent==='盲练中','resume earlier practice');
    saveAs('复盘副本',true);
    await wait(()=>win.location.hash!==original && $('status').textContent.includes('v1'),'blind copy saved');
    check($('symbol').textContent==='盲练中' && !$('title').value && !$('notes').value,'copy stays blind');
    const copyId=win.location.hash.slice(4);
    check(/^L[a-f0-9]{32}$/.test(copyId),'local identifier');
    let exported;
    const click=win.HTMLAnchorElement.prototype.click, createUrl=win.URL.createObjectURL;
    win.URL.createObjectURL=blob=>{exported=blob;return createUrl.call(win.URL,blob);};
    win.HTMLAnchorElement.prototype.click=function(){check(this.download==='复盘.vreview','blind filename');};
    $('exportPack').click();
    await wait(()=>exported,'export pack');
    win.HTMLAnchorElement.prototype.click=click;
    win.URL.createObjectURL=createUrl;
    $('home').click();
    await wait(()=>$('cards').children.length===2,'copy and original');
    const titles=Array.from($('cards').querySelectorAll('h3'),h=>h.textContent);
    check(titles.includes('复盘副本') && titles.includes(doc.title),'copy stored separately');
    await win.ReviewApp.load({...doc, startBlind:true, blindUntil:'2007-06-14 10:00'});
    check($('counter').textContent.startsWith('30 /') && $('symbol').textContent==='盲练中','custom cutoff');
    host.width=390;await sleep(100);
    check($('stage').clientWidth<=390 && $('stage').clientWidth>300,'mobile relayout');
    const canvas=win.document.createElement('canvas');
    canvas.getContext('2d').fillRect(0,0,280,140);
    await win.ReviewApp.load({type:'image',image:canvas.toDataURL(),objects:[]});
    $('save').click();
    await wait(()=>$('status').textContent.includes('v1'),'image save');
    $('home').click();
    await wait(()=>$('cards').children.length===3,'three reviews');
    $('cards').querySelector('button').click();
    await wait(()=>!$('desk').hidden,'image open');
    check($('chart').querySelector('canvas') && win.document.body.classList.contains('photo'),'image restored');
    const image=await io.open(win.location.hash.slice(4),uid);
    const restored=await io.importPack(await io.exportPack(image.doc));
    check(restored.image===image.doc.image,'PNG pack round trip');
    $('home').click();
    await wait(()=>!$('library').hidden,'open import');
    const files=new win.DataTransfer();
    files.items.add(new win.File([exported],'练习.vreview'));
    $('importPack').files=files.files;
    $('importPack').dispatchEvent(new win.Event('change'));
    await wait(()=>!$('desk').hidden && $('symbol').textContent==='盲练中','open offline practice');
    check(!win.location.hash && $('counter').textContent.startsWith('120 /'),'pack loads as new draft');
    $('save').click();
    await wait(()=>win.location.hash.startsWith('#id=L'),'save imported copy');
    const imported=await io.open(win.location.hash.slice(4),uid);
    check(imported.id!==copyId && imported.doc.notes==='new note' && imported.doc.future.length===40,
      'imported draft remains independent');
    await rejects(io.importPack(exported.slice(0,-1)));
    await rejects(io.importPack(new win.Blob(['invalid review data'])));
    const cancel=new win.AbortController();
    let reads=0;
    const monitored={size:exported.size,slice(start,end){
      const part=exported.slice(start,end);
      const read=part.arrayBuffer.bind(part);
      part.arrayBuffer=async()=>{
        const result=await read();
        if (++reads===4) cancel.abort();
        return result;
      };
      return part;
    }};
    const cancelled=await io.importPack(monitored,cancel.signal).catch(err=>err.name);
    check(cancelled==='AbortError' && reads===4,'stop reading cancelled package');
    const headerSize=new DataView(await exported.slice(8,12).arrayBuffer()).getUint32(0);
    const header=JSON.parse(await exported.slice(12,12+headerSize).text());
    const altered=overrides=>{
      const body=new win.Blob([JSON.stringify({...header,...overrides})]);
      const size=new DataView(new ArrayBuffer(4));size.setUint32(0,body.size);
      return new win.Blob([exported.slice(0,8),size,body,exported.slice(12+headerSize)]);
    };
    await rejects(io.importPack(altered({datasetId:'1'.repeat(32)})));
    await rejects(io.importPack(altered({localHistory:false})));
    await rejects(io.importPack(altered({objects:[{id:'bad',type:'unknown',points:[]}]})));
    await rejects(io.importPack(altered({length:100001})));
    const forced=await io.importPack(altered({source:'online'}));
    check(forced.source==='snapshot' && !(await replay.more(forced,uid)).hasMore,'source override ignored');
    const marketMeta={timestamp_phase:'end',timestamp_phases:{'2007-06-14':'start'},
      trading_sessions:{'2007-06-14':[[570,720],[780,960]],'2007-06-15':[[570,780]]},
      warmupCloses:Array.from({length:249},(_,i)=>100+i)};
    const extended={...forced,...marketMeta};
    const extendedId=(await io.save(extended,uid)).id;
    for (const roundTrip of [(await io.open(extendedId,uid)).doc,await io.importPack(await io.exportPack(extended))]) {
      for (const key of Object.keys(marketMeta))
        check(JSON.stringify(roundTrip[key])===JSON.stringify(marketMeta[key]),'market metadata '+key);
    }
    for (const invalid of [null,[],{'2007-02-29':[[60,120]]},{'2007-06-14 09:31':[[60,120]]},
      ...[[],[[0,1],[2,3],[4,5]],[[570,720],[700,960]],[[570,570]],[[570,569]],[[570.5,580]],
        [[-1,0]],[[1,1441]],[[1,2,3]]].map(sessions=>({'2007-06-14':sessions}))])
      await rejects(io.importPack(altered({trading_sessions:invalid})));
    for (const invalid of [null,'100',[0],[-1],[null],['2'],Array(250).fill(1)])
      await rejects(io.importPack(altered({warmupCloses:invalid})));
    const big={type:'interval',period:'1m',symbol:'000001.SH',source:'online',datasetId:'a'.repeat(32),
      localHistory:true,bars:raw.map(([time,open,high,low,close])=>({time,open,high,low,close})),
      objects:[{id:'note',type:'text',text:'本机标注',points:[{time:raw[0][0],price:1}]}]};
    const detached=await io.importPack(await io.exportPack(big));
    check(!detached.datasetId && !detached.localHistory && detached.source==='snapshot' &&
      detached.objects[0].text==='本机标注' && detached.bars.length===5520,'detached multiple blocks');
    check(!(await replay.more(detached,uid)).hasMore,'no remote continuation');
    const saved=await io.save(detached,uid);
    check((await io.open(saved.id,uid)).doc.bars.length===5520,'multiple local blocks');
    const old=await io.open('1'.repeat(32),uid);
    check(old.legacy && !old.doc.datasetId && old.doc.source==='snapshot','read-only legacy snapshot');
    const migrated=await io.save(old.doc,uid,old);
    check(migrated.id.startsWith('L') && migrated.revision===1,'legacy saved only to browser');
    await rejects(io.request('reviews/'+old.id,uid,'DELETE',{confirm:true,revision:3}),400);
    const other=await otherWindow();
    const latest=await other.ReviewIO.open(copyId,uid);
    const version=await io.save({...latest.doc,tags:'never-upload-local-filter'},uid,latest);
    await rejects(other.ReviewIO.save(latest.doc,uid,latest),409);
    check((await io.request('reviews?q=never-upload-local-filter',uid)).items.length===1,'local search');
    await rejects(io.request('reviews/'+copyId,uid,'DELETE',{confirm:true,revision:latest.revision}),409);
    await io.request('reviews/'+copyId,uid,'DELETE',{confirm:true,revision:version.revision});
    await rejects(io.open(copyId,uid),404);
    check((await io.open(original.slice(4),uid)).doc.bars.length===200,'shared asset preserved');

    // Open only the first day in a real server dataset. After a local save a
    // fresh page with no history dialog cache must resume in that same dataset.
    win.ReviewHistory.open({symbol:'000001.SH',start:'2007-06-14',end:'2007-06-14',period:'1m'});
    const field=id=>$('rh').querySelector('[data-id="'+id+'"]');
    await wait(()=>field('library').textContent.includes('服务器 QM1') && !field('query').disabled,'server list');
    const serverId=field('version').options[1].value;
    [...field('library').querySelectorAll('button')].find(button=>button.textContent==='打开').click();
    await wait(()=>!$('rh').open && $('source').textContent.includes('服务器历史库'),'server interval');
    $('save').click();
    await wait(()=>win.location.hash.startsWith('#id=L'),'server interval saved locally');
    const serverDraftId=win.location.hash.slice(4);
    const reopened=await other.ReviewIO.open(serverDraftId,uid);
    const historyDoc=reopened.doc;
    check(historyDoc.datasetId===serverId && historyDoc.localHistory===false &&
      historyDoc.source==='QM1 · 服务器历史库' && historyDoc.bars.length===240,'restore exact server dataset');
    await other.ReviewApp.load(historyDoc,reopened);
    other.document.getElementById('next').click();
    await wait(()=>historyDoc.future[0]?.time==='2007-06-15 09:31','resume from server history');
    other.document.getElementById('save').click();
    await wait(()=>other.document.getElementById('status').textContent.includes('v2'),'save after continuation');
    const updated=(await io.open(serverDraftId,uid)).doc;
    check(updated.datasetId===serverId && updated.localHistory===false &&
      updated.future[0]?.time==='2007-06-15 09:31','retain both the continuation and server link');
    const portable=await io.importPack(await io.exportPack(historyDoc));
    check(portable.source==='snapshot' && !('datasetId' in portable) && !('localHistory' in portable) &&
      portable.future.length===1 && !(await replay.more(portable,uid)).hasMore,'portable copy offline only');
    // Older drafts without an identifier cannot safely guess a matching version.
    const missing={...historyDoc,datasetId:undefined,localHistory:undefined};
    const historic=await io.save(missing,uid);
    check(!(await replay.more((await io.open(historic.id,uid)).doc,uid)).hasMore,'unlinked old draft');
    // A missing local archive must fail locally. Even a server catalog lookup
    // is unexpected here, and only the fixture's actual server ID is allowed.
    const localId='d'.repeat(32);
    const local=await io.save({...historyDoc,datasetId:localId,localHistory:true,source:'CSV · 本机历史库'},uid);
    const localDoc=(await io.open(local.id,uid)).doc;
    check(localDoc.localHistory===true && localDoc.datasetId===localId,'restore exact browser dataset');
    await rejects(replay.more(localDoc,uid,new win.AbortController().signal));
    await rejects(io.save({...historyDoc,datasetId:'invalid'},uid));

    // A weekly rollover without an appended candle must replace the visible
    // future candle and its persisted asset, while leaving the selected week intact.
    const weekly=(time,close)=>({time,open:10,high:close,low:9,close,volume:close*10});
    await win.ReviewApp.load({type:'interval',source:'chart',symbol:'000001.SH',period:'1w',
      indicators:{boll:true},bollParams:{n:2,k:1},bars:[weekly('2026-03-06',10)],
      future:[weekly('2026-03-11',11)]});
    $('save').click();
    await wait(()=>$('status').textContent.includes('v1'),'save weekly before rollover');
    const weekId=win.location.hash.slice(4);
    const weekBefore=await io.open(weekId,uid);
    io.request=async(path,user,method,body)=>{
      check(method==='GET' && user===uid && !body && path.startsWith('kline?') &&
        path.includes('segment_after=2026-03-11'),'weekly cursor only');
      return {period:'1w',meta:{adjust:'forward'},has_more:false,previous_time:'2026-03-06',previous_close:10,
        fields:['date','open','high','low','close','volume','boll_mid'],
        anchor_row:['2026-03-13',10,14,9,14,140,99],rows:[]};
    };
    $('next').click();
    await wait(()=>$('quote').textContent.includes('2026-03-11'),'preloaded weekly candle');
    $('next').click();
    await wait(()=>$('quote').textContent.includes('2026-03-13'),'corrected weekly candle');
    io.request=request;
    check($('quote').textContent.includes('BOLL_MID 12') && $('quote').textContent.includes('量 140') &&
      $('counter').textContent.startsWith('2 / 2'),'corrected studies without duplicate week');
    $('save').click();
    await wait(()=>$('status').textContent.includes('v2'),'save corrected weekly candle');
    const weekAfter=await io.open(weekId,uid);
    check(weekAfter.asset!==weekBefore.asset && weekAfter.doc.future[0].close===14 &&
      weekAfter.doc.bars[0].close===10,'replace weekly snapshot on disk');

    await io.request('reviews/preferences',uid,'PUT',{preferences:{localOnly:true}});

    // A restored page cannot expose an old draft while server verification
    // is pending. A temporary outage must keep unsaved work and file actions.
    const restore=page=>page.dispatchEvent(new page.PageTransitionEvent('pageshow',{persisted:true}));
    const fetchPage=win.fetch;
    let offline, exportedDuringCheck=false;
    win.fetch=(url,opts)=>{
      if (url!=='/api/reviews/preferences' || opts.method!=='GET' || opts.body ||
          Object.keys(opts.headers).length) throw Error('unexpected session check');
      return new Promise((_,reject)=>{offline=()=>reject(new TypeError('offline'));});
    };
    $('notes').value='还未保存';$('notes').dispatchEvent(new win.Event('input'));
    restore(win);
    const delayed=io.exportPack(detached).then(()=>{exportedDuringCheck=true;});
    await sleep(25);
    check(offline && !exportedDuringCheck && win.document.body.inert &&
      win.document.documentElement.style.visibility==='hidden','hide workspace while checking session');
    offline();
    await delayed;
    win.fetch=fetchPage;
    check(!win.document.body.inert && $('notes').value==='还未保存' && !io.ready(uid),'offline preserves local work');

    // Logout must invalidate both existing views before another login, with
    // no need for a second account to ever visit the review page.
    const locked=page=>page.document.getElementById('reviewLocked') &&
      page.document.getElementById('reloadReview') && !page.ReviewApp.user_id &&
      !page.document.getElementById('desk') && !page.document.getElementById('library') && !page.location.hash;
    await VisualApi.api('/api/auth/logout',{method:'POST'});
    await wait(()=>locked(win) && locked(other),'logout lock');
    await rejects(io.save(detached,uid),409);
    await rejects(io.exportPack(detached),409);
    await rejects(io.request('reviews/'+saved.id,uid,'DELETE',{confirm:true,revision:saved.revision}),409);

    // Keep a real login form open before signing A back in. Logging in as B
    // from that form navigates to the market page only (no B review yet).
    const login=document.createElement('iframe');
    login.src='/login.html?next=/index.html';
    document.body.appendChild(login);
    await wait(()=>login.contentDocument.activeElement?.id==='login-username','login form');
    await VisualApi.api('/api/auth/login',{method:'POST',
      body:JSON.stringify({username:'review_browser',password:'browser-pass'})});
    const prior=await otherWindow();
    check((await prior.ReviewIO.open(saved.id,uid)).doc.bars.length===5520,'draft retained for first account');
    check(locked(win) && locked(other),'old pages stay locked after relogin');
    const form=login.contentDocument;
    form.getElementById('login-username').value='review_browser_2';
    form.getElementById('login-password').value='browser-pass';
    form.querySelector('#form-login button').click();
    await wait(()=>login.contentWindow.location.pathname==='/index.html' &&
      login.contentDocument.getElementById('btn-review-capture'),'new account on market page');
    await wait(()=>locked(prior),'switch lock without opening another review');
    await rejects(prior.ReviewIO.open(saved.id,uid),409);
    await rejects(prior.ReviewIO.save(detached,uid),409);
    await rejects(prior.ReviewIO.request('reviews/preferences'),409);
    login.remove();
    const next=await otherWindow(), uid2=next.ReviewApp.user_id;
    check(uid2!==uid && !(await next.ReviewIO.request('reviews',uid2)).items.length,'account isolation');
    check(!(await next.ReviewIO.request('reviews/preferences')).preferences.localOnly,'account preferences');
    await rejects(next.ReviewIO.open(saved.id,uid2),404);
    await rejects(next.ReviewIO.open(serverDraftId,uid2),404);
    await rejects(next.ReviewIO.open(saved.id,uid),409);
    // Session expiry has no browser login notification. Reject a deferred
    // export if the restored page's authenticated GET comes back as 401.
    const expired=await fetch('/api/auth/logout',{method:'POST',headers:{
      'Content-Type':'application/json','X-CSRF-Token':VisualApi.getCookie('csrf_token')}});
    check(expired.ok,'expire server session '+expired.status);
    restore(next);
    await rejects(next.ReviewIO.exportPack(detached),409);
    await wait(()=>locked(next),'expired session lock');
    check(!errors.length,errors.join('; '));
    await report({ok:true});
  } catch(e) {await report({error:String(e),stack:e.stack,errors});}
})();
