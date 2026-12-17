# -*- coding: utf-8 -*-
"""画线层重绘回归测试: 退出画线模式后画线不再消失。

曾经的 bug: 退出画线模式后已画的线不见了, 重新进入画线模式才恢复。
根因是 toggleDrawMode 退出分支先 selectDrawing(null) → redrawDrawings() 排了一个
rAF, 紧接着 updateChart 用 lazyUpdate 提交新坐标轴并再次请求重绘, 被 _raf 合并吃掉。
唯一执行的那一帧里 chart.convertToPixel() 因坐标轴未 flush 返回 undefined,
drawMapper() 抛错, 而此时 overlay 已被 clearRect 清空 → 画布空白 (数据模型没丢,
所以重进画线又能画出来)。

三道防线各有测试:
  * 顺序: 退出分支先重建坐标轴再清选中态 (静态断言);
  * 防御: 投影不可用时不擦画布, 只返回 false (行为镜像);
  * 自愈: 排期期间被合并的请求与失败帧都会补一帧, 且重试有上限 (行为镜像)。

运行:
    venv/Scripts/python.exe -u visual/test/test_draw_repaint_js.py
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
INDEX_HTML = _VISUAL_DIR / "static" / "index.html"


def _extract_fn(src: str, name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        raise AssertionError(f"index.html 中找不到 function {name}")
    start = src.index("{", m.end() - 1)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    raise AssertionError(f"function {name} 大括号不配对")


# 用真实 drawMapper/_renderDrawingsNow/redrawDrawings 源码 + 逐帧可控的假 chart/DOM:
# flushed=False 模拟 setOption(lazyUpdate) 已提交但坐标轴下一帧才就绪。
_HARNESS = r"""
const Drawings = require(process.argv[2]);
const STATE = {
  chart: null,
  klineData: { klines: [{ low: 9, high: 12.5 }, { low: 9.5, high: 12 }] },
  _gridRects: null,
  draw: { visible: true, autoLines: false, drafts: [], selectedId: null, suggest: null,
          draft: null, _labels: [], _raf: false, _rafAgain: false, _retry: 0,
          drawings: [{ id: 'd1' }, { id: 'd2' }] },
};
const log = { cleared: 0, painted: [], frames: 0 };
let gridRect = { x: 110, y: 8, width: 370, height: 240 };
let clip = null;
let path = null;
const stack = [];
const layers = [];
const c2 = {
  save() { stack.push(clip); },
  beginPath() { path = null; },
  rect(x, y, w, h) { path = [x, y, w, h]; },
  clip() { clip = path; },
  restore() { clip = stack.pop(); },
};
let flushed = false;
const queue = [];
globalThis.requestAnimationFrame = (cb) => { queue.push(cb); return queue.length; };
function runFrames(n) {
  for (let i = 0; i < n; i++) {
    const cb = queue.shift();
    if (!cb) break;
    log.frames += 1;
    cb(0);
  }
}
function drawCtx() { return { n: STATE.klineData.klines.length, bars: STATE.klineData.klines }; }
function drawOverlayCtx() { log.cleared += 1; return c2; }
function paintLabels() { layers.push(['labels', clip]); }
function paintLegend() { layers.push(['legend', clip]); }
function refreshAutoLines() {}
function paintAutoLines() { layers.push(['auto', clip]); }
function paintSuggest() { layers.push(['suggest', clip]); }
function paintDraft() { layers.push(['draft', clip]); }
function paintHoverGhost() { layers.push(['hover', clip]); }
function paintTouchGuide() { layers.push(['touch', clip]); }
function positionDrawMenu() {}
function positionSuggestBox() {}
function positionPriceInput() {}
function paintTagLayer() { layers.push(['tags', clip]); }
function paintDrawing(c2, d) { log.painted.push(d.id); layers.push([d.id, clip]); }
STATE.chart = {
  getWidth: () => 600,
  getHeight: () => 400,
  getModel: () => ({ getComponent: () => ({ coordinateSystem: { getRect: () => gridRect } }) }),
  convertToPixel: (finder, coord) => {
    if (!flushed) return undefined;              // 坐标轴未 flush
    return [600 + coord[0], 330 - coord[1] * 10];
  },
};
const snap = () => ({
  cleared: log.cleared, painted: log.painted.slice(), frames: log.frames, queued: queue.length,
  layers: layers.splice(0), clip,
  raf: STATE.draw._raf, rafAgain: STATE.draw._rafAgain, retry: STATE.draw._retry,
});
const plan = JSON.parse(process.argv[1]);
const out = [];
for (const step of plan) {
  if (step.grid) gridRect = step.grid;
  if (step.draw) Object.assign(STATE.draw, step.draw);
  if (step.flush !== undefined) flushed = step.flush;
  if (step.visible !== undefined) STATE.draw.visible = step.visible;
  if (step.redraw) redrawDrawings();
  if (step.frames) runFrames(step.frames);
  out.push(snap());
}
process.stdout.write(JSON.stringify(out));
"""


class RectBorderTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 node 才能验证边框路径")
    def test_all_edges_leave_gaps_around_wicks_and_bodies(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        script = _extract_fn(src, "strokeRectAroundBars") + r"""
