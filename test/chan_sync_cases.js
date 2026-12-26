'use strict';
const assert = require('node:assert/strict');
const ChanLines = global.ChanLines = require('../static/js/chan-lines.js');
const symbol='600012.SH', period='1d', owner=7, date='2026-06-01';
const one=ChanLines.create('a',date,'forward',0);
const two=ChanLines.create('b',date,'forward',1);
const flush=()=>new Promise(resolve=>setImmediate(resolve));

function server() {
  const remote={symbol,period,user_id:owner,lines:[one],revision:1};
  const web={remote,puts:[],active:owner,fail:null};
  global.fetch=async (url,options)=>{
    if (!options) {
      const q=new URL(url,'https://local.test').searchParams;
      const scope={user_id:web.active,symbol:q.get('symbol'),period:q.get('period')};
      const same=Object.entries(scope).every(([key,value])=>value===remote[key]);
      return Response.json(same?remote:{...scope,lines:[],revision:0});
    }
    const body=JSON.parse(options.body);
    web.puts.push(body);
    if (web.active!==body.user_id) return Response.json({code:'user'},{status:409});
    if (web.fail==='offline') throw Error('offline');
    if (web.fail==='500') return new Response('error',{status:500});
    if (JSON.stringify(body.lines)!==JSON.stringify(remote.lines)) {
      if (body.revision!==remote.revision) return Response.json({code:'revision'},{status:409});
      remote.lines=body.lines;
      remote.revision++;
    }
    if (web.fail==='lost') throw Error('lost');
    return Response.json({revision:remote.revision});
  };
  return web;
}
const read=()=>new ChanLines.Store(symbol,period,owner).read();

// 用真实的控制器、分钟合成和分笔算法驱动折线。订阅回调与下一帧绘制刻意分开，
// 让测试能够在行情已到、图层尚未重画的间隙里操作折线。
async function tracking(period,dates) {
  const web=server(), dom={}, subscriptions=[], painted=new Map();
  const quotes={}, draw={enabled:false,visible:true,tool:'select',undo:[],_loadedUserId:owner};
  const rows=[11,10,11,12,13,14].map((p,i)=>({
    date:dates[i],open:p,low:p,high:p,close:p,macd_hist:i,macd_dif:i/10,
  }));
  const data={symbol,period,klines:rows,meta:{adjust:'forward',server_time:date+' 10:00'}};
  let requested=false;
  Object.assign(global,{
    BroadcastChannel:undefined,Drawings:require('../static/js/drawings.js'),
    ChanAnalysis:require('../static/js/chan-analysis.js'),
    ChanLive:{...require('../static/js/chan-live.js'),subscribe(options,onChange) {
      const s={options,onChange};
      subscriptions.push(s);
      return ()=>{s.stopped=true;};
    }},
    document:{getElementById:id=>dom[id]??={dataset:{}}},
    STATE:{draw,symbol,period,klineData:data,_drawnKlineWindow:{futureBars:8}},
    ChanOverlay:{paint(c,P,v,opts){painted.set(v.line.id,{v,quote:opts.quote,edit:opts.edit,
      reserved:opts.occupied.slice(0,opts.reserved)});}},
    marketStore:{quotes},MINUTE_PERIODS:['1m','5m','15m','30m','60m'],
    chartQuoteDay:q=>q.quote_trade_date,VisualMarketStore:{stamp:ts=>ts},
    selectDrawing:()=>ChanDraw.deselect(),drawMapper:()=>null,C:()=>({}),
    applyDrawPanLock(){},redrawDrawings(){requested=true;},setDrawTool(){},showToast(){},
  });
  require('../static/js/chan-draw.js');
  const line=ChanLines.create('a',dates[1],'forward',0);
  line.snapshot=ChanLines.snapshot(ChanLines.view(line,rows,period,false,false,data));
  web.remote.period=period;
  web.remote.lines=[line];
  ChanDraw.init();await ChanDraw.load();
  function paint() {
    assert.ok(requested,'arrival must request an overlay update');
    requested=false;
    painted.clear();
    const bars=STATE.klineData.klines;
    ChanDraw.paint({save(){},restore(){}},{grid:{right:500},x:i=>i*10},
      {bars,n:bars.length,dateMap:Drawings.buildDateIndexMap(bars,STATE.period)});
    return [...painted.values()].find(p=>p.v.live)?.v;
  }
  return {web,subscriptions,painted,quotes,data,paint};
}

const stamp=m=>date+' '+String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
const price=v=>v.result.pens.at(-1).end.p;
const panel=()=>document.getElementById('chan-panel');
const openLine=()=>document.getElementById('chan-state').onclick();
const action=act=>panel().onclick({target:{closest:()=>({dataset:{act}})}});
const starts=()=>tracking('5m',Array.from({length:6},(_,i)=>stamp(575+i*5)));
function zoomRecorder() {
  const actions=[];
  global.chartModel=()=>({getComponent:()=>({option:{startValue:3,endValue:5}})});
  STATE.chart={dispatchAction:event=>actions.push(event)};
  return actions;
}
function checkTracked(v,data) {
  assert.ok(v?.live,'the original tracking line must catch up without reopening the chart');
  const live=ChanLive.merge(data,null);
  assert.equal(v.bars.at(-1).date,live.bars.at(-1).date);
  assert.equal(v.bars.at(-1).through,live.bars.at(-1).through);
  const expected=ChanAnalysis.analyze(live.bars,{start:1,rule:'new',forming:live.forming,
    isGap:require('../static/js/review-replay.js').minuteGap(data.period,data)});
  assert.deepEqual(v.result,expected,'incremental analysis must match a fresh analysis of all visible inputs');
}
async function minuteChart() {
  const f=await tracking('5m',Array.from({length:6},(_,i)=>stamp(575+i*5)));
  assert.equal(price(f.paint()),14);
  const first=f.subscriptions[0];
  const send=(n,subscription=first)=>subscription.onChange({symbol,period:'5m',user_id:owner,adjust:'forward',status:'ok',
    sessions:[[570,690],[780,900]],phase:'end',asOf:stamp(600+n),
    bars:Array.from({length:n},(_,i)=>({time:stamp(601+i),open:15,high:15+i,low:15,close:15+i}))});
  send(1);
  assert.equal(price(f.paint()),15,'first minute extends the candidate pen');
  return {...f,first,send};
}

// 使用主页真实的历史任务、接缝校验和拼接算法，只有行情请求和画布是替身。
async function minuteHistory(start=400) {
  const html=require('node:fs').readFileSync(require.resolve('../static/index.html'),'utf8');
  for (const name of ['minuteHistoryPageSize','loadMinuteHistoryTo','historyRequest','readOlderKlinePage',
    'chartWindowKey','unpackChartRows','prependOlderKlinePage','rebuildHistoryIndicators','commitOlderHistory',
    'runHistoryTask','historyViewIsCurrent','syncHistoryLoading','cancelHistoryLoading','updateHistoryObv']) {
    const source=html.match(new RegExp('^(?:async )?function '+name+'\\([\\s\\S]*?^}', 'm'));
    require('node:vm').runInThisContext(source[0]);
  }
  const fields=['date','open','high','low','close','volume','amount'], rows=[];
  for (let day=0;rows.length<6000;day++) {
    const t=Date.UTC(2026,2,2+day);
    if ([0,6].includes(new Date(t).getUTCDay())) continue;
    for (let i=0;i<240;i++) {
      const stamp=new Date(t+(571+i+(i>=120?90:0))*60000).toISOString().slice(0,16).replace('T',' ');
      const p=10+Math.sin(rows.length/7);
      rows.push([stamp,p,p+.2,p-.2,p+.1,rows.length,100*p]);
    }
  }
  const f=await tracking('1m',rows.slice(start-1,start+5).map(r=>r[0]));
  const {data}=f, recent=unpackChartRows({fields,rows:rows.slice(5500,5800)});
  Object.assign(data,{minute_history:true,history_cursor:true,history_remote:true,request_count:1200,
    has_more:true,klines:recent,meta:{adjust:'forward',bars_asof:recent.at(-1).date}});
  STATE.adjust='forward';
  const progress=document.getElementById('chan-history-progress');
  Object.assign(progress,{firstElementChild:{},lastElementChild:{},hidden:true});
  const indicators=require('../static/js/chart-indicators.js');
  const stats={renders:0,rebuilds:0,shifts:[],requests:[]};
  global.ReviewReplay=require('../static/js/review-replay.js');
  global.ChartIndicators={...indicators,rebuild(...args){stats.rebuilds++;indicators.rebuild(...args);}};
  global.rebaseDrawingDraft=n=>stats.shifts.push(n);
  global.renderFetchedKline=()=>{stats.renders++;};
  const lineFetch=global.fetch;
  global.fetch=async (url,options)=>{
    if (!options || options.method==='PUT') return lineFetch(url,options);
    const {signal}=options;
    const q=new URL(url,'https://local.test').searchParams;
    const end=rows.findIndex(r=>r[0]===q.get('before')), limit=Number(q.get('limit'));
    stats.requests.push({end,limit,raw:q.get('raw'),verify:q.get('verify')});
    const first=Math.max(0,end-limit);
    const page={symbol,period:'1m',meta:{adjust:'forward'},fields,rows:rows.slice(first,end),
      anchor_time:rows[end][0],anchor_close:rows[end][4],has_more:true,history_remote:true,history_extended:true,
      history_warmup:rows.slice(Math.max(0,first-249),first).map(row=>row.slice(1,6))};
    return await stats.intercept?.(page,signal) || Response.json(page);
  };
  return {...f,stats,rows,fields,progress,indicators};
}

