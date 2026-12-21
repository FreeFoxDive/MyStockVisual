"""区域截取的坐标、绘图隔离、身份校验和消息交接。"""
from pathlib import Path
import unittest

from js_test_util import run_node


BOOT = """
const A = require('node:assert/strict');
const C = require(process.argv[1]);
const D = require(process.argv[2]);
const mapper = {x: i=>i*10+5, idxAt:x=>x/10-.5, grid:{left:20,right:120,top:30},
                y:p=>Math.log(p), priceAt:y=>Math.exp(y)};
const bars = Array.from({length:10},(_,i)=>({time:'2026-09-'+String(i+1).padStart(2,'0'),close:i+1}));
const map = D.buildDateIndexMap(bars.map(b=>({date:b.time})), '1d');
const f = {bars,mapper,offset:0,bottom:255,range:C.realWindow(mapper,10),width:135,height:280,
           total:10,drawings:[],name:'示例',symbol:'000001.SH',period:'1d',adjust:'forward'};
"""


class ReviewCaptureTest(unittest.TestCase):
    def test_pivot_membership_survives_cropping_replay_and_export(self):
        run_node("require(process.argv[1]);", str(Path(__file__).with_name("review_pivots.js").resolve()))

    def test_macd_capture_replay_and_round_trip(self):
        run_node("require(process.argv[1]);", str(Path(__file__).with_name("review_macd.js").resolve()))

    def run_case(self, snippet):
        folder = Path(__file__).resolve().parents[1] / "static" / "js"
        run_node(BOOT + snippet, str(folder / "review-capture.js"), str(folder / "drawings.js"),
                 str(folder / "review-replay.js"))

    def test_window_and_dpi(self):
        self.run_case("""
A.deepEqual(f.range,{start:2,end:9});
A.deepEqual(C.realWindow({...mapper,grid:{left:101,right:125}},10),null);
A.equal(C.pickInterval(f,109,120),null);
const b = C.pickInterval(f,74,36);
A.deepEqual(b,{start:3,end:7,x1:30,x2:80,y1:30,y2:255});
A.deepEqual(C.pickInterval(f,36,74),b);
A.equal(C.pickInterval(f,5,200).end,9);
A.equal(C.shift(b,-100,20,f).start,2);
A.equal(C.shift(b,100,20,f).end,9);
A.equal(C.pickInterval(f,45,45).end,4);
A.deepEqual(C.pixels({x1:1.1,y1:1.1,x2:135,y2:280},
  {...f,canvas:{width:270,height:420}}),{x:2,y:1,w:268,h:419});
A.deepEqual(C.shift({x1:12,x2:30,y1:0,y2:201},-20,220,f),{x1:0,x2:18,y1:79,y2:280});
""")

    def test_captured_manual_pivots_keep_their_type_and_reveal_progress(self):
        self.run_case("""
const frame=(a,b,rectKind)=>C.freezeDrawing(D.createDrawing('rect',[
  {t:bars[a].time,p:12},{t:bars[b].time,p:18}],{rectKind}),map,'1d',D.periodBucket);
f.drawings=[frame(1,5),frame(6,4,'zhongshu'),frame(4,6,'normal'),frame(4,8,'zhongshu')];
const box=C.pickInterval(f,35,75);
const {objects}=C.payload(f,box,{draw:true});
A.deepEqual(objects.map(o=>[o.type,o.progress,o.points.map(p=>p.index)]),[
  ['pivot',3,[0,2]],['pivot',4,[3,1]],['rect',4,[1,3]]]);
A.ok(objects[0].locked && objects[0].reference);
A.deepEqual(C.payload(f,box,{draw:false}).objects,[]);
""")

    def test_no_future_exposure_and_no_drawing_links(self):
        self.run_case("""
const pt = (i,p) => ({t:bars[i]?.time||null,off:i-9,p});
const draw=(type,points)=>C.freezeDrawing({id:'live',type,points,style:{color:'#ffff00',width:2},
  name:'private',monitor:{enabled:true},sourceDrawingId:'do not share'},map,'1d',D.periodBucket);
f.drawings=[draw('trend',[pt(1,1),pt(5,16)]),draw('trend',[pt(4,4),pt(5,6)]),
            draw('trend',[pt(4,5),pt(8,90)]),draw('poly',[pt(5,8),pt(11,12)])];
const opts={draw:true,rsi:true};
const snap=C.payload(f,C.pickInterval(f,35,75),opts);
A.equal(snap.bars.length,5);
A.equal(snap.objects.length,2);
A.equal(snap.objects[0].locked,true);
A.equal(snap.objects[0].reference,true);
A.equal(snap.objects[0].progress,3);
A.equal(snap.objects[0].points[0].price,4);
A.equal(snap.objects[0].points[0].time,bars[3].time);
A.ok(!snap.objects[1].locked);
A.ok(!JSON.stringify(snap.objects).includes('private'));
A.ok(!JSON.stringify(snap.objects).includes('monitor'));
A.ok(!JSON.stringify(snap.objects).includes('live'));
A.equal(snap.warmup.length,3);
A.equal(snap.future.length,2);
A.equal(snap.indicators.rsi,true);
const {studies,...drill}=C.payload(f,C.pickInterval(f,35,75),opts,'1m');
A.deepEqual(drill,{type:'history',symbol:f.symbol,name:f.name,start:bars[3].time,end:bars[7].time,period:'1m'});
A.equal(studies.indicators.rsi,true);
A.ok(!('draw' in studies.indicators));
const future=C.payload(f,C.pickInterval(f,35,95),opts).objects.at(-1).points.at(-1);
A.equal(future.offset,2);
A.equal(future.time,bars[9].time);
A.equal(draw('trend',[{t:'2099-01-01',p:60,off:0},pt(4,5)]),null);
""")

    def test_live_tail_is_not_an_anchor_unless_selected(self):
        self.run_case("""
const R = require(process.argv[3]);
const finalized = {...bars[9],close:15};
const next = {time:'2026-09-11',close:16};
const feed = [...bars.slice(0,9),finalized,next];
const frame = {...f,incomplete:true,timestamp_phases:{[bars[8].time]:'end',[bars[9].time]:'start'}};
const capture = (frame,end) => C.payload(frame,{start:4,end},{});
let query;
global.ReviewIO = {request: async (path,uid,method,body) => {
  A.equal(method,'GET');
  A.equal(body,undefined);
  query=new URLSearchParams(path.split('?')[1]);
  A.equal(query.get('verify'),'client');
  A.ok(!query.has('anchor_close') && !query.has('anchor_prev_close'));
  const i=feed.findIndex(b=>b.time===query.get('segment_after'));
  const row=b=>[b.time,b.close];
  return {period:f.period,meta:{adjust:f.adjust},fields:['date','close'],rows:feed.slice(i+1).map(row),
          anchor_time:feed[i].time,anchor_close:feed[i].close,
          previous_time:feed[i-1].time,previous_close:feed[i-1].close,
          anchor_row:query.has('review_incomplete') ? row(feed[i]) : undefined};
}};
(async()=>{
  // The initially live price changed from 10 to 15. Anchor on the last closed
  // bar, including when the user selected that bar and no future was cached.
  for (const end of [6,8]) {
    const snap=capture(frame,end);
    const page=await R.more(snap,7);
    A.equal(snap.incomplete,false);
    A.deepEqual(snap.future,bars.slice(end+1,9));
    A.deepEqual(snap.timestamp_phases,{[bars[8].time]:'end'});
    A.equal(query.get('segment_after'),bars[8].time);
    A.ok(!query.has('review_incomplete'));
    A.deepEqual(page.bars,[finalized,next]);
    snap.future.push(...page.bars);
    A.deepEqual(R.visible(snap,7,'1d').bars,feed.slice(4));
  }
  const live=capture(frame,9);
  const page=await R.more(live,7);
  A.equal(live.incomplete,true);
  A.equal(query.get('review_incomplete'),'1');
  A.deepEqual(page.finalBar,finalized);
  live.finalBar=page.finalBar;
  live.future.push(...page.bars);
  A.deepEqual(R.visible(live,6,'1d').bars.at(-1),{...bars[9],partial:true});
  A.deepEqual(R.visible(live,7,'1d').bars,feed.slice(4));
  // A finalized candle stays in the cache and still undergoes seam checks.
  const closed=capture({...frame,incomplete:false,bars:feed.slice(0,10)},6);
  A.deepEqual(closed.future.at(-1),finalized);
  A.deepEqual((await R.more(closed,7)).bars,[next]);
  await A.rejects(R.more(capture({...frame,incomplete:false},6),7),/无法对齐/);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")

    def test_live_tail_respects_offset_and_window_limit(self):
        self.run_case("""
const frame={...f,incomplete:true,offset:3,bars:bars.slice(3)};
const snap=C.payload(frame,{start:4,end:6},{});
A.deepEqual(snap.future,bars.slice(7,9));
const clipped=C.payload({...frame,bars:bars.slice(3,9)},{start:4,end:6},{});
A.deepEqual(clipped.future,snap.future);
const one=C.payload({...frame,total:4,bars:[bars[3]]},{start:3,end:3},{});
A.equal(one.incomplete,true);
A.deepEqual(one.bars,[bars[3]]);
A.deepEqual(one.future,[]);
const rows=Array(520).fill(bars[3]);
const wide=C.payload({...frame,bars:rows,total:rows.length+3},{start:4,end:6},{});
A.equal(wide.future.length,512);
""")

    def test_preferences_do_not_mutate_original(self):
        self.run_case("""
const original={draw:true,rsi:true,volume:true,macd:false};
A.deepEqual(C.presetFlags(original,'bare',{macd:true}),{draw:false,rsi:false,volume:false,macd:true});
A.deepEqual(C.presetFlags(original,'indicators'),{...original,draw:false});
A.deepEqual(C.presetFlags(original,'follow',{volume:false}),{...original,volume:false});
A.deepEqual(original,{draw:true,rsi:true,volume:true,macd:false});
""")

    def test_message_channel_requires_exact_origin_window_nonce_and_user(self):
        self.run_case("""
let handler, ok=0,fail=0, sent=[];
global.location={origin:'https://unit.invalid'};
global.window={addEventListener:(type,cb)=>handler=cb,removeEventListener:()=>handler=null};
const child={postMessage:(msg,origin)=>sent.push([msg,origin])};
const start = () => C.connect(child,'nonce',7,()=>({type:'interval'}),()=>ok++,()=>fail++);
const ready={origin:location.origin,source:child,data:{token:'nonce',type:'review-ready',user_id:7}};
start();
handler({...ready,origin:'http://unit.invalid'});
handler({...ready,source:{}});
handler({...ready,data:{...ready.data,token:'other'}});
handler({...ready,data:{...ready.data,type:'review-received'}});
A.equal(ok,0);
A.equal(sent.length,0);
handler({...ready,data:{...ready.data,user_id:9}});
A.equal(fail,1);
A.equal(handler,null);
start();
handler(ready);handler(ready);
A.equal(sent.length,1);
A.equal(sent[0][1],location.origin);
handler({...ready,data:{...ready.data,type:'review-received'}});
A.equal(ok,1);
A.equal(handler,null);
""")


if __name__ == "__main__":
    unittest.main()
