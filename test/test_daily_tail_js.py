# -*- coding: utf-8 -*-
"""日K末根增量: applyServerBars 从 static/index.html 抽取真实函数测试。

契约: 有没有当日 bar、以及全部指标只由后端产出。前端按 date 合并/追加,
不新增 bar; 同日快照只刷新已存在 bar 的 OHLCV (patchTodayBarOhlcv)。
非交易日/盘前后端不拼当日 bar, 前端按 date 合并不会凭空多一根。

运行:
    venv/Scripts/python.exe -u visual/test/test_daily_tail_js.py
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
_TEST_DIR = Path(__file__).resolve().parent
for p in (str(_VISUAL_DIR), str(_TEST_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from js_test_util import require_node, run_node  # noqa: E402

INDEX_HTML = _VISUAL_DIR / "static" / "index.html"


class DailyTailJsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_node()
        cls.src = INDEX_HTML.read_text(encoding="utf-8")

    def _extract(self, name):
        m = re.search(r"^(?:async )?function %s\(.*?\n\}" % re.escape(name), self.src, re.S | re.M)
        self.assertIsNotNone(m, f"index.html 中未找到函数 {name}")
        return m.group(0)

    def _deps(self):
        const = re.search(r"^const BAR_OHLCV_KEYS = .*;$", self.src, re.M)
        self.assertIsNotNone(const, "缺少 BAR_OHLCV_KEYS")
        names = (
            "extractBarQuoteStamp", "isSnapshotNewerThanTail", "quoteStampFromQuote",
            "isQuoteFreshForDailyBar", "matchBarIndex",
        )
        return const.group(0) + "\n" + "\n".join(self._extract(n) for n in names) + "\n"

    def _run_apply(self, klines, bars, period="1d", frame=None, stamp=None):
        state = {"period": period, "klineData": {"klines": klines}}
        if stamp is not None:
            state["klineData"]["_lastQuoteStamp"] = stamp
        js = (
            "function STATE_(){return %s;}\n" % json.dumps(state)
            + "let STATE = STATE_();\n"
            + self._deps()
            + self._extract("applyServerBars") + "\n"
            + "const bars = JSON.parse(process.argv[1]);\n"
            + "const frame = JSON.parse(process.argv[2]);\n"
            + "const changed = applyServerBars(bars, frame);\n"
            + "process.stdout.write(JSON.stringify({changed, klines: STATE.klineData.klines,"
            " stamp: STATE.klineData._lastQuoteStamp}));"
        )
        return json.loads(run_node(js, json.dumps(bars), json.dumps(frame)))

    def test_source_no_longer_synthesizes_bar(self):
        # 前端不得再从快照新增 bar, 也不得再本地重算指标。
        # 同日 OHLCV 刷新走 patchTodayBarOhlcv, 不恢复被禁的旧函数。
        for gone in ("patchTodayBarFromQuote", "recalcTailIndicators", "todayYMD"):
            self.assertNotIn(gone, self.src, f"index.html 仍含已废弃的 {gone}")
        self.assertIn("function patchTodayBarOhlcv", self.src)
        self.assertIn("/api/kline/tail", (INDEX_HTML.parent / "js/live-market.js").read_text(encoding="utf-8"))

    def test_append_new_trading_day_bar(self):
        klines = [{"date": "2026-09-11", "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 1000}]
        bar = {"date": "2026-09-14", "open": 10.8, "high": 11.2, "low": 10.7,
               "close": 11.0, "volume": 2000, "ma5": 10.6, "macd_dif": 0.1}
        out = self._run_apply(klines, [bar])
        self.assertTrue(out["changed"])
        self.assertEqual(len(out["klines"]), 2)
        self.assertEqual(out["klines"][-1]["date"], "2026-09-14")
        self.assertEqual(out["klines"][-1]["ma5"], 10.6)

    def test_merge_same_day_bar_keeps_unmanaged_fields(self):
        # 服务端未返回 premium 时, 合并不得丢掉原字段 (ETF 溢价)
        klines = [{"date": "2026-09-11", "open": 10, "high": 11, "low": 9, "close": 10.5,
                   "volume": 1000, "premium": 1.23}]
        bar = {"date": "2026-09-11", "open": 10, "high": 11.5, "low": 9, "close": 11.0,
               "volume": 1500, "ma5": 10.7}
        out = self._run_apply(klines, [bar])
        self.assertTrue(out["changed"])
        self.assertEqual(len(out["klines"]), 1)
        last = out["klines"][-1]
        self.assertEqual(last["close"], 11.0)
        self.assertEqual(last["ma5"], 10.7)
        self.assertEqual(last["premium"], 1.23, "合并不得丢掉服务端未提供的原字段")

    def test_update_aggregate_date_in_place_until_next_period(self):
        for period, last, today, next_period in (
            ("1w", "2026-12-01", "2026-12-02", "2026-12-07"),
            ("1M", "2026-12-01", "2026-12-02", "2027-01-04"),
            ("1w", "2026-12-30", "2027-01-01", "2027-01-04"),
        ):
            with self.subTest(period=period, last=last):
                bars = [{"date": today, "close": 11}, {"date": next_period, "close": 12}]
                out = self._run_apply([{"date": last, "close": 10}], bars, period=period)
                self.assertEqual(out["klines"], bars)

    def test_recovered_tail_clears_calendar_pause_only_for_current_bar(self):
        src = self._deps() + self._extract("applyServerBars") + """
