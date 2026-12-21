/* Review drafts are local to this browser and account. The only network path is a read-only GET. */
(function (root) {
  'use strict';
  const pack=root.ReviewPack;
  const id=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
  const local=/^L[a-f0-9]{32}$/, legacy=/^[a-f0-9]{32}$/;
  const accountKey='visual.review.owner.v1';
  const auth=root.VisualApi, version=auth.authVersion();
  const activeTransactions=new Set();
  const invalidated=new WeakSet();
  let owner, connection, firstLegacyPage;
  let locked=false, verifying, lastChecked=0;
  const fail=(message,status=400)=>{ throw Object.assign(Error(message),{status}); };
  const changed=()=>fail('登录账号已切换，请刷新页面',409);
  const conflict=()=>fail('其他页面已更改稿件，请另存副本或重新打开',409);
  function lock() {
    if (locked) return;
    locked=true;
    owner=firstLegacyPage=undefined;
    for (const tx of activeTransactions) {
      try { tx.abort(); } catch (_) { /* already committed */ }
    }
    activeTransactions.clear();
    connection?.then(db=>db.close(),()=>{});
    if (verifying) {
      verifying.controller.abort();
      finishCheck();
    }
    root.dispatchEvent(new Event('visual-review-locked'));
  }
  function track(tx) {
    if (locked) { tx.abort();changed(); }
    activeTransactions.add(tx);
    const forget=()=>activeTransactions.delete(tx);
    tx.addEventListener('complete',forget,{once:true});
    tx.addEventListener('abort',forget,{once:true});
    return tx;
  }
  auth.onAuthChange(lock);
  root.addEventListener('storage',event=>{
    if (owner && event.key===accountKey && event.newValue!==String(owner)) lock();
  });
  function checkSession() {
    // Storage events are asynchronous. Check the login generation again at
    // each IO boundary, including when an old preference response arrives.
    if (locked || version!==auth.authVersion()) { lock();changed(); }
  }
  function assertOwner(uid) {
    checkSession();
    if (!owner || uid!==owner) changed();
    // An account switch in another tab invalidates existing handles. This key
    // never grants access: only the authenticated preferences response can bind a user.
    let active;
    try { active=localStorage.getItem(accountKey); } catch (_) { /* storage may be blocked */ }
    if (active && active!==String(owner)) { lock();changed(); }
  }
  // Preserve the synchronous user gesture (clipboard, file picker) when idle.
  // During a check defer new work, never suspend an active IDB transaction.
  function ready(uid) {
    assertOwner(uid);
    if (verifying) return verifying.done.then(()=>ready(uid));
  }
  async function read(path,uid,signal,blob=false) {
    checkSession();
    const headers=uid==null ? {} : {'X-Review-User':String(uid)};
    const res=await fetch('/api/'+path,{method:'GET',headers,credentials:'same-origin',cache:'no-store',signal,redirect:'error'});
    checkSession();
    if (!res.ok) {
      if (res.status===401 || res.status===403) lock();
      const data=await res.json().catch(()=>({}));
      if (res.status===409 && data.error?.includes('账号已切换')) lock();
      fail(data.error || '读取失败 ('+res.status+')',res.status);
    }
    const result=blob ? await res.blob() : await res.json();
    checkSession();
    if (uid!=null) {
      await ready(uid);
      if (result.user_id!=null && result.user_id!==uid) { lock();changed(); }
    }
    return result;
  }
  function finishCheck() {
    verifying.finish();
    verifying=null;
    document.body.inert=false;
    document.documentElement.style.visibility='';
  }
  // Recovering from a frozen tab or an expired server session may not produce
  // a login event. Hide the workspace while checking, without sending any draft.
  async function recheck(force=false) {
    if (!owner || locked || verifying || !root.ReviewApp || document.hidden) return;
    if (version!==auth.authVersion()) return lock();
    if (!force && Date.now()-lastChecked<10000) return;
    lastChecked=Date.now();
    const controller=new AbortController();
    let finish;
    const done=new Promise(resolve=>{finish=resolve;});
    verifying={controller,done,finish};
    document.body.inert=true;
    document.documentElement.style.visibility='hidden';
    const timeout=setTimeout(()=>controller.abort(),4000);
    try {
      const data=await read('reviews/preferences',null,controller.signal);
      if (data.user_id!==owner) lock();
    } catch (_) {
      // A definite authorization failure locks in read(). Transient network
      // failures must not discard unsaved local work.
    } finally {
      clearTimeout(timeout);
      if (verifying?.controller===controller) finishCheck();
    }
  }
  root.addEventListener('focus',()=>recheck());
  root.addEventListener('pageshow',event=>{ if (event.persisted) recheck(true); });
  document.addEventListener('visibilitychange',()=>{ if (!document.hidden) recheck(); });
  function connect(uid) {
    assertOwner(uid);
    if (!root.indexedDB) fail('当前浏览器不支持本地复盘存储');
    if (!connection) connection=new Promise((resolve,reject)=>{
      const req=indexedDB.open('visual-reviews-v1-'+uid,1);
      req.onupgradeneeded=()=>{
        const db=req.result;
        const catalog=db.createObjectStore('catalog',{keyPath:'id'});
        catalog.createIndex('updated','updated');
        catalog.createIndex('asset','asset');
        db.createObjectStore('documents');
        db.createObjectStore('parts');
        db.createObjectStore('preferences');
      };
      req.onerror=()=>{ connection=null;reject(Error('无法打开复盘库，请允许本站存储数据')); };
      req.onsuccess=()=>{
        const db=req.result;
        db.onversionchange=()=>{ db.close();connection=null; };
        resolve(db);
      };
    });
    return connection;
  }
  const result=req=>new Promise((resolve,reject)=>{
    req.onsuccess=()=>resolve(req.result);
    req.onerror=()=>reject(req.error);
  });
  // All awaits in work are IndexedDB requests; decode blobs only after commit.
  async function transaction(uid,names,mode,work) {
    const db=await connect(uid);
    await ready(uid);
    const tx=track(db.transaction(names,mode));
    const done=new Promise((resolve,reject)=>{
      tx.oncomplete=resolve;
      tx.onabort=()=>reject(tx.error || Error('复盘存储操作已中断'));
    });
    try {
      const value=await work(...names.map(n=>tx.objectStore(n)));
      assertOwner(uid);
      await done;
      await ready(uid);
      return value;
    } catch (error) {
      try { tx.abort(); } catch (_) { /* already rolled back */ }
      await done.catch(()=>{});
      if (error.name==='QuotaExceededError' || tx.error?.name==='QuotaExceededError')
        fail('本机存储空间不足，请先导出复盘包并清理空间');
      throw error;
    }
  }
  async function preferences(uid,body,signal) {
    let defaults={};
    if (!body) {
      if (owner) await ready(uid ?? owner);
      const data=await read('reviews/preferences',uid,signal);
      checkSession();
      if (!Number.isSafeInteger(data.user_id) || data.user_id<=0 || (owner && owner!==data.user_id)) {
        lock();changed();
      }
      uid=owner=data.user_id;
      lastChecked=Date.now();
      defaults=data.preferences || {};
      try { localStorage.setItem(accountKey,String(uid)); } catch (_) { /* optional */ }
    }
    return transaction(uid,['preferences'],body?'readwrite':'readonly',async store=>{
      const prefs={...defaults,...await result(store.get('capture')),...body?.preferences};
      if (body) await result(store.put(prefs,'capture'));
      return {user_id:uid,preferences:prefs};
    });
  }

  const allStores=['catalog','documents','parts'];
  const range=asset=>IDBKeyRange.bound([asset,0],[asset,1023]);
  async function release(catalog,parts,asset) {
    if (!await result(catalog.index('asset').count(asset))) await result(parts.delete(range(asset)));
  }
  async function save(payload,uid,opts={}) {
    assertOwner(uid);
    const doc=pack.metadata(payload);
    const updating=!!opts.id && !opts.legacy;
    if (updating && !local.test(opts.id)) fail('旧稿仅可另存到本机');
    const rid=updating ? opts.id : 'L'+id();
    const saved=await transaction(uid,allStores,'readwrite',async(catalog,documents,parts)=>{
      // Revision check, immutable snapshot, draft and reference cleanup are atomic across tabs.
      const old=updating && await result(catalog.get(rid));
      if (updating && (!old || old.revision!==opts.revision)) conflict();
      const reuse=opts.asset && !opts.legacy && !invalidated.has(payload) &&
        await result(catalog.index('asset').get(opts.asset));
      const asset=reuse ? opts.asset : id();
      if (!reuse) {
        let n=0;
        for (const part of pack.blocks(payload)) await result(parts.add(part,[asset,n++]));
      }
      const revision=(old?.revision || 0)+1;
      const item={id:rid,asset,kind:doc.type,symbol:doc.symbol||'',title:doc.title,tags:doc.tags||'',
        period:doc.period||'',favorite:!!doc.favorite,thumbnail:opts.thumbnail||'',updated:Date.now(),revision};
      await result(documents.put(doc,rid));
      await result(catalog.put(item));
      if (old && old.asset!==asset) await release(catalog,parts,old.asset);
      return {id:rid,asset,revision};
    });
    invalidated.delete(payload);
    return saved;
  }
  async function remove(rid,uid,body) {
    if (!local.test(rid) || body?.confirm!==true) fail('只能确认删除本机复盘');
    return transaction(uid,allStores,'readwrite',async(catalog,documents,parts)=>{
      const old=await result(catalog.get(rid));
      if (!old || old.revision!==body.revision) conflict();
      await result(catalog.delete(rid));
      await result(documents.delete(rid));
      await release(catalog,parts,old.asset);
      return {deleted:true};
    });
  }

  async function open(rid,uid,signal) {
    assertOwner(uid);
    signal?.throwIfAborted();
    if (local.test(rid)) {
      const {doc,blobs,item}=await transaction(uid,allStores,'readonly',async(catalog,documents,parts)=>{
        const item=await result(catalog.get(rid));
        if (!item) fail('当前浏览器和账户中找不到这份复盘',404);
        const doc=await result(documents.get(rid));
        const blobs=await result(parts.getAll(range(item.asset)));
        return {item,doc,blobs};
      });
      await pack.restore(doc,blobs,signal);
      await ready(uid);
      signal?.throwIfAborted();
      return {doc,id:rid,revision:item.revision,asset:item.asset};
    }
    // The two ID formats never overlap. A missing local draft cannot cause a network lookup.
    if (!legacy.test(rid)) fail('稿件编号无效');
    const path='reviews/'+rid;
    const meta=await read(path,uid,signal);
    const doc=meta.document;
    if (doc?.schema!==1 || !legacy.test(meta.asset)) fail('旧稿格式不兼容');
    const png=doc.type==='image';
    const data=await read(path+'/assets/'+meta.asset,uid,signal,png);
    if (png) doc.image=await pack.readPng([data],signal);
    else {
      // Older online drafts may have page-local study values. Only genuine
      // chart captures should inherit their original indicator columns.
      if (doc.source==='online') {
        const raw=({time,open,high,low,close,volume,amount})=>({time,open,high,low,close,volume,amount});
        for (let i=0;i<data.length;i++) data[i]=raw(data[i]);
        if (doc.finalBar) doc.finalBar=raw(doc.finalBar);
      }
      pack.attach(doc,data);
    }
    delete doc.datasetId;
    delete doc.localHistory;
    doc.source='snapshot';
    await ready(uid);
    return {doc,id:rid,legacy:true,revision:meta.revision};
  }

  async function list(args,uid) {
    const query=(args.get('q')||'').trim().toLowerCase(), kind=args.get('type'), starred=args.get('favorite')==='1';
    let skip=Math.max(0,parseInt(args.get('offset'),10)||0);
    const items=[];
    const add=item=>{
      if ((kind && item.kind!==kind) || (starred && !item.favorite) ||
          ![item.title,item.symbol,item.tags].join(' ').toLowerCase().includes(query)) return;
      if (skip) skip--; else items.push(item);
    };
    await transaction(uid,['catalog'],'readonly',catalog=>new Promise((resolve,reject)=>{
      const req=catalog.index('updated').openCursor(null,'prev');
      req.onerror=()=>reject(req.error);
      req.onsuccess=()=>{
        const cursor=req.result;
        if (!cursor) return resolve();
        add(cursor.value);
        if (items.length>18) resolve(); else cursor.continue();
      };
    }));
    // Legacy thumbnails are read-only. Never send a local search term, title or filter to the server.
    let offset=0;
    while (items.length<=18) {
      if (!firstLegacyPage) firstLegacyPage=read('reviews',uid).catch(err=>{firstLegacyPage=null;throw err;});
      let page;
      try { page=await (offset ? read('reviews?offset='+offset,uid) : firstLegacyPage); }
      catch (err) {
        if ([401,403,409].includes(err.status)) throw err;
        break; // Local drafts remain available when the old service is unreachable.
      }
      for (const item of page.items) if (legacy.test(item.id)) add({...item,legacy:true});
      if (!page.more || !page.items.length) break;
      offset+=page.items.length;
    }
    await ready(uid);
    return {items:items.slice(0,18),more:items.length>18,user_id:uid};
  }

  async function request(path,uid,method='GET',body,signal) {
    if (path==='reviews/preferences' && method==='GET') return preferences(uid,null,signal);
    await ready(uid);
    if (path==='reviews/preferences' && method==='PUT' && body) return preferences(uid,body,signal);
    if (method==='DELETE' && path.startsWith('reviews/')) return remove(path.slice(8),uid,body);
    if (method!=='GET' || body!=null) fail('复盘不支持上传请求');
    const [name,query]=path.split('?');
    const args=new URLSearchParams(query);
    if (name==='reviews') return list(args,uid);
    const keys=name==='review-range' ? ['symbol','period','start','end','before'] :
      name==='kline' ? ['symbol','period','adjust','segment_after','history','verify','review_incomplete','single'] : [];
    if (!keys.length || !args.get('symbol') || !args.get('period') ||
        [...args.keys()].some(k=>!keys.includes(k)) || (name==='kline' && args.get('verify')!=='client'))
      fail('不支持的行情查询');
    return read(name+'?'+args,uid,signal);
  }
  const accountOperation=fn=>async(...args)=>{
    const uid=owner;
    await ready(uid);
    const value=await fn(...args);
    await ready(uid);
    return value;
  };
  root.ReviewIO={id,request,save,open,assertOwner,ready,track,lock,invalidate:doc=>invalidated.add(doc),
    exportPack:accountOperation(pack.exportPack),importPack:accountOperation(pack.importPack)};
})(window);
