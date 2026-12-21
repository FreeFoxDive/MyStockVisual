"""共用 MACD 椭圆分析器、参照和前端存储回归。"""
from pathlib import Path
import unittest

from js_test_util import run_node


class MacdEllipseTest(unittest.TestCase):
    def check(self, section):
        path = Path(__file__).with_name("macd_ellipse_cases.js")
        run_node("require(process.argv[1])(process.argv[2]).catch(e=>{console.error(e);process.exitCode=1})",
                 str(path.resolve()), section)

    def test_range_wave_both_and_zero(self):
        self.check("modes")

    def test_order_ownership_and_non_overlap(self):
        self.check("reference")

    def test_manual_delete_move_restore_and_per_side(self):
        self.check("binding")

    def test_intraday_transition_and_precision(self):
        self.check("live")

    def test_wave_boundary_no_future_and_reversal(self):
        self.check("boundary")

    def test_missing_indicators_and_partial_rows(self):
        self.check("missing")

    def test_missing_minute_slots_and_trading_sessions(self):
        self.check("gaps")

    def test_missing_reference_anchors_never_select_an_older_circle(self):
        self.check("missingAnchors")

    def test_wave_history_pagination_and_review_capture(self):
        self.check("paging")

    def test_new_week_month_labels_and_prepend(self):
        self.check("slot")

    def test_serialized_retries_and_conflicts(self):
        self.check("store")

    def test_stale_and_cross_account_responses(self):
        self.check("reads")
