/* The host and the trades iframe share an isolated loopback origin. */
(async function () {
  const frame = document.getElementById('viewport');
  const scenario = frame.dataset.scenario;
  const progress = step => console.info('[batch-trade]', scenario, Math.round(performance.now()), step);
  const assert = (ok, label) => { if (!ok) throw new Error(label); };
  const pause = () => new Promise(resolve => setTimeout(resolve, 20));

  async function waitFor(predicate, message) {
    const end = performance.now() + 4000;
    while (!predicate() && performance.now() < end) await pause();
    assert(predicate(), message);
  }

  async function exercise(width, height) {
    progress('加载离线交易样本');
    const trade = (await (await fetch('/api/trades')).json()).trades[0];
    progress('加载交易页面');
    frame.width = width;
    frame.height = height;
    const loaded = new Promise(resolve => { frame.onload = resolve; });
    frame.src = '/trades.html?test-width=' + width;
    await loaded;
    const win = frame.contentWindow;
    const doc = frame.contentDocument;
    const get = selector => doc.querySelector(selector);
    const visible = el => el && el.checkVisibility() && el.getBoundingClientRect().height > 0;
    const viewportButton = el => {
      const rect = el.getBoundingClientRect();
      const hit = doc.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
      return rect.top >= 0 && rect.bottom <= win.innerHeight && el.contains(hit);
    };
    const inputValue = (el, value) => {
      el.value = value;
      el.dispatchEvent(new win.Event('input', {bubbles: true}));
    };
    assert(win.innerWidth === width && win.innerHeight === height, '测试视口尺寸');
    await waitFor(() => get('.row-actions button'), '交易列表未载入');
    if (scenario === 'valuation') {
      const pnl = id => get(`[data-tip-id="${id}"]`).textContent;
      await waitFor(() => pnl(1).includes('+264.01'), '混合买卖以未舍入持仓成本估值');
      assert(pnl(1).includes('3.06') && pnl(2).includes('-15.03'), '融资利息及清仓后普通买入的半分费用');
      assert(get('#stat-cards').textContent.includes('+241.67'), '持仓浮盈用精确总成本且不含费用');
      const holding = win.buildOpenPositionRows().find(row => row.symbol === '000001.SZ');
      assert(holding.floatPnl.toFixed(2) === '241.67', '持仓分布与概览使用相同成本');
      if (width > 640) {
        get('[data-tip-id="1"]').dispatchEvent(new win.MouseEvent('mouseover', {bubbles: true}));
        assert(/股价变动.*\+290.*融资利息.*3\.06.*最终盈亏.*\+264\.01/s.test(get('#pnl-tip').textContent),
          '盈亏详情将本轮已实现和未实现价差合并计费');
      }
      return;
    }
    const writes = [];
    let finishWrite;
    let refreshedTrade, releaseList;
    let expectedMethod = 'PUT';
    let expectedId = trade.id;
    const originalFetch = win.fetch.bind(win);
    let minuteReads = 0, finishLookup;
    win.fetch = (url, options) => {
      if (String(url).startsWith('/api/trades/minute-bars?')) {
        minuteReads++;
        const args = new URL(url, win.location.href).searchParams;
        const candles = {symbol: args.get('symbol'), date: args.get('date'), phase: 'end',
          sessions: [['09:30','11:30'], ['13:00','15:00']], bars: [
            {time: '10:04', low: 10, high: 10.23}, {time: '10:32', low: 10.23, high: 10.4},
            {time: '15:00', low: 10.4, high: 10.4},
          ]};
        if (args.get('date') === '2024-03-04') {
          return new Promise(resolve => { finishLookup = () => resolve(win.Response.json(candles)); });
        }
        if (args.get('date') === '2022-01-01') return win.Response.json({error: '超出历史范围'}, {status: 422});
        return Promise.resolve(win.Response.json(candles));
      }
      if (refreshedTrade && /^\/api\/trades\?/.test(url)) {
        return new Promise(resolve => {
          releaseList = () => resolve(win.Response.json({trades: [refreshedTrade], total: 1}));
        });
      }
      if (!['PUT', 'POST'].includes(options?.method)) return originalFetch(url, options);
      const expectedUrl = expectedMethod === 'PUT' ? '/api/trades/' + expectedId : '/api/trades';
      assert(options.method === expectedMethod && url === expectedUrl, '交易 API 的写入方式和 URL');
      writes.push(JSON.parse(options.body));
      return new Promise(resolve => {
        finishWrite = (status, payload = status >= 400 ? {error: '离线保存失败'} : {}) =>
          resolve(win.Response.json(payload, {status}));
      });
    };
    const list = get('#legs-list');
    const review = get('#batch-review-btn');
    const confirm = get('#batch-confirm');
    const back = get('#batch-back');
    const changeText = () => get('#batch-changes').textContent;
    const rows = () => [...list.querySelectorAll('.leg-row')];
    const header = row => row.querySelector('summary, [aria-expanded]');
    const field = (row, key) => row.querySelector('[data-leg-field="' + key + '"]');
    const editor = get('#trade-editor-body');
    function centered(panel) {
      const box = panel.getBoundingClientRect();
      return Math.abs(box.left + box.right - win.innerWidth) < 2 &&
        Math.abs(box.top + box.bottom - win.innerHeight) < 2 && box.top >= 0 &&
        box.left >= 11 && box.bottom <= win.innerHeight;
    }
    function key(key) {
      doc.activeElement.dispatchEvent(new win.KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
    }
    async function unlock(accept = true) {
      const trigger = get('#trade-unlock');
      const mask = get('#modal-mask');
      assert(centered(mask.querySelector('.modal')), '交易查阅框在可视区域居中');
      trigger.focus();
      trigger.click();
      const dialog = get('#visual-dialog[open]');
      assert(editor.disabled && dialog && centered(dialog.querySelector('.modal')), '切换编辑须二次确认');
      assert(doc.activeElement === dialog.querySelector('.modal-cancel'), '默认聚焦取消');
      if (accept) dialog.querySelector('.primary').click();
      else key('Escape');
      await Promise.resolve();
      assert(!dialog.open && mask.open && editor.disabled === !accept &&
        win.getComputedStyle(doc.documentElement).overflow === 'hidden', '只关闭最上层并保持滚动锁');
      if (!accept) assert(doc.activeElement === trigger, '取消后焦点回到切换编辑');
    }
    async function saveReviewed(id) {
      expectedId = id;
      expectedMethod = id ? 'PUT' : 'POST';
      const count = writes.length;
      assert(visible(confirm), '必须先核对批次再保存');
      confirm.click();
      await waitFor(() => writes.length === count + 1, '确认提交批次');
      finishWrite(200);
      await waitFor(() => !visible(get('#modal-mask')), '保存成功');
      return writes[count];
    }
    if (scenario === 'financing') {
      progress('融资标识、费用及无报价的持仓');
      const records = get('#trade-tbody').rows;
      for (const row of records) {
        const interest = row.querySelector('.row-pnl .financing-interest');
        assert(visible(row.querySelector('.badge.financed')) && visible(interest) &&
          interest.textContent.includes(row === records[4] ? '8.16' : '20.97'), '单笔、批次、缺报价持仓均显示融资利息');
        win.scrollBy(0, interest.getBoundingClientRect().top - height / 2);
        assert(viewportButton(interest) && interest.getBoundingClientRect().right <= width,
          width + 'px 融资利息可见');
      }
      const fees = get('#trade-fees-summary');
      assert(visible(fees) && fees.textContent.includes('78.57') && fees.textContent.includes('29.13'),
        '手续费汇总单列融资利息');
      if (width > 640) {
        const pnl = records[2].querySelector('.pnl-cell');
        pnl.dispatchEvent(new win.MouseEvent('mouseover', {bubbles: true}));
        assert(/融资利息.*20\.97.*费用合计.*49\.69/s.test(get('#pnl-tip').textContent), '盈亏详情列出利息');
        pnl.dispatchEvent(new win.MouseEvent('mouseout', {bubbles: true}));
        const partial = records[4].querySelector('.pnl-cell');
        partial.dispatchEvent(new win.MouseEvent('mouseover', {bubbles: true}));
        assert(get('#pnl-tip .tip-row .tip-v').textContent === '0', '平价分批卖出的股价变动不含舍入尾差');
        assert(/融资利息.*8\.16.*费用合计.*28\.88/s.test(get('#pnl-tip').textContent), '半分按展示金额取整');
        partial.dispatchEvent(new win.MouseEvent('mouseout', {bubbles: true}));
      }

      progress('已有单笔保留原利率并可取消融资');
      win.openModal(75);
      const financed = get('#t-financed');
      assert(financed.checked && financed.matches(':disabled'), '查阅已平仓记录显示融资且只读');
      await unlock();
      get('input[name="t-type"][value="batch"]').click();
      assert(!field(rows()[0], 'financing_rate') && field(rows()[1], 'financing_rate').checked,
        '单笔转批次仅买入带融资');
      review.click();
      const converted = await saveReviewed(75);
      assert(converted.legs[1].financing_rate === 0.0699, '历史买入利率不随默认值改变');
      win.openModal(74);
      get('#t-financed').click();
      expectedId = 74;
      get('#trade-save').click();
      await waitFor(() => writes.length === 2, '提交取消融资');
      assert(writes[1].financing_rate === null, '单笔取消融资显式清除利率');
      finishWrite(200);
      await waitFor(() => !visible(get('#modal-mask')), '单笔保存成功');

      progress('批次仅改变融资选项');
      win.openModal(73);
      const [sell, buy, first] = rows();
      const box = field(buy, 'financing_rate');
      assert(review.disabled && !field(sell, 'financing_rate') && !box.checked &&
        field(first, 'financing_rate').checked, '混合资金逐笔回显，卖出没有融资选项');
      header(buy).click();
      assert(visible(box), '展开买入显示融资选项');
      box.click();
      assert(!review.disabled, '仅勾选融资也能核对');
      box.click();
      assert(review.disabled, '取消融资后恢复未改状态');
      box.click();
      review.click();
      assert(/第\s*2\s*笔.*融资.*7(?:\.0+)?%/s.test(changeText()), '核对本次新增融资及账户年利率');
      const edited = await saveReviewed(73);
      assert(edited.legs[0].financing_rate == null && edited.legs[1].financing_rate === 0.07 &&
        edited.legs[2].financing_rate === 0.0699, '保存时各笔沿用各自利率');
      assert(edited.legs[0].date === edited.legs[1].date && edited.legs.every(leg => !leg.time),
        '同日融资买卖全部留空时可按原笔序保存');

      progress('同日融资买卖的成交时间');
      assert(visible(records[3].querySelector('.financing-time-warning')), '历史融资记录显示时间待补提醒');
      win.openModal(76);
      const error = get('#modal-err');
      assert(visible(error) && error.textContent.includes('历史融资记录需要补齐'), '编辑时展示后端时间提醒');
      const [untimedSell, timedBuy] = rows();
      header(timedBuy).click();
      inputValue(field(timedBuy, 'time'), '10:05');
      const count = writes.length;
      review.click();
      assert(!visible(confirm) && writes.length === count && /2024-03-04.*补齐.*第\s*3\s*笔.*成交时间/.test(error.textContent),
        '混填时间时阻止进入核对并指出待补的卖出笔');
      const sellTime = field(untimedSell, 'time');
      await waitFor(() => visible(sellTime) && doc.activeElement === sellTime, '展开并聚焦缺失时间的卖出笔');
      inputValue(sellTime, '14:30');
      review.click();
      const fixed = await saveReviewed(76);
      assert(fixed.legs[0].time === '14:30' && fixed.legs[1].time === '10:05' && !fixed.legs[2].time,
        '同日时间补全后可保存，其他日期无需补填');

      progress('同日多笔融资买入且无卖出');
      win.openModal(78);
      const [lateBuy, untimedBuy] = rows();
      header(lateBuy).click();
      inputValue(field(lateBuy, 'time'), '13:25');
      review.click();
      assert(!visible(confirm) && /2024-03-01.*多笔融资买入.*第\s*2\s*笔/.test(error.textContent) &&
        !/第\s*1\s*笔/.test(error.textContent), '仅提示缺失时间的融资买入');
      const buyTime = field(untimedBuy, 'time');
      await waitFor(() => visible(buyTime) && doc.activeElement === buyTime, '聚焦有待补齐的融资买入');
      inputValue(buyTime, '09:50');
      review.click();
      const buys = await saveReviewed(78);
      assert(buys.legs[0].time === '13:25' && buys.legs[1].time === '09:50' && !buys.legs[2].time,
        '融资买入时间填全后，同日的自有资金买入仍可不填');

      get('#deduct-fees').click();
      await waitFor(() => fees.textContent.includes('未扣除') &&
        records[1].querySelector('.financing-interest')?.textContent.includes('未扣除'),
        '关闭扣费后保留融资标识并说明未扣除');
      get('#deduct-fees').click();
      await waitFor(() => fees.textContent.includes('29.13') &&
        records[4].querySelector('.financing-interest')?.textContent.includes('8.16'),
        '重新扣费后恢复汇总和分批交易利息');
      return;
    }
    if (scenario === 'chandelier') {
      const n = get('#t-atr-n');
      const selectModel = id => {
        get('#t-model').value = id;
        get('#t-model').dispatchEvent(new win.Event('change', {bubbles: true}));
      };
      const preview = (stop, be) => {
        assert(get('#t-ch-stop').value === stop && get('#t-ch-be').value === be,
          '吊灯初始止损与保本价应为 ' + stop + ' / ' + be);
      };
      win.openModal(73);
      assert(visible(n) && n.value === '0.5' && review.disabled, '编辑吊灯批次回填 N');
      const timing = /当日加仓.*试算.*下一交易日/;
      assert(timing.test(get('#t-ch-basis').textContent), '预览说明新均价的生效时间');
      preview('11.250', '12.300');
      inputValue(n, '0.500');
      assert(review.disabled, 'N 值等价不算变更');
      inputValue(n, '1');
      preview('10.500', '12.600');
      review.click();
      assert(changeText().includes('0.5 → 1') && changeText().includes('均价 12 元'), '单独修改 N 可核对');
      assert(timing.test(changeText()), '核对页说明新均价的生效时间');
      const edit = await saveReviewed(73);
      assert(edit.atr_n === '1' && !('stop_loss' in edit) && !('take_profit' in edit), '只提交 N');

      win.openModal(73);
      inputValue(field(rows()[1], 'price'), '16');
      preview('12.250', '13.300');
      inputValue(field(rows()[1], 'price'), '14');
      inputValue(field(rows()[0], 'quantity'), '200');
      preview('11.250', '12.300');
      assert(get('#t-ch-basis').textContent.includes('平仓前成交均价 12 元'), '平仓后显示历史均价');
      review.click();
      assert(changeText().includes('已平仓，不触发吊灯监控'), '全部卖出后关闭监控');
      assert(!timing.test(changeText()), '已平仓不提示新均价生效');
      back.click();
      inputValue(field(rows()[0], 'quantity'), '100');
      preview('11.250', '12.300');
      inputValue(n, '');
      review.click();
      assert(!visible(confirm) && get('#modal-err').textContent.includes('N'), '已启用吊灯不能直接清空 N');
      inputValue(n, '0.5');
      selectModel('');
      assert(!visible(n) && visible(get('#classic-risk')) && !get('#t-stop-loss').value, '普通模型清除派生价');
      review.click();
      assert(changeText().includes('关闭吊灯'), '核对切回普通模式');
      back.click();
      selectModel('2');
      assert(!visible(n) && !visible(get('#classic-risk')), '周频不展示吊灯和三价');
      review.click();
      const weekly = await saveReviewed(73);
      assert(!('atr_n' in weekly) && !weekly.stop_loss && !weekly.breakeven, '周频不提交吊灯 N 和派生价');

      win.openModal(74);
      get('input[name="t-type"][value="batch"]').click();
      preview('9.250', '10.300');
      assert(rows().length === 1 && n.value === '0.5', '单笔转批次保留原买入和 N');
      review.click();
      assert(/单笔买卖 → 批次.*保留 N（ATR） 0.5/.test(changeText()), '单笔转批次核对 N');
      const converted = await saveReviewed(74);
      assert(converted.type === 'batch' && converted.atr_n === '0.5' && converted.legs[0].price === 10,
        '单笔转批次保存成交价和 N');

      win.openModal(75);
      assert(visible(n) && !n.value && visible(get('#classic-risk')), '旧批次默认保留三价');
      inputValue(field(rows()[0], 'quantity'), '50');
      review.click();
      const legacy = await saveReviewed(75);
      assert(legacy.atr_n === null && legacy.take_profit === '15', '旧批次可留空 N 继续登记');
      win.openModal(75);
      inputValue(n, '0.5');
      preview('11.250', '12.300');
      review.click();
      assert(changeText().includes('未填 → 0.5') && !changeText().includes('止盈价'), '迁入吊灯核对新 N');
      const migrated = await saveReviewed(75);
      assert(migrated.atr_n === '0.5' && !('take_profit' in migrated), '旧批次启用吊灯后不发送旧三价');

      win.openModal();
      await selectStock();
      get('input[name="t-type"][value="batch"]').click();
      selectModel('1');
      get('.legs-toolbar button').click();
      for (const [key, value] of [['price', '10'], ['quantity', '100'], ['date', '2024-03-01']]) {
        inputValue(field(rows()[0], key), value);
      }
      review.click();
      assert(!visible(confirm) && get('#modal-err').textContent.includes('N'), '新建吊灯批次必须填写 N');
      inputValue(n, '0.5');
      preview('9.250', '10.300');
      review.click();
      const created = await saveReviewed();
      assert(created.type === 'batch' && created.atr_n === '0.5' && created.legs.length === 1 && !minuteReads,
        '新建吊灯批次提交成交与 N，不查询分钟行情');
      return;
    }
    const actions = [...doc.querySelectorAll('#trade-tbody .row-actions button:first-child')];
    assert(actions.map(b => b.textContent).join(',') === '查看,查看,查看,编辑,编辑',
      '已平仓两类与已到期逆回购显示查看，其余显示编辑');
    const models = [...doc.querySelectorAll('#trade-tbody td[data-label="模型"]')];
    assert(models.map(cell => cell.textContent).join(',') === '趋势模型,历史模型,—,—,无',
      '交易记录模型列只显示模型名，无模型仍显示原占位');

    function checkProfit(row, values, bounds, offset) {
      const profit = row.querySelector('[data-label="盈亏"], [data-label="净收益"]');
      const actionsCell = row.querySelector('.row-actions');
      assert(profit.nextElementSibling === actionsCell, '盈亏和净收益应在操作列左侧');
      win.scrollBy(0, profit.getBoundingClientRect().top - win.innerHeight / 2);
      const mobile = win.innerWidth <= 640;
      const limit = mobile ? bounds.right : actionsCell.getBoundingClientRect().left;
      if (!mobile) {
        assert(Math.abs(profit.getBoundingClientRect().right - limit) <= 1,
          win.innerWidth + 'px 盈亏与操作列应相邻，scrollLeft=' + offset);
      }
      const parts = profit.querySelectorAll('span > span');
      for (const [index, value] of values.entries()) {
        const el = parts[index];
        const box = el.getBoundingClientRect();
        assert(el.textContent === value && box.left >= bounds.left && box.right <= limit && viewportButton(el),
          win.innerWidth + 'px 盈亏可见 ' + value + '，scrollLeft=' + offset);
        if (mobile || profit.dataset.label === '净收益') continue;
        el.dispatchEvent(new win.MouseEvent('mouseover', {bubbles: true}));
        const tip = get('#pnl-tip');
        assert(visible(tip) && values.every(text => tip.textContent.includes(text)),
          '悬浮金额或收益率应显示本笔盈亏明细');
        el.dispatchEvent(new win.MouseEvent('mouseout', {bubbles: true}));
      }
    }

    if (scenario === 'layout') {
      const wrap = get('#trade-tbody').closest('.table-wrap');
      const charts = [...doc.querySelectorAll('.chart')];
      const cards = [...doc.querySelectorAll('#stat-cards .card')];
      const profitHeader = get('.table-wrap th.row-pnl');
      const actionsHeader = get('.table-wrap th.row-actions');
      assert(profitHeader.textContent === '盈亏' && profitHeader.nextElementSibling === actionsHeader,
        '盈亏表头在操作表头左侧');
      for (const viewWidth of [2160, 1920, 1600, 1440, 1366, 1280, 1200, 1199, 1024, 900, 840, 768, 1024, 641, 640, 390, 320]) {
        progress('检查列表和图表宽度 ' + viewWidth);
        frame.width = viewWidth;
        await waitFor(() => win.innerWidth === viewWidth && charts.every(chart =>
          Math.abs(chart.querySelector('canvas')?.clientWidth - chart.clientWidth) <= 1),
          viewWidth + 'px 图表画布应随容器宽度调整');
        const page = doc.documentElement;
        const padding = viewWidth >= 1200 ? 16 : 12;
        const expectedWidth = Math.min(1920, page.clientWidth) - padding * 2;
        assert(Math.abs(wrap.offsetWidth - expectedWidth) <= 1 && page.scrollWidth <= page.clientWidth + 1,
          viewWidth + 'px 主区域用足可用宽度，缩窄时页面无横向溢出');
        const total = cards[0].querySelector('.value');
        assert(total.textContent === '+1,234,567.89' && total.scrollWidth <= total.clientWidth + 1,
          viewWidth + 'px 概览完整显示七位数总盈亏');
        if (viewWidth >= 840) {
          const columns = cards.filter(card => card.offsetTop === cards[0].offsetTop).length;
          assert(cards.length === 10 && columns === (viewWidth >= 1600 ? 10 : 5),
            viewWidth + 'px 桌面概览每行卡片数量');
        }
        const bounds = wrap.getBoundingClientRect();
        const maxOffset = wrap.scrollWidth - wrap.clientWidth;
        const records = get('#trade-tbody').rows;
        const offsets = [0, Math.floor(maxOffset / 2), maxOffset];
        for (const offset of new Set(offsets)) {
          wrap.scrollLeft = offset;
          if (viewWidth > 640) {
            const header = profitHeader.getBoundingClientRect();
            const actions = actionsHeader.getBoundingClientRect();
            assert(header.left >= bounds.left && Math.abs(header.right - actions.left) <= 1 && actions.right <= bounds.right,
              viewWidth + 'px 两列表头应相邻且可见，scrollLeft=' + offset);
          }
          checkProfit(records[0], ['+1,234,567.89', '+12.34%'], bounds, offset);
          checkProfit(records[1], ['-1,235,000', '-12.35%'], bounds, offset);
          checkProfit(records[2], ['+0.05'], bounds, offset);
          checkProfit(records[3], ['+0.05', '预期'], bounds, offset);
          for (const button of wrap.querySelectorAll('.row-actions button')) {
            // Only scroll vertically as a reader would while moving through the list.
            const top = button.getBoundingClientRect().top;
            win.scrollBy(0, top - win.innerHeight / 2);
            const box = button.getBoundingClientRect();
            assert(box.left >= bounds.left && box.right <= bounds.right && viewportButton(button),
              viewWidth + 'px ' + button.textContent + '应可直接点击，x=' + Math.round(box.left)
              + '…' + Math.round(box.right) + '，列表右界=' + Math.round(bounds.right) + '，scrollLeft=' + offset);
          }
        }
        if (viewWidth > 640) {
          const profit = records[0].querySelector('.row-pnl');
          const reason = profit.previousElementSibling;
          assert(reason.getBoundingClientRect().right <= profit.getBoundingClientRect().left + 1,
            viewWidth + 'px 横滚至末尾时，卖出理由仍可完整显示');
        }
        wrap.scrollLeft = 0;
        if (viewWidth <= 640 || viewWidth >= 1600) {
          assert(maxOffset <= 1, viewWidth + 'px 手机卡片或宽屏表格无需横向滚动');
        }
        for (const action of [actions[1], actions[2]]) {
          const name = action.closest('tr').querySelector('.trade-name');
          assert(name.scrollWidth > name.clientWidth && name.closest('[title]').title.includes(name.textContent),
            viewWidth + 'px 长标的名称省略且保留全称');
        }
      }
      return;
    }

    progress('费率设置与删除保护');
    const tradeFetch = win.fetch;
    let feePuts = 0, rejectFees, feeBody;
    win.fetch = (url, options) => {
      if (url !== '/api/fees' || options?.method !== 'PUT') return tradeFetch(url, options);
      feePuts++;
      feeBody = JSON.parse(options.body);
      return new Promise(resolve => {
        rejectFees = () => resolve(win.Response.json({error: '费率保存失败'}, {status: 503}));
      });
    };
    get('#btn-fees').click();
    const feeMask = get('#fee-modal-mask');
    const feeSave = get('#fee-modal-mask .primary');
    assert(centered(feeMask.querySelector('.modal')) && viewportButton(feeSave), '费率设置居中');
    assert(get('#fee-financing-rate').valueAsNumber === 6.99, '默认融资年利率百分数');
    inputValue(get('#fee-financing-rate'), '7.5');
    feeSave.click();
    feeSave.click();
    key('Escape');
    assert(feePuts === 1 && feeMask.open, '保存期间不能关闭或重复提交费率');
    assert(feeBody.financing_rate === 0.075, '融资年利率转为小数提交');
    rejectFees();
    await waitFor(() => get('#fee-err').textContent.includes('费率保存失败'), '费率错误显示在表单内');
    get('#fee-modal-mask .modal-close').click();
    assert(!feeMask.open, '费率保存失败后可关闭');
    win.fetch = tradeFetch;

    if (width === 390) {
      const remove = actions[0].closest('tr').querySelector('.danger');
      const deleted = [];
      win.fetch = (url, options) => {
        if (options?.method !== 'DELETE') return tradeFetch(url, options);
        deleted.push(url);
        return Promise.resolve(win.Response.json({error: '测试拦截删除'}, {status: 409}));
      };
      // 让原按钮与居中确认框的危险按钮重叠，复现同一坐标 80ms 内连点。
      remove.click();
      const ok = get('#visual-dialog .primary');
      const target = ok.getBoundingClientRect();
      key('Escape');
      assert(!get('#visual-dialog').open, '保护期间可以立即取消');
      const trigger = remove.getBoundingClientRect();
      win.scrollBy(0, trigger.y + trigger.height / 2 - target.y - target.height / 2);
      const rect = remove.getBoundingClientRect();
      const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
      assert(doc.elementFromPoint(x, y) === remove, '首次点击命中删除交易');
      remove.click();
      await new Promise(resolve => setTimeout(resolve, 80));
      const box = ok.getBoundingClientRect();
      assert(x > box.left && x < box.right && y > box.top && y < box.bottom, '确认与原按钮位置重叠');
      doc.elementFromPoint(x, y).click();
      await pause();
      assert(get('#visual-dialog').open && ok.disabled && !deleted.length, '连点不能确认删除');
      await waitFor(() => !ok.disabled && doc.elementFromPoint(x, y) === ok, '保护结束可正常确认');
      ok.click();
      await waitFor(() => get('#visual-dialog[open][data-tone=error]'), '接口错误显示');
      assert(deleted.join() === '/api/trades/' + trade.id, '确认只发一次删除');
      key('Escape');
      win.scrollTo(0, 0);
      win.fetch = tradeFetch;
    }

    progress('查阅和解锁');
    const reasonCells = [...actions[0].closest('tr').querySelectorAll('.reason-cell')];
    assert(reasonCells.every(el => el.querySelectorAll('.reason-line').length === 2 &&
      /另有 38 笔/.test(el.textContent)), '每侧只预览前两笔非空理由');
    assert(reasonCells[0].textContent.includes('成交记录 1') && reasonCells[0].textContent.includes('成交记录 3') &&
      !reasonCells[0].textContent.includes('成交记录 5'), '摘要保持原笔序');
    const longReason = actions[1].closest('tr').querySelector('.reason-clamp');
    assert(longReason.scrollHeight > longReason.clientHeight, '长备注在列表折为两行');
    actions[1].click();
    const readName = get('[data-trade-value="name"]');
    const stockInput = get('#t-symbol-input');
    const fullName = actions[1].closest('tr').querySelector('.trade-name').textContent;
    assert(visible(readName) && readName.textContent === fullName && !visible(stockInput) &&
      readName.parentElement.scrollWidth <= readName.parentElement.clientWidth + 1,
      '查阅时完整标的名称在面板中可换行阅读');
    const note = get('[data-trade-value="entry_note"]');
    assert(editor.disabled && visible(note) && note.textContent.includes('<文本>') &&
      note.textContent === get('#t-entry-note').value, '查阅单笔时可读完整备注');
    assert(get('[data-trade-value="exit_reason"]').textContent === '卖出理由'.repeat(35) &&
      get('[data-trade-value="exit_note"]').textContent === 'LongExitNote'.repeat(40),
      '列表截断的长理由和连续无空格备注可在查阅时读全');
    await unlock();
    assert(!visible(readName) && visible(stockInput) && !stockInput.matches(':disabled') &&
      stockInput.value.includes(fullName), '切换编辑后恢复包含完整标的名称的输入框');
    assert(get('#t-entry-reason').value === '历史买入理由', '历史理由解锁后完整保留');
    get('#trade-edit-actions button').click();
    actions[2].click();
    assert(editor.disabled && get('#t-repo-rate').matches(':disabled'), '到期逆回购只读');
    const repoName = get('#repo-panel [data-trade-value="name"]');
    const repoSymbol = get('#repo-panel [data-trade-value="symbol"]');
    const repoNote = get('#repo-panel [data-trade-value="entry_note"]');
    const repoCodeSelect = get('#t-repo-code');
    assert(visible(repoName) && repoName.textContent === '沪市逆回购'.repeat(30) &&
      repoSymbol.textContent === '204001.SH' && !visible(repoCodeSelect),
      '到期逆回购查阅显示记录里的标的全称和代码');
    assert(visible(repoNote) && repoNote.textContent === '旧记录逆回购备注 <保留>\n' + 'LegacyRepoNote'.repeat(30) &&
      repoName.parentElement.scrollWidth <= repoName.parentElement.clientWidth + 1 &&
      repoNote.parentElement.scrollWidth <= repoNote.parentElement.clientWidth + 1,
      '到期逆回购查阅保留备注全文和换行，长文本不撑宽面板');
    await unlock();
    assert(!visible(repoName) && !visible(repoNote) && visible(repoCodeSelect) &&
      repoCodeSelect.value === '204001.SH' && !repoCodeSelect.matches(':disabled') &&
      get('#t-repo-reason').value === '闲钱短期理财', '解锁后恢复逆回购编辑表单');
    get('#trade-edit-actions button').click();
    actions[3].click();
    assert(!editor.disabled && !get('#t-repo-rate').matches(':disabled'), '未到期逆回购可直接编辑');
    get('#trade-edit-actions button').click();
    actions[0].click();
    assert(editor.disabled && !visible(review) && viewportButton(get('#trade-unlock')) &&
      !visible(get('.legs-toolbar')) && !visible(get('#trade-save')), '批次查阅隐藏写操作');
    const inspected = rows()[77];
    header(inspected).scrollIntoView({block: 'center'});
    header(inspected).click();
    assert(inspected.open && field(inspected, 'quantity').matches(':disabled') &&
      visible(inspected.querySelector('.trade-read-text')) &&
      !visible(inspected.querySelector('.leg-del')), '只读时可展开正文');
    const inspectScroll = list.scrollTop;
    await unlock(false);
    get('#trade-save').click();
    assert(editor.disabled && writes.length === 0, '取消确认仍只读，保存入口守卫不写库');
    await unlock();
    assert(!field(inspected, 'quantity').matches(':disabled') && inspected.open &&
      Math.abs(list.scrollTop - inspectScroll) < 2, '确认后原位解锁并保留展开与浏览位置');
    get('#trade-edit-actions button').click();
    actions[0].click();
    assert(editor.disabled, '每次重新打开都恢复查阅');
    await unlock();
    async function selectStock() {
      inputValue(get('#t-symbol-input'), trade.symbol);
      await waitFor(() => visible(get('#t-symbol-dropdown .item')), '搜索离线样本');
      get('#t-symbol-dropdown .item').click();
    }
    function fillSimple() {
      for (const [key, value] of [['status', 'open'], ['quantity', '300'], ['entry-price', '10.23'],
        ['entry-date', '2024-03-01'], ['entry-reason', '加仓']]) {
        const el = get('#t-' + key);
        el.value = value;
        el.dispatchEvent(new win.Event(el.tagName === 'SELECT' ? 'change' : 'input', {bubbles: true}));
      }
    }
    assert(rows().length === 80, '编辑框应包含 80 笔，实际 ' + rows().length);
    assert(rows().every(row => !row.open), '80 笔默认收起');
    assert(list.clientHeight > 0 && list.scrollHeight > list.clientHeight, '明细列表独立滚动');
    assert(review.disabled && viewportButton(review), '仅查看时按钮常驻且禁用');
    assert(viewportButton(get('#legs-net-qty')), '净持仓首屏可见');
    const scroll = get('#trade-scroll');
    get('#t-stop-loss').focus();
    if (width === 390) {
      frame.height = 335;
      await waitFor(() => win.innerHeight === 335 && centered(get('#modal-mask .modal')),
        '键盘缩短可视区后表单仍居中');
    }
    await waitFor(() => scroll.scrollTop > 0 && viewportButton(get('#t-stop-loss')) &&
      viewportButton(get('#modal-mask .modal-close')) && viewportButton(review),
      '聚焦最下方的止损价时，标题和核对按钮都留在视口内');
    frame.height = height;
    await waitFor(() => win.innerHeight === height && centered(get('#modal-mask .modal')), '还原视口');

    const third = rows()[77];
    header(third).scrollIntoView({block: 'center'});
    header(third).click();
    assert(visible(field(third, 'quantity')) && review.disabled, '展开不产生修改');
    const thirdTime = field(third, 'time');
    inputValue(thirdTime, thirdTime.value.replaceAll(':', ''));
    assert(review.disabled, '相同成交时间的快捷格式不算修改');
    thirdTime.dispatchEvent(new win.FocusEvent('focusout', {bubbles:true}));
    inputValue(field(third, 'quantity'), '200');
    assert(!review.disabled && /100\s*股/.test(get('#legs-net-qty').textContent), '数量变更联动核对和持仓');
    inputValue(field(third, 'quantity'), '100');
    assert(review.disabled, '还原金额后无改动');
    inputValue(field(third, 'quantity'), '200');
    header(third).click();
    assert(!visible(field(third, 'quantity')) && header(third).textContent.includes('200'), '收起后摘要已更新');
    header(third).click();
    progress('80 笔核对、保存和重试');
    const previousScroll = list.scrollTop;
    assert(previousScroll > 0 && viewportButton(review), '浏览旧笔时不用再滚动即可核对');
    const oldRect = review.getBoundingClientRect();
    review.click();
    assert(viewportButton(confirm) && writes.length === 0, '首次点击只打开核对');
    assert(doc.elementFromPoint(oldRect.x + oldRect.width / 2, oldRect.y + oldRect.height / 2) !== confirm,
      '确认按钮避开第一次点击的位置');
    const changedLegs = changeText().match(/第\s*\d+\s*笔/g) || [];
    assert(changedLegs.length === 1 && /第\s*3\s*笔/.test(changedLegs[0]) &&
      /数量/.test(changeText()) && /100.*200/s.test(changeText()), '仅列出第 3 笔数量变化');
    key('Escape');
    assert(get('#modal-mask').open && Math.abs(list.scrollTop - previousScroll) < 2 && visible(field(third, 'quantity')) &&
      field(third, 'quantity').value === '200', '核对返回保留滚动、展开和草稿');

    review.click();
    confirm.click();
    confirm.click();
    await waitFor(() => writes.length > 0, '确认触发 PUT');
    assert(writes.length === 1, '连续点击只发一次');
    const expected = [...trade.legs].reverse().map(({id, ...leg}) => leg);
    expected[77].quantity = 200;
    assert(writes[0].legs.length === 80, '提交包含 80 笔');
    for (const [i, leg] of expected.entries()) {
      assert(Object.entries(leg).every(([key, value]) => writes[0].legs[i][key] === value),
        '交易顺序与全量字段，第 ' + (80 - i) + ' 笔');
    }
    finishWrite(503);
    await waitFor(() => /离线保存失败/.test(get('#modal-err').textContent), '原始接口错误可见');
    assert(viewportButton(get('#modal-err')), '错误消息在当前视口');
    if (!visible(confirm)) review.click();
    assert(viewportButton(confirm) && !confirm.disabled, '失败后可重试');
    confirm.click();
    await waitFor(() => writes.length === 2, '再次确认允许重试');
    assert(JSON.stringify(writes[1]) === JSON.stringify(writes[0]), '重试保留完整草稿');
    refreshedTrade = {...trade, legs: [...writes[1].legs].reverse().map((leg, i) => ({
      ...leg, id: trade.legs[i].id,
    }))};
    finishWrite(200, {trade: refreshedTrade});
    await waitFor(() => !visible(get('#modal-mask')), '提交成功关闭编辑框');
    await waitFor(() => releaseList, '刷新请求到达但尚未返回');
    get('.row-actions button').click();
    assert(field(rows()[77], 'quantity').value === '200' && review.disabled,
      '列表刷新前重新编辑，以最新 PUT 响应为基准');
    get('#trade-view-actions button').click();
    releaseList();
    refreshedTrade = null;

    get('.row-actions button').click();
    await unlock();
    get('.legs-toolbar button').click();
    progress('增删明细、风控和新建批次');
    const added = rows()[0];
    assert(rows().length === 81 && visible(field(added, 'price')) && list.scrollTop === 0,
      '新增一笔自动在顶部展开');
    inputValue(field(added, 'price'), '10');
    inputValue(field(added, 'quantity'), '100');
    inputValue(field(added, 'date'), '2024-03-01');
    review.click();
    assert(/新增/.test(changeText()) && /第\s*81\s*笔/.test(changeText()), '新增交易在核对中显示');
    back.click();
    added.querySelector('.leg-del').click();
    assert(rows().length === 80 && review.disabled, '删除刚新增的一笔后还原草稿');
    for (const [key, value] of [['take-profit', '14'], ['breakeven', '11'], ['stop-loss', '9']]) {
      inputValue(get('#t-' + key), value);
    }
    review.click();
    assert(['止盈', '保本', '止损'].every(label => changeText().includes(label)) &&
      !/第\s*\d+\s*笔/.test(changeText()), '单独调整风控也可核对');
    back.click();
    get('#trade-edit-actions button').click();
    expectedMethod = 'POST';
    get('button[onclick="openModal()"]').click();
    get('input[name="t-type"][value="batch"]').click();
    assert(!rows().length && review.disabled, '新批次空白基准');
    await selectStock();
    get('.legs-toolbar button').click();
    const first = rows()[0];
    for (const [key, value] of [['price', '10'], ['quantity', '100'], ['date', '2024-03-01'],
      ['time', '093512'], ['reason', '首笔'], ['note', '新建批次']]) {
      inputValue(field(first, key), value);
    }
    review.click();
    assert(changeText().includes(trade.symbol) && /新增第\s*1\s*笔/.test(changeText()) &&
      writes.length === 2 && changeText().includes('09:35:12'), '新建批次先核对股票和首笔成交时间');
    confirm.click();
    await waitFor(() => writes.length === 3, '确认新建触发 POST');
    assert(writes[2].type === 'batch' && writes[2].symbol === trade.symbol &&
      writes[2].legs.length === 1 && writes[2].legs[0].time === '09:35:12' &&
      writes[2].legs[0].note === '新建批次', '新批次提交内容');
    finishWrite(200);
    await waitFor(() => !visible(get('#modal-mask')), '新建成功关闭编辑框');

    expectedMethod = 'PUT';
    get('.row-actions button').click();
    await unlock();
    progress('批次转单笔');
    const simpleType = get('input[name="t-type"][value="simple"]');
    simpleType.click();
    fillSimple();
    assert(viewportButton(review) && !review.disabled && !visible(get('#trade-save')),
      '原批次转为单笔仍须核对');
    review.click();
    assert(writes.length === 3 && viewportButton(confirm) && /80\s*笔/.test(changeText()) &&
      changeText().includes('单笔'), '核对前未写入，核对页说明原 80 笔的去向');
    back.click();
    get('input[name="t-type"][value="batch"]').click();
    assert(review.disabled && rows().length === 80, '切回原批次后还原未改状态');
    simpleType.click();
    review.click();
    confirm.click();
    await waitFor(() => writes.length === 4, '确认类型转换后 PUT');
    assert(writes[3].type === 'simple' && !('legs' in writes[3]) && writes[3].quantity === 300 &&
      writes[3].status === 'open' && writes[3].entry_reason === '加仓', '完整提交目标单笔字段');
    finishWrite(200);
    await waitFor(() => !visible(get('#modal-mask')), '类型转换成功关闭编辑框');

    expectedMethod = 'POST';
    get('button[onclick="openModal()"]').click();
    await selectStock();
    fillSimple();
    assert(!visible(review) && visible(get('#trade-save')), '普通新建单笔显示原保存按钮');
    assert(!get('#t-financed').checked, '新建默认自有资金');
    get('#t-financed').click();
    progress('成交时间和按价选分钟');
    const time = get('#t-entry-time');
    const lookup = time.closest('.trade-time-field').querySelector('.minute-lookup');
    assert(minuteReads === 0, '查看长批次不取分钟行情');
    inputValue(time, '256199');
    get('#trade-save').click();
    assert(writes.length === 4 && time.getAttribute('aria-invalid') === 'true', '错误时间就地提示并保留草稿');
    inputValue(time, '0935');
    time.dispatchEvent(new win.FocusEvent('focusout', {bubbles:true}));
    assert(time.value === '09:35' && !time.hasAttribute('aria-invalid'), '快捷输入保留分钟精度');
    inputValue(get('#t-entry-date'), '2024-03-04');
    lookup.click();
    inputValue(get('#t-entry-date'), '2024-03-01');
    finishLookup();
    await pause();
    assert(!get('.minute-picker') && time.value === '09:35', '日期变化后忽略迟到的分钟查询');
    lookup.click();
    await waitFor(() => doc.querySelectorAll('.minute-options button').length === 2, '价格包含上下边界');
    inputValue(get('#t-entry-price'), '10.41');
    assert(!get('.minute-options button') && /没有匹配/.test(get('.minute-status').textContent), '无匹配保留手填时间');
    inputValue(get('#t-entry-price'), '10.23');
    inputValue(get('.minute-picker input'), '10:3');
    const selected = get('.minute-options button');
    assert(selected.textContent.includes('10:31–10:32') && minuteReads === 2, '时分前缀和价格本地筛选');
    selected.click();
    assert(time.value === '10:31' && writes.length === 4, '选择区间回填成交分钟');
    lookup.click();
    await waitFor(() => get('.minute-options button'), '复用当日行情');
    assert(minuteReads === 2, '同标的同日共用查询');
    get('.minute-close').click();
    inputValue(time, '103127');
    lookup.click();
    await waitFor(() => get('.minute-options button[data-minute="10:31"]'), '保留同分钟的成交秒数');
    get('.minute-options button[data-minute="10:31"]').click();
    assert(time.value === '10:31:27', '重选同一分钟保留已填秒数');
    inputValue(get('#t-entry-price'), '10.4');
    lookup.click();
    await waitFor(() => get('.minute-options button[data-minute="14:59"]'), '按价包含收盘柱');
    inputValue(get('.minute-picker input'), '15:00');
    get('.minute-options button').click();
    assert(time.value === '15:00', '筛选收盘时刻可回填最后一柱的收盘时间');
    inputValue(get('#t-entry-price'), '10.23');
    inputValue(time, '10:31:27');
    inputValue(get('#t-entry-date'), '2022-01-01');
    lookup.click();
    await waitFor(() => get('.minute-status')?.textContent.includes('超出历史范围'), '超期行情提示可手填');
    assert(time.value === '10:31:27' && writes.length === 4, '查询失败保留时间和草稿');
    inputValue(get('#t-entry-date'), '2024-03-01');
    get('#t-status').value = 'closed';
    get('#t-status').dispatchEvent(new win.Event('change', {bubbles:true}));
    for (const [key, value] of Object.entries({'exit-price':'10.4','exit-date':'2024-03-01',
      'exit-time':'145905','exit-reason':'减仓'})) inputValue(get('#t-' + key), value);
    get('input[name="t-type"][value="batch"]').click();
    assert(rows().length === 2 && rows().every(row => field(row, 'time').value), '单笔买卖时间带入批次');
    get('input[name="t-type"][value="simple"]').click();
    get('#trade-save').click();
    await waitFor(() => writes.length === 5, '普通单笔直接提交');
    assert(writes[4].financing_rate === 0.0699, '新融资单笔提交默认年利率');
    assert(writes[4].symbol === trade.symbol && writes[4].entry_price === 10.23 &&
      writes[4].entry_time === '10:31:27' && writes[4].exit_time === '14:59:05' &&
      !('legs' in writes[4]) && !visible(confirm), '单笔双边时间保留秒并一步保存');
    finishWrite(200);
    await waitFor(() => !visible(get('#modal-mask')), '普通单笔保存关闭编辑框');

    expectedMethod = 'PUT';
    get('.row-actions button').click();
    await unlock();
    get('input[name="t-type"][value="reverse_repo"]').click();
    progress('批次转逆回购');
    const repoCode = get('#t-repo-code');
    repoCode.value = '204001.SH';
    repoCode.dispatchEvent(new win.Event('change', {bubbles: true}));
    inputValue(get('#t-repo-rate'), '2.3');
    inputValue(get('#t-repo-date'), '2024-03-01');
    inputValue(get('#t-repo-days'), '1');
    inputValue(get('#t-repo-principal'), '1000');
    review.click();
    assert(viewportButton(confirm) && writes.length === 5 && /80\s*笔/.test(changeText()) &&
      ['逆回购', '利率', '本金', '天数'].every(label => changeText().includes(label)),
      '批次转逆回购先核对明细和目标条款');
    confirm.click();
    await waitFor(() => writes.length === 6, '确认转换为逆回购后 PUT');
    assert(writes[5].type === 'reverse_repo' && writes[5].symbol === '204001.SH' &&
      writes[5].quantity === 1000 && writes[5].entry_price === 2.3 && writes[5].repo_days === 1 &&
      !('legs' in writes[5]), '转换成逆回购后保留原逆回购接口字段');
    finishWrite(200);
    await waitFor(() => !visible(get('#modal-mask')), '逆回购转换成功关闭编辑框');
  }

  let result = {ok: true};
  try {
    if (scenario === 'financing' || scenario === 'valuation') {
      await exercise(1280, 800);
      await exercise(390, 844);
    } else if (scenario === 'mobile' || scenario === 'chandelier') await exercise(390, 844);
    else if (scenario === 'desktop' || scenario === 'layout') await exercise(1280, 800);
    else throw new Error('未知测试场景 ' + scenario);
  } catch (error) {
    result = {scenario, width: frame.width, error: String(error.stack || error)};
  }
  progress('上报结果');
  await fetch('/result', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(result)});
})();