const assert = require('node:assert/strict');
const bars = [
  {low:20, high:80, open:30, close:60},
  {low:20, high:80, open:40, close:50},
  {low:20, high:80, open:45, close:45},
];
const layout = { getLayout: () => 12 };
function chartModel() { return { getSeriesByIndex: () => ({ getData: () => layout }) }; }
for (const spacing of [40, 28]) {
  const P = {x:i=>20+i*spacing, idxAt:x=>(x-20)/spacing, y:p=>100-p, grid:{left:0,right:180}};
  const left=P.x(0), mid=P.x(1), right=P.x(2);
  let from;
  const paths=[];
  const c2={beginPath(){}, moveTo(x,y){from=[x,y]}, lineTo(x,y){paths.push([...from,x,y])},
            stroke(){}, setLineDash(d){assert.deepEqual(d,[])}};
  const paint=(x,y,w,h)=>{
    paths.length=0;
    strokeRectAroundBars(c2,P,{bars,n:bars.length},{x,y,w,h},'red',2,[]);
  };
  paint(left,5,right-left,90);
  for(const x of [left,right]){
    assert.deepEqual(paths.filter(p=>p[0]===x && p[2]===x),[[x,5,x,15],[x,85,x,95]]);
  }
  paint(left,30,right-left,25); // 上边穿影线，下边穿实体（右端为一字线）
  for(const [y,halfGap] of [[30,6],[55,12]]){
    assert(paths.some(p=>p[1]===y && p[3]===y && p[2]===mid-halfGap));
    assert(paths.some(p=>p[1]===y && p[3]===y && p[0]===mid+halfGap));
    assert(!paths.some(p=>p[1]===y && p[3]===y && p[0]<mid && p[2]>mid));
  }
  paint(right+15,10,20,80); // 未来空白区边框连续
  assert.equal(paths.length,4);
}
"""
        subprocess.run(["node", "-e", script], check=True)


class PolyNumberPlacementTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 node 才能验证段号位置")
    def test_avoids_wick_body_and_previous_labels(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(src, name) for name in (
            "visitDrawingCandleBounds", "drawingLabelFits", "placePolyLabel",
        )) + r"""
const assert = require('node:assert/strict');
const bars = [{ high:80, low:50, open:64, close:55 }];
const P = { x: i => 60 + i * 30, idxAt: x => (x-60)/30, y: p => 100-p,
  grid: { left:0, right:140, top:0, bottom:100 } };
const ctx = { bars, n: bars.length };
const wick = [20,50,100,50], body = [29,50,109,50];
assert.equal(placePolyLabel(wick, 6, P, ctx, 2, []).y, 62);
assert.equal(placePolyLabel(body, 6, P, ctx, 12, []).y, 62);
assert.equal(placePolyLabel(body, 6, P, ctx, 2, []).y, 38);
const placed = placePolyLabel(body, 6, P, ctx, 12, []);
const next = placePolyLabel(body, 6, P, ctx, 12, [placed]);
assert(next && (next.right <= placed.left || next.left >= placed.right ||
  next.bottom <= placed.top || next.top >= placed.bottom));
assert.equal(placePolyLabel(body, 6, P, ctx, 12, [P.grid]), null);
assert.equal(placePolyLabel([50,50,59,50], 6, P, ctx, 12, []), null);
"""
        subprocess.run(["node", "-e", script], check=True)


@unittest.skipUnless(shutil.which("node"), "需要 node 才能验证折线提示")
class PolyExtremePreviewTest(unittest.TestCase):
    def test_draft_continuation_and_moved_handle(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(src, name) for name in (
            "activePolyExtreme", "polyContinuationEndpoint", "rebaseDrawingDraft",
        )) + r"""
