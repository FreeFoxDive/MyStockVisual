"""缠论画线规则。分层样本的下一级结构已手工指定，与被测识别器相互独立。"""

import json
from pathlib import Path
import unittest

from js_test_util import require_node, run_node


MODULE = Path(__file__).resolve().parents[1] / "static" / "js" / "chan-analysis.js"
PRELUDE = """
const assert = require('node:assert/strict');
const K = rows => rows.map(([low, high, macd_hist, macd_dif], i) =>
  ({low, high, macd_hist, macd_dif, date: String(i)}));
// 每个价格间固定四根原始 K，首尾各一根用于确认边界分型。
function walk(points, steps=4) {
  const prices=[points[0]+Math.sign(points[1]-points[0])];
  for (let i=1; i<points.length; i++) {
    for (let j=0; j<steps; j++) {
      prices.push(points[i-1]+(points[i]-points[i-1])*j/steps);
    }
  }
  prices.push(points.at(-1),points.at(-1)-Math.sign(points.at(-1)-points.at(-2)));
  return K(prices.map(n=>[n,n]));
}
// 针对中枢、MACD 单独给出已确认线段。默认每段对应一条用于查价的笔。
function lines(points) {
  return points.slice(1).map((p,i)=>({
    start:{p:points[i],i:i*4}, end:{p,i:(i+1)*4}, dir:Math.sign(p-points[i]),
    low:Math.min(p,points[i]), high:Math.max(p,points[i]),
    firstPen:i+1,lastPen:i+1,number:i+1,confirmed:true,confirmedAt:(i+1)*4+1
  }));
}
function zones(points) {
  const u=lines(points);
  return C.findCenters(u,u);
}
// 每段含三笔，终点 DIF 逐步走弱。镜像时价格与指标一同反向。
function movementBars([start,...ends],d=1) {
  const points=[start];
  for(const b of ends){
    const a=points.at(-1);
    points.push(a+.99*(b-a),b+.99*(a-b),b);
  }
  const bars=walk(points.map(p=>d===1?p:60-p));
  bars.forEach((b,i)=>{b.macd_dif=b.macd_hist=d*(200-i);});
  return bars;
}
"""


def check(script):
    require_node()
    run_node("const C=require(" + json.dumps(str(MODULE)) + ");\n" + PRELUDE + script)


class TestChanBars(unittest.TestCase):
    def test_invalid_start_price_and_empty_input(self):
        check("""
        assert.deepEqual(C.analyze([]).pens, []);
        assert.deepEqual(C.analyze(walk([1,2]),{start:-1}).merged, []);
        assert.deepEqual(C.analyze(walk([1,2]),{start:20}).merged, []);
        for (const row of [[3,2],[NaN,2],[1,Infinity],[null,1]]) {
          const bad=C.analyze(K([[1,2],row,[1,3]]));
          assert.equal(bad.invalidAt,1);
          assert.deepEqual(bad.pens,[]);
        }
        """)

    def test_prefix_waits_for_direction_then_replays(self):
        check("""
        const bars=K([[1,10],[2,9],[2,8],[3,11]]);
        const update=C.createAnalyzer();
        const pending=update(bars.slice(0,3));
        assert.equal(pending.merged.length,1);
        assert.equal(pending.merged[0].dir,0);
        assert.equal(pending.fractals.length,0);
        assert.deepEqual(update(bars).merged.map(g=>[g.from,g.to,g.low,g.high,g.dir]),
          [[0,2,2,10,1],[3,3,3,11,1]]);
        assert.equal(pending.merged[0].low,1);
        """)

    def test_sequential_inclusion_not_transitive_and_equal_extremes(self):
        check("""
        const up=C.analyze(K([[1,3],[3,8],[4,7],[3.5,8],[5,8],[2,5]]));
        const g=up.merged[1];
        assert.deepEqual([g.from,g.to,g.low,g.high,g.highI,g.lowI],[1,4,5,8,4,4]);
        assert.equal(up.fractals[0].i,4);
        const down=C.analyze(K([[7,10],[2,8],[3,6],[2,5],[5,9]]));
        assert.deepEqual(down.merged[1],{from:1,to:3,low:2,high:5,dir:-1,lowI:3,highI:3});
        const nontrans=C.analyze(K([[1,3],[3,10],[4,7],[3.5,8]]));
        assert.deepEqual(nontrans.merged.map(x=>[x.low,x.high]),[[1,3],[4,10],[3.5,8]]);
        """)

    def test_start_is_a_boundary_and_left_context_is_bounded(self):
        check("""
        const bars=walk([10,14,12,16]);
        const yes=C.analyze(bars,{start:1}), later=C.analyze(bars,{start:2});
        assert.equal(yes.pens[0].start.i,1);
        assert.equal(later.pens[0].start.i,5);
        assert.ok(later.fractals.every(f=>f.i>=2));
        const shift=C.analyze(bars,{start:5});
        bars[2].high=100;
        assert.deepEqual(C.analyze(bars,{start:5}),shift);
        assert.equal(shift.merged[0].from,3);
        """)

    def test_new_and_old_pen_spacing(self):
        check("""
        const bars=K([[5,6],[1,2],[2,3],[2.5,3],[4,5],[6,7],[4,5]]);
        const r=C.analyze(bars);
        assert.equal(r.rule,'new');
        assert.deepEqual(r.pens.map(p=>[p.start.i,p.end.i,p.rawGap,p.mergedGap,p.confirmedAt]),
          [[1,5,3,0,6]]);
        assert.equal(C.analyze(bars,{rule:'old'}).pens.length,0);
        assert.equal(C.analyze(walk([2,9],3)).pens.length,0);
        assert.equal(C.analyze(walk([2,9],4),{rule:'old'}).pens[0].mergedGap,1);
        const shared=K([[5,6],[1,2],[2,4],[3,4],[3.5,4],[6,7],[5,6]]);
        assert.equal(C.analyze(shared).pens.length,0);
        """)

    def test_tied_peak_counts_latest_original_while_macd_turn_is_independent(self):
        check("""
        const bars=K([[4,5],[1,2],[2,3],[3,4,.04,.1],[6,9,.08,.13],
                      [7,9,.072,.135],[4,5,-.008,.094]]);
        const r=C.analyze(bars);
        assert.equal(r.pens[0].end.i,5);
        assert.deepEqual(r.turns.map(t=>[t.i,t.kind,t.type,t.confirmedAt]),
          [[4,'hist','top',5],[5,'dif','top',6]]);
        const partial=C.analyze(bars,{forming:true});
        assert.equal(partial.pens[0].confirmed,false);
        assert.equal(partial.turns[1].confirmedAt,null);
        bars[5].macd_hist=.08;
        bars[4].macd_dif=null;
        const flat=C.analyze(bars);
        assert.deepEqual(flat.turns.map(t=>[t.i,t.kind]),[[5,'hist']]);
        assert.deepEqual(flat.pens,r.pens);
        """)

    def test_same_kind_replacement_and_directional_gate(self):
        check("""
        const bars=K([11,10,11,12,13,14,13,16,15].map(p=>[p,p]));
        const r=C.analyze(bars);
        assert.deepEqual(r.pens.map(u=>[u.start.p,u.end.p]),[[10,16]]);
        assert.equal(r.pens[0].replaced[0].p,14);
        const weak=K([11,10,11,12,13,14,12,13,12].map(p=>[p,p]));
        assert.equal(C.analyze(weak).pens[0].end.p,14);
        const blocked=K([11,10,50,12,13,14,15,13].map(p=>[p,p]));
        assert.equal(C.analyze(blocked).pens.length,0);
        """)


