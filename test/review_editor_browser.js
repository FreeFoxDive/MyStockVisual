window.addEventListener('error', e=>result.textContent='error '+e.message+' at '+e.lineno);
function assert(ok, name){if(!ok) throw new Error(name)}
const bars=Array.from({length:60},(_,i)=>({
  time:'2007-06-14 10:'+String(i).padStart(2,'0'),open:i+10,high:i+12,low:i+9,close:i+11,volume:i*10
}));
const chart=ReviewChart.create(document.querySelector('#chart'),quote,()=>{});
chart.set({indicators:{volume:true,macd:true}},{bars,values:{macd_hist:bars.map(b=>b.high)}},'1m',false,null,true);
const p=chart.unproject({x:134.5,y:320,continuous:true});
const projected=chart.project(p);
assert(p.panel==='macd' && Math.abs(projected.y-320)<.01 && Math.abs(projected.x-134.5)<.01,'subpanel round trip');
chart.set({indicators:{macd:true}},{bars,values:{macd_hist:bars.map(b=>b.high)}},'1m',false,null,true);
assert(Math.abs(chart.project(p).y-320)<.01,'panel index changed');
chart.set({indicators:{}},{bars,values:{}},'1m',false,null,true);
assert(chart.project(p)===null,'hidden subpanel');
const ed=ReviewEditor.create({
  canvas:ink, toolbar:document.querySelector('#toolbar'), properties,layers,zoom:chart.scale,
  project:chart.project,unproject:chart.unproject,getBars:chart.getBars,background:chart.background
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
ed.destroy();
result.textContent=JSON.stringify(all);