const assert = require('node:assert/strict'), Drawings = require(process.argv[1]);
const bars = Array.from({length: 12}, (_, i) => ({
  date: '2026-10-01 10:' + String(i).padStart(2,'0'), high: 12, low: 8,
}));
bars[7].high = 14; bars[4].low = 7;
const context = () => ({bars, n:bars.length, dateMap: Drawings.buildDateIndexMap(bars, '1m'), historicalWindow:true});
const line = Drawings.createDrawing('poly', [9,13,11].map((price,i) =>
  Drawings.polyPointFromIdx(2 + i * 3.5, price, context())));
function getSelected() { return line; }
const pointer = {idx:6, price:10}, dr = { _hover:pointer, _pointer:pointer };
const STATE = {draw:dr};
const hint = () => {
  const h = activePolyExtreme(dr, context());
  return h && {idx:h.idx,price:h.price,kind:h.kind};
};
const high = {idx:7, price:14, kind:'high'}, low = {idx:4, price:7, kind:'low'};
assert.equal(hint(), null);
dr.draft = {tool:'poly', pts:[{idx:2, price:9}]};
assert.deepEqual(hint(), high);
dr.draft.pts.push({idx:5.9,price:8});
pointer.idx = 6.2;
assert.equal(hint(), null, 'freehand same-bar draft will be vertical after placement');
dr.draft.pts.pop();
pointer.idx = 11.25;
assert.deepEqual(hint(), high, 'right half of the last candle is available');
dr.draft.pts.push({idx:11.25,price:9});
pointer.idx = 6;
assert.deepEqual(hint(), high, 'right half is also valid as the previous point');
dr.draft.pts.pop();
pointer.idx = 11.5;
assert.equal(hint(), null, 'the first future slot has no preview');
pointer.idx = 6;
dr._hover = null;
assert.equal(hint(), null, 'frozen pointer must not leave a hint');
dr._hover = pointer;
dr.draft = {tool:'poly', drawingId:line.id, fromStart:true, pts:[]};
assert.deepEqual(hint(), high);
dr.draft.fromStart = false;
assert.deepEqual(hint(), low);
dr.draft.pts.push(Drawings.polyPointFromIdx(11.25, 9, context()));
assert.equal(hint(), null, 'an undated fractional forecast anchor stays in the future');
dr.draft.pts.pop();
dr.draft.pts.push(line.points[0]);
assert.deepEqual(hint(), high);
bars.unshift({...bars[0], date:'2026-10-01 09:59'});
rebaseDrawingDraft(1);
assert.deepEqual(hint(), {...high,idx:8}, 'prepend reprojects both the pointer and the dated anchor');
dr.draft = null;
dr.drag = {id:line.id, ptIdx:1};
assert.equal(hint(), null);
dr.drag.moved = true;
assert.deepEqual(hint(), {...high,idx:8});
line.points[1].p = 10;
assert.equal(hint(), null, 'no turning point');
line.points[1].p = 8;
assert.deepEqual(hint(), {...low,idx:5});
line.points[0].t = '2026-09-30 14:59';
assert.equal(hint(), null, 'unloaded neighbor');
"""
        subprocess.run(["node", "-e", script, str(_VISUAL_DIR / "static/js/drawings.js")], check=True)

    def test_price_label_and_leader_avoid_obstacles(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(src, name) for name in (
            "visitDrawingCandleBounds", "drawingLabelFits", "placePolyExtreme",
        )) + r"""