const STATE = {};
const result = ['1d', '1w', '1M'].map(period => {
  const meta = { calendar_paused: true };
  const last = { date: '2027-12-31', close: 10 };
  STATE.period = period;
  STATE.klineData = { klines: [last], meta };
  const recovered = { meta: { calendar_paused: false } };
  applyServerBars([{ date: '2027-12-30' }], recovered);
  const afterStale = meta.calendar_paused;
  applyServerBars([last], { meta: {} });
  const afterLegacy = meta.calendar_paused;
  const repaint = applyServerBars([last], recovered);
  return [afterStale, afterLegacy, meta.calendar_paused, repaint];
});
process.stdout.write(JSON.stringify(result));
"""
        self.assertEqual(json.loads(run_node(src)), [[True, True, False, True]] * 3)

    def test_off_session_recovery_polls_tail_when_same_day_snapshot_arrives(self):
        names = ("refreshSessionKline", "refreshHeldQuote", "sessionKlineQuoteTime", "extractBarQuoteStamp",
                 "isSnapshotNewerThanTail", "quoteStampFromQuote")
        js = "\n".join(map(self._extract, names)) + """
const assert = require('node:assert/strict');
const document = {hidden: false};
const day = '2026-12-02', symbol = '600900.SH';
const timestamp = (time, date = day) => Date.parse(date + 'T' + time + '+08:00') / 1000;
const VisualMarketStore = {stamp: v => Number(v || 0) * 1000};
const marketClock = {state: {phase: 'break', today: day}};
const chartWindowKey = data => [data.symbol, data.period, data.meta.adjust].join(':');
const calls = [];
let quote, now = 10000;
Date.now = () => now;
const liveQuotes = {get: () => quote, poll: (...args) => calls.push(args)};
const STATE = {symbol, _marketLoadedSymbol: symbol, period: '1d', adjust: 'forward', klineData: {
    symbol, period: '1d', meta: {adjust: 'forward', source: 'daily_chart'}, klines: [{date: '2026-12-01'}],
}};
const data = STATE.klineData;
function setPhase(phase) { marketClock.state.phase = phase; }
function expectPolls(count) {
  const before = calls.length;
  refreshSessionKline();
  refreshSessionKline();
  assert.equal(calls.length - before, count);
  if (count) assert.deepEqual(calls.at(-1), ['bars', [symbol], true]);
}
expectPolls(0);
quote = {quote_status: 'last_quote', quote_trade_date: day, timestamp: timestamp('11:30:01'), volume: 500};
expectPolls(0);
quote.quote_status = 'midday';
expectPolls(1);

// 逐标的快照先到达旧交易日、集合竞价或异常午休时间，再到达当天有效报价。
STATE._sessionBarAttempt = null;
for (const ts of [timestamp('15:00:00', '2026-12-01'), timestamp('09:25:00'), timestamp('12:00:00')]) {
  quote = {timestamp: ts, volume: 500};
  expectPolls(0);
}
quote.timestamp = timestamp('11:30:01');
expectPolls(1);
setPhase('closed');
quote.timestamp = timestamp('15:00:00');
expectPolls(1);

now += 60000;
quote = {timestamp: timestamp('14:57:00'), volume: 500};
const before = calls.length;
refreshHeldQuote();
refreshHeldQuote();
assert.equal(calls.length, before + 1);
assert.deepEqual(calls.at(-1), ['quote', [symbol], true, true]);
quote.timestamp = timestamp('15:00:00');
now += 60000;
refreshHeldQuote();
assert.equal(calls.length, before + 1);