class TestChanSegments(unittest.TestCase):
    def test_left_boundary_cannot_borrow_a_prior_segment(self):
        check("""
        const points=[15,11,17,13,16,12,14,10,12,9,11,8,10];
        for(const sign of [1,-1]) {
          const r=C.analyze(walk(points.map(p=>20+sign*p)));
          assert.equal(r.pens.length,12);
          assert.equal(r.pens[0].start.p,20+sign*15);
          assert.deepEqual(r.segments.map(s=>[s.start.p,s.end.p,s.dir,s.firstPen,s.lastPen]),
            [[20+sign*17,20+sign*8,-sign,3,11]]);
          assert.equal(r.segments[0].candidate,true);
          assert.equal(r.segments[0].confirmedAt,null);
        }
        assert.deepEqual(C.findSegments(lines([15,11,17,13])),[]);
        """)

    def test_initial_contraction_waits_for_first_boundary_break(self):
        check("""
        const flat=[10,16,12,15,13];
        assert.deepEqual(C.findSegments(lines(flat)),[]);
        const up=C.findSegments(lines([...flat,17]))[0];
        assert.deepEqual([up.start.p,up.end.p,up.firstPen,up.lastPen],[10,17,1,5]);
        const down=C.findSegments(lines([...flat,14,9]))[0];
        assert.deepEqual([down.start.p,down.end.p,down.firstPen,down.lastPen],[16,9,2,6]);
        // 大区间内可能已经出现几个局部转折，排除初始方向歧义前不能回填确认时间。
        const bars=walk([10,20,14,19,12,18,13,19.5,11,15,9]);
        assert.ok(!C.analyze(bars,{forming:true}).segments.some(s=>s.confirmed));
        assert.deepEqual(C.analyze(bars).segments.filter(s=>s.confirmed).map(s=>s.confirmedAt),[42,42]);
        """)

    def test_break_is_only_a_candidate_until_reverse_confirmation(self):
        check("""
        const prefix=[10,14,12,16,13];
        const r=C.analyze(walk(prefix));
        assert.equal(r.centers.length,0);
        assert.deepEqual([r.overlaps[0].low,r.overlaps[0].high],[12,14]);
        const s=r.segments[0];
        assert.deepEqual([s.candidate,s.confirmed,s.end.p,s.breakAt],[true,false,16,18]);
        const continued=C.analyze(walk([...prefix,17]));
        assert.equal(continued.pens[3].end.p,13);
        assert.deepEqual(continued.segments.map(t=>[t.end.p,t.candidate]),[[17,false]]);
        const ending=walk([...prefix,15,11]);
        const result=C.analyze(ending);
        assert.deepEqual(result.segments.map(t=>[t.start.p,t.end.p,t.confirmed,t.confirmedAt]),
          [[10,16,true,26],[16,11,false,null]]);
        assert.deepEqual(result.segments[0].features,[2,4,6]);
        assert.equal(C.analyze(ending,{forming:true}).segments[0].confirmed,false);
        const longer=C.analyze(ending.concat(K([[10,10],[11,11]])));
        assert.equal(longer.segments[1].end.p,10);
        assert.equal(longer.segments[0].confirmedAt,26);
        """)

    def test_symmetric_down_break_and_inside_third_pen(self):
        check("""
        const down=C.analyze(walk([20,16,18,14,17,15,19]));
        assert.equal(down.segments[0].dir,-1);
        assert.equal(down.segments[0].confirmed,true);
        const inside=[10,14,12,16,13,15,14];
        assert.equal(C.analyze(walk(inside)).segments[0].candidate,true);
        assert.equal(C.analyze(walk([...inside,17])).segments[0].end.p,17);
        assert.equal(C.analyze(walk([...inside,15.5,12])).segments[0].confirmed,true);
        """)

    def test_gap_requires_second_feature_reversal_without_gap_fill(self):
        check("""
        const points=[10,14,12,20,17,19,16,18,16.5];
        const pending=C.analyze(walk(points)).segments[0];
        assert.equal(pending.gap,true);
        assert.equal(pending.confirmed,false);
        assert.equal(pending.breakAt,null);
        const confirmed=C.analyze(walk([...points,19.2])).segments;
        assert.deepEqual(confirmed[0].reverseFeatures,[5,7,9]);
        assert.equal(confirmed[0].confirmedAt,38);
        assert.equal(confirmed[0].end.p,20);
        assert.equal(confirmed[1].confirmedAt,38);
        const newHigh=C.analyze(walk([...points,21])).segments;
        assert.deepEqual(newHigh.map(s=>[s.end.p,s.confirmed]),[[21,false]]);
        """)

    def test_reverse_sequence_inclusion_and_requirement_for_three_overlapping_pens(self):
        check("""
        assert.deepEqual(C.findSegments(lines([10,15,8,9])),[]);
        assert.deepEqual(C.findSegments(lines([10,15,8,10])),[]);
        assert.deepEqual(C.findSegments(lines([15,10,17,15])),[]);
        const p=[10,14,12,20,17,19,16,18,16.5,17.5];
        assert.equal(C.findSegments(lines(p))[0].confirmed,false);
        const s=C.findSegments(lines([...p,16.8,19.2]))[0];
        assert.equal(s.confirmed,true);
        assert.deepEqual(s.reverseFeatures,[5,9,11]);
        """)

    def test_multiple_partial_buckets_delay_confirmation_and_indicators(self):
        check("""
        const bars=walk([10,14,12,16,13,15,11,14]);
        const update=C.createAnalyzer();
        for (let i=26;i<bars.length;i++) bars[i].partial=true;
        let r=update(bars);
        assert.equal(r.closed,25);
        assert.equal(r.forming,true);
        assert.equal(r.segments[0].confirmed,false);
        assert.ok(r.pens.filter(x=>x.confirmed).every(x=>x.confirmedAt<=25));
        bars[26].partial=false;
        r=update(bars);
        assert.equal(r.closed,26);
        assert.equal(r.segments[0].confirmed,true);
        """)