const assert = require('node:assert/strict'), Drawings = require(process.argv[1]);
const P = {x:i=>20+20*i, idxAt:x=>(x-20)/20, y:p=>160-p, grid:{left:0,right:160,top:0,bottom:160}};
const bars = Array.from({length:7}, ()=>({high:100,low:50,open:90,close:60}));
const ctx = {bars,n:bars.length};
const at = (kind, occupied=[], neighbors=[]) => placePolyExtreme({
  idx:3,price:bars[3][kind],kind,point:{idx:3,price:140},neighbors,
},44,P,ctx,12,occupied);
assert.deepEqual(at('high'),{x:80,y:45});
assert.deepEqual(at('low'),{x:80,y:125});
const clear = at('high',[],[{idx:2.2,price:70}]);
assert.ok(clear && clear.x>80, 'shift out of the active segment');
const touch = at('high', [
  {left:5,right:155,top:-7,bottom:21}, {left:66,right:94,top:46,bottom:74}
]);
assert.ok(touch && touch.y-8>=21 && touch.lead[1]<46, 'fits between touch readout and circle');
bars[2].high = 145;
const shift = at('high');
assert.ok(shift.x>80 && shift.lead[0]===80 && shift.lead[2]===80);
assert.equal(at('high',[{left:79,right:81,top:0,bottom:55}]),null,'blocked leader');
assert.equal(at('low',[P.grid]),null);
bars[3].high = 146;
const beside = at('high');
assert.ok(beside.lead && beside.y >= 8 && beside.y < P.y(146), 'side label near top stays in grid');
assert.equal(at('high',[P.grid]),null);
bars[3].high = 158;
assert.equal(at('high'),null,'never clip at top');
bars[3].low = -1;
assert.equal(at('low'),null,'offscreen candle tip');
"""
        subprocess.run(["node", "-e", script, str(_VISUAL_DIR / "static/js/drawings.js")], check=True)


class DrillRectTitleTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 node 才能验证矩形标题避让")
    def test_title_avoids_candles_and_zhongshu(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        script = "\n".join(_extract_fn(src, name) for name in (
            "visitDrawingCandleBounds", "drawingLabelFits", "findDrillRectTitleSlot",
            "placeDrillRectTitle", "paintDrillRectTitles",
        )) + r"""
const assert = require('node:assert/strict');
const P = { x: i => 20 + i * 20, idxAt: x => (x - 20) / 20, y: price => 120 - price,
  grid: { left: 0, right: 180, top: 0, bottom: 120 } };
const candle = { high: 80, low: 40, open: 65, close: 50 };
const bars = [{ ...candle, high: 112 }, ...Array(7).fill(candle)];
const ctx = { bars, n: bars.length };
const drawingCandleWidth = () => 12;
const C = () => ({ bg: 'white', text: 'black' });
const labels = [];
const c2 = { save() {}, restore() {}, strokeText() {}, measureText: () => ({ width: 44 }),
  fillText: (text, x, y) => labels.push({ text, x, y }) };

const title = '日K 第 3 段';
const topRect = { x: 14, y: 30, w: 128, h: 45 };
const placed = placeDrillRectTitle(topRect, { w: 48, h: 16 }, P, ctx, 12, []);
assert(placed.bottom < topRect.y && placed.left > P.x(0), 'first candle wick moves the title sideways');
assert.equal(placeDrillRectTitle({ ...topRect, x: -140 }, { w: 48, h: 16 }, P, ctx, 12, []), null);

const fullHeightRect = { x: 12, y: 0, w: 150, h: 120 };
const region = { left: 0, right: 7, high: 120, low: 94 };
const hoverBoxes = [];
paintDrillRectTitles(c2, [{ rect: fullHeightRect, title }], P, ctx, [region], hoverBoxes);
assert.deepEqual(labels.map(label => label.text), [title]);
assert(hoverBoxes[0].top > P.y(region.low) && hoverBoxes[0].bottom <= P.grid.bottom,
  'the title moves to the lower edge when the upper edge overlaps a zhongshu');
labels.length = 0;
paintDrillRectTitles(c2, [{ rect: fullHeightRect, title }], P, ctx, [{ ...region, low: 0 }], []);
assert.deepEqual(labels, [], 'skip the title when every position intersects the zhongshu');

const upperRegion = { ...region, low: 102 };
const lowerRegion = { ...region, high: 26, low: 0 };
const middleBoxes = [];
paintDrillRectTitles(c2, [{ rect: { x: 0, y: 0, w: 180, h: 120 }, title }],
  P, ctx, [upperRegion, lowerRegion], middleBoxes);
assert.deepEqual(labels.map(label => label.text), [title]);
assert(middleBoxes[0].top >= P.y(upperRegion.low) + 2
  && middleBoxes[0].bottom <= P.y(lowerRegion.high) - 2, 'find space inside when both edges are blocked');

const wide = { ...P, x: i => i * 20, idxAt: x => x / 20, grid: { ...P.grid, right: 520 } };
const wideBars = Array.from({ length: 27 }, (_, i) => [2, 13, 24].includes(i)
  ? { ...candle, high: 108, low: 12 } : candle);
const wideCtx = { bars: wideBars, n: wideBars.length };
const wideRect = { x: 10, y: 34, w: 500, h: 52 };
const betweenWicks = placeDrillRectTitle(wideRect, { w: 60, h: 16 }, wide, wideCtx, 8, []);
assert(betweenWicks.bottom < wideRect.y && betweenWicks.left > wide.x(2)
  && betweenWicks.right < wide.x(13), 'search along a frame edge when wicks block every usual column');