for (const period of ['1w', '1M']) {
  STATE.period = data.period = period;
  data.klines = [{date: day}];
  setPhase('break');
  data._lastTailQuoteStamp = {date: day, ts: timestamp('11:15:00'), rev: 1};
  quote = {quote_status: 'midday', quote_trade_date: day, timestamp: timestamp('11:30:01'), volume: 600, _revision: 2};
  expectPolls(1);
  data._lastTailQuoteStamp = quoteStampFromQuote(quote, day);
  now += 60000;
  expectPolls(0);

  setPhase('closed');
  quote = {quote_status: 'close_confirmed', quote_trade_date: day, timestamp: timestamp('15:00:00'), volume: 900, _revision: 4};
  data._lastTailQuoteStamp = {...quoteStampFromQuote(quote, day), rev: 3};
  expectPolls(1);
  data._lastTailQuoteStamp = extractBarQuoteStamp({source: 'daily_chart', session_phase: 'closed', server_time: day}, day);
  now += 60000;
  expectPolls(0);
  setPhase('non_trading');
  data._lastTailQuoteStamp = null;
  expectPolls(0);
}
"""
        run_node(js)

    def test_non_trading_day_same_last_bar_is_noop(self):
        # 非交易日: 后端返回的末根 == 图表末根 (最近交易日) → 无变化, 不多一根
        klines = [{"date": "2026-09-10", "open": 36.9, "high": 36.9, "low": 36.0, "close": 36.2, "volume": 122},
                  {"date": "2026-09-11", "open": 36.1, "high": 36.1, "low": 34.1, "close": 34.6, "volume": 280}]
        same = dict(klines[-1])
        out = self._run_apply(klines, [same])
        self.assertFalse(out["changed"])
        self.assertEqual(len(out["klines"]), 2)
        self.assertEqual(out["klines"][-1]["date"], "2026-09-11")

    def test_stale_bar_older_than_last_ignored(self):
        klines = [{"date": "2026-09-11", "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 1000}]
        out = self._run_apply(klines, [{"date": "2026-09-10", "close": 99}])
        self.assertFalse(out["changed"])
        self.assertEqual(len(out["klines"]), 1)
        self.assertEqual(out["klines"][-1]["close"], 10.5)

    def test_empty_or_invalid_bars_noop(self):
        klines = [{"date": "2026-09-11", "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 1000}]
        self.assertFalse(self._run_apply(klines, [])["changed"])
        self.assertFalse(self._run_apply(klines, [{"open": 1}])["changed"])
        self.assertFalse(self._run_apply(klines, None)["changed"])

    def test_reject_minute_period(self):
        klines = [{"date": "2026-09-11", "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 1000}]
        out = self._run_apply(klines, [{"date": "2026-09-14", "close": 11}], period="5m")
        self.assertFalse(out["changed"])

    def test_reconcile_appends_newer_tail_bar_when_revision_loses(self):
        # 整图 revision 更新但不含当日 bar; 更早到达的 tail 含当日 bar, 仍要补上。
        js = (
            "const STATE = {symbol:'S', period:'1d', adjust:'forward', klineData:{"
            " symbol:'S', period:'1d', klines:[{date:'2026-09-29', close:10, ma5:1}]}};\n"
            + "const tail = {symbol:'S', period:'1d', meta:{adjust:'forward'}, _revision:1, bars:["
            " {date:'2026-09-29', close:10, ma5:1},"
            " {date:'2026-09-30', close:11, ma5:2, macd_dif:0.3}]};\n"
            + "const liveQuotes = {stored: tail, get(){return this.stored;},"
            " accept(kind, symbol, payload){"
            "  const prev = Number(this.stored && this.stored._revision)||0;"
            "  const rev = Number(payload._revision)||0;"
            "  if (prev && rev && rev < prev) return false;"
            "  this.stored = payload; return true;}};\n"
            + "function ensureQuoteStream(){}\n"
            + self._deps()
            + self._extract("applyServerBars") + "\n"
            + self._extract("reconcileLiveBars") + "\n"
            + "const data = {symbol:'S', period:'1d', meta:{adjust:'forward'}, _revision:5,"
            " klines:[{date:'2026-09-29', close:10, ma5:1}]};\n"
            + "reconcileLiveBars(data);\n"
            + "const last = STATE.klineData.klines[STATE.klineData.klines.length-1];\n"
            + "process.stdout.write(JSON.stringify({n: STATE.klineData.klines.length, last}));"
        )
        out = json.loads(run_node(js))
        self.assertEqual(out["n"], 2)
        self.assertEqual(out["last"]["date"], "2026-09-30")
        self.assertEqual(out["last"]["ma5"], 2)
        self.assertEqual(out["last"]["close"], 11)

    def _run_patch(self, state, quote):
        js = (
            "const STATE = " + json.dumps(state) + ";\n"
            + "const draws = [];\n"
            + "function requestBarPatchDraw(){ draws.push(1); }\n"
            + self._deps()
            + self._extract("patchTodayBarOhlcv") + "\n"
            + "const q = JSON.parse(process.argv[1]);\n"
            + "const changed = patchTodayBarOhlcv(q, 'S');\n"
            + "const last = STATE.klineData.klines[STATE.klineData.klines.length-1];\n"
            + "process.stdout.write(JSON.stringify({changed, draws: draws.length, last,"
            " n: STATE.klineData.klines.length}));"
        )
        return json.loads(run_node(js, json.dumps(quote)))

    def test_hfq_tail_cannot_mix_sources_or_reuse_old_history(self):
        script = self._deps() + "\n".join(self._extract(name) for name in (
            "applyServerBars", "mergeKlineWindows", "chartWindowKey", "klineRenderKey", "adjustedCloseState",
        ))
        run_node(script + """
