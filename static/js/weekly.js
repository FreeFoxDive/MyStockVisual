/* Weekly portfolios are separate from intraday monitoring. Only browser-session
 * endpoints are used here. The service credential is never persisted by the UI. */
(function () {
  'use strict';
  const names = { broad: '宽基 ETF', sector: '行业 ETF', stock: '个股动量' };
  const modes = { half_kelly: '半凯利', equal_weight: '平均仓位' };
  const actions = { buy: '买入', increase: '加仓', reduce: '减仓', retain: '持有', hold: '持有', sell: '卖出', skip: '跳过' };
  const reasons = { stop: '固定止损', trail: '移动止盈', market_cash: '弱市清仓', rebalance: '周调仓',
    cash_unconfirmed: '现金待核对', kelly_unavailable: '半凯利样本不可用', zero_kelly: '半凯利为零',
    cash_or_lot: '现金或交易单位限制', rank: '动量排名', buffer: '排名缓冲', invalid_atr: 'ATR 缺失' };
  const flows = { deposit: '追加资金', withdraw: '提取资金', transfer: '策略间调拨', reconcile: '现金核对',
    income: '分红、利息', fee: '交易手续费', correct_initial: '更正初始资金' };
  const ledgerNames = { ...flows, transfer_in: '调入', transfer_out: '调出', initial: '初始资金' };
  const esc = value => String(value ?? '').replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const valid = n => n != null && n !== '' && Number.isFinite(+n);
  const fmt = (n, digits = 2) => valid(n) ? Number(n).toLocaleString('zh-CN',
    { minimumFractionDigits: digits, maximumFractionDigits: digits }) : '—';
  const pct = n => valid(n) ? fmt(n * 100) + '%' : '—';
  const price = n => fmt(n, 3);
  const tone = n => n > 0 ? 'wk-up' : n < 0 ? 'wk-down' : '';
  const colored = (n, as = fmt) => `<span class="${tone(n)}">${as(n)}</span>`;
  const text = s => esc(s || '—');
  const warn = s => `<p class="wk-warning">${esc(s)}</p>`;
  const note = s => `<p class="wk-note">${esc(s)}</p>`;
  const table = (headers, rows, empty = '暂无记录') => !rows.length ? note(empty) :
    `<div class="wk-scroll"><table><thead><tr>${headers.map(c => `<th>${c}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const stats = items => `<dl class="wk-stats">${items.map(([label,value]) =>
    `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
  const section = title => `<div class="section-title"><span class="bar"></span>${title}</div>`;
  const option = (v, title, selected) => `<option value="${esc(v)}"${selected ? ' selected' : ''}>${esc(title)}</option>`;
  const options = (dict, selected) => Object.entries(dict).map(([k,v]) => option(k,v,k === selected)).join('');
  const get = subpath => VisualApi.api('/api/weekly/' + subpath, { cache: 'no-store' });
  const post = (subpath, data) => VisualApi.api('/api/weekly/' + subpath,
      { method: 'POST', body: JSON.stringify(data), cache: 'no-store' });
  const latestPlan = a => (a.plans || []).reduce((p, row) => !p || row.as_of >= p.as_of ? row : p, null);
  const submit = label => `<div class="wk-actions"><span class="wk-spacer"></span>
    <button type="button" data-close>取消</button><button type="submit" class="primary">${label}</button></div>`;
  const notice = '<div role="status" class="wk-error"></div>';
  function dialog(root, title, content, wide = false) {
    const box = document.createElement('dialog');
    if (wide) box.className = 'wk-wide';
    box.setAttribute('aria-label', title);
    box.innerHTML = `<div class="wk-line"><span class="wk-title">${esc(title)}</span>
      <button type="button" aria-label="关闭" data-close>×</button></div>
      <form class="wk-form">${content}${notice}</form>`;
    root.append(box);
    box.addEventListener('close', () => box.remove(), { once: true });
    box.querySelectorAll('[data-close]').forEach(b => b.onclick = () => box.close());
    box.showModal();
    return box.querySelector('form');
  }
  function bindForm(form, run) {
    form.onsubmit = async event => {
      event.preventDefault();
      if (form.dataset.busy) return;
      const message = form.querySelector('[role=status]');
      const fields = new FormData(form);
      const lock = [...form.elements].filter(el => !el.disabled);
      form.dataset.busy = '1';
      lock.forEach(el => el.disabled = true);
      message.textContent = '正在处理…';
      try {
        await run(Object.fromEntries(fields), message);
        if (message.textContent === '正在处理…') message.textContent = '';
      } catch (e) {
        message.textContent = e.message;
      } finally {
        lock.forEach(el => el.disabled = false);
        delete form.dataset.busy;
      }
    };
  }

  // Model binding and service keys are managed by an administrator.
  let adminEpoch = 0, adminUser;
  async function admin(models, currentName) {
    const root = document.getElementById('weekly-admin');
    if (!root) return;
    const epoch = ++adminEpoch;
    try {
      const users = await VisualApi.api('/api/admin/users', {cache: 'no-store'});
      if (epoch !== adminEpoch) return;
      const owner = users.find(u => u.id === adminUser) || users.find(u => u.username === currentName) || users[0];
      if (!owner) return;
      adminUser = owner.id;
      root.innerHTML = section('周频策略') + `<div class="wk-actions"><label>绑定账户
        <select id="wk-owner">${users.map(u => option(u.id, u.username, u.id === adminUser)).join('')}</select></label>
        <span class="wk-note">设置仅对所选账户生效。绑定后由收盘脚本检查止盈止损。</span>
        <span class="wk-spacer"></span><a href="/weekly.html">查看我的策略账户 →</a></div>
        <div class="wk-grid wk-tool" id="wk-bind"></div>
        ${section('周频服务密钥')}
        <div class="wk-panel"><div class="wk-actions">
          <strong>${esc(owner.username)}</strong>
          <button class="primary" id="wk-new">生成密钥</button><button id="wk-test">测试连接</button>
          <span class="wk-note">轮换时请先生成新密钥并验证脚本连接，再撤销旧密钥。</span>
        </div><div id="wk-keys"></div></div>`;
      root.querySelector('#wk-owner').onchange = event => {
        adminUser = +event.target.value;
        admin(models, currentName);
      };
      const reload = () => admin(models, currentName);
      const [snapshot, result] = await Promise.all([get('account?user_id=' + adminUser), get('keys')]);
      if (epoch !== adminEpoch) return;
      const active = snapshot.accounts;
      const binding = root.querySelector('#wk-bind');
      binding.innerHTML = Object.keys(names).map(k => {
        const a = active.find(item => item.strategy === k);
        const locked = a && (a.trades.length || a.as_of);
        const opts = models.filter(m => (m.active && !active.some(item => item.model_id === m.id)) || m.id === a?.model_id);
        return `<form class="wk-item" data-strategy="${k}"><div class="wk-line"><strong>${names[k]}</strong>
            <span class="wk-tag">${a ? modes[a.position_mode] : '未绑定'}</span></div>
            <label>量化模型<select name="model" required ${locked ? 'disabled' : ''}><option value="">请选择</option>
              ${opts.map(m => option(m.id, m.name + (m.active ? '' : '（停用）'), a?.model_id === m.id)).join('')}</select></label>
            ${a && !a.initial_editable ? note('初始资金 ' + fmt(a.initial_capital) + ' 元') :
              `<label>初始资金（元）<input type="number" required step="0.01" min="0.01" name="capital" value="${a?.initial_capital ?? 200000}"></label>`}
            ${locked ? note('已有成交或估值。调整本金请在策略账户登记资金流水。') :
              `<button type="submit">${a ? '更新绑定' : '创建并绑定'}</button>`}${notice}</form>`;
      }).join('');
      binding.querySelectorAll('form').forEach(form => bindForm(form, async data => {
        const strategy = form.dataset.strategy, a = active.find(row => row.strategy === strategy);
        const model = models.find(m => m.id === +data.model);
        const yes = await VisualDialog.ask({ title: '确认绑定模型',
          message: `将「${owner.username}」的${names[strategy]}绑定至「${model.name}」，该模型下已有交易也会纳入计算，并退出本账户的盘中持仓监控。`,
          action: '确认绑定' });
        if (!yes || epoch !== adminEpoch) return;
        await post('configure', {user_id:owner.id, strategy, model_id:model.id,
          ...(a ? {version:a.version} : {}),
          ...(data.capital && +data.capital !== a?.initial_capital ? {initial_capital:+data.capital} : {})});
        try { localStorage.setItem('visual-weekly-binding', String(Date.now())); } catch (_) {}
        reload();
      }));
      const keys = result.keys.filter(k => k.user_id === adminUser);
      const dateText = t => t ? esc(String(t).replace('T',' ').slice(0,19)) : '—';
      root.querySelector('#wk-keys').innerHTML = table(
        ['密钥标识','创建时间','最后使用','状态','操作'], keys.map(k => [
          esc(k.prefix) + '…', dateText(k.created_at), dateText(k.last_used_at), k.revoked_at ? '已撤销' : '有效',
          k.revoked_at ? '—' : `<button type="button" class="danger" data-revoke="${esc(k.id)}">撤销</button>`
        ]), '该账户还没有服务密钥。');
      root.querySelectorAll('[data-revoke]').forEach(btn => btn.onclick = async () => {
        if (!await VisualDialog.ask({ title:'撤销服务密钥', message:'使用该密钥的选股任务将立即失去访问权限。', action:'撤销', tone:'danger' })) return;
        try {
          await VisualApi.api('/api/weekly/keys/' + encodeURIComponent(btn.dataset.revoke), {method:'DELETE'});
          reload();
        } catch (e) { VisualDialog.error('撤销失败', e.message); }
      });
      root.querySelector('#wk-new').onclick = async event => {
        const btn = event.currentTarget;
        btn.disabled = true;
        try {
          const data = await post('keys', {user_id:owner.id});
          const form = dialog(root, '保存密钥 · ' + owner.username,
            warn('完整密钥只展示一次。请存入选股服务器的 .env 文件，不要发送给他人。') +
            '<label>VISUAL_WEEKLY_TOKEN<input name="token" class="wk-key" readonly></label>' +
            '<div class="wk-actions"><button type="button" id="wk-copy">复制密钥</button><button type="button" data-close>已保存</button></div>');
          const input = form.elements.token;
          input.value = data.token;
          form.onsubmit = e => e.preventDefault();
          form.querySelector('#wk-copy').onclick = async e => {
            const copy = e.currentTarget;
            input.select();
            try { await navigator.clipboard.writeText(input.value); copy.textContent = '已复制'; }
            catch (_) { form.querySelector('[role=status]').textContent = '请手动复制选中的内容。'; }
          };
          form.closest('dialog').addEventListener('close', () => { input.value = ''; reload(); }, {once:true});
        } catch (e) { VisualDialog.error('密钥生成失败', e.message); }
        finally { btn.disabled = false; }
      };
      root.querySelector('#wk-test').onclick = () => {
        const form = dialog(root, '验证服务密钥',
          '<label>服务密钥<input type="password" name="token" required autocomplete="off" spellcheck="false"></label>' +
          note('仅在本服务上检查密钥及账户授权。选股服务器的网络连接请使用 check-visual 核验。') + submit('测试连接'));
        bindForm(form, async (data, message) => {
          form.elements.token.value = '';
          const result = await post('check-key', { token:data.token.trim() });
          if (!result.ok) throw new Error('密钥验证失败');
          message.className = 'wk-note';
          message.textContent = '验证通过 · ' + result.username + ' · ' +
            (result.strategies.map(s => names[s]).join('、') || '尚未绑定模型');
        });
      };
    } catch (e) {
      if (epoch === adminEpoch) root.innerHTML = section('周频策略') + warn(e.message);
    }
  }

  // Actual transactions stay in the trade editor. These controls never write fills.
  let accounts = [], selected = location.hash.slice(1), view = 'hold', chartMode = 'money', chart, reader = 0;
  const current = strategy => accounts.find(a => a.strategy === strategy);
  const currentRoot = () => document.getElementById('weekly');
  function summary(a) {
    const led = a.cash_confirmed && !a.holdings_stale;
    const e = led ? a.exposure : null;
    const label = a.error ? '需核对' : !a.cash_confirmed ? '现金待核对' :
      a.holdings_stale ? '成交待核验' : a.paused ? '已暂停' : a.pending ? '待切换' : '实际仓位';
    return `<button class="wk-item" data-strategy="${a.strategy}" aria-pressed="${selected === a.strategy}">
      <span class="wk-line"><strong>${names[a.strategy]}</strong><span class="wk-tag">${modes[a.position_mode]}</span></span>
      <span class="wk-number"><small>当前权益</small> ${fmt(led ? a.equity : null)} <small>元</small></span>
      <span class="wk-line"><small>${label} ${pct(e)}</small><small>累计收益 <strong>${colored(a.net_return,pct)}</strong></small></span>
      <span class="wk-meter" style="display:block"><i style="width:${Math.max(0,Math.min(100,(e||0)*100))}%"></i></span>
      <span class="wk-line"><small>现金 ${fmt(a.cash)}</small><small>单位净值 ${fmt(a.nav,4)}</small></span></button>`;
  }
  function portfolio(a) {
    if (a.holdings_stale) return note('成交记录已变更。核对现金后，等待收盘脚本更新风控数据。');
    return note('收盘后检查，次日开盘手动执行。首次建仓取第一笔实际成交，后续加减仓沿用原基准。价格和 ATR 已按检查日的除权除息情况换算。') +
      table(['标的','实持数量','状态','待卖数量','触发日','最近收盘','固定止损','止盈启动','移动止盈','首次建仓价','建仓 ATR','最高收盘','检查日期'],
        a.holdings.map(h => [
          text(h.symbol),fmt(h.qty,0),text(h.weekly_status),h.pending_reason ? fmt(h.pending_qty || h.qty,0) : '—',
          text(h.pending_date),price(h.basis_close),price(h.initial_stop),price((+h.entry_price) + 3 * h.atr),
          price(h.trailing_stop),price(h.entry_price),price(h.atr),price(h.high_close),text(h.as_of || h.basis_date)
        ]), '暂无已检查的持仓。首次登记真实成交后，收盘脚本会初始化风控。');
  }
  function planTable(a) {
    const p = latestPlan(a);
    if (!p) return note('暂无正式周选记录。');
    const unsafe = !a.cash_confirmed || p.after_issue_withdrawal > 0 || p.after_issue_trades;
    let head = note(`${p.as_of} 周选，计划于 ${p.next_open || '下次开盘'} 执行。数量按信号日收盘价估算，实际成交后请登记交易。`);
    if (p.after_issue_withdrawal > 0) head += warn('出单后已提取或调出资金，暂停显示买入和加仓数量。请先核对可用现金。');
    if (p.after_issue_trades) head += warn('出单后有新的成交或历史更正。此处仅供回看，请勿重复执行。');
    if (p.sizing_blocked === 'kelly_unavailable') head += warn('半凯利样本不可用，暂停买入和加仓。');
    if (p.half_kelly?.coverage_status === 'partial') head += note('该策略的半凯利历史样本仅部分覆盖。');
    return head + stats([['出单权益',fmt(p.capital)],['出单现金',fmt(p.cash)],['出单模式',text(modes[p.position_mode])],
      ['单只半凯利',pct(p.half_kelly?.fraction)],
      ['单只目标',pct(p.single_target_weight)],['估算费用',fmt(p.estimated_fees)],['预计剩余现金',fmt(p.estimated_cash)]]) +
      table(['标的','操作','变动数量','目标权重','参考收盘价','信号 ATR','原因'], (p.orders || []).map(r => {
        const blocked = unsafe && ['buy','increase'].includes(r.action);
        return [text([r.name,r.symbol].filter(Boolean).join(' ')), blocked ? '待复核' : text(actions[r.action]),
          fmt(blocked ? null : r.action_qty,0), pct(r.weight),price(r.reference_close),price(r.signal_atr),
          text(reasons[r.reason] || r.reason)];
      }), '当期没有交易计划。');
  }
  function flowTable(a) {
    return table(['实际发生时间','操作','金额（元）','关联策略','登记时间','备注'],
      [...a.flows].reverse().map(f => [text(f.at?.replace('T',' ')), text(ledgerNames[f.kind]),fmt(f.amount),
        text(names[f.peer]),text(f.created_at?.replace('T',' ')),text(f.note)]), '尚未发生资金变动。');
  }
  function charts(a) {
    const s = a.stats;
    return stats([['累计收益',colored(s.net_return,pct)],['年化收益',colored(s.cagr,pct)],['最大回撤',colored(s.max_drawdown,pct)],
      ['夏普',fmt(s.sharpe,3)],['胜率',pct(s.win_rate)],['盈亏比',fmt(s.payoff_ratio)],
      ['单笔期望收益 EV',colored(s.ev,pct)],['平均仓位',pct(s.avg_exposure)],['交易费用',fmt(s.fees)],
      ['固定止损',fmt(s.stops,0)],['移动止盈',fmt(s.trailing_exits,0)],['周调仓退出',fmt(s.weekly_exits,0)],
      ['其他退出',fmt(s.other_exits,0)]]) +
      note('使用已确认的收盘记录。收益与回撤按单位净值计算，入金和出金改变份额。胜率和盈亏比按已平仓回合统计。') +
      (a.history.length ? `<div class="wk-actions">${Object.entries({money:'权益与净投入',nav:'单位净值',drawdown:'回撤'}).map(([k,label]) =>
        `<button data-chart="${k}" class="${chartMode === k ? 'active' : ''}">${label}</button>`).join('')}</div>
        <div class="wk-chart" aria-label="策略历史曲线"></div>
        <strong>仓位模式分段</strong>
        ${table(['起始日','截止日','模式','交易日','收益率','最大回撤','夏普','平均仓位','平仓回合'],
          a.stages.map(r => [text(r.start),text(r.end),modes[r.position_mode],fmt(r.sessions,0),
            colored(r.net_return,pct),colored(r.max_drawdown,pct),fmt(r.sharpe,3),pct(r.avg_exposure),fmt(r.closed_trades,0)]))}` :
        note('尚无已确认的每日净值。'));
  }
  function mountChart(root, a) {
    const el = root.querySelector('.wk-chart');
    if (!el || !window.echarts) return;
    chart = echarts.init(el);
    const palette = getComputedStyle(root);
    const color = key => palette.getPropertyValue('--' + key).trim();
    const ink = color('axis-text');
    const percent = chartMode === 'drawdown';
    const fields = chartMode === 'money' ? [['equity','实际权益'],['net_invested','累计净投入']] :
      [[chartMode, percent ? '回撤' : '单位净值']];
    const marks = a.stages.slice(1).map(s => ({xAxis:s.start, name:modes[s.position_mode]}));
    chart.setOption({
      color: [color('btn-active'),color('model-c1')], animation: false,
      grid:{left:10,right:18,top:42,bottom:25,containLabel:true},
      legend:{textStyle:{color:ink}},tooltip:{trigger:'axis',renderMode:'richText',confine:true,
        valueFormatter: v => percent ? pct(v) : fmt(v,chartMode === 'nav' ? 4 : 2)},
      xAxis:{type:'category',data:a.history.map(r=>r.date),boundaryGap:false,
        axisLabel:{color:ink,hideOverlap:true},axisLine:{lineStyle:{color:color('border')}}},
      yAxis:{type:'value',scale:true,axisLabel:{color:ink, formatter:v => percent ? pct(v) : v},
        splitLine:{lineStyle:{color:color('chart-grid')}}},
      series:fields.map(([key,label],i)=>({name:label,type:'line',showSymbol:a.history.length < 15,
        data:a.history.map(r => r[key]),lineStyle:{width:2,type:i ? 'dashed':'solid'},
        markLine: i ? undefined : {symbol:'none',label:{position:'insideEndTop',formatter:'{b}',color:ink},
          lineStyle:{type:'dotted',color:ink},data:marks}}))
    });
  }

  const tabs = {hold:'持仓风控',plan:'最近周选',flows:'资金流水',stats:'实盘统计'};
  function render(root) {
    chart?.dispose();
    chart = null;
    const a = current(selected);
    if (!a) {
      root.innerHTML = '<div class="wk-panel"><strong>尚未绑定周频策略</strong>' +
        note('请由管理员在量化管理页为当前用户绑定策略模型，完成后刷新本页。') +
        '<button id="wk-reload">刷新账户</button></div>';
      root.querySelector('#wk-reload').onclick = () => refresh();
      return;
    }
    const tallied = a.cash_confirmed && !a.holdings_stale;
    let alerts = a.error ? warn(a.error) : '';
    if (!a.cash_confirmed) alerts += warn('成交有变动，请先核对该策略的实际可用现金。核对前只计算风控及目标权重。');
    if (a.pending) alerts += note(`下次正式周选将切换至${modes[a.pending.position_mode]}，单只上限 ${pct(a.pending.max_position_weight)}。`);
    if (a.unconfirmed_dates?.length) alerts += warn('以下估值日期待核对，未纳入统计。' + a.unconfirmed_dates.join('、'));
    if (a.net_flow) alerts += note(`上次周选后净资金变动 ${fmt(a.net_flow)} 元，新增资金从下次正式周选起参与调仓。`);
    const metrics = [['初始资金',fmt(a.initial_capital)],['累计追加',fmt(a.deposits)],['累计提取',fmt(a.withdrawals)],
      ['累计净投入',fmt(a.net_invested)],['持仓市值',fmt(tallied ? a.market_value : null)],['累计盈亏',colored(tallied ? a.pnl : null)],
      ['单只上限',pct(a.max_position_weight)],['策略份额',fmt(a.units,4)]];
    root.innerHTML = `<div class="wk-grid">${accounts.map(summary).join('')}</div>
        <div class="wk-panel">
          <div class="wk-line"><strong class="wk-title">${esc(a.model_name)}</strong>
            <small>${a.as_of ? '收盘检查 ' + esc(a.as_of) : '等待首次收盘检查'} · 金额单位为元</small></div>
          ${alerts}${stats(metrics)}
          <div class="wk-actions">${['deposit','withdraw','reconcile'].map(k =>
            `<button data-flow="${k}" class="${k === 'reconcile' && !a.cash_confirmed ? 'primary' : ''}">${flows[k]}</button>`).join('')}
            <button data-flow="income">其他资金操作</button><button id="wk-change">仓位设置</button>
            <span class="wk-spacer"></span><button id="wk-reload">刷新</button>
          </div>
          <div class="wk-nav">${Object.entries(tabs).map(([k,title]) =>
            `<button data-view="${k}" aria-pressed="${view===k}">${title}</button>`).join('')}</div>
          ${{hold:portfolio,plan:planTable,flows:flowTable,stats:charts}[view](a)}
        </div>`;
    root.querySelector('#wk-change').onclick = () => editSizing(root,a);
    root.querySelector('#wk-reload').onclick = () => refresh();
    root.querySelectorAll('[data-strategy]').forEach(b => b.onclick = () => {
      selected = b.dataset.strategy;
      history.replaceState(null, '', '#' + selected);
      render(root);
    });
    root.querySelectorAll('[data-flow]').forEach(b => b.onclick = () => editFlow(root,a,b.dataset.flow));
    root.querySelectorAll('[data-view]').forEach(b => b.onclick = () => {view = b.dataset.view; render(root);});
    root.querySelectorAll('[data-chart]').forEach(b => b.onclick = () => {chartMode = b.dataset.chart; render(root);});
    mountChart(root, a);
  }

  const flowTips = {
    deposit: '自动增加可用现金，仅在入账后的下一次正式周选参与调仓。请勿再次累加。',
    withdraw: '仅可提取已确认现金。若已有周选计划，须按剩余现金复核买单。',
    transfer: '本策略转出，所选策略同时转入。转入资金从下一次正式周选起参与调仓。',
    reconcile: '请先核实实际持仓数量（含送转），再填该策略实际可用现金余额，含此前出入金、成交及费用。此操作覆盖余额，不追加资金。',
    fee: '仅记录尚未在已核对余额中扣除的手续费，避免重复扣款。',
    income: '仅记录尚未包含在已核对余额里的分红或利息，作为投资收益计入。',
    correct_initial: '仅限更正录入错误，相关历史净值将重算。新增资金请使用追加资金。'
  };
  function editFlow(root,a,kind) {
    const targets = accounts.filter(item => item !== a);
    const form = dialog(root, names[a.strategy] + ' · 资金管理',
      `<label>资金操作<select name="kind">${options(flows,kind)}</select></label>
       <label id="wk-peer">调入策略<select name="to_strategy"><option value="">选择调入策略</option>
        ${targets.map(t => option(t.strategy,names[t.strategy])).join('')}</select></label>
       <label><span id="wk-amount"></span><input name="amount" type="number" step="0.01" required></label>
       <small id="wk-tip"></small>
       <label>发生时间（北京时间，留空为当前时间）<input type="datetime-local" name="at"></label>
       <label>备注<input name="note" maxlength="500" placeholder="可填写资金来源或核对原因"></label>
       ${submit('登记流水')}`);
    const e = form.elements;
    const onKind = () => {
      const k = e.kind.value, transfer = k === 'transfer';
      form.querySelector('#wk-peer').hidden = e.to_strategy.disabled = !transfer;
      e.to_strategy.required = transfer;
      form.querySelector('#wk-amount').textContent = (k === 'reconcile' ? '当前实际余额' : k === 'correct_initial' ? '正确的初始本金' : '发生金额') + '（元）';
      e.amount.min = k === 'reconcile' ? 0 : .01;
      e.amount.value = '';
      form.querySelector('#wk-tip').textContent = flowTips[k];
    };
    onKind();
    e.kind.onchange = onKind;
    // Stable across retries of the same form. The server rejects altered repeats.
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
    bindForm(form, async data => {
      const peer = data.to_strategy ? '至' + names[data.to_strategy] : '';
      const yes = await VisualDialog.ask({ title: flows[data.kind],
        message: `${names[a.strategy]} · ${flows[data.kind]}${peer} ${fmt(data.amount)} 元。${flowTips[data.kind]}`,
        action: '确认登记' });
      if (!yes) return;
      await post('flow',{strategy:a.strategy,version:a.version,...data,amount:+data.amount,request_id:id});
      form.closest('dialog').close();
      view = 'flows';
      await refresh();
    });
  }

  function editSizing(root,a) {
    const setting = a.pending || a;
    const startCap = +((setting.max_position_weight * 100).toFixed(6));
    const form = dialog(root, names[a.strategy] + ' · 仓位设置',
      `<div>当前为${modes[a.position_mode]}，单只上限 ${pct(a.max_position_weight)}。</div>
      <label>目标模式<select name="position_mode">${options(modes,setting.position_mode)}</select></label>
      <label>单只上限（%）<input type="number" required name="cap" min="0.000001" max="100" step="any" value="${startCap}"></label>
      <small>已有持仓在下一次有效周选按差额调整，原建仓价及风控状态不变。选择当前模式和上限可取消待切换设置。</small>
      <div id="wk-preview"></div>
      ${submit(latestPlan(a) ? '预览切换' : '保存设置')}`, true);
    const box = form.querySelector('#wk-preview');
    const button = form.querySelector('button[type=submit]');
    let reviewed = '';
    form.oninput = () => {
      reviewed = '';
      button.textContent = latestPlan(a) ? '预览切换' : '保存设置';
      box.innerHTML = '';
    };
    bindForm(form, async data => {
      const cap = +data.cap === startCap ? setting.max_position_weight : +data.cap / 100;
      const args = {strategy:a.strategy,version:a.version,position_mode:data.position_mode,max_position_weight:cap};
      const fingerprint = JSON.stringify(args);
      const unchanged = data.position_mode === a.position_mode && Math.abs(cap - a.max_position_weight) < 1e-12;
      if (unchanged) args.max_position_weight = a.max_position_weight;
      if (!unchanged && latestPlan(a) && reviewed !== fingerprint) {
        const p = await post('preview',args);
        box.innerHTML = note('仅供预览，按 ' + p.as_of + ' 周选名单估算，不产生交易指令。') +
          stats([['新单只目标',pct(p.weight)],['投入变化',fmt(p.invested_delta)],['预计费用',fmt(p.fees)],['预计剩余现金',fmt(p.estimated_cash)]]) +
          table(['标的','参考价','当前数量','目标数量','差额','金额变化','费用'],p.orders.map(r => [
            text(r.symbol),price(r.price),fmt(r.qty,0),fmt(r.target_qty,0),fmt(r.delta,0),fmt(r.amount),fmt(r.fee)]));
        reviewed = fingerprint;
        button.textContent = '保存设置';
        return;
      }
      await post('configure',args);
      form.closest('dialog').close();
      await refresh();
    });
  }

  async function refresh() {
    const root = currentRoot();
    if (!root) return;
    const seq = ++reader;
    try {
      const result = await get('account');
      if (seq !== reader) return;
      accounts = (result.accounts || []).filter(a => Object.hasOwn(names,a.strategy));
      if (!current(selected)) selected = accounts[0]?.strategy;
      render(root);
    } catch (e) {
      if (seq !== reader) return;
      root.innerHTML = warn('无法读取策略账户，请刷新核对。' + e.message) +
        '<button id="wk-retry">重试</button>';
      root.querySelector('#wk-retry').onclick = () => refresh();
    }
  }
  window.addEventListener('resize', () => chart?.resize());
  new MutationObserver(() => {
    if (chart && current(selected)) render(currentRoot());
  }).observe(document.documentElement, {attributeFilter:['data-theme']});
  window.WeeklyAccounts = { admin, refresh };
})();
