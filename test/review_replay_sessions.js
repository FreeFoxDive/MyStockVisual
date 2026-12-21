'use strict';
const assert=require('node:assert/strict');
const replay=require('../static/js/review-replay.js');
require('../static/js/trade-bars.js');

function hm(m) {
  return String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
}
function feed(date, sessions, step, phase) {
  const bars=[];
  for (const [open,close] of sessions) {
    for (let m=open;m<close;m+=step) {
      const end=Math.min(m+step,close);
      bars.push({time:date+' '+hm(phase==='start'?m:end),open:9,high:11,low:8,close:10,
        volume:end-m,amount:10*(end-m)});
    }
  }
  return bars;
}

// Actual exchange-local endpoints, including the truncated hour before lunch
// in HK and the last 30 minutes in the US. Never infer a half-day from a prefix.
for (const [symbols,day,regular,fullEnds,shortDay,short,shortEnds] of [
  [['00700.HK','00700'],'2026-02-20',[[570,720],[780,960]],
    ['10:30','11:30','12:00','14:00','15:00','16:00'],'2026-02-16',[[570,720]],['10:30','11:30','12:00']],
  [['AAPL','AAPL.US','BRK.B'],'2026-11-30',[[570,960]],
    ['10:30','11:30','12:30','13:30','14:30','15:30','16:00'],'2026-11-27',[[570,780]],['10:30','11:30','12:30','13:00']]
]) {
  for (const symbol of symbols) for (const step of [1,5,15,30,60]) for (const phase of ['start','end']) {
    const opposite=phase==='start'?'end':'start';
    const shortBars=feed(shortDay,short,step,opposite), fullBars=feed(day,regular,step,phase);
    const doc={symbol,period:step+'m',timestamp_phase:phase,
      timestamp_phases:{[shortDay]:opposite},trading_sessions:{[shortDay]:short}};
    const bars=shortBars.concat(fullBars);
    const daily=replay.resample(bars,doc,'1d');
    const lengths=[short,regular].map(s=>s.reduce((n,[a,b])=>n+b-a,0));
    assert.deepEqual(daily.map(b=>b.partial),[false,false],symbol+' '+step+'m '+phase);
    assert.deepEqual(daily.map(b=>b.volume),lengths);
    assert.deepEqual(daily.map(b=>b.amount),lengths.map(n=>10*n));
    assert.equal(replay.resample(shortBars,{...doc,trading_sessions:{}},'1d')[0].partial,true);
    for (const subset of [shortBars,fullBars]) {
      for (const i of [0,1,subset.length-1]) {
        const missing=subset.filter((_,k)=>k!==i);
        assert.equal(replay.resample(missing,doc,'1d')[0].partial,true);
      }
      const duplicate=subset.slice();
      duplicate[1]=duplicate[0];
      assert.equal(replay.resample(duplicate,doc,'1d')[0].partial,true);
    }
    if (step===60) continue;
    const hours=replay.resample(bars,doc,'60m');
    assert.deepEqual(hours.map(b=>b.time),shortEnds.map(t=>shortDay+' '+t).concat(fullEnds.map(t=>day+' '+t)));
    assert.ok(hours.every(b=>!b.partial));
    for (const hour of hours) {
      const d=hour.time.slice(0,10), sessions=d===day?regular:short;
      const interval=TradeBars.minuteInterval(symbol,d,hour.time.slice(11),{
        period:'60m',phase:'end',sessions:sessions.map(pair=>pair.map(hm))
      });
      assert.ok(interval, 'inconsistent with chart '+hour.time);
      assert.equal(hour.volume,interval.start.endsWith(':30') && interval.end.endsWith(':00')?30:60);
    }
    for (const size of [5,15,30].filter(n=>n>step)) {
      const result=replay.resample(bars,doc,size+'m');
      assert.equal(result.length,(lengths[0]+lengths[1])/size);
      assert.ok(result.every(b=>!b.partial && b.volume===size));
    }
    const hole=replay.resample(fullBars.filter((_,i)=>i!==0),doc,'60m');
    assert.ok(hole[0].partial && hole.slice(1).every(b=>!b.partial));
    assert.equal(replay.resample([...shortBars.slice(0,-1),{...shortBars.at(-1),partial:true}],doc,'60m')
      .at(-1).partial,true);
    if (step<30) assert.equal(replay.resample(shortBars.slice(0,-1),doc,'60m').at(-1).partial,true);
  }
}

// Supplied exchange calendars also govern non-standard opens. During replay,
// reveal only the observed part of a short final interval.
const date='2026-01-05', late=[[615,750]];
const rows=feed(date,late,1,'start');
const review={symbol:'AAPL',period:'1m',timestamp_phase:'start',bars:rows,trading_sessions:{[date]:late}};
const before=replay.visible(review,rows.length-1,'60m').bars;
assert.deepEqual(before.map(b=>b.time),['11:15','12:15','12:30'].map(t=>date+' '+t));
assert.equal(before.at(-1).partial,true);
assert.equal(before.at(-1).volume,14);
const complete=replay.visible(review,rows.length,'60m').bars;
assert.ok(complete.every(b=>!b.partial));
assert.equal(complete.at(-1).volume,15);