assert(drawingLabelFits(betweenWicks, wide, wideCtx, 8, []));

const frame = { rect: wideRect, title };
c2.measureText = text => ({ width: text.length * 8 });
for (const text of [title, '日K 第 10 段', '原日K 第 10 段不存在', title]) {
  frame.title = text;
  const boxes = [];
  paintDrillRectTitles(c2, [frame], wide, wideCtx, [], boxes);
  assert.equal(boxes.length, 1);
  assert.equal(labels.at(-1).text, text);
  assert.equal(boxes[0].right - boxes[0].left, text.length * 8 + 4, 'remeasure the current title on each repaint');
  assert(drawingLabelFits(boxes[0], wide, wideCtx, 12, []));
}
"""
        subprocess.run(["node", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能验证密集分钟图的标题布局")
    def test_dense_title_search_reads_each_obstacle_once(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        script = _extract_fn(src, "findDrillRectTitleSlot") + r"""
const assert = require('node:assert/strict');
const screen = { left: 0.5, right: 1200.5, top: 0.25, bottom: 600.25 };
const size = { w: 72, h: 16 };
const width = screen.right - screen.left;
const count = 12000;
let reads = 0;
const blockers = Array.from({ length: count }, (_, i) => ({
  left: screen.left + width * i / count - 1,
  right: screen.left + width * i / count + 1,
  top: screen.top,
  get bottom() { reads++; return screen.bottom - (i % 50) / 10; },
}));
assert.equal(findDrillRectTitleSlot(screen, size, blockers), null);
assert.equal(reads, count, 'each blocker registers one rectangle even when no position fits');

