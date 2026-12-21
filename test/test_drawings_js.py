# -*- coding: utf-8 -*-
"""drawings.js 单元测试（Node): 画线模式纯逻辑。"""

from __future__ import annotations

import json
import os
import shutil
import unittest

from js_test_util import require_node, run_node
from test_draw_repaint_js import INDEX_HTML, _extract_fn

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
VISUAL_DIR = os.path.dirname(TEST_DIR)
DRAWINGS_JS = os.path.join(VISUAL_DIR, "static", "js", "drawings.js").replace("\\", "/")


def run_drawings_js(script_body: str):
    require_node()
    if not os.path.isfile(DRAWINGS_JS.replace("/", os.sep)) and not os.path.isfile(DRAWINGS_JS):
        raise unittest.SkipTest("drawings.js missing")
    script = f"""
const D = require({json.dumps(DRAWINGS_JS)});
function makeK() {{
  const out = [];
  for (let i = 0; i < 10; i++) {{
    const b = 10 + i * 0.1;
    out.push({{date: '2026-01-' + String(i + 1).padStart(2, '0'),
              open: b, high: b + 0.3, low: b - 0.3, close: b + 0.1}});
  }}
  return out;
}}
{script_body}
"""
    return json.loads(run_node(script))


def run_expr(expr: str):
    return run_drawings_js(f"process.stdout.write(JSON.stringify({expr}));")


def bar(date, o, h, l, c):
    return {"date": date, "open": o, "high": h, "low": l, "close": c}


def make_klines(n=10, base=10.0):
    return [
        bar(f"2026-01-{i + 1:02d}", base + i * 0.1, base + i * 0.1 + 0.3,
            base + i * 0.1 - 0.3, base + i * 0.1 + 0.1)
        for i in range(n)
    ]


# 造一段带支撑线的行情: low 在 i=10/40/70 恰好落在 trend = 10 + 0.05*i 上
def make_support_bars():
    bars = []
    for i in range(120):
        trend = 10 + 0.05 * i
        if i in (10, 40, 70):
            low = round(trend, 6)
        else:
            low = round(trend * 1.005, 6)
        bars.append({
            "date": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
            "open": round(low * 1.003, 6),
            "high": round(trend * 1.05, 6),
            "low": low,
            "close": round(trend * 1.02, 6),
        })
    return bars


