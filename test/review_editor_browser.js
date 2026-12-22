window.addEventListener('error', e=>result.textContent='error '+e.message+' at '+e.lineno);
function assert(ok, name){if(!ok) throw new Error(name)}
const bars=Array.from({length:60},(_,i)=>({
  time:'2007-06-14 10:'+String(i).padStart(2,'0'),open:i+10,high:i+12,low:i+9,close:i+11,volume:i*10
}));
let ed;
const chart=ReviewChart.create(document.querySelector('#chart'),quote,()=>{},i=>ed?.macdTip(i));
const partial={...bars[59],time:'2007-06-14 11:00',through:'2007-06-14 10:59',partial:true,amount:200000};
for (const blind of [true,false]) {
  chart.set({indicators:{volume:true,macd:true,rsi:true}},
    {bars:[bars[58],partial],values:{macd_hist:[0,-.00000016],macd_dif:[0,.01500041],
      macd_dea:[0,.01500049],rsi6:[0,63.8]}},'5m',blind,null,true);
  const option=echarts.getInstanceByDom(document.querySelector('#chart')).getOption();
  const chartTip=option.tooltip[0].formatter;
  const tick=(i,v)=>option.yAxis[i].axisLabel.formatter(v,0);
  assert(tick(0,1.231)==='1.231' && tick(0,1.234)==='1.234','distinct price ticks on ETF charts');
  assert(tick(1,200000)==='20万','compact volume ticks');
  assert(tick(2,-.001)==='-0.001' && tick(2,.001)==='0.001' && Number(tick(2,-.00000016))<0,
    'MACD axis preserves the sign of tiny values');
  const card=axisIndex=>chartTip([{dataIndex:1,axisIndex}]);
  for (const text of [quote.textContent,card(0),card(2)]) {
    assert(text.includes('未完成') && text.includes('5分钟') && !text.includes('11:00'), 'partial through time');
    assert(blind ? text.includes('第 2 根') && !text.includes('2007') && !text.includes('10:59')
      : text.includes('10:59'), 'blind readout cannot leak the date');
  }
  assert(card(0).includes('20万') && card(1).includes('成交额') && !card(1).includes('开 '),'review amount');
  assert(card(2).includes('-0.00000016') && card(2).includes('0.01500041')
    && card(2).includes('0.01500049') && !card(2).includes('开 '),'review retains MACD precision');
  assert(card(3).includes('RSI6   63.8') && !card(3).includes('DIF'), 'independent RSI panel');
  assert(chartTip([{dataIndex:2}])==='', 'empty future slot');
}
chart.set({indicators:{volume:true,macd:true}},{bars,values:{macd_hist:bars.map(b=>b.high)}},'1m',false,null,true);
const p=chart.unproject({x:134.5,y:320,continuous:true});
const projected=chart.project(p);
assert(p.panel==='macd' && Math.abs(projected.y-320)<.01 && Math.abs(projected.x-134.5)<.01,'subpanel round trip');
chart.set({indicators:{macd:true}},{bars,values:{macd_hist:bars.map(b=>b.high)}},'1m',false,null,true);
assert(Math.abs(chart.project(p).y-320)<.01,'panel index changed');
chart.set({indicators:{}},{bars,values:{}},'1m',false,null,true);
assert(chart.project(p)===null,'hidden subpanel');
ed=ReviewEditor.create({
  canvas:ink, toolbar:document.querySelector('#toolbar'), properties,layers,zoom:chart.scale,
  project:chart.project,unproject:chart.unproject,getBars:chart.getBars,background:chart.background,
  macdFrame:chart.macdFrame
});
ed.setContext({image:false,period:'1m',progress:60});
// Synthetic events are outside the native pointer registry.
stage.setPointerCapture=()=>{};stage.releasePointerCapture=()=>{};
function send(type,p){
  stage.dispatchEvent(new PointerEvent(type,{pointerType:'mouse',buttons:type==='pointerup'?0:1,
  pointerId:1,isPrimary:true,clientX:p[0],clientY:p[1]}));
}
function draw(name,group){
  const tool=t=>document.querySelector('[data-tool="'+t+'"]');
  if(group) tool(group).click();
  tool(name).click();
  let a=[100,180],b=name==='short'?[240,260]:[240,100];
  send('pointerdown',a);send('pointermove',b);send('pointerup',b);
  if(['channel','long','short'].includes(name)){
    const c=name==='short'?[150,100]:[150,260];
    send('pointerdown',c);send('pointerup',c);
  }
  if(name==='polyline')properties.querySelector('[title=完成]').click();
  if(name==='text'||name==='bubble'){
    const dlg=document.querySelector('dialog[open]');
    dlg.querySelector('textarea').value='test';
    dlg.querySelector('[title=确定]').click();
    dlg.dispatchEvent(new Event('close'));
  }
  assert(ed.objects().at(-1)?.type===name,'tool '+name+' saw '+ed.objects().at(-1)?.type);
}
for(const t of ['pen','arrow','rect','text','prediction'])draw(t);
for(const t of ['marker','ellipse','bubble','label','mosaic','mask'])draw(t,'shape');
for(const t of ['line','horizontal','vertical','ray','polyline','channel','regression','fibonacci','zone','pivot'])draw(t,'trend');
for(const t of ['measure','long','short'])draw(t,'stats');
const all=ed.objects();
ed.load([all.find(o=>o.type==='rect')]);
send('pointerdown',[150,125]);send('pointermove',[200,135]);send('pointerup',[200,135]);
const moved=ed.objects()[0];
assert(moved.points[0].index!==all[2].points[0].index,'move by drag');
ed.undo();
assert(ed.objects()[0].points[0].index===all[2].points[0].index,'move undo');
ed.redo();
properties.querySelector('[title="复制"]').click();
assert(ed.objects().length===2,'duplicate selection');
layers.querySelector('[title="多选"]').click();
layers.querySelector('.rv-ed-row button:first-child:not(.active)').click();
layers.querySelector('[title="成组"]').click();
assert(ed.objects()[0].group && ed.objects()[0].group===ed.objects()[1].group,'group selection');
ed.load(all);
const bg=chart.background();
ed.renderTo(bg);
const px=bg.getContext('2d').getImageData(Math.floor(bg.width/4),Math.floor(bg.height*.35),1,1).data;
assert(px[3]===255 && px[0]===17,'opaque export');
ed.setContext({progress:30});
ed.redraw();
assert(!layers.querySelector('.rv-ed-row'),'hidden all later');
ed.setContext({progress:60,practice:'p1',blind:true});
assert(!layers.querySelector('.rv-ed-row'),'blind');
draw('arrow');
assert(ed.objects().at(-1).practice==='p1','exercise');
ed.setContext({progress:59});
assert(!layers.querySelector('.rv-ed-row'),'hidden new arrow');
ed.setContext({progress:60,blind:false});
assert(layers.querySelectorAll('.rv-ed-row').length===all.length+1,'later');
const action=document.querySelector('[data-tool="pen"]');
action.click();
function touch(type,id,x){
  stage.dispatchEvent(new PointerEvent(type,{pointerId:id,pointerType:'touch',
    isPrimary:id===1,clientX:x,clientY:90,buttons:1,bubbles:true}));
}
const before=chart.view().span;
touch('pointerdown',1,60);touch('pointermove',1,70);touch('pointerdown',2,170);
touch('pointermove',2,270);touch('pointerup',2,270);touch('pointerup',1,70);
assert(chart.view().span<before,'two-finger zoom during drawing');
assert(ed.objects().length===all.length+1,'pinch leaves no marks');
ed.load([]);
const macdDoc={indicators:{macd:true},adjust:'forward'};
const histogram=bars.map((_,i)=>i<12?2:i<18?-1:i<30?1:-1);
const replayTo=(progress,practice='')=>{
  ed.setContext({progress,practice,period:'1m',blind:!!practice,adjust:'forward',macd:true});
  chart.set(macdDoc,{bars:bars.slice(0,progress),values:{macd_hist:histogram.slice(0,progress)}},
    '1m',!!practice,null,true);
  ed.redraw();
};
replayTo(60);
const panel=stage.querySelector('.me-tools');
function panelClick(selector){
  const button=panel.querySelector(selector);
  button.dispatchEvent(new PointerEvent('pointerdown',{pointerType:'mouse',pointerId:1,isPrimary:true,bubbles:true}));
  button.click();
}
const chooseMode=(el,value)=>{
  el.value=value;
  el.dispatchEvent(new Event('change',{bubbles:true}));
  ed.redraw();
};
function mark(a,b,mode='range'){
  document.querySelector('[data-tool=stats]').click();
  document.querySelector('[data-tool=macdEllipse]').click();
  chooseMode(properties.querySelector('select[title=圈选方式]'),mode);
  const f=chart.macdFrame(),y=f.y(.5);
  send('pointerdown',[f.x(a),y]);
  send('pointermove',[f.x(b),y]);
  ed.redraw();
  send('pointerup',[f.x(b),y]);
  assert(ed.objects().at(-1)?.type==='macdEllipse' && !panel.hidden,'MACD creation shows selection');
}
mark(2,8);
const firstCircle=ed.objects()[0];
assert(firstCircle.start===bars[2].time && firstCircle.end===bars[8].time,'snap MACD range');
mark(24,18);
assert(ed.objects()[1].reverse && ed.objects()[1].color==='red' && ed.objects()[1].start===bars[18].time,
  'reverse range and original direction');
