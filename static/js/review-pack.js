/* Visual review files. A bounded JSON header and length-prefixed blocks. No archive extraction. */
(function (root) {
  'use strict';
  const blockSize = 768 * 1024, maxHeader = 850000, maxParts = 1024;
  const limit = doc => (doc.type === 'image' ? 24 : 96) * 1024 ** 2;
  const magic = new TextEncoder().encode('VREVIEW\x01');
  const decoder = new TextDecoder('utf-8', {fatal:true});
  const periods = new Set(['1m','5m','15m','30m','60m','1d','1w','1M']);
  const tools = new Set(('line arrow ray horizontal vertical rect ellipse macdEllipse polyline channel fibonacci ' +
    'regression zone pivot measure long short prediction pen marker text bubble label mosaic mask').split(' '));
  const fields = ('schema type title name symbol period targetPeriod capturedAt adjust volumeUnit amountUnit ' +
    'tags notes favorite objects indicators maPeriods bollParams macdParams logScale padding view startAt attempts ' +
    'practiceMode startBlind blindUntil timestamp_phase timestamp_phases trading_sessions warmupCloses ' +
    'start end incomplete finalBar warm length tail chanLines chanMode chanVersion').split(' ');
  const text = (value,n) => typeof value === 'string' && value.length <= n;
  const record = v => v !== null && typeof v === 'object' && !Array.isArray(v);
  const integer = (v,lo,hi) => Number.isInteger(v) && v>=lo && v<=hi;
  const number = v => Number.isFinite(v) && Math.abs(v)<1e20;
  const time = v => {
    if (!text(v,19) || !/^\d{4}-\d\d-\d\d(?: (?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)?$/.test(v)) return false;
    const date=new Date(v.slice(0,10)+'T00:00Z');
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0,10)===v.slice(0,10);
  };
  const check = (ok,message='复盘包内容无效') => { if (!ok) throw Error(message); };
  // Reject deeply nested metadata before passing it to the editor or structured clone.
  function checkTree(value,depth=0) {
    if (value===null || typeof value!=='object') return;
    check(depth<=5);
    for (const key of Object.keys(value)) {
      check(key!=='__proto__' && key!=='constructor' && key!=='prototype');
      checkTree(value[key],depth+1);
    }
  }

  // 分钟柱可以按起点或终点标记。实际观察时间必须在同一天、相差至多一个周期。
  function validThrough(period,date,through) {
    return period?.endsWith('m') && time(date) && date.length===16 && time(through) && through.length===16 &&
      date.slice(0,10)===through.slice(0,10) &&
      Math.abs(Date.parse(date.replace(' ','T')+'Z')-Date.parse(through.replace(' ','T')+'Z'))<=parseInt(period,10)*60000;
  }

  function checkBar(b,period) {
    check(record(b) && time(b.time) && [b.open,b.high,b.low,b.close].every(number) &&
      b.low<=Math.min(b.open,b.close) && b.high>=Math.max(b.open,b.close), 'K 线时间或价格无效');
    check([b.volume,b.amount].every(v=>v==null || (number(v) && v>=0)), '成交量额无效');
    const keys=Object.keys(b);
    if ('through' in b) check(validThrough(period,b.time,b.through),'行情截止时间无效');
    check(keys.length<=120 && keys.every(k=>k==='time' || k==='through' ||
      (/^[a-z][a-z0-9_]{0,39}$/i.test(k) && k!=='constructor' && k!=='prototype' &&
        (b[k]===null || number(b[k]) || typeof b[k]==='boolean'))),
      '行情字段无效');
  }

  function checkFrozenGaps(line,period) {
    const invalid='缠论冻结断点无效';
    const valid=t=>time(t) && t.length===(period?.endsWith('m')?16:10);
    check(valid(line.until) && !('missingRanges' in line) && Array.isArray(line.frozenGaps) &&
      integer(line.frozenGaps.length,1,100000),invalid);
    const drawings=typeof module==='object'?require('./drawings.js'):root.Drawings;
    const slot=t=>drawings.periodBucket(t,period) ?? t;
    const until=slot(line.until);
    let previous='';
    for (const gap of line.frozenGaps) {
      check(Array.isArray(gap) && (gap.length===1 || gap.length===2) && gap.every(valid),invalid);
      const left=slot(gap[0]),right=slot(gap.at(-1));
      // 两个相邻开区间可共用实际柱，单点不能重复或与已有区间重叠。
      check(right<=until && (gap.length===1 ? left>previous : left>=previous && right>left),invalid);
      previous=right;
    }
  }

  function checkFrozenBars(line,period) {
    const legacy='frozenMinutes' in line;
    const rows=legacy ? line.frozenMinutes : line.frozenBars;
    const minute=period?.endsWith('m');
    // 部分预判柱尚无正式槽，数量不能受当前回放根数限制。旧版只记录有 through 的行。
    check(line.partialFrom && Array.isArray(rows) && integer(rows.length,1,100000) &&
      (legacy ? minute && !('frozenBars' in line) :
        rows[0]?.[0]===line.partialFrom && rows.at(-1)?.[0]===line.until),'缠论冻结范围无效');
    let lastDate='', lastTime='';
    for (const row of rows) {
      check(Array.isArray(row) && (row.length===6 || (!legacy && row.length===5)),'缠论冻结行情无效');
      const [date,high,low,hist,dif,through]=row;
      check(time(date) && date.length===(minute?16:10) && date>lastDate &&
        date>=line.partialFrom && date<=line.until && number(high) && number(low) && high>=low &&
        [hist,dif].every(v=>v===null || number(v)),'缠论冻结行情无效');
      if (row.length===6) {
        check(validThrough(period,date,through) && through>lastTime,'缠论冻结分钟无效');
        lastTime=through;
      }
      lastDate=date;
    }
  }

  function checkFrozenContext(line,period) {
    const invalid='缠论冻结上下文无效', minute=period?.endsWith('m');
    const valid=t=>time(t) && t.length===(minute?16:10);
    check(valid(line.until) && valid(line.start),invalid);
    if ('frozenPrefix' in line) {
      const drawings=typeof module==='object'?require('./drawings.js'):root.Drawings;
      const slot=t=>drawings.periodBucket(t,period) ?? t;
      const list=line.frozenPrefix;
      check(Array.isArray(list) && list.length<=2 && list.every((t,i)=>
        valid(t) && slot(t)<slot(line.start) && (!i || slot(list[i-1])<slot(t))),invalid);
    }
    if ('frozenJoins' in line) {
      const list=line.frozenJoins;
      check(minute && Array.isArray(list) && list.length<=100000 && list.every((pair,i)=>
        Array.isArray(pair) && pair.length===2 && pair.every(valid) &&
        pair[0]<pair[1] && pair[1]<=line.until && (!i || list[i-1][1]<=pair[0])),invalid);
    }
  }

  function checkFrozenOverrides(line,period) {
    const invalid='缠论已收盘冻结行情无效', rows=line.frozenOverrides;
    const valid=t=>time(t) && t.length===(period?.endsWith('m')?16:10);
    check(valid(line.until) && (!line.partialFrom || valid(line.partialFrom)) &&
      Array.isArray(rows) && integer(rows.length,1,100000),invalid);
    const drawings=typeof module==='object'?require('./drawings.js'):root.Drawings;
    const slot=t=>drawings.periodBucket(t,period) ?? t;
    const end=slot(line.until), partial=line.partialFrom && slot(line.partialFrom);
    let previous='';
    for (const row of rows) {
      check(Array.isArray(row) && row.length===5 && valid(row[0]),invalid);
      const [date,high,low,hist,dif]=row, key=slot(date);
      // 可包含起点左侧的预热数据和续播页，不能与冻结时未收盘的范围重叠。
      check(key>previous && key<=end && (!partial || key<partial) && number(high) && number(low) &&
        high>=low && [hist,dif].every(v=>v===null || number(v)),invalid);
      previous=key;
    }
  }

  function checkChanBoxes(boxes,period) {
    const invalid='缠论逐框设置无效';
    const valid=t=>{
      if (period==='1M') return t.length===7 && time(t+'-01');
      if (!time(t) || t.length!==(period?.endsWith('m')?16:10)) return false;
      return period!=='1w' || new Date(t+'T00:00Z').getUTCDay()===1;
    };
    check(record(boxes),invalid);
    for (const [key,style] of Object.entries(boxes)) {
      const [rule,level,...slots]=key.split('|',6);
      check(['new','old'].includes(rule) && /^(0|[1-9]\d?)$/.test(level) &&
        slots.length===3 && slots.every(valid) && slots[0]<slots[1] && slots[1]<slots[2] &&
        record(style) && Object.keys(style).length && Object.entries(style).every(([k,v])=>
          k==='hidden'?v===true:k==='color' && text(v,7) && /^#[\da-f]{6}$/i.test(v)),invalid);
    }
  }

  function checkMacd(o, image) {
    check(!image && o.id!=='@missing' && periods.has(o.period) &&
      ['range','wave','both'].includes(o.mode) && ['red','green'].includes(o.color) &&
      (!('reverse' in o) || typeof o.reverse==='boolean') &&
      ['forward','hfq','none'].includes(o.adjust) && time(o.start) && time(o.end) && o.start<=o.end &&
      record(o.refs) && Object.entries(o.refs).every(([k,v])=>
        ['red','green'].includes(k) && text(v,128) && v && v!==o.id) &&
      Object.keys(o).every(k=>['id','type','period','adjust','mode','color','start','end','refs','reverse',
        'hidden','locked','practice','progress'].includes(k)), 'MACD 统计椭圆无效');
  }

  function checkObjects({objects,period,warm}, image) {
    check(Array.isArray(objects) && objects.length<=300, '最多保存 300 个图形');
    const ids=new Set();
    for (const o of objects) {
      check(record(o) && text(o.id,128) && o.id && !ids.has(o.id) && tools.has(o.type) && text(o.text??'',300));
      ids.add(o.id);
      if (o.type==='macdEllipse') checkMacd(o,image);
      else check(Array.isArray(o.points) && integer(o.points.length,1,4096));
      for (const p of o.points || []) {
        check(record(p) && number(p.price) && (image ? number(p.time) : time(p.time)) &&
          number(p.offset??0) && number(p.index??0) && text(p.panel??'',20), '绘图坐标无效');
      }
      if ('sourcePivot' in o) {
        check(!image && o.type==='pivot' && o.sourcePivot===true && !o.practice &&
          o.period===period && o.points.length===2,'中枢原图来源无效');
      }
      if ('pivotThrough' in o) {
        check(o.sourcePivot && validThrough(period,o.points.map(p=>p.time).sort().at(-1),o.pivotThrough),
          '中枢取证时间无效');
      }
      if ('pivotLeft' in o) {
        check(!image && o.type==='pivot' && o.reference && o.locked && !o.practice && o.period===period &&
          o.points.length===2 && Math.min(o.points[0].index,o.points[1].index)===0 &&
          number(o.pivotLeft) && o.pivotLeft>=-warm && o.pivotLeft<0, '中枢左侧预热范围无效');
      }
      const style=o.style??{};
      check(record(style) && [style.color,style.bg].every(s=>s==null || (text(s,64) && /^[\w#.,%() -]+$/.test(s))));
      check(['solid','dashed','dotted'].includes(style.dash??'solid'));
      for (const k of ['opacity','width','size']) if (style[k]!=null)
        check(number(style[k]) && style[k]>=0 && style[k]<=(k==='opacity'?1:256));
      check(['hidden','locked','reference'].every(k=>!(k in o) || typeof o[k]==='boolean') &&
        text(o.group??'',128) && text(o.practice??'',64) && integer(o.progress??0,0,100000) &&
        (!o.period || periods.has(o.period)));
    }
  }

  function validate(doc) {
    check(record(doc) && doc.schema===1 && ['image','interval'].includes(doc.type), '不支持的复盘包版本');
    for (const [k,n] of Object.entries({title:100,symbol:40,name:100,period:12,tags:200,notes:20000,
      source:150,adjust:30,volumeUnit:16,amountUnit:16,start:32,end:32,capturedAt:64,blindUntil:32}))
      check(text(doc[k]??'',n),'稿件字段无效或过长');
    check(doc.title?.trim(),'请填写复盘标题');
    check(['favorite','incomplete','logScale','startBlind'].every(k=>!(k in doc) || typeof doc[k]==='boolean'));
    check([doc.warm,doc.length,doc.tail].every(n=>integer(n,0,100000)) && doc.warm<=5000);
    const total=doc.length+doc.tail, image=doc.type==='image';
    checkObjects(doc,image);
    if ('chanMode' in doc) check(['off','source','new','old'].includes(doc.chanMode));
    if ('chanVersion' in doc) check(!image && integer(doc.chanVersion,1,2),'不支持的缠论算法版本');
    if ('chanLines' in doc) {
      check(!image && Array.isArray(doc.chanLines) && doc.chanLines.length<=500);
      for (const line of doc.chanLines) {
        check(record(line) && time(line.start) && (!line.until || time(line.until)) &&
          (line.partialFrom===undefined || (time(line.partialFrom) && time(line.until) && line.partialFrom<=line.until)) &&
          (line.macdPending===undefined || (line.macdPending===true && !!line.partialFrom)) &&
          ['old','new'].includes(line.rule) && Object.keys(line).every(k=>
            ['start','until','partialFrom','macdPending','missingRanges','frozenGaps','frozenMinutes','frozenBars',
              'frozenPrefix','frozenJoins','frozenOverrides','rule','color','width','levels','show','boxes'].includes(k)), '缠论折线设置无效');
        if ('boxes' in line) checkChanBoxes(line.boxes,doc.period);
        if ('frozenPrefix' in line || 'frozenJoins' in line) checkFrozenContext(line,doc.period);
        if ('frozenGaps' in line) checkFrozenGaps(line,doc.period);
        if ('frozenOverrides' in line) checkFrozenOverrides(line,doc.period);
        if ('frozenBars' in line || 'frozenMinutes' in line) checkFrozenBars(line,doc.period);
        if ('missingRanges' in line) {
          const n=doc.warm+total;
          check(time(line.until) && Array.isArray(line.missingRanges) && line.missingRanges.length<=n &&
            line.missingRanges.every((range,i)=>Array.isArray(range) && range.length===2 &&
              integer(range[0],i?line.missingRanges[i-1][1]:0,n-1) && integer(range[1],range[0]+1,n)),
            '缠论冻结缺数范围无效');
        }
        check(!line.show || (record(line.show) && Object.values(line.show).every(v=>typeof v==='boolean')));
        check(!line.levels || (Array.isArray(line.levels) && line.levels.every(n=>integer(n,1,100))));
        check(!line.color || (text(line.color,7) && /^#[\da-f]{6}$/i.test(line.color)));
      }
    }
    check(Array.isArray(doc.attempts??[]) && (doc.attempts?.length??0)<=500);
    if ('trading_sessions' in doc) {
      check(record(doc.trading_sessions),'交易时段无效');
      for (const [day,sessions] of Object.entries(doc.trading_sessions)) {
        check(day.length===10 && time(day) && Array.isArray(sessions) && integer(sessions.length,1,2)
          && sessions.every((pair,i)=>Array.isArray(pair) && pair.length===2 &&
            integer(pair[0],i ? sessions[i-1][1] : 0,1439) && integer(pair[1],pair[0]+1,1440)),
          '交易时段无效');
      }
    }
    if ('warmupCloses' in doc) check(Array.isArray(doc.warmupCloses) && doc.warmupCloses.length<=249 &&
      doc.warmupCloses.every(close=>Number.isFinite(close) && close>0),'预热收盘价无效');
    if (image) {
      check(!total && !doc.warm && !doc.practiceMode && !doc.attempts?.length);
      return;
    }
    const validPeriod = p => p===doc.period || (doc.period.endsWith('m') && periods.has(p) &&
      (p==='1d' || (p.endsWith('m') && parseInt(p,10)%parseInt(doc.period,10)===0)));
    check(doc.symbol && periods.has(doc.period) && validPeriod(doc.targetPeriod??doc.period) &&
      doc.length && total<=100000 && integer(doc.startAt??1,1,total),'行情周期、根数或起点无效');
    for (const run of doc.attempts || []) check(record(run) && text(run.key,64) && run.key && validPeriod(run.period)
      && integer(run.cursor,1,total) && integer(run.start,1,total),'练习进度无效');
    const mode=doc.practiceMode;
    if (mode!=null) check(record(mode) && typeof mode.blind==='boolean' && integer(mode.cursor,1,total) &&
      doc.attempts?.some(r=>r.key===mode.key),'盲练记录无效');
    check(record(doc.indicators??{}) && Object.values(doc.indicators??{}).every(v=>typeof v==='boolean'));
    check(Array.isArray(doc.maPeriods??[]) && (doc.maPeriods?.length??0)<=32 &&
      (doc.maPeriods??[]).every(n=>integer(n,1,2000)));
    for (const [params,keys] of [[doc.macdParams,['fast','slow','signal']],[doc.bollParams,['n']]]) {
      if (params!=null) check(record(params) && keys.every(k=>integer(params[k],1,2000)));
    }
    if (doc.bollParams) check(number(doc.bollParams.k) && doc.bollParams.k>0);
    check(integer(doc.padding??15,0,100) && integer(doc.view?.span??1,1,5000) && integer(doc.view?.offset??0,0,total));
    const phases=['start','end','end_with_auction'];
    if (doc.timestamp_phase!=null) check(phases.includes(doc.timestamp_phase));
    if (doc.timestamp_phases!=null) check(record(doc.timestamp_phases) &&
      Object.entries(doc.timestamp_phases).every(([k,v])=>time(k) && phases.includes(v)));
    if (doc.finalBar) checkBar(doc.finalBar,doc.period);
  }

  function metadata(payload,portable=false) {
    const doc={};
    for (const k of fields) if (payload[k]!==undefined) doc[k]=payload[k];
    doc.schema=1;
    doc.objects ||= [];
    doc.title=(doc.title || [doc.name || doc.symbol,doc.type==='image'?'截图标注':'区间复盘'].filter(Boolean).join(' ')).trim();
    doc.warm=payload.warmup?.length || 0;
    doc.length=payload.bars?.length || 0;
    doc.tail=payload.future?.length || 0;
    doc.source=portable ? 'snapshot' : payload.source;
    // openSet explicitly supplies false for an authenticated server dataset.
    // Missing provenance cannot be inferred from the symbol or display label.
    if (!portable && doc.type==='interval' && payload.datasetId && typeof payload.localHistory==='boolean') {
      check(typeof payload.datasetId==='string' && /^[a-f0-9]{32}$/.test(payload.datasetId),'历史数据集编号无效');
      doc.datasetId=payload.datasetId;
      doc.localHistory=payload.localHistory;
    }
    validate(doc);
    check(new Blob([JSON.stringify(doc)]).size<=maxHeader,doc.chanLines?.length
      ? '缠论冻结行情和批注超过复盘包容量，请隐藏部分折线后重新截取，或减少批注'
      : '批注过多，请拆分稿件');
    return doc;
  }

  // Encode a single bounded block at a time. IndexedDB and the portable format use identical blocks.
  function* pieces(payload) {
    if (payload.type==='image') {
      const image=payload.image;
      check(typeof image==='string' && image.startsWith('data:image/png;base64,') &&
        image.length<=22+limit(payload)*4/3,'底图无效或超过 24 MiB');
      for (let pos=22;pos<image.length;pos+=blockSize/3*4) {
        const raw=atob(image.slice(pos,pos+blockSize/3*4));
        const bytes=new Uint8Array(raw.length);
        for (let j=0;j<bytes.length;j++) bytes[j]=raw.charCodeAt(j);
        yield new Blob([bytes]);
      }
      return;
    }
    for (const rows of [payload.warmup,payload.bars,payload.future]) {
      if (!rows) continue;
      let n=1536;
      for (let i=0;i<rows.length;) {
        const blob=new Blob([JSON.stringify(rows.slice(i,i+n))]);
        if (blob.size>blockSize) {
          check(n>1,'单根行情数据过大');
          n=Math.floor(n/2);
          continue;
        }
        yield blob;
        i+=n;
      }
    }
  }

  function* blocks(payload) {
    let bytes=0,n=0;
    for (const part of pieces(payload)) {
      bytes+=part.size;
      check(++n<=maxParts && bytes<=limit(payload),'快照过大，请拆分稿件');
      yield part;
    }
    check(n>0,'快照为空');
  }
  async function readPng(blobs,signal) {
    signal?.throwIfAborted();
    const png=new Blob(blobs,{type:'image/png'});
    check(png.size>=45 && png.size<=24*1024**2,'PNG 大小异常');
    const head=new DataView(await png.slice(0,24).arrayBuffer());
    const tail=new DataView(await png.slice(-12).arrayBuffer());
    const w=head.getUint32(16),h=head.getUint32(20);
    check(head.getUint32(0)===0x89504e47 && head.getUint32(4)===0x0d0a1a0a &&
      head.getUint32(8)===13 && head.getUint32(12)===0x49484452 && tail.getUint32(0)===0 &&
      tail.getUint32(4)===0x49454e44 && tail.getUint32(8)===0xae426082 &&
      w && h && w<=16384 && h<=16384 && w*h<=32000000,'PNG 格式或尺寸无效');
    signal?.throwIfAborted();
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      const cancel=()=>reader.abort();
      signal?.addEventListener('abort',cancel,{once:true});
      reader.onloadend=()=>signal?.removeEventListener('abort',cancel);
      reader.onabort=()=>reject(signal.reason);
      reader.onload=()=>resolve(reader.result);
      reader.onerror=()=>reject(Error('无法读取截图'));
      reader.readAsDataURL(png);
    });
  }
  async function decode(blob) {
    try { return JSON.parse(decoder.decode(await blob.arrayBuffer())); }
    catch (_) { throw Error('复盘包数据损坏'); }
  }
  function attach(doc,rows) {
    check(rows.length===doc.warm+doc.length+doc.tail,'行情快照不完整');
    doc.warmup=rows.slice(0,doc.warm);
    doc.bars=rows.slice(doc.warm,doc.warm+doc.length);
    doc.future=rows.slice(doc.warm+doc.length);
    return doc;
  }
  async function restore(doc,blobs,signal) {
    signal?.throwIfAborted();
    check(blobs.length && blobs.length<=maxParts && blobs.reduce((n,b)=>n+b.size,0)<=limit(doc),'快照不完整或过大');
    if (doc.type==='image') {
      doc.image=await readPng(blobs,signal);
      return doc;
    }
    const rows=[];
    for (const blob of blobs) {
      signal?.throwIfAborted();
      const part=await decode(blob);
      signal?.throwIfAborted();
      check(Array.isArray(part) && integer(part.length,1,1536) &&
        rows.length+part.length<=doc.warm+doc.length+doc.tail,'行情分块无效');
      for (const bar of part) {
        checkBar(bar,doc.period);
        check(!rows.length || bar.time>rows.at(-1).time,'K 线时间不递增');
        rows.push(bar);
      }
    }
    return attach(doc,rows);
  }

  function length(n) {
    const value=new DataView(new ArrayBuffer(4));
    value.setUint32(0,n);
    return value;
  }
  async function exportPack(payload) {
    const header=new Blob([JSON.stringify(metadata(payload,true))]);
    const parts=[magic,length(header.size),header];
    for (const b of blocks(payload)) parts.push(length(b.size),b);
    return new Blob(parts,{type:'application/octet-stream'});
  }
  async function importPack(file,signal) {
    signal?.throwIfAborted();
    check(file?.size>12 && file.size<=96*1024**2+maxHeader+12+4*maxParts,'复盘包过大或不完整');
    const prefix=new Uint8Array(await file.slice(0,8).arrayBuffer());
    check(magic.every((n,i)=>prefix[i]===n),'文件不是受支持的复盘包');
    let cursor=8;
    async function next(max) {
      signal?.throwIfAborted();
      check(cursor+4<=file.size,'复盘包已截断');
      const bytes=new DataView(await file.slice(cursor,cursor+4).arrayBuffer()).getUint32(0);
      signal?.throwIfAborted();
      cursor+=4;
      check(bytes>0 && bytes<=max && cursor+bytes<=file.size,'复盘分块过大或已截断');
      cursor+=bytes;
      return file.slice(cursor-bytes,cursor);
    }
    const doc=await decode(await next(maxHeader));
    checkTree(doc);
    check(record(doc) && Object.keys(doc).every(k=>fields.includes(k) || k==='source'));
    // Files are detached snapshots. A file cannot select an account, draft, dataset, or network source.
    doc.source='snapshot';
    validate(doc);
    const blobs=[];
    while (cursor<file.size) {
      check(blobs.length<maxParts,'复盘分块过多');
      blobs.push(await next(blockSize));
    }
    return restore(doc,blobs,signal);
  }
  root.ReviewPack={metadata,blocks,restore,readPng,attach,exportPack,importPack};
})(window);