class TestChanCenters(unittest.TestCase):
    def test_pen_overlap_does_not_extend_cross_segments_or_reuse_pens(self):
        check("""
        for (const direction of [1,-1]) {
          const get=points=>C.analyze(walk(points.map(p=>direction===1?p:30-p)));
          const split=get([10,14,12,16,13,17,14,15,11]);
          assert.deepEqual(split.segments.map(s=>[s.firstPen,s.lastPen]),[[1,5],[6,8]]);
          assert.deepEqual(split.overlaps.map(o=>o.formingUnits),[[1,2,3],[6,7,8]]);
          const long=get([10,14,12,16,13,17,14,18,16,19]);
          assert.equal(long.segments.length,1);
          assert.deepEqual(long.overlaps.map(o=>o.formingUnits),[[1,2,3],[4,5,6],[7,8,9]]);
          for(const o of long.overlaps) {
            const middle=long.pens[o.formingUnits[1]-1];
            assert.deepEqual([o.from,o.to],[middle.start.i,middle.end.i]);
            assert.deepEqual(o.extensions,[]);
          }
          assert.deepEqual(get([10,14,8,10]).overlaps,[], 'a single touch is not an area');
        }
        """)

    def test_raw_bars_to_multi_tier_centers_and_confirmation_boundaries(self):
        check("""
        const points=[10];
        for(let i=0;i<28;i++) {
          const a=points.at(-1),b=i%2?10:16;
          points.push(a+.75*(b-a),a+.25*(b-a),b);
        }
        const bars=walk(points);
        const r=C.analyze(bars);
        assert.equal(r.pens.length,84);
        assert.equal(r.segments.filter(s=>s.confirmed).length,27);
        assert.deepEqual(r.centers.map(z=>[z.level,z.low,z.high,z.confirmedAt]),
          [[1,10,16,50],[2,10,16,122],[3,10,16,338]]);
        assert.deepEqual(r.overlaps.map(o=>o.formingUnits),[[82,83,84]],
          'overlap markers only survive beyond the three nested centers');
        for(const z of r.centers) {
          const early=C.analyze(bars.slice(0,z.confirmedAt));
          assert.ok(!early.centers.some(c=>c.level===z.level && c.confirmed));
          const onTime=C.analyze(bars.slice(0,z.confirmedAt+1));
          assert.ok(onTime.centers.some(c=>c.level===z.level && c.confirmed));
        }
        """)

    def test_first_eligible_triplet_keeps_core_and_extends(self):
        check("""
        const z=zones([10,16,12,15,13]);
        assert.equal(z.length,1);
        assert.deepEqual([z[0].low,z[0].high,z[0].entry,z[0].confirmedAt],[12,15,null,13]);
        assert.deepEqual(z[0].formingUnits,[1,2,3]);
        assert.deepEqual(z[0].extensions,[4]);
        const u=lines([10,16,12,15]);u[2].confirmed=false;u[2].confirmedAt=null;
        assert.equal(C.findCenters(u,u)[0].confirmed,false);
        """)

    def test_unusable_extension_triplet_does_not_hide_later_upgrade(self):
        check("""
        // 第 7–9 段无交集。第 8–10、11–13、14–16 段连续成组，升级只依赖这三组。
        const ends=[10,20,10,20,10,17,14,15,11,13,10,20,10,20,10,20,10,20];
        for (const sign of [1,-1]) {
          const levels=ends.map(n=>sign===1?n:30-n), points=[levels[0]];
          for (const b of levels.slice(1)) {
            const a=points.at(-1);
            points.push(a+.75*(b-a),b+.75*(a-b),b);
          }
          const bars=walk(points), result=C.analyze(bars);
          assert.deepEqual(result.segments.map(s=>s.end.p),levels.slice(1));
          const [base,higher]=result.centers;
          assert.deepEqual([base.low,base.high],[10,20]);
          // 第 1–3、4–6 段不得跨过第 7 段去拼接第 8–10 段。
          assert.equal(zones(levels.slice(0,11)).length,1);
          assert.equal(zones(levels.slice(0,16)).length,1);
          assert.ok(!C.analyze(bars.slice(0,-1)).centers.some(z=>z.level>1));
          assert.deepEqual(higher.formingUnits,[3,4,5]);
          assert.deepEqual(higher.basis.map(b=>[b.from,b.to]),[[85,121],[121,157],[157,193]]);
          assert.deepEqual([higher.low,higher.high],sign===1?[10,15]:[15,20]);
          assert.equal(higher.confirmedAt,206);
          assert.deepEqual(higher.penRelations.map(p=>p.number),Array.from({length:27},(_,i)=>22+i));
        }
        """)

    def test_independent_entry_requires_a_confirmed_departure(self):
        check("""
        const u=lines([12,8,11,10,16,12,15,13]);
        const [a,b]=C.findCenters(u,u);
        assert.deepEqual([a.exit,a.retest,b.entry,b.low,b.high],[4,5,4,13,15]);
        assert.deepEqual(b.formingUnits,[5,6,7]);
        assert.equal(b.penRelations[0].role,'进入段');
        assert.equal(a.penRelations.at(-1).role,'离开段');
        assert.equal(zones([12,8,11,10,16])[0].exit,null);
        """)

    def test_third_unit_breakout_keeps_its_role_and_restarts_at_retest(self):
        check("""
        for(const d of [1,-1]) {
          const path=[10,16,12,20,17,21,18].map(p=>d*p);
          const u=lines(path);
          const [a,b]=C.findCenters(u,u);
          assert.deepEqual([a.state,a.exit,a.breakout,a.breakoutDir,a.retest,a.retestPrice],
            ['departed',3,3,d,4,d*17]);
          assert.deepEqual([a.confirmedAt,a.breakoutAt,a.exitAt,a.retestAt],[13,13,17,17]);
          assert.deepEqual(a.formingUnits,[1,2,3]);
          assert.deepEqual(a.extensions,[]);
          assert.equal(a.penRelations.at(-1).role,'构成段');
          assert.deepEqual(a.retestRelations.map(p=>p.number),[4]);
          assert.equal(a.to,u[2].end.i);
          assert.deepEqual(b.formingUnits,[4,5,6]);
          assert.equal(b.entry,3);
          assert.deepEqual([b.low,b.high],d>0?[18,20]:[-20,-18]);
          const partial=u.slice(0,4);
          partial[3]={...partial[3],confirmed:false,confirmedAt:null};
          const [pending]=C.findCenters(partial,partial);
          assert.deepEqual([pending.state,pending.exit,pending.retestAt],['pendingRetest',null,null]);
          const [touch]=zones([10,16,12,20,16].map(p=>p*d));
          assert.deepEqual([touch.state,touch.exit,touch.extensions,touch.retestPrice],
            ['extending',null,[4],16*d]);
        }
        """)

    def test_ninth_extension_waits_for_retest_without_repainting(self):
        check("""
        for(const d of [1,-1]) {
          const points=[10,16,10,16,10,16,10,16,10,21].map(p=>p*d);
          const [base,maybe]=zones(points);
          assert.equal(base.state,'pendingRetest');
          assert.equal(base.extensionAt.at(-1),null);
          assert.equal(maybe.level,2);
          assert.equal(maybe.confirmed,false);
          assert.equal(maybe.confirmedAt,null);
          assert.match(maybe.pendingReason,/回试/);
          assert.deepEqual(zones([...points,16.5*d]).map(z=>z.level),[1]);
          const [still,done]=zones([...points,16*d]);
          assert.equal(still.extensionAt[5],41);
          assert.deepEqual([done.confirmed,done.confirmedAt],[true,41]);
          assert.equal(zones([...points.slice(0,-1),16*d])[1].confirmedAt,37);
          // 只有第九段越界，不能因暂时的外围扩大而提前认定扩张。
          const [a,b]=zones([16,12,15,13,20,17,19,18,19,15].map(p=>p*d));
          assert.equal(a.exit,4);
          assert.equal(b.expandsFrom,undefined);
        }
        """)

    def test_late_expansion_preserves_confirmed_independent_groups(self):
        check("""
        for(const points of [
          [10,16,10,16,10,16,10,16,10,16,3,6,3,6,3,6,3,6,3,6,3,10,3],
          [10,14,11,15,12,14,11,20,17,20,16,19,17,20,16,19,17,20,14,17]
        ]) for(const d of [1,-1]) {
          const path=points.map(p=>p*d);
          const pick=z=>[z.level,z.from,z.low,z.high,z.confirmedAt];
          const cores=p=>zones(p).filter(z=>z.confirmed).map(pick);
          const before=cores(path.slice(0,-2)), after=zones(path);
          assert.equal(before.filter(row=>row[0]===2).length,points[1]===16?2:1);
          assert.ok(after[1].expansionAt);
          for(const item of before) assert.ok(cores(path).some(x=>JSON.stringify(x)===JSON.stringify(item)));
          for(const z of after) {
            if(z.exit) assert.ok(z.exitAt>=z.confirmedAt);
            if(!z.confirmed)continue;
            const onTime=cores(path.slice(0,(z.confirmedAt-1)/4+1));
            assert.ok(onTime.some(x=>JSON.stringify(x)===JSON.stringify(pick(z))));
          }
        }
        """)

    def test_grouped_movements_use_the_latest_evidence_at_each_level(self):
        check("""
        // 组成二级中枢的第十组已经向下突破。后面的第十一组同向，
        // 只有它出现后才知道第十组不会改判为独立离开段。
        const path=[23,42,23,42,24,36,22,28,12,26,18,19,3,10,6,9,7,21,8,22,14,18,14,
          29,10,17,12,23,3,18,7,12,-3,14,4,6,-7,9,-11,0,-19,-6];
        for(const d of [1,-1]) {
          const u=lines(path.map(p=>50+d*p));
          const frames=u.map((_,i)=>C.findCenters(u.slice(0,i+1),u));
          const third=frames.at(-1).find(z=>z.level===3);
          assert.equal(third.confirmedAt,u[40].confirmedAt);
          assert.ok(!frames[39].some(z=>z.level===3 && z.confirmed));
          for(const result of frames) for(const z of result.filter(z=>z.confirmed)) {
            const at=t=>frames[(t-1)/4-1].find(c=>c.level===z.level && c.from===z.from);
            const original=at(z.confirmedAt);
            assert.deepEqual([original.low,original.high,original.confirmedAt],[z.low,z.high,z.confirmedAt]);
            if(z.exit) assert.equal(at(z.exitAt).exit,z.exit);
            if(z.expandsFrom) assert.equal(at(z.expansionAt).expandsFrom,z.expandsFrom);
            for(const [i,t] of z.extensionAt.entries()) if(t!=null)
              assert.equal(at(t).extensionAt[i],t);
          }
        }
        """)

    def test_third_breakout_and_retest_remap_across_missing_bar(self):
        check("""
        const path=[10,16,12,20,17,21,18,22];
        const points=[path[0]];
        for (const b of path.slice(1)) {
          const a=points.at(-1);
          points.push(a+.93*(b-a),b+.93*(a-b),b);
        }
        const one=walk(points), bars=[...one,...K([[13,13]]),...one];
        bars[one.length].incomplete=true;
        const r=C.analyze(bars);
        const [first,second,copy,next]=r.centers.filter(z=>z.level===1);
        assert.deepEqual([first.low,first.high,second.low,second.high],[12,16,18,20]);
        assert.deepEqual([copy.breakout,copy.retest,next.entry,next.formingUnits[0]],[10,11,10,11]);
        assert.deepEqual(copy.retestRelations.map(p=>p.number),[31,32,33]);
        assert.deepEqual(next.penRelations.filter(p=>p.role==='构成段').slice(0,3).map(p=>p.number),[31,32,33]);
        assert.ok(copy.retestAt>one.length);
        """)

    def test_pen_prices_are_separate_from_membership(self):
        check("""
        const segments=lines([10,16,12,15]);
        const pens=lines([11,16,14,16,15,12,15]);
        segments[0].lastPen=2; segments[1].firstPen=3;segments[1].lastPen=5;
        segments[2].firstPen=segments[2].lastPen=6;
        const r=C.findCenters(segments,pens)[0].penRelations;
        assert.deepEqual(r.map(x=>x.relation),['贯穿','进入区间','离开区间','触及上沿','区间内','区间内']);
        assert.ok(r.every(x=>x.role==='构成段'));
        """)

    def test_nine_completed_units_recursive_and_no_unrelated_upgrade(self):
        check("""
        const points=Array.from({length:28},(_,i)=>i%2?16:10);
        const z=zones(points);
        assert.deepEqual(z.map(c=>[c.level,c.confirmedAt]),[[1,13],[2,37],[3,109]]);
        assert.equal(z[2].penRelations.length,27);
        assert.equal(zones(points.slice(0,9)).length,1);
        const pending=lines(points.slice(0,10));
        pending[8].confirmed=false;
        assert.equal(C.findCenters(pending,pending).length,1);
        const trend=zones([16,12,15,13,21,17,20,18,26,22,25,23]);
        assert.equal(trend.length,3);
        assert.ok(trend.every(t=>t.level===1));
        """)

    def test_expansion_checks_periphery_and_rebuilds_three_movements(self):
        check("""
        const start=[16.4,12,15,13,20];
        const pair=zones([...start,16.2,19,17]);
        assert.equal(pair[1].expandsFrom,1);
        assert.equal(pair.length,2);
        assert.equal(zones([...start,16.4,19,17])[1].expandsFrom,1);
        assert.equal(zones([...start,16.7,19,17])[1].expandsFrom,undefined);
        const up=zones([...start,16.2,19,17,19,16,19])[2];
        assert.deepEqual(up.sources,[1,2]);
        assert.deepEqual(up.basis.map(b=>[b.from,b.to]),[[0,12],[12,28],[28,40]]);
        assert.deepEqual([up.low,up.high,up.confirmedAt],[16,16.4,41]);
        // 第 7–9 段无交集，而且没有后续合格组。第 10 段离开后形成相邻扩张，
        // 不得把未能分组的整整三段连同离开段一起塞到新枢的第一个构件里。
        const separated=zones([24,10,20,10,20,13,16,15,19,17,26,22,24,23]);
        assert.equal(separated[1].expandsFrom,1);
        assert.deepEqual(separated.map(z=>z.level),[1,1]);
        """)

    def test_expansion_joins_confirmed_but_not_provisional_higher_extension(self):
        check("""
        for(const d of [1,-1]) {
          function frame(points) {
            const u=lines(points.map(p=>d===1?p:30-p)),levels=[];
            const [,second,higher]=C.findCenters(u,u,levels);
            assert.deepEqual(higher.formingUnits,[1,2,3]);
            assert.equal(higher.confirmedAt,37);
            assert.deepEqual(higher.extensions,[4]);
            assert.deepEqual(levels[1].units[3].sources,[2]);
            assert.deepEqual([second.expandsFrom,second.expansionAt],[1,53]);
            return [higher.extensionAt[0],second.expansionPending];
          }
          // 来自第二个基础枢的第四组触边，立即成为既有上级枢的正式延伸。
          const path=[10,16,10,16,10,16,10,16,10,16,3,6,3,10,5];
          assert.deepEqual(frame(path),[53,false]);
          // 将两个相触的外围端点一起外移，第四组突破上级核心，暂列时不能消除等待。
          path[0]=path[13]=8;
          assert.deepEqual(frame(path),[null,true]);
          assert.deepEqual(frame([...path,8,4]),[65,false]);
        }
        """)