assert(panel.querySelector('[data-side=red] [data-result]').textContent.includes('−50%') ||
  panel.querySelector('[data-side=red] [data-result]').textContent.includes('-50%'),'area changes by half');
assert(ed.macdTip(22).includes('● 背驰'),'confirmed signal in MACD tip');
const tip=echarts.getInstanceByDom(document.querySelector('#chart')).getOption().tooltip[0].formatter;
assert(tip([{dataIndex:22,axisIndex:1}]).includes('● 背驰'),'panel tooltip uses computed circle');
chooseMode(panel.querySelector('[data-ref=red]'),firstCircle.id);
assert(ed.objects()[1].refs.red===firstCircle.id,'manual binding');
layers.querySelectorAll('.rv-ed-row')[1].querySelector('button').click();
panelClick('[data-remove]');
layers.querySelector('.rv-ed-row button').click();
assert(panel.textContent.includes('参照失效') && !ed.macdTip(22).includes('背驰'),'invalid manual binding retained');
ed.undo();
assert(ed.objects().length===2 && ed.macdTip(22).includes('背驰'),'undo reference deletion');
ed.redo();ed.undo();
layers.querySelector('.rv-ed-row button').click();
panelClick('[data-shift="2"]');
assert(ed.objects()[1].end===bars[25].time,'one bar adjustment');
chooseMode(panel.querySelector('[data-mode]'),'wave');
assert(ed.objects()[1].start===bars[25].time,'wave keeps the right anchor of a reverse selection');
ed.undo();
chooseMode(panel.querySelector('[data-mode]'),'both');
assert(!panel.querySelector('[data-side=green]').hidden,'two independent channels');
const detached=chart.background();
ed.renderTo(detached);
assert(!panel.hidden,'export preserves selection');
panelClick('[data-close]');
ed.redraw();
assert(panel.hidden,'detail does not reopen on paint');
replayTo(60,'practice1');
assert(!ed.macdTip(22) && !panel.innerText.includes('2007'),'blind practice hides source');
mark(19,26,'wave');
assert(ed.objects()[2].mode==='wave' && !panel.innerText.includes('2007') &&
  panel.querySelector('[data-ref=red]').options.length===1,'blind wave excludes original reference');