// A fractional origin and a blocker touching the title edge still permit a title.
const hole = { left: 300.5, right: 372.5, top: 260.25, bottom: 276.25 };
assert.deepEqual(findDrillRectTitleSlot(screen, size, [
  { ...screen, bottom: hole.top }, { ...screen, top: hole.bottom },
  { ...screen, right: hole.left }, { ...screen, left: hole.right },
]), hole);
"""
        subprocess.run(["node", "-e", script], check=True)


class DrawRepaintStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def test_exit_repaints_after_chart_rebuild(self):
        body = _extract_fn(self.src, "toggleDrawMode")
        branch = body[body.index("} else {"):]
        rebuild = branch.index("updateChart(false)")
        clear_sel = branch.index("selectDrawing(null)")
        self.assertLess(rebuild, clear_sel,
                        "退出画线须先重建坐标轴再清选中态: lazyUpdate 提交后坐标轴下一帧才就绪")
        self.assertRegex(branch[clear_sel:], r"selectDrawing\(null\);\s*return;",
                         "退出分支须提前返回, 否则末尾还会再重建一次图表")

    def test_projection_computed_before_clear(self):
        body = _extract_fn(self.src, "_renderDrawingsNow")
        self.assertLess(body.index("drawMapper()"), body.index("drawOverlayCtx()"),
                        "投影必须先于清屏算好, 否则坐标轴未就绪时会把上一帧画线擦成空白")
        self.assertIn("if (paint && !P) return false;", body)
        # 面板名/图例仍须早于可见性早退 (既有回归, 别改回去)
        gate = body.index("!STATE.draw.visible")
        self.assertLess(body.index("paintLabels"), gate)
        self.assertLess(body.index("paintLegend"), gate)

    def test_redraw_requeues_and_bounds_retries(self):
        body = _extract_fn(self.src, "redrawDrawings")
        self.assertIn("dr._rafAgain = true", body, "排期期间的请求不能被吞掉")
        self.assertIn("done === false", body)
        self.assertIn("dr._retry < 3", body, "补绘须有上限, 否则图表不可用时空转")
        self.assertIn("dr._retry = 0", body, "画出后重试计数须清零")

    def test_mapper_returns_null_when_axis_not_ready(self):
        body = _extract_fn(self.src, "drawMapper")
        self.assertIn("if (!pLast", body, "convertToPixel 可能返回 undefined")
        self.assertIn("if (!yMap) return null;", body, "价格投影取不到就别硬算")
        # 价格投影本身 (0/1 探针的退化与对数轴分支) 在 priceYMapper 里
        pmap = _extract_fn(self.src, "priceYMapper")
        self.assertIn("if (!p0 || !p1", pmap, "convertToPixel 可能返回 undefined")
        self.assertIn("p0[1] === p1[1]", pmap, "两点重合会让投影除零")
        self.assertIn("if (!a || !b", pmap, "对数轴分支同样要守卫")
        self.assertIn("Math.log", pmap, "对数轴要按对数插值, 且不能拿 price=0 当探针")
        for fn in ("drawPointer", "positionDrawMenu", "positionSuggestBox"):
            self.assertRegex(_extract_fn(self.src, fn), r"drawMapper\(\);\s*\n\s*if \(!P\) return",
                             f"{fn} 未处理 drawMapper 的 null")

    def test_state_flags_declared(self):
        draw = self.src[self.src.index("draw: {"):]
        draw = draw[:draw.index("\n  },")]
        for flag in ("_rafAgain: false", "_retry: 0"):
            self.assertIn(flag, draw, flag)


class AxisProjectionTest(unittest.TestCase):
    """价格→像素投影: 线性轴沿用 0/1 探针, 对数轴必须换探针。

    回归: 对数轴下 convertToPixel(price=0) 返回 [x, null] (log 0 无定义), 旧实现据此
    判定"投影未就绪" → 标签退回固定位置、画线层干脆不重绘。
    """

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def _run(self, log_scale, *, flat=False, period="1d"):
        # 分时始终是线性轴，切换周期时保留用户对 K 线的对数轴偏好。
        axis_is_log = log_scale and period != "intraday"
        state = {"logScale": log_scale, "period": period}
        bars = [{"low": 10, "high": 100}]
        if flat:
            bars.append({"low": 11, "high": 11, "open": 11, "close": 11})
        script = (
            _extract_fn(self.src, "chartModel") + "\n"
            + _extract_fn(self.src, "priceYMapper") + "\n"
            + "const LO = 10, HI = 100;   // 价格轴上下限\n"
            + f"const BARS = {json.dumps(bars)};\n"
            + f"const STATE = {json.dumps(state)};\n"
            + "const calls = [];\n"
            + "STATE.chart = { getModel: () => ({}), convertToPixel: (finder, coord) => {\n"
            + "  calls.push(coord[1]);\n"
            + f"  if ({json.dumps(axis_is_log)}) {{\n"
            + "    if (coord[1] === 0) return [600, null];          // 对数轴上 price=0 非法\n"
            + "    const t = (Math.log(coord[1]) - Math.log(LO)) / (Math.log(HI) - Math.log(LO));\n"
            + "    return [600, 200 - 100 * t];                     // 10→200, 100→100\n"
            + "  }\n"
            + "  return [600, 200 - 100 * (coord[1] - LO) / (HI - LO)];\n"   # 线性轴的假刻度
            + "}};\n"
            + "const m = priceYMapper(BARS);\n"
            + "process.stdout.write(JSON.stringify({ null: m === null, calls,\n"
            + "  y10: m && +m.yOf(LO).toFixed(3), y100: m && +m.yOf(HI).toFixed(3),\n"
            + "  yMid: m && +m.yOf(Math.sqrt(LO * HI)).toFixed(3),\n"
            + "  back: m && +m.priceAt(150).toFixed(3) }));"
        )
        proc = subprocess.run(["node", "-e", script], capture_output=True, check=True)
        return json.loads(proc.stdout.decode("utf-8"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_linear_axis_uses_value_probe(self):
        out = self._run(log_scale=False)
        self.assertFalse(out["null"])
        self.assertEqual(out["calls"], [0, 1], "线性轴仍用 0/1 两点探针")
        self.assertAlmostEqual(out["y10"], 200, places=3, msg="线性刻度下 10 就在原处")
        self.assertAlmostEqual(out["y100"], 100, places=3)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_log_axis_projects_without_price_zero(self):
        out = self._run(log_scale=True)
        self.assertFalse(out["null"], "对数轴也必须能给出投影")
        self.assertNotIn(0, out["calls"], "对数轴不得拿 price=0 当探针")
        self.assertEqual(out["calls"], [10, 100], "改用末根 low/high 探针")
        self.assertAlmostEqual(out["y10"], 200, places=3)
        self.assertAlmostEqual(out["y100"], 100, places=3)
        self.assertAlmostEqual(out["yMid"], 150, places=3, msg="对数轴按对数插值 (几何中点居中)")
        self.assertAlmostEqual(out["back"], 31.623, places=3,
                               msg="priceAt 是 yOf 的逆: y=中点 → 几何平均价")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_log_axis_with_flat_final_candle(self):
        out = self._run(log_scale=True, flat=True)
        self.assertFalse(out["null"], "末根一字板时仍应重投影画线")
        self.assertTrue(all(price > 0 for price in out["calls"]))
        self.assertAlmostEqual(out["yMid"], 150, places=3)
        self.assertAlmostEqual(out["back"], 31.623, places=3)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_intraday_remains_linear_with_log_kline_preference(self):
        out = self._run(log_scale=True, period="intraday")
        self.assertFalse(out["null"])
        self.assertEqual(out["calls"], [0, 1])
        self.assertAlmostEqual(out["back"], 55, places=3, msg="线性轴的中点应为算术平均价")


class DrawRepaintBehaviorTest(unittest.TestCase):
    """逐帧驱动真实源码: 坐标轴先不可用再就绪, 断言画布不被擦白且最终补绘。"""

    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def _run(self, plan):
        script = (
            _extract_fn(self.src, "chartModel") + "\n"
            + _extract_fn(self.src, "priceYMapper") + "\n"
            + _extract_fn(self.src, "drawMapper") + "\n"
            + _extract_fn(self.src, "syncVerticalLines") + "\n"
            + _extract_fn(self.src, "_renderDrawingsNow") + "\n"
            + _extract_fn(self.src, "redrawDrawings") + "\n"
            + _HARNESS
        )
        proc = subprocess.run(
            ["node", "-e", script, json.dumps(plan), str(_VISUAL_DIR / "static/js/drawings.js")],
            capture_output=True, check=True,
        )
        return json.loads(proc.stdout.decode("utf-8"))

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_drawings_use_current_main_grid_clip_each_frame(self):
        after_resize = {"x": 80, "y": 12, "width": 260, "height": 180}
        out = self._run([
            {"flush": True, "redraw": True, "frames": 1,
             "draw": {"autoLines": True, "suggest": {}, "draft": {}, "_touchPreview": {}}},
            {"grid": after_resize, "redraw": True, "frames": 1, "draw": {"draft": None}},
        ])
        for frame, rect, preview in zip(out, ([110, 8, 370, 240], [80, 12, 260, 180]), ("draft", "hover")):
            self.assertEqual(frame["layers"], [
                ["labels", None], ["legend", None],
                *[[name, rect] for name in ("auto", "d1", "d2", "suggest", preview, "tags", "touch")],
            ])
            self.assertIsNone(frame["clip"], "裁剪状态须在下一帧清屏前恢复")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_axis_not_ready_keeps_previous_frame_then_repaints(self):
        # 第 1 帧: setOption(lazyUpdate) 已提交但坐标轴未就绪 → 不清屏, 自动补一帧
        # 第 2 帧: 坐标轴就绪 → 正常画出
        out = self._run([
            {"flush": False, "redraw": True, "frames": 1},
            {"flush": True, "frames": 1},
        ])
        self.assertEqual(out[0]["painted"], [], "投影不可用不应画 (也不应擦)")
        self.assertEqual(out[0]["cleared"], 0, "投影不可用时清屏会把上一帧画线擦成空白")
        self.assertEqual(out[0]["queued"], 1, "失败帧须再排一帧补绘")
        self.assertEqual(out[0]["retry"], 1)
        self.assertEqual(out[1]["painted"], ["d1", "d2"], "坐标轴就绪后画线须全部回来")
        self.assertEqual(out[1]["cleared"], 1)
        self.assertEqual(out[1]["queued"], 0)
        self.assertEqual(out[1]["retry"], 0, "画出后重试计数清零")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_request_during_pending_frame_is_not_swallowed(self):
        # 排期期间的追加请求 (如 setOption 之后 updateChart 里的那次) 不能被合并丢掉
        out = self._run([
            {"flush": True, "redraw": True, "frames": 1},   # 第 1 帧正常画出
            {"redraw": True},                                # 排一帧
            {"redraw": True},                                # 排期期间的追加请求 → 合并标记
            {"redraw": True, "frames": 1},                   # 又一追加 + 执行本帧 → 画出并补一帧
            {"frames": 1},                                   # 补帧执行
        ])
        self.assertEqual(out[2]["queued"], 1, "同一时刻只排一帧")
        self.assertEqual(out[2]["rafAgain"], True, "排期期间的请求须被记住")
        self.assertEqual(out[3]["rafAgain"], False, "执行后标记复位")
        self.assertEqual(out[3]["retry"], 0, "合并请求不该消耗补绘预算")
        self.assertEqual(out[3]["queued"], 1, "合并期间收到的请求须补一帧")
        self.assertEqual(out[4]["frames"], 3)
        self.assertEqual(out[4]["queued"], 0)
        self.assertEqual(out[4]["painted"], ["d1", "d2"] * 3, "三次都完整画出")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_live_patch_repaints_legend_and_drawings_once(self):
        script = "\n".join(_extract_fn(self.src, fn) for fn in (
            "requestBarPatchDraw", "patchLastBarOnChart", "redrawDrawings",
        )) + r"""
