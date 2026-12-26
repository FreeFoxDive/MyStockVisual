// 缠论画线与逐根复盘共用的纯计算模块。规则、例外和算例见 docs/chan-analysis.md。
(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.ChanAnalysis = api;
})(globalThis, function () {
  'use strict';

  const VERSION = 2;
  const finite = Number.isFinite;
  const intersects = (a, b) => a.low <= b.high && b.low <= a.high;
  const direction = (a, b) => b.high > a.high && b.low > a.low ? 1
    : b.high < a.high && b.low < a.low ? -1 : 0;
  const last = array => array[array.length - 1];

  // 向上同时取较高的高低点，向下同时取较低的高低点。相等时保留最后的来源。
  function combine(a, b, dir) {
    for (const side of ['high', 'low']) {
      if (dir * (b[side] - a[side]) >= 0) {
        a[side] = b[side];
        a[side + 'I'] = b[side + 'I'];
      }
    }
    a.to = b.to;
  }

  function rawGroup(bar, i, dir) {
    return { from: i, to: i, high: bar.high, low: bar.low, highI: i, lowI: i, dir };
  }

  function mergeK(bars, begin, end, cache, dirty) {
    let merged = [];
    // 头部尚无前驱时等第一对有方向的相邻原始 K，再按该方向从头折叠。
    let initial = 0, knownAt = begin + 1;
    while (knownAt <= end && !(initial = direction(bars[knownAt - 1], bars[knownAt]))) knownAt++;
    // 左边界、方向已知时刻或早期数据发生变化时从头重放。否则只把与改动相交的
    // 合并组拆开，并复制它左侧可能继续合并的那一组，避免改写上次结果。
    if (cache && knownAt < dirty && knownAt === cache.knownAt) {
      const prev = cache.result.merged;
      let count = prev.length;
      while (count && prev[count - 1].to >= dirty) count--;
      if (count) {
        merged = prev.slice(0, count);
        merged[count - 1] = { ...last(merged) };
        begin = last(merged).to + 1;
      }
    }
    for (let i = begin; i <= end; i++) {
      const prev = last(merged), group = rawGroup(bars[i], i, initial);
      if (!prev) {
        merged.push(group);
      } else if (!initial) {
        // 整段尚未定向，仅保存包络供查看，不能据此画分型。
        if (group.high >= prev.high) { prev.high = group.high; prev.highI = i; }
        if (group.low <= prev.low) { prev.low = group.low; prev.lowI = i; }
        prev.to = i;
      } else {
        group.dir = direction(prev, group);
        if (group.dir) merged.push(group);
        else combine(prev, group, prev.dir);
      }
    }
    return { merged, knownAt };
  }

  function findFractals(merged, knownAt, start, closed) {
    const out = [];
    for (let m = 1; m < merged.length; m++) {
      const group = merged[m], right = merged[m + 1];
      if (right && right.dir === group.dir) continue;
      const top = group.dir > 0, i = top ? group.highI : group.lowI;
      if (i < start) continue;
      const at = right ? Math.max(knownAt, right.from) : Infinity;
      const confirmed = at <= closed;
      out.push({ i, p: top ? group.high : group.low, m, type: top ? 'top' : 'bottom',
        confirmed, confirmedAt: confirmed ? at : null });
    }
    return out;
  }

  // 只在实际发生包含合并的组内标注转折。平台取末根，必须看到右边的非等值样本。
  function macdTurns(bars, merged, start, closed) {
    const turns = [];
    for (const kind of ['hist', 'dif']) {
      const field = 'macd_' + kind;
      let slope = 0, m = 0;
      for (let i = merged[0].from + 1; i <= last(merged).to; i++) {
        const a = bars[i - 1][field], b = bars[i][field];
        if (!finite(a) || !finite(b)) { slope = 0; continue; }
        const dir = Math.sign(b - a);
        if (!dir) continue;
        if (slope && dir !== slope && i - 1 >= start) {
          while (merged[m].to < i - 1) m++;
          if (merged[m].from !== merged[m].to) {
            turns.push({ i: i - 1, m, value: a, kind, type: slope > 0 ? 'top' : 'bottom',
              confirmed: i <= closed, confirmedAt: i <= closed ? i : null });
          }
        }
        slope = dir;
      }
    }
    return turns.sort((a, b) => a.i - b.i);
  }

  function canConnect(a, b, merged, rule) {
    const top = a.type === 'top' ? a : b;
    const bottom = top === a ? b : a;
    if (merged[top.m].high <= merged[bottom.m].high || top.p <= bottom.p) return false;
    // 两分型中心差 3 刚好不共享 K。老笔再要求中间至少一个独立合并 K。
    return rule === 'old' ? b.m - a.m >= 4 : b.m - a.m >= 3 && b.i - a.i >= 4;
  }

  function makeLine(number, start, end, at) {
    return { number, start, end, dir: Math.sign(end.p - start.p),
      high: Math.max(start.p, end.p), low: Math.min(start.p, end.p),
      confirmed: at !== null, confirmedAt: at };
  }

  function findPens(fractals, merged, rule) {
    const pivots = [];
    const revisions = new Map();
    let skipped = null;
    for (const f of fractals) {
      const a = last(pivots);
      if (!a) {
        pivots.push(f);
      } else if (a.type === f.type) {
        // 未收盘或缺右侧的同类极值只保留候选分型，不能撤销先前确认的破坏。
        if (!f.confirmed && a.confirmed) continue;
        if (f.type === 'top' ? f.p >= a.p : f.p <= a.p) {
          if (pivots.length === 1 || canConnect(pivots[pivots.length - 2], f, merged, rule)) {
            const history = revisions.get(a) || [];
            history.push(a);
            revisions.set(f, history);
            pivots[pivots.length - 1] = f;
            skipped = null;
          }
        }
      } else {
        // 过近的反向极值不能成笔，也不能绕过它去连接更弱的同类分型。
        if (skipped && (f.type === 'top' ? f.p < skipped.p : f.p > skipped.p)) continue;
        if (canConnect(a, f, merged, rule)) {
          pivots.push(f);
          skipped = null;
        } else {
          skipped = f;
        }
      }
    }
    const pens = [];
    for (let k = 1; k < pivots.length; k++) {
      const start = pivots[k - 1], end = pivots[k];
      const pen = makeLine(k, start, end, end.confirmedAt);
      if (revisions.has(end)) pen.replaced = revisions.get(end);
      pen.rawGap = end.i - start.i - 1;
      pen.mergedGap = end.m - start.m - 3;
      pen.reason = (rule === 'old' ? '老笔' : '新笔') + ' · 两分型不共用 K，极值间 ' +
        pen.rawGap + ' 根原始 K，分型间 ' + pen.mergedGap + ' 根独立 K' +
        (pen.confirmed ? '' : '，右侧待确认');
      pens.push(pen);
    }
    return pens;
  }

  // 把同一特征序列内的笔视作 K 线。分界点左右两元素不可在这里合并。
  function appendFeature(seq, pen, initial) {
    const prev = last(seq), dir = prev ? direction(prev, pen) : initial;
    const item = { low: pen.low, high: pen.high, highI: pen.number, lowI: pen.number,
      from: pen.number, to: pen.number, dir };
    if (dir) seq.push(item);
    else combine(prev, item, prev.dir);
  }

  function commonRange(a, b, c) {
    const low = Math.max(a.low, b.low, c.low), high = Math.min(a.high, b.high, c.high);
    return low <= high ? { low, high } : null;
  }

  function crossingAt(pen, price, inclusive) {
    const crossed = x => {
      const diff = (x.p - price) * pen.dir;
      return inclusive ? diff >= 0 : diff > 0;
    };
    return pen.replaced?.find(crossed)?.confirmedAt ?? pen.confirmedAt;
  }

  // 检验峰/谷 e 两侧的反向笔。gap 时另建反向特征序列，不能把缺口回补当确认。
  function inspectTurn(pens, e, left) {
    const peak = pens[e], d = peak.dir, first = pens[e + 1];
    // 分界两侧可包含（方向为 0），但不能把连续上升的三个元素当成底，反之亦然。
    const validLeft = direction(left, first) !== -d;
    const gap = !intersects(left, first);
    const boundary = d > 0 ? left.high : left.low;
    const second = [];
    let broken = !gap, fx = false, reverse = false;
    const evidence = { gap, candidate: broken, features: [left.to, first.number],
      breakAt: broken ? crossingAt(first, boundary, true) : null, reverseFeatures: [] };
    for (let j = e + 2; j < pens.length; j++) {
      const pen = pens[j];
      let at;
      if (pen.dir === d) {
        if (gap && !reverse) {
          appendFeature(second, pen, -d);
          const n = second.length;
          if (n >= 3 && second[n - 2].dir === -d && second[n - 1].dir === d) {
            const middle = second[n - 2];
            at = crossingAt(pen, d > 0 ? middle.high : middle.low, false);
            reverse = true;
            evidence.reverseFeatures = second.slice(-3).map(x => x.to);
          }
        }
        // 同一笔可先确认反向分型，再因同类极值替换而越过原峰谷。按两次
        // 越界的首个已确认落点排序，只有反向证据严格在先才保留原转折。
        if (d * (pen.end.p - peak.end.p) >= 0 &&
            !(fx && at != null && at < crossingAt(pen, peak.end.p, true))) return { next: j };
      } else {
        if (!broken && (d === 1 ? pen.low <= left.high : pen.high >= left.low)) {
          broken = true;
          evidence.breakAt = crossingAt(pen, boundary, true);
        }
        // 第三笔若缩在第一笔内，须等待真正越过第一笔终点。合并不能制造越界。
        if (!fx && validLeft && direction(first, pen) === -d) {
          fx = true;
          at = crossingAt(pen, first.end.p, false);
          evidence.nextPeak = j;
          evidence.features.push(pen.number);
        }
      }
      evidence.candidate = broken || fx;
      if (fx && (!gap || reverse)) {
        evidence.confirmedAt = at;
        return evidence;
      }
    }
    return evidence;
  }

  // 截取的左边界没有上一段的破坏证据。先确定首段方向，不能仅凭三笔相交
  // 就采用第一笔起点。内缩时保留两端，先越过哪一端决定后续重试方向。
  function initialSegment(pens) {
    let s = 0, knownAt = -1;
    while (s + 2 < pens.length) {
      const first = pens[s], d = first.dir;
      let restart = false;
      for (let j = s + 1; j < pens.length; j++) {
        const p = pens[j];
        if (p.dir === d && d * (p.end.p - first.end.p) > 0) {
          return { start: s, peak: j, knownAt };
        }
        if (p.dir !== d && d * (p.end.p - first.start.p) <= 0) {
          // 先反穿了起点。换用原首笔终点作新的起点，原笔仍保留给笔图层。
          knownAt = Math.max(knownAt, crossingAt(p, first.start.p, true) ?? Infinity);
          s++;
          restart = true;
          break;
        }
      }
      if (!restart) break;
    }
    return null;
  }

  function findSegments(pens, penOffset = 0) {
    const segments = [];
    const seed = initialSegment(pens);
    if (!seed) return segments;
    let s = seed.start, priorAt = seed.knownAt, peak = seed.peak;
    while (s + 2 < pens.length) {
      // 仅在同一价位相切且第三笔止于第一笔起点时没有段方向（第 78 课）。
      if (!commonRange(pens[s], pens[s + 1], pens[s + 2]) ||
          pens[s].dir * (pens[s + 2].end.p - pens[s].start.p) <= 0) { s++; continue; }
      const d = pens[s].dir, left = [];
      let e = peak, used = s - 1, evidence = {};
      while (e + 1 < pens.length) {
        for (let j = used + 2; j < e; j += 2) appendFeature(left, pens[j], d);
        used = e - 1;
        evidence = inspectTurn(pens, e, last(left));
        if (evidence.next === undefined) break;
        e = evidence.next;
        evidence = {};
      }
      const at = evidence.confirmedAt == null || !finite(priorAt) ? null : Math.max(priorAt, evidence.confirmedAt);
      const line = makeLine(segments.length + 1, pens[s].start, pens[e].end, at);
      for (let j = s; j <= e; j++) {
        line.high = Math.max(line.high, pens[j].high);
        line.low = Math.min(line.low, pens[j].low);
      }
      // 先成反向分型、后确认主分型时，末笔继续延伸才回补的缺口不属于原段证据。
      const breakAt = at != null && evidence.breakAt > at ? null : evidence.breakAt ?? null;
      Object.assign(line, {
        firstPen: s + 1, lastPen: e + 1, candidate: !line.confirmed && !!evidence.candidate,
        gap: !!evidence.gap, features: evidence.features || [],
        reverseFeatures: evidence.reverseFeatures || [], breakAt,
      });
      line.reason = line.confirmed
        ? (line.gap ? '有缺口，反向特征序列分型已确认' : '无缺口，反向笔构成特征序列分型')
        : line.candidate ? (line.gap ? '有缺口，等待反向特征序列分型' : '笔破坏，线段转折待确认')
          : '起始三笔重叠，线段延伸中';
      if (!segments.length && s) line.reason += '，起始方向重新确认，首段从笔 ' + (penOffset + s + 1) + ' 开始';
      segments.push(line);
      if (!line.confirmed) break;
      priorAt = at;
      s = e + 1;
      // 前段的反向特征序列已找到首次突破首笔的那一笔。下一段从该极值
      // 开始找转折，跳过尚未突破的内缩第三笔，避免在同一段内提前切段。
      peak = evidence.nextPeak;
    }
    return segments;
  }

  // 价格相交仅用于解释。一笔的结构归属来自其所在的连续成员区间。
  function priceRelation(pen, zone) {
    if (pen.low > zone.high) return '上方';
    if (pen.high < zone.low) return '下方';
    if (pen.low === zone.high) return '触及上沿';
    if (pen.high === zone.low) return '触及下沿';
    if (pen.low < zone.low && pen.high > zone.high) return '贯穿';
    if (pen.low >= zone.low && pen.high <= zone.high) return '区间内';
    return pen.start.p > zone.high || pen.start.p < zone.low ? '进入区间' : '离开区间';
  }

  function addMembers(z, units, pens) {
    z.penRelations = [];
    z.retestRelations = [];
    const first = z.formingUnits[0], third = z.formingUnits[2];
    const end = z.exit ?? last(z.extensions) ?? third;
    function append(rows, n, role, memberAt) {
      const u = units[n - 1];
      for (let k = u.firstPen ?? n; k <= (u.lastPen ?? n); k++) {
        rows.push({ number: k, role, memberAt, relation: priceRelation(pens[k - 1], z) });
      }
    }
    for (let n = z.entry ?? first; n <= end; n++) {
      // 第三段可以突破，但永远是本枢构成段。笔参照沿用待回试时的临时归属。
      const role = n === z.entry ? '进入段' : n <= third ? '构成段' : n === z.exit ? '离开段' : '延伸段';
      append(z.penRelations, n, role, n <= third ? z.confirmedAt : Math.max(z.confirmedAt, units[n-1].confirmedAt));
    }
    // 回试是突破的证据，不能仅凭它让这些笔入枢。回试失败时另有正式的延伸归属。
    if (z.retest) append(z.retestRelations, z.retest, '回试段', z.retestAt);
  }

  function checkBreakout(z, out, next) {
    const d = out.dir;
    if (!(d > 0 ? out.end.p > z.high : d < 0 && out.end.p < z.low)) return;
    const test = next?.dir === -d ? next : null;
    z.breakout = out.number;
    z.breakoutDir = d;
    z.breakoutPrice = out.end.p;
    z.breakoutAt = Math.max(z.confirmedAt, out.confirmedAt);
    z.retest = test?.number ?? null;
    z.retestPrice = test ? (d > 0 ? test.low : test.high) : null;
    z.retestAt = test?.confirmed ? Math.max(z.breakoutAt, test.confirmedAt) : null;
    if (!next?.confirmed) {
      z.state = 'pendingRetest';
      z.pendingReason = (d > 0 ? '向上突破，等待回试确认' : '向下突破，等待回试确认');
    } else if (test && (d > 0 ? test.low > z.high : test.high < z.low)) {
      z.state = 'departed';
      z.exit = out.number;
      z.exitAt = z.retestAt;
    }
  }

  // 先判两个同级中枢的核心分离，再判 Z 走势波动范围。触及也构成扩张证据。
  function expands(a, b) {
    return (b.low > a.high && b.outerLow <= a.outerHigh) ||
      (b.high < a.low && b.outerHigh >= a.outerLow);
  }

  // 笔重叠只是局部观察窗。三笔决定价格交集，横向只标中间一笔，
  // 不沿用走势中枢的进入、延伸、离开和扩张规则。
  function findPenOverlaps(pens, segments, centers) {
    const result = [];
    const boundaries = new Set(segments.flatMap(s => [s.firstPen, s.lastPen + 1]));
    // 各级中枢按级别输出。按时间另排索引，不改变原有的中枢编号和参照关系。
    const reserved = centers.slice().sort((a, b) => a.from - b.from);
    let z = 0;
    for (let i = 0; i + 2 < pens.length;) {
      const a = pens[i], b = pens[i + 1], c = pens[i + 2];
      while (z < reserved.length && reserved[z].to <= a.start.i) z++;
      const core = commonRange(a, b, c);
      // 允许首尾共用一个转折点，但三笔都必须在中枢（含候选）之外、同一段内。
      if (boundaries.has(b.number) || boundaries.has(c.number) ||
          (z < reserved.length && reserved[z].from < c.end.i) || !core || core.low === core.high) {
        i++;
        continue;
      }
      const triple = [a, b, c], confirmed = triple.every(p => p.confirmed);
      result.push({
        ...core, level: 0, number: result.length + 1, from: b.start.i, to: b.end.i, confirmed,
        confirmedAt: confirmed ? Math.max(...triple.map(p => p.confirmedAt)) : null,
        formingUnits: triple.map(p => p.number), extensions: [],
        penRelations: triple.map(p => ({number: p.number, role: '构成笔', relation: priceRelation(p, core)})),
      });
      i += 3; // 已成组的笔不参与后续窗口，避免相邻小框连成一条长带。
    }
    return result;
  }

  function scanCenters(units, pens, level) {
    const centers = [];
    const connected = u => level === 1 || u?.joins;
    let i = 0, entry = null;
    while (i + 2 < units.length) {
      const a = units[i], b = units[i + 1], c = units[i + 2];
      // 每组三段自身必须连续。禁止把无扩张关系的两个下级中枢拼在一起。
      const core = connected(b) && connected(c) ? commonRange(a, b, c) : null;
      if (!core) { i++; entry = null; continue; }
      const prev = last(centers);
      const confirmed = a.confirmed && b.confirmed && c.confirmed;
      const at = confirmed ? Math.max(a.confirmedAt, b.confirmedAt, c.confirmedAt, entry ? prev.exitAt : -1) : null;
      const z = {
        ...core, level, number: centers.length + 1, confirmed, confirmedAt: at,
        state: confirmed ? 'confirmed' : 'forming', pendingReason: null,
        from: a.start.i, to: c.end.i, entry, exit: null, retest: null,
        formingUnits: [a.number, b.number, c.number], extensions: [], extensionAt: [],
        outerLow: Math.min(a.low, c.low), outerHigh: Math.max(a.high, c.high),
        reason: '连续三个已完成线段重叠',
      };
      // 只有紧邻的连通区间能扩张。高层重新起组后不得借用断点前的外围。
      const adjacent = prev && (level === 1 || (entry && connected(a)));
      if (confirmed && adjacent && expands(prev, z)) z.expansionAt = at;
      if (level > 1) {
        z.sources = [...new Set([a, b, c].flatMap(u => u.sources))];
        z.reason = z.sources.length === 1 ? '同一中枢内连续九个构件分成三组，三组走势重叠'
          : '相邻同级中枢扩张，三个已完成下级走势重叠';
        z.basis = [a, b, c].map(u => ({ from: u.start.i, to: u.end.i, low: u.low, high: u.high }));
      }
      if (!confirmed) z.reason = z.pendingReason = c.pendingReason || '第三个构件仍在延伸，中枢待确认';
      // 第三段完成时核心已确定。若其终点在枢外，下一段本身就是第一次回试。
      let j = i + 2;
      for (; confirmed && j < units.length; j++) {
        const u = units[j], next = units[j+1];
        if (!u.confirmed || !connected(u) || !intersects(z, u)) break;
        checkBreakout(z, u, connected(next) ? next : null);
        if (z.exit) break;
        if (u === c) continue;
        const pending = z.state === 'pendingRetest';
        if (!pending) z.state = 'extending';
        // 暂列延伸只供笔参照和候选展示，正式升级与外围必须等待回试。
        // 上级相邻组的首尾方向可能相同。即使后组不构成反向回试，
        // 排除“下一组回试不回枢”也要等它确认，不能回填到突破时。
        const memberAt = pending ? null : Math.max(at, u.confirmedAt,
          z.breakout === u.number ? next.confirmedAt : -1);
        z.extensions.push(u.number);
        z.extensionAt.push(memberAt);
        z.to = u.end.i;
        if (!pending && u.dir === a.dir) {
          z.outerLow = Math.min(z.outerLow, u.low);
          z.outerHigh = Math.max(z.outerHigh, u.high);
          if (adjacent && expands(prev, z)) z.expansionAt ??= memberAt;
        }
      }
      if (z.expansionAt != null) {
        z.expandsFrom = prev.number;
        z.expansionPending = true;
        z.reason += '，与前枢核心分离、外围波动相交';
      }
      addMembers(z, units, pens);
      centers.push(z);
      // 仅明确的上个中枢离开段可兼做下一个中枢的独立进入段，不能假设首段有此前提。
      entry = z.exit;
      i = entry ? j + 1 : Math.max(i + 3, j);
    }
    return centers;
  }

  // 扩张可能到后枢的某次延伸才出现。先按当时的独立分组判定，如果已经成枢，
  // 保留这些分组及其时间。否则才把连接走势计入后组，沿连续链传递证据下限。
  function bridgeExpansion(result, start, units, from, z) {
    let end = start + 1;
    while (end < result.length && result[end].joins) end++;
    for (let i = start + 2; i < end; i++) {
      const c = result[i];
      if (!c.confirmed || c.confirmedAt >= z.expansionAt) break;
      if (commonRange(result[i-2], result[i-1], c)) {
        z.expansionPending = false;
        z.reason += '，扩张证据晚于独立成枢，保留原分组';
        return;
      }
    }
    const u = result[start];
    u.joins = true;
    u.start = units[from].start;
    u.firstPen = units[from].firstPen;
    u.dir = Math.sign(u.end.p - u.start.p);
    for (let k = from; k < z.formingUnits[0] - 1; k++) {
      u.high = Math.max(u.high, units[k].high);
      u.low = Math.min(u.low, units[k].low);
    }
    const knownAt = Math.max(z.expansionAt, result[start-1].confirmedAt);
    for (let i = start; i < end; i++) {
      if (result[i].confirmed) result[i].confirmedAt = Math.max(knownAt, result[i].confirmedAt);
    }
  }

  // 同一组只使用一次。上一级取各组的整个价格区间，不能直接取两个框的并集或九段交集。
  function higherUnits(units, centers) {
    const result = [];
    let previousEnd = -1;
    for (const z of centers) {
      if (!z.confirmed) continue;
      const first = z.formingUnits[0] - 1, limit = last(z.extensions) ?? z.formingUnits[2];
      const start = result.length, from = previousEnd + 1;
      const expansion = previousEnd >= 0 && z.expandsFrom != null && last(result)?.sources[0] === z.expandsFrom;
      let j = first;
      while (j + 3 <= limit) {
        const a = units[j], b = units[j + 1], c = units[j + 2];
        // 各段都触及原枢，连续三段仍可能互无交集。后移重试，同时切断向后组和下一中枢的连接。
        if (!commonRange(a, b, c)) { previousEnd = -1; j++; continue; }
        const at = j === first ? z.confirmedAt : z.extensionAt[c.number - z.formingUnits[2] - 1];
        const u = makeLine(result.length + 1, a.start, c.end, at);
        if (at === null) u.pendingReason = '下级突破待回试确认，暂不升级';
        for (let k = j; k <= j + 2; k++) {
          u.high = Math.max(u.high, units[k].high);
          u.low = Math.min(u.low, units[k].low);
        }
        u.firstPen = a.firstPen;
        u.lastPen = c.lastPen;
        u.sources = [z.number];
        u.joins = j > first && j === previousEnd + 1;
        result.push(u);
        previousEnd = j + 2;
        j += 3;
      }
      if (expansion) bridgeExpansion(result, start, units, from, z);
    }
    return result;
  }

  function findCenters(segments, pens, levels) {
    let units = segments, lower;
    const result = [];
    // 两个同向的已完成下级走势已可做指标比较，不必等到第三组才补出早先信号。
    for (let level = 1; units.length >= 2; level++) {
      const centers = scanCenters(units, pens, level);
      if (lower) for (const z of centers) {
        if (!z.confirmed) continue;
        // 核心的三个形成来源保持不变。跨枢的连接组也可能在上级枢形成后才正式并入。
        const sources = new Set(z.sources);
        for (const [i,n] of z.extensions.entries()) {
          if (z.extensionAt[i] == null) continue;
          for (const source of units[n-1].sources) sources.add(source);
        }
        for (const n of sources) {
          const source = lower[n-1];
          if (sources.has(source.expandsFrom)) source.expansionPending = false;
        }
      }
      if (levels) levels.push({ units, centers });
      result.push(...centers);
      // 一个下级构件最多使用一次，因此每轮长度至多是上一轮的三分之一。
      units = higherUnits(units, centers);
      lower = centers;
    }
    return result;
  }

  function areaOf(u, bars) {
    let sum = 0;
    for (let i = u.start.i; i <= u.end.i; i++) {
      const v = bars[i]?.macd_hist;
      if (!finite(v)) return null;
      sum += Math.max(0, u.dir * v);
    }
    return sum;
  }

  function slowing(u, bars) {
    const i = u.end.i;
    if (i - u.start.i < 2) return false;
    const [a, b, c] = [i - 2, i - 1, i].map(k => u.dir * bars[k]?.macd_hist);
    return a > 0 && b > a && c > b && (b - a) - (c - b) > Number.EPSILON * 4 * c;
  }

  // 结构类型和所需证据一起确定。后续单方入枢不改变一直可比的指标信号。
  const indicatorsOnly = {structure:'指标比较', structureAt:-1};
  function classifySignal(current, reference, owner, exit, centers, joined) {
    if (owner[current.number] && owner[current.number] === owner[reference.number]) {
      return {structure:'盘整背驰', structureAt:Math.max(joined[current.number],joined[reference.number])};
    }
    const z = exit[current.number];
    if (!z || z.entry !== reference.number) return indicatorsOnly;
    const prev = centers[z.number - 2];
    const trend = prev && (current.dir > 0
      ? z.outerLow > prev.outerHigh && current.end.p > z.outerHigh
      : z.outerHigh < prev.outerLow && current.end.p < z.outerLow);
    return {structure:trend && z.retest ? '趋势背驰' : '盘整背驰', structureAt:z.exitAt};
  }

  // 证据时间使用原始柱下标。合成周期内的手画框还可携带更精确的实际分钟。
  const forever = {at:Infinity}, initial = {at:-1};
  // 同一合成柱内，显式的分钟进度早于整根柱确认（没有 time）。
  const before = (a,b) => a.at < b.at || (a.at === b.at && !!a.time && (!b.time || a.time < b.time));
  const latest = (a,b) => before(a,b) ? b : a;

  // 自动归属是一个左闭右开区间，回试确认时撤掉离开段的临时归属。
  // 手动归属从首次可见时刻开始，合并后最多剩下两个不相交区间。
  function membership(from, until, manual) {
    const periods = [];
    if (finite(from) && from < (until ?? Infinity)) {
      const start = {at:from}, stop = until == null ? forever : {at:until};
      if (manual && !before(stop,manual))
        return [{start:before(manual,start) ? manual : start, stop:forever}];
      periods.push({start,stop});
    }
    if (manual) periods.push({start:manual,stop:forever});
    return periods;
  }

  // 最近同向笔只有在「它在枢内、当前笔在枢外」时不可用。
  // 找到最后一次不可用区间的结束点，同时入枢或同时出枢不会推迟一直有效的比较。
  function nearestSince(prior, current) {
    let since = initial;
    for (const span of prior) {
      let end = span.stop;
      for (let i = current.length-1; i >= 0; i--) {
        const {start,stop} = current[i];
        if (before(start,end) && !before(stop,end)) end = start;
      }
      if (before(span.start,end)) since = end;
    }
    return since;
  }

  function divergences(units, unit, zones, bars, level = 1, comparisons = null, manualPens = null) {
    // 一个构件在本层只有一个内部归属。进入、离开段不因穿过价格区间而失去资格。
    const owner = [], exit = [], joined = [], departed = [], signals = [];
    let all = {}, outside = {}, skipped = {}, previous;
    const centers = zones.filter(z => z.level === level && z.confirmed);
    for (const z of centers) {
      if (unit === 'pen') {
        for (const p of z.penRelations) {
          if (p.role === '构成段' || p.role === '延伸段') {
            // 笔仅提示指标比较。中枢只影响参照资格，同一对笔一直可比时保留原确认时间。
            joined[p.number] = p.memberAt ?? z.confirmedAt;
          } else if (p.role === '离开段') {
            joined[p.number] = p.memberAt;
            departed[p.number] = z.exitAt;
          }
        }
      } else {
        // 暂列延伸只影响笔。段在回试前后均属外部，不补记一段临时入枢时间。
        // 进入、离开比较依赖的回试时刻由 classifySignal 计入。
        if (z.exit && z.exit !== z.formingUnits[2]) exit[z.exit] = z;
        for (const n of z.formingUnits) { owner[n] = z; joined[n] = z.confirmedAt; }
        for (const [i,n] of z.extensions.entries()) {
          // 待回试的段可以暂作笔参照，但不能据此确认结构背驰。
          if (z.extensionAt?.[i] === null) continue;
          owner[n] = z;
          joined[n] = z.extensionAt?.[i] ?? units[n-1].confirmedAt;
        }
      }
    }
    for (const current of units) {
      // 手动标注可以在整条线完成分析后变化。重新比较时不能越过两个连续区间之间的断点。
      if (previous && (previous.end.i !== current.start.i || current.joins === false)) {
        all = {};
        outside = {};
        skipped = {};
      }
      previous = current;
      const d = current.dir, n = current.number;
      // 旧调用只传笔号集合，表示该标注从分析起点就可用。
      const manual = manualPens?.get ? manualPens.get(n) : manualPens?.has(n) ? initial : null;
      const periods = membership(joined[n],departed[n],manual);
      const internal = last(periods)?.stop === forever;
      const nearest = all[d], choice = internal ? nearest : outside[d], prior = choice?.reading;
      const excluded = skipped[d] || initial;
      const endDif = bars[current.end.i]?.macd_dif;
      const reading = {current, reference: prior?.current ?? null,
        area: areaOf(current, bars), referenceArea: prior?.area ?? null,
        dif: finite(endDif) ? endDif : null, referenceDif: prior?.dif ?? null};
      all[d] = {reading,periods};
      if (internal) skipped[d] = latest(excluded,last(periods).start);
      else { outside[d] = all[d]; skipped[d] = initial; }
      // 提示框也显示不创新高低、无参照或指标缺失的笔，和背驰共用一次计算。
      if (comparisons) comparisons.push(reading);
      const { reference, area, referenceArea, dif, referenceDif } = reading;
      if (!reference?.confirmed || (current.end.p - reference.end.p) * d <= 0) continue;
      const weaker = dif !== null && referenceDif !== null && (dif - referenceDif) * d < 0;
      const estimatedArea = current.confirmed || area === null ? null : 2 * area;
      const shrink = area !== null && referenceArea > 0 ? 1 - (estimatedArea ?? area) / referenceArea : null;
      const smaller = shrink > 1e-12;
      let kind;
      if (!current.confirmed) {
        if (!smaller || current.end.i !== bars.length - 1 || !slowing(current, bars)) continue;
        kind = 'estimate';
      } else if (smaller || weaker) {
        kind = smaller ? (weaker ? 'double' : 'area') : 'dif';
      } else continue;
      const {structure, structureAt} = unit === 'pen' ? indicatorsOnly
        : classifySignal(current, reference, owner, exit, centers, joined);
      const reason = kind === 'estimate' ? '连续同向柱增幅放缓，以累计面积的两倍预估'
        : kind === 'double' ? '同向柱面积缩小且终点 DIF 走弱'
          : kind === 'area' ? '同向柱面积缩小' : '终点 DIF 走弱';
      let at = current.confirmedAt, confirmedTime;
      if (at !== null) {
        at = Math.max(at,reference.confirmedAt,structureAt);
        // 跳过多笔时每一笔都必须已入枢，且参照与当前都已经在枢外。
        const since = nearest === choice ? nearestSince(choice.periods,periods)
          : latest(excluded,latest(last(choice.periods)?.stop || initial,last(periods)?.stop || initial));
        if (since.at > at) { at = since.at; confirmedTime = since.time; }
      }
      signals.push({ kind, structure, unit, level: unit === 'pen' ? 0 : level, current, reference, area, referenceArea,
        dif, referenceDif, shrink, estimatedArea, confirmed: current.confirmed, confirmedAt: at,
        ...(confirmedTime ? {confirmedTime} : {}), reason });
    }
    return signals;
  }

  // 单独处理一个没有历史缺口的连续区间。原始 K 线下标始终指向传入的 bars。
  function analyzeRange({bars, start, closed, rule}, begin, end, {penOffset, cache, dirty, samePrice}) {
    const prev = cache?.result;
    const { merged, knownAt } = mergeK(bars, begin, end, cache, dirty);
    const fractals = samePrice ? prev.fractals : findFractals(merged, knownAt, start, closed);
    const pens = samePrice ? prev.pens : findPens(fractals, merged, rule);
    const segments = samePrice ? prev.segments : findSegments(pens, penOffset);
    const levels = samePrice ? cache.levels : [];
    const centers = samePrice ? prev.centers : findCenters(segments, pens, levels);
    const overlaps = samePrice ? prev.overlaps : findPenOverlaps(pens, segments, centers);
    const turns = macdTurns(bars, merged, start, closed);
    const comparisons = [];
    const signals = divergences(pens, 'pen', centers, bars, 1, comparisons);
    for (const [i, { units, centers: zones }] of levels.entries()) {
      signals.push(...divergences(units, 'segment', zones, bars, i+1));
    }
    return { knownAt, levels, structures: { merged, fractals, pens, segments, centers, overlaps, turns, signals, comparisons } };
  }

  // 每段单独识别、比较，最后统一编号。所有引用都跟随原对象，不能跨缺口找上一个参照。
  function appendRange(result, {structures: part, levels}, counts) {
    const penOffset = result.pens.length;
    for (const f of part.fractals) f.m += result.merged.length;
    for (const t of part.turns) t.m += result.merged.length;
    for (const s of part.segments) {
      s.features = s.features.map(n => n + penOffset);
      s.reverseFeatures = s.reverseFeatures.map(n => n + penOffset);
    }
    // 从高级往下改号，引用下级中枢时其累计数仍只包含前面的完整区间。
    if (!levels.length) levels.push({units: part.segments, centers: []});
    levels.unshift({units: part.pens, centers: part.overlaps});
    for (let level = levels.length - 1; level >= 0; level--) {
      const {units, centers} = levels[level];
      const prior = counts[level] ??= {units: 0, centers: 0};
      for (const z of centers) {
        z.number += prior.centers;
        if (z.expandsFrom) z.expandsFrom += prior.centers;
        if (z.sources) z.sources = z.sources.map(n => n + (counts[level - 1]?.centers || 0));
        for (const key of ['entry', 'exit', 'breakout', 'retest']) if (z[key]) z[key] += prior.units;
        z.formingUnits = z.formingUnits.map(n => n + prior.units);
        z.extensions = z.extensions.map(n => n + prior.units);
        for (const p of z.penRelations) p.number += penOffset;
        for (const p of z.retestRelations || []) p.number += penOffset;
      }
      for (const u of units) {
        u.number += prior.units;
        if (level) { u.firstPen += penOffset; u.lastPen += penOffset; }
      }
      prior.units += units.length;
      prior.centers += centers.length;
    }
    for (const field in part) for (const item of part[field]) result[field].push(item);
  }

  function calculate(bars, options, cache) {
    const { start = 0, forming = false } = options;
    const rule = options.rule === 'old' ? 'old' : 'new';
    const result = { version: VERSION, start, rule, forming: !!forming, merged: [],
      fractals: [], pens: [], segments: [], centers: [], overlaps: [], turns: [], signals: [], comparisons: [] };
    if (!Array.isArray(bars) || !Number.isInteger(start) || start < 0 || start >= bars.length) return result;
    const begin = Math.max(0, start - 2), end = bars.length - 1;
    let closed = forming ? end - 1 : end;
    // 跨桶的临时分钟合成可能同时覆盖多根。即使上一桶的时间已过也等待正式行情。
    while (closed >= begin && (bars[closed]?.partial || bars[closed]?.incomplete)) closed--;
    result.closed = closed;
    result.forming = closed < end;
    const prev = cache?.result;
    const reusable = prev && prev.start === start && prev.rule === rule;
    const gaps = [];
    let dirty = reusable ? Math.min(cache.end, end) + 1 : begin;
    let indicatorDirty = dirty;
    for (let i = begin; i <= end; i++) {
      const b = bars[i];
      if (!finite(b?.low) || !finite(b.high) || b.low > b.high) {
        result.invalidAt = i; // 不跨越坏数据造一笔。
        return result;
      }
      // 已有但缺数的桶本身不能参与分析。若缺少整根柱，断点位于相邻两根
      // 实际柱之间，保留它们各自的价格和原始下标。冻结线沿用当时的断点。
      if (b.incomplete || (i < closed && b.partial)) gaps.push({at:i, skip:true});
      else if (i > begin && (b.gapBefore ?? options.isGap?.(bars[i-1], b))) gaps.push({at:i, skip:false});
      if (cache) {
        const old = cache.input[i];
        if (i < dirty && (old.high !== b.high || old.low !== b.low || old.partial !== !!b.partial)) dirty = i;
        if (i < indicatorDirty && (old.macd_hist !== b.macd_hist || old.macd_dif !== b.macd_dif)) indicatorDirty = i;
      }
    }
    // 时间、标签口径或交易时段更正可能只改变连续性，OHLC 和指标完全不变。
    result.gaps = gaps;
    const samePrice = reusable && dirty > end && cache.end === end && prev.closed === closed &&
      gaps.length === prev.gaps.length && gaps.every((g,i)=>g.at===prev.gaps[i].at && g.skip===prev.gaps[i].skip);
    if (samePrice && indicatorDirty > end) return prev;
    const source = {bars, start, closed, rule};
    let part;
    if (gaps.length) {
      const counts = [];
      let from = begin;
      for (const {at, skip} of [...gaps, {at:end+1}]) {
        if (from < at) {
          const run = analyzeRange(source, from, at - 1, {penOffset: result.pens.length});
          appendRange(result, run, counts);
        }
        if (skip) result.merged.push({ ...rawGroup(bars[at], at, 0), gap: true });
        from = skip ? at+1 : at;
      }
    } else {
      part = analyzeRange(source, begin, end, {cache: reusable ? cache : null, dirty, samePrice});
      Object.assign(result, part.structures);
    }
    if (cache) {
      if (!reusable) cache.input = [];
      cache.input.length = bars.length;
      for (let i = Math.min(indicatorDirty, dirty); i <= end; i++) {
        const { high, low, macd_hist, macd_dif } = bars[i];
        cache.input[i] = { high, low, macd_hist, macd_dif, partial: !!bars[i].partial };
      }
      Object.assign(cache, { knownAt: part?.knownAt, end, result, levels: part?.levels });
    }
    return result;
  }

  function analyze(bars, options = {}) { return calculate(bars, options, null); }

  function createAnalyzer() {
    const cache = { input: [] };
    return (bars, options = {}) => calculate(bars, options, cache);
  }

  return { VERSION, analyze, createAnalyzer, findSegments, findCenters, divergences };
});
