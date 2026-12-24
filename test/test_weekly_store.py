"""Weekly accounts, external flow timing and immutable signal sheets."""
import os
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import trades
import weekly_store as store


MON = "2026-12-07"
TUE = "2026-12-08"
FRI = "2026-12-11"


class WeeklyStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, trades, "_db_path", trades._db_path)
        daily = patch.object(trades, "_now", return_value=datetime(2026, 12, 14, 20))
        daily.start()
        self.addCleanup(daily.stop)
        trades.init_db(os.path.join(tmp.name, "sample.sqlite"))
        with patch.object(trades, "PBKDF2_ITERATIONS", 1000):
            self.uid = trades.create_user("demo", "12345678")
        store.configure(self.uid, {"strategy": "stock", "model_id": 1})
        self.ids = 0

    def account(self, strategy="stock"):
        return next(a for a in store.snapshot(self.uid)["accounts"] if a["strategy"] == strategy)

    def new_id(self):
        self.ids += 1
        return str(self.ids)

    def flow(self, kind, amount, at=MON+"T09:00", strategy="stock", **more):
        payload = dict(strategy=strategy, kind=kind, amount=amount, at=at,
                       request_id=self.new_id(), version=self.account(strategy)["version"], **more)
        store.record_flow(self.uid, payload)
        return payload

    def results(self, day=MON, plan=None, holdings=None, market=0):
        return dict(request_id=self.new_id(), command="screen" if plan else "risk",
                    as_of=day, next_open=store.market_hours.next_trading_day(day).date().isoformat(),
                    accounts=[dict(strategy="stock", version=self.account()["version"],
                                   plan=plan, holdings=holdings or [], market_value=market)])

    def mark(self, *args, **kwargs):
        payload = self.results(*args, **kwargs)
        store.apply_results(self.uid, payload)
        return payload

    def test_new_year_screen_checks_real_next_open_before_writing(self):
        with patch.object(trades, "_now", return_value=datetime(2026, 12, 31, 17)):
            payload = self.results("2026-12-31", dict(orders=[]))
            self.assertEqual(payload["next_open"], "2027-01-04")
            with self.assertRaises(store.ValidationError) as invalid:
                store.apply_results(self.uid, dict(payload, next_open="2027-01-01"))
            self.assertEqual(invalid.exception.reason, store.Reason.INVALID_NEXT_OPEN)
            with patch.object(store.market_hours, "next_trading_day",
                              side_effect=store.market_hours.CalendarUnavailable("unknown")):
                with self.assertRaises(store.market_hours.CalendarUnavailable):
                    store.apply_results(self.uid, payload)
            self.assertFalse(self.account()["plans"])
            self.assertTrue(store.apply_results(self.uid, payload)["ok"])

    def test_seed_and_user_isolation(self):
        self.assertEqual(self.account()["initial_capital"], 200000)
        self.assertEqual(self.account()["max_position_weight"], .1)
        self.assertEqual(store.snapshot(982)["accounts"], [])
        with self.assertRaises(ValueError):
            store.configure(self.uid, dict(strategy="broad", model_id=1))
        with self.assertRaises(ValueError):
            store.configure(self.uid, dict(strategy="stock", model_id=1, max_position_weight=-1))
        self.assertEqual(self.account()["net_return"], 0)

    def test_unit_nav_and_reconcile(self):
        self.flow("income", 20000)
        self.mark()
        self.flow("deposit", 100000, TUE+"T08:30")
        self.flow("reconcile", 320000, TUE+"T08:32")
        self.mark(TUE)
        a = self.account()
        self.assertEqual((a["equity"], a["net_invested"], a["pnl"]), (320000,300000,20000))
        self.assertAlmostEqual(a["nav"], 1.1)
        self.assertAlmostEqual(a["units"], 320000/1.1)
        self.flow("income", 32000, FRI+"T14:00")
        self.mark(FRI)
        self.assertAlmostEqual(self.account()["net_return"], .21)
        self.flow("withdraw", 100000, "2026-12-12T08:00")
        self.assertAlmostEqual(self.account()["net_return"], .21)
        self.assertEqual(self.account()["stats"]["max_drawdown"], 0)

    def test_intraday_and_after_close(self):
        self.mark()
        self.flow("income", 20000, TUE+"T14:00")
        p = self.flow("deposit", 100000, TUE+"T14:05")
        self.assertTrue(store.record_flow(self.uid, p)["duplicate"])
        with self.assertRaises(store.ConflictError):
            store.record_flow(self.uid, dict(p, amount=1000))
        self.mark(TUE)
        self.assertAlmostEqual(self.account()["nav"], 1.1)
        self.flow("withdraw", 10000, TUE+"T17:00")
        self.assertAlmostEqual(self.account()["nav"], 1.1)
        self.assertEqual(self.account()["cash"], 310000)

    def test_transfer_and_pause(self):
        store.configure(self.uid, dict(strategy="sector", model_id=2))
        self.flow("transfer", 200000, to_strategy="sector")
        self.assertEqual(self.account("sector")["cash"], 400000)
        self.assertTrue(self.account()["paused"])
        with self.assertRaises(ValueError):
            self.flow("transfer", 1, to_strategy="sector")
        with self.assertRaises(ValueError):
            self.flow("transfer", 1, strategy="sector", to_strategy="broad")
        self.assertEqual(self.account("sector")["net_invested"], 400000)
        self.assertEqual(len(self.account("sector")["flows"]), 1)
        self.flow("deposit", 10000, TUE+"T09:00")
        self.assertFalse(self.account()["paused"])
        self.assertEqual(self.account()["cash"], 10000)

    def test_initial_correction_rebuilds_nav(self):
        self.flow("fee", 100)
        self.mark()
        self.assertAlmostEqual(self.account()["nav"], .9995)
        self.flow("correct_initial", 100000, TUE+"T15:00")
        a = self.account()
        self.assertAlmostEqual(a["history"][0]["nav"], .999)
        self.assertEqual(a["pnl"], -100)
        self.assertEqual(a["stats"]["fees"], 100)
        with self.assertRaises(ValueError):
            store.configure(self.uid, dict(strategy="stock", initial_capital=500000, version=a["version"]))

    def test_stale_or_duplicate_posts(self):
        pending = self.results()
        p = self.mark()
        with self.assertRaises(store.ConflictError):
            store.apply_results(self.uid, pending)
        self.assertTrue(store.apply_results(self.uid, p)["duplicate"])
        self.assertEqual(len(self.account()["history"]), 1)
        bad = self.results(TUE)
        bad["accounts"].append(dict(strategy="broad", version="bogus"))
        with self.assertRaises(store.ConflictError):
            store.apply_results(self.uid, bad)
        self.assertEqual(len(self.account()["history"]), 1)

    def test_pending_switch_and_plan_freeze(self):
        self.mark()
        store.configure(self.uid, dict(strategy="stock", position_mode="equal_weight",
                                      version=self.account()["version"]))
        self.mark(TUE)
        self.assertEqual(self.account()["position_mode"], "half_kelly")
        plan = dict(orders=[dict(symbol="600000.SH", action="buy", reference_close=20.,
                                  strategy_weight=.1, weight=.1, action_qty=900)])
        self.mark(FRI, plan)
        a = self.account()
        self.assertEqual(a["position_mode"], "equal_weight")
        self.assertIsNone(a["pending"])
        self.assertEqual(a["history"][-1]["position_mode"], "half_kelly")
        self.flow("deposit", 100000, FRI+"T20:00")
        a = self.account()
        self.assertEqual(a["net_flow"], 100000)
        self.assertEqual(a["plans"][0]["capital"], 200000)
        self.assertEqual(a["plans"][0]["orders"][0]["action_qty"], 900)
        with self.assertRaises(store.ConflictError):
            self.mark(FRI, plan)
        self.flow("withdraw", 5000, FRI+"T21:00")
        a = self.account()
        self.assertEqual(a["plans"][0]["after_issue_withdrawal"], 5000)
        preview = store.preview(self.uid, dict(strategy="stock", version=a["version"],
                                               max_position_weight=.05))
        self.assertEqual(preview["orders"][0]["target_qty"], 700)
        self.assertEqual(a, self.account())

    def insert(self, qty=500):
        with closing(trades.get_conn()) as conn, conn:
            for kind, clock, price in [("simple", "09:35", 10.1), ("batch", "09:30", 10)]:
                tid = conn.execute("""INSERT INTO trades
                    (user_id,symbol,name,status,entry_price,quantity,entry_date,entry_time,entry_reason,
                     model_id,type,created_at,updated_at)
                    VALUES(1,'600000','测试','open',?,?,?,?,'买入',1,?,'','')""",
                    (price, qty, MON, clock, kind)).lastrowid
                if kind == "batch":
                    for side, time, n in [("buy","09:31",200), ("buy","09:30",qty), ("sell","10:00",200)]:
                        conn.execute("""INSERT INTO trade_legs
                            (trade_id,side,price,quantity,date,time,created_at,updated_at)
                            VALUES(?,?,10,?,?,?,'','')""", (tid, side, n, MON, time))

    def test_cash_verification_and_order_across_trades(self):
        stale = self.results()
        self.insert()
        a = self.account()
        self.assertFalse(a["cash_confirmed"])
        self.assertIsNone(a["nav"])
        self.assertEqual([t["time"] for t in a["trades"]], ["09:30","09:31","09:35","10:00"])
        with self.assertRaises(store.ConflictError):
            store.apply_results(self.uid, stale)
        with self.assertRaises(ValueError):
            self.flow("withdraw", 10)
        self.mark(holdings=[dict(symbol="600000.SH", qty=1000, basis_close=10.)], market=10000)
        self.assertEqual(self.account()["unconfirmed_dates"], [MON])
        self.flow("reconcile",189950,MON+"T17:00")
        a = self.account()
        self.assertTrue(a["cash_confirmed"])
        self.assertEqual((a["equity"], a["pnl"]), (199950,-50))
        self.assertEqual(a["unconfirmed_dates"], [])

    def test_reconcile_before_trade_time_invalidates_cash(self):
        self.insert()
        self.flow("reconcile", 200000, MON + "T09:00")
        self.assertFalse(self.account()["cash_confirmed"])
        self.flow("reconcile", 190000, MON + "T16:00")
        self.assertTrue(self.account()["cash_confirmed"])
        h = [dict(symbol="600000.SH",qty=1000,basis_close=11.)]
        with self.assertRaises(ValueError):
            self.mark(holdings=h,market=11001)
        self.mark(holdings=h,market=11000)
        self.assertAlmostEqual(self.account()["nav"], 1.005)
        with closing(trades.get_conn()) as conn, conn:
            conn.execute("UPDATE trades SET entry_price=9.98 WHERE type='simple'")
        a = self.account()
        self.assertTrue(a["holdings_stale"])
        self.assertFalse(a["cash_confirmed"])
        self.assertIsNone(a["nav"])
        self.assertEqual(a["unconfirmed_dates"], [MON])
        self.flow("reconcile",190060,MON+"T16:05")
        self.mark(holdings=h,market=11000)
        self.assertEqual(self.account()["pnl"],1060)

    def test_nav_reply_and_transition(self):
        self.mark()
        self.flow("income", 20000, MON+"T16:00")
        store.configure(self.uid, dict(strategy="stock", position_mode="equal_weight",
                                       version=self.account()["version"]))
        p = self.results(day=FRI, plan=dict(orders=[], account={"nav": 1.0}))
        self.assertEqual(store.apply_results(self.uid,p)["nav"], {"stock":1.1})
        self.flow("income", 3000, "2026-12-12T20:00")
        self.mark("2026-12-14")
        a = self.account()
        self.assertEqual(a["plans"][0]["account"]["nav"], 1.1)
        self.assertEqual(store.apply_results(self.uid,p)["nav"], {"stock":1.1})
        self.assertEqual([s["position_mode"] for s in a["stages"]], ["half_kelly","equal_weight"])
        self.assertAlmostEqual(a["stages"][1]["net_return"],3000/220000)
        self.assertEqual(a["equity"], 223000)

    def test_all_cash_out_resumption_and_closed_statistics(self):
        self.insert()
        self.flow("reconcile",189950,MON+"T17:00")
        self.mark(holdings=[dict(symbol="600000.SH",qty=1000,basis_close=10.,
                                 pending_reason="trail")],market=10000)
        with closing(trades.get_conn()) as conn, conn:
            conn.execute("""UPDATE trades SET status='closed', exit_date=?,exit_price=11,exit_time='09:32'
                            WHERE type='simple'""",(TUE,))
            conn.execute("""INSERT INTO trade_legs
                (trade_id,side,price,quantity,date,time,created_at,updated_at)
                VALUES(2,'sell',11,500,?,'09:33','','')""",(TUE,))
            conn.execute("UPDATE trades SET status='closed', quantity=0 WHERE type='batch'")
        self.flow("reconcile",200950,TUE+"T15:00")
        self.flow("withdraw",200950,TUE+"T15:01")
        self.mark(TUE)
        a = self.account()
        self.assertTrue(a["paused"])
        self.assertAlmostEqual(a["nav"], 1.00475)
        self.assertEqual(a["stats"]["closed_trades"], 1)
        self.assertEqual(a["stats"]["trailing_exits"], 1)
        self.assertEqual(a["stats"]["win_rate"], 1.)
        self.flow("deposit",100000,FRI+"T08:00")
        self.mark(FRI)
        self.assertAlmostEqual(self.account()["nav"],1.00475)
        self.assertFalse(self.account()["paused"])

    def test_reprice_deferred_cash_and_protect_valid_history(self):
        self.mark()
        self.flow("income", 20000, TUE+"T14:00")
        self.flow("deposit", 100000, TUE+"T15:01")
        self.mark(FRI)
        a = self.account()
        self.assertIn(TUE, a["reprice_dates"])
        self.assertIn(TUE, a["unconfirmed_dates"])
        self.assertIsNone(a["nav"])
        self.assertEqual(len(a["history"]), 1)
        payload = self.results(FRI)
        payload["accounts"][0]["reprice"] = [dict(as_of=TUE, holdings=[],market_value=0)]
        self.assertEqual(store.apply_results(self.uid, payload)["nav"]["stock"], 1.1)
        self.assertEqual(self.account()["nav"],1.1)
        payload["request_id"] = self.new_id()
        payload["accounts"][0]["version"] = self.account()["version"]
        with self.assertRaises(store.ConflictError):
            store.apply_results(self.uid, payload)

    def test_repeat_reconciliation_after_same_day_flows_keeps_nav(self):
        self.mark()
        self.flow("income", 20000, TUE + "T14:00")
        self.flow("deposit", 100000, TUE + "T15:01")
        self.flow("reconcile", 320000, TUE + "T16:00")
        self.mark(TUE)
        a = self.account()
        self.flow("reconcile", 320000, TUE + "T16:00")
        self.assertEqual(a, self.account())
        self.flow("reconcile", 320000, TUE + "T16:05")
        self.assertEqual(self.account()["history"], a["history"])
        self.assertEqual(self.account()["cash"], 320000)
        self.assertAlmostEqual(self.account()["nav"], 1.1)

    def test_new_deposit_does_not_reenable_orders_after_withdrawal(self):
        self.flow("income",20000, FRI + "T14:00")
        self.mark(FRI,dict(orders=[dict(symbol="600000.SH",action="buy",action_qty=1000)]))
        plan = self.account()["plans"][-1]
        self.flow("withdraw",220000,FRI + "T19:00")
        self.assertTrue(self.account()["paused"])
        self.flow("deposit",320000,FRI + "T19:05")
        a = self.account()
        self.assertFalse(a["paused"])
        self.assertEqual(a["plans"][-1]["orders"], plan["orders"])
        self.assertEqual(a["plans"][-1]["after_issue_withdrawal"],220000)
        self.assertEqual(a["plans"][-1]["capital"],220000)
        self.assertEqual(a["net_flow"],100000)
        self.assertEqual(a["net_invested"],300000)
        self.assertAlmostEqual(a["nav"],1.1)
        self.assertAlmostEqual(a["units"],320000/1.1)

    def test_late_money_cannot_mask_cash_shortfall(self):
        self.mark(FRI,dict(orders=[]))
        self.flow("reconcile",190000,FRI+"T19:00")
        self.flow("deposit",100000,FRI+"T20:00")
        self.assertEqual(self.account()["plans"][-1]["after_issue_withdrawal"],10000)
        self.assertAlmostEqual(self.account()["nav"],.95)

    def test_opening_flow_after_missing_mark_waits_for_correct_nav(self):
        self.mark()
        self.flow("income",20000,TUE+"T15:10")
        self.flow("deposit",100000,"2026-12-09T09:00")
        self.mark("2026-12-09")
        a = self.account()
        self.assertIsNone(a["nav"])
        self.assertIn(TUE,a["reprice_dates"])
        payload = self.results("2026-12-09")
        payload["accounts"][0]["reprice"] = [dict(as_of=TUE,holdings=[],market_value=0)]
        self.assertEqual(store.apply_results(self.uid,payload)["nav"],{"stock":1.1})
        a = self.account()
        self.assertEqual(a["unconfirmed_dates"],[])
        self.assertAlmostEqual(a["units"],320000/1.1)

    def test_repair_late_execution_by_fill_digest(self):
        self.mark(MON)
        self.insert()
        self.flow("reconcile",190000,MON+"T16:30")
        self.assertIn(MON,self.account()["reprice_dates"])
        h = dict(symbol="600000.SH",qty=1000,basis_close=11.)
        payload = self.results(TUE,holdings=[h],market=11000)
        payload["accounts"][0]["reprice"] = [
            dict(as_of=MON,market_value=10000,holdings=[dict(h,basis_close=10.)])]
        store.apply_results(self.uid,payload)
        a = self.account()
        self.assertNotIn(MON,a["reprice_dates"])
        self.assertEqual(a["history"][0]["equity"],200000)
        self.assertEqual(a["history"][1]["equity"],201000)
        self.assertEqual(a["holdings"][0]["basis_close"],11.)

    def test_future_or_incorrect_weekday_rejected(self):
        for request in (self.results("2026-12-15"), self.results("2026-12-12"),
                        self.results(MON,dict(orders=[])),dict(self.results(),next_open=FRI)):
            with self.assertRaises(ValueError):
                store.apply_results(self.uid, request)


if __name__ == "__main__":
    unittest.main()