assert(panel.querySelector('[data-time="0"]').textContent==='第 19 根','relative wave start');
replayTo(59,'practice1');
ed.undo();
assert(panel.hidden && !ed.macdTip(22) && !layers.querySelector('.rv-ed-row'),'rewind hides later practice marks');
replayTo(60,'practice1');
assert(ed.macdTip(22) && layers.querySelectorAll('.rv-ed-row').length===1,'forward reveals practice');
replayTo(60,'practice2');
assert(!ed.macdTip(22) && !layers.querySelector('.rv-ed-row'),'independent practice');
replayTo(60);
assert(ed.macdTip(22).includes('背驰'),'source unchanged');
ed.setContext({macd:false});
assert(!ed.macdTip(22) && panel.hidden,'hiding panel clears its overlay and tip');
ed.destroy();

// 密集柱、裁到图边的区间仍有两个可操作的拉点。以实际画出的坐标模拟拖动。
{
  const rows=bars.slice(0,30).map(b=>({...b,macd_hist:-1}));
  const items=[{id:'pair',mode:'both',color:'green',start:rows[8].time,end:rows[9].time,adjust:'forward',refs:{}}];
  const grid={left:0,right:180,top:200,bottom:300};
  let origin=60,step=2,edits=0;
  const frame={period:'1m',items,adjust:'forward',bars:rows,grid,
    x:i=>origin+step*i,idx:x=>(x-origin)/step,y:h=>282-h*16};
  const ctx=document.createElement('canvas').getContext('2d'),points=[],labels=[];
  ctx.arc=(x,y,r)=>{if(r===4) points.push({x,y});};
  ctx.fillRect=(x,y,w,h)=>labels.push({x,y,w,h});
  function refresh(){
    points.length=labels.length=0;
    ui.paint(ctx,frame);
  }
  const ui=MacdEllipseUI.create({host:stage,commit(next){items[0]=next;edits++;},refresh});
  ui.select('pair');refresh();
  function checkPair(){
    assert(points.length===2 && points[1].x-points[0].x>=24,'distinct handles on dense or clipped bars');
    for(const {x,y} of points){
      assert(x>=grid.left+5 && x<=grid.right-5 && y>=grid.top+5 && y<=grid.bottom-5 &&
        ui.owns(x,y,false,true),'both handles visible and interactive');
      assert(!labels.some(b=>x+5>b.x && x-5<b.x+b.w && y+5>b.y && y-5<b.y+b.h),'labels avoid handles');
    }
  }
  checkPair();
  const {x,y}=points[1];
  ui.down(x,y,false,true);ui.up(x);
  assert(!edits,'a tap on a displaced handle keeps the actual anchor');
  ui.down(x,y,false,true);ui.move(x+step);ui.cancel();
  assert(!edits && items[0].end===rows[9].time,'cancel restores the dense range');
  ui.down(x,y,false,true);ui.up(x-step);
  assert(items[0].start===rows[8].time && items[0].end===rows[8].time,'shrink to one bar');
  checkPair();
  ui.down(frame.x(8),y,false,true);ui.up(frame.x(10));
  assert(items[0].start===rows[10].time && items[0].end===rows[10].time,'center still moves the whole ellipse');
  step=20;origin=-220;
  items[0].end=rows[13].time;
  refresh();checkPair();
  const left=points[0];
  ui.down(left.x,left.y,false,false);ui.up(left.x+2*step);
  assert(items[0].start===rows[12].time && items[0].end===rows[13].time,'resize from a clipped start');
  origin=-70;refresh();checkPair();
  step=2;origin=-25;
  frame.palette={left:0,right:44,top:200,bottom:300};
  refresh();checkPair();
  assert(points[0].x>frame.palette.right+5,'left handle clears the drawing toolbar');
  const mid=(points[0].x+points[1].x)/2;
  assert(ui.down(mid,points[0].y,false,false),'middle gap can move a clipped ellipse');
  ui.up(mid+step);
  assert(items[0].start===rows[13].time && items[0].end===rows[14].time,'clipped ellipse keeps its width');
  items[0].locked=true;refresh();
  assert(!points.length,'locked annotation has no handles');
  items[0].locked=false;items[0].mode='wave';refresh();
  assert(!points.length,'automatic wave has no manual handles');
  ui.destroy();
}

