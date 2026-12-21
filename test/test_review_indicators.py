"""Cross-check client replay (including unfinished candles) against the live chart."""
import json
import shutil
import struct
import subprocess
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from indicators import compute_all_indicators

# All fields consumed by the review UI. ATR20 belongs to the live chart's tooltip.
KEYS = """ma5 ma10 ma20 vol_ma5 vol_ma10 vol_ma20 macd_dif macd_dea macd_hist
rsi6 rsi12 rsi24 kdj_k kdj_d kdj_j atr14 ema13 impulse obv maobv boll_mid boll_up
boll_low wr14 cci14 bias6 bias12 bias24 dmi_pdi dmi_mdi dmi_adx""".split()


def node(code, payload=None):
    proc = subprocess.run(["node", "-e", code], cwd=ROOT, input=json.dumps(payload).encode(),
                          capture_output=True, timeout=30)
    if proc.returncode:
        raise AssertionError(proc.stderr.decode(errors="replace"))
    return json.loads(proc.stdout) if proc.stdout else None


@unittest.skipUnless(shutil.which("node"), "node not installed")
class IndicatorParityTest(unittest.TestCase):
    def test_chart_capture_page_corrections_and_portable_round_trip(self):
        node("require('./test/review_paging.js')")

    def compare_periods(self, rows, periods):
        views = node("""
const {rows, periods} = JSON.parse(require('fs').readFileSync(0,'utf8'));
const R = require('./static/js/review-replay.js');
const indicators = Object.fromEntries('ma volume boll kdj macd rsi atr obv wr cci dmi channel impulse bias'.split(' ').map(k=>[k,true]));
const doc = {period:'1m', bars:rows, indicators};
console.log(JSON.stringify(periods.map(([p,n]) => R.visible(doc,n,p))));
""", {"rows": rows, "periods": periods})
        for (period, count), view in zip(periods, views, strict=True):
            with self.subTest(period=period, count=count):
                bars = pd.DataFrame(view["bars"])
                self.assertEqual(bars.iloc[-1].get("through", bars.iloc[-1].time), rows[count - 1]["time"])
                expected, _ = compute_all_indicators(bars, period, serialize=False)
                for field in KEYS:
                    np.testing.assert_allclose(
                        np.asarray(view["values"][field], dtype=float), expected[field].to_numpy(),
                        equal_nan=True, rtol=1e-8, atol=1e-7, err_msg=field)

    def test_local_qm1_and_synthesized_periods(self):
        path = ROOT.parent / "data/kline_history/raw/cn/1m/qm1/2007/2007上半年.QM1"
        if not path.exists():
            self.skipTest("optional local sample")
        with path.open("rb") as f:
            self.assertEqual(f.read(20)[12:], b"SH000001")
            f.seek(760360)
            data = f.read(1440 * 32)
        rows = [dict(time=pd.Timestamp(t, unit="s").strftime("%Y-%m-%d %H:%M"), open=o, high=h,
                     low=l, close=c, volume=v, amount=a)
                for t, o, h, l, c, v, a, *_ in struct.iter_unpack("<I6fHH", data)]
        self.compare_periods(rows, [("1m", 1440), ("5m", 1440), ("15m", 1440),
                                    ("30m", 1440), ("60m", 1440), ("1d", 1440), ("5m", 481)])
        cached = node("""
const {rows, keys} = JSON.parse(require('fs').readFileSync(0,'utf8'));
const R = require('./static/js/review-replay.js'), assert = require('node:assert/strict');
const chart = require('./static/js/chart-indicators.js');
const indicators = Object.fromEntries('ma volume boll kdj macd rsi atr obv wr cci dmi channel impulse bias'.split(' ').map(k=>[k,true]));
const doc = {period:'1m', bars:rows, indicators, datasetId:'sample', localHistory:true};
global.ReviewIO = {request:async()=>assert.fail('unexpected request')};
(async()=>{
  await R.prepare(doc,1);
  const watch={period:'1m', klines:rows, history_warmup:[]};
  chart.rebuild(watch,0);
  for (const n of [1440,480,481]) {
    const {values} = R.visible(doc,n,'1m');
    for (const key of keys) assert.deepEqual(values[key],watch.klines.slice(0,n).map(b=>b[key]),key);
  }
  console.log(JSON.stringify(watch.klines));
})().catch(err=>{console.error(err);process.exitCode=1;});
""", {"rows": rows, "keys": KEYS})
        expected, _ = compute_all_indicators(pd.DataFrame(rows), "1m", serialize=False)
        for key in [*KEYS, "atr20"]:
            np.testing.assert_allclose(np.asarray([row[key] for row in cached], dtype=float),
                                       expected[key], equal_nan=True, rtol=1e-8, atol=1e-7, err_msg=key)

    def test_flat_prices_missing_volume_and_partial_candle(self):
        rows = []
        for i in range(240):
            minutes = 571 + i + (90 if i >= 120 else 0)
            price = 10 if i < 20 or 58 <= i < 80 else 10 + ((17 * i) % 11) * .25
            rows.append(dict(time=f"2007-06-14 {minutes//60:02}:{minutes%60:02}",
                             open=price, close=price, high=price, low=price,
                             volume=None if i in (31, 32) else i + 1, amount=100))
        self.compare_periods(rows, [("1m", 240), ("1m", 1), ("5m", 201)])

    def test_captured_seam_and_saved_draft_rebuild(self):
        node("""
const R=require('./static/js/review-replay.js'), assert=require('node:assert/strict');
const candle=(time,v)=>({time,open:v,close:v,high:v,low:v,volume:2,ma5:null,obv:0});
const base={period:'1m',symbol:'000001.SH',indicators:{ma:true,obv:true},
  warmup:[],bars:[candle('2007-06-14 09:31',1),candle('2007-06-14 09:32',2)],future:[]};
(async()=>{
  const captured={...base,source:'chart',incomplete:true};
  captured.bars[0].obv=100; captured.bars[1].obv=101;
  global.ReviewIO={request:async(path,uid,method,body)=>{
    const q=new URLSearchParams(path.split('?')[1]);
    assert.equal(q.get('verify'),'client');assert.equal(method,'GET');assert.equal(body,undefined);
    assert.equal(q.has('anchor_close')||q.has('anchor_prev_close'),false);
    return {period:'1m',meta:{adjust:'forward'},previous_obv:5,anchor_obv:7,
    previous_time:'2007-06-14 09:31',previous_close:1,
    fields:['date','obv','maobv'],anchor_row:['2007-06-14 09:32',7,6],rows:[['2007-06-14 09:33',9,8]]};}};
  const next=await R.more(captured,1);
  assert.equal(next.finalBar.obv,102);assert.equal(next.finalBar.maobv,101);
  assert.equal(next.bars[0].obv,104);assert.equal(next.bars[0].maobv,103);
  const doc={...base,source:'online'};
  captured.bars[0].close=9;
  await assert.rejects(R.more(captured,1),/无法对齐/);
  captured.bars[0].close=1;
  global.ReviewIO.request=async()=>assert.fail('unexpected request');
  await R.prepare(doc,1);
  const more=[candle('2007-06-14 09:33',3)];
  doc.future.push(...more);
  assert.deepEqual(R.visible(doc,3,'1m').values.obv,[0,2,4]);
  assert.deepEqual(R.visible(doc,1,'1m').values.obv,[0]);
  assert.equal(doc.bars[1].obv,101);
  global.ReviewHistory={more:(id,after,signal,local)=>{
    assert.equal(id,'local-id');assert.equal(local,true);return {bars:[],hasMore:false};
  }};
  await R.more({...doc,localHistory:true,datasetId:'local-id'},1);
  assert.equal((await R.more({...doc,localHistory:true},1)).hasMore,false);
})().catch(err=>{console.error(err);process.exitCode=1});
""")

    def test_daily_weekly_monthly_flat_decimal_and_long_history(self):
        # A long decimal-price plateau used to create a false ±66.67 CCI.
        # Include missing volumes and continue beyond the old 7,000-bar seam.
        rows = []
        for i in range(8100):
            close = 10.21 + (0 if i % 200 < 40 else i % 11 * .01)
            high = close + (0 if i % 200 < 40 else i % 6 * .001)
            rows.append(dict(open=close, high=high, low=close, close=close, volume=1000 if i % 41 else None))
        for period in ("1d", "1w", "1M"):
            with self.subTest(period=period):
                actual = node("""
const d=JSON.parse(require('fs').readFileSync(0,'utf8'));
const engine=require('./static/js/chart-indicators.js');
const data={period:d.period,klines:d.rows.slice(249),
  history_warmup:d.rows.slice(0,249).map(b=>[b.open,b.high,b.low,b.close,b.volume])};
engine.rebuild(data,0);
console.log(JSON.stringify(data.klines));
""", {"rows": rows, "period": period})
                expected, _ = compute_all_indicators(pd.DataFrame(rows), period, serialize=False)
                for key in [*KEYS, "atr20"]:
                    np.testing.assert_allclose(np.asarray([row[key] for row in actual], dtype=float),
                                               expected[key].iloc[249:], equal_nan=True, rtol=1e-8, atol=1e-7,
                                               err_msg=key)


if __name__ == "__main__":
    unittest.main()
