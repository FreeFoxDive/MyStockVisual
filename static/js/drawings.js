/**
 * 画线模式纯逻辑: 数据模型 / 坐标解析 / 命中测试 / 磁吸 / ZigZag 摆动点 /
 * 趋势线触点评分与修正建议 / 线性回归 / 斐波那契 / 线段裁剪 / 测量统计 / 锚点改值。
 * 无 DOM 依赖; Node 可测 (test/test_drawings_js.py)。
 *
 * 坐标约定: 画线锚点存 {t, p, off} —— t=K线日期字符串(过去锚点, 优先按日期粘附),
 * off=距最后一根bar的偏移(未来锚点 t=null; 亦作日期缺失时的兜底), p=价格。
 * 渲染时由宿主注入像素投影 P = {x(idx), y(price), idxAt(px), priceAt(py), W, H, grid}。
 */
(function (root, factory) {
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = factory();
  } else {
    root.Drawings = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var TYPES = ['trend', 'ray', 'hline', 'vline', 'poly', 'rect', 'channel',
               'fib', 'regression', 'arrow', 'text', 'position'];
  var FUTURE_BARS = 8;    // 画线模式下右侧预留的未来 bar 数
  var MAGNET_PX = 12;     // 磁吸半径 (像素)
  var HIT_PX = 8;         // 选中/命中半径 (像素)
  var HANDLE_R = 5;       // 端点手柄半径
  var PALETTE = ['#e6a23c', '#409eff', '#f56c6c', '#67c23a', '#b26bde'];
  var REG_SIGMA = 2;      // 回归通道上下轨 σ 倍数

  function uid() {
    return 'd' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }

  function newPolyNode(point) {
    return { ...point, nodeId: uid() };
  }

  function createDrawing(type, points, extra) {
    var d = {
      id: uid(),
      type: TYPES.indexOf(type) >= 0 ? type : 'trend',
      points: type === 'poly' ? points.map(newPolyNode) : points,
      style: { color: PALETTE[0], width: 1, dash: false },
      extendRight: false,
      createdAt: Date.now(),
    };
    if (extra) {
      for (var k in extra) if (extra[k] !== undefined) d[k] = extra[k];
    }
    return normalize(d);
  }

  /** 补全/修正字段; 服务器回载的数据也过一遍, 保证渲染端字段齐全。 */
  function normalize(d) {
    if (!d || typeof d !== 'object') return null;
    if (TYPES.indexOf(d.type) < 0) return null;
    if (!Array.isArray(d.points) || d.points.length < 1) return null;
    var pts = [];
    for (var i = 0; i < d.points.length; i++) {
      var p = d.points[i];
      if (!p || typeof p !== 'object' || typeof p.p !== 'number' || !isFinite(p.p)) return null;
      pts.push({
        t: (typeof p.t === 'string' && p.t) ? p.t : null,
        p: p.p,
        off: (typeof p.off === 'number' && isFinite(p.off)) ? p.off : 0,
      });
      if (d.type === 'poly') {
        pts[i].nodeId = (typeof p.nodeId === 'string' && p.nodeId) ? p.nodeId : 'legacy-' + i;
      }
      if (d.type === 'poly' && pts[i].t && typeof p.subBar === 'number' && p.subBar > 0 && p.subBar < 1) {
        pts[i].subBar = p.subBar;
      }
    }
    var st = d.style || {};
    var out = {
      id: typeof d.id === 'string' && d.id ? d.id : uid(),
      type: d.type,
      points: pts,
      style: {
        color: typeof st.color === 'string' && st.color ? st.color : PALETTE[0],
        width: (st.width === 2) ? 2 : 1,
        dash: !!st.dash,
      },
      extendRight: !!d.extendRight,
      text: (typeof d.text === 'string') ? d.text : undefined,
      dir: (d.dir === 'long' || d.dir === 'short') ? d.dir : undefined,
      createdAt: d.createdAt || Date.now(),
    };
    if (d.type === 'rect') {
      out.rectKind = d.rectKind === 'normal' ? 'normal' : 'zhongshu';
      if (d.coverBars === true) {
        out.coverBars = true;
        if (typeof d.sourceDrawingId === 'string' && d.sourceDrawingId) out.sourceDrawingId = d.sourceDrawingId;
        if (typeof d.sourceSegmentKey === 'string' && d.sourceSegmentKey) out.sourceSegmentKey = d.sourceSegmentKey;
        if (typeof d.chanSourceKey === 'string' && d.chanSourceKey) out.chanSourceKey = d.chanSourceKey;
      }
    }
    // 监控趋势线: name 供展示/推送, monitor={enabled, pct, dir} (仅趋势线类可监控)
    if (typeof d.name === 'string' && d.name.trim()) out.name = d.name.trim().slice(0, 50);
    if (d.monitor && typeof d.monitor === 'object') {
      var pct = parseFloat(d.monitor.pct);
      if (isFinite(pct) && pct >= 0.1 && pct <= 20) {
        out.monitor = { enabled: !!d.monitor.enabled, pct: pct };
        // dir 缺省由后端当跌破; 非法值丢掉
        if (d.monitor.dir === 'up' || d.monitor.dir === 'down') {
          out.monitor.dir = d.monitor.dir;
        }
        // 复权空间: 画线价格随图表复权方式变化, 监控须用同一口径取 K 线
        if (['forward', 'hfq', 'none'].indexOf(d.monitor.adjust) >= 0) {
          out.monitor.adjust = d.monitor.adjust;
        }
      }
    }
    return out;
  }

  /** 周/月K 的归属桶: 周 = 该周周一, 月 = YYYY-MM; 其余周期 null。
   *  各数据源周/月K的日期标签不同 (麦蕊周日 / AF 末个交易日), 锚点按桶匹配才能跨源。 */
  function periodBucket(date, period) {
    if (date == null) return null;
    var s = String(date).slice(0, 10);
    if (period === '1M') return s.slice(0, 7);
    if (period !== '1w') return null;
    var ms = Date.parse(s + 'T00:00:00Z');
    if (!isFinite(ms)) return null;
    var dow = new Date(ms).getUTCDay();
    return new Date(ms - ((dow + 6) % 7) * 86400000).toISOString().slice(0, 10);
  }

  /** klines → {map: {date: idx}, dates: [date...], bucket: {key: idx}|null, period} */
  function buildDateIndexMap(klines, period) {
    var map = {}, dates = [];
    var bucket = (period === '1w' || period === '1M') ? {} : null;
    for (var i = 0; i < klines.length; i++) {
      var t = klines[i].date;
      dates.push(t);
      if (map[t] === undefined) map[t] = i;
      if (bucket) {
        var key = periodBucket(t, period);
        if (key != null && bucket[key] === undefined) bucket[key] = i;
      }
    }
    return { map: map, dates: dates, bucket: bucket, period: period || null };
  }

  function datedIdx(pt, dateMap) {
    if (pt.t != null && dateMap.map[pt.t] !== undefined) return dateMap.map[pt.t];
    if (pt.t != null && dateMap.bucket) {
      return dateMap.bucket[periodBucket(pt.t, dateMap.period)];
    }
  }

  function resolveIdx(pt, dateMap, n) {
    return datedIdx(pt, dateMap) ?? (n - 1 + (pt.off || 0));
  }

  /** 屏幕位置 → 锚点: 过去锚点记日期(优先粘附), 未来锚点记 off。 */
  function pointFromIdx(idx, price, dateMap, n) {
    var i = Math.round(idx);
    var t = (i >= 0 && i <= n - 1) ? dateMap.dates[i] : null;
    return { t: t, p: price, off: i - (n - 1) };
  }

  /** 折线加点允许在两根 K 线之间。历史点相对左侧日期，未来点相对末根。 */
  function polyPointFromIdx(idx, price, ctx) {
    const last = ctx.n - 1;
    const base = Math.floor(idx);
    if (idx < 0 || idx > last) return { t: null, p: price, off: idx - last };
    const pt = pointFromIdx(base, price, ctx.dateMap, ctx.n);
    if (idx > base) pt.subBar = idx - base;
    return pt;
  }

  /** 活动折点附近的高低价只用于预览。反向画线时仍按活动点和相邻点的相对高低判断。 */
  function polyExtreme(bars, point, neighbors) {
    if (!bars?.length || !neighbors?.length || neighbors.length > 2) return null;
    // 与 pointFromIdx 的落点口径一致，最右一根的右半格仍属于当天。
    // 保留原始小数槽位，用于同价时按真实指针距离选最近的一根。
    const valid = pt => Number.isFinite(pt?.idx) && Number.isFinite(pt.price)
      && !!bars[Math.round(pt.idx)];
    if (!valid(point)) return null;
    let kind;
    for (const neighbor of neighbors) {
      if (!valid(neighbor) || neighbor.idx === point.idx || neighbor.price === point.price) return null;
      const side = point.price > neighbor.price ? 'high' : 'low';
      if (kind && kind !== side) return null; // 中间节点必须是两段共同的高点或低点。
      kind = side;
    }

    const center = Math.round(point.idx);
    const last = Math.min(bars.length - 1, center + 4);
    let best = null;
    for (let idx = Math.max(0, center - 4); idx <= last; idx++) {
      const price = bars[idx]?.[kind];
      if (!Number.isFinite(price) || price <= 0) return null;
      if (!best || (kind === 'high' ? price > best.price : price < best.price)
          || (price === best.price && Math.abs(idx - point.idx) < Math.abs(best.idx - point.idx))) {
        best = { idx, price, kind };
      }
    }
    return best;
  }

  function polySegmentNeedsLatestBar(d, index, ctx) {
    // 无日期的端点相对最新一根 K 线，未补齐右侧行情时不能确定实际位置。
    return !!ctx.hasMoreAfter && [d.points[index], d.points[index + 1]].some(pt => pt && !pt.t);
  }

  function polySegmentMidpoint(d, index, P, ctx) {
    const a = d.points[index], b = d.points[index + 1];
    if (!a || !b || polySegmentNeedsLatestBar(d, index, ctx)) return null;
    const ai = polyAnchorIdx(a, ctx), bi = polyAnchorIdx(b, ctx);
    if (!Number.isFinite(ai) || !Number.isFinite(bi) || (ai === bi && a.p === b.p)) return null;
    const idx = (ai + bi) / 2;
    // 浮点数已无法表示两个极近锚点之间的位置时，避免插入重合节点。
    if (ai !== bi && (idx === ai || idx === bi)) return null;
    const x = P.x(idx), y = (P.y(a.p) + P.y(b.p)) / 2;
    if (!pointInGrid(x, y, P.grid)) return null;
    const price = a.p === b.p ? a.p : P.priceAt(y);
    if (!Number.isFinite(price) || (ai === bi && (price === a.p || price === b.p))) return null;
    return polyPointFromIdx(idx, price, ctx);
  }

  // ── 几何工具 ──

  function pointSegDist(px, py, x1, y1, x2, y2) {
    var dx = x2 - x1, dy = y2 - y1;
    var len2 = dx * dx + dy * dy;
    var t = len2 > 0 ? ((px - x1) * dx + (py - y1) * dy) / len2 : 0;
    t = Math.max(0, Math.min(1, t));
    var qx = x1 + t * dx, qy = y1 + t * dy;
    return Math.hypot(px - qx, py - qy);
  }

  /** Liang-Barsky 线段裁剪到矩形，完全在外返回 null。requireLength 排除点接触。 */
  function clipSeg(x1, y1, x2, y2, r, requireLength = false) {
    var t0 = 0, t1 = 1, dx = x2 - x1, dy = y2 - y1;
    var enterEdge = -1, exitEdge = -1;
    var p = [-dx, dx, -dy, dy];
    var q = [x1 - r.left, r.right - x1, y1 - r.top, r.bottom - y1];
    for (var i = 0; i < 4; i++) {
      if (p[i] === 0) { if (q[i] < 0) return null; continue; }
      var t = q[i] / p[i];
      if (p[i] < 0) {
        if (t > t1) return null;
        if (t > t0) {
          t0 = t;
          enterEdge = i;
        }
      } else {
        if (t < t0) return null;
        if (t < t1) {
          t1 = t;
          exitEdge = i;
        }
      }
    }
    if (requireLength) {
      if (t0 === t1 || (dx === 0 && dy === 0)) return null;
      if (enterEdge >= 0 && exitEdge >= 0 && (enterEdge < 2) !== (exitEdge < 2)) {
        // 进出点位于相邻边时，角点接触可能因两轴的舍入误差产生极短交段。
        const xRoundoff = Number.EPSILON * Math.max(Math.abs(x1), Math.abs(x2)) / Math.abs(dx);
        const yRoundoff = Number.EPSILON * Math.max(Math.abs(y1), Math.abs(y2)) / Math.abs(dy);
        if (t1 - t0 <= xRoundoff + yRoundoff) return null;
      }
    }
    return [x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy];
  }

  /** 线段末端箭头两翼坐标 */
  function arrowHead(x1, y1, x2, y2, len) {
    var ang = Math.atan2(y2 - y1, x2 - x1);
    var a1 = ang + Math.PI * 0.85, a2 = ang - Math.PI * 0.85;
    return {
      lx: x2 + len * Math.cos(a1), ly: y2 + len * Math.sin(a1),
      rx: x2 + len * Math.cos(a2), ry: y2 + len * Math.sin(a2),
    };
  }

  // ── 数据域: 趋势线触点评分 ──

  /** 直线在 idx 处的价格 (数据域) */
  function lineValue(p1, p2, idx) {
    if (p2.i === p1.i) return p1.p;
    return p1.p + (p2.p - p1.p) * (idx - p1.i) / (p2.i - p1.i);
  }

  /**
   * ZigZag 摆动点 (高低价, 百分比阈值)。
   * 返回 [{i, p, kind:'H'|'L'}]; 尾部未确认极值不输出。
   */
  function zigzag(bars, opts) {
    var pct = (opts && opts.pct) || 0.02;
    var n = bars.length, out = [];
    if (n < 2) return out;
    var dir = 0, hi = bars[0].high, hiIdx = 0, lo = bars[0].low, loIdx = 0;
    for (var i = 1; i < n; i++) {
      var h = bars[i].high, l = bars[i].low;
      if (dir === 1) {
        if (h >= hi) { hi = h; hiIdx = i; }
        if (l <= hi * (1 - pct)) {
          out.push({ i: hiIdx, p: hi, kind: 'H' });
          dir = -1; lo = l; loIdx = i;
        }
      } else if (dir === -1) {
        if (l <= lo) { lo = l; loIdx = i; }
        if (h >= lo * (1 + pct)) {
          out.push({ i: loIdx, p: lo, kind: 'L' });
          dir = 1; hi = h; hiIdx = i;
        }
      } else {
        if (h >= hi) { hi = h; hiIdx = i; }
        if (l <= lo) { lo = l; loIdx = i; }
        if (hi >= lo * (1 + pct)) {
          if (hiIdx <= loIdx) {
            out.push({ i: hiIdx, p: hi, kind: 'H' });
            dir = -1; lo = l; loIdx = i;
          } else {
            out.push({ i: loIdx, p: lo, kind: 'L' });
            dir = 1; hi = h; hiIdx = i;
          }
        }
      }
    }
    return out;
  }

  /**
   * 给定两个锚点 (i,p) 与方向 kind('L'=支撑锚低点 / 'H'=压力锚高点'),
   * 统计第二锚点之后的触点数与破位数; 破位 >1 判无效, 返回 null。
   */
  function scoreLine(bars, kind, p1, p2, opts) {
    var tolPct = (opts && opts.tolPct) || 0.005;
    var n = bars.length, touches = 2, violations = 0;
    for (var i = p2.i + 1; i < n; i++) {
      var v = lineValue(p1, p2, i);
      var tol = tolPct * v;
      var extreme = kind === 'L' ? bars[i].low : bars[i].high;
      var close = bars[i].close;
      if (kind === 'L') {
        if (extreme >= v - tol && extreme <= v + tol * 2) touches++;
        if (close < v - tol * 2) violations++;
      } else {
        if (extreme <= v + tol && extreme >= v - tol * 2) touches++;
        if (close > v + tol * 2) violations++;
      }
      if (violations > 1) return null;
    }
    var span = n - 1 - p1.i;
    var steep = Math.abs(slopeOf(p1, p2) * span) / Math.max(1e-9, Math.abs(p1.p));
    var score = touches * 10 + span * 0.02 + (p2.i / n) * 5 - Math.min(10, steep * 20);
    return { touches: touches, violations: violations, score: score };
  }

  function slopeOf(p1, p2) {
    if (p2.i === p1.i) return 0;
    return (p2.p - p1.p) / (p2.i - p1.i);
  }

  /**
   * 自动建议线: 最近 window 根内, 各取触点最多的一条支撑(L-L)与压力(H-H)。
   * 返回 [{kind, points:[{i,p},{i,p}], touches, score}] (最多 2 条)。
   */
  function detectTrendlines(bars, opts) {
    opts = opts || {};
    var pct = opts.pct || 0.02, window = opts.window || 150, minTouches = opts.minTouches || 3;
    var n = bars.length;
    if (n < 20) return [];
    var pivots = zigzag(bars, { pct: pct }).filter(function (p) { return p.i >= n - window; });
    var best = {};
    ['L', 'H'].forEach(function (kind) {
      var pts = pivots.filter(function (p) { return p.kind === kind; });
      for (var a = 0; a < pts.length; a++) {
        for (var b = a + 1; b < pts.length; b++) {
          if (pts[b].i - pts[a].i < 5) continue;
          var r = scoreLine(bars, kind, pts[a], pts[b], opts);
          if (!r || r.touches < minTouches) continue;
          if (!best[kind] || r.score > best[kind].score) {
            best[kind] = {
              kind: kind,
              points: [{ i: pts[a].i, p: pts[a].p }, { i: pts[b].i, p: pts[b].p }],
              touches: r.touches, score: r.score,
            };
          }
        }
      }
    });
    var out = [];
    if (best.L) out.push(best.L);
    if (best.H) out.push(best.H);
    return out;
  }

  /**
   * 画线修正建议: 在原锚点 ±k 根内搜索更优锚点 (吸附到该 bar 的极值)。
   * 返回 {points:[{i,p},{i,p}], touches, score} | null (无更优)。
   */
  function optimizeTrendline(bars, d, ctx, opts) {
    opts = opts || {};
    var k = opts.k || 4;
    var n = bars.length;
    var i1 = Math.round(drawingAnchorIdx(d.points[0], ctx));
    var i2 = Math.round(drawingAnchorIdx(d.points[1], ctx));
    if (!(i2 - i1 >= 3)) return null;
    var kind = anchorKind(bars, i1, d.points[0].p) === 'low'
      && anchorKind(bars, i2, d.points[1].p) === 'low' ? 'L' : 'H';
    var orig = scoreLine(bars, kind, { i: i1, p: d.points[0].p }, { i: i2, p: d.points[1].p }, opts);
    if (!orig) return null;
    var best = null;
    for (var a = Math.max(0, i1 - k); a <= Math.min(n - 1, i1 + k); a++) {
      for (var b = Math.max(a + 3, i2 - k); b <= Math.min(n - 1, i2 + k); b++) {
        var pa = extremeOf(bars, a, kind), pb = extremeOf(bars, b, kind);
        var r = scoreLine(bars, kind, { i: a, p: pa }, { i: b, p: pb }, opts);
        if (!r) continue;
        if (!best || r.score > best.score) {
          best = { points: [{ i: a, p: pa }, { i: b, p: pb }], touches: r.touches, score: r.score };
        }
      }
    }
    if (!best || best.score <= orig.score + 1e-9) return null;
    return best;
  }

  function anchorKind(bars, i, price) {
    var bar = bars[i];
    if (!bar) return 'low';
    return Math.abs(price - bar.low) <= Math.abs(price - bar.high) ? 'low' : 'high';
  }

  function extremeOf(bars, i, kind) {
    var bar = bars[i];
    return kind === 'L' ? bar.low : bar.high;
  }

  // ── 斐波那契 / 回归 / 测量 / 盈亏比 ──

  /** 回撤位: 0% 在终点 p2, 100% 在起点 p1 */
  function fibLevels(p1, p2) {
    var rs = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
    return rs.map(function (r) {
      return { r: r, price: p2.p - (p2.p - p1.p) * r };
    });
  }

  /** 最小二乘拟合 closes[i1..i2]; 返回 {i1, i2, f(idx), sigma} | null */
  function regressionFit(bars, i1, i2) {
    var sx = 0, sy = 0, sxx = 0, sxy = 0, cnt = 0;
    for (var i = i1; i <= i2; i++) {
      var c = bars[i] ? bars[i].close : null;
      if (c == null || !isFinite(c)) continue;
      sx += i; sy += c; sxx += i * i; sxy += i * c; cnt++;
    }
    if (cnt < 2) return null;
    var xm = sx / cnt, ym = sy / cnt;
    var varx = sxx / cnt - xm * xm;
    if (Math.abs(varx) < 1e-12) return null;
    var slope = (sxy / cnt - xm * ym) / varx;
    var b0 = ym - slope * xm;
    var sse = 0;
    for (var j = i1; j <= i2; j++) {
      var cc = bars[j] ? bars[j].close : null;
      if (cc == null || !isFinite(cc)) continue;
      var res = cc - (slope * j + b0);
      sse += res * res;
    }
    var sigma = Math.sqrt(sse / cnt);
    return {
      i1: i1, i2: i2, sigma: sigma,
      f: function (idx) { return b0 + slope * idx; },
    };
  }

  /** 测量统计: bar 根数 / 自然日数 / 涨跌幅% / 价差 */
  function measureStats(dates, i1, i2, p1, p2) {
    var bars = Math.abs(i2 - i1);
    var d1 = dates[i1] ? String(dates[i1]).slice(0, 10) : null;
    var d2 = dates[i2] ? String(dates[i2]).slice(0, 10) : null;
    var days = 0;
    if (d1 && d2) {
      var t1 = Date.parse(d1), t2 = Date.parse(d2);
      if (!isNaN(t1) && !isNaN(t2)) days = Math.round((t2 - t1) / 86400000);
    }
    var pct = p1 ? (p2 - p1) / Math.abs(p1) * 100 : 0;
    return { bars: bars, days: days, pct: pct, dp: p2 - p1 };
  }

  // 柱面积取同色柱的绝对值，含两个端点。窗口只覆盖了部分线段时不能用部分和判背驰。
  function segmentMacdArea(segment, bars) {
    if (!segment.dir || !segment.start.loaded || !segment.end.loaded) return null;
    let area = 0;
    for (let i = segment.start.barIndex; i <= segment.end.barIndex; i++) {
      const hist = bars[i]?.macd_hist;
      if (!Number.isFinite(hist)) return null;
      area += Math.max(0, hist * segment.dir);
    }
    return area;
  }

  function polyPoint(pt, ctx) {
    const { dateMap, n } = ctx;
    const between = !!pt.subBar;
    const i = polyAnchorIdx(pt, ctx, true);
    if (i === undefined) {
      const estimate = unloadedDateIdx(pt.t, dateMap);
      // 窗口右侧的日期排在最后一根 K 线及其后的小数锚点之后。
      return { i: estimate > n - 1 ? n : estimate, p: pt.p, date: pt.t,
        subBar: pt.subBar, between, loaded: false };
    }
    const barIndex = Math.round(i);
    // 对已定位的折点，段序用小数位置，悬停和 MACD 共用最近的 K 线。
    const date = between || i <= n - 1 ? dateMap.dates[Math.floor(i)] : undefined;
    const inside = i >= 0 && (between ? i < n - 1 : i <= n - 1);
    return { i, p: pt.p, date, between, barIndex, loaded: inside && !!ctx.bars?.[barIndex] };
  }

  // 有日期的锚点可能因窗口滚动而缺失。按日期落到两根 bar 之间或窗口之外。
  function unloadedDateIdx(date, dateMap) {
    const key = periodBucket(date, dateMap.period) ?? date;
    let lo = 0;
    let hi = dateMap.dates.length;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      const barDate = dateMap.dates[mid];
      const barKey = periodBucket(barDate, dateMap.period) ?? barDate;
      if (barKey < key) lo = mid + 1;
      else hi = mid;
    }
    return lo === 0 ? -1 : lo - 0.5;
  }

  function comparePolyPoints(a, b) {
    // 同一行情缺口内的锚点共用估算位置，继续按日期和当日的小数偏移排序。
    return a.i - b.i || (a.date || '').localeCompare(b.date || '') || (a.subBar ?? 0) - (b.subBar ?? 0);
  }

  function zhongshuRegions(drawings, ctx) {
    const regions = [];
    for (const d of drawings) {
      if (d.type !== 'rect' || d.rectKind === 'normal' || d.points.length < 2) continue;
      const [a, b] = d.points;
      // 缺失的日期落在历史窗口边缘或两根 K 线之间，和绘制矩形时用同一坐标。
      const i = rectAnchorIdx(a, ctx), j = rectAnchorIdx(b, ctx);
      if (!Number.isFinite(i) || !Number.isFinite(j) || i === j || a.p === b.p) continue;
      regions.push({ id: d.id, left: Math.min(i, j), right: Math.max(i, j),
        low: Math.min(a.p, b.p), high: Math.max(a.p, b.p) });
    }
    return regions;
  }

  function polySegmentsInTimeOrder(d, ctx) {
    const points = d.points.map(pt => polyPoint(pt, ctx));
    return points.slice(1).map((point, index) => {
      const other = points[index];
      const order = comparePolyPoints(other, point);
      const [start, end] = order <= 0 ? [other, point] : [point, other];
      return { index, start, end, sameTime: order === 0 };
    }).sort((a, b) => comparePolyPoints(a.start, b.start)
      || comparePolyPoints(a.end, b.end) || a.index - b.index);
  }

  function overlapsMoreThanHalf(min, max, low, high) {
    const span = max - min;
    const overlap = Math.min(max, high) - Math.max(min, low);
    if (overlap === span) return span > 0;
    // 小数坐标相减时，避免舍入误差把恰好一半算成超过一半。
    const roundoff = Number.EPSILON * Math.max(Math.abs(min), Math.abs(max));
    return overlap - span / 2 > roundoff;
  }

  // 普通折线和缠论笔共用手动中枢的几何判定，坐标均为当前图表的柱位置及价格。
  function inZhongshu(x1, p1, x2, p2, {left, right, low, high}) {
    if (!(left < right && low < high) || x2 < left || x1 > right ||
        Math.max(p1, p2) < low || Math.min(p1, p2) > high) return false;
    if (!clipSeg(x1, p1, x2, p2, {left, right, top:low, bottom:high}, true)) return false;
    return overlapsMoreThanHalf(x1, x2, left, right)
      || overlapsMoreThanHalf(Math.min(p1, p2), Math.max(p1, p2), low, high);
  }

  function polySegments(d, ctx, regions) {
    return polySegmentsInTimeOrder(d, ctx).map(({ start, end, sameTime }, index) => {
      const delta = end.p - start.p;
      const dir = sameTime ? 0 : Math.sign(delta);
      // 有日期但未加载的端点只有估算位置，无法准确判断是否相交。
      const insideZhongshu =
        (start.loaded || !start.date) && (end.loaded || !end.date) &&
        regions.some(region => inZhongshu(start.i, start.p, end.i, end.p, region));
      return { number: index + 1, start, end, delta, dir, insideZhongshu };
    });
  }

  function zhongshuSegments(drawings, region, ctx) {
    return drawings.filter(d => d.type === 'poly').map((d, i) => ({
      number: i + 1,
      color: d.style.color,
      segments: polySegments(d, ctx, [region]).filter(s => s.insideZhongshu).map(s => s.number),
    })).filter(line => line.segments.length);
  }

  function segmentEndDif(segment, bars) {
    const dif = segment.end.loaded ? bars[segment.end.barIndex]?.macd_dif : null;
    return Number.isFinite(dif) ? dif : null;
  }

  function polySegmentStats(segment, references, bars) {
    segment.area ??= segmentMacdArea(segment, bars);
    segment.dif = segmentEndDif(segment, bars);
    const candidates = references[segment.dir]?.[segment.insideZhongshu ? 'all' : 'outside'];
    let lo = 0, hi = candidates?.length ?? 0;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (comparePolyPoints(candidates[mid].end, segment.start) <= 0) lo = mid + 1;
      else hi = mid;
    }
    const previous = candidates?.[lo - 1];
    if (previous) {
      segment.reference = previous.number;
      const newExtreme = (segment.end.p - previous.end.p) * segment.dir > 0;
      const base = previous.area ??= segmentMacdArea(previous, bars);
      if (base > 0 && segment.area !== null) {
        const shrink = (base - segment.area) / base;
        segment.divergence = newExtreme && shrink > 1e-12 ? shrink : 0;
      }
      segment.referenceDif = segmentEndDif(previous, bars);
      if (segment.dif !== null && segment.referenceDif !== null) {
        segment.difDivergence = newExtreme && (segment.dif - segment.referenceDif) * segment.dir < 0;
      }
    }
    segment.doubleDivergence = segment.divergence > 0 && segment.difDivergence === true;
    return segment;
  }

  function polyReferences(segments) {
    const ordered = segments.slice().sort((a, b) => comparePolyPoints(a.end, b.end)
      || comparePolyPoints(a.start, b.start));
    const references = { '1': { all: [], outside: [] }, '-1': { all: [], outside: [] } };
    for (const segment of ordered) {
      if (!segment.dir) continue;
      const candidates = references[segment.dir];
      candidates.all.push(segment);
      if (!segment.insideZhongshu) candidates.outside.push(segment);
    }
    return references;
  }

  function polySegmentsAt(d, idx, ctx, regions = []) {
    const segments = polySegments(d, ctx, regions);
    const references = polyReferences(segments);
    return segments.filter(s => idx >= (s.start.barIndex ?? s.start.i) && idx <= (s.end.barIndex ?? s.end.i))
      .map(s => polySegmentStats(s, references, ctx.bars));
  }

  function polyDivergenceAccents(d, ctx, segmentNumbers, regions = []) {
    const accents = new Map();
    if (d.points.length < 3) return accents;
    const segments = polySegments(d, ctx, regions);
    const references = polyReferences(segments);
    for (const number of segmentNumbers) {
      const segment = polySegmentStats(segments[number - 1], references, ctx.bars);
      const kind = segment.doubleDivergence ? 'double'
        : segment.divergence > 0 ? 'area'
        : segment.difDivergence ? 'dif' : null;
      if (kind) accents.set(number, { dir: segment.dir, kind });
    }
    return accents;
  }

  /** 多空仓位盒盈亏比: |目标-入场| / |入场-止损| */
  function rrOf(entry, target, stop) {
    var risk = Math.abs(entry - stop);
    return risk > 1e-9 ? Math.abs(target - entry) / risk : 0;
  }

  // ── 像素域: 几何投影 (渲染与命中共用) ──

  function segGeom(rp0, rp1, P, extend, arrow) {
    var x1 = P.x(rp0.idx), y1 = P.y(rp0.p);
    var x2 = P.x(rp1.idx), y2 = P.y(rp1.p);
    if (extend) {
      if (x2 !== x1) {
        var t = (P.grid.right - x1) / (x2 - x1);
        if (t > 1) { y2 = y1 + (y2 - y1) * t; x2 = P.grid.right; }
      } else {
        x2 = x1;
        y2 = y2 > y1 ? P.grid.bottom : P.grid.top;
      }
    }
    var raw1 = { x: P.x(rp0.idx), y: P.y(rp0.p) };
    var raw2 = { x: P.x(rp1.idx), y: P.y(rp1.p) };
    var clipped = clipSeg(x1, y1, x2, y2, P.grid);
    return {
      kind: 'seg', arrow: !!arrow,
      x1: x1, y1: y1, x2: x2, y2: y2,
      c: clipped, raw1: raw1, raw2: raw2,
    };
  }

  function polyAnchorIdx(pt, ctx, allowMissingRight = false) {
    if (pt.t == null) return resolveIdx(pt, ctx.dateMap, ctx.n);
    const i = datedIdx(pt, ctx.dateMap);
    if (i === undefined || !pt.subBar) return i;
    if (!allowMissingRight && i + 1 >= ctx.n) return undefined;
    return i + pt.subBar;
  }

  function polyDrillRange(a, b, ctx) {
    if (!a?.t || !b?.t) return null;
    const ai = polyAnchorIdx(a, ctx), bi = polyAnchorIdx(b, ctx);
    if (!Number.isFinite(ai) || !Number.isFinite(bi)) return null;
    return [Math.floor(Math.min(ai, bi)), Math.ceil(Math.max(ai, bi))];
  }

  function drawingAnchorIdx(pt, ctx) {
    // off 相对于最新行情保存，在截取的历史窗口里不能用于有日期的锚点。
    return ctx.historicalWindow ? polyAnchorIdx(pt, ctx) : resolveIdx(pt, ctx.dateMap, ctx.n);
  }

  function rectAnchorIdx(pt, ctx) {
    return polyAnchorIdx(pt, ctx) ?? unloadedDateIdx(pt.t, ctx.dateMap);
  }

  function polyGeom(d, P, ctx) {
    // 日期缺失时只知道锚点的先后，无法确定相隔多少根 bar。等补页取回端点再画这一段。
    const points = d.points.map(pt => {
      const i = polyAnchorIdx(pt, ctx);
      if (i === undefined) return null;
      const x = P.x(i), y = P.y(pt.p);
      return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null;
    });
    const segments = [];
    const segmentIndexes = [];
    // 只对上下边界按实际圆半径放宽；左右仍按时间窗口裁剪。
    // 即使只剩手柄的一小段圆弧，命中坐标仍是原圆心，不是线身与边框的交点。
    const { left, right, top, bottom } = P.grid;
    const handles = points.map((pt, i) => pt && (points[i - 1] || points[i + 1])
      && pt.x >= left && pt.x <= right && pt.y > top - HANDLE_R && pt.y < bottom + HANDLE_R
      ? pt : null);
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1], b = points[i];
      if (!a || !b) continue;
      const visible = clipSeg(a.x, a.y, b.x, b.y, P.grid);
      if (!visible) continue;
      segments.push(visible);
      segmentIndexes.push(i - 1);
    }
    // 画线保留原连接顺序，标号按整条折线的时间顺序，缩放或缺档时也沿用全局段号。
    const numbersByIndex = [];
    if (segmentIndexes.length) {
      polySegmentsInTimeOrder(d, ctx).forEach(({ index }, rank) => { numbersByIndex[index] = rank + 1; });
    }
    return { kind: 'poly', points, segments, segmentIndexes, segmentNumbers: segmentIndexes.map(i => numbersByIndex[i]), handles };
  }

  function pointInGrid(x, y, { left, right, top, bottom }) {
    return x >= left && x <= right && y >= top && y <= bottom;
  }

  function geom(d, P, ctx) {
    if (d.type === 'poly') return polyGeom(d, P, ctx);
    if (d.type === 'hline') {
      const price = d.points[0].p, y = P.y(price);
      return { kind: 'hline', y, price, raw: { x: P.grid.left + (P.grid.right - P.grid.left) * 0.7, y } };
    }
    const isRect = d.type === 'rect';
    if (isRect && ctx.historicalWindow) {
      const { dates } = ctx.dateMap;
      if (d.points.every(pt => pt.t && pt.t < dates[0])
          || d.points.every(pt => pt.t && pt.t > dates.at(-1))) return null;
    }
    var n = ctx.n;
    var rp = d.points.map(function (pt) {
      const idx = isRect ? rectAnchorIdx(pt, ctx) : drawingAnchorIdx(pt, ctx);
      return { idx, p: pt.p };
    });
    if (rp.some(pt => pt.idx === undefined)) return null;
    switch (d.type) {
      case 'trend': return segGeom(rp[0], rp[1], P, false, false);
      case 'ray': return segGeom(rp[0], rp[1], P, true, false);
      case 'arrow': return segGeom(rp[0], rp[1], P, false, true);
      case 'vline':
        return { kind: 'vline', x: P.x(rp[0].idx), raw: { x: P.x(rp[0].idx), y: P.grid.top + (P.grid.bottom - P.grid.top) * 0.3 } };
      case 'rect': {
        var xa = P.x(rp[0].idx), ya = P.y(rp[0].p);
        var xb = P.x(rp[1].idx), yb = P.y(rp[1].p);
        const pad = d.rectKind === 'normal' && d.coverBars ? Math.abs(P.x(1) - P.x(0)) / 2 : 0;
        return {
          kind: 'rect',
          x: Math.min(xa, xb) - pad, y: Math.min(ya, yb),
          w: Math.abs(xb - xa) + 2 * pad, h: Math.abs(yb - ya),
          raw1: { x: xa, y: ya }, raw2: { x: xb, y: yb },
        };
      }
      case 'channel': {
        var a = { x: P.x(rp[0].idx), y: P.y(rp[0].p) };
        var b = { x: P.x(rp[1].idx), y: P.y(rp[1].p) };
        var dx = P.x(rp[2].idx) - a.x, dy = P.y(rp[2].p) - a.y;
        return { kind: 'channel', a: a, b: b, dx: dx, dy: dy, raw: [a, b, { x: a.x + dx, y: a.y + dy }] };
      }
      case 'fib': {
        var xa2 = P.x(rp[0].idx), xb2 = P.x(rp[1].idx);
        var xStart = Math.min(xa2, xb2);
        var xEnd = d.extendRight ? P.grid.right : Math.max(xa2, xb2);
        var levels = fibLevels(rp[0], rp[1]).map(function (lv) {
          return { r: lv.r, price: lv.price, y: P.y(lv.price) };
        });
        return {
          kind: 'fib', xStart: xStart, xEnd: Math.max(xEnd, xStart + 2),
          levels: levels, raw1: { x: xa2, y: P.y(rp[0].p) }, raw2: { x: xb2, y: P.y(rp[1].p) },
        };
      }
      case 'regression': {
        var lo = Math.max(0, Math.min(Math.round(rp[0].idx), Math.round(rp[1].idx)));
        var hi = Math.min(n - 1, Math.max(Math.round(rp[0].idx), Math.round(rp[1].idx)));
        var ext = hi;
        if (d.extendRight) ext = n - 1 + FUTURE_BARS;
        var fit = regressionFit(ctx.bars, lo, hi);
        if (!fit) return null;
        function pt(idx, price) { return { x: P.x(idx), y: P.y(price) }; }
        return {
          kind: 'regression',
          x1: P.x(lo), x2: P.x(ext),
          mid1: pt(lo, fit.f(lo)), mid2: pt(ext, fit.f(ext)),
          up1: pt(lo, fit.f(lo) + REG_SIGMA * fit.sigma), up2: pt(ext, fit.f(ext) + REG_SIGMA * fit.sigma),
          lo1: pt(lo, fit.f(lo) - REG_SIGMA * fit.sigma), lo2: pt(ext, fit.f(ext) - REG_SIGMA * fit.sigma),
          handles: [pt(lo, fit.f(lo)), pt(hi, fit.f(hi))],
        };
      }
      case 'text':
        return { kind: 'text', x: P.x(rp[0].idx), y: P.y(rp[0].p), text: d.text || '' };
      case 'position': {
        var entry = rp[0].p, target = rp[1].p, stop = rp[2].p;
        var x1 = P.x(rp[0].idx);
        var x2 = d.extendRight ? P.grid.right : Math.max(P.x(rp[1].idx), x1 + 24);
        return {
          kind: 'position',
          dir: target >= entry ? 'long' : 'short',
          x1: x1, x2: x2,
          entryY: P.y(entry), targetY: P.y(target), stopY: P.y(stop),
          entry: entry, target: target, stop: stop,
          rr: rrOf(entry, target, stop),
          handles: [
            { x: x1, y: P.y(entry) }, { x: x1, y: P.y(target) }, { x: x1, y: P.y(stop) },
          ],
        };
      }
    }
    return null;
  }

  /** 可编辑锚点手柄 (像素) */
  function handlesOf(d, P, ctx, g = geom(d, P, ctx)) {
    if (!g) return [];
    switch (d.type) {
      case 'trend': case 'ray': case 'arrow':
        return [g.raw1, g.raw2];
      case 'hline': return [g.raw];
      case 'vline': return [g.raw];
      case 'poly': return g.handles;
      case 'rect': return [g.raw1, g.raw2];
      case 'channel': return g.raw;
      case 'fib': return [g.raw1, g.raw2];
      case 'regression': return g.handles;
      case 'text': return [{ x: g.x, y: g.y }];
      case 'position': return g.handles;
    }
    return [];
  }

  /** 框选用图形本身的边界。有限图形用裁剪前的坐标，防止选中只露出一部分的画线。 */
  function selectionBounds(d, P, ctx, measureText) {
    if (d.type !== 'hline' && d.type !== 'poly'
        && d.points.some(p => p.t && datedIdx(p, ctx.dateMap) === undefined)) return null;
    const g = geom(d, P, ctx);
    if (!g) return null;
    const { left, right, top, bottom } = P.grid;
    const pts = [];
    const add = (x, y) => pts.push({ x, y });
    switch (g.kind) {
      case 'hline':
        add(left, g.y); add(right, g.y);
        break;
      case 'vline':
        add(g.x, top); add(g.x, bottom);
        break;
      case 'seg':
        if (!g.c) return null;
        pts.push(g.raw1, g.raw2);
        add(g.c[0], g.c[1]); add(g.c[2], g.c[3]);
        if (g.arrow && g.c[2] !== g.c[0]) {
          const head = arrowHead(...g.c, 4 + d.style.width * 3);
          add(head.lx, head.ly); add(head.rx, head.ry);
        }
        break;
      case 'poly':
        if (!g.segments.length) return null;
        // 缺失锚点会断开折线，但相邻的已定位顶点仍须计入边界。
        for (const pt of g.points) if (pt) pts.push(pt);
        break;
      case 'rect':
        add(g.x, g.y); add(g.x + g.w, g.y + g.h);
        break;
      case 'channel':
        pts.push(g.a, g.b);
        add(g.a.x + g.dx, g.a.y + g.dy); add(g.b.x + g.dx, g.b.y + g.dy);
        break;
      case 'fib':
        add(g.xStart, g.levels[0].y); add(g.xEnd, g.levels.at(-1).y);
        break;
      case 'regression':
        for (const [a, b] of [[g.up1, g.up2], [g.mid1, g.mid2], [g.lo1, g.lo2]]) {
          pts.push(a);
          if (d.extendRight) {
            const clipped = clipSeg(a.x, a.y, b.x, b.y, P.grid);
            if (clipped) add(clipped[2], clipped[3]);
          } else pts.push(b);
        }
        pts.push(...g.handles);
        break;
      case 'position':
        add(g.x1, Math.min(g.entryY, g.targetY, g.stopY));
        add(g.x1 + Math.max(g.x2 - g.x1, 10), Math.max(g.entryY, g.targetY, g.stopY));
        break;
      case 'text': {
        const size = measureText(g.text || ' ');
        add(g.x - (size.actualBoundingBoxLeft ?? 0), g.y - (size.actualBoundingBoxAscent ?? 13));
        add(g.x + (size.actualBoundingBoxRight ?? size.width), g.y + (size.actualBoundingBoxDescent ?? 0));
        break;
      }
    }
    if (!pts.length || pts.some(p => !Number.isFinite(p.x) || !Number.isFinite(p.y))) return null;
    const bounds = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };
    for (const { x, y } of pts) {
      bounds.left = Math.min(bounds.left, x); bounds.right = Math.max(bounds.right, x);
      bounds.top = Math.min(bounds.top, y); bounds.bottom = Math.max(bounds.bottom, y);
    }
    return bounds;
  }

  /** 悬停按图形占位测试，端点手柄由调用方按选中状态检查。 */
  function hitTest(d, P, ctx, px, py, radius, hover = false) {
    if (d.type === 'poly' && !pointInGrid(px, py, P.grid)) return null;
    var hitPx = radius == null ? HIT_PX : radius;
    var g = geom(d, P, ctx);
    if (!g) return null;
    var handles = hover ? [] : handlesOf(d, P, ctx, g);
    var bestH = null;
    for (var i = 0; i < handles.length; i++) {
      if (!handles[i]) continue;
      var dist = Math.hypot(px - handles[i].x, py - handles[i].y);
      if (dist <= hitPx && (bestH === null || dist < bestH.dist)) {
        bestH = { part: 'h' + i, dist: dist };
      }
    }
    if (bestH && d.type !== 'poly') return g.kind === 'rect' ? { ...bestH, rect: g } : bestH;
    var bd = null;
    function seg(x1, y1, x2, y2) {
      var v = pointSegDist(px, py, x1, y1, x2, y2);
      if (bd === null || v < bd) bd = v;
    }
    switch (d.type) {
      case 'trend': case 'ray': case 'arrow':
        if (g.c) {
          seg(...g.c);
          if (hover && g.arrow) {
            const tail = arrowHead(...g.c, 4 + d.style.width * 3);
            seg(g.c[2], g.c[3], tail.lx, tail.ly);
            seg(g.c[2], g.c[3], tail.rx, tail.ry);
          }
        }
        break;
      case 'hline':
        if (py >= P.grid.top && py <= P.grid.bottom) bd = Math.abs(py - g.y);
        break;
      case 'vline':
        if (px >= P.grid.left && px <= P.grid.right) bd = Math.abs(px - g.x);
        break;
      case 'poly': {
        // 只有圆心被上下边界裁掉时才优先保留图内的手柄残片。
        // 图内短线的两个手柄可能重叠，中段仍需参与下面的距离判断。
        if (bestH && bestH.dist <= HANDLE_R) {
          const h = handles[Number(bestH.part.slice(1))];
          if (h.y < P.grid.top || h.y > P.grid.bottom) return bestH;
        }
        let best = null;
        let bestLine = null;
        g.segments.forEach((line, i) => {
          const dist = pointSegDist(px, py, ...line);
          if (dist <= hitPx && (!best || dist < best.dist)) {
            best = { part: 'body', dist, segmentIndex: g.segmentIndexes[i], segmentNumber: g.segmentNumbers[i] };
            bestLine = line;
          }
        });
        if (!best || !bestH) return best || bestH;
        // 短线段的触屏手柄范围可能重叠，靠近中间的点击仍应能选中线身。
        const [x1, y1, x2, y2] = bestLine;
        const dx = x2 - x1, dy = y2 - y1;
        const fraction = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy);
        return fraction > 1 / 3 && fraction < 2 / 3 && best.dist * 2 < bestH.dist ? best : bestH;
      }
      case 'rect': {
        var inX = px >= g.x && px <= g.x + g.w, inY = py >= g.y && py <= g.y + g.h;
        return inX && inY ? { part: 'body', dist: 0, rect: g } : null;
      }
      case 'channel': {
        var c1 = clipSeg(g.a.x, g.a.y, g.b.x, g.b.y, P.grid);
        var c2 = clipSeg(g.a.x + g.dx, g.a.y + g.dy, g.b.x + g.dx, g.b.y + g.dy, P.grid);
        if (c1) seg(c1[0], c1[1], c1[2], c1[3]);
        if (c2) seg(c2[0], c2[1], c2[2], c2[3]);
        break;
      }
      case 'fib':
        for (var j = 0; j < g.levels.length; j++) {
          if (px >= g.xStart && px <= g.xEnd && Math.abs(py - g.levels[j].y) <= hitPx) bd = 0;
        }
        if (hover && px >= g.xStart && px <= g.xEnd) {
          const y1 = g.levels[0].y, y2 = g.levels[g.levels.length - 1].y;
          if (py >= Math.min(y1, y2) && py <= Math.max(y1, y2)) bd = 0;
        }
        break;
      case 'regression':
        seg(g.mid1.x, g.mid1.y, g.mid2.x, g.mid2.y);
        seg(g.up1.x, g.up1.y, g.up2.x, g.up2.y);
        seg(g.lo1.x, g.lo1.y, g.lo2.x, g.lo2.y);
        break;
      case 'text': {
        var w = (g.text || '').length * 13 + 10, h = 20;
        if (px >= g.x && px <= g.x + w && py >= g.y - h && py <= g.y + 4) bd = 0;
        break;
      }
      case 'position':
        if (px >= g.x1 && px <= g.x2) {
          bd = Math.min(Math.abs(py - g.entryY), Math.abs(py - g.targetY), Math.abs(py - g.stopY));
        }
        if (hover && px >= g.x1 && px <= Math.max(g.x2, g.x1 + 10)
            && py >= Math.min(g.entryY, g.targetY, g.stopY) && py <= Math.max(g.entryY, g.targetY, g.stopY)) bd = 0;
        break;
    }
    if (bd !== null && bd <= hitPx) return { part: 'body', dist: bd };
    return null;
  }

  /**
   * 线型画线在 bar idx 处的价位 (tooltip 相交提示用); 不在可见跨度内返回 null。
   * 跨度语义与渲染一致: trend/arrow/channel=锚点区间, ray=向右延伸, hline=全宽,
   * regression=拟合区间 (extendRight 时向右延伸至未来区)。
   */
  function valueAt(d, idx, ctx) {
    var n = ctx.n;
    if (idx < 0 || idx > n - 1 + FUTURE_BARS) return null;
    if (d.type === 'hline') return d.points[0].p;
    var rp = d.points.map(function (pt) {
      return { i: Math.round(drawingAnchorIdx(pt, ctx)), p: pt.p };
    });
    if (rp.some(pt => !Number.isFinite(pt.i))) return null;
    var lo, hi;
    switch (d.type) {
      case 'trend': case 'arrow': case 'channel':
        lo = Math.min(rp[0].i, rp[1].i);
        hi = Math.max(rp[0].i, rp[1].i);
        if (idx < lo || idx > hi) return null;
        return lineValue(rp[0], rp[1], idx);
      case 'ray':
        lo = Math.min(rp[0].i, rp[1].i);
        hi = Math.max(rp[0].i, rp[1].i);
        if (idx < lo) return null;
        // 第二锚点在右 → 向右延伸至图末 + 未来区 (FUTURE_BARS 相对 n-1, 不是相对 hi;
        // 旧写法 idx>hi+FUTURE 会在第二锚点后第 9 根起丢 tip, 而线仍画到图末)。
        if (rp[1].i > rp[0].i) {
          if (idx > n - 1 + FUTURE_BARS) return null;
          return lineValue(rp[0], rp[1], idx);
        }
        // 第二锚点在左/重合: 与渲染一致仅到较右锚点
        if (idx > hi) return null;
        return lineValue(rp[0], rp[1], idx);
      case 'regression':
        lo = Math.max(0, Math.min(rp[0].i, rp[1].i));
        hi = Math.min(n - 1, Math.max(rp[0].i, rp[1].i));
        if (idx < lo) return null;
        if (idx > (d.extendRight ? n - 1 + FUTURE_BARS : hi)) return null;
        var fit = regressionFit(ctx.bars, lo, hi);
        return fit ? fit.f(idx) : null;
    }
    return null;
  }

  /** 改写某个锚点的价格 (水平线数值输入用): 非法值返回 false 且不改动原对象。
   *  只动 p, 保留 t/off —— 水平线不依赖日期锚点, 但日期锚点丢了会污染其他类型的序列化。
   *  取整到 3 位小数与展示精度 (fmtPrice3) 一致, 免浮点噪声进服务器 JSON; 取整后可能归零
   *  (0.0004 → 0), 而 price=0 在对数轴上是非法探针, 故按取整后的值判定有效性。 */
  function setPointValue(d, price, ptIdx) {
    var v = parseFloat(price);
    if (!d || !Array.isArray(d.points) || !isFinite(v) || v <= 0) return false;
    var rounded = Number(v.toFixed(3));
    if (!(rounded > 0)) return false;
    var i = ptIdx || 0;
    if (!d.points[i]) return false;
    d.points[i].p = rounded;
    return true;
  }

  /** 磁吸: 在指针附近的 bar 极值 (开高低收) 中找 ≤tolPx 的最近价格 */
  function snap(klines, idxF, price, P, tolPx, keepFraction = false) {
    var n = klines.length;
    var base = Math.round(idxF);
    var best = null;
    for (var di = -1; di <= 1; di++) {
      var i = base + di;
      if (i < 0 || i > n - 1) continue;
      var bar = klines[i];
      var cands = [bar.open, bar.high, bar.low, bar.close];
      for (var c = 0; c < cands.length; c++) {
        var v = cands[c];
        if (v == null || !isFinite(v)) continue;
        var dist = Math.abs(P.y(v) - P.y(price));
        if (dist <= tolPx && (best === null || dist < best.dist)) {
          best = { idx: i, price: v, dist: dist };
        }
      }
    }
    if (best) return { idx: best.idx, price: best.price };
    return { idx: Math.max(0, Math.min(n - 1 + FUTURE_BARS, keepFraction ? idxF : base)), price: price };
  }

  // 下钻响应还包括两侧用于缩放的行情。矩形只覆盖目标闭区间内的真实 K 线。
  function drillBounds(data) {
    const {first, last} = data.segment_window;
    const bars = data.klines;
    const left = bars.findIndex(bar => bar.date === first), right = bars.findIndex(bar => bar.date === last);
    if (left < 0 || right < left) throw new Error('无法定位子周期矩形两端');
    let high = -Infinity, low = Infinity;
    for (let i = left; i <= right; i++) {
      const bar = bars[i];
      if (!Number.isFinite(bar.high) || !Number.isFinite(bar.low) || bar.high < bar.low)
        throw new Error('子周期行情缺少有效高低价');
      high = Math.max(high, bar.high);
      low = Math.min(low, bar.low);
    }
    return {first, last, high, low};
  }

  return {
    TYPES: TYPES,
    FUTURE_BARS: FUTURE_BARS,
    MAGNET_PX: MAGNET_PX,
    HIT_PX: HIT_PX,
    HANDLE_R: HANDLE_R,
    PALETTE: PALETTE,
    REG_SIGMA: REG_SIGMA,
    uid: uid,
    createDrawing: createDrawing,
    normalize: normalize,
    buildDateIndexMap: buildDateIndexMap,
    periodBucket: periodBucket,
    resolveIdx: resolveIdx,
    pointFromIdx: pointFromIdx,
    polyPointFromIdx: polyPointFromIdx,
    polyExtreme: polyExtreme,
    polySegmentNeedsLatestBar: polySegmentNeedsLatestBar,
    polySegmentMidpoint: polySegmentMidpoint,
    pointSegDist: pointSegDist,
    clipSeg: clipSeg,
    arrowHead: arrowHead,
    lineValue: lineValue,
    valueAt: valueAt,
    setPointValue: setPointValue,
    zigzag: zigzag,
    scoreLine: scoreLine,
    detectTrendlines: detectTrendlines,
    optimizeTrendline: optimizeTrendline,
    fibLevels: fibLevels,
    regressionFit: regressionFit,
    measureStats: measureStats,
    polySegmentsAt: polySegmentsAt,
    polySegmentsInTimeOrder: polySegmentsInTimeOrder,
    polyDivergenceAccents: polyDivergenceAccents,
    zhongshuRegions: zhongshuRegions,
    inZhongshu: inZhongshu,
    zhongshuSegments: zhongshuSegments,
    polyAnchorIdx: polyAnchorIdx,
    newPolyNode: newPolyNode,
    polyDrillRange: polyDrillRange,
    drillBounds: drillBounds,
    rrOf: rrOf,
    geom: geom,
    handlesOf: handlesOf,
    hitTest: hitTest,
    selectionBounds: selectionBounds,
    snap: snap,
  };
});