// 已保存参照的端点暂缺。看不到 B 圈时仍须暂停比较，不能越过 B 对 A 显示背驰。
{
  const rows=[5,5,-1,1,1,2,2].map((macd_hist,i)=>({time:'2026-03-09 09:'+(31+i),macd_hist}));
  const items=[[0,1],[3,4],[5,6]].map(([i,j],n)=>({id:'abc'[n],mode:'range',color:'red',
    start:rows[i].time,end:rows[j].time,refs:{},adjust:'forward'}));
  const frame={period:'1m',items,adjust:'forward',bars:rows.filter((_,i)=>i!==3),
    x:i=>50+50*i,y:h=>350-20*h,grid:{left:0,right:600,top:200,bottom:400}};
  const refresh=()=>ui.paint(ink.getContext('2d'),frame);
  const ui=MacdEllipseUI.create({host:stage,commit(next){items[2]=next;},refresh});
  const selector=stage.querySelector('[data-ref=red]');
  const result=stage.querySelector('[data-side=red] [data-result]');
  ui.select('c');refresh();
  assert(result.textContent.includes('参照数据不足') && !ui.tip(5).includes('背驰'),'skip comparison on missing endpoint');
  items[2].refs.red='b';
  refresh();
  assert(selector.value==='b' && selector.selectedOptions[0].text.includes('数据不足'),'retain missing manual anchor');
  frame.bars=rows;
  refresh();
  assert(selector.value==='b' && result.textContent.includes('+100%'),'restore prior comparison');
  ui.destroy();
}

