'use strict';
const assert=require('node:assert/strict');
global.window=global;
const {sample}=require('./chan_evidence_integration.js');
require('../static/js/review-chart.js');

// 保留真实的复盘事件、命中测试和绘制。只替换浏览器及 ECharts 的坐标转换。
const events={},listen=(type,fn)=>{events[type]=fn;};
const bounds={left:53,top:37,width:360,height:275};
const el={parentElement:{addEventListener:listen},clientWidth:720,clientHeight:550,
  getBoundingClientRect:()=>bounds};
let pane,badge,rects,brackets,path,updates=0;
const ctx=new Proxy({globalAlpha:1,measureText:s=>({width:s.length*8}),
  fillText(s,x,y){if(s==='笔5·双') badge={x,y};},
  fillRect(x,y){if(y===pane?.top) rects++;},
  moveTo(x,y){path={x,y};},
  lineTo(x,y){
    if(path?.y===y && x>path.x && y>pane?.top && y<pane.top+pane.height-2) brackets++;
    path={x,y};
  }
},{get:(o,k)=>o[k]??(()=>{})});
const canvas={getContext(){badge=path=null;rects=brackets=0;return ctx;}};
global.document={documentElement:{dataset:{}},getElementById:id=>id==='review-chan'?canvas:null};
global.addEventListener=listen;
global.ResizeObserver=class{observe(){}};
global.devicePixelRatio=2;
global.getComputedStyle=()=>({getPropertyValue:()=>''});
global.echarts={init:()=>({on(){},getZr:()=>({on(){}}),dispose(){},clear(){},
  getWidth:()=>el.clientWidth,getHeight:()=>el.clientHeight,
  convertToPixel:({yAxisIndex},p)=>yAxisIndex?pane.top+60-6*p:630-30*p,
  setOption({grid}){updates++;pane=grid[1];}
})};

const {bars,line}=sample();
const doc={source:'snapshot',period:'1m',bars,chanLines:[line],indicators:{macd:true},padding:0};
const pivot={id:'manual',points:[{index:9,time:bars[9].time,price:10},{index:13,time:bars[13].time,price:17}]};
const chart=ReviewChart.create(el,{},()=>{});
const show=n=>chart.set(doc,{bars:bars.slice(0,n)},'1m',true,null,true,[pivot]);
const event=({x,y})=>({pointerId:7,button:0,pointerType:'mouse',
  clientX:bounds.left+x*bounds.width/el.clientWidth,clientY:bounds.top+y*bounds.height/el.clientHeight});
const tap=p=>{const e=event(p);events.pointerdown(e);events.pointerup(e);};
const counts=()=>[rects,brackets];
show(25);
assert.ok(badge);
const e=event(badge);
events.pointerdown(e);
events.pointermove({...e,buttons:1,clientX:e.clientX+8});
events.pointerup(e);
assert.deepEqual(counts(),[0,0],'拖动后回到原点也不能选中');
events.pointerdown(e);
events.pointercancel(e);
assert.deepEqual(counts(),[0,0]);
const initial=updates;
tap(badge);
assert.deepEqual(counts(),[2,3],'两个笔区间及三片完整柱群');
tap(badge);
assert.deepEqual(counts(),[0,0],'再次点标签解除高亮');
tap(chart.project({time:bars[19].time,price:bars[19].close}));
assert.deepEqual(counts(),[2,3],'直接点笔也能联动');
tap({x:5,y:2});
assert.deepEqual(counts(),[0,0],'点空白解除高亮');
assert.equal(updates,initial,'轻点只重绘缠论图层');
tap(badge);
show(24);
assert.deepEqual(counts(),[0,0],'回退清空上一帧选择');
tap(badge);
assert.deepEqual(counts(),[2,0],'未收完只画笔区间');
chart.updatePivots([]);
assert.deepEqual(counts(),[0,0],'参照切换后不沿用选择');
assert.equal(badge,null);
// 主图可见范围外的延长线被裁剪，不能在右轴点中。
doc.view={span:12,offset:6};
show(25);
const edge=chart.project({time:bars[19].time,price:bars[19].close});
assert.ok(edge.x>644 && edge.x<720);
tap(edge);
assert.deepEqual(counts(),[0,0],'价格轴不能选中被裁掉的笔');
chart.clear();
