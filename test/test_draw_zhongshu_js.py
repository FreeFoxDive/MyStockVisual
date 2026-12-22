"""中枢提示使用真实 ECharts 命中几何，矩形类型走现有编辑和撤销流程。"""

import unittest

from js_test_util import run_node
from test_draw_repaint_js import INDEX_HTML, _extract_fn


class DrawZhongshuTest(unittest.TestCase):
    def test_hover_reacts_to_y_within_the_same_candle_column(self):
        source = INDEX_HTML.read_text(encoding="utf-8")
        functions = (
            "chartModel", "priceYMapper", "drawMapper", "drawSupported", "drawCtx", "drawPointer",
            "chartCoversDrawingPoint", "zhongshuAtPointer", "suggestionGeom", "refreshZhongshuTooltip",
            "clearZhongshuTooltip", "scrollZhongshuTooltip",
        )
        script = "\n".join(_extract_fn(source, name) for name in functions) + r"""
const assert = require('node:assert/strict');
const echarts = require(process.argv[1]);
const Drawings = require(process.argv[2]);
const tip = {hidden: true, style: {}, dataset: {}, offsetWidth: 140, offsetHeight: 60};
const prices = {};
const list = {scrollTop: 0, scrollHeight: 50, clientHeight: 50};
const hint = {hidden: true, get offsetHeight() { return this.hidden ? 0 : 18; }};
const elements = {'draw-zhongshu-tip': tip, 'draw-zhongshu-prices': prices,
  'draw-zhongshu-list': list, 'draw-zhongshu-scroll-hint': hint};
var document = {createElement: () => null, getElementById: id => elements[id]};
const fmtPrice3 = price => price.toFixed(3);
const chart = echarts.init(null, null, {renderer:'svg', ssr:true, width:600, height:400});
const bars = [1,2,3,4,5].map(i => ({date:`2026-01-0${i}`, open:11, close:14, low:9, high:18}));
chart.setOption({animation:false, tooltip:{trigger:'axis', axisPointer:{type:'cross'}},
  xAxis:{type:'category', data:bars.map(b => b.date)}, yAxis:{min:0,max:30},
  series:[{type:'candlestick', data:bars.map(b => [b.open,b.close,b.low,b.high])},
    {type:'line', data:bars.map(() => 22), symbol:'none', silent:true}]});
const STATE = {chart, klineData:{klines:bars}, period:'1d', symbol:'TEST',
  draw:{drawings:[], _loadedKey:'TEST:1d', enabled:true, tool:'rect', visible:true}};
const dr = STATE.draw;
const ctx = drawCtx(), P = drawMapper();
const point = (i, p) => Drawings.pointFromIdx(i, p, ctx.dateMap, ctx.n);
const rect = Drawings.createDrawing('rect', [point(0,7), point(4,26)]);
const poly = Drawings.createDrawing('poly', [point(0,23), point(4,30)]);
dr.drawings = [rect, poly];
function move(x,y) {
  dr._zhongshuPointer = {offsetX:x, offsetY:y};
  refreshZhongshuTooltip();
  return !tip.hidden;
}
const x = P.x(2);
chart.dispatchAction({type:'updateAxisPointer', x, y:P.y(20), currTrigger:'mousemove'});
assert(move(x, P.y(20)), '同列空白处显示，十字线不拦截');
assert.equal(prices.textContent, '高点 26.000　低点 7.000');
// 折线的价格重叠不到一半，时间重叠覆盖整段。
assert.match(list.innerHTML, /折线 1.*第 1 段/);
assert(!move(x, P.y(12)), '实体覆盖');
assert(!move(x, P.y(17)), '影线覆盖');
assert(move(x + 10, P.y(17)), '影线旁仍是空白');
assert(!move(x, P.y(22)), '静默指标线覆盖');
assert(!move(P.x(1), P.y(24.75)), '手绘折线覆盖');
dr.selectedId = rect.id;
assert(!move(P.x(4)-3, P.y(26)+3), '中枢自身的选中手柄覆盖');
dr._hoverBoxes = [{left:x-10, right:x+10, top:P.y(20)-5, bottom:P.y(20)+5}];
assert(!move(x, P.y(20)), '已绘制的画线标签覆盖');
dr._hoverBoxes = [];
const ordinary = Drawings.createDrawing('rect', [point(1,18), point(3,21)], {rectKind:'normal'});
dr.drawings.push(ordinary);
assert(!move(x, P.y(20)), '其他矩形与中枢重叠');
dr.drawings.pop();
const trend = Drawings.createDrawing('trend', [point(1,19), point(3,19)]);
dr.drawings.push(trend);
dr.suggest = {forId:trend.id, points:[{i:1,p:21}, {i:3,p:21}]};
const [suggestX1, suggestY, suggestX2] = suggestionGeom(dr, P, ctx).c;
assert(!move((suggestX1 + suggestX2)/2, suggestY), '修正建议线覆盖');
assert(!move(suggestX1-5, suggestY), '修正建议手柄覆盖');
dr.suggest = null;
dr.drawings.pop();
assert(move(x, P.y(20)));
list.scrollHeight = 100;
assert(move(x, P.y(20)) && !hint.hidden, '长清单显示滚动提示');
let prevented = false, stopped = false;
assert(scrollZhongshuTooltip({deltaY:1, deltaMode:2,
  preventDefault(){prevented = true;}, stopPropagation(){stopped = true;}}));
assert.equal(list.scrollTop, 50);
assert(prevented && stopped, '滚动由中枢清单消费');
assert(move(x + 1, P.y(20)));
assert.equal(list.scrollTop, 50, '在同一中枢内移动仍保留滚动位置');
rect.rectKind = 'normal';
assert(!move(x, P.y(20)), '普通矩形无中枢提示');
rect.rectKind = 'zhongshu';
dr.drawings = [rect];
assert(move(x, P.y(20)));
assert.match(list.innerHTML, /包含线段：无/);
assert.equal(list.scrollTop, 0, '再次进入中枢时从头显示');
clearZhongshuTooltip();
assert(tip.hidden);
chart.dispose();
"""
        run_node(script, str(INDEX_HTML.parent / "vendor/echarts-5.5.0.min.js"),
                 str(INDEX_HTML.parent / "js/drawings.js"))

    def test_menu_click_updates_type_and_undo(self):
        source = INDEX_HTML.read_text(encoding="utf-8")
        functions = ("buildDrawMenu", "showDrawMenu", "lineMonitorAdjust", "getSelected", "toggleRectKind", "drawUndo",
                     "drillIntoPolySegment", "jumpToRectangleSource")
        script = "\n".join(_extract_fn(source, name) for name in functions) + r"""
const assert = require('node:assert/strict');
const Drawings = require(process.argv[1]);
const rect = Drawings.normalize({id:'legacy', type:'rect', points:[{p:20}, {p:30}]});
const dr = {drawings:[rect], selectedId:rect.id, undo:[], enabled:true};
const STATE = {draw:dr, period:'1d'};
const nodes = new Map();
function node() {
  return {style:{}, addEventListener(type, cb) { this[type] = cb; }, appendChild() {}};
}
const document = {createElement:node, querySelectorAll:() => [], getElementById(id) {
  if (!nodes.has(id)) nodes.set(id, node());
  return nodes.get(id);
}};
function positionDrawMenu() {}
function deleteBoxSelection() {}
function insertPolyPoint() {}
let saved, redraws = 0;
function scheduleSave() { saved = JSON.stringify(dr.drawings); }
function redrawDrawings() { redraws++; }
buildDrawMenu();
showDrawMenu();
const menu = document.getElementById('dm-rect-kind');
assert.equal(menu.style.display, '');
menu.click();
assert.equal(rect.rectKind, 'normal');
assert.equal(Drawings.normalize(JSON.parse(saved)[0]).rectKind, 'normal');
drawUndo();
assert.equal(rect.rectKind, 'zhongshu');
assert.equal(Drawings.normalize(JSON.parse(saved)[0]).rectKind, 'zhongshu');
assert.equal(redraws, 2);
dr.drawings = [{...rect, type:'poly'}];
showDrawMenu();
assert.equal(menu.style.display, 'none');
"""
        run_node(script, str(INDEX_HTML.parent / "js/drawings.js"))
