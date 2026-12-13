(async () => {
  const frame = document.querySelector('iframe');
  const get = selector => frame.contentDocument.querySelector(selector);
  async function wait(test,label) {
    const end = performance.now() + 4500;
    while (performance.now() < end) {
      if (test()) return;
      await new Promise(resolve => setTimeout(resolve,30));
    }
    throw Error(label + ' ' + (get('.wk [role=status]')?.textContent || ''));
  }
  async function go(url) {
    const loaded = new Promise(resolve => frame.onload = resolve);
    frame.src = url;
    await loaded;
  }
  async function confirmDialog() {
    const rule = '#visual-dialog[open] button.primary:enabled';
    await wait(() => get(rule), '确认按钮不可用');
    get(rule).click();
  }
  async function call(path, data, token) {
    const reply = await fetch('/api/' + path, {
      method: data ? 'POST' : 'GET', headers: {'Content-Type':'application/json',
        ...(token ? {Authorization:'Bearer ' + token} : {})},
      body: data ? JSON.stringify(data) : undefined
    });
    const result = await reply.json();
    if (!reply.ok) throw Error(path + ': ' + result.error);
    return result;
  }
  await go('/weekly.html');
  await wait(() => get('#login-password'), '周频账户未要求登录');
  get('#login-username').value = 'week_operator';
  get('#login-password').value = 'test-password';
  get('button.primary').click();
  await wait(() => get('#weekly')?.textContent.includes('尚未绑定周频策略'), '登录回跳及空账户提示');
  if (frame.contentWindow.location.pathname !== '/weekly.html') throw Error('登录后没有回到独立页面');
  get('#weekly-settings').click();
  const row = '#wk-bind form[data-strategy=stock]';
  await wait(() => get(row), '绑定表单');
  get(row + ' select').selectedIndex = 1;
  const capital = row + ' [name=capital]';
  if (get(capital).value !== '200000') throw Error('初始资金默认值');
  get(capital).value = '180000';
  get(row + ' button').click();
  await confirmDialog();
  await wait(() => get(row + ' .wk-tag')?.textContent === '半凯利', '模型未绑定');
  const input = get(capital);
  if (input.value !== '180000') throw Error('初始本金保存失败');
  input.value = '200000';
  get(row + ' button').click();
  await confirmDialog();
  await wait(() => get(capital) !== input && get(capital)?.value === '200000', '首次估值前编辑初始资金');
  get('#wk-new').click();
  await wait(() => get('#wk-copy'), '密钥未生成');
  const token = get('input[name=token]').value;
  if (!token.startsWith('wk_')) throw Error('密钥格式');
  get('.wk dialog button[data-close]').click();
  await wait(() => get('#wk-keys [data-revoke]'), '密钥列表');
  get('#wk-test').click();
  get('input[name=token]').value = token;
  get('.wk dialog button[type=submit]').click();
  await wait(() => get('.wk dialog [role=status]')?.textContent.includes('验证通过'), '密钥测试');
  const a = (await call('weekly/snapshot',null,token)).accounts[0];
  await call('weekly/results',{command:'screen',as_of:'2025-09-05',next_open:'2025-09-08',request_id:'plan-1',
    accounts:[{strategy:'stock',version:a.version,market_value:0,holdings:[],plan:{capital:200000,
      position_mode:'half_kelly',half_kelly:{status:'ok',fraction:.07},
      orders:[{symbol:'600000.SH',action:'buy',weight:.07,strategy_weight:.1,reference_close:10,action_qty:1300}]}}]},token);

  get('.wk dialog button[data-close]').click();
  get('#weekly-admin a[href="/weekly.html"]').click();
  await wait(() => get('[data-flow=deposit]'), '周频账户');
  if (get('#trade-tbody') || get('#t-model')) throw Error('周频账户仍包含交易录入页面');
  get('[data-flow=deposit]').click();
  get('.wk input[name=amount]').value = '25000';
  get('.wk dialog button[type=submit]').click();
  await confirmDialog();
  await wait(() => get('.wk-number')?.textContent.includes('225,000.00'), '入金未生效');
  get('[data-view=plan]').click();
  if (!get('.wk-scroll')?.textContent.includes('1,300')) throw Error('入金后原计划不应变更');
  get('[data-flow=withdraw]').click();
  get('.wk input[name=amount]').value = '100000';
  get('.wk dialog button[type=submit]').click();
  await confirmDialog();
  await wait(() => get('.wk-number')?.textContent.includes('125,000.00'), '出金未生效');
  get('[data-view=plan]').click();
  if (!get('.wk-scroll')?.textContent.includes('待复核') || get('.wk-scroll').textContent.includes('1,300')) {
    throw Error('出金后仍显示原计划买入数量');
  }
  get('#wk-change').click();
  get('.wk [name=position_mode]').value = 'equal_weight';
  get('.wk dialog button[type=submit]').click();
  await wait(() => get('#wk-preview')?.textContent.includes('600000.SH'), '切换预览');
  get('.wk dialog button[type=submit]').click();
  await wait(() => get('#weekly')?.textContent.includes('下次正式周选将切换至平均仓位'), '待生效');
  get('[data-view=stats]').click();
  await wait(() => get('.wk-chart canvas'), '实盘图表');
  frame.width = 390;
  await wait(() => get('#weekly').offsetWidth < 400,'适配小屏');
  await wait(() => get('#weekly').scrollWidth <= get('#weekly').offsetWidth + 1,'小屏溢出');
  get('#trades-entry').click();
  await wait(() => get('#f-model')?.querySelector('option[value="' + a.model_id + '"]'), '交易登记入口');
  if (get('#weekly') || frame.contentWindow.WeeklyAccounts ||
      frame.contentWindow.performance.getEntriesByType('resource').some(r => /\/api\/weekly\/account|\/weekly\.(js|css)/.test(r.name))) {
    throw Error('交易页面仍加载周频账户资源');
  }
  frame.contentWindow.openModal();
  const model = get('#t-model');
  model.value = String(a.model_id);
  model.dispatchEvent(new Event('change',{bubbles:true}));
  if (get('#chandelier-risk').style.display !== 'none' || get('#classic-risk').style.display !== 'none') {
    throw Error('周频表单仍显示风控输入');
  }
  await go('/trades.html');
  get('#weekly-entry').click();
  await wait(() => get('[data-flow=deposit]'), '交易页未能打开周频账户');
  await go('/trades.html#weekly');
  await wait(() => frame.contentWindow.location.pathname === '/weekly.html' && get('[data-flow=deposit]'), '旧书签跳转');
  await go('/quant.html');
  await wait(() => get('[data-revoke]'), '密钥撤销入口');
  if (get(capital) || !get(row + ' select').disabled) throw Error('正式运行后仍能直接修改本金或更换模型');
  get('[data-revoke]').click();
  await confirmDialog();
  await wait(() => get('#wk-keys')?.textContent.includes('已撤销'), '未撤销密钥');
})().then(() => ({ok:true}), e => ({error:e.message,stack:e.stack})).then(data =>
  fetch('/test-result',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}));
