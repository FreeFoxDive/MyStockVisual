"""笔级 MACD 对照的主图、手画中枢与时序集成回归。"""
from pathlib import Path
import unittest

from js_test_util import run_node


class ChanEvidenceIntegrationTest(unittest.TestCase):
    def check(self, section):
        module = Path(__file__).with_name("chan_evidence_integration.js")
        run_node("require(process.argv[1])(process.argv[2])", str(module.resolve()), section)

    def test_reference_and_manual_wave_equivalence_for_both_rules_and_directions(self):
        self.check("pivots")

    def test_replay_rewind_pivot_clock_and_blind_labels(self):
        self.check("replay")

    def test_unclosed_boundary_live_replacement_and_frozen_snapshots(self):
        self.check("frozen")

    def test_corrections_reassign_shared_wave_and_update_badge_only(self):
        self.check("corrections")

    def test_selection_overlay_tooltip_and_panel_leave_signals_intact(self):
        self.check("display")

    def test_tail_share_excludes_leading_bars_and_checks_both_boundaries(self):
        self.check("boundaries")

    def test_missing_indicators_and_absence_of_same_sign_histogram(self):
        self.check("absent")

    def test_secondary_measures_do_not_create_signals_or_alter_previews_and_segments(self):
        self.check("preserve")

    def test_wave_totals_and_fragments_share_manual_ellipse_precision(self):
        self.check("precision")

    def test_crowded_review_tooltip_prioritizes_selected_pen_and_keeps_blind_labels(self):
        self.check("compact")