const assert = require('node:assert/strict');
const symbol = '000001.SZ', date = '2026-11-18', adjust = 'hfq';
const STATE = { symbol, adjust };
for (const period of ['1d','1w','1M']) {
  STATE.period = period;
  const current = STATE.klineData = { symbol, period, meta:{adjust, source:'alphafeed'},
    history_cursor:true, klines:[{date:'2026-10-12',close:49},{date,close:51.5}] };
  const other = { symbol, period, meta:{adjust, source:'akshare'}, bars:[{date,close:41.2}] };
  assert.equal(applyServerBars(other.bars, other), false);
  assert.equal(current.klines.at(-1).close,51.5);
  assert.equal(current.meta.source,'alphafeed');
  const replacement = {...current, meta:other.meta, klines:[{date,close:51.5}]};
  assert.notEqual(klineRenderKey(current), klineRenderKey(replacement));
  assert.equal(mergeKlineWindows(current,replacement,300),undefined);
  assert.equal(replacement.klines.length,1);
  current.history_extended = true;
  assert.equal(mergeKlineWindows(current,replacement,300),false);
  assert.equal(replacement.klines.length,1);
  assert.equal(applyServerBars([{date,close:52}], current),true);
  assert.equal(current.klines.at(-1).close,52);
}
""")

    def test_hfq_source_switch_waits_for_matching_chart_then_refreshes_daily_scale(self):
        script = "\n".join(self._extract(name) for name in (
            "refreshAdjustedChart", "refreshAdjustedDailyAnchor", "chartQuoteDay", "chartQuoteScale",
            "chartWindowKey", "fetchData", "mergeKlineWindows", "restoreHistoryWindow", "unpackChartRows",
        ))
        run_node(script + """
const assert = require('node:assert/strict');
const symbol = '000001.SZ', period = '1w', adjust = 'hfq', date = '2026-11-18';
const marketClock = {state:{phase:'trading'}}, MINUTE_PERIODS = [], MINUTE_COUNTS = {};
const document = {hidden:false,getElementById:()=>({})}, localStorage = {setItem(){}};
const marketStore = {quotes:{[symbol]:{quote_trade_date:date,open:10,last_price:10.3}}};
const view = (source,close) => ({symbol,period,meta:{adjust,source},klines:[{date,close}]});
const initial = view('alphafeed',51.5);
const STATE = {symbol,period,adjust,klineData:initial,_requestSeq:0,
  _adjustedDaily:{symbol,source:'alphafeed',bar:{date,open:50}}};
