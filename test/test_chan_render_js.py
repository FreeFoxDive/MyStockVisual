"""缠论端点弧线、起点手柄、证据联动与结构显隐的 Canvas 回归。"""
import json
from pathlib import Path
import unittest

from js_test_util import run_node


class ChanRenderTest(unittest.TestCase):
    def check(self, section):
        module = Path(__file__).with_name("chan_render_cases.js")
        run_node(f"require({json.dumps(str(module.resolve()))})({json.dumps(section)})")

    def test_latest_history_estimate_withdrawal_and_gaps(self):
        self.check("sequence")

    def test_dense_arcs_pick_the_visible_pen_without_a_label(self):
        self.check("denseArcs")

    def test_top_bottom_shared_and_shifted_arcs_use_finite_paths(self):
        self.check("arcEdges")

    def test_shared_pen_segment_endpoint_and_macd_evidence(self):
        self.check("joint")

    def test_narrow_layout_hit_areas_and_selected_line_priority(self):
        self.check("narrow")

    def test_handle_is_painted_last_and_wins_even_at_the_edge(self):
        self.check("handle")

    def test_custom_and_hidden_center_overlap(self):
        self.check("boxes")

    def test_center_retest_timing_boundaries_and_pending_upgrade(self):
        self.check("centerEvidence")

    def test_center_rule_comparison_visibility_and_hit_isolation(self):
        self.check("centerDiff")

    def test_selected_center_keeps_coincident_comparison_outline_visible(self):
        self.check("selectedCenterDiff")

    def test_comparison_only_levels_can_be_toggled(self):
        self.check("alternateOnlyLevels")

    def test_compact_replay_keeps_center_confirmation(self):
        self.check("compactCenters")
