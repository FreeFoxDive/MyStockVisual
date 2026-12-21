/* QM1 data never leaves this worker except for explicitly selected bars. */
'use strict';
const LIMIT = 256 * 1024;
const dayText = d => new Date(d * 86400000).toISOString().slice(0, 10);
const gbk = new TextDecoder('gb18030', {fatal: true});
const fail = message => { throw new Error(message); };
const send = (kind, value) => self.postMessage({kind, value});
const dayNo = s => Date.parse(s + 'T00:00Z') / 86400000;
let directory, ack;
async function block(file, offset, size) {
  if (size > LIMIT || offset < 0 || offset + size > file.size) fail('位置越界或文件截断');
  const data = await file.slice(offset, offset + size).arrayBuffer();
  if (data.byteLength !== size) fail('文件读取不完整，请重新选择');
  return new DataView(data);
}
const field = (v, i) => gbk.decode(new Uint8Array(v.buffer, i, 12)).split('\0')[0].trim();

async function inspect(files, cached=[], indexOnly=false) {
  const result = new Map();
  let count = 0;
  for (const [index,file] of files.entries()) {
    if (cached[index]) {
      count+=cached[index].length;
      if (count>20000) fail('单批最多 20,000 个标的块');
      for (const {symbol,...part} of cached[index]) {
        const parts=result.get(symbol) || [];
        parts.push({...part,file,cached:true});
        result.set(symbol,parts);
      }
      continue;
    }
    const head = await block(file, 0, 12);
    const total = head.getUint32(8, true);
    count += total;
    if (head.getInt32(0, true) !== -33 || head.getUint32(4, true) !== 257 ||
        !total || count > 20000 || file.size < 12 + 60 * total) fail('无法识别的 QM1 版本、文件截断或超过 20,000 个标的块');
    const seen = new Set();
    let offset = 12;
    for (let i = 0; i < total; i++) {
      const v = await block(file, offset, 32);
      const key = field(v, 0), name = field(v, 12), rows = v.getUint32(24, true);
      if (!/^(SH|SZ|BJ)\d{6}$/.test(key) || !rows || seen.has(key)) fail('QM1 代码、记录数或目录重复异常');
      seen.add(key);
      const symbol = key.slice(2) + '.' + key.slice(0, 2);
      offset += 28;
      const end = offset + rows * 32;
      const first = v.getUint32(28, true), last = (await block(file, end - 32, 4)).getUint32(0, true);
      if (first > last || first < 631152000 || last > 4102444800) fail('标的时间边界无效 ' + key);
      const parts = result.get(symbol) || [];
      parts.push({file, offset, rows, first, last, name});
      result.set(symbol, parts);
      offset = end;
      if (i % 100 === 0) send('progress', file.name + ' · 读取标的 ' + (i + 1) + ' / ' + total);
    }
    if (offset !== file.size) fail('QM1 尾部与记录数不匹配');
  }
  if (indexOnly) {
    const entries=[];
    for (const [symbol,[{file,...part}]] of result) entries.push({symbol,...part});
    send('index',entries);
    return;
  }
  const entries = [];
  for (const [symbol, parts] of result) {
    parts.sort((a, b) => a.first - b.first);
    const first = parts[0].first, last = Math.max(...parts.map(p => p.last));
    entries.push({symbol, type:assetType(symbol), name: parts[parts.length - 1].name, start: dayText(first / 86400),
      end: dayText(last / 86400), count: parts.reduce((s, p) => s + p.rows, 0)});
  }
  directory = result;
  send('catalog', entries.sort((a, b) => a.symbol.localeCompare(b.symbol)));
}

// One symbol at a time. Keep only day counts and up to 12 samples per result.
function assetType(symbol) {
  const [code, market] = symbol.split('.');
  if ((market === 'SH' && /^(600|601|603|605|688|689)/.test(code))
      || (market === 'SZ' && /^(000|001|002|003|300|301)/.test(code))
      || market === 'BJ') return 'A 股';
  if (market === 'SH' && code.startsWith('000') || market === 'SZ' && code.startsWith('399')) return '指数';
  if (market === 'SH' && /^5[01]/.test(code) || market === 'SZ' && /^1[58]/.test(code)) return '基金 / ETF';
  if (market === 'SH' && code.startsWith('58') || market === 'SZ' && code.startsWith('03')) return '权证';
  return '其他';
}

