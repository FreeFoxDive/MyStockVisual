"""缠论编辑断网、写响应丢失与切换视图后的草稿保护。"""
from pathlib import Path
import unittest

from js_test_util import run_node


class ChanSyncTest(unittest.TestCase):
    def check(self, case):
        run_node("require(process.argv[1])(process.argv[2]).catch(e=>{console.error(e);process.exitCode=1})",
                 str(Path(__file__).with_name("chan_sync_cases.js").resolve()), case)

    def test_transient_failure_keeps_latest_queued_edit(self):
        self.check("queued")

    def test_preserve_legacy_style_accounts_and_independent_fields(self):
        self.check("styles")

    def test_account_scope_lost_response_conflict_and_retries(self):
        self.check("account")

    def test_refresh_rejects_late_snapshots_and_other_accounts(self):
        self.check("accountRefresh")

    def test_lost_response_and_another_page(self):
        self.check("lost")

    def test_retry_and_draft_isolation(self):
        self.check("switching")

    def test_minute_preview_survives_creation_and_deletion_and_resets_on_switch(self):
        self.check("minuteTracking")

    def test_relocate_or_drag_start_after_preview_before_next_paint(self):
        self.check("moveBetweenFrames")

    def test_minute_history_first_screen_uses_matching_saved_context_without_request(self):
        self.check("minuteHistoryFirstScreen")

    def test_minute_history_preserves_first_pen_at_page_boundary(self):
        self.check("minuteHistoryStartContext")

    def test_minute_history_resumes_from_start_until_first_pen_has_context(self):
        self.check("minuteHistoryStartRetry")

    def test_minute_history_stops_at_retention_or_missing_start(self):
        self.check("minuteHistoryStartUnavailable")

    def test_selected_start_wins_collisions_and_locates_without_edit(self):
        self.check("startHandle")

    def test_older_start_recovers_from_no_progress_without_reload(self):
        self.check("startHistory")

    def test_minute_history_batch_rebuilds_once_after_fresh_chart(self):
        self.check("minuteHistoryBatch")

    def test_minute_history_retries_from_last_verified_page(self):
        self.check("minuteHistoryRetry")

    def test_minute_history_survives_rule_and_style_edits(self):
        self.check("minuteHistoryEdit")

    def test_minute_history_deleting_last_line_clears_retry(self):
        self.check("minuteHistoryDelete")

    def test_hiding_chan_cancels_minute_history(self):
        self.check("minuteHistoryHide")

    def test_locating_frozen_start_loads_bars_without_changing_snapshot(self):
        self.check("frozenStart")

    def test_relocating_frozen_start_to_warmup_rows_preserves_left_context(self):
        self.check("frozenStartContext")

    def test_same_price_close_and_waiting_for_next_pen_match_full_replay(self):
        self.check("nativeCorrections")

    def test_freeze_after_edit_remove_or_hide_before_next_paint(self):
        self.check("freezeBetweenFrames")

    def test_resume_saved_minute_before_fresh_frame_and_accept_native_corrections(self):
        self.check("resumeMinuteSnapshot")

    def test_minute_snapshot_follows_delete_undo_and_partial_native_catchup(self):
        self.check("transferMinuteSnapshot")

    def test_no_preview_across_gaps_history_or_adjustments(self):
        self.check("isolatedMinuteSnapshot")

    def test_layer_visibility_retains_the_last_preview_without_saving(self):
        self.check("suspendMinuteSnapshot")

    def test_freeze_before_switching_adjustment_without_paint(self):
        self.check("adjustBeforePaint")

    def test_quote_preview_requires_fresh_exchange_time(self):
        self.check("staleQuote")

    def test_native_pivot_clock_independent_of_latest_visibility(self):
        self.check("hiddenPivotTime")

    def test_synthetic_pivot_clock_independent_of_latest_visibility(self):
        self.check("hiddenSyntheticPivotTime")

    def test_frozen_preview_keeps_slot_and_pivot_when_latest_is_hidden(self):
        self.check("hiddenPreview")

    def test_only_contiguous_preview_slots_follow_the_last_native_bar(self):
        self.check("frozenSlots")

    def test_frozen_preview_uses_actual_time_in_tooltip_and_panel(self):
        self.check("frozenTimes")

    def test_only_latest_line_follows_native_minute_daily_weekly_and_monthly_bars(self):
        self.check("nativeTracking")

    def test_undo_interleaved_adjustments_restores_only_one_line_in_creation_order(self):
        self.check("adjustmentUndo")

    def test_undo_follow_keeps_latest_freeze(self):
        for case in ("undoOneStyle", "undoAllStyles"):
            with self.subTest(case=case):
                self.check(case)

    def test_undo_delete_restores_predecessor_snapshot_across_adjustments_and_keeps_style(self):
        self.check("undoCrossDelete")
