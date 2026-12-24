/* Personal review warehouse. Imported files and selected bars stay in this browser. */
(function () {
  'use strict';
  const dialog = document.createElement('dialog');
  dialog.id = 'rh';
  dialog.setAttribute('aria-labelledby', 'rh-title');
  dialog.innerHTML = `
    <header><h2 id="rh-title">历史行情</h2><button data-id="close" aria-label="关闭">关闭</button></header>
    <div class="rh-body">
      <div class="rh-line">
        <label class="rh-grow">代码 · 交易所<input data-id="symbol" list="rh-codes" placeholder="000001.SH" maxlength="12" autocomplete="off"></label>
        <datalist id="rh-codes"></datalist>
        <label>起始日<input type="date" data-id="start"></label>
        <label>结束日<input type="date" data-id="end"></label>
        <label>复盘周期<select data-id="period">
          <option value="1m">1 分钟</option><option value="5m">5 分钟</option><option value="15m">15 分钟</option>
          <option value="30m">30 分钟</option><option value="60m">60 分钟</option><option value="1d">日线</option>
        </select></label>
      </div>
      <div class="rh-line">
        <button class="rh-primary" data-id="query">查询本地库</button>
        <button data-id="online">查询在线行情</button>
        <label>打开方式<select data-id="practice"><option value="">常规复盘</option><option value="blind">盲练 · 先看前半段</option></select></label>
        <label hidden data-id="untilLabel">盲练截止时间（可选）<input type="datetime-local" data-id="until"></label>
        <span class="rh-hint">日期含首尾两日 · 在线查询会发送标的、周期和日期</span>
      </div>
      <section>
        <div class="rh-line"><h3>我的数据集</h3><span data-id="count"></span>
          <label class="rh-grow" data-id="versionLabel" hidden>本地查询版本<select data-id="version"></select></label>
        </div>
        <div data-id="library" class="rh-scroll"></div>
        <div data-id="cleanup" class="rh-line" hidden>
          <label>清理本机缓存<select data-id="cacheSymbol"></select></label>
          <label>入库年份<select data-id="cacheYear"></select></label>
          <button data-id="purge">清理所选缓存</button>
        </div>
      </section>
      <section>
        <h3>本机历史行情</h3>
        <p>行情与复盘仅保存在当前浏览器、当前账号下。清除站点数据会移除本机缓存，请保留原件。</p>
        <div class="rh-line">
          <input type="file" webkitdirectory multiple data-id="folderFiles" hidden>
          <button data-id="chooseFolder">选择行情目录</button>
          <button data-id="reopen" hidden>重新扫描目录</button>
          <button data-id="forget" hidden>移除目录索引</button>
          <span data-id="directoryName" class="rh-hint"></span>
        </div>
        <div data-id="directory" hidden>
          <div class="rh-line">
            <label class="rh-grow">筛选目录<input data-id="fileFilter" placeholder="文件名、市场、年份或代码"></label>
            <button data-id="useFiles">读取勾选文件</button>
          </div>
          <div data-id="sources" class="rh-scroll"></div>
        </div>
        <p>也可直接选择 QM1 原包或同一标的的 CSV、通达信 TXT。</p>
        <div class="rh-line">
          <input aria-label="选择历史行情文件" type="file" multiple accept=".qm1,.QM1,.txt,.csv" data-id="files">
          <button data-id="scan" disabled>检查全市场覆盖</button>
          <button data-id="export" hidden>导出覆盖表</button>
        </div>
        <div data-id="catalog"></div>
        <div data-id="report" hidden>
          <p data-id="summary"></p>
          <div class="rh-line"><input data-id="search" placeholder="筛选代码、名称、类别" aria-label="筛选覆盖表">
          <select data-id="issues" aria-label="问题类型"><option value="">全部标的</option><option value="gaps">区间内缺日</option><option value="errors">质量异常</option><option value="zero">零量平价</option></select>
          <button data-id="dates">按交易日查看</button></div>
          <div data-id="coverage" class="rh-scroll"></div>
          <p>类别按代码段推断。缺日指首末记录间没有数据的预期交易日，可能涉及停牌或漏收。首末之外还需核实上市和退市时间。点击标的可选取原包内范围。</p>
        </div>
        <div data-id="options" hidden>
          <div class="rh-line" data-id="txt" hidden>
            <label>文本编码<select data-id="encoding"><option value="utf-8">UTF-8</option><option value="gb18030">GB18030 / GBK</option></select></label>
            <label>源周期<select data-id="native"></select></label>
            <label>标时<select data-id="clock"><option value="end">结束时刻</option><option value="start">开始时刻</option></select></label>
            <label>量额类型<select data-id="cumulative"><option value="0">每根增量</option><option value="1">日内累计</option></select></label>
            <label class="rh-wide">列号依次为日期、时间、开、高、低、收、量、额。日期时间合列将时间设为 0，缺量额也填 0。<input data-id="fields" value="1,2,3,4,5,6,7,8" maxlength="45"></label>
          </div>
          <div class="rh-line">
            <label>复权方式<select data-id="adjust"><option value="none">不复权</option><option value="qfq">前复权</option><option value="hfq">后复权</option></select></label>
            <label>成交量<select data-id="volume"><option>原始</option><option>手</option><option>股</option></select></label>
            <label>成交额<select data-id="amount"><option>原始</option><option>元</option><option>千元</option></select></label>
            <button class="rh-primary" data-id="preview">本机解析并校验</button>
          </div>
          <p>请核对标的、复权及量额口径。中断后重选同一文件和范围可继续校验。日内累计值缺失时，当根和下一根的对应增量留空。</p>
        </div>
      </section>
    </div>
    <footer>
      <div data-id="status" role="status" aria-live="polite"></div>
      <div class="rh-line"><button data-id="cancel" hidden>暂停</button><button data-id="retry" hidden>继续</button>
        <button class="rh-primary" data-id="commit" hidden>确认入库</button></div>
    </footer>`;
  document.body.appendChild(dialog);
  const ui = Object.fromEntries(Array.from(dialog.querySelectorAll('[data-id]'), e => [e.dataset.id, e]));
  ui.native.innerHTML = ui.period.innerHTML;
  ui.native.lastElementChild.remove();
  let owner, current, holder, worker, catalog, files, format, report, library = [], staged, studies;
  let byDate = false;
  const status = (s, error=false) => {
    ui.status.textContent = s;
    ui.status.classList.toggle('rh-error', error);
  };
  const requireThat = (v, message) => { if (!v) throw new Error(message); };
  // The only history requests are calendar lookups and read-only access to
  // existing server versions. Never use this route to resolve a browser id.
  let local, folder, entries=new Map(), selectedFiles=[];
  let calendarCache;
  function storage() {
    const uid=owner ?? ReviewApp.user_id;
    ReviewIO.assertOwner(uid);
    if (!local || local.uid!==uid) {
      const value=ReviewHistoryStore.open(uid);
      local={uid,value};
      value.catch(()=>{ if (local?.value===value) local=null; });
    }
    return local.value;
  }
  async function get(path,signal) {
    const uid=owner ?? ReviewApp.user_id;
    ReviewIO.assertOwner(uid);
    const res=await fetch('/api/review-history'+path,{
      signal,headers:{'X-Review-User':String(uid)},cache:'no-store',credentials:'same-origin',redirect:'error'
    });
    if (res.status===401 || res.status===403) ReviewIO.lock();
    const data=await res.json();
    if (!res.ok) throw Object.assign(Error(data.error || '请求失败 '+res.status),{status:res.status});
    ReviewIO.assertOwner(uid);
    return data;
  }
  const calendarLabels = {sse:'SSE', local:'本地核验日历', mixed:'SSE 与本地核验日历'};
  async function calendar(start,end,signal) {
    const lo=Date.parse(start+'T00:00Z'),hi=Date.parse(end+'T00:00Z');
    requireThat(hi>=lo && hi-lo<=366*5*86400000, '请检查日期，每次最多五年');
    let snapshot=calendarCache;
    try {
      // Fixed request, independent of symbol, filenames and selected dates.
      if (!snapshot) snapshot=await get('/calendar',signal);
    } catch (err) {
      signal.throwIfAborted();
      if ([401,403,409].includes(err.status)) throw err;
      throw Error('交易日历加载失败，已暂停校验。请稍后重试');
    }
    // Never reuse a failed snapshot on retry. A missing year is not a closed market.
    calendarCache=null;
    requireThat(Array.isArray(snapshot?.days) && snapshot.years && start>=snapshot.start && end<=snapshot.end,
      '交易日历未覆盖所选区间，请调整日期或更新日历后重试');
    const days=[], sources=new Set();
    for (let year=Number(start.slice(0,4));year<=Number(end.slice(0,4));year++) {
      const info=snapshot.years[year];
      const annual=snapshot.days.filter(d=>d.startsWith(year+'-'));
      requireThat(['sse','local'].includes(info?.source) && annual.length && annual.length===info.count,
        year+' 年交易日历不完整，请调整日期或更新日历后重试');
      sources.add(info.source);
      days.push(...annual.filter(d=>d>=start && d<=end));
    }
    calendarCache=snapshot;
    return {source:sources.size===1 ? [...sources][0] : 'mixed',days};
  }
  const busy = active => {
    for (const input of dialog.querySelectorAll('.rh-body input,.rh-body select,.rh-body button'))
      if (input!==ui.folderFiles) input.disabled = active;
    ui.scan.disabled = active || format !== 'QM1' || !catalog.length;
    ui.cancel.hidden = !active;
    ui.commit.disabled = active;
  };
  function run(task) {
    return async () => {
      if (current) return;
      const job = new AbortController();
      current = job;
      holder = task;
      ui.retry.hidden = true;
      busy(true);
      try {
        ReviewIO.assertOwner(owner);
        await task(job.signal);
      }
      catch (err) {
        if (!job.signal.aborted) {
          status(err.message, true);
          ui.retry.hidden = false;
        }
      } finally {
        if (current === job) { current = null; busy(false); }
      }
    };
  }
  const stop = () => {
    if (current) current.abort();
    current = null;
    if (worker) worker.terminate();
    worker = null;
    busy(false);
  };
  ui.cancel.onclick = () => { stop(); status('已暂停。重新校验时会复用已保存的分块。'); ui.retry.hidden = false; };
  ui.retry.onclick = () => run(holder)();
  ui.close.onclick = () => dialog.close();
  function releaseFiles() {
    stop();
    resetFiles();
    entries.clear();files=[];selectedFiles=[];holder=folder=null;
    ui.files.value=ui.folderFiles.value='';
    ui.sources.replaceChildren();ui.coverage.replaceChildren();
  }
  dialog.addEventListener('close', releaseFiles);
  window.addEventListener('visual-review-locked', () => {
    releaseFiles();
    if (dialog.open) dialog.close();
    local?.value.then(db=>db.close(),()=>{});
    local=owner=calendarCache=studies=null;
    library=[];
    for (const field of ['library','version','cacheYear','cacheSymbol','summary','directoryName','status'])
      ui[field].replaceChildren();
    ui.symbol.value=ui.start.value=ui.end.value=ui.search.value=ui.fileFilter.value='';
  });
  function table(host, headers, rows) {
    const t = document.createElement('table');
    const head = t.createTHead().insertRow();
    for (const h of headers) {
      const th = document.createElement('th');
      th.textContent = h;
      head.appendChild(th);
    }
    const body = t.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      for (const value of row) {
        const td = tr.insertCell();
        if (value instanceof Node) td.appendChild(value);
        else td.textContent = value;
      }
    }
    host.replaceChildren(t);
  }
  function button(label, onclick) {
    const b = document.createElement('button');
    b.textContent = label;
    b.onclick = onclick;
    return b;
  }
  function symbolCode() {
    return ui.symbol.value.trim().toUpperCase().replace(/^(SH|SZ|BJ)(\d{6})$/, '$2.$1');
  }
  function query() {
    const symbol = symbolCode();
    const start = ui.start.value, end = ui.end.value;
    requireThat(/^\d{6}\.(SH|SZ|BJ)$/.test(symbol), '请输入带市场的代码，如 000001.SH');
    requireThat(start && end && start <= end, '请选择正确的起止日期');
    return {symbol, start, end, period: ui.period.value};
  }
  const practiceOptions = () => ({
    startBlind: ui.practice.value === 'blind',
    blindUntil: ui.until.value.replace('T',' ')
  });
  ui.practice.onchange = () => { ui.untilLabel.hidden = !ui.practice.value; };
  const adjustment = {none:'不复权',qfq:'前复权',hfq:'后复权'};
  function versions(selected = ui.version.value) {
    const symbol = symbolCode();
    const options = library.filter(item => item.symbol === symbol && item.state === 'published');
    ui.version.replaceChildren(new Option('自动匹配本机版本', ''), ...options.map(item =>
      new Option([item.local?'本机':'服务器',item.format, item.id.slice(0,6), item.period, adjustment[item.adjust],
        item.start + ' 至 ' + item.end].join(' · '), item.id)));
    ui.version.value = options.some(item => item.id === selected) ? selected : '';
    ui.versionLabel.hidden = options.length < 2 && !ui.version.value && !options.some(item=>!item.local);
  }
  ui.symbol.oninput = () => versions();
  function use(item) {
    const published = item.state === 'published';
    const {start, end, period} = ui;
    const keepRange = published && symbolCode() === item.symbol && start.value && end.value
      && start.value <= end.value && start.value <= item.end && end.value >= item.start;
    ui.symbol.value = item.symbol;
    if (!keepRange) {
      start.value = item.start;
      end.value = item.end;
    }
    if (item.period && (!published || !compatible(item, period.value))) period.value = item.period;
    versions(published ? item.id : '');
    ui.commit.hidden = ui.retry.hidden = true;
    dialog.querySelector('.rh-body').scrollTop = 0;
    status('已选 ' + item.symbol + ' ' + item.name + '，可以调整日期及目标周期。');
  }
  function showReport() {
    if (!report) return;
    const q = ui.search.value.trim().toUpperCase();
    ui.dates.textContent = byDate ? '按标的查看' : '按交易日查看';
    ui.export.textContent = byDate ? '导出逐日覆盖表' : '导出标的覆盖表';
    ui.issues.hidden = ui.search.hidden = byDate;
    if (byDate) {
      table(ui.coverage, ['日期', '全部标的', '沪市 A 股', '深市 A 股', '北交所 A 股'], report.daily);
      return;
    }
    const issue = ui.issues.value;
    const rows = report.items.filter(x => (x.symbol + x.name + x.type).replace(/\s/g,'').toUpperCase().includes(q.replace(/\s/g,''))
      && (!issue || x[issue] || (issue === 'errors' && (x.order || x.short))));
    table(ui.coverage, ['标的 · ' + rows.length, '类别', '首日', '末日', '覆盖天', '缺日', '非240根', '异常行', '逆序重复', '零量平价', '缺日示例'],
      rows.slice(0, 100).map(x => [button(x.symbol + ' ' + x.name, () => use(x)), x.type, x.start, x.end, x.days, x.gaps,
        x.short, x.errors, x.order, x.zero, x.sample.join('、')]));
    if (rows.length > 100) ui.coverage.append('仅展示前 100 项，完整结果可导出。');
  }
  ui.dates.onclick = () => { byDate = !byDate; showReport(); };
  ui.search.oninput = ui.issues.onchange = () => { byDate = false; showReport(); };
  ui.export.onclick = () => {
    const csv = byDate ? [['日期','全部标的','沪市A股','深市A股','北交所A股'], ...report.daily] :
      [['代码','名称','类别','起始','结束','覆盖天','范围内缺日','缺日示例（最多12个）','非240根','异常行','逆序重复','零量平价'],
      ...report.items.map(x => [x.symbol,x.name,x.type,x.start,x.end,x.days,x.gaps,x.sample.join(' '),x.short,x.errors,x.order,x.zero])];
    const lines = csv.map(row => row.map(v => '"' + String(v).replace(/^[\s=+@-]/, "'$&").replace(/"/g,'""') + '"').join(','));
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob(['\ufeff',lines.join('\r\n')], {type:'text/csv'}));
    link.download = byDate ? '逐日行情覆盖表.csv' : '标的行情覆盖表.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  };
  async function work(job, signal, part) {
    signal.throwIfAborted();
    const w=worker;
    let abort;
    try {
      return await new Promise((resolve, reject) => {
        w.onerror = () => reject(new Error('本地读取失败，请重新选择文件'));
        w.onmessage = async e => {
          if (signal.aborted) return;
          const {kind, value} = e.data;
          if (kind === 'error') reject(new Error(value));
          else if (kind === 'progress') status(value);
          else if (kind === 'part') {
            try {
              await part(value);
              if (!signal.aborted) w.postMessage({kind:'ack'});
            } catch (err) {
              w.terminate();
              if (worker === w) worker = null;
              reject(err);
            }
          } else resolve(value);
        };
        abort=()=>reject(new DOMException('已取消','AbortError'));
        signal.addEventListener('abort', abort, {once:true});
        w.postMessage(job);
      });
    } finally {
      signal.removeEventListener('abort',abort);
      w.onmessage=w.onerror=null;
    }
  }
  function resetFiles() {
    if (worker) worker.terminate();
    worker = report = staged = null;
    catalog = [];
    ui.options.hidden = ui.report.hidden = ui.export.hidden = ui.commit.hidden = true;
    dialog.querySelector('datalist')?.replaceChildren();
    ui.catalog.textContent = '';
  }
  function renderFiles() {
    const search=ui.fileFilter.value.toUpperCase().trim();
    const matches=[...entries.values()].filter(x=>!search || x.search.includes(search));
    const rows=matches.slice(0,100).map(x=>{
      const input=document.createElement('input');
      input.type='checkbox';input.checked=x.checked;
      input.setAttribute('aria-label',x.path);
      input.onchange=()=>{ x.checked=input.checked; };
      return [input,x.path,x.description,(x.size/1048576).toFixed(1)+' MiB'];
    });
    table(ui.sources,['选择','本机文件 · '+matches.length,'索引','大小'],rows);
    if (matches.length>100) ui.sources.append('仅展示前 100 项，请筛选后选择。');
  }
  async function* walk(dir,base,signal) {
    for await (const [name,entry] of dir.entries()) {
      signal.throwIfAborted();
      if (entry.kind==='directory') yield* walk(entry,base+name+'/',signal);
      else if (/\.(qm1|txt|csv)$/i.test(name)) yield {path:base+name,handle:entry};
    }
  }
  async function scanFolder(sources,signal) {
    const db=await storage();
    signal.throwIfAborted();
    resetFiles();
    files=[];selectedFiles=[];entries.clear();
    ui.directory.hidden=true;
    ui.files.value=ui.fileFilter.value='';
    worker=new Worker('/js/review-history-worker.js');
    let changed=0, skipped=0;
    status('正在读取本机目录…');
    for await (const source of sources) {
      signal.throwIfAborted();
      const {path,handle}=source;
      if (!/\.(qm1|txt|csv)$/i.test(path)) continue;
      const file=handle?await handle.getFile():source.file;
      const {size,lastModified}=file;
      let meta=await db.index(path);
      if (!meta || size!==meta.size || lastModified!==meta.lastModified) {
        meta={size,lastModified,description:'按选段解析',codes:''};
        if (/\.qm1$/i.test(path)) {
          try {
            meta.index=await work({kind:'index',file},signal);
          } catch (err) {
            signal.throwIfAborted();
            skipped++;
            continue;
          }
          const first=Math.min(...meta.index.map(x=>x.first));
          const last=Math.max(...meta.index.map(x=>x.last));
          const year=t=>new Date(t*1000).getUTCFullYear();
          meta.description=year(first)+(year(first)===year(last)?'':'–'+year(last))+' · '+meta.index.length+' 个标的';
          meta.codes=meta.index.map(x=>x.symbol+' '+x.name).join(' ');
        }
        await db.writeIndex(path,meta);
        changed++;
      }
      signal.throwIfAborted();
      const {description,codes}=meta;
      entries.set(path,{...source,size,lastModified,description,search:(path+' '+description+' '+codes).toUpperCase()});
      if (entries.size%50===0) status('已检查 '+entries.size+' 份文件…');
    }
    signal.throwIfAborted();
    await db.trim(entries);
    ui.directory.hidden=!entries.size;
    ui.forget.hidden=false;
    renderFiles();
    status('目录共 '+entries.size+' 份行情文件，新增或更新 '+changed+' 份，复用 '+(entries.size-changed)+' 份索引。'
      +(skipped?'另有 '+skipped+' 份 QM1 无法识别。':''));
  }
  async function openFolder(dir,signal) {
    const db=await storage();
    if (!folder || !await dir.isSameEntry(folder)) await db.resetFolder(dir);
    signal.throwIfAborted();
    folder=dir;
    ui.directoryName.textContent=dir.name;
    ui.reopen.hidden=ui.forget.hidden=false;
    await scanFolder(walk(dir,dir.name+'/',signal),signal);
  }
  ui.chooseFolder.onclick=run(async signal=>{
    if (!window.showDirectoryPicker) {ui.folderFiles.click();return;}
    let dir;
    try { dir=await window.showDirectoryPicker({mode:'read',id:'visual-history'}); }
    catch (err) {
      if (err.name==='AbortError' || signal.aborted) return;
      ui.folderFiles.click();
      return;
    }
    signal.throwIfAborted();
    await openFolder(dir,signal);
  });
  ui.reopen.onclick=run(async signal=>{
    requireThat(await folder.requestPermission({mode:'read'})==='granted','请授权读取目录或手动选择文件');
    signal.throwIfAborted();
    await openFolder(folder,signal);
  });
  ui.folderFiles.onchange=run(async signal=>{
    if (!ui.folderFiles.files.length) return;
    if (folder) await (await storage()).resetFolder(null);
    folder=null;
    ui.reopen.hidden=true;
    ui.directoryName.textContent='下次打开时请重新选择目录';
    const sources=Array.from(ui.folderFiles.files,file=>({file,path:file.webkitRelativePath || file.name}));
    await scanFolder(sources,signal);
  });
  ui.forget.onclick=run(async ()=>{
    await (await storage()).resetFolder(null);
    folder=null;entries.clear();
    ui.folderFiles.value=ui.directoryName.textContent='';
    ui.reopen.hidden=ui.forget.hidden=ui.directory.hidden=true;
    if (selectedFiles.length) { resetFiles();files=[];selectedFiles=[]; }
    status('已移除本机目录索引。已入库行情及原件均保留。');
  });
  ui.fileFilter.oninput=renderFiles;
  ui.useFiles.onclick=run(async signal=>{
    const picked=[...entries.values()].filter(x=>x.checked).sort((a,b)=>a.path.localeCompare(b.path,'zh-CN',{numeric:true}));
    requireThat(picked.length && picked.length<=32,'请先勾选 1 至 32 份行情文件');
    const chosen=[];
    for (const entry of picked) {
      signal.throwIfAborted();
      const file=entry.handle?await entry.handle.getFile():entry.file;
      requireThat(file.size===entry.size && file.lastModified===entry.lastModified,'文件有变化，请重新扫描目录');
      chosen.push(file);
    }
    signal.throwIfAborted();
    selectedFiles=picked.map(x=>x.path);
    files=chosen;
    ui.files.value='';
    await inspect(signal);
  });
  async function inspect(signal) {
    signal.throwIfAborted();
    resetFiles();
    versions('');
    if (!files.length) return;
    requireThat(files.length <= 32 && files.reduce((s,f) => s + f.size, 0) <= 8 * 1024 ** 3, '单批最多 32 个文件、8 GiB');
    format = files[0].name.split('.').pop().toUpperCase();
    requireThat(['QM1','TXT','CSV'].includes(format) && files.every(f => f.name.toUpperCase().endsWith('.' + format)),
      '请在同一批次选择同一种文件格式');
    worker = new Worker('/js/review-history-worker.js');
    if (format === 'QM1') {
      const indexes=[];
      if (selectedFiles.length) {
        const db=await storage();
        let count=0;
        for (const [i,path] of selectedFiles.entries()) {
          const meta=await db.index(path);
          const file=files[i];
          const index=meta?.size===file.size && meta.lastModified===file.lastModified ? meta.index : null;
          count+=index?.length || 0;
          requireThat(count<=20000,'单批最多 20,000 个标的块');
          indexes.push(index);
        }
      }
      catalog = await work({kind:'catalog', files,indexes}, signal);
      const list = dialog.querySelector('datalist');
      for (const c of catalog) list.appendChild(new Option(c.name, c.symbol));
      const selected = catalog.find(x => x.symbol === symbolCode());
      if (!selected && !ui.symbol.value) use(catalog[0]);
      else if (selected && (!ui.start.value || !ui.end.value)) use(selected);
      ui.catalog.textContent = catalog.length + ' 个标的 · ' + span().start + ' 至 ' + span().end;
    } else ui.catalog.textContent=files.map(f=>f.name).join('、');
    ui.txt.hidden = format === 'QM1';
    ui.options.hidden = false;
    status('请选择标的和日期，确认原始行情口径后再校验。');
  }
  function span() {
    return {start:catalog.map(x=>x.start).sort()[0], end:catalog.map(x=>x.end).sort().pop()};
  }
  ui.files.onchange = () => {
    selectedFiles=[];
    files = Array.from(ui.files.files);
    run(inspect)();
  };
  ui.scan.onclick = run(async signal => {
    if (!worker) await inspect(signal);
    const {start, end} = span();
    const plan = await calendar(start,end,signal);
    report = await work({kind:'scan', days:plan.days}, signal);
    ui.report.hidden = ui.export.hidden = false;
    const alerts = report.items.filter(x => x.errors || x.order || x.short).length;
    ui.summary.textContent = '交易日历 ' + calendarLabels[plan.source] + ' · '
      + start + ' 至 ' + end + ' · ' + report.items.length + ' 个标的（含 ' + report.items.filter(x=>x.type==='A 股').length
      + ' 个 A 股代码） · ' + report.rows.toLocaleString()
      + ' 根 · 覆盖 ' + report.covered + ' 日 · ' + alerts + ' 个标的需核查。整包缺日 '
      + report.missing.length + ' 天 ' + report.missing.slice(0, 16).join('、') + (report.missing.length > 16 ? '…' : '');
    showReport();
    status('本机检查完成，未上传任何行情。可按名称筛选或导出报告。');
    ui.report.scrollIntoView({block:'nearest'});
  });

  function explain(c) {
    return c.bars.toLocaleString() + ' 根 · ' + c.first + ' 至 ' + c.last + ' · ' + c.days + ' 日'
      + (calendarLabels[c.calendar] ? ' · ' + calendarLabels[c.calendar] : '')
      + (c.missing.length ? ' · 缺 ' + c.missing.length + ' 日（停牌或原因待核）' + c.missing.slice(0,4).join('、') : '')
      + (c.short.length ? ' · 分钟不齐 ' + c.short.length + ' 日' : '')
      + (c.extra.length ? ' · 日历外 ' + c.extra.length + ' 日' : '')
      + (c.auction ? ' · 独立竞价 ' + c.auction + ' 根' : '');
  }

  ui.preview.onclick = run(async signal => {
    ui.commit.hidden = true;
    if (!worker) await inspect(signal);
    const q = query(), qm = format === 'QM1';
    const entry = catalog.find(c => c.symbol === q.symbol);
    requireThat(!qm || entry, '原包未找到 ' + q.symbol);
    const plan=await calendar(q.start,q.end,signal);
    signal.throwIfAborted();
    const sourcePeriod = qm ? '1m' : ui.native.value;
    const cfg = {encoding:ui.encoding.value, columns:ui.fields.value,
      startClock:ui.clock.value === 'start', cumulative:ui.cumulative.value === '1'};
    const meta = { ...q, period:sourcePeriod, format, name:entry ? entry.name : q.symbol, category:entry?.type,
      adjust:ui.adjust.value, volume_unit:ui.volume.value, amount_unit:ui.amount.value,
      file_key: JSON.stringify([files.map((f,i)=>[selectedFiles[i] || f.name, f.size, f.lastModified]), qm ? null : cfg])};
    const db=await storage();
    const item=await db.begin(meta);
    let n = 0, bytes = 0;
    const savePart = async data => {
      await db.append(item.id,n,data);
      signal.throwIfAborted();
      bytes += data.byteLength;
      status('本机已校验 ' + (++n) + ' 个分块 · ' + (bytes / 1024).toFixed(1) + ' KiB');
    };
    const job = qm ? {...q, kind:'extract'} : {...q, ...cfg, period:sourcePeriod, kind:'text', files};
    await work(job, signal, savePart);
    signal.throwIfAborted();
    staged = await db.confirm(item.id,n,plan);
    const existing = staged.state === 'published';
    if (existing) versions(staged.id);
    const warnings = staged.duplicates + ' 根重复 · ' + staged.zero + ' 根零量平价';
    status(q.symbol + ' · ' + explain(staged.coverage) + ' · ' + warnings
      + (existing ? ' · 已在本机历史库中。' : ' · 确认后保存为本机独立版本。'));
    ui.commit.hidden = existing;
  });
  ui.commit.onclick = run(async signal => {
    const result = await (await storage()).publish(staged.id);
    ui.commit.hidden = true;
    await refresh(signal,false);
    versions(result.id);
    status(result.symbol + ' 已在本机入库，点击查询本地库或从数据集打开。');
    dialog.querySelector('.rh-body').scrollTop = 0;
  });
  for (const el of dialog.querySelectorAll('input, select')) {
    if (el === ui.search || el === ui.issues || el === ui.version || el === ui.fileFilter || el === ui.cacheSymbol || el === ui.cacheYear) continue;
    el.addEventListener('input', () => {
      if (!ui.commit.hidden) status('条件已变化，请重新校验。');
      ui.commit.hidden = true;
    });
  }
  function base(id) { return '/datasets/' + encodeURIComponent(id) + '/bars'; }
  async function more(id, after, signal, localHistory=false) {
    if (localHistory) return (await storage()).read(id,{after},signal);
    // Only a server-issued identifier may appear in a request URL. Reopened
    // drafts can resume without having opened the history dialog first.
    if (!library.some(item=>!item.local && item.id===id)) {
      const remote=await get('/datasets',signal);
      requireThat(remote.items.some(item=>item.id===id),'来源版本已移除');
    }
    return get(base(id) + '?after=' + encodeURIComponent(after), signal);
  }
  function compatible(item, period) {
    return period === '1d' || parseInt(period,10) % parseInt(item.period,10) === 0;
  }
  async function openSet(item, q, signal) {
    requireThat(item.symbol === q.symbol && item.start <= q.end && item.end >= q.start,
      '所选版本不覆盖该标的或日期，请修改条件或选择自动匹配。');
    requireThat(compatible(item, q.period), '此数据集不能合成目标周期，请选择更小的源周期');
    const db=item.local ? await storage() : null;
    const read = async args => {
      if (db) return db.read(item.id,{start:q.start,end:q.end,...args},signal,
        args.coverage?await calendar(q.start,q.end,signal):null);
      const params=new URLSearchParams({start:q.start,end:q.end,...args});
      return get(base(item.id)+'?'+params,signal);
    };
    const coverage = await read({coverage:'1'});
    requireThat(coverage.bars <= 65000, '单次复盘最多载入 65,000 根原始行情，请缩短日期');
    if ((coverage.missing.length || coverage.short.length || coverage.extra.length)
        && !window.confirm(explain(coverage) + '\n仅打开有数据的记录，继续吗？')) return;
    const warm = await read({warmup:'1'});
    const bars = [];
    let cursor = '';
    while (true) {
      const page = await read({after:cursor});
      bars.push(...page.bars);
      status('正在读取 ' + bars.length + ' / ' + coverage.bars);
      if (!page.hasMore) break;
      cursor = bars[bars.length-1].time;
    }
    requireThat(bars.length === coverage.bars, '版本或行数有变化，请重新选择');
    const loaded = await ReviewApp.load({...studies, ...practiceOptions(), type:'interval', symbol:item.symbol, name:item.name,
      period:item.period, targetPeriod:q.period, bars, warmup:warm.bars, datasetId:item.id,localHistory:!!item.local,
      adjust:item.adjust, volumeUnit:item.volume_unit, amountUnit:item.amount_unit,
      source:item.format + (item.local?' · 本机历史库':' · 服务器历史库')}, {}, signal);
    if (loaded !== false) dialog.close();
  }
  function describe(item) {
    const market=item.symbol.slice(-2);
    if (item.category) return market+' · '+item.category;
    const category=/^(000\d{3}\.SH|399\d{3}\.SZ)$/.test(item.symbol)?'指数':
      /^(5[01]\d{4}\.SH|1[58]\d{4}\.SZ)$/.test(item.symbol)?'基金 / ETF':
      /^(60|68|00|30)|\.BJ$/.test(item.symbol)?'A 股':'其他';
    return market+' · '+category;
  }
  async function refresh(signal,remote=true) {
    const rowsLocal=await (await storage()).datasets();
    let server=library.filter(x=>!x.local);
    if (remote) {
      try { server=(await get('/datasets',signal)).items.map(x=>({...x,local:false})); }
      catch (err) {
        signal.throwIfAborted();
        if ([401,403,409].includes(err.status)) throw err;
        ReviewIO.assertOwner(owner);
      }
    }
    library = [...rowsLocal,...server];
    versions();
    ui.count.textContent = '本机 '+rowsLocal.length+' 个 · 服务器只读 '+server.length+' 个';
    const options=(el,values,label)=>{
      const value=el.value;
      el.replaceChildren(new Option(label,''),...[...new Set(values)].sort().map(v=>new Option(v,v)));
      if(values.includes(value)) el.value=value;
    };
    ui.cleanup.hidden=!rowsLocal.length;
    options(ui.cacheSymbol,rowsLocal.map(x=>x.symbol),'全部标的');
    options(ui.cacheYear,rowsLocal.flatMap(x=>x.years),'全部年份');
    if (!library.length) { ui.library.textContent = '还没有数据集，请从下方导入。'; return; }
    const rows = library.map(item => {
      const ready = item.state === 'published';
      const pick = button(item.symbol + ' ' + (item.name === item.symbol ? '' : item.name), () => use(item));
      const action = ready ? button('打开', run(async signal => {
        use(item);
        await openSet(item, query(), signal);
      })) : !item.local ? '只读' : button(item.state === 'preview' ? '待确认' : '未完成', () => {
        use(item); status('请重选原文件和相同设置，点击本机解析并校验。');
      });
      const del = !item.local?'只读':button('移除', run(async signal => {
        if (!window.confirm('移除此本机版本？原件和已保存快照保留，后续无法继续读取该版本。')) return;
        await (await storage()).remove({id:item.id});
        if (staged?.id === item.id) ui.commit.hidden = true;
        await refresh(signal,false);
        status('已移除此版本');
      }));
      return [pick,describe(item),item.period + ' · ' + adjustment[item.adjust],
        item.start + ' 至 ' + item.end, item.size.toLocaleString(),
        (item.local?'本机 ':'服务器 ')+item.format + ' · ' + item.id.slice(0,6), action, del];
    });
    table(ui.library, ['标的','市场 · 类别','周期', '选段', '根数', '版本', '', ''], rows);
  }
  ui.purge.onclick=run(async signal=>{
    const symbol=ui.cacheSymbol.value,year=ui.cacheYear.value;
    requireThat(symbol || year,'请先选择要清理的标的或年份');
    const scope=(symbol || '全部标的')+' · '+(year?year+' 年已入库行情':'所有年份，含未完成任务');
    if (!window.confirm('确认清理本机缓存？\n'+scope+'\n保留原始文件和已保存的复盘稿。')) return;
    const count=await (await storage()).remove({symbol,year});
    ui.commit.hidden=true;
    await refresh(signal,false);
    status('已清理 '+count+' 个版本的匹配行情。');
  });
  ui.query.onclick = run(async signal => {
    const q = query(), selected = ui.version.value;
    await refresh(signal,false);
    if (selected) {
      const chosen = library.find(item => item.id === selected && item.state === 'published');
      requireThat(chosen, '所选版本已移除，请重新选择。');
      return openSet(chosen, q, signal);
    }
    const matches = library.filter(item => item.local && item.symbol === q.symbol && item.state === 'published'
      && item.start <= q.end && item.end >= q.start && compatible(item, q.period));
    requireThat(matches.length, '本机暂无匹配数据，可导入文件或手动指定服务器版本。');
    const full = matches.filter(x => x.start <= q.start && x.end >= q.end);
    const choices = full.length ? full : matches;
    choices.sort((a,b) => Number(b.period === q.period) - Number(a.period === q.period));
    const item = choices[0];
    if (choices.length > 1 && !window.confirm('匹配多个版本。打开 ' + item.format + ' ' + item.id.slice(0,6)
      + '（' + item.period + ' / ' + adjustment[item.adjust] + '）？也可取消后指定本地查询版本。')) return;
    await openSet(item, q, signal);
  });
  ui.online.onclick = run(async signal => {
    const result = await ReviewApp.online({...query(), studies:{...studies, ...practiceOptions()}}, signal);
    if (result !== false) dialog.close();
  });

  function open(options = {}) {
    if (dialog.open) return;
    ReviewIO.assertOwner(ReviewApp.user_id);
    files = []; selectedFiles=[]; entries.clear();folder=null;
    ui.directory.hidden=ui.forget.hidden=ui.reopen.hidden=true;
    ui.folderFiles.value=ui.directoryName.textContent='';
    resetFiles();
    owner = ReviewApp.user_id;
    studies = {};
    for (const field of ['indicators', 'maPeriods', 'bollParams', 'logScale']) {
      if (options.studies?.[field] !== undefined) studies[field] = options.studies[field];
    }
    ui.library.replaceChildren();
    library = [];
    versions('');
    ui.count.textContent = '';
    ui.files.value = ui.search.value = ui.issues.value = '';
    ui.practice.value = options.startBlind ? 'blind' : '';
    ui.untilLabel.hidden = !options.startBlind;
    ui.until.value = '';
    ui.symbol.value = options.symbol || '';
    ui.start.value = (options.start || '').slice(0,10);
    ui.end.value = (options.end || '').slice(0,10);
    ui.period.value = options.period || '1m';
    if (!ui.period.value) ui.period.value = '1m';
    dialog.showModal();
    status('正在读取历史库…');
    run(async signal => {
      const db=await storage();
      folder=await db.folder();
      ui.reopen.hidden=!folder;
      ui.forget.hidden=!folder && !await db.hasIndexes();
      ui.directoryName.textContent=folder?.name || '';
      await refresh(signal);
      status('选择本地数据集，或按日期导入文件。');
    })();
  }
  window.ReviewHistory = { open, more };
})();