const tail = {symbol,period,meta:{adjust,source:'akshare'},bars:[{date,close:41.2}]};
const liveQuotes = {get:(s,kind)=>kind==='bars' ? tail : null};
const noop = ()=>{}, cancelPremium = noop, gapsEnabledForPeriod = noop, markClosedDailyBar = noop,
  syncAdjustMeta = noop, ensureQuoteStream = noop, finishMinuteViewRequest = noop,
  adoptKlineQuoteStamp = noop, applyPremiumToKlines = noop, reconcileLiveBars = noop,
  _cleanLocalStorage = noop, updateInfo = noop, fetchPremium = noop;
const scales = [], renderFetchedKline = () => scales.push(chartQuoteScale()), updateChart = renderFetchedKline;
let now = 1000, full = 0, daily = 0, respond;
Date.now = () => now;
const fetchKlineWithRetry = async url => {
  assert.equal(new URL(url,'http://localhost').searchParams.get('tail_source'),'akshare');
  full++;
  return new Promise(resolve => { respond = resolve; });
};
const fetch = async url => {
  daily++;
  return {ok:true,json:async()=>({symbol,meta:tail.meta,bars:[{date,open:40}]})};
};
(async()=>{
  assert.equal(chartQuoteScale(),5);
  const first = refreshAdjustedChart();
  now += 60001;
  await refreshAdjustedChart();
  assert.equal(full,1,'在途时不能重复补拉');
  respond(view('alphafeed',51.5));
  await first;
  assert.equal(STATE.klineData,initial,'未切源的旧缓存不能接管图表');
  const second = refreshAdjustedChart();
  tail.meta.source = 'alphafeed';
  respond(view('akshare',41.2));
  await second;
  assert.equal(STATE.klineData,initial,'尾帧已切回原源，丢弃迟到的异源整图');
  tail.meta.source = 'akshare';
  await refreshAdjustedChart();
  assert.equal(full,2,'失败后遵守重试间隔');
  now += 60000;
  const third = refreshAdjustedChart();
  respond(view('akshare',41.2));
  await third;
  assert.equal(STATE.klineData.meta.source,'akshare');
  assert.equal(STATE.klineData.klines.at(-1).close,41.2);
  assert.deepEqual(scales,[null],'等待新源日 K 时旧换算比例失效');
  await refreshAdjustedChart();
  assert.deepEqual(scales,[null,4]);
  assert.equal(daily,1);
  assert.equal(full,3);
})().catch(e=>{ console.error(e); process.exitCode=1; });
""")

    def test_hfq_missing_chan_live_does_not_mark_intraday_bar_closed(self):
        run_node(self._extract("adjustedCloseState") + """
const assert = require('node:assert/strict');
const date = '2026-12-25';
const data = {symbol:'600000.SH', period:'1d', klines:[{date,close:49.5}],
  meta:{adjust:'hfq', bars_asof:date+' 14:59:59', period_close:date+' 15:00'}};
assert.equal(adjustedCloseState(data), null);
""")

    def test_hfq_close_metadata_alone_triggers_redraw(self):
        script = "globalThis.ChanLive = require(" + json.dumps(str(INDEX_HTML.parent / "js/chan-live.js")) + ");\n"
        script += self._deps() + "\n".join(self._extract(name) for name in (
            "adjustedCloseState", "applyServerBars", "klineRenderKey",
        ))
        run_node(script + """