// size/mtime identify unchanged files during directory scans. Before using a
// cached byte offset, also confirm its actual market, code and record count.
async function verifyHeader(part,symbol) {
  if (!part.cached) return;
  const header=await block(part.file,part.offset-28,28);
  if (field(header,0)!==symbol.slice(-2)+symbol.slice(0,6) || header.getUint32(24,true)!==part.rows)
    fail('原包与索引不一致，请移除索引并重新扫描目录');
}
async function scan({days}) {
  const calendar = days.map(dayNo), global = new Map(), items = [];
  let rows = 0;
  for (const [symbol, parts] of directory) {
    const daily = new Map(), type = assetType(symbol);
    let prev = 0, errors = 0, zero = 0, order = 0, first = Infinity, last = 0;
    for (const part of parts) {
      await verifyHeader(part,symbol);
      for (let i = 0; i < part.rows; i += LIMIT / 32) {
        const data = await block(part.file, part.offset + i * 32, Math.min(LIMIT, (part.rows - i) * 32));
        for (let j = 0; j < data.byteLength; j += 32) {
          const t = data.getUint32(j, true), d = Math.floor(t / 86400);
          const o = data.getFloat32(j + 4, true), h = data.getFloat32(j + 8, true);
          const l = data.getFloat32(j + 12, true), c = data.getFloat32(j + 16, true);
          const v = data.getFloat32(j + 20, true), a = data.getFloat32(j + 24, true);
          const m = t % 86400 / 60;
          if (t % 60 || !(m >= 570 && m <= 690 || m > 780 && m <= 900)
              || !(l > 0 && o >= l && c >= l && o <= h && c <= h && h <= 1e12)
              || !(v >= 0 && a >= 0 && v <= 1e24 && a <= 1e24)) errors++;
          if (t <= prev) order++;
          if (!v && !a && l === h) zero++;
          prev = t;
          first = Math.min(d, first);
          last = Math.max(d, last);
          daily.set(d, (daily.get(d) || 0) + Number(m !== 570));
          rows++;
        }
      }
    }
    const missing = calendar.filter(d => !daily.has(d));
    const short = [];
    for (const [day, n] of daily) {
      if (!global.has(day)) global.set(day, {total:0,SH:0,SZ:0,BJ:0});
      const g = global.get(day);
      g.total++;
      if (type === 'A 股') g[symbol.slice(-2)]++;
      if (n !== 240) short.push(dayText(day));
    }
    items.push({symbol, type, name: parts[parts.length - 1].name, start: dayText(first), end: dayText(last),
      days: daily.size, missed: missing.length, gaps: missing.filter(d => d >= first && d <= last).length,
      sample: missing.filter(d => d >= first && d <= last).slice(0, 12).map(dayText),
      short: short.length, errors, zero, order});
    if (items.length % 10 === 0) send('progress', '校验行情 ' + items.length + ' / ' + directory.size);
  }
  const missing = calendar.filter(d => !global.has(d)).map(dayText);
  const dates = Array.from(new Set([...calendar, ...global.keys()])).sort((a, b) => a - b);
  const daily = dates.map(d => {
    const g = global.get(d);
    return g ? [dayText(d), g.total, g.SH, g.SZ, g.BJ] : [dayText(d), 0, 0, 0, 0];
  });
  send('report', {items, rows, missing, daily, covered:global.size, expected: days.length});
}

async function emit(data) {
  if (data.byteLength > LIMIT) fail('分块超过大小限制');
  return new Promise(resolve => {
    ack = resolve;
    self.postMessage({kind: 'part', value: data}, [data]);
  });
}

async function extract({symbol, start, end}) {
  const parts = directory && directory.get(symbol);
  if (!parts) fail('所选文件中未找到 ' + symbol);
  const lo = dayNo(start) * 86400, hi = (dayNo(end) + 1) * 86400;
  let total = 0;
  for (const part of parts) {
    if (part.last < lo || part.first >= hi) continue;
    await verifyHeader(part,symbol);
    // Check every timestamp for this symbol, so bad ordering cannot hide misplaced rows.
    let prev = 0;
    for (let i = 0; i < part.rows; i += LIMIT / 32) {
      const data = await block(part.file, part.offset + i * 32, Math.min(LIMIT, (part.rows - i) * 32));
      let from = -1, to = 0, nextYear = 0;
      for (let j = 0; j < data.byteLength; j += 32) {
        const t = data.getUint32(j, true);
        if (t <= prev) fail('原文件时间倒序或重复，请检查 ' + symbol);
        prev = t;
        if (t < lo || t >= hi) continue;
        // A stored part never spans two years. Removing one cache year can
        // therefore delete whole buffers without parsing another year's data.
        if (from < 0 || t >= nextYear) {
          if (from >= 0) {
            total += (j - from) / 32;
            await emit(data.buffer.slice(from,j));
          }
          from = j;
          nextYear = Date.UTC(new Date(t*1000).getUTCFullYear()+1,0,1)/1000;
        }
        to = j + 32;
      }
      if (from >= 0) {
        total += (to - from) / 32;
        await emit(from === 0 && to === data.byteLength ? data.buffer : data.buffer.slice(from, to));
      }
    }
  }
  if (!total) fail('这个区间内没有记录');
  send('done', total);
}

