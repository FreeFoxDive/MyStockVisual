'use strict';
function sample() {
  const bytes = new Uint8Array(40 + 32 * 480);
  const data = new DataView(bytes.buffer);
  data.setInt32(0,-33,true);
  data.setUint32(4,257,true);
  data.setUint32(8,1,true);
  bytes.set(new TextEncoder().encode('SH000001'),12);
  bytes.set(new TextEncoder().encode('SSE'),24);
  data.setUint32(36,480,true);
  const t = Date.parse('2007-06-14T09:31Z') / 1000;
  for (let i=0;i<480;i++) {
    const offset = 40 + i * 32;
    data.setUint32(offset,t + (i >= 240 ? 86400 : 0) + (i%240 + (i%240 >= 120 ? 90 : 0))*60,true);
    [11,12,9,i%2 ? 10 : 11.5,100,1000].forEach((v,j)=>data.setFloat32(offset+4+j*4,v,true));
  }
  return new File([bytes], 'sample.QM1');
}
const pause = ms => new Promise(r => setTimeout(r,ms));
// The entire CSV import, including staging and validation, stays in IndexedDB.
async function largeImport(page, ui, wait) {
  const times = Array.from({length:240}, (_, i) => {
    const m = 571 + i + (i >= 120 ? 90 : 0);
    return String(Math.floor(m/60)*100 + m%60).padStart(4,'0');
  });
  const days = Array.from({length:732}, (_, i) => new Date(Date.UTC(2007,0,i+1)).toISOString().slice(0,10));
  const csv = days.map(d => times.map(t => d + ',' + t + ',2,3,1,2,123,1000\n').join(''));
  const dt = new page.DataTransfer();
  dt.items.add(new File(csv,'large.csv'));
  ui('files').files=dt.files;
  ui('files').dispatchEvent(new page.Event('change'));
  await wait(()=>!ui('txt').hidden && !ui('preview').disabled,'CSV settings');
  ui('start').value = days[0];
  ui('end').value = days.at(-1);
  ui('preview').click();
  await wait(()=>ui('status').textContent.includes('本机已校验'),'CSV chunks');
  ui('cancel').click();
  if (ui('retry').hidden || ui('preview').disabled) throw Error('cancel import');
  const db=await page.ReviewHistoryStore.open(page.ReviewApp.user_id);
  const pending=(await db.datasets()).find(x=>x.format==='CSV');
  if (!pending?.parts || pending.state!=='staging') throw Error('missing partial import');
  let rejected=false;
  try { await db.append(pending.id,0,new page.Uint8Array([1,2,3]).buffer); } catch (_) { rejected=true; }
  if (!rejected) throw Error('wrong resume accepted');
  ui('retry').click();
  await wait(()=>!ui('commit').hidden && !ui('commit').disabled,'resumed CSV preview',30000);
  ui('commit').click();
  await wait(()=>ui('version').options.length===3 && !ui('query').disabled,'second commit');
  const saved=(await db.datasets()).find(x=>x.id===pending.id);
  if (saved.size!==175680 || saved.years.length!==3 || saved.state!=='published') throw Error('resumed data');
  const first=await db.read(saved.id,{});
  const next=await page.ReviewHistory.more(saved.id,first.bars.at(-1).time,new page.AbortController().signal,true);
  if (!first.hasMore || !next.hasMore || first.bars.length!==2048 || next.bars.length!==2048 ||
      first.bars.at(-1).time >= next.bars[0].time) throw Error('paged history');
}
async function directory(page,ui,wait) {
  // Browser-private test directory, no access to user files. Only the UI picker
  // is substituted. Handles, structured cloning, Worker and cache are real.
  const root=await page.navigator.storage.getDirectory();
  const dir=await root.getDirectoryHandle('private-directory',{create:true});
  const write=async name=>{
    const file=await dir.getFileHandle(name,{create:true});
    const writable=await file.createWritable();
    await writable.write(sample());
    await writable.close();
  };
  await write('private-name.QM1');
  page.showDirectoryPicker=async ()=>dir;
  ui('chooseFolder').click();
  await wait(()=>!ui('directory').hidden && !ui('files').disabled,'select directory');
  await write('more.QM1');
  ui('reopen').click();
  await wait(()=>!ui('reopen').disabled && ui('status').textContent.includes('复用 1 份'),'incremental');
  await dir.removeEntry('more.QM1');
  ui('reopen').click();
  await wait(()=>!ui('reopen').disabled && ui('status').textContent.includes('新增或更新 0'),'removed file');
  ui('sources').querySelector('input').click();
  ui('useFiles').click();
  await wait(()=>!ui('scan').disabled && ui('catalog').textContent.includes('1 个标的'),'cached index');
}
async function switchAccount(page,ui,wait,db) {
  const files=ui('files');
  const dt=new page.DataTransfer();
  dt.items.add(new File(['2007-06-14,0931,2,3,1,2,10,100\n'],'switch.csv'));
  files.files=dt.files;
  files.dispatchEvent(new page.Event('change'));
  await wait(()=>!ui('txt').hidden && !ui('preview').disabled,'account switch settings');
  ui('symbol').value='000001.SH';
  ui('start').value=ui('end').value='2007-06-14';
  const store=page.IDBObjectStore.prototype;
  const worker=page.Worker.prototype;
  const put=store.put, terminate=worker.terminate;
  let name, id, result, stopped=false;
  try {
    worker.terminate=function () {stopped=true;return terminate.call(this);};
    store.put=function (item,...args) {
      const req=put.call(this,item,...args);
      if (this.name==='items' && item.state==='staging' && item.parts===1 && !id) {
        id=item.id;
        const tx=this.transaction;
        name=tx.db.name;
        tx.addEventListener('abort',()=>result='aborted');
        tx.addEventListener('complete',()=>result='committed');
        req.addEventListener('success',()=>{
          // Both writes have succeeded but have not committed. Keep this
          // transaction open until the real cross-window storage event arrives.
          const until=performance.now()+2000;
          const hold=()=>{
            if (performance.now()<until) this.get(id).onsuccess=hold;
          };
          hold();
          localStorage.setItem('visual.auth.version.v1','new-login');
        });
      }
      return req;
    };
    ui('preview').click();
    await wait(()=>result,'pending transaction after account change');
    if (result!=='aborted' || !stopped || files.files.length || !page.document.getElementById('reviewLocked'))
      throw Error('import survived account switch');
    let rejected=false;
    try { await db.datasets(); } catch (_) { rejected=true; }
    if (!rejected) throw Error('stale handle survived account switch');
  } finally {
    store.put=put;
    worker.terminate=terminate;
    db.close();
  }
  // Inspect the disposable test DB outside the locked workspace. A staging
  // header may remain, but its part counter and block must roll back together.
  const read=req=>new Promise((resolve,reject)=>{
    req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
  });
  const raw=await read(indexedDB.open(name));
  const tx=raw.transaction(['items','blocks']);
  const [item,blocks]=await Promise.all([
    read(tx.objectStore('items').get(id)),read(tx.objectStore('blocks').count())
  ]);
  raw.close();
  if (blocks || item?.parts || item?.size) throw Error('partial writes committed across account switch');
}
async function exercise() {
  const page = document.getElementById('page').contentWindow;
  const q = selector => page.document.querySelector(selector);
  const ui = field => q('#rh [data-id="'+field+'"]');
  async function wait(condition,label,timeout=10000) {
    const until = performance.now()+timeout;
    while (!condition()) {
      if (performance.now() > until || q('#rh .rh-error')) {
        throw Error([label,ui('status')?.textContent, q('#status')?.textContent,q('#message')?.textContent].join(' / '));
      }
      await pause(60);
    }
  }
  await wait(()=>page.ReviewApp?.user_id,'login');
  page.confirm=()=>true;
  q('#history').click();
  await wait(()=>q('#rh')?.open && !ui('files').disabled,'open');
  await directory(page,ui,wait);
  const dt = new page.DataTransfer();
  dt.items.add(sample());
  ui('files').files=dt.files;
  ui('files').dispatchEvent(new page.Event('change'));
  await wait(()=>!ui('scan').disabled && ui('catalog').textContent,'catalog');
  // An interrupted download, a missing year and a truncated year must all
  // stop the scan without sending file dates or caching the failure.
  const fetchPage=page.fetch;
  try {
    for (const years of [null, {}, {2007:{source:'sse',count:242}}]) {
      let requested;
      page.fetch=async (url,opts)=>{
        requested=url;
        if (years===null) throw new TypeError('offline');
        return page.Response.json({source:'sse',start:'2006-01-01',end:'2008-12-31',
          years,days:['2007-06-14']});
      };
      await ui('scan').onclick();
      if (requested!=='/api/review-history/calendar' || !ui('report').hidden ||
          ui('retry').hidden || !ui('status').textContent.includes('交易日历'))
        throw Error('incomplete calendar allowed local scan');
    }
  } finally { page.fetch=fetchPage; }
  await ui('retry').onclick();
  await wait(()=>ui('summary').textContent.includes('480') && !ui('preview').disabled,'coverage');
  ui('end').value='2007-06-14';
  ui('preview').click();
  await wait(()=>!ui('commit').hidden && !ui('commit').disabled,'preview');
  if(!ui('status').textContent.includes('240')) throw Error('date selection');
  ui('commit').click();
  await wait(()=>ui('library').textContent.includes('000001.SH') && !ui('query').disabled,'commit');
  const first = ui('version').value;
  ui('adjust').value='qfq';
  await largeImport(page,ui,wait);
  const second = ui('version').value;
  if (!first || !second || first===second) throw Error('missing dataset selection');
  // Opening the entire CSV version would exceed the 65,000-bar limit.
  ui('start').value=ui('end').value='2007-06-14';
  ui('period').value='5m';
  const row = [...ui('library').querySelectorAll('tbody tr')].find(r=>r.textContent.includes('前复权'));
  [...row.querySelectorAll('button')].find(b=>b.textContent==='打开').click();
  await wait(()=>!q('#rh').open && !q('#desk').hidden,'load');
  if(q('#period').value!=='5m' || !q('#counter').textContent.includes('48')) throw Error('resample');
  q('#save').click();
  await wait(()=>page.location.hash.startsWith('#id='),'save');
  const rid = page.location.hash.slice(4);
  const stored = await page.ReviewIO.open(rid,page.ReviewApp.user_id);
  if(!stored.doc.localHistory || stored.doc.datasetId!==second || stored.doc.bars.length!==240 ||
    stored.doc.bars[0].time !== '2007-06-14 09:31') throw Error('reopen');
  q('#history').click();
  await wait(()=>q('#rh').open && !ui('query').disabled,'reopen library');
  if (ui('reopen').hidden) throw Error('directory handle was not persisted');
  ui('reopen').click();
  await wait(()=>!ui('reopen').disabled && ui('status').textContent.includes('复用 1 份'),'reopen directory');
  ui('symbol').value='SH000001';
  ui('symbol').dispatchEvent(new page.Event('input'));
  ui('start').value=ui('end').value='2007-06-14';
  ui('period').value='15m';
  ui('version').value=first;
  document.getElementById('page').width=390;
  await pause(80);
  const versionBox = ui('version').getBoundingClientRect();
  if (!versionBox.width || versionBox.right > q('#rh').getBoundingClientRect().right) throw Error('mobile version selector');
  page.confirm=()=>false; // Explicit version must not ask to use the default.
  ui('query').click();
  await wait(()=>!q('#rh').open,'explicit version');
  if(q('#period').value!=='15m' || !q('#source').textContent.includes('不复权')) throw Error('wrong explicit version');
  page.confirm=()=>true;
  q('#history').click();
  await wait(()=>q('#rh').open && !ui('purge').disabled,'cleanup');
  const db=await page.ReviewHistoryStore.open(page.ReviewApp.user_id);
  let rejected=false;
  try { await page.ReviewHistoryStore.open(page.ReviewApp.user_id+1); } catch (_) { rejected=true; }
  if (!rejected) throw Error('other user');
  ui('cacheYear').value='2008';
  ui('purge').click();
  await wait(()=>!ui('purge').disabled && ui('status').textContent.includes('已清理'),'remove year');
  const saved=(await db.datasets()).find(x=>x.id===second);
  if (saved.size!==366*240 || saved.years.join()!=='2007,2009' ||
      (await db.read(second,{start:'2008-01-01',end:'2008-12-31'})).bars.length) throw Error('year partition');
  ui('cacheSymbol').value='000001.SH';
  ui('purge').click();
  await wait(()=>ui('cleanup').hidden && !ui('purge').disabled,'remove symbol');
  if ((await db.datasets()).length || (await page.ReviewIO.open(rid,page.ReviewApp.user_id)).doc.bars.length!==240)
    throw Error('cache removal affected draft');
  ui('forget').click();
  await wait(()=>ui('forget').hidden,'forget directory');
  if (await db.folder() || await db.index('private-directory/private-name.QM1')) throw Error('directory cleanup');
  await switchAccount(page,ui,wait,db);
  return {ok:true};
}
exercise().catch(e=>({error:e.message})).then(value=>fetch('/history-report',
  {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value)}));
