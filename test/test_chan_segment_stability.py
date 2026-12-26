"""逐根追加时，线段必须由当时已经出现的特征序列确认。"""

import unittest

from test_chan_analysis_js import check


class TestChanSegmentStability(unittest.TestCase):
    def test_inside_third_pen_does_not_create_a_false_turn(self):
        check("""
        for (const d of [1,-1]) {
          const price=p=>d>0?p:30-p;
          const result=C.analyze(walk([10,14,12,16,11,13,12,14,13,15,10,12,9].map(price)));
          // 第 5、7、9 笔同向抬高（镜像为降低），不能把第 7 笔当成底（顶）。
          assert.deepEqual(result.segments.map(s=>[s.firstPen,s.lastPen,s.confirmedAt]),
            [[1,3,42],[4,12,null]]);
          assert.deepEqual(result.segments[0].features,[2,4,10]);
          assert.deepEqual(result.centers,[]);
          // 跨分界的 [12,14] 与 [11,16] 即使相互包含也要保留为两个独立元素。
          const outside=C.analyze(walk([10,14,12,16,11,15,10].map(price))).segments[0];
          assert.deepEqual([outside.features,outside.confirmedAt],[[2,4,6],26]);
        }
        """)

    def test_reverse_fractal_before_extension_keeps_segment_and_center(self):
        check("""
        for (const d of [1,-1]) for (const rule of ['new','old']) {
          const price=p=>d>0?p:40-p;
          const bars=walk([17,13,15,10,14,12,20,17,19,16,18,16.5,19.2].map(price));
          const update=C.createAnalyzer();
          const confirmed=r=>r.segments.filter(s=>s.confirmed);
          assert.equal(confirmed(update(bars,{rule,forming:true})).length,1);
          const before=update(bars,{rule});
          assert.deepEqual(confirmed(before).map(s=>s.confirmedAt),[26,50,50]);
          assert.deepEqual(before.segments[1].reverseFeatures,[8,10,12]);
          const core=r=>r.centers.filter(z=>z.confirmed).map(z=>[z.low,z.high,z.confirmedAt]);
          assert.deepEqual(core(before),[d>0?[16,17,50]:[23,24,50]]);
          // 第 12 笔先上移但不越界，随后触及原峰，最后越过原峰。
          bars.push(...K([19.8,18.8,20,19,21,20].map(p=>[price(p),price(p)])));
          for (const n of [52,53,55,57,51,57]) {
            const input=bars.slice(0,n), result=update(input,{rule});
            assert.deepEqual(result,C.analyze(input,{rule}));
            assert.deepEqual(confirmed(result),confirmed(before));
            assert.deepEqual(core(result),core(before));
          }
        }
        """)

    def test_reaching_the_old_extreme_first_invalidates_the_turn(self):
        check("""
        for (const d of [1,-1]) for (const end of [20,21]) {
          const price=p=>d>0?p:40-p;
          const bars=walk([10,14,12,20,17,19,16,18,16.5,17.7].map(price));
          // 17.7 尚未越过反向序列的 18，下一次替换直接触及或越过 20。
          bars.push(...K([end,end-1].map(p=>[price(p),price(p)])));
          const result=C.analyze(bars);
          assert.equal(result.pens.at(-1).replaced[0].p,price(17.7));
          assert.deepEqual(result.segments.map(s=>[s.end.p,s.confirmedAt]),[[price(end),null]]);
        }
        """)

    def test_gap_filled_after_confirmation_is_not_evidence(self):
        check("""
        for (const d of [1,-1]) {
          const price=p=>d>0?p:40-p;
          const bars=walk([10,14,12,20,17,18,17.5,19,17.3,18.3,17.4,19.3,16.5].map(price));
          const before=C.analyze(bars).segments[0];
          // 反向分型先完成，第 12 笔至 16.5 才确认主分型，仍未回补至 14。
          assert.deepEqual([before.reverseFeatures,before.confirmedAt,before.breakAt],[[7,9,11],50,null]);
          bars.push(...K([12,13].map(p=>[price(p),price(p)])));
          assert.deepEqual(C.analyze(bars).segments[0],before);
        }
        """)

    def test_initial_direction_is_known_at_the_first_break(self):
        check("""
        for (const d of [1,-1]) {
          const price=p=>d>0?p:30-p;
          const bars=walk([10,20,14,19,12,18,13,19.5,11,15,9].map(price));
          const times=()=>C.analyze(bars).segments.filter(s=>s.confirmed).map(s=>s.confirmedAt);
          assert.deepEqual(times(),[42,42]);
          bars.push(...K([8,9].map(p=>[price(p),price(p)])));
          assert.deepEqual(times(),[42,42]);
        }
        """)