function clock(day, time, shift) {
  const date = day.match(/^(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})$/);
  const hm = time.match(/^(\d{1,2}):?(\d{2})(?::?00)?$/);
  if (!date || !hm || +hm[1] > 23 || +hm[2] > 59) return NaN;
  const iso = date.slice(1).join('-'), d = dayNo(iso);
  if (!Number.isFinite(d) || dayText(d) !== iso) return NaN;
  return d * 86400 + (+hm[1] * 60 + +hm[2] + shift) * 60;
}

function split(line) {
  const fields = line.includes(',') ? line.split(',') : line.includes('\t') ? line.split('\t') : line.split(/\s+/);
  return fields.map(v => v.trim().replace(/^"|"$/g, ''));
}

async function* lines(file, encoding) {
  const decoder = new TextDecoder(encoding, {fatal: true});
  let carry = '';
  for (let p = 0; p < file.size; p += LIMIT) {
    const bytes = await block(file, p, Math.min(LIMIT, file.size - p));
    const text = carry + decoder.decode(bytes, {stream: true});
    const parts = text.split(/\r?\n/);
    carry = parts.pop();
    if (carry.length > 4096) fail('单行过长，请使用分行文本');
    for (const line of parts) {
      if (line.length > 4096) fail('单行过长，请使用分行文本');
      yield line.trim();
    }
  }
  yield (carry + decoder.decode()).trim();
}

const encoder = new TextEncoder();
async function textRows({files, encoding, columns, cumulative, start, end, period, startClock, symbol}) {
  const fields = columns.split(/[,，\s]+/).map(Number);
  if (fields.length !== 8 || fields.some(i => !Number.isInteger(i) || i < 0 || i > 128)
      || [0, 2, 3, 4, 5].some(i => !fields[i])) fail('请给出日期、时间、开、高、低、收、量、额的列号');
  const shift = startClock ? parseInt(period, 10) : 0;
  let batch = [], total = 0, lastDay, lastBatchYear, previousVolume, previousAmount;
  for (const file of files) {
    let n = 0, started = false;
    for await (const line of lines(file, encoding)) {
      n++;
      if (!line || /^数据来源/.test(line)) continue;
      const bad = () => fail(file.name + ' 第 ' + n + ' 行格式有误，请核对编码和列号');
      const cols = split(line);
      const values = fields.map(i => i ? cols[i - 1] : '');
      const joined = values[0] || '';
      if (!started && n < 5 && !/^\d{4}[-/.]?\d{2}[-/.]?\d{2}/.test(joined)) {
        const headerCode = line.match(/^(\d{6})\s/);
        if (headerCode && headerCode[1] !== symbol.slice(0, 6)) fail('文本标题与标的代码不同');
        continue;
      }
      started = true;
      let day = joined, time = values[1];
      if (!fields[1]) {
        const m = day.match(/^(\d{4}[-/.]?\d{2}[-/.]?\d{2})[ T]?(.+)$/);
        if (!m) bad();
        [, day, time] = m;
      }
      const t = clock(day, time || '', shift);
      if (!Number.isFinite(t)) bad();
      const iso = dayText(t / 86400);
      if (iso < start || iso > end) continue;
      const nums = values.slice(2).map((v, i) => {
        if (i >= 4 && !v) return null;
        if (!v || !Number.isFinite(Number(v))) bad();
        return Number(v);
      });
      if (cumulative) {
        const [v, a] = nums.slice(4);
        if (lastDay === iso) {
          // A missing baseline leaves this interval unknown. The current
          // cumulative value can still serve as the next interval's baseline.
          nums[4] = v == null || previousVolume == null ? null : v - previousVolume;
          nums[5] = a == null || previousAmount == null ? null : a - previousAmount;
        }
        lastDay = iso;
        previousVolume = v;
        previousAmount = a;
      }
      if (batch.length && lastBatchYear!==iso.slice(0,4)) {
        await emit(encoder.encode(JSON.stringify(batch)).buffer);
        batch = [];
      }
      lastBatchYear=iso.slice(0,4);
      batch.push([t, ...nums]);
      total++;
      if (batch.length === 1024) {
        await emit(encoder.encode(JSON.stringify(batch)).buffer);
        batch = [];
      }
    }
  }
  if (batch.length) await emit(encoder.encode(JSON.stringify(batch)).buffer);
  if (!total) fail('没有选段记录，请核对日期或字段');
  send('done', total);
}

self.onmessage = async event => {
  const job = event.data;
  try {
    if (job.kind === 'ack' && ack) { ack(); ack = null; }
    else if (job.kind === 'catalog') await inspect(job.files,job.indexes);
    else if (job.kind === 'index') await inspect([job.file],[],true);
    else if (job.kind === 'scan') await scan(job);
    else if (job.kind === 'extract') await extract(job);
    else if (job.kind === 'text') await textRows(job);
  } catch (error) {
    send('error', error.message || '无法解析文件');
  }
};
