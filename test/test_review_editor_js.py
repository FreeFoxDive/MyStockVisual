"""Exercise the review editor with the production DrawInput gesture adapter."""
from pathlib import Path
import unittest

from js_test_util import require_node, run_node


EDITOR = Path(__file__).resolve().parents[1] / 'static/js/review-editor.js'


class ReviewEditorTest(unittest.TestCase):
    def test_measurement_and_visibility(self):
        require_node()
        self.assertEqual(run_node(r"""
const assert = require('node:assert/strict');
const editor = require(process.argv[1]);
const bars = [{time:'2007-06-14 09:31'}];
bars[29] = {time:'2007-06-14 10:00'};
const a = {index:0,price:100}, b = {index:29,price:110};
assert.equal(editor.measurement(a,b,bars), '+10  10.00%\n30 根 · 29 个间隔\n29 分钟');
assert.match(editor.measurement(b,a,bars),/-9\.09%/);
assert.ok(editor.validAnchors('measure',[a,a],bars));
assert.ok(editor.validAnchors('long',[a,b,{price:101}],bars));
assert.equal(editor.validAnchors('short',[b,a,{price:119}],bars), '');
const primary = {period:'1m',points:[{time:bars[0].time}]};
const exercise = {...primary, practice:'p1',progress:30};
const ctx = {period:'1m',practice:'p1',blind:true,progress:30};
assert.ok(editor.canShow(exercise,ctx,bars[29].time));
assert.ok(!editor.canShow(primary,ctx,bars[29].time));
for (const changes of [{period:'15m'},{progress:29},{practice:'p2'}])
  assert.ok(!editor.canShow(exercise,{...ctx,...changes},bars[29].time));
assert.ok(!editor.canShow({...exercise,points:[{time:'2007-06-14 10:01'}]},ctx,bars[29].time));
process.stdout.write('ok');
""", str(EDITOR)), 'ok')

    def test_touch_drawing_undo_layers_and_export(self):
        require_node()
        self.assertEqual(run_node(r"""
const assert = require('node:assert/strict');
const {create} = require(process.argv[1]);
const log = [];
const gc = new Proxy({measureText:t=>({width:t.length*10})}, {
  get:(obj,k)=>obj[k] || ((...args)=>{log.push([k,...args]);})
});
class Element {
  constructor() {
    this.style={};this.dataset={};this.events={};this.children=[];
    this.classList={add(){},remove(){},toggle(){}};
    this.clientWidth=600;this.clientHeight=400;
  }
  append(...items){this.children.push(...items)}
  replaceChildren(){this.children=[]}
  addEventListener(k,f){this.events[k]=f}
  removeEventListener(k){delete this.events[k]}
  setAttribute(k,v){this[k]=v}
  setPointerCapture(id){this.captured=id}
  hasPointerCapture(id){return this.captured===id}
  releasePointerCapture(){delete this.captured}
  getBoundingClientRect(){return {left:0,top:0,width:600,height:400}}
  getContext(){return gc}
  remove(){}
  click(){this.events.click({})}
}
global.Option = Element;
global.Path2D = class {moveTo(){}lineTo(){}rect(){}ellipse(){}arc(){}};
global.document = Object.assign(new Element(),{
  body:new Element(), createElement:()=>new Element(),createElementNS:()=>new Element(),querySelector:()=>null
});
const small = new Element();
global.window = Object.assign(new Element(),{devicePixelRatio:2,matchMedia:()=>small});
const stage=new Element(), canvas=new Element(), toolbar=new Element(), props=new Element(), layers=new Element();
canvas.parentElement=stage;
let changed=0;
const ed = create({canvas,toolbar,properties:props,layers,
  project:p=>({x:p.time*600,y:p.price*400}),
  unproject:p=>({time:p.x/600,price:p.y/400}),
  getBars:()=>[],onChange:()=>changed++,background:()=>canvas});
ed.setContext({image:true});
function event(type,x=60,y=80,pointerId=1){
  stage.events[type]({pointerId,pointerType:'touch',button:0,isPrimary:pointerId===1,
    clientX:x,clientY:y,preventDefault(){},stopImmediatePropagation(){}});
}
function tool(name){toolbar.children.find(x=>x.dataset.tool===name).click()}
function stroke(){
  event('pointerdown'); event('pointermove',120,160);
  assert.equal(changed,0);
  event('pointerup',240,200);
}
tool('pen');
event('pointerdown');event('pointermove',120,140);event('pointerdown',240,300,2);
assert.equal(changed,0); assert.deepEqual(ed.objects(),[]);
tool('rect');stroke();
assert.equal(canvas.width,1200);
assert.equal(changed,1);
assert.deepEqual(ed.objects()[0].points,[{time:0.1,price:0.2},{time:0.4,price:0.5}]);
ed.undo();assert.deepEqual(ed.objects(),[]);
ed.redo();assert.equal(ed.objects()[0].type,'rect');
const clone=ed.objects();clone[0].points[0].time=123;
assert.equal(ed.objects()[0].points[0].time,.1);
const mask={...ed.objects()[0],id:'mask1',type:'mask',style:{opacity:.2}};
const label={...mask,id:'word',type:'text',text:'TEST'};
const original = [mask,label];
ed.load(original);
log.length=0;ed.renderTo(canvas);
assert.equal(log.filter(x=>x[0]==='arc').length,0);
assert.deepEqual(log.filter(x=>x[0]==='fillRect').at(-1),['fillRect',60,80,180,120]);
assert.deepEqual(ed.objects(),original);
ed.setContext({blind:true,practice:'a'});
log.length=0;ed.renderTo(canvas);
assert.ok(!log.find(x=>x[0]==='fillRect'));
ed.setContext({blind:false,practice:''});
small.matches=true;small.events.change();
assert.ok(!toolbar.children.find(x=>x.dataset.tool==='trend'));
assert.deepEqual(ed.objects(),original);
const anchor={time:'2007-06-14 10:00',price:101},later={time:'2007-06-14 10:05',price:104};
const pivot={id:'source',type:'pivot',period:'5m',points:[anchor,later],progress:35};
const trial={...pivot,id:'trial',practice:'p1'};
const marks=[pivot,trial,{...trial,practice:'p2'},{...trial,hidden:true},{...trial,period:'1m'},
  {...trial,progress:36},{...trial,type:'rect'},{...trial,type:'zone'},
  {...trial,points:[anchor,{...later,panel:'macd'}]}];
assert.deepEqual(ed.pivots(later.time,marks),[],'image annotations do not change analysis');
ed.setContext({image:false,period:'5m',progress:35});
assert.deepEqual(ed.pivots(later.time,marks),[pivot]);
for (const blind of [true,false]) {
  ed.setContext({blind,practice:'p1'});
  assert.deepEqual(ed.pivots(later.time,marks),[trial]);
  assert.deepEqual(ed.pivots(anchor.time,marks),[],'do not read an unrevealed anchor');
  assert.deepEqual(ed.pivots(undefined,marks),[],'no session bars yet');
}
ed.destroy();
assert.equal(stage.events.pointerdown,undefined);
process.stdout.write('ok');
""", str(EDITOR)), 'ok')


if __name__ == '__main__':
    unittest.main()