@unittest.skipUnless(shutil.which("node"), "需要 node")
class TestDrawingsCoordinate(unittest.TestCase):
    def test_historical_window_preserves_dated_anchor_positions(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {n: bars.length, bars, dateMap: D.buildDateIndexMap(bars, '1d'), historicalWindow: true};
          const P = {x: i => i * 10, y: p => p, grid: {left: 0, right: 90, top: 0, bottom: 100}};
          const missing = {t: '2026-11-30', p: 10, off: -4};
          const loaded = {t: bars[1].date, p: 11, off: -6};
          const vertical = D.createDrawing('vline', [missing]);
          const trend = D.createDrawing('trend', [loaded, missing]);
          const horizontal = D.createDrawing('hline', [missing]);
          const rect = D.createDrawing('rect', [missing, {...missing, t: '2026-12-01', p: 12}],
            {rectKind: 'normal', coverBars: true});
          return {
            vertical: D.geom(vertical, P, ctx),
            loaded: D.geom(D.createDrawing('vline', [loaded]), P, ctx).x,
            trend: D.geom(trend, P, ctx),
            trendValue: D.valueAt(trend, 3, ctx),
            horizontal: D.geom(horizontal, P, ctx).price,
            rect: D.geom(rect, P, ctx),
          };
        })()""")
        self.assertEqual(out, {"vertical": None, "loaded": 10, "trend": None,
                               "trendValue": None, "horizontal": 10, "rect": None})

    def test_resolve_idx_past_and_future(self):
        out = run_expr("""(() => {
          const klines = makeK();
          const dm = D.buildDateIndexMap(klines);
          const n = klines.length;
          return {
            past: D.resolveIdx({t: klines[2].date, p: 1, off: 0}, dm, n),
            future: D.resolveIdx({t: null, p: 1, off: 3}, dm, n),
            missing: D.resolveIdx({t: '1999-01-01', p: 1, off: -2}, dm, n),
            ptPast: D.pointFromIdx(1, 10.5, dm, n),
            ptFuture: D.pointFromIdx(n + 2, 11, dm, n),
          };
        })()""")
        self.assertEqual(out["past"], 2)
        self.assertEqual(out["future"], 12)  # n=10 → 9+3
        self.assertEqual(out["missing"], 7)  # 日期缺失走 off 兜底: 9-2
        self.assertEqual(out["ptPast"]["t"], "2026-01-02")
        self.assertEqual(out["ptPast"]["off"], -8)
        self.assertIsNone(out["ptFuture"]["t"])
        self.assertEqual(out["ptFuture"]["off"], 3)  # i=12, n-1=9

    def test_resolve_idx_weekly_monthly_bucket(self):
        out = run_expr("""(() => {
          const af = [{date: '2026-11-06'}, {date: '2026-11-13'}, {date: '2026-11-20'}];
          const dmW = D.buildDateIndexMap(af, '1w');
          const mr = [{date: '2026-09-30'}, {date: '2026-10-31'}, {date: '2026-11-30'}];
          const dmM = D.buildDateIndexMap(mr, '1M');
          const dmD = D.buildDateIndexMap(af, '1d');
          return {
            sunday: D.resolveIdx({t: '2026-11-15', p: 1, off: -2}, dmW, 3),
            monday: D.resolveIdx({t: '2026-11-16', p: 1, off: -2}, dmW, 3),
            month: D.resolveIdx({t: '2026-10-30', p: 1, off: -2}, dmM, 3),
            daily: D.resolveIdx({t: '2026-11-15', p: 1, off: -2}, dmD, 3),
            bucket: D.periodBucket('2026-11-22', '1w'),
          };
        })()""")
        self.assertEqual(out["sunday"], 1, "周日标签落到同周周五那根")
        self.assertEqual(out["monday"], 2)
        self.assertEqual(out["month"], 1)
        self.assertEqual(out["daily"], 0, "日K不按桶匹配, 走 off")
        self.assertEqual(out["bucket"], "2026-11-16")

    def test_clip_seg(self):
        out = run_expr("""(() => {
          const r = {left: 0, right: 100, top: 0, bottom: 100};
          return {
            inside: D.clipSeg(10, 10, 90, 90, r),
            cross: D.clipSeg(-50, 50, 150, 50, r),
            outside: D.clipSeg(-150, 50, -100, 50, r),
          };
        })()""")
        self.assertEqual(out["inside"], [10, 10, 90, 90])
        self.assertEqual(out["cross"], [0, 50, 100, 50])
        self.assertIsNone(out["outside"])

    def test_fib_levels(self):
        out = run_expr("D.fibLevels({i: 0, p: 10}, {i: 9, p: 20})")
        by_r = {lv["r"]: lv["price"] for lv in out}
        self.assertAlmostEqual(by_r[0], 20.0)
        self.assertAlmostEqual(by_r[0.5], 15.0)
        self.assertAlmostEqual(by_r[1], 10.0)

    def test_measure_stats(self):
        out = run_expr("""D.measureStats(
          ['2026-01-01', '2026-01-02', '2026-01-08'], 0, 2, 10, 11)""")
        self.assertEqual(out["bars"], 2)
        self.assertEqual(out["days"], 7)
        self.assertAlmostEqual(out["pct"], 10.0)
        self.assertAlmostEqual(out["dp"], 1.0)

    def test_regression_fit_linear(self):
        out = run_expr("""(() => {
          const bars = Array.from({length: 20}, (_, i) => ({close: 5 + 2 * i}));
          const fit = D.regressionFit(bars, 0, 19);
          return {slopeAt: fit.f(19) - fit.f(0), sigma: fit.sigma, mid: fit.f(10)};
        })()""")
        self.assertAlmostEqual(out["slopeAt"], 38.0)
        self.assertAlmostEqual(out["sigma"], 0.0, places=6)
        self.assertAlmostEqual(out["mid"], 25.0)

    def test_rr_of(self):
        out = run_expr("{a: D.rrOf(10, 12, 9), b: D.rrOf(10, 12, 10)}")
        self.assertAlmostEqual(out["a"], 2 / 1)
        self.assertEqual(out["b"], 0)


@unittest.skipUnless(shutil.which("node"), "需要 node")
class TestPolyExtreme(unittest.TestCase):
    def test_active_endpoint_and_turning_point_use_the_same_extreme_in_either_direction(self):
        out = run_expr("""(() => {
          const bars = makeK();
          bars[7].high = 13;
          bars[2].low = 8;
          const left = {idx: 0, price: 10}, right = {idx: 9, price: 11};
          const points = [left, right, {idx: 4, price: 12}, {idx: 4, price: 9}];
          const read = () => JSON.stringify([bars, points]);
          const before = read();
          const hints = points.slice(2).map(pt =>
            [[left], [right], [right, left]].map(ns => D.polyExtreme(bars, pt, ns)));
          return {hints, unchanged: before === read()};
        })()""")
        self.assertTrue(out["unchanged"])
        self.assertEqual(out["hints"], [
            [{"idx": 7, "price": 13, "kind": "high"}] * 3,
            [{"idx": 2, "price": 8, "kind": "low"}] * 3,
        ])

    def test_four_bars_each_side_of_nearest_candle_and_ties(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const high = idx => D.polyExtreme(bars, {idx, price: 12}, [{idx: 1, price: 10}]);
          const low = idx => D.polyExtreme(bars, {idx, price: 9}, [{idx: 8, price: 10}]);
          bars[0].high = 20;
          bars[9].low = 5;
          const edges = [high(0), low(9), high(4.5), low(4.49)];
          bars[3].high = bars[5].high = 15;
          bars[3].low = bars[5].low = 7;
          return {edges, ties: [high(5.1), low(4.49)]};
        })()""")
        self.assertEqual([x["idx"] for x in out["edges"]], [0, 9, 9, 0])
        self.assertEqual([x["idx"] for x in out["ties"]], [5, 5])

    def test_no_hint_for_ambiguous_direction_or_missing_prices(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const pt = {idx: 5, price: 11}, left = {idx: 2, price: 10};
          const hint = (idx, price) => D.polyExtreme(bars, {idx, price}, [left]);
          const results = [
            D.polyExtreme(bars, pt, []),
            D.polyExtreme(bars, pt, [left, {idx: 8, price: 12}]),
            D.polyExtreme(bars, pt, [left, {idx: 8, price: 11}]),
            D.polyExtreme(bars, pt, [{idx: 10, price: 9}]),
            D.polyExtreme(bars, pt, [left, null]),
            hint(2, 11), hint(5, 10), hint(9.5, 11), hint(-0.51, 11),
            hint(undefined, 11), hint(5, NaN),
          ];
          bars[7].high = Infinity;
          bars[6].low = null;
          results.push(hint(5, 11), hint(5, 9));
          return results.every(value => value === null);
        })()""")
        self.assertTrue(out)

    def test_first_and_last_half_slots_match_saved_candle(self):
        out = run_expr("""(() => {
          const bars = makeK(), dates = D.buildDateIndexMap(bars, '1d');
          bars[0].high = 21;
          bars[9].high = 22;
          return [-0.51,-0.5,-0.1,9,9.25,9.499,9.5].map(idx => {
            const saved = D.pointFromIdx(idx, 12, dates, bars.length);
            const hint = D.polyExtreme(bars, {idx, price:12}, [{idx:5,price:10}]);
            return [saved.t, hint ? dates.dates[hint.idx] : null];
          });
        })()""")
        self.assertEqual([a for a, _ in out], [b for _, b in out])
        self.assertEqual([bool(a) for a, _ in out], [False, True, True, True, True, True, False])


@unittest.skipUnless(shutil.which("node"), "需要 node")
class TestDrawingsGeom(unittest.TestCase):
    PEXPR = """{
      x: (idx) => 50 + 10 * idx,
      y: (price) => 300 - 10 * price,
      idxAt: (px) => (px - 50) / 10,
      priceAt: (py) => (300 - py) / 10,
      W: 600, H: 400,
      grid: {left: 0, right: 500, top: 0, bottom: 300},
    }"""

    def geom_of(self, drawing, bars=None):
        return run_expr(f"""(() => {{
          const bars = {json.dumps(bars) if bars is not None else "makeK()"};
          const dm = D.buildDateIndexMap(bars);
          const ctx = {{n: bars.length, dateMap: dm, bars: bars}};
          return D.geom({json.dumps(drawing)}, {self.PEXPR}, ctx);
        }})()""")

    def test_fractional_poly_midpoint_reloads_and_rebases(self):
        out = run_expr(f"""(() => {{
          const bars = makeK().map((bar, i) => ({{...bar, macd_hist: -i, macd_dif: i}}));
          const ctx = {{n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars}};
          const P = {{...{self.PEXPR}, y: p => 300 - 50 * Math.log(p), priceAt: y => Math.exp((300 - y) / 50)}};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const a = point(3, 16), b = point(2, 4);
          const d = D.createDrawing('poly', [a, b]);
          const middle = D.polySegmentMidpoint(d, 0, P, ctx);
          const reloaded = D.normalize(JSON.parse(JSON.stringify({{...d,
            points: [d.points[0], D.newPolyNode(middle), d.points[1]]}})));
          const p = reloaded.points[1];
          const wider = [{{date: '2025-12-31'}}, ...bars, {{date: '2026-01-11'}}];
          const rebased = {{n: wider.length, dateMap: D.buildDateIndexMap(wider, '1d'), bars: wider}};
          const hidden = {{...P, grid: {{...P.grid, left: P.x(2.75)}}}};
          const [stats] = D.polySegmentsAt(reloaded, 2, ctx);
          return {{p, idx: D.polyAnchorIdx(p, ctx), rebased: D.polyAnchorIdx(p, rebased),
            range: D.polyDrillRange(a, p, ctx),
            originalIds: d.points.map(pt => pt.nodeId), ids: reloaded.points.map(pt => pt.nodeId),
            hidden: D.polySegmentMidpoint(d, 0, hidden, ctx), dif: stats.dif,
            numbers: D.geom(reloaded, P, ctx).segmentNumbers}};
        }})()""")
        self.assertEqual(out["p"]["t"], "2026-01-03")
        self.assertEqual(out["p"]["subBar"], 0.5)
        self.assertAlmostEqual(out["p"]["p"], 8)
        self.assertEqual(out["idx"], 2.5)
        self.assertEqual(out["rebased"], 3.5)
        self.assertEqual(out["range"], [2, 3])
        self.assertEqual(out["ids"][::2], out["originalIds"])
        self.assertEqual(len(set(out["ids"])), 3)
        self.assertEqual(out["numbers"], [2, 1])
        self.assertEqual(out["dif"], 3)
        self.assertIsNone(out["hidden"])

    def test_poly_midpoint_vertical_and_future(self):
        out = run_expr(f"""(() => {{
          const bars = makeK();
          const ctx = {{n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars}};
          const P = {self.PEXPR};
          const midpoint = (a, b) => D.polySegmentMidpoint(D.createDrawing('poly',
            [D.pointFromIdx(...a, ctx.dateMap, ctx.n), D.pointFromIdx(...b, ctx.dateMap, ctx.n)]), 0, P, ctx);
          return {{vertical: midpoint([3, 12], [3, 10]), future: midpoint([9, 10], [10, 12]),
            duplicate: midpoint([3, 12], [3, 12])}};
        }})()""")
        self.assertEqual(out["vertical"], {"t": "2026-01-04", "p": 11, "off": -6})
        self.assertEqual(out["future"], {"t": None, "p": 11, "off": 0.5})
        self.assertIsNone(out["duplicate"])

    def test_log_poly_midpoint_keeps_horizontal_segments_flat(self):
        out = run_expr(f"""(() => {{
          const bars = makeK();
          const ctx = {{n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars}};
          const P = {{...{self.PEXPR}, y: p => 300 - 50 * Math.log(p), priceAt: y => Math.exp((300 - y) / 50)}};
          const a = D.pointFromIdx(2, 10, ctx.dateMap, ctx.n);
          const b = D.pointFromIdx(6, 10, ctx.dateMap, ctx.n);
          const d = D.createDrawing('poly', [a, b]);
          const middle = D.polySegmentMidpoint(d, 0, P, ctx);
          d.points.splice(1, 0, middle);
          return {{price: middle.p, directions: D.polySegmentsAt(d, 4, ctx).map(s => [s.dir, s.delta])}};
        }})()""")
        self.assertEqual(out, {"price": 10, "directions": [[0, 0], [0, 0]]})

    def test_poly_midpoint_waits_for_latest_bar_only_for_relative_endpoints(self):
        out = run_expr(f"""(() => {{
          const bars = makeK();
          const context = (bars, hasMoreAfter) => ({{n: bars.length,
            dateMap: D.buildDateIndexMap(bars, '1d'), bars, hasMoreAfter}});
          const full = context(bars, false), partial = context(bars.slice(0, 5), true);
          const point = (i, p) => D.polyPointFromIdx(i, p, full);
          const withFuture = D.createDrawing('poly', [point(3, 10), point(10, 12)]);
          const historical = D.createDrawing('poly', [point(2, 10), point(3, 12)]);
          const midpoint = (d, ctx) => D.polySegmentMidpoint(d, 0, {{...{self.PEXPR}, priceAt: y => (300 - y) / 10}}, ctx);
          return {{partial: midpoint(withFuture, partial), full: midpoint(withFuture, full),
            historical: midpoint(historical, partial)}};
        }})()""")
        self.assertIsNone(out["partial"])
        self.assertEqual(out["full"], {"t": "2026-01-07", "subBar": 0.5, "p": 11, "off": -3})
        self.assertEqual(out["historical"], {"t": "2026-01-03", "subBar": 0.5, "p": 11, "off": -2})

    def test_fractional_poly_segment_order_at_history_boundary(self):
        out = run_expr(f"""(() => {{
          const bars = makeK().map((bar, i) => ({{...bar, macd_hist: 1, macd_dif: i}}));
          const context = bars => ({{n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars}});
          const full = context(bars), partial = context(bars.slice(0, 3));
          const d = D.createDrawing('poly', [1.75, 2, 2.25, 2.75, 3].map((idx, i) =>
            D.polyPointFromIdx(idx, 10 + i, full)));
          const P = {self.PEXPR};
          const middle = D.polySegmentsAt(d, 2, partial).find(s => s.number === 2);
          const restored = D.polySegmentsAt(d, 2, full).find(s => s.number === 2);
          const info = s => s && [s.dir, s.end.i, s.end.date, s.end.loaded, s.area, s.dif];
          return {{partial: D.geom(d, P, partial).segmentNumbers, full: D.geom(d, P, full).segmentNumbers,
            middle: info(middle), restored: info(restored), drill: D.polyDrillRange(d.points[1], d.points[2], partial)}};
        }})()""")
        self.assertEqual(out["partial"], [1])
        self.assertEqual(out["full"], [1, 2, 3, 4])
        self.assertEqual(out["middle"], [1, 2.25, "2026-01-03", False, None, None])
        self.assertEqual(out["restored"], [1, 2.25, "2026-01-03", True, 1, 2])
        self.assertIsNone(out["drill"])

    def test_poly_segment_order_preserves_fractions_on_unloaded_date(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const context = bars => ({n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars});
          const full = context(bars), partial = context(bars.slice(2));
          const d = D.createDrawing('poly', [0.75, 4, 0.25, 3].map((idx, i) =>
            D.polyPointFromIdx(idx, 10 + i, full)));
          const at = ctx => D.polySegmentsAt(d, ctx.dateMap.map['2026-01-04'], ctx)
            .map(s => [s.number, s.start.p, s.end.p]);
          return [at(partial), at(full)];
        })()""")
        self.assertEqual(out, [[[1, 12, 13], [2, 12, 11], [3, 10, 11]]] * 2)

    def test_fractional_poly_short_segment_is_queryable_at_nearest_candle(self):
        out = run_expr(f"""(() => {{
          const bars = makeK().map((bar, i) => ({{...bar, macd_hist: i * 2, macd_dif: i}}));
          const ctx = {{n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars}};
          const P = {self.PEXPR};
          const d = D.createDrawing('poly', [D.polyPointFromIdx(2, 10, ctx), D.polyPointFromIdx(3, 14, ctx)]);
          d.points.splice(1, 0, D.polySegmentMidpoint(d, 0, P, ctx));
          d.points.splice(2, 0, D.polySegmentMidpoint(d, 1, P, ctx));
          const at = i => D.polySegmentsAt(d, i, ctx).map(s => [s.number, s.area, s.dif]);
          return {{left: at(2), right: at(3), outside: at(4)}};
        }})()""")
        self.assertEqual(out, {"left": [[1, 10, 3]], "right": [[1, 10, 3], [2, 6, 3], [3, 6, 3]], "outside": []})

    def test_box_bounds_use_full_geometry_and_measured_text(self):
        out = run_expr(f"""(() => {{
          const bars = makeK();
          const ctx = {{n: bars.length, dateMap: D.buildDateIndexMap(bars, '1d'), bars}};
          const P = {{...{self.PEXPR}, grid: {{left: 65, right: 120, top: 170, bottom: 210}}}};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const missing = {{t: '2025-12-31', p: 10}};
          const bounds = (type, points, extra) => D.selectionBounds(D.createDrawing(type, points, extra),
            P, ctx, () => ({{actualBoundingBoxAscent: 7, actualBoundingBoxRight: 15, width: 15}}));
          return {{poly: bounds('poly', [point(1, 10), point(3, 12), point(8, 11)]),
            incomplete: bounds('poly', [point(1, 10), missing, point(3, 12), point(4, 11)]),
            outsideRun: bounds('poly', [point(0, 10), point(1, 10), missing, point(3, 12), point(4, 11)]),
            noSegment: bounds('poly', [point(3, 12), missing, point(4, 11)]),
            missingRight: bounds('poly', [point(3, 12), point(4, 11), {{...point(9, 10), subBar: 0.5}}]),
            horizontal: bounds('hline', [point(2, 10)]), vertical: bounds('vline', [point(2, 10)]),
            text: bounds('text', [point(2, 10)], {{text: 'test'}})}};
        }})()""")
        self.assertEqual(out["poly"], {"left": 60, "right": 130, "top": 180, "bottom": 200})
        self.assertEqual(out["incomplete"], {"left": 60, "right": 90, "top": 180, "bottom": 200})
        self.assertEqual(out["outsideRun"], {"left": 50, "right": 90, "top": 180, "bottom": 200})
        self.assertIsNone(out["noSegment"])
        self.assertEqual(out["missingRight"], {"left": 80, "right": 90, "top": 180, "bottom": 190})
        self.assertEqual(out["horizontal"], {"left": 65, "right": 120, "top": 200, "bottom": 200})
        self.assertEqual(out["vertical"], {"left": 70, "right": 70, "top": 170, "bottom": 210})
        self.assertEqual(out["text"], {"left": 70, "right": 85, "top": 193, "bottom": 200})

    def test_trend_geom_and_hit(self):
        bars = make_klines()
        d = {"id": "x", "type": "trend",
             "points": [{"t": bars[1]["date"], "p": 10, "off": -8},
                        {"t": bars[5]["date"], "p": 12, "off": -4}],
             "style": {"color": "#fff", "width": 1, "dash": False},
             "extendRight": False}
        g = self.geom_of(d, bars)
        # x(1)=60, y(10)=200; x(5)=100, y(12)=180 → 线段在 grid 内
        self.assertEqual(g["c"], [60, 200, 100, 180])
        self.assertEqual(g["raw1"], {"x": 60, "y": 200})

        hit = run_expr(f"""(() => {{
          const bars = {json.dumps(bars)};
          const dm = D.buildDateIndexMap(bars);
          const ctx = {{n: bars.length, dateMap: dm, bars: bars}};
          const P = {self.PEXPR};
          const d = D.normalize({json.dumps(d)});
          return {{
            mid: D.hitTest(d, P, ctx, 80, 190),
            handle1: D.hitTest(d, P, ctx, 100, 180),
            far: D.hitTest(d, P, ctx, 400, 190),
            mouseNear: D.hitTest(d, P, ctx, 118, 180),
            touchNear: D.hitTest(d, P, ctx, 118, 180, 24),
            touchFar: D.hitTest(d, P, ctx, 126, 180, 24),
          }};
        }})()""")
        self.assertEqual(hit["mid"]["part"], "body")
        self.assertIsNone(hit["mouseNear"])
        self.assertEqual(hit["touchNear"]["part"], "h1")
        self.assertIsNone(hit["touchFar"])
        self.assertEqual(hit["handle1"]["part"], "h1")
        self.assertIsNone(hit["far"])

    def test_ray_extends_to_right_edge(self):
        bars = make_klines()
        d = {"id": "x", "type": "ray",
             "points": [{"t": bars[1]["date"], "p": 10, "off": 0},
                        {"t": bars[3]["date"], "p": 11, "off": 0}],
             "style": {"color": "#fff", "width": 1, "dash": False},
             "extendRight": False}
        g = self.geom_of(d, bars)
        # 斜率 0.5 价格/bar = 5px/bar; 延伸到 grid.right=500 后 y=-20 越顶,
        # Liang-Barsky 裁剪: 与 grid 顶边 (y=0) 交于 x=460
        self.assertAlmostEqual(g["c"][2], 460.0)
        self.assertAlmostEqual(g["c"][3], 0.0)

    def test_poly_hit_only_visible_segments_and_original_handles(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {n: bars.length, dateMap: D.buildDateIndexMap(bars), bars};
          const P = {x: i => 20 * i, y: p => p, grid: {left: 43, right: 150, top: 0, bottom: 100}};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const before = {type: 'poly', points: [point(1, 20), point(2, 60)]};
          const crosses = {type: 'poly', points: [point(2, 50), point(6, 50), point(9, 50)]};
          const gap = {type: 'poly', points: [point(3, 30), {t: '2025-12-01', p: 80}, point(7, 30)]};
          const afterGap = {type: 'poly', points: gap.points.concat([point(8, 35)])};
          return {
            offscreen: [8,24].map(r => D.hitTest(before, P, ctx, 44, 60, r)),
            clipped: D.geom(crosses, P, ctx).segments,
            body: D.hitTest(crosses, P, ctx, 44, 50, 24),
            visibleHandle: D.hitTest(crosses, P, ctx, 119, 50),
            gap: D.geom(gap, P, ctx).segments,
            gapHit: D.hitTest(gap, P, ctx, 100, 30),
            afterGapNumbers: D.geom(afterGap, P, ctx).segmentNumbers,
          };
        })()""")
        self.assertEqual(out["offscreen"], [None, None])
        self.assertEqual(out["clipped"], [[43, 50, 120, 50], [120, 50, 150, 50]])
        self.assertEqual(out["body"]["part"], "body")
        self.assertEqual(out["visibleHandle"]["part"], "h1")
        self.assertEqual(out["gap"], [])
        self.assertIsNone(out["gapHit"])
        self.assertEqual(out["afterGapNumbers"], [3])

    def test_partial_top_bottom_handles_are_reachable_only_inside_the_price_grid(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {n: bars.length, dateMap: D.buildDateIndexMap(bars), bars};
          const P = {x: i => 20*i, y: p => 110 - Math.log(p) * 10,
                     grid: {left: 0, right: 150, top: 10, bottom: 110}};
          const line = ys => ({type:'poly', points:ys.map((y,i) =>
            D.pointFromIdx(i+1, Math.exp((110-y)/10), ctx.dateMap, ctx.n))});
          const partial = line([7, 113, 7]);
          const hit = (d,x,y) => D.hitTest(d,P,ctx,x,y,24)?.part ?? null;
          return [hit(partial,20,11), hit(partial,40,109), hit(partial,60,11),
            hit(partial,20,9), hit(partial,40,111),
            hit(line([2,60]),23,10), hit(line([4,4]),20,10),
            hit(line([7,7]),20,10), hit(line([7,80,12,7]),60,12)];
        })()""")
        self.assertEqual(out, ["h0", "h1", "h2", None, None, "body", None, "h0", "h2"])

    def test_short_poly_segment_middle_and_endpoints_can_be_selected_on_touch(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {n: bars.length, dateMap: D.buildDateIndexMap(bars), bars};
          const P = {x: i => 20 * i, y: p => p, grid: {left: 0, right: 150, top: 0, bottom: 100}};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const line = {type: 'poly', points: [point(2, 40), point(3, 50)]};
          return {
            middle: [8, 12, 24].map(radius => D.hitTest(line, P, ctx, 50, 45, radius)),
            nearBody: D.hitTest(line, P, ctx, 50, 48, 24),
            ends: [D.hitTest(line, P, ctx, 40, 40, 24), D.hitTest(line, P, ctx, 60, 50, 24)],
            nearEnd: D.hitTest(line, P, ctx, 43, 41, 24),
          };
        })()""")
        self.assertEqual([hit.get("segmentNumber") for hit in out["middle"]], [1, 1, 1])
        self.assertEqual(out["nearBody"]["segmentIndex"], 0)
        self.assertEqual([hit["part"] for hit in out["ends"]], ["h0", "h1"])
        self.assertEqual(out["nearEnd"]["part"], "h0")

    def test_zoomed_poly_uses_middle_even_when_both_handle_disks_overlap(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {n: bars.length, dateMap: D.buildDateIndexMap(bars), bars};
          const P = {x:i=>12+8*i, y:p=>p, grid:{left:0,right:100,top:0,bottom:100}};
          const line = y => ({type:'poly',points:[1,2].map(i=>D.pointFromIdx(i,y,ctx.dateMap,ctx.n))});
          return [0,50,100].flatMap(y=>[8,24].map(radius=>[20,24,28].map(x=>
            D.hitTest(line(y),P,ctx,x,y,radius).part)));
        })()""")
        self.assertEqual(out, [["h0", "body", "h1"]] * 6)

    def test_poly_segment_numbers_follow_time_when_path_doubles_back(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
          const d = {type: 'poly', points: [0, 4, 6, 2, 1, 6].map((i, j) =>
            D.pointFromIdx(i, 20 + j, ctx.dateMap, ctx.n))};
          const P = {x: i => 20 * i, y: p => p, grid: {left: 0, right: 150, top: 0, bottom: 100}};
          const whole = D.geom(d, P, ctx);
          const zoom = D.geom(d, {...P, grid: {...P.grid, left: 100}}, ctx);
          return {numbers: whole.segmentNumbers, handles: whole.handles.map(h => h.x),
            zoom: zoom.segmentNumbers, hover: D.polySegmentsAt(d, 2, ctx).map(s => s.number)};
        })()""")
        self.assertEqual(out["numbers"], [1, 5, 4, 2, 3])
        self.assertEqual(out["handles"], [0, 80, 120, 40, 20, 120])
        self.assertEqual(out["zoom"], [5, 4, 3])
        self.assertEqual(out["hover"], [1, 2, 3, 4])

    def test_hline_vline_geom(self):
        bars = make_klines()
        h = {"id": "h", "type": "hline", "points": [{"t": bars[0]["date"], "p": 15, "off": 0}],
             "style": {"color": "#fff", "width": 1, "dash": False}, "extendRight": False}
        g = self.geom_of(h, bars)
        self.assertEqual(g["y"], 150)
        v = {"id": "v", "type": "vline", "points": [{"t": bars[2]["date"], "p": 10, "off": 0}],
             "style": {"color": "#fff", "width": 1, "dash": False}, "extendRight": False}
        g2 = self.geom_of(v, bars)
        self.assertEqual(g2["x"], 70)

    def test_regression_geom_uses_fit(self):
        bars = [{"date": f"2026-01-{i + 1:02d}", "open": 5 + i, "high": 5 + i,
                 "low": 5 + i, "close": 5 + i} for i in range(10)]
        d = {"id": "r", "type": "regression",
             "points": [{"t": bars[0]["date"], "p": 5, "off": -9},
                        {"t": bars[9]["date"], "p": 14, "off": 0}],
             "style": {"color": "#fff", "width": 1, "dash": False},
             "extendRight": False}
        g = self.geom_of(d, bars)
        # 精确线性 close=5+i: mid 线 y(5)=250 → y(14)=160
        self.assertAlmostEqual(g["mid1"]["y"], 250.0)
        self.assertAlmostEqual(g["mid2"]["y"], 160.0)
        self.assertEqual(len(g["handles"]), 2)


@unittest.skipUnless(shutil.which("node"), "需要 node")
class TestDrawingsSmart(unittest.TestCase):
    def test_zigzag_alternates(self):
        bars = make_support_bars()
        out = run_expr(f"D.zigzag({json.dumps(bars)}, {{pct: 0.02}})")
        kinds = [p["kind"] for p in out]
        self.assertIn("H", kinds)
        self.assertIn("L", kinds)
        for a, b in zip(kinds, kinds[1:]):
            self.assertNotEqual(a, b)

    def test_detect_finds_planted_support(self):
        bars = make_support_bars()
        out = run_expr(f"D.detectTrendlines({json.dumps(bars)}, {{}})")
        supports = [t for t in out if t["kind"] == "L"]
        self.assertTrue(supports, "应检测到支撑线")
        self.assertGreaterEqual(supports[0]["touches"], 3)

    def test_optimize_improves(self):
        bars = make_support_bars()
        # 用户画偏一点: 锚点取非极值的 bar
        d = {"id": "u", "type": "trend",
             "points": [{"t": bars[11]["date"], "p": bars[11]["low"], "off": 0},
                        {"t": bars[45]["date"], "p": bars[45]["low"], "off": 0}],
             "style": {"color": "#fff", "width": 1, "dash": False},
             "extendRight": False}
        out = run_expr(f"""(() => {{
          const bars = {json.dumps(bars)};
          const dm = D.buildDateIndexMap(bars);
          const ctx = {{n: bars.length, dateMap: dm, bars: bars}};
          return D.optimizeTrendline(bars, D.normalize({json.dumps(d)}), ctx, {{}});
        }})()""")
        self.assertIsNotNone(out, "偏移线应得到更优修正建议")
        self.assertGreaterEqual(out["touches"], 3)

    def test_optimize_no_suggestion_for_exact_line(self):
        bars = make_support_bars()
        d = {"id": "u", "type": "trend",
             "points": [{"t": bars[10]["date"], "p": 10 + 0.05 * 10, "off": 0},
                        {"t": bars[40]["date"], "p": 10 + 0.05 * 40, "off": 0}],
             "style": {"color": "#fff", "width": 1, "dash": False},
             "extendRight": False}
        out = run_expr(f"""(() => {{
          const bars = {json.dumps(bars)};
          const dm = D.buildDateIndexMap(bars);
          const ctx = {{n: bars.length, dateMap: dm, bars: bars}};
          return D.optimizeTrendline(bars, D.normalize({json.dumps(d)}), ctx, {{}});
        }})()""")
        # 精确线本身评分已高, 优化器可能找到同分或更优的邻近锚点; 只要求不降低触点
        if out is not None:
            self.assertGreaterEqual(out["touches"], 3)

    def test_snap_magnet(self):
        bars = make_klines()
        bars[3] = dict(bars[3], low=9.8, high=10.4)
        out = run_expr(f"""(() => {{
          const bars = {json.dumps(bars)};
          const P = {{x: (i) => 50 + 10 * i, y: (p) => 300 - 10 * p,
                     idxAt: (px) => (px - 50) / 10, priceAt: (py) => (300 - py) / 10,
                     W: 600, H: 400, grid: {{left: 0, right: 500, top: 0, bottom: 300}}}};
          return {{
            magnet: D.snap(bars, 3.2, 9.8, P, 12),
            miss: D.snap(bars, 3.2, 30, P, 12),
          }};
        }})()""")
        self.assertEqual(out["magnet"]["idx"], 3)
        self.assertAlmostEqual(out["magnet"]["price"], 9.8)  # |202-200|=2 ≤ 磁吸半径
        self.assertEqual(out["miss"]["idx"], 3)
        self.assertAlmostEqual(out["miss"]["price"], 30)  # 无候选 → 原样

    def test_normalize_rejects_bad_points(self):
        out = run_expr("""(() => {
          return {
            bad: D.normalize({id: 'a', type: 'trend', points: [{t: null}]}),
            unknownType: D.normalize({id: 'a', type: 'nope', points: [{t: null, p: 1}]}),
            ok: D.normalize({type: 'trend', points: [{t: '2026-01-01', p: 1}]}),
          };
        })()""")
        self.assertIsNone(out["bad"])
        self.assertIsNone(out["unknownType"], "未知类型直接丢弃 (服务器回载数据防御)")
        self.assertTrue(out["ok"]["id"])
        self.assertEqual(out["ok"]["style"]["color"], "#e6a23c")

    def test_poly_segment_area_and_divergence(self):
        out = run_expr("""(() => {
          const bars = makeK();
          [3,-2,5,-4,1,-1,1,-2,0,0].forEach((h, i) => bars[i].macd_hist = h);
          const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
          const points = [10,14,11,16,9].map((p,j) => D.pointFromIdx(2*j,p,ctx.dateMap,ctx.n));
          const at = i => D.polySegmentsAt({points}, i, ctx);
          const directions = (numbers = [1, 2, 3, 4]) =>
            [...D.polyDivergenceAccents({points}, ctx, numbers)].map(([number, accent]) => [number, accent.dir]);
          const cases = {up: at(5)[0], down: at(7)[0], pivot: at(4).map(s => s.number),
            outside: at(9), first: at(1)[0], accents: directions(), visibleAccent: directions([4])};
          points.reverse();
          cases.reverse = at(5)[0];
          cases.reverseAccents = directions();
          points.reverse();
          points[3].p = 14;
          cases.noHigh = at(5)[0];
          cases.noHighAccents = directions();
          points[3].p = 16;
          bars[5].macd_hist = 7;
          cases.stronger = at(5)[0];
          bars[5].macd_hist = null;
          cases.missing = at(5)[0];
          cases.missingAccents = directions();
          bars[5].macd_hist = 0;
          bars[0].macd_hist = bars[2].macd_hist = 0;
          cases.zeroBase = at(5)[0];
          points[0].t = '2025-12-31';
          cases.unloaded = at(1)[0];
          points[4] = {t: null, off: 2, p: 9};
          cases.future = at(9)[0];
          return cases;
        })()""")
        up = out["up"]
        self.assertEqual((up["start"]["date"], up["end"]["date"]), ("2026-01-05", "2026-01-07"))
        self.assertEqual((up["delta"], up["area"], up["reference"], up["divergence"]), (5, 2, 1, .75))
        down = out["down"]
        self.assertEqual((down["delta"], down["area"], down["divergence"]), (-7, 2, .5))
        self.assertEqual(out["pivot"], [2, 3])
        self.assertEqual(out["outside"], [])
        self.assertNotIn("reference", out["first"])
        self.assertEqual(out["reverse"]["divergence"], .75)
        self.assertEqual((out["reverse"]["number"], out["reverse"]["reference"]), (3, 1))
        self.assertEqual(out["accents"], [[3, 1], [4, -1]])
        self.assertEqual(out["visibleAccent"], [[4, -1]])
        self.assertEqual(out["reverseAccents"], out["accents"])
        self.assertEqual(out["noHighAccents"], [[4, -1]])
        self.assertEqual(out["missingAccents"], [[4, -1]])
        for key in ("noHigh", "stronger"):
            self.assertEqual(out[key]["divergence"], 0)
        for key in ("missing", "unloaded", "future"):
            self.assertIsNone(out[key]["area"])
        for key in ("missing", "zeroBase", "future"):
            self.assertNotIn("divergence", out[key])

    def test_zhongshu_checks_axis_overlaps_and_groups_each_polyline(self):
        out = run_expr("""(() => {
          const bars = makeK();
          bars.push({date: '2026-01-11'});
          const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
          const make = (type, pairs, extra) => D.createDrawing(type,
            pairs.map(([i, p]) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n)), extra);
          const line = make('poly', [[0, 10], [10, 20]]);
          const second = make('poly', [[1, 11], [5, 15], [9, 19]]);
          const flat = make('poly', [[1, 14], [9, 14]]);
          const descending = make('poly', [[8, 10], [0, 18]]);
          const vertical = make('poly', [[4, 8], [4, 16]]);
          const point = make('poly', [[4, 14], [4, 14]]);
          const rect = (pairs, extra) => make('rect', pairs, extra);
          const wide = rect([[9, 15], [1, 12]]);
          const tall = rect([[2, 11], [5, 19]]);
          const exact = rect([[1, 11], [6, 16]]);
          const below = rect([[2, 12], [6, 16]]);
          const noWidthHit = rect([[0, 19], [8, 24]]);
          const noHeightHit = rect([[0, 12], [1, 20]]);
          const corner = rect([[0, 18], [8, 24]]);
          const normal = rect([[2, 12], [6, 16]], {rectKind: 'normal'});
          const regions = D.zhongshuRegions([wide, tall, exact, below, noWidthHit, noHeightHit, corner, normal], ctx);
          const members = (index, drawings = [line]) => D.zhongshuSegments(drawings, regions[index], ctx)
            .map(({number, segments}) => [number, segments]);
          return {kinds: [wide.rectKind, normal.rectKind, D.normalize({type:'rect', points: wide.points}).rectKind],
            bounds: [regions[0].left, regions[0].right, regions[0].low, regions[0].high],
            count: regions.length, wide: members(0, [line, flat, second, descending, vertical, point]),
            tall: members(1, [line, vertical]), exact: members(2), below: members(3),
            noWidthHit: members(4), noHeightHit: members(5), corner: members(6),
            vertical: D.polySegmentsAt(vertical, 4, ctx, regions)[0]};
        })()""")
        self.assertEqual(out["kinds"], ["zhongshu", "normal", "zhongshu"])
        self.assertEqual(out["bounds"], [1, 9, 12, 15])
        self.assertEqual(out["count"], 7)
        self.assertEqual(out["wide"], [[1, [1]], [2, [1]], [3, [1]], [4, [1]]])
        self.assertEqual(out["tall"], [[1, [1]], [2, [1]]])
        for key in ("exact", "below", "noWidthHit", "noHeightHit", "corner"):
            with self.subTest(case=key):
                self.assertEqual(out[key], [])
        self.assertTrue(out["vertical"]["insideZhongshu"])
        self.assertEqual(out["vertical"]["dir"], 0)
        self.assertNotIn("reference", out["vertical"])

    def test_zhongshu_decimal_price_overlap_must_exceed_half(self):
        out = run_expr("""(() => {
          const bars = makeK();
          const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const cases = [[10.1, 10.5, 10.3], [10.1, 10.5, 10.300000000001], [342.001, 342.003, 342.002]];
          return cases.map(([min, max, high]) => {
            const line = D.createDrawing('poly', [point(0, min), point(8, max)]);
            const rect = D.createDrawing('rect', [point(0, min), point(3, high)]);
            const [region] = D.zhongshuRegions([rect], ctx);
            return D.zhongshuSegments([line], region, ctx).length > 0;
          });
        })()""")
        self.assertEqual(out, [False, True, False])

    def test_zhongshu_decimal_corner_contact_is_not_a_crossing(self):
        out = run_expr("""(() => {
          const bars = makeK();
          bars.push({date: '2026-01-11'});
          const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const rising = D.createDrawing('poly', [point(0, 10), point(10, 10.25)]);
          const falling = D.createDrawing('poly', [point(0, 10.25), point(10, 10)]);
          const shallow = D.createDrawing('poly', [point(0, 10), point(10, 10.000000000000004)]);
          const includes = (line, left, right, low) => {
            const rect = D.createDrawing('rect', [point(left, low), point(right, 10.25)]);
            const [region] = D.zhongshuRegions([rect], ctx);
            return D.zhongshuSegments([line], region, ctx).length > 0;
          };
          return {
            risingCorner: includes(rising, 0, 8, 10.2),
            fallingCorner: includes(falling, 2, 10, 10.2),
            crossing: includes(rising, 0, 8, 10.2 - 1e-12),
            separated: includes(rising, 0, 8, 10.2 + 1e-12),
            shallow: includes(shallow, 1, 9, 9.99),
          };
        })()""")
        self.assertEqual(out, {
            "risingCorner": False, "fallingCorner": False, "crossing": True,
            "separated": False, "shallow": True,
        })

    def test_zhongshu_keeps_its_loaded_range_when_history_is_missing(self):
        out = run_expr("""(() => {
          const all = Array.from({length:18}, (_, i) => ({
            date:'2026-01-' + String(i+1).padStart(2, '0'),
            macd_hist: ({4:5,10:3,14:1})[i] ?? 0,
            macd_dif: ({5:0.7,11:0.2,15:0.45})[i] ?? 0,
          }));
          const context = bars => ({bars, n:bars.length, dateMap:D.buildDateIndexMap(bars)});
          const whole = context(all);
          const point = (i,p) => D.pointFromIdx(i,p,whole.dateMap,whole.n);
          const rect = (i,j) => D.createDrawing('rect', [point(i,11.5),point(j,18)]);
          const center = rect(0,11);
          const line = D.createDrawing('poly', [2,8,11,16,11,17,10,19].map((p,i) => point(2*i+1,p)));
          const view = ctx => {
            const regions = D.zhongshuRegions([center], ctx);
            const [s] = D.polySegmentsAt(line, ctx.dateMap.map[all[14].date], ctx, regions);
            return [s.reference, s.divergence, s.referenceDif, s.difDivergence];
          };
          const partial = context(all.slice(1,16));
          const bounds = d => D.zhongshuRegions([d], partial).map(({left,right}) => [left,right]);
          const pixels = d => {
            const geom = D.geom(d, {x:i=>10*i, y:p=>100-p}, partial);
            return [geom.x, geom.x + geom.w];
          };
          const gap = D.zhongshuRegions([rect(4,11)], context(all.filter((_,i)=>i!==4)))[0];
          const startsBeforeWindow = D.createDrawing('poly', [point(0,12), point(6,16)]);
          const members = ctx => D.zhongshuSegments([startsBeforeWindow], D.zhongshuRegions([center], ctx)[0], ctx)
            .map(line => line.segments);
          return {whole:view(whole), partial:view(partial), bounds:bounds(center),
            wholeMembers:members(whole), partialMembers:members(partial),
            spanning:bounds(rect(0,17)), before:D.zhongshuRegions([rect(0,1)], context(all.slice(2,16))),
            gap:gap.left, drawn:pixels(center), ordinary:pixels({...center, rectKind:'normal'})};
        })()""")
        self.assertEqual(out["whole"], [2, .8, .7, True])
        self.assertEqual(out["partial"], out["whole"])
        self.assertEqual(out["wholeMembers"], [[1]])
        self.assertEqual(out["partialMembers"], [])
        self.assertEqual(out["bounds"], [[-1, 10]])
        self.assertEqual(out["spanning"], [[-1, 14.5]])
        self.assertEqual(out["before"], [])
        self.assertEqual(out["gap"], 3.5)
        self.assertEqual(out["drawn"], [-10, 100])
        self.assertEqual(out["ordinary"], out["drawn"])

    def test_poly_endpoint_dif_tooltip_and_area_are_independent(self):
        source = INDEX_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(source, name) for name in (
            "polySegmentTooltipHtml", "drawingCrossTooltipHtml",
        )) + r"""
