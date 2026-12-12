"""成交分钟选择、图表实际柱与逐笔排序共用的时间边界。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from js_test_util import run_node


MODULE = Path(__file__).resolve().parents[1] / "static/js/trade-bars.js"


class TradeBarsTest(unittest.TestCase):
    def test_trade_time_and_minute_picker_use_same_bar(self):
        run_node("""
const assert = require('node:assert/strict');
require(process.argv[1]);
const day = '2026-11-25', symbol = '600000.SH';
const buy = (time, qty = 100) => ({side:'buy', date:day, time, price:10.024, quantity:qty});
const timed = {id:1, entry_date:day, entry_time:'10:03:27', entry_price:11, quantity:100,
  status:'closed', exit_date:day, exit_time:'10:04:00', exit_price:12};
const batch = {id:2, type:'batch', legs:[buy('10:03:15'), buy('10:03:27', 120),
  {...buy('10:03:55'), side:'sell'}, buy('10:03:27', 1), buy(null)]};
const bars = labels => labels.map(time => ({date:day+' '+time, low:10, high:12, volume:800}));
for (const [period,label] of [['1m','10:04'], ['5m','10:05'], ['15m','10:15'], ['30m','10:30'], ['60m','10:30']]) {
  const groups = TradeBars.group([batch,timed],symbol,period,bars([label]));
  const trades = groups.get(0);
  assert.deepEqual(trades.slice(0,5).map(t => [t.side,t.time,t.quantity]),
    [['buy','10:03:15',100],['buy','10:03:27',100],['buy','10:03:27',120],
     ['buy','10:03:27',1],['sell','10:03:55',100]]);
  assert.equal(trades.length, period === '1m' ? 5 : 6);
  const range = TradeBars.minuteInterval(symbol,day,label,{period,phase:'end'});
  assert(range.start <= '10:03' && range.end > '10:03');
}
const grouped = TradeBars.group([timed],symbol,'1m',bars(['10:03','10:04','10:05']));
assert.equal(grouped.get(1)[0].side,'buy');
assert.equal(grouped.get(2)[0].side,'sell');
assert.equal(grouped.has(0),false);
timed.entry_time = '10:02';
assert.equal(TradeBars.group([timed],symbol,'1m',bars(['10:03','10:04'])).get(0)[0].time,'10:02');
""", str(MODULE))

    def test_sessions_empty_slots_and_date_only_records(self):
        run_node("""
const assert = require('node:assert/strict');
require(process.argv[1]);
const day = '2026-11-27';
function grouped(symbol, times, labels, phase, sessions) {
  const legs = times.map(time => ({date:day, time, side:'buy', quantity:100, price:1}));
  const bars = labels.map(time => time && ({time,volume:100,low:1,high:2}));
  return TradeBars.group([{type:'batch',legs}],symbol,'1m',bars,
    {day,phase,sessionsByDay: sessions && {[day]:sessions}});
}
const cn = grouped('600000.SH', ['09:25:00','09:27:03','09:30:00','11:30:00','11:30:01',
  '12:00','13:00:14','13:01:20','14:59:59','15:00:00',null],
  ['09:30','09:31','11:30',null,'13:02','15:00'], 'end_with_auction');
assert.deepEqual([...cn].map(([i,legs])=>[i,legs.map(l=>l.time)]), [
  [0,['09:25:00']], [1,['09:30:00']], [2,['11:30:00']], [4,['13:01:20']], [5,['14:59:59','15:00:00']],
]);
assert.equal(grouped('600000.SH',['09:30:36'],['09:30'],'start').get(0)[0].time,'09:30:36');
assert(TradeBars.group([{entry_date:day,entry_price:1,entry_time:'10:04:15'}], '600000.SH', '1m',
  [{time:'10:04',timestamp_phase:'start',volume:10}], {day,phase:'end'}).has(0));
const mixedPages = ['09:30','10:04','10:05','10:06'].map((time,i) => ({
  time, timestamp_source:i === 3 ? 'B' : 'A', observed_phase:i === 0 ? 'start' : null, timestamp_phase:'end'}));
const mixed = TradeBars.group([{type:'batch',legs:['10:04:17','10:05:02'].map(time => ({
  side:'buy', time, date:day, quantity:1, price:1
}))}], '600000.SH', '1m', mixedPages, {day,phase:'end'});
assert.deepEqual([...mixed].map(([i,legs])=>[i,legs[0].time]), [[1,'10:04:17'],[2,'10:05:02']]);
const us = grouped('AAPL.US',['12:59:50','13:00:00','13:00:12'],['13:00'],'end',[['09:30','13:00']]);
assert.deepEqual(us.get(0).map(l=>l.time),['12:59:50','13:00:00']);
const fills = [{entry_date:'2026-11-26',entry_price:10,quantity:1}];
for (const [period, shown] of [['1m',false],['1d',false],['1w',true],['1M',true]]) {
  assert.equal(TradeBars.group(fills,'600000.SH',period,[{date:day}]).has(0),shown);
}
assert(TradeBars.group(fills,'600000.SH','1d',[{date:'2026-11-26'}]).has(0));
assert.equal(TradeBars.group(fills,'600000.SH','1m',[{date:'2026-11-26 09:31'}]).size,0);
""", str(MODULE))


if __name__ == "__main__":
    unittest.main()
