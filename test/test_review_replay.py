"""Replay boundaries, including non-final closes. No online access."""
import shutil
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api import kline
from app import create_app


class OverseasSessionsTest(unittest.TestCase):
    def test_exchange_local_sessions_even_on_a_page_without_boundary_bars(self):
        for symbol, samples, expected in (
            ("00700.HK", ["2026-02-16 02:13", "2026-02-20 05:42"],
             {"2026-02-16": [[570, 720]], "2026-02-20": [[570, 720], [780, 960]]}),
            ("AAPL", ["2026-11-27 15:41", "2026-11-30 20:26"],
             {"2026-11-27": [[570, 780]], "2026-11-30": [[570, 960]]}),
        ):
            with self.subTest(symbol=symbol):
                data = kline._minute_timestamp_phases(symbol, "1m", pd.to_datetime(samples, utc=True))
                self.assertEqual(data["timestamp_phases"], {})
                self.assertEqual(data["trading_sessions"], expected)
        local = pd.to_datetime(["2026-12-08 09:30", "2026-12-08 11:30"])
        self.assertNotIn("trading_sessions", kline._minute_timestamp_phases("600000.SH", "1m", local))
        self.assertEqual(kline._minute_timestamp_phases("AAPL", "1d", local), {})

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_full_days_early_closes_and_missing_bars(self):
        subprocess.run(["node", "test/review_replay_sessions.js"], cwd=ROOT, check=True)


class LiveTailTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)

    def page(self, symbol, period, stamps, local_now, *, online=False, closes=11., **args):
        zone = kline.kline_source.exchange_zone(kline._symbol_market(symbol))
        now = datetime.fromisoformat(local_now).replace(tzinfo=zone)
        shanghai = now.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
        frame = pd.DataFrame(dict(open=10., high=12., low=9., close=closes, volume=100, amount=1100.),
                             index=pd.to_datetime(stamps))
        with patch.object(kline.market_hours, "now", return_value=shanghai):
            if online:
                query = dict(symbol=symbol, period=period, start=stamps[0][:10], end=stamps[-1][:10], **args)
                with self.app.test_request_context("/api/review-range", query_string=query), \
                        patch.object(kline, "fetch_af_history", return_value=frame):
                    response = kline.review_range()
            else:
                if "segment_before" not in args:
                    args.setdefault("segment_after", stamps[0])
                if "anchor_close" not in args:
                    args["verify"] = "client"
                with self.app.test_request_context("/api/kline", query_string=args), \
                        patch.object(kline, "_segment_page_frame", return_value=(frame, False)):
                    response = kline._segment_page_response(symbol, period, "forward")
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def test_only_current_trading_day_can_change_daily_bars(self):
        for symbol, period, prior, day, active, close in (
            ("600000.SH", "1d", "2026-03-09", "2026-03-10", "12:00", "15:00"),
            ("00700.HK", "1d", "2026-01-30", "2026-02-16", "11:59", "12:00"),
            ("AAPL", "1d", "2026-11-25", "2026-11-27", "12:59", "13:00"),
        ):
            with self.subTest(symbol=symbol, period=period):
                values = symbol, period, [prior, day]
                live = self.page(*values, day+" "+active)
                saved = self.page(*values, day+" "+close)
                self.assertIs(live.get("tail_incomplete"), True)
                self.assertNotIn("tail_incomplete", saved)
                self.assertEqual(saved["rows"], live["rows"])
                self.assertNotIn("tail_incomplete", self.page(*values, day+" 09:00"))
                self.assertNotIn("tail_incomplete", self.page(*values, day+" "+active, anchor_close="11"))
        stale = self.page("600000.SH", "1d", ["2026-03-06", "2026-03-09"], "2026-03-10 10:00")
        self.assertNotIn("tail_incomplete", stale)

    def test_period_close_not_daily_close_controls_replay_tail(self):
        for symbol, period, prior, day, last, close in (
            ("600000.SH", "1w", "2026-03-06", "2026-03-09", "2026-03-13", "15:00"),
            ("600000.SH", "1M", "2026-02-27", "2026-03-09", "2026-03-31", "15:00"),
            ("00700.HK", "1M", "2026-01-30", "2026-02-16", "2026-02-27", "16:00"),
            ("AAPL", "1w", "2026-11-20", "2026-11-25", "2026-11-27", "13:00"),
        ):
            with self.subTest(symbol=symbol, period=period):
                for when in [day+" 16:00", day+" 11:59", last+" 09:05"]:
                    live = self.page(symbol, period, [prior, day], when)
                    self.assertIs(live.get("tail_incomplete"), True, when)
                    self.assertEqual(live["meta"]["period_close"], last+" "+close)
                # 同一周期改标，只有替换柱，没有下一根可追加。
                active = self.page(symbol, period, [prior, last], last+" 10:30", segment_after=day)
                self.assertEqual(active["anchor_row"][0], last)
                self.assertTrue(active["tail_incomplete"])
                # 到真正收盘时，即使末柱日期没再变化，也能校准这根未完成柱。
                settled = self.page(symbol, period, [prior, last], last+" "+close,
                                    segment_after=last, review_incomplete="1", closes=[11., 12.])
                self.assertNotIn("tail_incomplete", settled)
                self.assertEqual(settled["rows"], [])
                self.assertEqual(settled["previous_time"], prior)
                self.assertEqual(settled["anchor_row"][settled["fields"].index("close")], 12.)
                self.assertNotIn("tail_incomplete", self.page(symbol, period, [prior, last], last+" "+close))

    def test_next_day_corrects_live_close_with_previous_completed_anchor(self):
        days = ["2026-03-09", "2026-03-10", "2026-03-11"]
        first = self.page("600000.SH", "1d", days[:2], days[1]+" 12:05")
        second = self.page("600000.SH", "1d", days, days[2]+" 15:05", closes=[11., 12., 10.],
                           segment_after=first["rows"][-1][0], review_incomplete=int(first["tail_incomplete"]))
        self.assertEqual(second["previous_time"], days[0])
        self.assertEqual(second["previous_close"], 11.)
        self.assertEqual(second["anchor_row"][0], days[1])
        self.assertEqual(second["anchor_row"][second["fields"].index("close")], 12.)
        self.assertEqual([row[0] for row in second["rows"]], days[2:])
        self.assertNotIn("tail_incomplete", second)

    def test_same_label_minute_settles_at_actual_close_only(self):
        day = "2026-03-09 "
        for first, last in [("09:30", "10:00"), ("10:00", "10:30")]:
            with self.subTest(first=first):
                values = "600000.SH", "30m", [day+first, day+last]
                query = dict(segment_after=day+last, review_incomplete="1", closes=[10., 12.])
                active = self.page(*values, day+"10:29:59", **query)
                self.assertNotIn("anchor_row", active)
                saved = self.page(*values, day+"10:30", **query)
                self.assertEqual(saved["anchor_row"][0], day+last)
                self.assertEqual(saved["previous_time"], day+first)
                self.assertNotIn("tail_incomplete", saved)
                self.assertEqual(saved["rows"], [])
                self.assertNotIn("anchor_row", self.page(*values, day+"10:30", segment_after=day+last))

    def test_week_rollover_with_only_a_replacement_anchor(self):
        page = self.page("600000.SH", "1w", ["2026-03-06", "2026-03-10"],
                         "2026-03-10 10:35", segment_after="2026-03-09")
        self.assertEqual(page["rows"], [])
        self.assertEqual(page["anchor_row"][0], "2026-03-10")
        self.assertIs(page.get("tail_incomplete"), True)
        self.assertEqual(page["previous_time"], "2026-03-06")

    def test_minute_tail_uses_label_phase_and_actual_session_end(self):
        for symbol, period, day, labels, during, closed in (
            ("600000.SH", "5m", "2026-03-10", ["09:30", "11:25"], "11:29:30", "11:30"),
            ("600000.SH", "1m", "2026-03-10", ["13:00", "13:01"], "13:01:20", "13:02"),
            ("00700.HK", "60m", "2026-02-16", ["09:30", "10:30", "11:30"], "11:59", "12:00"),
            ("AAPL", "60m", "2026-11-27", ["09:30", "12:30"], "12:45", "13:00"),
        ):
            for online in (False, True):
                with self.subTest(symbol=symbol, period=period, online=online):
                    values = symbol, period, [day+" "+t for t in labels]
                    live = self.page(*values, day+" "+during, online=online)
                    self.assertIs(live.get("tail_incomplete"), True)
                    self.assertEqual(live["rows"][-1][0], values[-1][-1])
                    self.assertNotIn("tail_incomplete", self.page(*values, day+" "+closed, online=online))
        # End labels, including a stand-alone auction, must not be treated as start labels.
        rows = ["2026-03-10 09:30", "2026-03-10 09:31"]
        self.assertNotIn("tail_incomplete", self.page("600000.SH", "1m", rows, "2026-03-10 09:31:20", online=True))
        end = ["2026-03-10 10:25", "2026-03-10 10:30"]
        self.assertIs(self.page("600000.SH", "5m", end, "2026-03-10 10:29").get("tail_incomplete"), True)
        self.assertNotIn("tail_incomplete", self.page("600000.SH", "5m", end, "2026-03-10 10:30"))


class ReviewReplayTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_reveal_and_resample(self):
        subprocess.run(["node", "-e", """
const R=require('./static/js/review-replay.js'), assert=require('node:assert/strict');
const days=['14','15','18','19','20','21'];
const rows=days.flatMap(day=>Array.from({length:240},(_,i)=>{
  const m=571+i+(i>=120?90:0);
  const time='2007-06-'+day+' '+String(Math.floor(m/60)).padStart(2,0)+':'+String(m%60).padStart(2,0);
  return {time,open:5,high:9,low:3,close:7,amount:23,volume:13};
}));
const doc={period:'1m',bars:rows,indicators:{ma:true,boll:true,kdj:true,macd:true,rsi:true,obv:true,volume:true}};
for(const [period,n] of Object.entries({'1m':1440,'5m':288,'15m':96,'30m':48,'60m':24,'1d':6})){
  const v=R.visible(doc,1440,period);
  assert.equal(v.bars.length,n);
  assert.equal(v.bars.reduce((s,b)=>s+b.volume,0),1440*13);
  assert.equal(v.bars.some(b=>b.partial),false);
}
assert.equal(R.visible(doc,481,'1m').bars.at(-1).time,'2007-06-18 09:31');
const last=R.visible(doc,121,'60m').bars.at(-1);
assert.equal(last.through,'2007-06-14 13:01');assert.equal(last.partial,true);assert.equal(last.volume,13);
assert.equal(R.visible(doc,1440,'1d').values.ma20.at(-1),null);
const alt={...doc,bars:rows.map((b,i)=>i<31?b:{...b,close:1,high:5000,low:.1})};
for(const p of ['1m','5m','1d']) {
  const first=R.visible(doc,31,p);
  assert.deepEqual(first,R.visible(alt,31,p));
  assert.notDeepEqual(R.visible(doc,32,p),R.visible(alt,32,p));
  assert.deepEqual(first,R.visible(alt,31,p));
}
const partial={period:'1m',bars:rows.slice(0,2),future:[rows[2]],incomplete:true,finalBar:{...rows[1],close:8}};
assert.equal(R.visible(partial,3,'1m').bars[1].close,8);
assert.equal(R.visible(partial,2,'1m').bars[1].close,7);
assert.throws(()=>R.resample(rows,{period:'5m'},'1m'));
const [auction,firstBar]=R.resample([{...rows[0],time:'2007-06-14 09:30'},...rows.slice(0,5)],doc,'5m');
assert.equal(auction.volume,13);assert.equal(firstBar.volume,65);
const start=R.resample([{...rows[0],time:'2007-06-14 09:30'},...rows.slice(0,4)],{period:'1m',timestamp_phase:'start'},'5m');
assert.equal(start.length,1);assert.equal(start[0].time,'2007-06-14 09:35');
"""], cwd=ROOT, check=True)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_auction_and_regular_session_completeness(self):
        subprocess.run(["node", "-e", """
const R=require('./static/js/review-replay.js'), assert=require('node:assert/strict');
const day1='2007-06-14', day2='2007-06-15';
const auction={time:day2+' 09:30',open:12,high:14,low:1,close:11,volume:100,amount:1000};
function session(day, step, start) {
  return Array.from({length:240/step}, (_,i)=>{
    const m=570+i*step+(i*step>=120?90:0)+(start?0:step);
    const time=day+' '+String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
    return {time,open:6,high:9,low:3,close:7,volume:2,amount:15};
  });
}
for (const step of [1,5,15,30,60]) {
  const first=session(day1,step,true), second=session(day2,step,false);
  const full=[auction, ...second], gap=full.filter((_,i)=>i!==2);
  for (const phase of [undefined,'end','end_with_auction','start']) {
    const doc={period:step+'m',timestamp_phase:phase,timestamp_phases:{
      [day1]:'start', ...(phase==='start'?{[day2]:'end_with_auction'}:{})
    }};
    const [a,b]=R.resample([...first,...full],doc,'1d');
    assert.equal(a.partial,false);assert.equal(a.volume,2*first.length);
    assert.equal(b.partial,false);assert.equal(b.through,day2+' 15:00');
    assert.deepEqual([b.open,b.high,b.low,b.close,b.volume,b.amount],
      [12,14,1,7,100+2*second.length,1000+15*second.length]);
    const [missing]=R.resample(gap,doc,'1d');
    assert.equal(missing.count,second.length); // same number of rows as a day without auction
    assert.equal(missing.partial,true);assert.equal(missing.volume,b.volume-2);
    assert.equal(R.resample(second,doc,'1d')[0].partial,false);
    assert.equal(R.resample([auction],doc,'1d')[0].partial,true);
    assert.equal(R.resample(full.slice(0,-1),doc,'1d')[0].partial,true);
    if(step===60) continue;
    const minutes=R.resample([...first,...full],doc,'60m');
    assert.equal(minutes.length,9);assert.ok(minutes.every(bar=>!bar.partial));
    assert.equal(minutes[0].volume,120/step);
    assert.equal(minutes[4].time,auction.time);assert.equal(minutes[4].volume,100);
    assert.equal(minutes[5].volume,120/step);
    const buckets=R.resample(gap,doc,'60m');
    assert.deepEqual(buckets.map(bar=>bar.partial),[false,true,false,false,false]);
  }
}
"""], cwd=ROOT, check=True)

    def setUp(self):
        self.app = create_app()
        self.enterContext(patch.object(kline, "_segment_clock", return_value=(
            datetime(2026, 3, 10, 15, 30, tzinfo=ZoneInfo("Asia/Shanghai")), datetime(2025,3,10))))
        self.enterContext(patch.object(kline, "_minute_timestamp_phases", return_value={}))
        self.fetch = self.enterContext(patch.object(kline, "fetch_af_history"))
        self.frame = pd.DataFrame({key:[10.0]*4 for key in ("open","low","high","close","volume","amount")},
            index=pd.to_datetime(["2026-03-09 10:30","2026-03-09 11:30","2026-03-09 14:00","2026-03-09 15:00"]))
        self.fetch.return_value = self.frame

    def test_range_uses_existing_budget_and_retention(self):
        query = dict(symbol="000001.SH",period="1m",start="2007-06-14",end="2007-06-21")
        with self.app.test_request_context("/api/review-range",query_string=query):
            self.assertEqual(kline.review_range().status_code,422)
            self.fetch.assert_not_called()
        query.update(period="60m",start="2026-03-09",end="2026-03-09")
        with self.app.test_request_context("/api/review-range",query_string=query):
            r = kline.review_range()
            self.assertEqual(r.status_code,200,r.json)
            self.assertEqual(len(r.json["rows"]),4)
            self.assertEqual(r.json["fields"], ["date", "open", "high", "low", "close", "volume", "amount"])
            self.assertTrue(self.fetch.call_args.kwargs["minute_symbol"])

    def test_range_full_page_and_older_warmup(self):
        # Newest 5,000 bars start at the opening time, so the previous page
        # consists entirely of warmup. Never recompute studies per page.
        query = dict(symbol="000001.SH", period="1m", start="2026-02-01", end="2026-03-09")
        index = pd.date_range("2026-02-01 09:31", periods=5000, freq="min")
        full = self.frame.iloc[[0] * len(index)].set_axis(index)
        past = full.set_axis(index - pd.Timedelta(days=5))
        self.fetch.side_effect = [full, past, past.iloc[:0]]
        with patch.object(kline, "compute_all_indicators", side_effect=AssertionError("unexpected page studies")):
            with self.app.test_request_context("/api/review-range", query_string=query):
                page = kline.review_range().get_json()
            self.assertTrue(page["has_more"])
            self.assertEqual(len(page["rows"]), 5000)
            query["before"] = page["rows"][0][0]
            with self.app.test_request_context("/api/review-range", query_string=query):
                seed = kline.review_range().get_json()
            self.assertFalse(seed["has_more"])
            self.assertEqual(len(seed["rows"]), kline.SEGMENT_WARMUP_BARS)
            self.assertLess(seed["rows"][-1][0], query["before"])
            with self.app.test_request_context("/api/review-range", query_string=query):
                self.assertEqual(kline.review_range().get_json()["rows"], [])

    def test_same_period_forward_and_provisional_tail(self):
        args = {"segment_after":"2026-03-09 11:30","anchor_close":"10"}
        for p in ("15m","60m"):
            with self.app.test_request_context("/api/kline",query_string=args):
                r=kline._segment_page_response("000001.SH",p,"forward")
                self.assertEqual(r.status_code,200,r.json)
                self.assertEqual(len(r.json["rows"]),2)
        with self.app.test_request_context("/api/kline", query_string={
                "segment_after": args["segment_after"], "review_incomplete": "1", "verify": "client"}):
            page = kline._segment_page_response("000001.SH", "60m", "forward").get_json()
            self.assertEqual(page["anchor_time"], args["segment_after"])
            self.assertEqual(page["anchor_close"], 10)
            self.assertEqual(page["previous_time"], "2026-03-09 10:30")
            self.assertEqual(page["previous_close"], 10)
            self.assertEqual(page["anchor_row"][0], page["anchor_time"])
        args.update(anchor_close="9",anchor_prev_date="2026-03-09 10:30",anchor_prev_close="10")
        for flag,prev,code in [("0","10",409),("1","9",409),("1","10",200)]:
            args.update(review_incomplete=flag,anchor_prev_close=prev)
            with self.app.test_request_context("/api/kline",query_string=args):
                r=kline._segment_page_response("000001.SH","60m","forward")
                self.assertEqual(r.status_code,code,r.json)
                if code==200:
                    self.assertEqual(r.json["anchor_row"][0],"2026-03-09 11:30")
                    self.assertEqual(r.json["rows"][0][0],"2026-03-09 14:00")
