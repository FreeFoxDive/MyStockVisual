"""用离线批次核对样本检查笔号、提交值的等价比较和逐字段差异。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_test_util import run_node


MODULE = Path(__file__).resolve().parents[1] / 'static/js/batch-trade-review.js'
FIXTURE = """
const assert = require('node:assert/strict');
require(process.argv[1]);
require(require('node:path').join(require('node:path').dirname(process.argv[1]), 'trade-time-input.js'));
const {diff, batchPosition} = BatchTradeReview;
const before = {type: 'batch', name: '平安银行', symbol: '000001.SZ', model_id: 1,
  model_label: '短线', take_profit: 12, breakeven: 10, stop_loss: 9,
  legs: Array.from({length: 80}, (_, i) => ({_reviewKey: 'old:' + (80 - i),
    side: 'buy', date: '2026-12-01', time: '09:35:00', price: 10.05, quantity: 100,
    reason: null, note: '一笔分批成交'})),
};
const after = structuredClone(before);
"""


class BatchTradeReviewTest(unittest.TestCase):
    def test_chandelier_uses_remaining_fill_basis_in_execution_order(self):
        run_node(FIXTURE + """
const fill = (side, price, quantity, time, date = '2024-03-01') => ({side, price, quantity, date, time});
const first = fill('buy', '10', '100', '0935');
const second = fill('buy', 14, 100, '09:35:00');
const sell = fill('sell', 21, 100, '10:30');
const legs = [second, sell, first];
assert.deepEqual(batchPosition(legs), {quantity: 100, entry_price: 12});
assert.deepEqual(legs, [second, sell, first]);
assert.deepEqual(batchPosition([fill('buy', 9, 200, '13:00'), ...legs]),
  {quantity: 300, entry_price: 10});
assert.deepEqual(batchPosition([sell, ...legs]), {quantity: 0, entry_price: 12});
assert.deepEqual(batchPosition([sell, ...legs, fill('buy', 15, 100, '09:35', '2024-03-04')]),
  {quantity: 100, entry_price: 15});
// 同日缺时间的卖出排到午夜会超卖，按录入笔位回退到已买入之后。
assert.deepEqual(batchPosition([second, {...sell, time: ''}, first]), {quantity: 100, entry_price: 14});
assert.deepEqual(batchPosition([{...sell, time: '093500'}, first]), {quantity: 0, entry_price: 10});
assert.equal(batchPosition([first, sell, sell]), null);
assert.equal(batchPosition([{...first, time: '2599'}]), null);
assert.equal(batchPosition([{...first, quantity: ''}]), null);
assert.equal(batchPosition([{...first, price: ''}]), null);
assert.equal(batchPosition([]), null);
""", str(MODULE))

    def test_chandelier_review_keeps_n_when_converting_and_reports_closure(self):
        run_node(FIXTURE + """
const first = {...before.legs[0], price: 10};
const opening = {type: 'batch', atr_n: 0.5, legs: [first]};
assert.deepEqual(diff(opening, {...opening, atr_n: '0.500'}), []);
assert.deepEqual(diff(opening, {...opening, atr_n: '0.75'})[0].lines,
  ['N（ATR） 0.5 → 0.75', '持仓成交均价 10 元（不含费用）']);
assert.deepEqual(diff(opening, {...opening, atr_n: null})[0].lines, ['N（ATR） 0.5 → 关闭吊灯']);
const simple = {...opening, type: 'simple', legs: []};
assert.match(diff(simple, opening)[0].lines.join(' '), /单笔买卖 → 批次.*保留 N（ATR） 0.5/);
const sell = {...first, _reviewKey: 'second', side: 'sell', price: 15};
const closing = {...opening, legs: [sell, first]};
assert.match(diff(opening, closing)[0].lines.join(' '), /保留 N（ATR） 0.5.*已平仓，不触发吊灯监控/);
assert.match(BatchTradeReview.conversion(opening, {type:'reverse_repo'})[0].lines.join(' '), /关闭吊灯/);
""", str(MODULE))

    def test_only_actual_changes_appear_and_reverting_clears_review(self):
        run_node(FIXTURE + """
const third = after.legs[77];
Object.assign(third, {quantity: '200', price: '10.0500', reason: ' ', note: ' 一笔分批成交 '});
after.model_id = '1';
after.model_label = '重命名的模型';
after.breakeven = '10.00';
assert.deepEqual(diff(before, after), [{title: '第 3 笔', lines: ['数量 100 股 → 200 股']}]);
third.quantity = '100';
assert.deepEqual(diff(before, after), []);
third.time = '09:35';
assert.deepEqual(diff(before, after), [{title: '第 3 笔', lines: ['时间 09:35:00 → 09:35']}]);
Object.assign(third, {side: 'sell', date: '2026-12-02', time: '09:35:42', price: '10.055',
  reason: '止盈', note: ''});