const cases={
  async minuteHistoryBatch() {
    const {data,stats,paint,rows,fields,progress,indicators}=await minuteHistory();
    STATE._foregroundLoading=true;
    paint();await flush();
    assert.equal(stats.requests.length,0,'cached first chart must yield to the fresh chart');
    STATE._foregroundLoading=false;
    ChanDraw.resumeHistory();paint();await flush();
    assert.deepEqual(stats.requests,[
      {end:5500,limit:4750,raw:'1',verify:'client'},
      {end:750,limit:600,raw:'1',verify:'client'},
    ]);
    assert.deepEqual([stats.rebuilds,stats.renders,stats.shifts],[1,1,[5350]]);
    const reference={period:'1m',history_warmup:rows.slice(0,150).map(r=>r.slice(1,6)),
      klines:unpackChartRows({fields,rows:rows.slice(150,5800)})};
    indicators.rebuild(reference,0);
    assert.deepEqual(data.klines,reference.klines,'same history and warmup must give identical indicators across seams');
    const metrics=performance.getEntriesByName('visual:chan-history').at(-1).detail;
    assert.equal(metrics.pages,2);
    assert.equal(metrics.added,5350);
    assert.ok(progress.hidden && !STATE._historyPending && data.has_more);
    const view=paint();
    assert.equal(view.bars[view.result.start].date,rows[400][0]);
    await flush();
    assert.equal(stats.requests.length,2,'no further request once the start is visible');
    for (const period of ['1m','5m','15m','30m','60m']) {
      assert.equal(minuteHistoryPageSize({...data,period,klines:[{date:'2026-03-09 15:00'}]},
        '2026-03-02 15:00'),period==='1m'?1200:300);
    }
    assert.equal(minuteHistoryPageSize({...data,symbol:'AAPL',klines:[{date:'2026-03-09 16:00'}]},
      '2026-03-06 16:00'),600);
    ChanDraw.leave();
  },
  async minuteHistoryRetry() {
    const {stats,paint,progress,data,rows}=await minuteHistory();
    const timers=new Set(), clock=Date.now, schedule=global.setTimeout, cancel=global.clearTimeout;
    let now=clock();
    Date.now=()=>now;
    global.setTimeout=(fn,ms)=>{const timer={fn,ms};timers.add(timer);return timer;};
    global.clearTimeout=timer=>timers.delete(timer);
    stats.intercept=page=>{
      if (stats.requests.length===2) return Response.json({},{status:429,headers:{'Retry-After':'12'}});
      if (stats.requests.length===3) throw new TypeError('offline');
      if (stats.requests.length===4) page.anchor_close+=1;
    };
    try {
      paint();await flush();
      assert.equal(data.klines[0].date,rows[750][0]);
      assert.ok(Number.isFinite(data.klines[0].macd_hist),'commit only after rebuilding verified pages');
      assert.match(progress.firstElementChild.textContent,/额度.*重试/);
      assert.ok(progress.lastElementChild.hidden && !STATE._historyPending);
      paint();await flush();
      assert.equal(stats.requests.length,2);
      assert.equal(timers.size,1);
      const [timer]=timers;
      assert.equal(timer.ms,12000);
      now+=timer.ms;timer.fn();paint();await flush();
      for (const message of [/连接失败/,/无法对齐/]) {
        assert.match(progress.firstElementChild.textContent,message);
        assert.equal(data.klines[0].date,rows[750][0]);
        assert.equal(timers.size,1);
        progress.lastElementChild.onclick();paint();await flush();
      }
      assert.deepEqual(stats.requests.map(q=>q.end),[5500,750,750,750,750]);
      assert.deepEqual([stats.rebuilds,stats.renders,stats.shifts],[2,2,[4750,600]]);
      assert.ok(progress.hidden && !STATE._historyPending && !timers.size);
    } finally {
      ChanDraw.leave();Date.now=clock;global.setTimeout=schedule;global.clearTimeout=cancel;
    }
  },
  async minuteHistoryEdit() {
    const {stats,paint,progress,web}=await minuteHistory();
    let release, signal;
    stats.intercept=(_,s)=>stats.requests.length===2 && new Promise(done=>{release=done;signal=s;});
    try {
      paint();await flush();
      assert.deepEqual(stats.requests.map(q=>q.end),[5500,750]);
      openLine();action('old');await flush();
      assert.ok(!signal.aborted && !progress.hidden);
      paint();action('scope-local');action('width');await flush();
      paint();await flush();
      assert.ok(!signal.aborted && !progress.hidden);
      release();await flush();
      const view=paint();
      assert.equal(view.line.rule,'old');
      assert.equal(view.line.width,web.remote.lines[0].overrides.width);
      assert.deepEqual(stats.requests.map(q=>q.end),[5500,750]);
      assert.deepEqual([stats.rebuilds,stats.renders,stats.shifts],[1,1,[5350]]);
      assert.ok(progress.hidden && !STATE._historyPending);
    } finally {ChanDraw.leave();release?.();}
  },
  async minuteHistoryDelete() {
    const {stats,paint,progress,data}=await minuteHistory();
    stats.intercept=()=>Response.json({},{status:429,headers:{'Retry-After':'60'}});
    try {
      paint();await flush();
      assert.match(progress.firstElementChild.textContent,/额度.*重试/);
      const retryAt=data._historyQuotaRetryAt;
      assert.ok(retryAt>Date.now());
      openLine();ChanDraw.remove();
      assert.ok(progress.hidden && !progress.lastElementChild.onclick);
      assert.ok(!ChanDraw.historyRetryPending());
      await flush();paint();await flush();
      assert.equal(stats.requests.length,1);
      assert.equal(data._historyQuotaRetryAt,retryAt,'quota cooldown still applies to other consumers');
    } finally {ChanDraw.leave();}
  },
  async minuteHistoryHide() {
    const {stats,paint,progress,data}=await minuteHistory();
    let release,signal;
    stats.intercept=(_,s)=>new Promise(done=>{release=done;signal=s;});
    paint();await flush();
    assert.ok(!progress.hidden && !signal.aborted && STATE._historyPending.chan);
    ChanDraw.setVisible(false);
    assert.ok(progress.hidden && signal.aborted && !STATE._historyPending);
    release();await flush();
    assert.deepEqual([data.klines.length,stats.renders,stats.rebuilds],[300,0,0]);
    ChanDraw.leave();
  },
  async minuteHistoryFirstScreen() {
    for (const start of [5500,5501]) {
      const {data,stats,paint,rows,fields,web}=await minuteHistory(start);
      try {
        [12,10,10,11,12,13,14,13,12,11,10,9,10].forEach((p,i)=>{
          rows[start-2+i].splice(1,4,p,p+.2,p-.2,p+.1);
        });
        const line=web.remote.lines[0];
        const previous=unpackChartRows({fields,rows:rows.slice(start-2,start+11)});
        line.snapshot=ChanLines.snapshot(ChanLines.view(line,previous,'1m',false,false,data));
        await ChanDraw.load(true);
        data.klines=unpackChartRows({fields,rows:rows.slice(5500,5800)});
        const view=paint();
        assert.equal(view.map(view.result.pens[0].start.i),start-5500);
        assert.equal(view.map(view.result.start),start-5500);
        assert.equal(view.map(view.bars.length-1),299);
        assert.equal(data.klines.length,300);
        // 旧快照和新行情不匹配时，不能用旧价格补足首笔。
        data.klines[0].high+=1;
        ChanDraw.dirty();ChanDraw.quoteChanged();
        assert.equal(paint().result.start,start-5500);
        await flush();
        assert.equal(stats.requests.length,0);
      } finally {ChanDraw.leave();}
    }
  },
  async minuteHistoryStartContext() {
    // 大页最多 4750 根，分别让起点左侧剩下 0、1、2 根。普通整页也应一次取齐上下文。
    for (const [gap,pages] of [[4750,2],[4749,2],[4748,1],[900,1]]) {
      const start=5500-gap;
      const {stats,paint,rows,progress}=await minuteHistory(start);
      try {
        // 两根等低 K 合并，必须再看到更早的 12 才能把后一个 10 认作底分型。
        [12,10,10,11,12,13,14,13,12,11,10,9,10].forEach((p,i)=>{
          rows[start-2+i].splice(1,4,p,p+.2,p-.2,p+.1);
        });
        paint();await flush();
        const view=paint(), pen=view.result.pens[0];
        assert.equal(view.bars[pen.start.i].date,rows[start][0],'first pen start, gap '+gap);
        assert.equal(view.bars[pen.end.i].date,rows[start+4][0]);
        assert.ok(pen.confirmed);
        await flush();
        assert.deepEqual([stats.requests.length,stats.rebuilds,stats.renders],[pages,1,1],'gap '+gap);
        assert.ok(progress.hidden && !STATE._historyPending);
      } finally {ChanDraw.leave();}
    }
  },
  async minuteHistoryStartRetry() {
    const {stats,paint,painted,progress,data,rows}=await minuteHistory(750);
    stats.intercept=()=>{if (stats.requests.length===2) throw new TypeError('offline');};
    try {
      paint();await flush();
      assert.equal(data.klines[0].date,rows[750][0]);
      assert.ok(ChanDraw.historyRetryPending());
      assert.match(progress.firstElementChild.textContent,/连接失败/);
      assert.ok(!paint() && painted.get('a').v.missing,'keep the snapshot until the first pen can be checked');
      progress.lastElementChild.onclick();paint();await flush();
      const view=paint();
      assert.ok(view.result.start>=2);
      assert.equal(view.bars[view.result.start].date,rows[750][0]);
      assert.deepEqual(stats.requests.map(q=>q.end),[5500,750,750]);
      assert.ok(progress.hidden && !ChanDraw.historyRetryPending());
    } finally {ChanDraw.leave();}
  },
  async minuteHistoryStartUnavailable() {
    for (const boundary of ['atStart','afterStart','missing']) {
      const start=4700;
      const {stats,paint,painted,rows,data,progress}=await minuteHistory(start);
      const target=rows[start][0];
      stats.intercept=page=>{
        if (boundary==='missing') {
          // 已经跨过起点但此槽缺失，向前再取整页也找不回来。
          page.rows=page.rows.filter(row=>row[0]!==target);
        } else {
          const first=rows[start+Number(boundary==='afterStart')][0];
          page.rows=page.rows.filter(row=>row[0]>=first);
          Object.assign(page,{has_more:false,history_end:first,history_warmup:[]});
        }
      };
      try {
        paint();await flush();
        const view=paint();
        if (boundary==='atStart') assert.equal(view.result.start,0);
        else {
          assert.ok(!view && painted.get('a').v.missing,'keep the saved snapshot');
          assert.equal(ChanDraw.capture()[0].start,target);
        }
        await flush();
        assert.equal(data.has_more,boundary==='missing');
        assert.equal(stats.requests.length,1,boundary);
        assert.ok(progress.hidden && !STATE._historyPending);
      } finally {ChanDraw.leave();}
    }
  },
  async startHandle() {
    const {data,paint,painted,web}=await starts();
    paint();openLine();
    const zoom=zoomRecorder();
    ChanOverlay.hit=()=>({id:'a',kind:'start',dist:0});
    const ordinary={hit:{part:'h1',dist:0}};
    assert.equal(ChanDraw.down({px:10,py:25},ordinary,5),true,
      'the selected start must be draggable over an ordinary drawing handle');
    ChanDraw.move({px:30,idxF:3,ctx:{n:6}});
    ChanDraw.move({px:10,idxF:1,ctx:{n:6}});
    ChanDraw.up();paint();
    action('locate-start');paint();
    assert.ok(zoom.at(-1)?.startValue<=1 && zoom.at(-1).endValue>=1);
    assert.equal(ChanDraw.capture()[0].start,data.klines[1].date);
    assert.equal(STATE.draw.undo.length,0);
    assert.equal(web.puts.length,0);
    // 从手柄右侧按下时，保持指针和原 K 线的偏移，不跳到相邻一根。
    ChanDraw.down({px:17,py:25,idxF:1.7},ordinary,24);
    ChanDraw.move({px:37,idxF:3.7,ctx:{n:6}});
    ChanDraw.up();paint();await flush();
    assert.equal(web.remote.lines[0].start,data.klines[3].date);
    ChanDraw.undo(STATE.draw.undo.pop());paint();await flush();
    assert.equal(web.remote.lines[0].start,data.klines[1].date);
    assert.equal(ChanDraw.down({px:10,py:25},ordinary,5),false,'the priority ends with the selection');
    // 工具栏遮挡时，圆心被挪到原 K 线右边。拖到无遮挡的新 K 线仍应按落点选取。
    openLine();
    ChanOverlay.hit=()=>({id:'a',kind:'start',dist:0,x:28});
    ChanDraw.down({px:28,py:25,idxF:2.8,P:{idxAt:x=>x/10}},ordinary,24);
    ChanDraw.move({px:40,idxF:4,ctx:{n:6}});
    ChanDraw.up();paint();await flush();
    assert.equal(web.remote.lines[0].start,data.klines[4].date);
    ChanDraw.undo(STATE.draw.undo.pop());paint();
    STATE.draw.enabled=true;
    STATE._tagSlots={last:{centerY:100}};
    global.priceTagBoxes=()=>[{left:20,top:90,right:85,bottom:110}];
    ChanDraw.quoteChanged();paint();
    assert.equal(painted.get('a').edit,true);
    assert.deepEqual(painted.get('a').reserved,[[20,90,85,110]],'signal labels must leave the price readable');
    // 用两根更早的柱替代开头两根，快照前缀仍能外推到下标 1，但该处已经不是 09:40。
    data.klines[0]={...data.klines[0],date:stamp(565)};
    data.klines[1]={...data.klines[1],date:stamp(570)};
    ChanDraw.quoteChanged();assert.equal(paint(),undefined);
    assert.equal(painted.get('a').v.map(1),1);
    assert.equal(painted.get('a').edit,false,'an extrapolated snapshot coordinate is not an editable start');
    STATE.draw.enabled=false;
    openLine();
    const messages=[];
    global.showToast=message=>messages.push(message);
    const before=zoom.length;
    action('locate-start');paint();
    assert.match(messages.at(-1),/未覆盖原起点/);
    assert.equal(zoom.length,before);
    assert.equal(ChanDraw.capture()[0].start,stamp(580));
    ChanDraw.leave();
  },
  async startHistory() {
    const {data,paint,painted,web}=await starts();
    const earlier=data.klines.splice(0,3);
    data.has_more=true;
    let now=Date.now(), calls=0, timers=new Set();
    const clock=Date.now, schedule=global.setTimeout, cancel=global.clearTimeout;
    Date.now=()=>now;
    global.setTimeout=(fn,ms)=>{const timer={fn,ms};timers.add(timer);return timer;};
    global.clearTimeout=timer=>timers.delete(timer);
    global.loadOlderKlines=async()=>{
      if (++calls===1) {data._historyRetryAt=now+1500;data._historyQuotaRetryAt=now+4500;return false;}
      if (calls===2) return false;
      data.klines=earlier.concat(data.klines);
      data.has_more=false;
    };
    try {
      assert.equal(paint(),undefined);
      await flush();
      const retry=async minimum=>{
        for (let j=0;j<3;j++) {
          ChanDraw.dirty();ChanDraw.quoteChanged();
          assert.equal(paint(),undefined);
          assert.ok(painted.get('a').v.missing);
          await flush();
        }
        assert.equal(timers.size,1,'a failed page must have exactly one retry');
        const [timer]=timers;
        assert.ok(timer.ms>=minimum,'respect quota cooldown and back off on repeated errors');
        timers.delete(timer);now+=timer.ms;timer.fn();
        paint();await flush();
      };
      await retry(4500);
      assert.equal(calls,2);
      const next={...data.klines.at(-1),date:stamp(605),high:16,low:15,close:15};
      data.klines.push(next);data.meta.bars_asof=stamp(605);
      await retry(3000);
      assert.equal(calls,3);
      checkTracked(paint(),data);
      assert.equal(timers.size,0);
      assert.equal(web.puts.length,0);
      assert.equal(ChanDraw.capture()[0].start,stamp(580));
      data.klines.splice(0,3);
      ChanDraw.quoteChanged();assert.equal(paint(),undefined);
      await flush();
      assert.equal(timers.size,0,'do not spin when the actual history boundary has been reached');
      assert.equal(calls,3);
    } finally {
      ChanDraw.leave();Date.now=clock;global.setTimeout=schedule;global.clearTimeout=cancel;
    }
  },
  async frozenStartContext() {
    for (const [oldStart,newStart] of [[3,1],[4,3]]) {
      const {data,paint,painted}=await starts();
      paint();openLine();action('relocate');ChanDraw.place(oldStart);ChanDraw.cancel();
      await flush();paint();
      ChanDraw.place(newStart);await flush();paint(); // 新建 B，使 A 冻结
      const original=structuredClone(data.klines);
      data.klines.at(-1).high=18;
      panel().onchange({target:{dataset:{select:'line'},value:'0'}});
      action('relocate');ChanDraw.place(newStart);ChanDraw.cancel();
      await flush();paint();
      const old=painted.get('a').v, full=ChanLines.view(old.line,original,'5m',false,false,data);
      assert.ok(old.frozen);
      assert.deepEqual(ChanLines.snapshot(old),ChanLines.snapshot(full),'重选预热柱时补充前驱，保留冻结价格');
      if (newStart===1) assert.equal(price(old),14);
      ChanDraw.leave();
    }
  },
  async frozenStart() {
    const {data,paint,painted,web}=await starts();
    paint();ChanDraw.place(4);paint();await flush();
    const saved=structuredClone(web.remote.lines), count=web.puts.length;
    const zoom=zoomRecorder(), earlier=data.klines.splice(0,3);
    data.has_more=true;
    global.loadOlderKlines=async()=>{data.klines=earlier.concat(data.klines);data.has_more=false;};
    ChanDraw.quoteChanged();paint();
    panel().onchange({target:{dataset:{select:'line'},value:'0'}});
    action('locate-start');paint();await flush();
    assert.equal(data.klines[1].date,stamp(580),'fetch the original frozen start on request');
    paint();
    assert.equal(painted.get('a').v.frozen,true);
    assert.ok(zoom.at(-1)?.startValue<=1 && zoom.at(-1).endValue>=1);
    const rest=data.klines.splice(1);
    data.segment_window={};data.segment_more={after:true};
    let pages=[];
    global.loadSegmentKlinePage=async side=>{
      pages.push(side);data.klines.push(...rest);data.segment_more.after=false;
    };
    ChanDraw.quoteChanged();assert.equal(paint(),undefined);
    await flush();assert.deepEqual(pages,[],'a historical window must not follow the latest line');
    action('locate-start');paint();await flush();
    assert.deepEqual(pages,['after']);
    assert.equal(paint(),undefined,'locating the frozen line must not restart tracking');
    assert.equal(zoom.length,2);
    assert.deepEqual(web.remote.lines,saved);
    assert.equal(web.puts.length,count);
    ChanDraw.leave();
  },
  async nativeCorrections() {
    const {data,paint}=await starts();
    checkTracked(paint(),data);
    const check=()=>{
      ChanDraw.quoteChanged();
      const v=paint();checkTracked(v,data);
      return v.result.pens;
    };
    for (let i=1;i<=5;i++) {
      const date=stamp(600+i*5);
      data.klines.push({date,open:12,high:13,low:11,close:12,partial:i===1});
      data.meta.bars_asof=date;
      if (i===1) {
        assert.equal(check()[0].confirmed,false);
        data.klines.at(-1).partial=false; // 同一根从预判转正式，时间和价格均未改变
      }
      const pens=check();
      assert.equal(pens.length,1);
      assert.equal(pens[0].end.i,5);
      assert.equal(pens[0].confirmed,true);
    }
    for (const p of [10,9,8,7,8]) {
      const date=stamp(575+data.klines.length*5);
      data.klines.push({date,open:p,high:p,low:p,close:p});
      data.meta.bars_asof=date;
      check();
    }
    assert.equal(check().at(-1).end.p,7);
    Object.assign(data.klines.at(-1),{high:6,low:6,close:6});
    assert.equal(check().at(-1).end.p,6);
    ChanDraw.leave();
    // 再从包含已确认中枢与背驰的长样本逐根推进，避免只比较两个空列表。
    const series=await tracking('1m',Array.from({length:6},(_,i)=>stamp(571+i)));
    const prices=[11,11,11,10];
    for (const end of [14,12,16,13,15,11,14,12,17,14,15,10,11,10]) {
      const first=prices.at(-1);
      for (let k=1;k<=4;k++) prices.push(first+(end-first)*k/4);
    }
    series.data.klines=[];
    let current;
    for (const [i,p] of prices.entries()) {
      const date=stamp(571+i);
      series.data.klines.push({date,open:p,high:p,low:p,close:p,
        macd_hist:Math.sin(i-2)/10,macd_dif:Math.cos(i-2)/10});
      series.data.meta.bars_asof=date;
      if (!i) continue;
      ChanDraw.quoteChanged();current=series.paint();checkTracked(current,series.data);
    }
    assert.ok(current.result.centers.some(z=>z.confirmed) && current.result.signals.some(s=>s.confirmed));
    ChanDraw.leave();
  },
  async resumeMinuteSnapshot() {
    const {paint,painted,send,web,subscriptions,data,quotes}=await minuteChart();
    const native=structuredClone(data.klines);
    send(4);openLine();action('hidden');await flush();
    const saved=web.remote.lines[0].snapshot;
    assert.equal(saved.rows.at(-1)[1],18);
    action('hidden');paint();
    assert.equal(subscriptions.length,2);
    ChanDraw.place(1);await flush();
    assert.deepEqual(web.remote.lines[0].snapshot,saved,'reopening before the first frame must not rewind A');
    assert.deepEqual(web.remote.lines[1].snapshot,saved,'the successor must start at the same cutoff');
    quotes[symbol]={last_price:17,quote_trade_date:date,timestamp:Date.parse(date+'T10:03:59+08:00')};
    send(2,subscriptions.at(-1));
    const b=paint();
    assert.equal(price(b),18);
    assert.equal(b.bars.at(-1).through,stamp(604));
    assert.equal(painted.get(b.line.id).quote,undefined);
    assert.equal(painted.get('a').v.map(6),6);
    assert.deepEqual(data.klines,native);
    ChanDraw.remove();await flush();ChanDraw.leave();await ChanDraw.load();
    assert.equal(price(paint()),18,'reloading without a frame must retain the saved tail');
    openLine();action('relocate');ChanDraw.place(0);await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],18);
    action('hidden');await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],18);
    action('hidden');
    data.klines.push({...native.at(-1),date:stamp(605),high:16});
    data.meta.bars_asof=stamp(603);
    assert.equal(price(paint()),18,'an older partial native bar must not supersede a newer preview');
    data.meta.bars_asof=stamp(604);
    ChanDraw.quoteChanged();
    assert.equal(price(paint()),16,'a native observation at the same cutoff takes precedence');
    data.meta.bars_asof=stamp(605);
    data.klines.at(-1).high=17;
    ChanDraw.place(1);await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],17);
    assert.equal(web.remote.lines[0].snapshot.partialCount,0);
    ChanDraw.leave();
  },
  async transferMinuteSnapshot() {
    const {paint,painted,send,web,data,subscriptions}=await minuteChart();
    send(4);openLine();action('hidden');
    ChanDraw.undo(STATE.draw.undo.pop());
    assert.equal(price(paint()),18,'undoing hide must retain the last observed market data');
    ChanDraw.place(1);
    const b=paint();
    assert.equal(price(b),18);
    await flush();
    const preDelete=web.remote.lines[0].snapshot;
    send(7,subscriptions.at(-1));action('hidden');await flush();
    ChanDraw.leave();await ChanDraw.load();
    openLine();action('hidden');ChanDraw.remove();await flush();
    const saved=web.remote.lines[0].snapshot;
    assert.deepEqual(saved.through,[[6,stamp(605)],[7,stamp(607)]]);
    assert.equal(price(paint()),21,'the restored predecessor follows the last known preview');
    ChanDraw.undo(STATE.draw.undo.pop());await flush();
    assert.deepEqual(web.remote.lines[0].snapshot,preDelete,'undoing delete must re-freeze the original predecessor');
    assert.equal(price(paint()),21);
    assert.equal(price(painted.get('a').v),18);
    data.klines.push({...data.klines.at(-1),date:stamp(605),high:19,low:14});
    data.meta.bars_asof=stamp(605);
    ChanDraw.quoteChanged();
    const actual=paint();
    assert.equal(actual.bars[6],data.klines.at(-1),'an official close corrects only the earlier slot');
    assert.equal(actual.bars[7].through,stamp(607));
    assert.equal(price(actual),21);
    ChanDraw.place(1);
    ChanDraw.undo(STATE.draw.undo.pop());
    assert.equal(price(paint()),21);
    assert.equal(data.klines.length,7);
    ChanDraw.leave();
  },
  async isolatedMinuteSnapshot() {
    const {paint,painted,send,web,data}=await minuteChart();
    send(4);openLine();action('hidden');await flush();
    const saved=web.remote.lines[0].snapshot;
    action('hidden');
    const tail=data.klines.pop();
    assert.equal(paint(),undefined,'a missing native slot prevents attachment of a detached preview');
    assert.ok(painted.get('a').v.missing);
    ChanDraw.beforeAdjust();await flush();
    assert.deepEqual(web.remote.lines[0].snapshot,saved,'an unbridgeable gap must not overwrite a newer saved snapshot');
    data.klines.push(tail);
    data.meta.adjust='none';
    ChanDraw.place(1);await flush();
    assert.equal(web.remote.lines[1].snapshot.rows.at(-1)[1],14,'other adjustment uses its own data');
    ChanDraw.remove();
    data.meta.adjust='forward';
    data.segment_window={};
    ChanDraw.place(1);await flush();
    assert.deepEqual(web.remote.lines[0].snapshot,saved);
    assert.equal(web.remote.lines[1].snapshot.rows.at(-1)[1],14,'historical windows cannot import the pending preview');
    ChanDraw.leave();
  },
  async suspendMinuteSnapshot() {
    const {paint,send,web,subscriptions,first}=await minuteChart();
    send(4);
    STATE.draw.visible=false;ChanDraw.suspend();
    assert.ok(first.stopped);
    send(6);
    STATE.draw.visible=true;ChanDraw.quoteChanged();
    assert.equal(price(paint()),18,'showing the drawing layer must not lose the last received preview');
    const resumed=subscriptions.at(-1);
    ChanDraw.setVisible(false);
    assert.ok(resumed.stopped && STATE.draw.visible && !STATE.draw.chanFuture);
    send(6,resumed);
    redrawDrawings();
    assert.equal(paint(),undefined,'the indicator switch suppresses the Chan overlay');
    assert.deepEqual(ChanDraw.capture(),[]);
    ChanDraw.setVisible(true);
    ChanDraw.quoteChanged();
    assert.ok(STATE.draw.chanFuture);
    assert.equal(price(paint()),18,'toggling the indicator keeps the preview and ignores late frames');
    assert.equal(web.puts.length,0,'layer visibility is not an edit');
    send(2,subscriptions.at(-1));ChanDraw.place(1);await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],18);
    send(7,subscriptions.at(-1));assert.equal(price(paint()),21);
    ChanDraw.leave();
  },
  async freezeBetweenFrames() {
    // 改动笔规则、删除最新线都会使上一帧的视图失效。下一帧绘制之前仍然可以继续操作。
    const {paint,painted,send,web}=await minuteChart();
    const check=async high=>{
      const active=paint();
      assert.equal(price(active),high);
      assert.equal(price(painted.get('a').v),high,'A must freeze from the same frame B was created with');
      await flush();
      const l=web.remote.lines[0];
      assert.equal(l.rule,'old');
      assert.equal(l.snapshot.rows.at(-1)[1],high);
      assert.equal(l.snapshot.through.at(-1)[1],stamp(600+high-14));
    };
    openLine();action('old');
    send(2);ChanDraw.place(1);
    await check(16);
    send(3);ChanDraw.remove();ChanDraw.place(1);
    await check(17);
    ChanDraw.remove();openLine();send(4);action('hidden');
    await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],18,'hiding before paint also saves the latest frame');
    // 最新线隐藏后停止接收，下一次新建不能再用原生旧柱覆盖它。
    ChanDraw.place(1);
    await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],18);
    ChanDraw.leave();
  },
  async adjustBeforePaint() {
    const {data,paint,web}=await tracking('1d',['05-25','05-26','05-27','05-28','05-29','06-01'].map(t=>'2026-'+t));
    paint();openLine();action('old');
    data.klines.at(-1).high=19;
    ChanDraw.beforeAdjust();
    data.meta.adjust='none';
    ChanDraw.place(1);
    await flush();
    assert.equal(web.remote.lines[0].snapshot.rows.at(-1)[1],19);
    ChanDraw.leave();
  },
  async staleQuote() {
    const {paint,painted,send,quotes,data}=await minuteChart();
    const show=(time,day=date)=>{
      quotes[symbol]={last_price:12.5,quote_trade_date:day,timestamp:Date.parse(date+'T'+time+'+08:00')};
      ChanDraw.quoteChanged();paint();
      return painted.get('a').quote?.time;
    };
    send(4);
    assert.equal(show('09:58:30'),undefined,'same-day quote predating the latest synthesized bar');
    assert.equal(show('10:03:59'),undefined);
    assert.equal(show('10:04:00'),'10:04:00');
    assert.equal(show('10:04:01'),'10:04:01');
    assert.equal(show('10:04:02','2026-05-29'),undefined);
    data.klines.push({date:stamp(605),high:19,low:14,close:17});
    data.meta.bars_asof=stamp(604)+':30.125000+08:00';
    assert.equal(show('10:04:30.124'),undefined,'respect sub-minute native observations');
    assert.equal(show('10:04:30.125'),'10:04:30');
    assert.equal(show('10:04:45'),'10:04:45','do not compare against a future 10:05 label');
    data.meta.bars_asof=stamp(605);
    assert.equal(show('10:04:59'),undefined);
    assert.equal(show('10:05:00'),'10:05:00');
    ChanDraw.leave();
  },
  async hiddenPivotTime(synthetic=false) {
    const prices=[13,12,13,14,15,16,15,14,13,12,14,16,17,18,17,16,15,14,16,18,19,20,19,18];
    const dates=prices.map((p,i)=>stamp(575+5*i));
    const {paint,painted,subscriptions,data}=await tracking('5m',dates);
    data.klines=prices.map((p,i)=>({date:dates[i],open:p,high:p+.2,low:p-.2,close:p,
      macd_hist:i<8?5:i<15?1:2,macd_dif:i<8?5:i<15?1:2}));
    if (synthetic) data.klines.pop();
    data.meta.bars_asof=stamp(686)+':45';
    const drawPivot=pt=>{STATE.draw.drawings=[Drawings.createDrawing('rect',[{t:dates[9],p:11},pt])];};
    drawPivot(synthetic?{t:null,off:1,p:13}:{t:dates[23],p:13});
    paint();
    const [first]=subscriptions;
    const send=n=>first.onChange({symbol,period:'5m',user_id:owner,adjust:'forward',status:'ok',
      sessions:[[570,690],[780,900]],phase:'end',asOf:stamp(685+n),
      bars:Array.from({length:n},(_,i)=>({time:stamp(686+i),open:18,high:18.2,low:17.8,close:18}))});
    if (synthetic) send(1);
    ChanDraw.place(1);
    const check=(expected=stamp(686))=>{
      paint();
      const a=painted.get('a').v;
      const signal=a.result.signals.find(s=>s.unit==='pen' && s.current.number===5);
      assert.equal(a.bars.at(-1).through,stamp(686));
      assert.deepEqual([signal.kind,signal.reference.number,signal.confirmedTime],['double',1,expected]);
    };
    check();
    send(2);check();
    assert.equal([...painted.values()].find(p=>p.v.live).v.bars.at(-1).through,stamp(687));
    action('hidden');check();
    assert.ok(first.stopped);
    await flush();ChanDraw.leave();await ChanDraw.load();
    check();assert.equal(subscriptions.length,1);
    openLine();action('hidden');check();
    data.meta.bars_asof=stamp(690);
    if (synthetic) data.klines.push({date:dates[23],high:19,low:17,close:18});
    ChanDraw.quoteChanged();check();
    // 冻结后新增的右锚点必须允许使用更晚的真实行情时间。
    data.meta.bars_asof=stamp(785);
    data.klines.push({date:stamp(785),high:20,low:18,close:19});
    drawPivot({t:stamp(785),p:13});
    ChanDraw.quoteChanged();check(stamp(785));
    ChanDraw.leave();
  },
  async hiddenSyntheticPivotTime() { await cases.hiddenPivotTime(true); },
  async moveBetweenFrames() {
    const {paint,send,web}=await minuteChart();
    openLine();
    action('relocate');
    send(2);
    ChanDraw.place(0);
    assert.equal(price(paint()),16);
    await flush();
    const check=(start,high)=>{
      const l=web.remote.lines[0];
      assert.equal(l.start,stamp(start));
      assert.equal(l.snapshot.rows.at(-1)[1],high,'edits use the latest, still unpainted frame');
    };
    check(575,16);
    ChanOverlay.hit=()=>({id:'a',kind:'start'});
    assert.ok(ChanDraw.down({px:0,py:5},null,4));
    ChanDraw.move({px:10,idxF:1,ctx:{n:6}});
    send(3);
    ChanDraw.up();
    assert.equal(price(paint()),17);
    await flush();
    check(580,17);
    ChanDraw.leave();
  },
  async hiddenPreview() {
    const {paint,painted,subscriptions,data,first,send}=await minuteChart();
    STATE.draw.drawings=[Drawings.createDrawing('rect',[{t:stamp(580),p:10,off:0},{t:null,p:16,off:1}])];
    ChanDraw.place(1);
    const check=()=>{
      const a=painted.get('a').v, end=a.result.pens.at(-1).end;
      assert.equal(end.p,15);
      assert.equal(a.map(end.i),6,'a frozen preview keeps its original slot even without a live subscription');
      assert.ok(a.pivotPens?.size,'a frozen pen still intersects its manual pivot');
      assert.ok(STATE.draw.chanFuture,'reserve a visible slot in reading mode');
    };
    paint();check();
    action('hidden');
    assert.equal(paint(),undefined);
    assert.ok(first.stopped);
    check();
    send(2);
    await flush();
    ChanDraw.leave();
    await ChanDraw.load();
    paint();check();
    assert.equal(subscriptions.length,1);
    openLine();action('hidden');
    paint();check();
    assert.equal(subscriptions.length,2);
    data.klines.push({date:stamp(605),high:22,low:12,close:15});
    data.meta.server_time=stamp(605);
    ChanDraw.quoteChanged();
    paint();check();
    ChanDraw.leave();
  },
  async frozenSlots() {
    const {paint,painted,data,send}=await minuteChart();
    send(7);
    ChanDraw.place(1);
    paint();
    const frozen=painted.get('a').v.bars;
    const check=(rows,ctx,expected)=>{
      const project=ChanLines.align(rows,data.klines,'5m',ctx);
      assert.deepEqual([project(5),project(6),project(7)],expected);
    };
    check(frozen,data,[5,6,7]);
    check(frozen,{...data,segment_window:{}},[5,NaN,NaN]);
    for (const change of [{gapBefore:true},{partial:false},{incomplete:true}]) {
      check(frozen.map((b,i)=>i===6?{...b,...change}:b),data,[5,NaN,NaN]);
    }
    const legacy=frozen.map(b=>({...b,gapBefore:undefined}));
    legacy[7].date=stamp(615);
    check(legacy,data,[5,6,NaN]);
    data.klines.push({date:stamp(605),high:21,low:15,close:20});
    check(frozen,data,[5,6,7]);
    data.klines.push({date:stamp(615),high:21,low:15,close:20});
    check(frozen,data,[5,6,NaN]);
    ChanDraw.leave();
  },
  async frozenTimes() {
    const {paint,painted,web,send}=await minuteChart();
    require('../static/js/chan-tooltip.js');
    require('../static/js/chan-panel.js');
    const verify=(v,time)=>{
      const m=v.result.pens.at(-1);
      const tip=ChanTooltip.format([v],5,{plain:true});
      assert.ok(tip.includes(time),tip);
      const el={querySelectorAll:()=>[]};
      const state={open:true,lines:[v.line],line:v.line,adjust:'forward',v,active:!!v.live,
        focus:{kind:'pen',item:m}};
      ChanPanel.render(el,state);
      assert.ok(el.innerHTML.includes((v.live?'跟踪至 ':'冻结至 ')+time));
      assert.ok(el.innerHTML.includes('止 '+time));
      assert.ok(!el.innerHTML.includes(stamp(605)),'period label must not leak into the pen picker');
      ChanLines.applyPivots(v,[{id:'a',left:1,right:6,low:10,high:16}]);
      ChanPanel.render(el,state);
      assert.ok(el.innerHTML.includes('手动中枢内'),'changed readings refresh the same selected pen');
      ChanLines.applyPivots(v,[]);
      ChanPanel.render(el,state);
      assert.ok(!el.innerHTML.includes('手动中枢内'));
    };
    const a=painted.get('a').v;
    const before=ChanTooltip.format([a],5,{plain:true});
    assert.ok(before.includes(stamp(601)));
    ChanDraw.place(1);
    const b=paint();
    const frozen=painted.get('a').v;
    verify(frozen,stamp(601));
    verify(b,stamp(601));
    assert.equal(frozen.bars.at(-1).date,stamp(605),'the slot key remains the original label');
    await flush();
    const snapshot=web.remote.lines[0].snapshot;
    assert.deepEqual(snapshot.through,[[6,stamp(601)]]);
    assert.deepEqual(ChanLines.snapshot(frozen),snapshot);
    const legacy={...snapshot}; delete legacy.through;
    assert.equal(ChanLines.restore(legacy).at(-1).date,stamp(605));
    send(7);
    const later=paint();
    const both=ChanLines.restore(ChanLines.snapshot(later)).slice(-2);
    assert.deepEqual(both.map(bar=>[bar.date,bar.through]),[[stamp(605),stamp(605)],[stamp(610),stamp(607)]]);
    verify(painted.get('a').v,stamp(601));
    // 原生柱后来收盘并创出更高价，区间复盘也必须保留旧线在 10:01 的输入。
    global.window=global;
    global.ChartIndicators=require('../static/js/chart-indicators.js');
    global.ReviewReplay=require('../static/js/review-replay.js');
    require('../static/js/chan-review.js');
    require('../static/js/review-pack.js');
    const capture=require('../static/js/review-capture.js');
    const bars=STATE.klineData.klines.map(({date,...b})=>({...b,time:date}));
    // 当前 10:00 后有两格预判。A 停在第一格的 10:01，B 已看到第二格的 10:07。
    const map=Drawings.buildDateIndexMap(STATE.klineData.klines,'5m');
    const drawings=[1,2,4].map(off=>capture.freezeDrawing(Drawings.createDrawing('rect',
      [{t:stamp(580),p:12},{t:null,off,p:16}]),map,'5m',Drawings.periodBucket));
    const chart=ChanDraw.capture();
    assert.deepEqual(chart[0].previewTimes,[[1,stamp(605),stamp(601)]]);
    assert.deepEqual(chart[1].previewTimes,[[1,stamp(605),stamp(605)],[2,stamp(610),stamp(607)]]);
    const frozenOnly=capture.payload({bars,offset:0,total:6,symbol,period:'5m',
      drawings:drawings.slice(0,1),chanLines:chart.slice(0,1)},{start:0,end:5},{draw:true});
    assert.equal(frozenOnly.objects[0].pivotThrough,stamp(601),'没有跟踪线时也要保留原图框的取证时刻');
    const projected=capture.payload({bars,offset:0,total:6,symbol,period:'5m',drawings,chanLines:chart},
      {start:0,end:5},{draw:true});
    const saved=await ReviewPack.importPack(await ReviewPack.exportPack(projected));
    assert.equal(saved.bars.length,6);
    assert.equal(saved.future.length,0);
    assert.deepEqual(saved.objects.map(o=>[o.progress,o.points[1].time,o.points[1].offset,o.pivotThrough]),[
      [7,stamp(605),undefined,stamp(605)],[8,stamp(610),undefined,stamp(607)],[8,stamp(610),2,stamp(607)]]);
    assert.ok(saved.chanLines.every(line=>!('previewTimes' in line)));
    bars.push({time:stamp(605),open:15,high:19,low:15,close:17,macd_hist:5,macd_dif:.5});
    const doc=capture.payload({bars,offset:0,total:bars.length,symbol,period:'5m',
      name:'冻结进度',drawings:[],chanLines:ChanDraw.capture()},{start:0,end:6},{draw:true});
    const archived=await ReviewPack.importPack(await ReviewPack.exportPack(doc));
    const prefix=capture.payload({bars:bars.slice(0,6),offset:0,total:6,symbol,period:'5m',
      name:'截取',drawings:[],chanLines:ChanDraw.capture()},{start:0,end:5},{draw:true});
    const read=(d,n)=>ChanReview.build(d,ReviewReplay.visible(d,n,'5m').bars,'5m');
    const pack=async d=>ReviewPack.importPack(await ReviewPack.exportPack(d));
    // 截取时 10:05 尚无正式柱，不能凭空加柱。随后补页、保存和回退仍须保留冻结值。
    assert.equal(prefix.future.length,0);
    assert.equal(read(prefix,6)[0].result.forming,false);
    ReviewReplay.applyPage(prefix,{bars:bars.slice(6)});
    assert.equal(price(read(prefix,7)[0]),15);
    const {frozenBars,...base}=doc.chanLines[0], row=frozenBars[0];
    const oldPack={...doc,chanLines:[{...base,frozenMinutes:frozenBars},doc.chanLines[1]]};
    for (const field of ['frozenBars','frozenMinutes']) {
      for (const saved of [[],[row,row],[[...row.slice(0,5),stamp(580)]],
        [[row[0],5,12,...row.slice(3)]],[[...row.slice(0,5),'not a time']]]) {
        assert.throws(()=>ReviewPack.metadata({...doc,chanLines:[{...base,[field]:saved}]}),/冻结/);
      }
    }
    for (const d of [doc,archived,prefix,await pack(prefix),await pack(oldPack)]) {
      for (const n of [7,6,7]) {
        const [old,active]=read(d,n);
        assert.equal(old.bars.at(-1).through,n===7?stamp(601):undefined);
        assert.equal(price(old),n===7?15:14);
        assert.equal(price(active),n===7?19:14);
        assert.equal(old.bars.at(-1).date,n===7?stamp(605):stamp(600));
        assert.equal(old.result.forming,n===7);
      }
      assert.equal((d.future.at(-1)||d.bars.at(-1)).high,19);
    }
    // B 冻结两根预判柱，稿件尚无这两个时间槽。先保存再续播也只能逐根恢复旧值。
    ChanDraw.place(1);
    const pending=capture.payload({bars:bars.slice(0,6),offset:0,total:6,symbol,period:'5m',
      drawings:[],chanLines:ChanDraw.capture()},{start:2,end:5},{draw:true});
    const resumed=await ReviewPack.restore(ReviewPack.metadata(pending),[...ReviewPack.blocks(pending)]);
    ReviewReplay.applyPage(resumed,{bars:[bars[6],{...bars[6],time:stamp(610),high:25}]});
    for (const n of [4,5,6,5,4]) {
      const [first,second,current]=read(resumed,n);
      assert.equal(price(first),n===4?14:15);
      assert.equal(price(second),[14,19,21][n-4]);
      assert.equal(price(current),[14,19,25][n-4]);
      assert.deepEqual(second.bars.slice(6).map(b=>b.through),[stamp(605),stamp(607)].slice(0,n-4));
    }
    ChanDraw.leave();
  },
  async minuteTracking() {
    const {web,subscriptions,painted,quotes,data,paint,first,send}=await minuteChart();
    quotes[symbol]={last_price:16.5,quote_trade_date:date,timestamp:Date.parse(date+'T10:01:30+08:00')};
    ChanDraw.quoteChanged();
    assert.equal(price(paint()),15,'tick preview must not mutate the minute high');
    assert.equal(painted.get('a').quote.price,16.5);
    send(2);
    ChanDraw.place(1);
    const b=paint();
    assert.equal(price(b),16,'creating B uses the latest frame immediately');
    const a=painted.get('a').v;
    assert.equal(price(a),16,'freeze A at the latest frame even before a paint');
    data.klines.forEach((bar,i)=>assert.equal(a.map(i),i,'native time slots stay in place'));
    assert.equal(a.map(a.result.pens.at(-1).end.i),b.result.pens.at(-1).end.i,
      'both endpoints project to the same preview slot before the native bar is received');
    assert.equal(painted.get('a').quote,null);
    assert.equal(subscriptions.length,1,'the same chart should only request minutes once');
    send(3);
    assert.equal(price(paint()),17);
    assert.equal(price(painted.get('a').v),16,'only B advances');
    assert.equal(data.klines.at(-1).high,14,'preview does not overwrite the native feed');
    ChanDraw.remove();
    assert.equal(price(paint()),17,'deleting B immediately resumes A');
    assert.equal(subscriptions.length,1);
    await flush();
    assert.equal(web.puts[0].lines[0].snapshot.rows.at(-1)[1],16);
    const native={date:stamp(605),open:15,high:18,low:15,close:16,macd_hist:1,macd_dif:.3};
    data.klines.push(native);
    data.meta.server_time=stamp(605);
    ChanDraw.quoteChanged();
    const calibrated=paint();
    assert.equal(price(calibrated),18,'official bar replaces the preview');
    assert.equal(calibrated.result.forming,false);
    ChanDraw.leave();
    assert.ok(first.stopped && !first.options.active());
    STATE.period='1m';
    STATE.klineData={...data,period:'1m'};
    await ChanDraw.load();
    send(4);
    assert.equal(paint(),undefined,'a late callback cannot carry 5m lines into 1m');
    ChanDraw.leave();
    STATE.period='5m';
    STATE.klineData=data;
    await ChanDraw.load();
    assert.equal(price(paint()),18,'switching back re-reads the chart and resumes the latest line');
    assert.equal(subscriptions.length,2);
    send(7);
    ChanDraw.quoteChanged();
    assert.equal(price(paint()),18,'a stopped subscription cannot write into a later visit to the same chart');
    ChanDraw.leave();
  },
  async nativeTracking() {
    global.window=global;
    global.ChartIndicators=require('../static/js/chart-indicators.js');
    global.ReviewReplay=require('../static/js/review-replay.js');
    require('../static/js/chan-review.js');
    require('../static/js/review-pack.js');
    const capture=require('../static/js/review-capture.js');
    const formats={
      '1m':['09:55','09:56','09:57','09:58','09:59','10:00'].map(t=>date+' '+t),
      '1d':['05-25','05-26','05-27','05-28','05-29','06-01'],
      '1w':['04-27','05-04','05-11','05-18','05-25','06-01'],
      '1M':['01-30','02-27','03-31','04-30','05-29','06-01'],
    };
    for (const [period,labels] of Object.entries(formats)) {
      const {data,paint,painted,subscriptions}=await tracking(period,
        period==='1m'?labels:labels.map(t=>'2026-'+t));
      const price=v=>v.result.pens.at(-1).end.p;
      assert.equal(price(paint()),14);
      ChanDraw.place(1);
      paint();
      const last=data.klines.at(-1);
      if (period==='1m') data.klines.push({...last,date:date+' 10:01',high:16,low:15});
      else {
        Object.assign(last,{high:16,low:12,macd_hist:12,macd_dif:1.2});
        if (period==='1d') {
          data._lastTailQuoteStamp={date,ts:100};
          data._lastQuoteStamp={date,ts:101};
        } else last.date='2026-06-02';
      }
      ChanDraw.quoteChanged();
      const updated=paint();
      assert.equal(price(updated),16,period+' must follow the latest native bar outside edit mode');
      assert.equal(price(painted.get('a').v),14,'a frozen line keeps its original price');
      if (period!=='1m') {
        const bars=data.klines.map(({date,...b})=>({...b,time:date}));
        if (period==='1d') bars.at(-1).macd_pending=true;
        const d=capture.payload({bars,offset:0,total:bars.length,symbol,period,drawings:[],
          incomplete:true,chanLines:ChanDraw.capture()},{start:2,end:5},{draw:true});
        for (const doc of [d,await ReviewPack.importPack(await ReviewPack.exportPack(d))]) {
          const tail=doc.bars.at(-1),original={...tail};
          const read=n=>ChanReview.build(doc,ReviewReplay.visible(doc,n,period).bars,period);
          const [old,live]=read(4);
          const b=old.bars.at(-1);
          assert.deepEqual([price(old),b.low,b.macd_hist,b.macd_dif],[14,14,5,.5],period+' frozen inputs');
          assert.ok(!b.macd_pending && b.partial);
          assert.equal(b.date,date,'weekly and monthly bars keep the original label');
          assert.equal(price(live),16);
          assert.equal(live.bars.at(-1).macd_hist,period==='1d'?null:12);
          assert.equal(read(3)[0].result.forming,false);
          assert.equal(price(read(4)[0]),14);
          assert.deepEqual(tail,original);
        }
      }
      if (period==='1d') {
        assert.equal(updated.bars.at(-1).macd_hist,null);
        data._lastTailQuoteStamp.ts=101;
        ChanDraw.quoteChanged();
        assert.equal(paint().bars.at(-1).macd_hist,last.macd_hist);
      }
      assert.equal(subscriptions.length,0,'native charts need no minute preview requests');
      await flush();
      ChanDraw.leave();
    }
  },
  styles() {
    for (const field of ['fractals','turns']) {
      assert.equal(ChanLines.defaults.show[field],false);
      assert.equal(one.show[field],false);
      assert.equal(ChanLines.effective(one,{[field]:true}).show[field],true);
      const pinned={...one,overrides:{[field]:true}};
      assert.equal(ChanLines.effective(pinned,{[field]:false}).show[field],true);
      assert.equal(ChanLines.follow(pinned,field).show[field],false);
    }
    const old={...two,width:2,rule:'old',show:{...two.show,merged:true,fractals:true,turns:true},levels:[1,3],
      snapshot:{rows:[[date,11,10,0,0]]}};
    const original=structuredClone(old);
    const defaults={fractals:false,'level-1':true,'level-2':false};
    const visible=ChanLines.effective(old,defaults);
    assert.equal(visible.color,two.color);
    assert.equal(visible.width,2);
    assert.equal(visible.show.fractals,false);
    assert.equal(visible.show.turns,true,'an untouched legacy layer keeps its saved value');
    assert.equal(visible.show.merged,true);
    assert.deepEqual(visible.levels,[2,3]);
    assert.deepEqual(old,original,'resolving account style must not mutate previous lines');
    const own={...old,overrides:{fractals:false,width:2,'level-2':false}};
    const changed={...defaults,width:1,fractals:true,'level-2':true};
    const pinned=ChanLines.effective(own,changed);
    assert.equal(pinned.width,2);
    assert.equal(pinned.show.fractals,false);
    assert.deepEqual(pinned.levels,[2,3]);
    const restored=ChanLines.follow(own,'level-2');
    assert.deepEqual(ChanLines.effective(restored,changed).levels,[3]);
    assert.deepEqual(restored.overrides,{width:2,fractals:false});
    assert.deepEqual(own.overrides,{width:2,fractals:false,'level-2':false});
    const all=ChanLines.effective(ChanLines.follow(old),changed);
    assert.equal(all.width,1);
    assert.equal(all.show.merged,false);
    assert.equal(all.color,ChanLines.defaults.color);
    assert.deepEqual(all.levels,[]);
    assert.equal(all.rule,'old');
    assert.equal(all.start,old.start);
    assert.equal(all.snapshot,old.snapshot);
    assert.deepEqual(ChanLines.effective(old,{}),old,'undo the first global edit without losing the old style');
  },
  async account() {
    let failure;
    const remote={user_id:owner,revision:0,preferences:{}};
    global.fetch=async(url,options)=>{
      assert.equal(url,'/api/chan-lines/preferences');
      if (!options) return Response.json(remote);
      const {revision,user_id,preferences}=JSON.parse(options.body);
      if (failure==='offline') throw Error('offline');
      if (remote.user_id!==user_id) return Response.json({code:'user'},{status:409});
      if (revision!==remote.revision) return Response.json({code:'revision'},{status:409});
      remote.preferences=Object.fromEntries(Object.entries(preferences).reverse());
      remote.revision++;
      if (failure==='lost') throw Error('lost');
      return Response.json({revision:remote.revision});
    };
    const p=await ChanLines.accountStore(owner).read();
    const stale=await ChanLines.accountStore(owner).read();
    failure='offline';
    await p.save({pens:false});
    assert.ok(p.unsaved && p.saveError);
    assert.deepEqual((await p.read()).preferences,{pens:false});
    failure=null;
    await p.retry();
    assert.deepEqual(remote.preferences,{pens:false});
    failure='lost';
    await p.save({pens:true,width:1});
    failure=null;
    await p.save({pens:false,width:2});
    assert.deepEqual(remote.preferences,{width:2,pens:false});
    assert.equal(p.revision,3);
    await stale.save({pens:true});
    assert.ok(stale.conflict);
    assert.deepEqual(remote.preferences,{width:2,pens:false});
    remote.user_id=owner+1;
    await assert.rejects(ChanLines.accountStore(owner).read(),/账号/);
    await p.save({pens:true});
    assert.match(p.conflict,/登录账号/);
  },
  async accountRefresh() {
    const dom={}, pending=[];
    let channel;
    global.BroadcastChannel=class {
      constructor(){channel=this;}
      postMessage(){}
    };
    global.document={getElementById:id=>dom[id]??={dataset:{}}};
    const draw={_loadedUserId:owner,visible:true,enabled:true,tool:'select',undo:[]};
    global.STATE={symbol,period,draw,adjust:'forward',klineData:{symbol,period}};
    global.selectDrawing=()=>ChanDraw.deselect();
    global.redrawDrawings=global.applyDrawPanLock=()=>{};
    global.showToast=msg=>{throw Error(msg);};
    global.fetch=async url=>{
      if (url.endsWith('/preferences')) return new Promise(resolve=>pending.push(resolve));
      const style={revision:1,preferences:{width:1,fractals:false}};
      return Response.json({user_id:draw._loadedUserId,symbol,period,lines:[one,two],revision:1,style});
    };
    require('../static/js/chan-draw.js');
    ChanDraw.init();await ChanDraw.load();
    const style=()=>ChanDraw.capture()[0];
    assert.equal(style().show.fractals,false);
    draw.undo=[{op:'chan',preferences:{}},{op:'chan',before:[one]},{op:'add'}];
    const update=async revision=>{
      channel.onmessage({data:{owner,styleRevision:revision}});
      await flush();
    };
    await update(2);await update(3);
    const reply=async (i,width)=>{
      pending[i](Response.json({user_id:owner,revision:i+2,preferences:{width,fractals:true}}));
      await flush();
    };
    await reply(1,2);await reply(0,1);
    assert.equal(style().width,2,'earlier cross-tab response must not overwrite a newer snapshot');
    assert.equal(style().show.fractals,true);
    assert.deepEqual(draw.undo.map(o=>o.op),['chan','add'],'drop only outdated global undo entries');
    await update(4);
    draw._loadedUserId=owner+1;await ChanDraw.load();
    await reply(2,2);
    assert.equal(style().width,1,'a delayed account update must stay with its own account');
    assert.equal(style().show.fractals,false);
    await update(5);assert.equal(pending.length,3);
    draw._loadedUserId=owner;await ChanDraw.load();
    assert.equal(style().width,2,'an older style bundled with the line list cannot replace current preferences');
    ChanDraw.leave();
  },
  async queued() {
    for (const failure of ['offline','500']) {
      const web=server(), s=await read();
      web.fail=failure;
      s.save([one,two]);
      await s.save([two]);
      assert.ok(s.saveError && !s.conflict);
      assert.deepEqual(s.lines,[two]);
      assert.deepEqual((await s.read()).lines,[two], 'a reread must not overwrite a pending edit');
      web.fail=null;
      await s.retry();
      assert.deepEqual(web.remote.lines,[two]);
      assert.equal(web.remote.revision,2);
      assert.ok(!s.unsaved && !s.saveError);
      web.fail=failure;
      await s.save([one]);
      web.fail=null;
      await s.save([]);
      assert.deepEqual(web.remote.lines,[]);
    }
  },
  async lost() {
    const web=server(), s=await read();
    web.fail='lost';
    await s.save([one,two]);
    assert.equal(web.remote.revision,2);
    web.fail=null;
    await s.save([two]);
    assert.deepEqual(web.remote.lines,[two]);
    assert.equal(web.remote.revision,3);
    assert.equal(s.revision,3);
    web.fail='offline';
    await s.save([]);
    web.remote.lines=[one];
    web.remote.revision++;
    web.fail=null;
    await s.save([one,two]);
    assert.ok(s.conflict);
    await s.retry();
    assert.deepEqual(web.remote.lines,[one], 'another page has committed an unrelated edit');
    assert.throws(()=>s.save([]),/重新读取/);
    const other=await read();
    web.active=22;
    await other.save([]);
    assert.ok(other.conflict);
    assert.deepEqual(web.remote.lines,[one]);
  },
  async snapshotUndo(action) {
    // 实际控制器、行情分析和保存队列。只替换 DOM、画布和服务器，允许两种复权交错编辑。
    const web=server(),dom={};
    web.remote.lines=[];
    const draw={enabled:true,visible:true,tool:'select',undo:[],_loadedUserId:owner};
    const meta={adjust:'forward',server_time:date+' 10:00'};
    const tail={date,high:5,low:4,macd_hist:1,macd_dif:.3};
    const data={symbol,period,meta,klines:[tail]};
    Object.assign(global,{
      BroadcastChannel:undefined, Drawings:require('../static/js/drawings.js'),
      ChanAnalysis:require('../static/js/chan-analysis.js'), ChanLive:require('../static/js/chan-live.js'),
      document:{getElementById:id=>dom[id]??={dataset:{},querySelectorAll:()=>[]}},STATE:{draw,symbol,period,klineData:data},
      ChanOverlay:{paint(){}},marketStore:{quotes:{}},
      selectDrawing:()=>ChanDraw.deselect(),drawMapper:()=>null,C:()=>({}),
      applyDrawPanLock(){},redrawDrawings(){},setDrawTool(){},showToast(){},
    });
    require('../static/js/chan-panel.js');
    require('../static/js/chan-draw.js');
    ChanDraw.init();await ChanDraw.load();
    const paint=()=>ChanDraw.paint({save(){},restore(){}},{},{bars:data.klines});
    const run=key=>{dom['chan-panel'].onclick({target:{closest:()=>({dataset:{act:key}})}});paint();};
    const change=basis=>{ChanDraw.beforeAdjust();meta.adjust=basis;paint();};
    const undo=()=>{
      const at=draw.undo.findLastIndex(ChanDraw.canUndo);
      assert.ok(at>=0);
      ChanDraw.undo(draw.undo.splice(at,1)[0]);paint();
    };
    const high=()=>web.remote.lines[0].snapshot.rows.at(-1)[1];
    ChanDraw.place(0);paint();
    run('scope-local');run('width');
    if (action==='delete') {
      change('none');ChanDraw.place(0);paint();
      run('delete');change('forward');
      tail.high=5.4;paint();
      dom['chan-state'].onclick();run('scope-local');run('layer-merged');
      change('none');await flush();
      assert.equal(high(),5.4,'deleting B lets A catch up');
      undo();await flush();
      assert.equal(high(),5,'undo deletion restores the pre-resume frozen price of A');
      assert.equal(web.remote.lines[0].overrides.merged,true,'keep the later style edit on A');
    } else {
      run(action);
      tail.high=5.4;paint();change('none');
      ChanDraw.place(0);paint();change('forward');await flush();
      assert.equal(high(),5.4,'switching froze the newest quote');
      undo();await flush();
      assert.equal(high(),5.4,'undoing a style must not roll back market data');
    }
    assert.equal(web.remote.lines[0].overrides.width,2);
    assert.deepEqual(web.remote.lines.map(l=>l.adjust),['forward','none']);
    ChanDraw.leave();
  },
  async undoOneStyle(){await cases.snapshotUndo('follow-width');},
  async undoAllStyles(){await cases.snapshotUndo('follow-all');},
  async undoCrossDelete(){await cases.snapshotUndo('delete');},
  async adjustmentUndo() {
    const web=server(), dom={};
    const b={...two,adjust:'none',overrides:{width:2}};
    const c={...two,id:'c',adjust:'hfq',rule:'old'};
    web.remote.lines=[one,b,c];
    global.BroadcastChannel=undefined;
    global.document={getElementById:id=>dom[id]??={dataset:{}}};
    const draw={enabled:true,visible:true,tool:'select',undo:[],_loadedUserId:owner};
    const meta={adjust:'forward'};
    global.STATE={draw,symbol,period,klineData:{symbol,period,meta}};
    global.selectDrawing=()=>ChanDraw.deselect();
    global.applyDrawPanLock=global.redrawDrawings=global.showToast=()=>{};
    require('../static/js/chan-draw.js');
    ChanDraw.init();await ChanDraw.load();
    const remove=async basis=>{
      meta.adjust=basis;
      dom['chan-state'].onclick();
      assert.ok(ChanDraw.remove());
      await flush();
      return draw.undo.at(-1);
    };
    const aOp=await remove('forward');
    assert.deepEqual(web.remote.lines,[b,c]);
    const bOp=await remove('none');
    assert.deepEqual(web.remote.lines,[c]);
    assert.ok(!ChanDraw.canUndo(aOp) && ChanDraw.canUndo(bOp));
    ChanDraw.undo(aOp);await flush();
    assert.equal(web.puts.length,2,'even direct undo cannot save another adjustment');
    meta.adjust='forward';
    ChanDraw.undo(aOp);await flush();
    assert.deepEqual(web.remote.lines,[one,c],'only the requested deletion was undone');
    meta.adjust='none';
    ChanDraw.undo(bOp);await flush();
    assert.deepEqual(web.remote.lines,[one,b,c],'restore creation order even when both deletions were at index zero');
    assert.equal(ChanDraw.capture()[0].width,2);
    ChanDraw.leave();
  },
  async switching() {
    const web=server(), dom={}, events={}, toasts=[];
    global.BroadcastChannel=class {
      constructor(){web.channel=this;}
      postMessage(){}
    };
    global.addEventListener=(key,fn)=>{events[key]=fn;};
    global.document={getElementById:id=>dom[id]??={dataset:{}}};
    const dr={enabled:true,visible:true,tool:'select',undo:[]};
    global.STATE={draw:dr,adjust:'forward'};
    global.selectDrawing=()=>ChanDraw.deselect();
    global.applyDrawPanLock=global.redrawDrawings=()=>{};
    global.showToast=(text,opts)=>toasts.push({text,...opts});
    require('../static/js/chan-draw.js');
    const load=async(user_id=owner,ticker=symbol,frame=period)=>{
      ChanDraw.leave();
      STATE.period=frame;STATE.symbol=ticker;
      STATE.klineData={symbol:ticker,period:frame};
      dr._loadedUserId=web.active=user_id;
      await ChanDraw.load();
      await flush();
    };
    ChanDraw.init();
    await load();
    web.fail='offline';
    dom['chan-state'].onclick();
    ChanDraw.remove();
    await flush();
    const button=toasts.at(-1);
    assert.equal(button.actionLabel,'重试保存');
    assert.deepEqual(ChanDraw.capture(),[]);
    web.channel.onmessage({data:{key:owner+':'+symbol+':1d',revision:4}});
    await flush();
    assert.deepEqual(ChanDraw.capture(),[]);
    ChanDraw.paint(null,null,null);
    assert.equal(dom['chan-state'].hidden,false,'failed deletion of final line must leave retry reachable');
    const count=web.puts.length;
    await load(22);
    button.onAction();
    events.online();
    await load(owner,'000002.SZ');
    await load(owner,symbol,'1w');
    assert.equal(web.puts.length,count);
    await load();
    assert.deepEqual(ChanDraw.capture(),[]);
    assert.equal(web.puts.length,count+1);
    web.fail=null;
    events.online();
    await flush();
    assert.deepEqual(web.remote.lines,[]);
    assert.equal(web.remote.revision,2);
    assert.ok(web.puts.every(b=>b.symbol===symbol && b.period===period && b.user_id===owner));
    web.remote.lines=[one];
    web.remote.revision++;
    await load();
    web.fail='offline';
    dom['chan-state'].onclick();
    ChanDraw.remove();
    await flush();
    const retry=toasts.at(-1);
    web.fail=null;
    web.remote.lines=[two];
    web.remote.revision++;
    retry.onAction();
    await flush();
    const reload=toasts.at(-1);
    assert.equal(reload.actionLabel,'重新读取');
    retry.onAction();
    await flush();
    assert.deepEqual(ChanDraw.capture(),[],'an earlier retry button must never discard a conflicting draft');
    reload.onAction();
    await flush();
    assert.equal(ChanDraw.capture()[0].color,two.color);
  },
};
module.exports=async key=>cases[key]();