const assert = require('node:assert/strict');
const symbol='600000.SH', period='1d', adjust='hfq', date='2026-12-25';
const meta={adjust,source:'alphafeed',bars_asof:date+' 14:59:59',period_close:date+' 15:00'};
const data={symbol,period,meta,klines:[{date,close:49.5}]};
const STATE={symbol,period,adjust,klineData:data};
const before=klineRenderKey(data);
const send=time=>applyServerBars([{date,close:49.5}], {meta:{...meta,bars_asof:date+' '+time}});
assert.equal(send('15:00:01'),true);
assert.notEqual(klineRenderKey(data),before);
assert.equal(send('15:00:02'),false);
""")

    def test_quote_updates_same_day_ohlcv_only(self):
        # 2026-09-30 02:00 UTC = 北京时间 10:00, 与末根同日
        import calendar
        from datetime import datetime, timezone
        ts = calendar.timegm(datetime(2026, 9, 30, 2, 0, tzinfo=timezone.utc).utctimetuple())
        state = {
            "symbol": "S", "period": "1d",
            "klineData": {
                "symbol": "S",
                "klines": [{"date": "2026-09-29", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                            "volume": 10, "amount": 20, "ma5": 9, "macd_dif": 0.4},
                           {"date": "2026-09-30", "open": 10, "high": 11, "low": 9, "close": 10.5,
                            "volume": 1000, "amount": 10000, "ma5": 8.8, "macd_dif": 0.2}],
            },
        }
        quote = {"timestamp": ts, "open": 10.2, "high": 12, "low": 9.5,
                 "last_price": 11.7, "volume": 3000, "amount": 35000}
        out = self._run_patch(state, quote)
        self.assertTrue(out["changed"])
        self.assertEqual(out["draws"], 1)
        self.assertEqual(out["n"], 2, "不得新增 bar")
        last = out["last"]
        self.assertEqual(last["close"], 11.7)
        self.assertEqual(last["high"], 12)
        self.assertEqual(last["volume"], 3000)
        self.assertEqual(last["ma5"], 8.8, "指标不随快照改")
        self.assertEqual(last["macd_dif"], 0.2)
        self.assertEqual(out["last"]["date"], "2026-09-30")

    def test_quote_null_fields_do_not_zero_valid_bar(self):
        # Number(null) == 0: 快照缺字段时必须保留后端已有的有效 OHLC/amount。
        state = {
            "symbol": "S", "period": "1d", "adjust": "forward",
            "klineData": {
                "symbol": "S", "period": "1d",
                "meta": {"adjust": "forward", "server_time": "2026-09-30 10:00:00"},
                "klines": [{"date": "2026-09-30", "open": 10, "high": 12, "low": 9,
                            "close": 10.5, "volume": 1000, "amount": 10000}],
            },
        }
        quote = {"timestamp": 1790733600, "is_trading_day": True,
                 "open": None, "high": None, "low": None, "last_price": 11,
                 "volume": 1100, "amount": None}
        out = self._run_patch(state, quote)
        self.assertTrue(out["changed"])
        self.assertEqual(out["last"]["open"], 10)
        self.assertEqual(out["last"]["high"], 12)
        self.assertEqual(out["last"]["low"], 9)
        self.assertEqual(out["last"]["amount"], 10000)
        self.assertEqual(out["last"]["close"], 11)
        self.assertEqual(out["last"]["volume"], 1100)

    def test_quote_does_not_patch_holiday_or_hfq_bar(self):
        state = {
            "symbol": "S", "period": "1d", "adjust": "hfq",
            "klineData": {
                "symbol": "S", "period": "1d",
                "meta": {"adjust": "hfq", "is_trading_day": False,
                         "server_time": "2026-10-01 00:01:00"},
                "klines": [{"date": "2026-09-30", "open": 100, "high": 120, "low": 90,
                            "close": 110, "volume": 1000, "amount": 10000}],
            },
        }
        quote = {"timestamp": 1790733600, "is_trading_day": False,
                 "open": 10, "high": 15, "low": 8, "last_price": 11,
                 "volume": 1100, "amount": 12000}
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "假日旧快照不得覆盖历史 bar")
        self.assertEqual(out["last"]["close"], 110)

        state["klineData"]["meta"] = {
            "adjust": "hfq", "is_trading_day": True,
            "server_time": "2026-09-30 10:00:00",
        }
        quote["is_trading_day"] = True
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "原始快照不得覆盖后复权 bar")
        self.assertEqual(out["last"]["close"], 110)

    def test_quote_does_not_create_or_touch_other_bars(self):
        import calendar
        from datetime import datetime, timezone
        ts = calendar.timegm(datetime(2026, 9, 30, 2, 0, tzinfo=timezone.utc).utctimetuple())
        bar = {"date": "2026-09-29", "open": 10, "high": 11, "low": 9, "close": 10.5,
               "volume": 1000, "ma5": 8}
        state = {"symbol": "S", "period": "1d", "klineData": {"symbol": "S", "klines": [dict(bar)]}}
        quote = {"timestamp": ts, "open": 1, "high": 2, "low": 0.5, "last_price": 1.5, "volume": 9}
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "末根不是快照那天, 不更新也不新增")
        self.assertEqual(out["n"], 1)
        self.assertEqual(out["last"]["close"], 10.5)

        state["period"] = "5m"
        state["klineData"]["klines"][0]["date"] = "2026-09-30"
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "非日K不动")

        state["period"] = "1d"
        quote["volume"] = 0
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "volume=0 不动")

        quote = {"open": 1, "high": 2, "low": 0.5, "last_price": 1.5, "volume": 9}
        state["klineData"]["meta"] = {"is_trading_day": False, "server_time": "2026-09-30 10:00:00"}
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "无时间戳且非交易日, 不用本地日期猜")

        state["klineData"]["meta"]["is_trading_day"] = True
        out = self._run_patch(state, quote)
        self.assertTrue(out["changed"], "无时间戳时用服务端交易日 + server_time")
        self.assertEqual(out["last"]["close"], 1.5)
        self.assertEqual(out["last"]["ma5"], 8)

    def test_newer_snapshot_keeps_ohlcv_when_tail_is_older(self):
        klines = [{"date": "2026-09-30", "open": 10, "high": 12, "low": 9, "close": 11.5,
                   "volume": 3000, "ma5": 1, "macd_dif": 0.1}]
        stamp = {"date": "2026-09-30", "ts": 200, "rev": 20}
        bar = {"date": "2026-09-30", "open": 10, "high": 11, "low": 9, "close": 10.2,
               "volume": 1000, "ma5": 9.5, "macd_dif": 0.8}
        frame = {"meta": {"today_quote_timestamp": 100, "today_quote_revision": 10}, "_revision": 10}
        out = self._run_apply(klines, [bar], frame=frame, stamp=stamp)
        self.assertTrue(out["changed"])
        last = out["klines"][-1]
        self.assertEqual(last["close"], 11.5, "更新的快照 OHLCV 不被旧 tail 回滚")
        self.assertEqual(last["volume"], 3000)
        self.assertEqual(last["ma5"], 9.5, "tail 指标仍然合入")
        self.assertEqual(last["macd_dif"], 0.8)
        self.assertEqual(out["stamp"]["ts"], 200, "保护 OHLCV 时不把 stamp 退回 tail")

    def test_newer_tail_overwrites_bar_and_advances_stamp(self):
        klines = [{"date": "2026-09-30", "open": 10, "high": 11, "low": 9, "close": 10.2,
                   "volume": 1000, "ma5": 1}]
        stamp = {"date": "2026-09-30", "ts": 100, "rev": 10}
        bar = {"date": "2026-09-30", "open": 10.4, "high": 12.2, "low": 10, "close": 12,
               "volume": 4000, "ma5": 8}
        frame = {"meta": {"today_quote_timestamp": 300, "today_quote_revision": 30}, "_revision": 30}
        out = self._run_apply(klines, [bar], frame=frame, stamp=stamp)
        last = out["klines"][-1]
        self.assertEqual(last["close"], 12)
        self.assertEqual(last["ma5"], 8)
        self.assertEqual(out["stamp"]["ts"], 300)

    def test_quote_rejects_auction_and_older_snapshot(self):
        state = {
            "symbol": "S", "period": "1d", "adjust": "forward",
            "klineData": {
                "symbol": "S", "period": "1d",
                "meta": {"adjust": "forward", "session_phase": "auction",
                         "server_time": "2026-09-30 09:20:00", "is_trading_day": True},
                "klines": [{"date": "2026-09-30", "open": 10, "high": 11, "low": 9,
                            "close": 10.5, "volume": 1000, "amount": 10000}],
                "_lastQuoteStamp": {"date": "2026-09-30", "ts": 500, "rev": 50},
            },
        }
        quote = {"timestamp": 1790733600, "session_phase": "auction", "is_trading_day": True,
                 "open": 10, "high": 15, "low": 8, "last_price": 14, "volume": 2000,
                 "_revision": 80}
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "集合竞价快照不改当日 bar")
        self.assertEqual(out["last"]["close"], 10.5)

        state["klineData"]["meta"]["session_phase"] = "trading"
        quote["session_phase"] = "trading"
        import calendar
        from datetime import datetime, timezone
        quote["timestamp"] = calendar.timegm(datetime(2026, 9, 30, 1, 25, tzinfo=timezone.utc).utctimetuple())
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "开盘后转发的集合竞价快照也不能改柱")

        later = calendar.timegm(datetime(2026, 9, 30, 2, 0, tzinfo=timezone.utc).utctimetuple())
        state["klineData"]["_lastQuoteStamp"] = {"date": "2026-09-30", "ts": later, "rev": 50}
        quote["timestamp"] = later - 60
        quote["_revision"] = 10
        out = self._run_patch(state, quote)
        self.assertFalse(out["changed"], "更旧的快照不回滚 OHLCV")
        self.assertEqual(out["last"]["close"], 10.5)


if __name__ == "__main__":
    unittest.main()