class TestChanDivergence(unittest.TestCase):
    def test_two_completed_movements_do_not_wait_for_an_unrelated_candidate(self):
        check("""
        const bars=movementBars([23,35,29,42,41,54,44,62,43,56,41,55]);
        const update=C.createAnalyzer();
        for(const n of [98,99,bars.length,99,98]){
          const r=update(bars.slice(0,n)), s=r.signals.find(s=>s.level===2);
          if(n===98) assert.equal(s,undefined);
          else assert.deepEqual([s.confirmedAt,s.structure,s.reference.number,s.current.number],
            [98,'指标比较',1,2]);
          assert.ok(!r.centers.some(z=>z.level===2 && z.confirmed));
        }
        """)

    def test_later_higher_center_only_delays_structure_that_depends_on_it(self):
        check("""
        for(const d of [1,-1]) {
          const path=[10,13,12,15,14,20,18,21,17,21,18,21,20,22,20,23];
          const bars=movementBars(path,d),update=C.createAnalyzer();
          const read=r=>{
            const s=r.signals.find(s=>s.level===2 && s.current.number===2);
            return [s.kind,s.reference.number,s.structure,s.confirmedAt];
          };
          for(const n of [99,182,183,182,99,183]) {
            const r=update(bars.slice(0,n));
            assert.deepEqual(read(r),['dif',1,'指标比较',98]);
            if(n===183) {
              // 第二组入枢，但与第一组的参照资格及指标比较均未改变。
              const z=r.centers.find(z=>z.level===2);
              assert.deepEqual([z.formingUnits,z.confirmedAt],[[2,3,4],182]);
            }
          }
          // 第三组触及第一组时，1、2、3 共同成枢，盘整背驰须等到中枢确认。
          path[8]=14;
          const shared=movementBars(path,d);
          for(const n of [134,135,183,134]) {
            assert.deepEqual(read(update(shared.slice(0,n))),
              n===134?['dif',1,'指标比较',98]:['dif',1,'盘整背驰',134]);
          }
        }
        """)

    def test_departure_does_not_retime_continuous_external_segment_comparison(self):
        check("""
        for (const d of [1,-1]) {
          const bars=movementBars([10,14,7,9,8,16,12,17],d),update=C.createAnalyzer();
          for (const n of [75,86,87,75,87]) {
            const r=update(bars.slice(0,n)),z=r.centers[0];
            assert.deepEqual([z.formingUnits,z.entry,z.exit],[[2,3,4],null,n===87?5:null]);
            const s=r.signals.find(s=>s.level===1 && s.current.number===5);
            assert.deepEqual([s.kind,s.reference.number,s.structure,s.confirmedAt],
              ['double',1,'指标比较',74]);
          }
        }
        """)

    def test_later_center_keeps_continuous_pen_pair_confirmation(self):
        check("""
        const bars=walk([15,26,11,18,10,25,16,30,27,34,23,32,22,37,32,43,29,35,28,41,39,48]);
        bars.forEach((b,i)=>Object.assign(b,{macd_hist:1,macd_dif:i%3}));
        const update=C.createAnalyzer();
        for (const n of [23,62,63,87,62,63]) {
          const r=update(bars.slice(0,n));
          const s=r.signals.find(x=>x.unit==='pen' && x.current.number===5);
          assert.equal(r.centers.some(z=>z.confirmed),n>=63);
          assert.deepEqual([s.reference.number,s.confirmedAt],[3,22],
            '笔3与笔5一直可比，后来一起入枢不应改写已显示的信号时间');
        }
        """)

    def test_extension_can_change_inside_reference_only_on_confirmation(self):
        check("""
        const bars=walk([24,41,32,35,24,41,27,45,27,35,21,39,30,34,29,44,31,37,28]);
        bars.forEach((b,i)=>Object.assign(b,{macd_hist:1,macd_dif:i%3}));
        const update=C.createAnalyzer();
        for (const n of [63,74,75,74,75]) {
          const r=update(bars.slice(0,n));
          const s=r.signals.find(s=>s.unit==='pen' && s.current.number===11);
          assert.equal(r.comparisons[10].reference.number,n<75?1:9);
          if(n<75) assert.equal(s,undefined);
          else assert.deepEqual([s.kind,s.confirmedAt],['dif',74]);
        }
        """)

    def test_outside_reference_waits_for_exclusions_and_retest(self):
        check("""
        const bars=walk([15,26,11,18,10,25,16,30,27,34,23,32,22,37,32,43,29,35,28,41,39,48]);
        bars.forEach((b,i)=>Object.assign(b,{macd_hist:1,macd_dif:i%3}));
        const update=C.createAnalyzer();
        for (const n of [74,75,86,87,75,87]) {
          const r=update(bars.slice(0,n));
          const signal=k=>r.signals.find(s=>s.unit==='pen' && s.current.number===k);
          assert.equal(signal(15).confirmedAt,62,'同一延伸段内一直可比的两笔不受影响');
          if (n<75 || n===87) assert.equal(signal(17),undefined);
          else assert.deepEqual([signal(17).reference.number,signal(17).confirmedAt],[1,74]);
          if (n<75) assert.equal(signal(16).confirmedAt,66);
          else if (n<87) assert.equal(signal(16),undefined);
          else assert.deepEqual([signal(16).reference.number,signal(16).confirmedAt],[14,86]);
        }
        """)

    def test_double_requires_the_same_reference_and_new_extreme(self):
        check("""
        const u=lines([10,16,12,17]);
        const bars=Array.from({length:13},(_,i)=>({macd_hist:i<5?20:i>=8?18:-30,macd_dif:i===4?.8:.65}));
        const get=()=>C.divergences(u,'pen',[],bars);
        const s=get()[0];
        assert.deepEqual([s.kind,s.structure,s.reference.number,s.current.number,s.confirmedAt],
          ['double','指标比较',1,3,13]);
        assert.deepEqual([s.referenceArea,s.area,s.dif,s.referenceDif],[100,90,.65,.8]);
        assert.ok(Math.abs(s.shrink-.1)<1e-10);
        bars[9].macd_hist=38;
        assert.equal(get()[0].kind,'dif');
        bars[12].macd_dif=.8;
        assert.equal(get().length,0);
        bars[9].macd_hist=-18;
        assert.equal(get()[0].kind,'area');
        assert.equal(get()[0].area,72);
        u[2].end.p=16;
        assert.equal(get().length,0);
        """)

    def test_down_signal_and_independent_missing_values(self):
        check("""
        const u=lines([20,12,15,10]);
        const bars=Array.from({length:13},(_,i)=>({macd_hist:i<5?-20:i>=8?-16:30,macd_dif:i===4?-.8:-.65}));
        const get=()=>C.divergences(u,'pen',[],bars);
        assert.equal(get()[0].kind,'double');
        bars[9].macd_hist=null;
        assert.equal(get()[0].kind,'dif');
        assert.equal(get()[0].area,null);
        bars[4].macd_dif=undefined;
        assert.equal(get().length,0);
        bars[9].macd_hist=-16;
        assert.equal(get()[0].kind,'area');
        for(const b of bars.slice(0,5)) b.macd_hist=0;
        assert.equal(get().length,0);
        """)

    def test_estimate_requires_strict_deceleration_and_can_disappear(self):
        check("""
        const full=walk([10,16,12,17]);
        [0,20,20,20,20,20,0,0,0,4,6,7,10,13,0].forEach((v,i)=>{
          full[i].macd_hist=v;
          full[i].macd_dif=i===5?.8:.65;
        });
        const bars=full.slice(0,-1);
        const update=C.createAnalyzer(), get=()=>update(bars,{forming:true}).signals;
        assert.equal(get().length,0);
        bars[11].macd_hist=6;bars[12].macd_hist=11;
        const s=get()[0];
        assert.deepEqual([s.kind,s.confirmed,s.confirmedAt,s.area,s.estimatedArea],['estimate',false,null,40,80]);
        bars[9].macd_hist=19;
        assert.equal(get().length,0);
        bars[9].macd_hist=4;
        bars[12].macd_hist=null;
        assert.equal(get().length,0);
        bars[12].macd_hist=11;
        bars[13].macd_hist=13;
        bars[9].macd_hist=54;
        bars.push(full.at(-1));
        const done=update(bars).signals[0];
        assert.deepEqual([done.area,done.estimatedArea,done.kind,done.confirmed],[90,null,'double',true]);
        """)

    def test_price_crossing_does_not_exclude_entry_and_trend_requires_retest(self):
        check("""
        const u=lines([16,12,15,13,21,17,20,18,25,22]);
        const bars=Array.from({length:38},(_,i)=>({macd_hist:i<17?20:10,macd_dif:i<17?.8:.6}));
        function lastSignal(){
          const z=C.findCenters(u,u);
          return C.divergences(u,'segment',z,bars).find(s=>s.current.number===8);
        }
        const s=lastSignal();
        assert.equal(s.reference.number,4);
        assert.equal(s.structure,'趋势背驰');
        assert.equal(s.confirmedAt,u[8].confirmedAt);
        u[8].confirmed=false;
        assert.notEqual(lastSignal()?.structure,'趋势背驰');
        const single=lines([10,14,12,16]);
        const one=C.findCenters(single,single);
        for(let i=8;i<=12;i++) bars[i].macd_hist=5;
        const p=C.divergences(single,'segment',one,bars)[0];
        assert.equal(p.structure,'盘整背驰');
        """)