assert.deepEqual(diff(before, after), [{title: '第 3 笔', lines: [
  '方向 买入 → 卖出', '日期 2026-12-01 → 2026-12-02', '时间 09:35:00 → 09:35:42',
  '价格 10.05 元 → 10.055 元', '理由 未填 → 「止盈」', '备注 「一笔分批成交」 → 未填',
]}]);
""", str(MODULE))

    def test_add_and_remove_use_stable_identity_despite_duplicate_contents(self):
        run_node(FIXTURE + """
after.legs.splice(79, 1);
after.legs.unshift({...before.legs[79], _reviewKey: 'new:1', side: 'sell', reason: '止盈'});
after.legs[78].quantity = 50;
const changes = diff(before, after);
assert.deepEqual(changes.map(c => c.title), ['新增第 80 笔', '第 2 笔', '删除原第 1 笔']);
assert.match(changes[0].lines[0], /方向 卖出.*日期 2026-12-01.*价格 10.05 元.*数量 100 股.*理由 「止盈」/);
assert.deepEqual(changes[1].lines, ['数量 100 股 → 50 股']);
assert.match(changes[2].lines[0], /方向 买入.*备注 「一笔分批成交」/);
""", str(MODULE))

    def test_stock_type_model_and_risk_fields_show_before_and_after(self):
        run_node(FIXTURE + """
before.type = 'simple';
Object.assign(after, {symbol: '600000.SH', name: '浦发银行', model_id: 2,
  take_profit: '12.001', breakeven: '11', stop_loss: ''});
assert.deepEqual(diff(before, after), [{title: '交易设置', lines: [
  '类型 单笔买卖 → 批次', '股票 平安银行 000001.SZ → 浦发银行 600000.SH',
  '模型 短线 #1 → 短线 #2', '止盈价 12 元 → 12.001 元', '保本价 10 元 → 11 元', '止损价 9 元 → 未填',
]}]);
""", str(MODULE))

    def test_renders_user_text_literally_and_replaces_previous_review(self):
        run_node(FIXTURE + """
class Node {
  children = [];
  append(node) { this.children.push(node); }
  replaceChildren() { this.children = []; }
  set innerHTML(value) { throw Error('Review content must use text nodes'); }
}
global.document = {createElement: () => new Node()};
after.legs[0].note = '<b>保留原文</b>';
const container = new Node();
BatchTradeReview.render(diff(before, after), container);
assert.equal(container.children[0].children[1].textContent, '备注 「一笔分批成交」 → 「<b>保留原文</b>」');
BatchTradeReview.render([], container);
assert.deepEqual(container.children, []);
""", str(MODULE))

    def test_conversion_to_simple_reviews_removed_count_and_target_trade(self):
        run_node(FIXTURE + """
const body = {type: 'simple', symbol: '600000.SH', name: '浦发银行', status: 'closed',
  quantity: 300, model_id: 2, entry_price: 11.02, entry_date: '2026-12-02', entry_reason: '首仓',
  entry_note: '买入补充', exit_price: 12, exit_date: '2026-12-03', exit_reason: '止盈', exit_note: '卖出补充',
  take_profit: '12.00', breakeven: '11.5', stop_loss: '9.3'};
assert.deepEqual(BatchTradeReview.conversion(before, body, '短线'), [{title: '批次 → 单笔买卖', lines: [
  '原 80 笔明细将移除。', '股票 浦发银行 600000.SH · 已平仓', '数量 300 股 · 模型 短线 #2',
  '买入价 11.02 元 · 买入日期 2026-12-02', '买入理由 「首仓」', '买入理由补充 「买入补充」',
  '卖出价 12 元 · 卖出日期 2026-12-03', '卖出理由 「止盈」', '卖出理由补充 「卖出补充」',
  '止盈价 12 元 · 保本价 11.5 元 · 止损价 9.3 元',
]}]);
const open = BatchTradeReview.conversion(before, {...body, status: 'open', atr_n: '0.65'}, '吊灯')[0].lines.join(' ');
assert.match(open, /持仓中.*模型 吊灯 #2.*N（ATR） 0.65/);
assert.doesNotMatch(open, /卖出|止盈价/);
""", str(MODULE))

    def test_conversion_to_repo_uses_repo_amounts_and_counted_days(self):
        run_node(FIXTURE + """
const repo = {type: 'reverse_repo', symbol: '204001.SH', quantity: 50000, entry_price: 1.875,
  entry_date: '2026-12-03', repo_days: 3, entry_reason: '闲钱'};
assert.deepEqual(BatchTradeReview.conversion(before, repo), [{title: '批次 → 逆回购', lines: [
  '原 80 笔明细将移除。', '逆回购代码 204001.SH', '成交利率 1.875% · 本金 50000 元',
  '买入日期 2026-12-03 · 计息天数 3 天', '理由 「闲钱」',
]}]);
""", str(MODULE))


if __name__ == '__main__':
    unittest.main()
