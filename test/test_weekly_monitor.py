"""Weekly model bindings opt one user's trades out of Visual's automatic monitors."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

VISUAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VISUAL))
sys.path.insert(0, str(VISUAL / "test"))

import trades
import weekly_store


class WeeklyMonitorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"ERROR_NOTIFY_DISABLED": "1"}))
        home = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.enterContext(patch.object(trades, "_db_path", Path(home) / "visual.db"))
        self.enterContext(patch.object(trades, "PBKDF2_ITERATIONS", 1000))
        trades.init_db(trades._db_path)
        self.uid = trades.create_user("weekly_operator", "offline-test", is_admin=True)
        self.other = trades.create_user("other_user", "offline-test")
        trades.set_user_monitor(self.other, True)
        self.model = trades.create_model("周频试验", "测试", hold_days=3)
        self.entry = dict(symbol="600000.SH", name="样本", quantity=100, entry_price=10,
                          entry_date="2025-02-11", entry_reason="其他", model_id=self.model)
        bar = dict(high=12., low=9., open=10., close=10., volume=500.)
        self.enterContext(patch("market.get_daily_bar", return_value=bar))
        self.enterContext(patch("market.get_daily_bars", return_value={"2025-02-11":bar}))

    def test_bind_ordinary_model_per_user(self):
        prices = dict(take_profit=12, breakeven=10, stop_loss=9)
        old = trades.create_trade(self.uid, {**self.entry, **prices})
        empty = trades.create_trade(self.uid, self.entry)
        keep = trades.create_trade(self.uid, {**self.entry, "model_id":1})
        other = trades.create_trade(self.other, {**self.entry, **prices})
        self.assertIn(empty["id"], [p["id"] for p in trades.list_positions_missing_risk_prices()])
        trades.insert_monitor_alert(self.uid, empty["id"], empty["symbol"], "risk_missing", "2025-02-12")
        self.assertEqual(len(trades.list_monitor_alerts(self.uid)), 1)
        weekly_store.configure(self.uid, {"strategy":"stock", "model_id":self.model})
        self.assertEqual([p["id"] for p in trades.list_monitored_positions()], [other["id"]])
        self.assertEqual([p["id"] for p in trades.list_positions_missing_risk_prices()], [keep["id"]])
        self.assertEqual({p["id"] for p in trades.list_hold_expire_positions()}, {keep["id"], other["id"]})
        self.assertIs(trades.insert_monitor_alert(self.uid, old["id"], old["symbol"], "sl_breached", "2025-02-12"), False)
        self.assertEqual(trades.list_monitor_alerts(self.uid), [])
        for chart in [True,False]:
            rows, _ = trades.list_trades(self.uid, {"model_id":self.model}, chart=chart)
            self.assertTrue(all(r.get("weekly_strategy") == "stock" and r["hold_days"] is None for r in rows))
        self.assertNotIn("weekly_strategy", trades.get_trade(self.other,other["id"]))
        self.assertEqual(trades.get_trade(self.uid,old["id"])["weekly_strategy"], "stock")

    def test_bind_existing_chandelier_and_create_batch(self):
        trades.update_model(self.model, "周频试验", "测试", exit_mode="chandelier")
        old = trades.create_trade(self.uid, {**self.entry, "atr_n":.2})
        self.assertTrue(trades.due_chandelier_closes("2025-02-12"))
        weekly_store.configure(self.uid, {"strategy":"stock", "model_id":self.model})
        self.assertFalse(trades.due_chandelier_closes("2025-02-12"))
        self.assertFalse(trades.list_chandelier_positions())
        self.assertFalse(trades.list_monitored_positions())
        self.assertFalse(trades.save_chandelier_snapshot(old["id"],"2025-02-12",
            dict(stop=9,armed=False,close=9,reason="initial",held=2,expire=False)))
        self.assertIsNone(trades.create_trade(self.uid,self.entry)["atr_n"])
        batch = trades.create_trade(self.uid,{**self.entry,"type":"batch","legs":[
            dict(side="buy",quantity=100,date="2025-02-11",price=10)]})
        self.assertEqual(batch["weekly_strategy"],"stock")
        self.assertIsNone(batch["stop_loss"])
        self.assertFalse(trades.list_positions_missing_risk_prices())
        self.assertTrue(trades.try_create_trade(self.other,self.entry)[1])


if __name__ == "__main__":
    unittest.main()
