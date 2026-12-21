/* Browser-only history. No transport or vendor code belongs in this module. */
(function () {
  'use strict';
  const DAY = 86400, PAGE = 2048;
  const stamp = s => Date.parse(s + 'T00:00Z') / 1000;
  const time = t => new Date(t * 1000).toISOString().slice(0,16).replace('T',' ');
  const requireThat = (ok, reason) => { if (!ok) throw Error(reason); };
  const request = op => new Promise((resolve,reject) => {
    op.onsuccess = () => resolve(op.result);
    op.onerror = () => reject(op.error);
  });
  function bounds(start, end) {
    const lo=stamp(start), hi=stamp(end)+DAY;
    requireThat(hi > lo && hi-lo <= (366*5+1)*DAY, '请选择有效区间，每次最多五年');
    return [lo,hi];
  }
  function* unpack(data, format) {
    requireThat(data.byteLength && data.byteLength<=256*1024, '无效的行情块');
    if (format==='QM1') {
      requireThat(data.byteLength % 32 === 0, 'QM1 行情不完整');
      const view=new DataView(data);
      for (let i=0;i<data.byteLength;i+=32) {
        yield [view.getUint32(i,true), ...[4,8,12,16,20,24].map(p=>view.getFloat32(i+p,true))];
      }
    } else {
      const rows=JSON.parse(new TextDecoder().decode(data));
      requireThat(rows.length>0 && rows.length<=1024, '文本分块大小有误');
      yield* rows;
    }
  }
  function check(row, lo, hi, step) {
    const [t,o,h,l,c,v,a]=row, m=t%DAY/60;
    requireThat(Number.isInteger(t) && t>=lo && t<hi && t%60===0 &&
      (m===570 || (m>570 && m<=690 || m>780 && m<=900) && (m-(m<=690?570:780))%step===0),
      '时间不在所选区间或交易时段内，请核对源周期和标时');
    if (![o,h,l,c].every(x=>Number.isFinite(x) && x>0 && x<=1e12) ||
        l>Math.min(o,c) || h<Math.max(o,c)) throw Error(time(t)+' 价格异常');
    if (![v,a].every(x=>x===null || Number.isFinite(x) && x>=0 && x<=1e24))
      throw Error(time(t)+' 成交量或金额异常');
  }
  function summary(item) {
    const {fingerprint,days,blocks,tail,...info} = item;
    return info;
  }
  function coverage(item, start, end, plan) {
    bounds(start,end);
    const days=Object.keys(item.days).filter(d=>start<=d && d<=end).sort();
    requireThat(days.length, '该区间没有可读取的行情');
    const expected=240/parseInt(item.period,10), calendar=new Set(plan.days);
    const sum=k=>days.reduce((s,d)=>s+item.days[d][k],0);
    return {
      first:time(item.days[days[0]].first), last:time(item.days[days.at(-1)].last),
      bars:sum('count'), days:days.length, calendar:plan.source, auction:sum('auction'),
      missing:plan.days.filter(d=>!item.days[d]), extra:days.filter(d=>!calendar.has(d)),
      short:days.filter(d=>item.days[d].count-item.days[d].auction!==expected)
    };
  }
  function open(uid) {
    ReviewIO.assertOwner(uid);
    const req=indexedDB.open('visual-review-history-v1-'+uid,1);
    req.onupgradeneeded=()=>{
      const db=req.result;
      const items=db.createObjectStore('items',{keyPath:'id'});
      items.createIndex('source','fingerprint',{unique:true});
      db.createObjectStore('blocks'); // [dataset, year, part] => ArrayBuffer
      db.createObjectStore('folder'); // only the read-only root handle
      db.createObjectStore('indexes'); // relative path => per-file directory, never file contents
    };
    return request(req).then(db=>{
      try { ReviewIO.assertOwner(uid); }
      catch (err) { db.close();throw err; }
      db.onversionchange=()=>db.close();
      return warehouse(db,uid);
    });
  }
  function warehouse(db, uid) {
    async function tx(names, write, fn) {
      ReviewIO.assertOwner(uid);
      const t=db.transaction(names,write?'readwrite':'readonly');
      const done=new Promise((resolve,reject)=>{
        t.oncomplete=resolve;
        t.onabort=()=>reject(t.error || Error('本地缓存操作已中止'));
      });
      try {
        ReviewIO.track(t);
        const value=await fn(...names.map(name=>t.objectStore(name)));
        ReviewIO.assertOwner(uid);
        await done;
        ReviewIO.assertOwner(uid);
        return value;
      } catch (err) {
        try { t.abort(); } catch (_) { /* already complete */ }
        await done.catch(()=>{});
        if (err.name==='QuotaExceededError' || t.error?.name==='QuotaExceededError')
          throw Error('浏览器空间不足，请清理旧缓存后继续');
        throw err;
      }
    }
    const get=(name,key)=>tx([name],false,s=>request(s.get(key)));
    const need=item=>{
      requireThat(item, '本机已没有这个历史版本，请重新导入');
      return item;
    };
    // Cursor reads avoid pulling every dataset's daily counts into memory at once.
    function each(store, visit) {
      return new Promise((resolve,reject)=>{
        const op=store.openCursor();
        op.onsuccess=()=>{
          const cursor=op.result;
          if (!cursor) {resolve();return;}
          try {visit(cursor.value,cursor);cursor.continue();} catch(e){reject(e);}
        };
        op.onerror=()=>reject(op.error);
      });
    }
    function datasets() {
      return tx(['items'],false,async items=>{
        const out=[];
        await each(items,item=>out.push(summary(item)));
        return out.sort((a,b)=>b.touched-a.touched);
      });
    }
    function begin(meta) {
      bounds(meta.start,meta.end);
      return tx(['items'],true,async items=>{
        const fingerprint=JSON.stringify(meta);
        const found=await request(items.index('source').get(fingerprint));
        if (found) return summary(found);
        const {file_key,...fields}=meta;
        const item={...fields,id:ReviewIO.id(),local:true,fingerprint,state:'staging',touched:Date.now(),
          size:0,parts:0,duplicates:0,zero:0,days:{},blocks:[],years:[]};
        await request(items.add(item));
        return summary(item);
      });
    }
    // One Worker part per transaction. Store the original bytes alongside a
    // compact time index. Resume compares bytes exactly, even on HTTP origins.
    async function append(id,n,data) {
      return tx(['items','blocks'],true,async (items,blocks)=>{
        const item=need(await request(items.get(id)));
        const mismatch='分块与上次校验不一致，请检查原文件或移除旧任务';
        if (n<item.parts) {
          const ref=item.blocks[n];
          const old=await request(blocks.get([id,ref.year,n]));
          const bytes=new Uint8Array(data), prior=new Uint8Array(old);
          requireThat(bytes.length===prior.length && bytes.every((x,i)=>x===prior[i]), mismatch);
          return;
        }
        requireThat(item.state==='staging' && n===item.parts && n<1024, mismatch);
        const [lo,hi]=bounds(item.start,item.end), step=parseInt(item.period,10);
        let first, last, day, year;
        for (const row of unpack(data,item.format)) {
          check(row,lo,hi,step);
          const [t,,h,l,,v,a]=row;
          if (!first) {
            first=t;
            year=time(t).slice(0,4);
          }
          last=t;
          if (item.tail && t<=item.tail[0]) {
            requireThat(row.every((x,i)=>x===item.tail[i]), time(t)+' 时间逆序或行情冲突');
            item.duplicates++;
            continue;
          }
          item.tail=row;
          if (!day || Math.floor(day.first/DAY)!==Math.floor(t/DAY)) {
            const d=time(t).slice(0,10);
            requireThat(d.slice(0,4)===year, '分块跨年，请刷新页面后重试');
            day=item.days[d] ||= {first:t,count:0,auction:0,zero:0};
            if (!item.years.includes(d.slice(0,4))) item.years.push(d.slice(0,4));
          }
          day.last=t;day.count++;item.size++;
          if (t%DAY===570*60) day.auction++;
          if (v===0 && a===0 && h===l) {day.zero++;item.zero++;}
        }
        requireThat(item.size<=300000, '单个版本最多 30 万根，请缩短日期');
        item.blocks.push({n,year,first,last});
        item.parts++;item.touched=Date.now();
        blocks.add(data,[id,year,n]);
        items.put(item);
      });
    }
    function confirm(id,n,plan) {
      return tx(['items'],true,async items=>{
        const item=need(await request(items.get(id)));
        requireThat(n===item.parts && item.size,'分块数量不符或没有有效记录');
        const result=coverage(item,item.start,item.end,plan);
        if (item.state==='staging') {item.state='preview';items.put(item);}
        return {...summary(item),coverage:result};
      });
    }
    function publish(id) {
      return tx(['items'],true,async items=>{
        const item=need(await request(items.get(id)));
        requireThat(item.state!=='staging','请先校验全部记录');
        item.state='published';item.touched=Date.now();
        delete item.tail;
        items.put(item);
        return summary(item);
      });
    }
    async function read(id,q,signal,plan) {
      const item=need(await get('items',id));
      requireThat(item.state==='published','尚未确认入库');
      const start=q.start || item.start, end=q.end || item.end;
      if (plan) return coverage(item,start,end,plan);
      const [from,to]=bounds(start,end);
      const warm=!!q.warmup, limit=warm?250:PAGE;
      const lo=warm?0:q.after?Math.max(from,Date.parse(q.after.replace(' ','T')+'Z')/1000+1):from;
      const hi=warm?from:to;
      const refs=item.blocks.filter(b=>b.last>=lo && b.first<hi);
      if (warm) refs.reverse();
      const bars=[];
      for (const ref of refs) {
        signal?.throwIfAborted();
        const data=need(await get('blocks',[id,ref.year,ref.n]));
        const rows=[];
        let prior;
        for (const [t,open,high,low,close,volume,amount] of unpack(data,item.format)) {
          if (t<lo || t>=hi || t===prior) continue;
          prior=t;
          if (warm) rows.push({time:time(t),open,high,low,close,volume,amount});
          else {
            const label=time(t);
            if (bars.at(-1)?.time===label) continue;
            if (bars.length===limit) return {bars,hasMore:true};
            bars.push({time:label,open,high,low,close,volume,amount});
          }
        }
        if (warm) {
          if (rows.at(-1)?.time===bars[0]?.time && rows.length) rows.pop();
          bars.unshift(...rows.slice(bars.length-limit));
          if (bars.length===limit) break;
        }
      }
      return {bars,hasMore:false};
    }
    function remove({id,symbol,year}) {
      requireThat(id||symbol||year,'请选择要清理的标的或年份');
      return tx(['items','blocks'],true,async (items,blocks)=>{
        let count=0;
        await each(items,(item,cursor)=>{
          if ((id && item.id!==id) || (symbol && item.symbol!==symbol)) return;
          if (year && (item.state!=='published' || !item.years.includes(year))) return;
          count++;
          if (!year || item.years.length===1) {
            blocks.delete(IDBKeyRange.bound([item.id],[item.id,[]]));
            cursor.delete();
            return;
          }
          for (const ref of item.blocks) if (ref.year===year) blocks.delete([item.id,year,ref.n]);
          item.blocks=item.blocks.filter(b=>b.year!==year);
          item.years=item.years.filter(y=>y!==year);
          for (const d of Object.keys(item.days)) if (d.startsWith(year)) {
            item.size-=item.days[d].count;
            item.zero-=item.days[d].zero;
            delete item.days[d];
          }
          const days=Object.keys(item.days).sort();
          item.start=days[0];item.end=days.at(-1);
          delete item.fingerprint;
          cursor.update(item);
        });
        return count;
      });
    }
    return {datasets,begin,append,confirm,publish,read,remove,close:()=>db.close(),
      folder:()=>get('folder','source'),
      resetFolder:handle=>tx(['folder','indexes'],true,(folders,indexes)=>{
        indexes.clear();folders.clear();
        if (handle) folders.put(handle,'source');
      }),
      index:path=>get('indexes',path),
      hasIndexes:()=>tx(['indexes'],false,files=>request(files.count())),
      writeIndex:(path,value)=>tx(['indexes'],true,files=>request(files.put(value,path))),
      trim:paths=>tx(['indexes'],true,async files=>{
        const keys=await request(files.getAllKeys());
        for (const key of keys) if (!paths.has(key)) files.delete(key);
      })
    };
  }
  window.ReviewHistoryStore={open};
})();