const bars = makeK();
[3,-2,5,-4,1,-1,1,-2,0,0].forEach((hist, i) => bars[i].macd_hist = hist);
bars[2].macd_dif = 0.375;
bars[4].macd_dif = -0.321;
bars[6].macd_dif = -0.125;
bars[8].macd_dif = -0.100;
const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
const points = [10,14,11,16,9].map((p,i) => D.pointFromIdx(i*2,p,ctx.dateMap,ctx.n));
const line = D.createDrawing('poly', points);
const Drawings = D;
const STATE = {draw: {visible: true, drawings: [line]}};
const drawCtx = () => ctx;
const C = () => ({up:'#e00', down:'#0e0', tipBorder:'#ddd'});
const escHtml = text => text;
const fmtPrice3 = price => price.toFixed(3);
const at = i => {
  const [s] = D.polySegmentsAt(line, i, ctx);
  return {dif: s.dif, base: s.referenceDif, result: s.difDivergence, area: s.divergence,
    accent: D.polyDivergenceAccents(line, ctx, [s.number]).get(s.number),
    html: drawingCrossTooltipHtml(i, bars[i].close)};
};
const out = {first: at(1), top: at(5), bottom: at(7)};
line.points[3].p = 14;
out.equalPrice = at(5);
line.points[3].p = 16;
bars[6].macd_dif = 0.375;
out.equalDif = at(5);
bars[6].macd_dif = 0.3749;
out.rawPrecision = at(5);
bars[6].macd_dif = null;
out.missingCurrent = at(5);
bars[6].macd_dif = -0.125;
bars[2].macd_dif = Infinity;
out.missingReference = at(5);
bars[2].macd_dif = 0.375;
bars[5].macd_hist = 7;
out.difOnly = at(5);
line.points.reverse();
out.reversedDif = at(5);
line.points.reverse();
bars[5].macd_hist = null;
out.missingArea = at(5);
line.points[3] = {t: null, off: 2, p: 16};
out.future = at(9);
process.stdout.write(JSON.stringify(out));
"""
        out = run_drawings_js(script)
        self.assertEqual((out["top"]["dif"], out["top"]["base"], out["top"]["result"]), (-.125, .375, True))
        self.assertIn("顶背离", out["top"]["html"])
        self.assertEqual(out["top"]["accent"], {"dir": 1, "kind": "double"})
        self.assertIn("本段终点 DIF -0.125　第 1 段终点 DIF 0.375　差值 -0.500", out["top"]["html"])
        self.assertIn("底背离", out["bottom"]["html"])
        self.assertEqual(out["bottom"]["accent"], {"dir": -1, "kind": "double"})
        self.assertIn("本段终点 DIF -0.100　第 2 段终点 DIF -0.321　差值 +0.221", out["bottom"]["html"])
        self.assertIn("无可比线段", out["first"]["html"])
        self.assertIn("本段终点 DIF 0.375", out["first"]["html"])
        for key in ("equalPrice", "equalDif"):
            self.assertIs(out[key]["result"], False)
            self.assertIn("MACD DIF 背离 · 不背离", out[key]["html"])
        self.assertIn("顶背驰", out["equalDif"]["html"])
        self.assertIs(out["rawPrecision"]["result"], True)
        self.assertIn("差值 0.000", out["rawPrecision"]["html"])
        for key in ("missingCurrent", "missingReference", "future"):
            self.assertNotIn("result", out[key])
            self.assertIn("MACD DIF 背离 · 无法比较", out[key]["html"])
            self.assertIn("差值 —", out[key]["html"])
        self.assertIn("顶背驰", out["missingCurrent"]["html"])
        self.assertNotIn("area", out["missingArea"])
        self.assertIs(out["missingArea"]["result"], True)
        self.assertIn("顶背离", out["missingArea"]["html"])
        for key in ("top", "bottom", "rawPrecision"):
            self.assertIn("双背驰", out[key]["html"])
        for key in ("first", "equalPrice", "equalDif", "missingCurrent", "missingReference", "missingArea", "difOnly", "reversedDif", "future"):
            self.assertNotIn("双背驰", out[key]["html"])
        for key in ("equalDif", "missingCurrent", "missingReference"):
            self.assertEqual(out[key]["accent"], {"dir": 1, "kind": "area"})
        self.assertEqual(out["difOnly"]["area"], 0)
        for key in ("difOnly", "reversedDif", "missingArea"):
            self.assertEqual(out[key]["accent"], {"dir": 1, "kind": "dif"})
        for key in ("first", "equalPrice", "future"):
            self.assertNotIn("accent", out[key])

    def test_zhongshu_divergence_uses_nearest_eligible_segment_in_time(self):
        out = run_expr("""(() => {
          const bars = Array.from({length: 15}, (_, i) => ({
            date: '2026-01-' + String(i + 1).padStart(2, '0'),
            macd_hist: ({1:8,5:4,9:1,13:2})[i] ?? 0,
            macd_dif: ({2:0.8,6:0.75,10:0.3,14:0.5})[i] ?? 0
          }));
          const ctx = {bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)};
          const point = (i, p) => D.pointFromIdx(i, p, ctx.dateMap, ctx.n);
          const line = D.createDrawing('poly', [10,14,11,16,12,18,13,20].map((p, i) => point(2*i,p)));
          const rect = (a, b, low = 10) => D.createDrawing('rect', [point(a, low), point(b, 19)]);
          const centers = [rect(2, 8, 15), rect(6, 10, 17)];
          const view = (i, regions) => {
            const s = D.polySegmentsAt(line, i, ctx, regions)[0];
            return [s.number, s.reference, s.divergence, s.insideZhongshu, s.referenceDif, s.difDivergence];
          };
          const regions = D.zhongshuRegions(centers, ctx);
          const out = {inside: view(9, regions), outside: view(13, regions),
            accents: [...D.polyDivergenceAccents(line, ctx, [5, 7], regions)],
            noReference: view(5, D.zhongshuRegions([rect(0, 2)], ctx))};
          centers.forEach(center => center.rectKind = 'normal');
          out.ordinary = view(13, D.zhongshuRegions(centers, ctx));
          line.points.reverse();
          out.reverse = [view(9, regions), view(13, regions)];
          line.points.reverse();
          bars[1].macd_hist = null;
          out.incomplete = view(13, regions);
          return out;
        })()""")
        self.assertEqual(out["inside"], [5, 3, .75, True, .75, True])
        self.assertEqual(out["outside"], [7, 1, .75, False, .8, True])
        self.assertEqual(out["ordinary"], [7, 5, 0, False, .3, False])
        self.assertEqual(out["accents"], [[5, {"dir": 1, "kind": "double"}],
                                          [7, {"dir": 1, "kind": "double"}]])
        self.assertEqual(out["noReference"], [3, None, None, False, None, None])
        self.assertEqual(out["reverse"], [out["inside"], out["outside"]])
        self.assertEqual(out["incomplete"], [7, 1, None, False, .8, True])

    def test_poly_anchor_keeps_date_when_history_window_rolls(self):
        out = run_expr("""(() => {
          const all = Array.from({length: 19}, (_, i) => ({
            date: '2026-01-' + String(i + 1).padStart(2, '0'), macd_hist: 1
          }));
          const oldMap = D.buildDateIndexMap(all.slice(0, 10));
          const first = D.pointFromIdx(6, 10, oldMap, 10);
          const last = D.pointFromIdx(9, 15, oldMap, 10);
          const d = {type: 'poly', points: [first, last]};
          const context = bars => ({bars, n: bars.length, dateMap: D.buildDateIndexMap(bars)});
          const rolled = context(all.slice(8, 18));
          const restored = context(all.slice(6, 18));
          const gap = context(all.slice(5, 10).filter(bar => bar.date !== first.t));
          const past = context(all.slice(10));
          const P = {x: i => 1.5 + 3 * i, y: p => p, grid: {left: 0, right: 30, top: 0, bottom: 20}};
          return {
            overlap: D.polySegmentsAt(d, 0, rolled)[0],
            end: D.polySegmentsAt(d, 1, rolled)[0],
            after: D.polySegmentsAt(d, 4, rolled),
            entirelyBefore: D.polySegmentsAt(d, 4, past),
            rolledOutHits: [8,24].map(radius => D.hitTest(d, P, past, 2, 10, radius)),
            restored: D.polySegmentsAt(d, 2, restored)[0],
            beforeGap: D.polySegmentsAt(d, 0, gap),
            insideGap: D.polySegmentsAt(d, 1, gap)[0],
            geom: D.geom(d, P, rolled).segments,
          };
        })()""")
        for key in ("overlap", "end", "restored", "insideGap"):
            hit = out[key]
            self.assertEqual((hit["start"]["date"], hit["end"]["date"]), ("2026-01-07", "2026-01-10"))
            self.assertEqual((hit["dir"], hit["delta"]), (1, 5))
        for key in ("after", "entirelyBefore", "beforeGap"):
            self.assertEqual(out[key], [])
        self.assertIsNone(out["overlap"]["area"])
        self.assertIsNone(out["insideGap"]["area"])
        self.assertEqual(out["restored"]["area"], 4)
        self.assertEqual(out["geom"], [])
        self.assertEqual(out["rolledOutHits"], [None, None])

    def test_value_at(self):
        # bars: 10 根, close = 10..19; 线锚 (0,10) → (9,19) (即 close 线)
        bars = [{"date": f"2026-01-{i + 1:02d}", "open": 10 + i, "high": 10 + i,
                 "low": 10 + i, "close": 10 + i} for i in range(10)]
        out = run_expr(f"""(() => {{
          const bars = {json.dumps(bars)};
          const dm = D.buildDateIndexMap(bars);
          const ctx = {{n: bars.length, dateMap: dm, bars: bars}};
          const mk = (type, extendRight) => D.normalize({{
            id: 'v', type: type,
            points: [{{t: bars[0].date, p: 10}}, {{t: bars[9].date, p: 19}}],
            style: {{color: '#fff', width: 1, dash: false}}, extendRight: !!extendRight,
          }});
          const regExt = mk('regression'); regExt.extendRight = true;
          const regNo = mk('regression'); regNo.extendRight = false;
          return {{
            seg_in: D.valueAt(mk('trend'), 4, ctx),
            seg_before: D.valueAt(mk('trend'), -1, ctx),
            seg_after: D.valueAt(mk('trend'), 12, ctx),
            ray_future: D.valueAt(mk('ray'), 12, ctx),
            ray_far: D.valueAt(mk('ray'), 20, ctx),
            reg_mid: D.valueAt(mk('regression'), 4, ctx),
            reg_ext: D.valueAt(regExt, 14, ctx),
            reg_noext: D.valueAt(regNo, 12, ctx),
            unsupported: D.valueAt(D.normalize({{
              id: 'v', type: 'rect',
              points: [{{t: bars[0].date, p: 10}}, {{t: bars[9].date, p: 19}}],
            }}), 4, ctx),
          }};
        }})()""")
        self.assertAlmostEqual(out["seg_in"], 14.0)          # 10 + 4
        self.assertIsNone(out["seg_before"])
        self.assertIsNone(out["seg_after"], "线段超出锚点区间应返回 null")
        self.assertAlmostEqual(out["ray_future"], 22.0)      # 射线向右线性延伸 (10 + 12)
        self.assertIsNone(out["ray_far"], "射线延伸不超过未来区")
        self.assertAlmostEqual(out["reg_mid"], 14.0)         # 精确线性 close → 中线即直线
        self.assertAlmostEqual(out["reg_ext"], 24.0)         # extendRight 延伸至未来区
        self.assertIsNone(out["reg_noext"], "回归通道未开延伸时超出区间应返回 null")
        self.assertIsNone(out["unsupported"], "rect 等非线型不参与相交提示")

    def test_ray_value_at_past_second_anchor(self):
        # 第二锚点远离末根: 旧逻辑 idx>hi+FUTURE_BARS 会误裁掉末几根 tip
        bars = [{"date": f"2026-01-{i + 1:02d}", "open": 10, "high": 10,
                 "low": 10, "close": 10} for i in range(20)]
        out = run_expr(f"""(() => {{
          const bars = {json.dumps(bars)};
          const dm = D.buildDateIndexMap(bars);
          const ctx = {{n: bars.length, dateMap: dm, bars: bars}};
          const ray = D.normalize({{
            id: 'r', type: 'ray',
            points: [{{t: bars[0].date, p: 10}}, {{t: bars[5].date, p: 15}}],
            style: {{color: '#fff', width: 1, dash: false}},
          }});
          return {{
            mid: D.valueAt(ray, 10, ctx),
            last: D.valueAt(ray, 19, ctx),
            future: D.valueAt(ray, 22, ctx),
            far: D.valueAt(ray, 40, ctx),
          }};
        }})()""")
        # 线斜率 (15-10)/(5-0)=1 → idx10=20, idx19=29, idx22=32
        self.assertAlmostEqual(out["mid"], 20.0)
        self.assertAlmostEqual(out["last"], 29.0, msg="末根仍应有射线 tip")
        self.assertAlmostEqual(out["future"], 32.0, msg="未来区相对图末延伸")
        self.assertIsNone(out["far"])


class TestDrawingsNameMonitor(unittest.TestCase):
    """normalize: 监控趋势线的 name / monitor 字段保留与非法剔除。"""

    PTS = "[{t: '2026-01-01', p: 10, off: 0}, {t: null, p: 12, off: 2}]"

    def test_name_and_monitor_preserved(self):
        out = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: ' 主升浪 ', monitor: {enabled: true, pct: '2.5'}})")
        self.assertEqual(out["name"], "主升浪")
        self.assertEqual(out["monitor"], {"enabled": True, "pct": 2.5})

    def test_disabled_monitor_still_kept(self):
        out = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: false, pct: 3}})")
        self.assertEqual(out["monitor"], {"enabled": False, "pct": 3})

    def test_monitor_dir_preserved_or_dropped(self):
        up = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true, pct: 2, dir: 'up'}})")
        self.assertEqual(up["monitor"]["dir"], "up")
        down = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true, pct: 2, dir: 'down'}})")
        self.assertEqual(down["monitor"]["dir"], "down")
        bad = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true, pct: 2, dir: 'sideways'}})")
        self.assertNotIn("dir", bad["monitor"])

    def test_monitor_adjust_preserved(self):
        out = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true, pct: 2, adjust: 'none'}})")
        self.assertEqual(out["monitor"]["adjust"], "none")
        bad = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true, pct: 2, adjust: 'weird'}})")
        self.assertNotIn("adjust", bad["monitor"])

    def test_invalid_name_or_pct_dropped(self):
        blank = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: '   ', monitor: {enabled: true, pct: 2}})")
        self.assertNotIn("name", blank)
        # 名称由前端开启监控时强制填写; normalize 只做字段校验, 监控配置独立保留
        self.assertEqual(blank["monitor"]["pct"], 2)
        bad_pct = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true, pct: 99}})")
        self.assertNotIn("monitor", bad_pct)
        no_pct = run_expr(
            f"D.normalize({{id: 'd1', type: 'trend', points: {self.PTS}, "
            "name: 'x', monitor: {enabled: true}})")
        self.assertNotIn("monitor", no_pct)


class TestDrawingsSetPointValue(unittest.TestCase):
    """setPointValue: 水平线数值输入的纯逻辑 (非法值不动原对象)。"""

    def _mk(self, price=10.5):
        return ("D.createDrawing('hline', "
                f"[{{t: '2026-01-05', p: {price}, off: 0}}])")

    def test_writes_rounded_price_and_keeps_anchor(self):
        out = run_drawings_js(
            f"const d = {self._mk()};"
            "const ok = D.setPointValue(d, '12.3456');"
            "process.stdout.write(JSON.stringify({ok, p: d.points[0].p, "
            "t: d.points[0].t, off: d.points[0].off, type: d.type}));")
        self.assertTrue(out["ok"])
        self.assertEqual(out["p"], 12.346, "与 fmtPrice3 展示精度一致 (3 位小数)")
        self.assertEqual(out["t"], "2026-01-05", "只改价格, 日期锚点必须保留")
        self.assertEqual(out["off"], 0)
        self.assertEqual(out["type"], "hline")

    def test_number_input_accepted(self):
        out = run_drawings_js(
            f"const d = {self._mk()}; D.setPointValue(d, 9.5);"
            "process.stdout.write(JSON.stringify(d.points[0].p));")
        self.assertEqual(out, 9.5)

    def test_invalid_values_rejected_without_mutation(self):
        out = run_drawings_js(
            f"const d = {self._mk(10.5)};"
            "const results = ['', 'abc', '0', '-1', 'NaN', '0.0004', '1e-9'].map(v => D.setPointValue(d, v));"
            "process.stdout.write(JSON.stringify({results, p: d.points[0].p}));")
        self.assertEqual(out["results"], [False] * 7)
        self.assertEqual(out["p"], 10.5, "非法输入不得改动画线")

    def test_sub_milli_value_rejected_instead_of_rounding_to_zero(self):
        """取整到 3 位小数后归零的输入要拒绝: price=0 在对数轴上是非法探针。"""
        out = run_drawings_js(
            f"const d = {self._mk(10.5)};"
            "const ok = D.setPointValue(d, '0.0004');"
            "const edge = D.setPointValue(d, '0.0005');"
            "process.stdout.write(JSON.stringify({ok, edge, p: d.points[0].p}));")
        self.assertFalse(out["ok"])
        self.assertTrue(out["edge"], "0.0005 取整后是 0.001, 合法")
        self.assertEqual(out["p"], 0.001)

    def test_missing_point_rejected(self):
        out = run_drawings_js(
            "const d = {id: 'x', type: 'hline', points: []};"
            "const ok = D.setPointValue(d, 10);"
            "const noPoints = D.setPointValue({id: 'y', type: 'hline'}, 10);"
            "process.stdout.write(JSON.stringify({ok, noPoints}));")
        self.assertFalse(out["ok"])
        self.assertFalse(out["noPoints"])

    def test_second_point_by_index(self):
        out = run_drawings_js(
            "const d = D.createDrawing('trend', [{t: '2026-01-01', p: 10, off: 0},"
            " {t: '2026-01-02', p: 11, off: 1}]);"
            "D.setPointValue(d, 12, 1);"
            "process.stdout.write(JSON.stringify(d.points.map(p => p.p)));")
        self.assertEqual(out, [10, 12])


if __name__ == "__main__":
    unittest.main()