class TestChanReplay(unittest.TestCase):
    def test_resampled_gap_does_not_confirm_until_repaired(self):
        check("""
        const replay=require(REPLAY);
        const raw=Array.from({length:15},(_,i)=>{
          const p=[10,14,12][Math.floor(i/5)];
          return {time:'2026-03-09 09:'+(31+i),open:p,high:p+1,low:p-1,close:p,amount:1,volume:1};
        });
        const aggregate=rows=>replay.resample(rows,{symbol:'600000.SH',period:'1m'},'5m');
        const missing=aggregate(raw.filter((_,i)=>i!==7)), full=aggregate(raw);
        assert.deepEqual(missing.map(b=>[b.time.slice(-5),b.partial,b.count]),
          [['09:35',false,5],['09:40',true,4],['09:45',false,5]]);
        const update=C.createAnalyzer();
        const forming=update(aggregate(raw.slice(0,7)));
        assert.equal(forming.fractals[0].confirmed,false,'a normally forming tail can still be previewed');
        const two=update(missing.slice(0,2));
        assert.deepEqual(two.fractals,[],'a known gap cannot participate even as a candidate tail');
        assert.equal(two.merged.at(-1).gap,true);
        const before=update(missing);
        assert.ok(!before.fractals.some(f=>f.i===1 && f.confirmed));
        assert.deepEqual(before,C.analyze(missing));
        // Same OHLC after repair. Do not reuse the partial bucket's cached status.
        const repaired=update(full);
        assert.deepEqual(repaired,C.analyze(full));
        assert.deepEqual(repaired.fractals.map(f=>[f.i,f.confirmed]),[[1,true],[2,false]]);
        assert.deepEqual(update(missing),before);
        full[1].partial=true;
        assert.deepEqual(update(full),before);
        full[1].partial=false;
        assert.deepEqual(update(full),repaired);
        """.replace("REPLAY", json.dumps(str(MODULE.with_name("review-replay.js")))))

    def test_missing_bucket_splits_all_structures_then_recovers(self):
        check("""
        const points=[10];
        for(let i=0;i<10;i++){
          const a=points.at(-1), b=i%2?10:16;
          points.push(a+.75*(b-a),a+.25*(b-a),b);
        }
        const left=walk(points),right=walk(points),at=left.length;
        const bars=left.concat([{high:45,low:1,partial:true}],right);
        const update=C.createAnalyzer(), broken=update(bars);
        assert.deepEqual(broken,C.analyze(bars));
        assert.deepEqual(broken.centers.map(z=>[z.level,z.number]),[[1,1],[2,1],[1,2],[2,2]]);
        for(const z of broken.centers) {
          assert.ok(z.to<at || z.from>at);
          assert.ok(z.penRelations.every(p=>(p.number>30)===(z.from>at)));
        }
        const second=broken.centers[2];
        assert.deepEqual(second.formingUnits,[11,12,13]);
        assert.deepEqual(broken.centers[3].sources,[2]);
        assert.equal(broken.segments[10].firstPen,31);
        assert.deepEqual(broken.segments[10].features,[32,34,36]);
        for(const f of broken.fractals) {
          const group=broken.merged[f.m];
          assert.ok(group.from<=f.i && f.i<=group.to && f.i!==at);
        }
        for(const unit of [...broken.pens,...broken.segments])
          assert.ok(unit.end.i<at || unit.start.i>at);
        assert.equal(broken.comparisons[30].reference,null);
        assert.equal(broken.comparisons[31].reference,null);
        assert.equal(broken.comparisons[32].reference.number,31);
        for(const i of [at,0,15,at+1,bars.length-1]) {
          bars[i].partial=!bars[i].partial;
          assert.deepEqual(update(bars),C.analyze(bars));
        }
        """)

    def test_unrepresented_gap_splits_without_discarding_either_valid_bar(self):
        check("""
        const points=[10];
        for(let i=0;i<10;i++){
          const a=points.at(-1), b=i%2?10:16;
          points.push(a+.75*(b-a),a+.25*(b-a),b);
        }
        const left=walk(points), bars=left.concat(walk(points)), at=left.length;
        const calc=C.createAnalyzer();
        const complete=calc(bars);
        const options={isGap:(a,b)=>b===bars[at]};
        const result=calc(bars,options);
        assert.deepEqual(result,C.analyze(bars,options));
        assert.deepEqual(result.gaps,[{at,skip:false}]);
        assert.ok(result.merged.some(g=>g.to===at-1 && !g.gap));
        assert.ok(result.merged.some(g=>g.from===at && !g.gap));
        assert.deepEqual(result.centers.map(z=>[z.level,z.number]),[[1,1],[2,1],[1,2],[2,2]]);
        for(const z of [...result.merged,...result.overlaps,...result.centers])
          assert.ok(z.to<at || z.from>=at);
        for(const u of [...result.pens,...result.segments])
          assert.ok(u.end.i<at || u.start.i>=at);
        assert.equal(result.comparisons[30].reference,null);
        assert.equal(result.comparisons[31].reference,null);
        assert.equal(calc(bars,options),result);
        assert.deepEqual(calc(bars),complete,'only time labels changed, prices did not');
        for(const cut of [2,at,at+1,at-1,at,bars.length-1,0]) {
          const opt={isGap:(a,b)=>b===bars[cut]};
          assert.deepEqual(calc(bars,opt),C.analyze(bars,opt));
        }
        """)

    def test_pen_readouts_share_signal_references_and_missing_values(self):
        check("""
        const bars=walk([10,16,12,15,11,17]);
        for(const b of bars) { b.macd_hist=1;b.macd_dif=.5; }
        bars[5].macd_dif=.6;bars[9].macd_dif=null;bars[10].macd_hist=null;
        bars[13].macd_dif=.8;
        const r=C.analyze(bars);
        assert.equal(r.comparisons.length,r.pens.length);
        const [a,b,c,d,e]=r.comparisons;
        assert.equal(a.current,r.pens[0]);
        assert.deepEqual([a.reference,a.area,a.referenceArea,a.dif,a.referenceDif],[null,5,null,.6,null]);
        assert.deepEqual([b.reference,b.area,b.dif],[null,0,null]);
        assert.deepEqual([c.reference.number,c.area,c.referenceArea,c.dif,c.referenceDif],[1,null,5,.8,.6]);
        assert.ok(!r.signals.some(s=>s.current===c.current));
        assert.equal(d.referenceDif,null);
        const signal=r.signals.find(s=>s.current===e.current);
        for(const key of ['current','reference','area','referenceArea','dif','referenceDif'])
          assert.equal(e[key],signal[key]);
        """)

    def test_late_indicator_only_updates_diagnostics(self):
        check("""
        const bars=walk([10,16,12,17]);
        const update=C.createAnalyzer(), old=update(bars);
        assert.equal(old.signals.length,0);
        bars.forEach((b,i)=>{b.macd_hist=i<=5?20:10;b.macd_dif=i<=5?.8:.4;});
        const next=update(bars);
        assert.equal(next.pens,old.pens);
        assert.equal(next.segments,old.segments);
        assert.deepEqual(next,C.analyze(bars));
        assert.equal(next.signals[0].kind,'double');
        assert.equal(old.signals.length,0);
        """)

    def test_browser_module_no_dom_frozen_inputs_and_json_contract(self):
        check("""
        const vm=require('node:vm'),fs=require('node:fs');
        const sandbox={};
        vm.runInNewContext(fs.readFileSync(require.resolve(MODULE),'utf8'),sandbox);
        const bars=walk([10,14,12,16,13,15,11]).map(Object.freeze);
        Object.freeze(bars);
        const a=sandbox.ChanAnalysis.analyze(bars);
        assert.equal(JSON.stringify(a),JSON.stringify(C.analyze(bars)));
        assert.equal(a.version,2);
        """.replace("MODULE", json.dumps(str(MODULE))))

    def test_prefix_replay_correction_backtrack_and_per_line_isolation(self):
        check("""
        const a=C.createAnalyzer(), b=C.createAnalyzer();
        const bars=walk([10,14,12,16,13,15,11,13,12,18,14,16,13,17,12,18,14,15,11]);
        const immutable=JSON.stringify(bars);
        const source=[];
        for(const bar of bars) {
          source.push(bar);
          for(const forming of [true,false]) {
            for(const [calc,rule,start] of [[a,'new',1],[b,'old',3]]) {
              const opt={forming,rule,start};
              const current=calc(source,opt);
              assert.deepEqual(current,C.analyze(source,opt));
              for(const key of ['fractals','pens','segments','centers','overlaps','signals','turns']) {
                for(const u of current[key]) {
                  if(u.confirmed) assert.ok(u.confirmedAt<=current.closed);
                  else assert.equal(u.confirmedAt,null);
                }
              }
            }
          }
        }
        assert.equal(JSON.stringify(bars),immutable);
        for(const k of [37,20,20,55,71,23,9,3,0]) {
          const part=source.slice(0,k);
          assert.deepEqual(a(part),C.analyze(part));
        }
        const before=a(source), saved=JSON.stringify(before);
        source[6].low-=5;
        source.at(-1).high+=3;
        assert.deepEqual(a(source),C.analyze(source));
        assert.equal(JSON.stringify(before),saved);
        """)

    def test_deterministic_stream_inclusion_late_macd_and_repeated_updates(self):
        check("""
        let seed=123;
        function rnd(){seed=(seed*1664525+1013904223)>>>0;return seed/4294967296;}
        const bars=[], update=C.createAnalyzer();
        let low=100;
        for(let k=0;k<240;k++) {
          low+=Math.round((rnd()-.5)*4);
          bars.push({high:low+Math.floor(3*rnd()),low,macd_hist:rnd()-.5,macd_dif:rnd()});
          if(k%4===0) bars[Math.floor(rnd()*bars.length)].high+=1;
          if(k%5===0) bars[Math.floor(rnd()*bars.length)].macd_hist=1;
          if(k%7===0) bars.at(-1).partial=true;
          const opts={forming:k%3===0,start:Math.floor(k/75)};
          const current=update(bars,opts);
          assert.deepEqual(current,C.analyze(bars,opts));
          assert.equal(update(bars,opts),current);
          for(let j=1;j<current.merged.length;j++) {
            const left=current.merged[j-1],right=current.merged[j];
            assert.equal(left.to+1,right.from);
            if (left.gap || right.gap) continue; // 缺数桶与两侧不作包含合并。
            assert.ok((right.high-left.high)*(right.low-left.low)>0);
          }
        }
        """)


if __name__ == "__main__":
    unittest.main()