// 周、月柱在盘中和回放时可改标。逐根微调到同一柱时，两端都必须取当前帧的时间。
for (const field of ['date','time']) {
  for (const [period,start,end,first,last] of [
    ['1w','2026-03-06','2026-03-09','2026-03-06','2026-03-13'],
    ['1M','2026-02-27','2026-03-02','2026-02-27','2026-03-31'],
  ]) {
    const item={id:'box',mode:'range',color:'red',adjust:'forward',start,end,refs:{red:'prior'},reverse:true};
    const frame={period,items:[item],adjust:item.adjust,bars:[first,last].map(t=>({[field]:t,macd_hist:1})),
      x:i=>80+50*i,y:h=>300-30*h,grid:{left:0,right:600,top:200,bottom:400}};
    const ui=MacdEllipseUI.create({host:stage,commit(next){frame.items=[next];},
      refresh(){ui.paint(ink.getContext('2d'),frame);}});
    ui.select(item.id);
    ui.paint(ink.getContext('2d'),frame);
    const shift=n=>stage.querySelector('[data-shift="'+n+'"]').click();
    shift(1);
    const [updated]=frame.items;
    assert(updated.start===last && updated.end===last && item.end===end,
      period+' '+field+' shift resolves both updated labels without changing the undo snapshot');
    assert(updated.refs.red==='prior' && updated.reverse,'shift keeps manual comparison and direction');
    ReviewPack.metadata({type:'interval',symbol:'600000.SH',period,bars:frame.bars,
      objects:[{...updated,type:'macdEllipse',period}]});
    shift(-1);
    shift(-2);
    assert(frame.items[0].start===first && frame.items[0].end===first,'can reopen and shift the other edge');
    ui.destroy();
  }
}
result.textContent=JSON.stringify(all);
