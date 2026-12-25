'use strict';
const assert=require('node:assert/strict');
const M=require('../static/js/macd-ellipses.js');
const day=i=>new Date(Date.UTC(2026,0,i+1)).toISOString().slice(0,10);
const bars=values=>values.map((macd_hist,i)=>({time:day(i),macd_hist}));
const circle=(id,a,b=a,extra={})=>({id,start:day(a),end:day(b),mode:'range',color:'red',adjust:'forward',refs:{},...extra});
const run=(items,rows,opts={})=>M.analyze(items,rows,{period:'1d',adjust:'forward',...opts});
const summary=r=>[r.refId,r.refArea,r.change,r.status,r.reason];
const cases={
  modes() {
    const rows=bars([-3,-1,1,2,4,3,1,-2,-3,1,2,1,-2,-3].map(x=>x/100));
    const items=['range','both','wave'].map(mode=>circle(mode,3,10,{mode}));
    items.push(circle('invert',10,3,{color:'green'}),circle('negative',7,8,{mode:'wave'}));
    for (const o of [...items,...rows]) Object.freeze(o);
    const [range,both,wave,invert,green]=run(items,rows);
    assert.deepEqual([range.first,range.last,range.red.area,range.red.count,range.green],[3,10,.13,6,undefined]);
    assert.deepEqual([both.red.area,both.green.area,both.green.count],[.13,.05,2]);
    assert.deepEqual([wave.first,wave.last,wave.red.count,wave.red.area],[2,6,5,.11]);
    assert.deepEqual([invert.first,invert.last,invert.green.area],[3,10,.05]);
    assert.deepEqual([green.first,green.last,green.green.area,green.red],[7,8,.05,undefined]);
    const [zero]=run([circle('z',0,1,{mode:'both'})],bars([0,-0]));
    assert.equal(zero.red.reason,'无红柱');
    assert.equal(zero.green.reason,'无绿柱');
    assert.equal(zero.red.area,null);
    assert.equal(zero.green.change,null);
    assert.equal(run([circle('a',0,1)],bars([1])).length,0);
    assert.deepEqual(run(items,[]),[]);
  },
  reference() {
    const rows=bars([20,11,-2,9,3,-8,5]);
    const a=circle('a',0),b=circle('b',1,2),c=circle('c',3,6);
    const old=circle('old',2,2,{color:'green'}),bad=circle('share',2,3);
    const hfq=circle('hfq',1,2,{adjust:'hfq'});
    assert.equal(run([a,c],rows)[1].red.refId,'a');
    const result=run([a,c,b,old,bad,hfq],rows);
    assert.equal(result.length,5);
    assert.deepEqual(result[1].red.options,['b','a']);
    assert.equal(result[1].red.refId,'b');
    assert.equal(run([bad,old,b,c,a],rows)[3].red.refId,'b');
    assert.equal(run([a,c,old,bad],rows)[1].red.refId,'a');
    assert.equal(run([a,c,hfq],rows,{adjust:'hfq'})[0].red.refId,null);
    assert.equal(M.analyze([a,hfq],rows)[1].red.refId,null);
    // 同一终点时优先更近的起点，同区间 ID 固定裁决，和创建顺序无关。
    const d=circle('d',0,2),e=circle('e',1,2);
    assert.deepEqual(run([c,e,d,b],rows)[0].red.options,['b','e','d']);
  },
  binding() {
    const rows=bars([10,-20,3,5,-10]);
    const a=circle('a',0,1,{mode:'both'}),b=circle('b',2),c=circle('c',3,4,{mode:'both'});
    const auto=run([a,b,c],rows)[2];
    assert.deepEqual(summary(auto.green),['a',20,-50,'confirmed','']);
    assert.equal(auto.red.refId,'b');
    assert.equal(auto.red.status,'none');
    c.refs.red='a';
    const analyze=x=>run([...x,b,c],rows).at(-1);
    const active=analyze([a]);
    assert.deepEqual(summary(active.red),['a',10,-50,'confirmed','']);
    for (const prior of [[],[circle('a',1,1,{color:'green'})],[circle('a',1,3)]]) {
      const r=analyze(prior);
      assert.deepEqual(summary(r.red),[null,null,null,'none','参照失效']);
      assert.equal(r.red.area,5);
      assert.equal(c.refs.red,'a');
    }
    assert.deepEqual(analyze([a]),active);
    c.refs.red='@missing';
    const clipped=analyze([a]);
    assert.equal(clipped.red.reason,'参照未截入');
    assert.equal(clipped.red.change,null);
    assert.deepEqual(clipped.green,active.green);
  },
  live() {
    const items=[circle('a',0),circle('b',1,2,{mode:'both'})];
    const rows=bars([10,6,2]);
    const step=(h,forming=true)=>{
      rows[2].macd_hist=h;
      return run(items,rows,{forming})[1];
    };
    assert.deepEqual(summary(step(2).red),['a',10,-20,'candidate','']);
    assert.equal(step(2).red.count,2);
    assert.equal(step(4).red.status,'none');
    assert.equal(step(5).red.status,'none');
    assert.equal(step(0).green.count,0);
    assert.equal(step(-3).green.area,3);
    assert.equal(step(-3).red.area,6);
    assert.equal(step(3).red.status,'candidate');
    assert.deepEqual(summary(step(3,false).red),['a',10,-10,'confirmed','']);
    const pair=[circle('a',0,1),circle('b',2)];
    const exact=run(pair,bars([.1,.2,.3]))[1].red;
    assert.equal(exact.status,'none');
    assert.equal(exact.change,0);
    assert.equal(run(pair,bars([.1,.2,.2999999999]))[1].red.status,'confirmed');
    assert.equal(run(pair,bars([.1,.2,.3-Number.EPSILON/4]))[1].red.status,'confirmed');
    assert.equal(run(pair,bars([.1,.2,-.03]))[1].red.reason,'无红柱');
  },
  boundary() {
    const items=[circle('a',0),circle('c',2,2,{mode:'wave'})];
    const step=(values,forming=false)=>run(items,bars([10,-3,3,5,...values]),{forming})[1];
    assert.equal(step([]).red.status,'candidate');
    for (const next of [0,-1]) {
      assert.equal(step([next],true).red.status,'candidate');
      assert.equal(step([next]).red.status,'confirmed');
      assert.equal(step([next,4],true).last,3);
      assert.equal(step([next,4],true).red.status,'confirmed');
    }
    assert.equal(step([1],true).red.status,'candidate');
    assert.equal(step([3],true).red.status,'none');
    assert.equal(step([3],true).last,4);
    assert.equal(step([]).red.status,'candidate');
    assert.equal(step([null]).red.reason,'数据不足');
  },
  missing() {
    const rows=bars([20,10,5,2]),items=[circle('a',0),circle('b',1),circle('c',2,3)];
    const read=opts=>run(items,rows,opts)[2].red;
    assert.equal(read({pending:true}).reason,'待更新');
    assert.equal(read({pending:true}).status,'none');
    rows[3].partial=true;
    assert.equal(read().status,'candidate');
    rows[3].incomplete=true;
    assert.equal(read().reason,'数据不足');
    rows[3].incomplete=rows[3].partial=false;
    rows[2].partial=true;
    assert.equal(read().reason,'数据不足');
    rows[2].partial=false;
    rows[1].macd_hist=null;
    assert.deepEqual(summary(read()),['b',null,null,'none','参照数据不足']);
    rows[1].macd_hist=10;
    assert.deepEqual(summary(read()),['b',10,-30,'confirmed','']);
    rows[3].macd_hist=NaN;
    assert.equal(read().area,null);
    assert.equal(read().change,null);
  },
  gaps() {
    const stamp=t=>'2026-03-06 '+t;
    const rows=[31,32,33,34,36].map((m,i)=>({date:stamp('09:'+m),macd_hist:i<3?2:1}));
    const range=(id,a,b,extra={})=>circle(id,0,0,{start:rows[a].date,end:rows[b].date,...extra});
    const before=range('a',0,2),after=range('b',3,4,{mode:'both'});
    const frame={period:'1m',symbol:'600000.SH'};
    const read=()=>run([before,after],rows,frame)[1];
    assert.deepEqual(summary(read().red),['a',6,null,'none','数据不足']);
    assert.equal(read().green.reason,'数据不足');
    assert.equal(run([before,range('single',4,4)],rows,frame)[1].red.status,'confirmed');
    const later={date:stamp('09:37'),macd_hist:1};
    const ref=run([before,after,{...before,id:'c',start:later.date,end:later.date}],rows.concat(later),frame);
    assert.deepEqual(summary(ref[2].red),['b',null,null,'none','参照数据不足']);
    rows.splice(4,0,{date:stamp('09:35'),macd_hist:1});
    assert.deepEqual(summary(read().red),['a',6,-50,'confirmed','']);
    // 缺失的分钟位于连续段与反色分界之间，不能凭反色提前确认。
    const wave=range('w',3,3,{mode:'wave'});
    rows[2].macd_hist=-1;
    rows[5].macd_hist=-1;
    const check=()=>run([range('p',0,1),wave],rows,frame)[1].red;
    assert.equal(check().status,'confirmed');
    rows.splice(4,1);
    assert.equal(check().reason,'数据不足');
    function crossing(a,b,opts={},meta={}) {
      const values=[{date:stamp(a),macd_hist:1,...meta},
        {date:b.length>5?b:stamp(b),macd_hist:1,...meta}];
      return run([{...before,start:values[0].date,end:values[1].date}],values,{...frame,...opts})[0].red.area;
    }
    assert.equal(crossing('09:30','09:31',{timestamp_phase:'end_with_auction'}),2);
    assert.equal(crossing('11:30','13:01'),2);
    assert.equal(crossing('11:29','13:00',{}, {observed_phase:'start'}),2);
    assert.equal(crossing('11:30','13:02'),null);
    assert.equal(crossing('15:00','2026-03-09 09:31'),2);
    assert.equal(crossing('14:59','2026-03-09 09:31'),null);
    assert.equal(crossing('12:00','14:00',{period:'60m',symbol:'00700.HK'}),2);
    assert.equal(crossing('11:30','14:00',{period:'60m',symbol:'00700.HK'}),null);
    assert.equal(crossing('13:00','2026-03-09 10:30',{period:'60m',symbol:'AAPL',
      trading_sessions:{'2026-03-06':[[570,780]]}}),2);
  },
  missingAnchors() {
    for (const step of [1,5]) {
      const stamp=i=>new Date(Date.UTC(2026,2,9,9,30+i*step)).toISOString().slice(0,16).replace('T',' ');
      const rows=[5,5,-1,1,1,2,2].map((macd_hist,i)=>({date:stamp(i+1),macd_hist}));
      const make=(id,a,b,extra={})=>circle(id,0,0,{start:stamp(a),end:stamp(b),...extra});
      const a=make('a',1,2), b=make('b',4,5), c=make('c',6,7);
      const frame={period:step+'m',symbol:'600000.SH'};
      const analyze=(list,data)=>run(list,data,frame).find(v=>v.item.id==='c');
      const full=analyze([a,b,c],rows);
      assert.deepEqual(summary(full.red),['b',2,100,'none','']);
      for (const missing of [[4],[5],[4,5]]) {
        const cut=rows.filter((_,i)=>!missing.includes(i+1));
        for (const item of [b,{...b,mode:'both'}]) {
          const views=run([c,item,a],cut,frame);
          assert.deepEqual(views.map(v=>v.item.id),['c','a'],'do not invent a location or render missing anchors');
          assert.deepEqual(summary(views[0].red),['b',null,null,'none','参照数据不足']);
          assert.equal(views[0].red.area,4);
          assert.deepEqual(views[0].red.options,['a'],'only visible anchors can be newly selected');
        }
        const manual=refs=>analyze([a,b,{...c,refs}],cut).red;
        assert.deepEqual(summary(manual({red:'b'})),['b',null,null,'none','参照数据不足']);
        assert.deepEqual(summary(manual({red:'a'})),['a',10,-60,'confirmed','']);
        assert.deepEqual(analyze([a,b,c],rows),full,'restoring data restores the nearest automatic reference');
        assert.deepEqual(summary(analyze([a,b,{...c,refs:{red:'b'}}],rows).red),summary(full.red));
        for (const ignored of [{...b,adjust:'hfq'},{...b,color:'green'},make('b',4,6),make('b',4,8)]) {
          assert.equal(analyze([a,ignored,c],cut).red.refId,'a','unrelated, overlapping or future references are ignored');
        }
      }
      const both={...c,mode:'both'};
      const mixed=rows.map((b,i)=>({...b,macd_hist:[5,-5,-1,1,1,-2,2][i]})).filter((_,i)=>i!==3);
      const redOnly=analyze([{...a,mode:'both'},b,both],mixed);
      assert.equal(redOnly.red.reason,'参照数据不足');
      assert.deepEqual(summary(redOnly.green),['a',5,-60,'confirmed','']);
      const redGreen=analyze([{...a,mode:'both'},{...b,mode:'both'},both],mixed);
      for (const side of ['red','green']) assert.equal(redGreen[side].reason,'参照数据不足');

      const wave=make('b',4,4,{mode:'wave',color:'green'});
      const green=[-5,-5,1,-1,-1,1,-2,-2].map((macd_hist,i)=>({time:stamp(i+1),macd_hist}));
      const trio=[{...a,color:'green'},wave,make('c',7,8,{color:'green'})];
      assert.deepEqual(summary(analyze(trio,green.filter((_,i)=>i!==3)).green),['b',null,null,'none','参照数据不足']);
      assert.deepEqual(summary(analyze(trio,green).green),['b',2,100,'none','']);
    }
  },
  async paging() {
    const scope={symbol:'600000.SH',period:'1d',user_id:12};
    const items=[circle('a',3,3,{mode:'wave'}),circle('b',5),
      circle('x',3,3,{mode:'wave',adjust:'none'}),circle('y',5,5,{adjust:'none'})];
    const rows=bars([-1,9,9,1,-1,8]).map(({time,macd_hist})=>({date:time,macd_hist}));
    const data={...scope,klines:rows.slice(3),has_more:true,meta:{adjust:'forward'}};
    let resolve,views,loads=0;
    const capture=require('../static/js/review-capture.js');
    const paint=()=>MacdDraw.paint({},{}), tick=()=>new Promise(done=>setImmediate(done));
    Object.assign(global,{
      STATE:{...scope,klineData:data,draw:{_loadedUserId:12,visible:true,_chanMacd:1}},
      fetch:async()=>Response.json({...scope,revision:1,items}),BroadcastChannel:null,
      document:{getElementById:()=>({checked:true,appendChild(){}}),
        createElement:()=>({querySelector:()=>({})})},
      chartModel:()=>({getComponent:()=>({coordinateSystem:{getRect:()=>({})}})}),
      MacdEllipses:M,ChanLive:require('../static/js/chan-live.js'),
      MacdEllipseUI:{create:()=>({suspend(){},paint(g,f){views=M.analyze(f.items,f.bars,f);}})},
      C:()=>({}),redrawDrawings:paint,showToast:msg=>assert.fail(msg),
      loadOlderKlines:()=>new Promise(done=>{
        loads++;
        resolve=older=>{data.klines=older.concat(data.klines);paint();done();};
      }),
    });
    require('../static/js/macd-draw.js');
    const cut=start=>capture.payload({...scope,offset:0,total:data.klines.length,drawings:[],
      bars:data.klines.map(b=>({time:b.date,macd_hist:b.macd_hist})),macdEllipses:MacdDraw.snapshot()},
      {start,end:data.klines.length-1},{draw:true,macd:true}).objects;
    MacdDraw.init();
    await MacdDraw.load();
    paint();
    assert.equal(loads,1);
    assert.equal(views[0].red.area,null);
    assert.equal(views[1].red.reason,'参照数据不足');
    assert.deepEqual(cut(0).map(c=>c.mode),['range']);
    resolve(rows.slice(1,3));
    await tick();
    assert.equal(loads,2);
    assert.equal(views[0].red.area,null);
    resolve(rows.slice(0,1));
    await tick();
    paint();
    assert.equal(loads,2);
    assert.equal(views[1].red.refArea,19);
    assert.equal(views[1].red.status,'confirmed');
    assert.deepEqual(cut(1).map(c=>c.mode),['wave','range']);
    assert.deepEqual(cut(2).map(c=>c.mode),['range']);
    data.has_more=false;
    data.klines=rows.slice(1);
    paint();
    assert.equal(views[1].red.refArea,19);
    assert.equal(loads,2);

    // 切复权时旧请求仍在路上，新窗口补页失败也不能拿截断的参照判断或保存。
    let finishOld;
    const chart=adjust=>({ ...data,meta:{adjust},has_more:true,klines:rows.slice(3) });
    global.loadOlderKlines=()=>{
      loads++;
      return STATE.adjust==='forward' ? new Promise(done=>{finishOld=done;}) : Promise.resolve(false);
    };
    STATE.adjust='forward';
    STATE.klineData=chart('forward');
    paint();
    STATE.adjust='none';
    STATE.klineData=chart('none');
    paint();
    finishOld();
    await tick();
    paint();
    assert.equal(loads,4);
    assert.equal(views[1].red.reason,'参照数据不足');
    assert.deepEqual(MacdDraw.snapshot().map(c=>c.id),['y']);
    STATE.klineData.klines=rows;
    paint();
    assert.equal(views[1].red.refArea,19);
    assert.equal(views[1].red.status,'confirmed');
    assert.deepEqual(MacdDraw.snapshot().map(c=>c.id),['x','y']);

    // 缓存首屏和缠论补页都不能被同帧的统计圈抢先占用。第二页限流时共享冷却。
    const minutes=rows.map((bar,i)=>({...bar,date:'2026-01-05 09:'+String(31+i)}));
    const minute={...chart('forward'),period:'1m',minute_history:true,klines:minutes.slice(4)};
    const anchors=items.slice(0,2).map((item,i)=>({...item,start:minutes[3+i*2].date,end:minutes[3+i*2].date}));
    global.fetch=async()=>Response.json({...scope,period:'1m',revision:1,items:anchors});
    Object.assign(STATE,{period:'1m',adjust:'forward',klineData:minute,_foregroundLoading:true});
    global.loadOlderKlines=async()=>{loads++;return false;};
    await MacdDraw.load();
    await tick();
    assert.equal(loads,4,'wait for the network preview');
    STATE._foregroundLoading=false;
    let finishChan;
    const startChan=()=>{
      STATE._historyPending={chan:true,data:minute,controller:new AbortController(),
        done:new Promise(done=>{finishChan=done;})};
    };
    Promise.resolve().then(startChan);
    MacdDraw.quoteChanged();
    await tick();
    assert.equal(loads,4,'share the same-frame Chan request');
    minute.klines=minutes.slice(2);
    minute._historyQuotaRetryAt=Date.now()+60000;
    STATE._historyPending=null;
    finishChan();
    await tick();
    paint();
    await tick();
    assert.equal(loads,4,'partial Chan progress does not bypass a 429 cooldown');
    minute._historyQuotaRetryAt=0;
    startChan();
    paint();paint();
    await tick();
    assert.equal(loads,4,'use the resumed Chan task after cooldown');
    STATE._historyPending.controller.abort();
    STATE._historyPending=null;
    finishChan();
    await tick();
    paint();
    await tick();
    assert.equal(loads,5,'a cancelled Chan task allows one MACD request per unadvanced cursor');

    // 首次共享请求因 503、断网或接缝失败结束：done 会正常完成，游标不变，控制器也未取消。
    // 随后关闭缠论，没有下一轮缠论重试可代为补齐统计圈。
    minute.klines=minutes.slice(4);
    STATE.draw.chanVisible=true;
    let retryPending=false;
    global.ChanDraw={historyRetryPending:()=>retryPending&&STATE.draw.chanVisible};
    startChan();
    paint();paint();
    await tick();
    assert.equal(loads,5,'do not compete with the first shared attempt');
    STATE._historyPending=null;
    finishChan();
    await tick();
    assert.equal(loads,5,'allow Chan to register backoff before another request');
    retryPending=true;
    paint();paint();
    await tick();
    assert.equal(loads,5,'do not show the ordinary history overlay while Chan is retrying');
    STATE.draw.chanVisible=false;
    paint();paint();
    await tick();
    assert.equal(loads,6,'a failed shared page leaves one independent MACD attempt');
    paint();
    await tick();
    assert.equal(loads,6,'a failed independent request still deduplicates the same cursor');

    // 共享任务已经补足波段边界时，重绘会直接使用最新窗口。
    retryPending=false;
    STATE.draw.chanVisible=true;
    minute.klines=minutes.slice(3);
    startChan();
    paint();
    await tick();
    minute.klines=minutes;
    STATE._historyPending=null;
    finishChan();
    await tick();
    paint();
    await tick();
    assert.equal(views[1].red.refArea,19);
    assert.equal(loads,6,'no extra page after successful Chan coverage');
  },
  slot() {
    for (const [period,first,initial,final] of [
      ['1w','2026-05-29','2026-06-01','2026-06-05'],
      ['1M','2026-05-29','2026-06-01','2026-06-30'],
    ]) {
      const items=[circle('a',0,0,{start:first,end:first}),circle('b',0,0,{start:initial,end:initial})];
      const rows=[{time:first,macd_hist:10},{date:initial,macd_hist:8,partial:true}];
      const saved=run(items,rows,{period})[1];
      assert.equal(saved.red.status,'candidate');
      const newRows=[{date:'2026-04-22',macd_hist:2},rows[0],{date:final,macd_hist:12}];
      const next=run(items,newRows,{period})[1];
      assert.equal(next.last,2);
      assert.equal(next.red.status,'none');
      assert.equal(next.red.change,20);
      assert.deepEqual(run(items,rows,{period})[1],saved);
    }
  },
  async store() {
    const a=circle('a',0),b=circle('b',1);
    const scope={user_id:3,symbol:'600000.SH',period:'1d'};
    let remote={...scope,revision:0,items:[]},failure='lost',writes=0;
    global.fetch=async(url,opts)=>{
      assert.ok(url.startsWith('/api/macd-ellipses'));
      if (!opts) return Response.json(remote);
      const body=JSON.parse(opts.body);
      assert.equal(opts.method,'PUT');
      assert.equal(body.user_id,3);
      writes++;
      if (failure==='offline') throw Error('offline');
      if (body.revision!==remote.revision) return Response.json({code:'revision'},{status:409});
      remote={...body,revision:body.revision+1};
      if (failure==='lost') throw Error('lost');
      return Response.json({revision:remote.revision});
    };
    const store=await new M.Store(scope.symbol,scope.period,3).read();
    await store.save([a]);
    assert.ok(store.saveError && store.unsaved);
    failure=null;
    await store.save([a,b]);
    assert.equal(store.revision,2);
    assert.deepEqual(remote.items,[a,b]);
    failure='offline';
    store.save([]);
    await store.save([b]);
    assert.deepEqual((await store.read()).items,[b]);
    failure=null;
    await store.retry();
    assert.deepEqual(remote.items,[b]);
    assert.ok(!store.unsaved);
    remote={...remote,revision:remote.revision+1,items:[]};
    const before=writes;
    store.save([a]);
    await store.save([b]);
    assert.ok(store.conflict);
    assert.equal(writes,before+1);
    assert.deepEqual(remote.items,[]);
  },
  async reads() {
    const a=circle('a',0),scope={symbol:'600000.SH',period:'1d',user_id:12};
    const store=new M.Store(scope.symbol,scope.period,12);
    let delayed;
    global.fetch=()=>new Promise(resolve=>{delayed=resolve});
    const before=store.read();
    global.fetch=async()=>Response.json({...scope,revision:3,items:[a]});
    await store.read();
    delayed(Response.json({...scope,revision:2,items:[]}));
    await before;
    assert.deepEqual(store.items,[a]);
    assert.throws(()=>store.save(new Array(501).fill(a)),/上限/);
    global.fetch=async()=>Response.json({...scope,user_id:99,revision:4,items:[]});
    await assert.rejects(store.read(),/账号/);
    assert.deepEqual(store.items,[a]);
  },
};
module.exports=async name=>cases[name]();
