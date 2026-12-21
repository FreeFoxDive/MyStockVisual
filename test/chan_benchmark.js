// 离线运行 node visual/test/chan_benchmark.js，无行情请求、无耗时断言。
'use strict';
const assert = require('node:assert/strict');
const {performance} = require('node:perf_hooks');
global.Drawings = require('../static/js/drawings.js');
global.ChanAnalysis = require('../static/js/chan-analysis.js');
const lines = require('../static/js/chan-lines.js');
require('../static/js/chan-overlay.js');

const round = n => +n.toFixed(3);
const bars = Array.from({length: 5000}, (_, i) => {
  const p = 25 + Math.cos(Math.PI*i/5) + 2*Math.sin(i/20) + .3*Math.sin(i/120);
  return {date: new Date(Date.UTC(2000, 0, 1+i)).toISOString().slice(0,10),
    high: round(p+.1), low: round(p), macd_hist: round(Math.sin(i)), macd_dif: round(.25*Math.cos(i))};
});
const warmup = 5, rounds = 31;
function measure(fn, count = 1) {
  const ms = [];
  for (let r = -warmup; r < rounds; r++) {
    const t = performance.now();
    for (let i = 0; i < count; i++) fn(i);
    if (r >= 0) ms.push((performance.now() - t) / count);
  }
  ms.sort((a,b)=>a-b);
  return {median: round(ms[Math.floor(rounds/2)]), p95: round(ms[Math.ceil(rounds*.95)-1])};
}

const begin = performance.now();
const result = ChanAnalysis.analyze(bars);
const first = performance.now()-begin;
const levels = [...new Set(result.centers.filter(z=>z.confirmed).map(z=>z.level))];
assert.ok(levels.length >= 2);
const full = measure(()=>ChanAnalysis.analyze(bars));
const frozen = Array.from({length:5}, (_,i)=>{
  const line = lines.create('f'+i,bars[(i+1)*550].date,'forward',i);
  line.snapshot = lines.snapshot(lines.view(line,bars.slice(0,-5+i),'1d',false));
  return lines.view(line,lines.restore(line.snapshot),'1d',false);
});
const live = lines.create('live',bars[0].date,'forward',5);
let current = lines.view(live,bars,'1d',true);
const tail = bars.at(-1), high = tail.high;
const refresh = measure(()=>{
  tail.high = tail.high === high ? high+.01 : high;
  current = lines.view(live,bars,'1d',true);
});
assert.deepEqual(current.result,ChanAnalysis.analyze(bars,{forming:true}));

// 日期重新对齐与拖动时的像素重投影分开计时。空 Canvas 仅估算文字宽度。
const align = measure(()=>{
  for (const v of frozen) v.map = lines.align(v.bars,bars,'1d');
});
const canvas = {globalAlpha:1, measureText:t=>({width:t.length*8})};
for (const fn of 'beginPath rect clip moveTo lineTo arc closePath fill stroke fillRect strokeRect fillText save restore setLineDash'.split(' ')) {
  canvas[fn] = ()=>{};
}
const views = [...frozen,current];
let hits, pan = 0;
const project = measure(()=>{
  pan = 1-pan;
  const P = {grid:{left:0,right:1200,top:0,bottom:480}, x:i=>(i-4760+pan)*5, y:p=>(29-p)*60};
  const occupied = [];
  hits = [];
  for (const v of views) ChanOverlay.paint(canvas,P,v,{hits,occupied,selected:v===current,edit:true});
});
assert.equal(new Set(hits.map(h=>h.id)).size,6);
const targets = hits.filter(h=>h.kind==='pen' && !h.box);
let found = 0;
const hit = measure(i=>{
  const h = targets[i%targets.length];
  if (ChanOverlay.hit(hits,(h.x+h.x2)/2,(h.y+h.y2)/2,8)) found++;
},100);
assert.equal(found,100*(rounds+warmup));
console.log(JSON.stringify({
  node:process.version,platform:process.platform,arch:process.arch,warmup,rounds,
  bars:bars.length,pens:result.pens.length,segments:result.segments.length,levels,
  frozen:frozen.length,live:1,visibleBars:240,hitShapes:hits.length,
  scope:'合成日线，空 Canvas，固定字宽。无真实绘制、DOM、网络和存储。命中每轮 100 次取单次均值。',
  ms:{firstCall:round(first),full,refresh,align,project,hit},
},null,2));
