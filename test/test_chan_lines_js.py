"""缠论快照、图层、回放隔离与并发保存。"""
import json
from pathlib import Path
import unittest

from js_test_util import run_node


class ChanLinesTest(unittest.TestCase):
    def check(self, section):
        module = Path(__file__).with_name("chan_line_cases.js")
        run_node("require(" + json.dumps(str(module.resolve())) + ")(" + json.dumps(section) +
                 ").catch(e=>{console.error(e);process.exitCode=1})")

    def test_snapshots(self):
        self.check("snapshots")

    def test_box_identity_survives_confirmation_extension_and_relabeling(self):
        self.check("boxIdentity")

    def test_box_visibility_recomputes_pen_references_with_and_without_manual_pivots(self):
        self.check("boxPivots")

    def test_box_settings_survive_capture_pack_and_rewind(self):
        self.check("boxReplay")

    def test_frozen_closed_price_and_macd_corrections_survive_capture_and_rewind(self):
        self.check("frozenCorrections")

    def test_frozen_replay_preserves_zero_one_or_two_original_predecessors(self):
        self.check("frozenPrefix")

    def test_frozen_calendar_survives_loss_of_half_day_schedule_but_not_missing_bars(self):
        self.check("frozenCalendar")

    def test_frozen_calendar_excludes_later_added_auction_and_maps_chart_slots(self):
        self.check("frozenAuction")

    def test_manual_pivots_change_both_directions_and_estimates(self):
        self.check("manualPivots")

    def test_manual_pivot_projection_auto_membership_and_gaps(self):
        self.check("pivotBounds")

    def test_rules_and_copies(self):
        self.check("copies")

    def test_overlay_and_hits(self):
        self.check("overlay")

    def test_bar_tip_roles_evidence_visibility_and_blind_dates(self):
        self.check("tooltip")

    def test_bar_tip_estimate_uses_doubled_area_without_confirmation(self):
        self.check("tooltipEstimate")

    def test_optional_merge_and_center_progress(self):
        self.check("centers")

    def test_local_pen_overlaps_are_short_separate_and_reversible(self):
        self.check("penOverlaps")

    def test_replay_only_reads_visible_prefix(self):
        self.check("replay")

    def test_pending_indicators_mask_live_frozen_and_replayed_estimates(self):
        self.check("pendingIndicators")

    def test_replay_tooltip_tracks_revealed_lower_period_time(self):
        self.check("replayTime")

    def test_pivot_confirmation_retains_exact_reveal_minute_after_aggregation(self):
        self.check("pivotTime")

    def test_missing_minute_or_whole_bucket_breaks_pen_and_signal(self):
        self.check("minuteGaps")

    def test_gap_detection_respects_calendars_and_frozen_snapshots(self):
        self.check("minuteSessions")

    def test_repaired_feed_preserves_frozen_breaks_in_clipped_replay_and_pack(self):
        self.check("frozenGapReplay")

    def test_frozen_breaks_survive_later_pages_and_rewind(self):
        self.check("pagedFrozenGaps")

    def test_frozen_breaks_follow_week_and_month_bucket_after_relabeling(self):
        self.check("frozenGapBuckets")

    def test_version_conflicts_stop_queued_writes(self):
        self.check("sync")

    def test_drill_adjust_and_return(self):
        self.check("drill")

    def test_same_minute_slot_waits_for_frozen_observation_time_and_rewinds(self):
        self.check("frozenMinuteProgress")