const assert = require('node:assert/strict');
const ANNUAL_MA_PERIOD = 250, ANNUAL_MA_NAME = 'MA250';
const queue = [];
const requestAnimationFrame = callback => queue.push(callback);
const klines = [{ date: '2026-12-02', close: 13 }];
const STATE = {
  symbol: '600000.SH', period: '1d', adjust: 'forward', maPeriods: [5, 10, 20],
  klineData: { symbol: '600000.SH', period: '1d', klines },
  _drawnKlineWindow: { key: 'chart', dates: [klines[0].date] },
};
const chartWindowKey = () => 'chart';
const isElderPeriod = () => true;
const noop = () => {};
const C = noop, layoutPriceTagSlots = noop, buildKlineMarkLines = noop;
const buildGapMarkArea = noop, buildFutureZoneMarkArea = noop, mergeFutureZone = noop;
const buildVolPoint = noop, patchIndicatorLastPoints = noop;
const buildOhlcPoint = bar => bar.close;
const effectiveMaBoll = () => ({ ma: [], annualMa: STATE.annualMa ? [12.125] : null });
const buildKlineSignalMarks = () => [];
let painted = 0;
function _renderDrawingsNow() { painted++; }

for (const [annual, drawings] of [
  [true, [{ type: 'rect' }]], [true, []], [false, [{ type: 'poly' }]],
  [false, [{ type: 'hline' }]], [false, []],
]) {
  painted = 0;
  STATE.annualMa = annual;
  STATE.draw = { visible: true, drawings, _retry: 0 };
  const series = [{ name: 'K线', data: [12] }];
  if (annual) series.push({ name: ANNUAL_MA_NAME, data: [12] });
  STATE.chart = {
    getOption: () => ({ series }),
    setOption: patch => patch.series.forEach(s => Object.assign(series.find(old => old.name === s.name), s)),
  };
  requestBarPatchDraw();
  requestBarPatchDraw();
  for (let i = 0; queue.length && i < 4; i++) queue.shift()();
  assert.equal(queue.length, 0);
  assert.equal(painted, 1, JSON.stringify({ annual, drawings }));
  assert.equal(series[0].data[0], 13);
  if (annual) assert.equal(series[1].data[0], 12.125);
}
"""
        subprocess.run(["node", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_retries_are_bounded(self):
        out = self._run([{"flush": False, "redraw": True, "frames": 20}])
        self.assertEqual(out[0]["frames"], 4, "首次 + 3 次补绘后停止, 不空转")
        self.assertEqual(out[0]["queued"], 0)
        self.assertEqual(out[0]["cleared"], 0, "全程未就绪: 画布始终保留上一帧")
        self.assertEqual(out[0]["painted"], [])

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_hidden_drawings_still_clear_overlay(self):
        # 👁 隐藏画线: overlay 仍要清掉 (面板名/图例照画), 但画线本身不画 —— 也不能被
        # 投影守卫拦住 (visible=false 时根本不求投影, 所以即使坐标轴未就绪也要清屏)
        out = self._run([
            {"flush": True, "visible": True, "redraw": True, "frames": 1},
            {"visible": False, "redraw": True, "frames": 1},
        ])
        self.assertEqual(out[0]["painted"], ["d1", "d2"])
        self.assertEqual(out[1]["painted"], ["d1", "d2"], "隐藏后不得再画新的一笔")
        self.assertEqual(out[1]["cleared"], 2, "隐藏后仍要清一次 overlay")
        self.assertEqual(out[1]["queued"], 0, "隐藏分支不该再排补帧")
        # 隐藏 + 坐标轴未就绪: 同样要清屏 (不被投影守卫拦), 且不空转补帧
        out2 = self._run([{"visible": False, "flush": False, "redraw": True, "frames": 3}])
        self.assertEqual(out2[0]["cleared"], 1, "隐藏时坐标轴未就绪也要清屏")
        self.assertEqual(out2[0]["frames"], 1)
        self.assertEqual(out2[0]["painted"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
