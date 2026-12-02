"""Synthetic tests for CL-18 on-demand historical report periods."""
from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analytics.analysis_service import AnalysisService
from analytics.analyzer import default_registry
from analytics.models import GroupInfo
from analytics.periods import (
    PeriodError,
    PeriodKind,
    list_periods,
    month_period,
    next_period,
    previous_period,
    week_period,
)
from analytics.service import WorkflowActions, WorkflowOptions, WorkflowService
from tests.analytics.analysis_fakes import GROUP, make_snapshot

UTC = timezone.utc
OFFSET = 480


def local(value: datetime) -> datetime:
    return value.astimezone(timezone(timedelta(minutes=OFFSET)))


class PeriodBoundaryTests(unittest.TestCase):
    def test_week_is_local_monday_to_monday_and_labeled_iso(self):
        anchor = datetime(2026, 1, 1, 12, tzinfo=UTC)
        period = week_period(anchor, utc_offset_minutes=OFFSET)
        self.assertEqual(period.label, "2026-W01")
        self.assertEqual(local(period.start).isoformat(), "2025-12-29T00:00:00+08:00")
        self.assertEqual(local(period.end).isoformat(), "2026-01-05T00:00:00+08:00")
        time_range = period.time_range()
        self.assertEqual(time_range.start, datetime(2025, 12, 28, 16, tzinfo=UTC))
        self.assertEqual(time_range.end, datetime(2026, 1, 4, 16, tzinfo=UTC))
        self.assertTrue(period.key.startswith("week:2025-12-29:2026-01-05:"))

    def test_month_and_calendar_rollover(self):
        period = month_period(datetime(2026, 1, 15, tzinfo=UTC), utc_offset_minutes=OFFSET)
        self.assertEqual(period.label, "2026-01")
        self.assertEqual(local(period.start).isoformat(), "2026-01-01T00:00:00+08:00")
        self.assertEqual(local(period.end).isoformat(), "2026-02-01T00:00:00+08:00")
        previous = previous_period(period)
        self.assertEqual(previous.label, "2025-12")
        self.assertEqual(local(previous.end), local(period.start))
        following = next_period(period)
        self.assertEqual(following.label, "2026-02")
        self.assertEqual(local(following.start), local(period.end))

    def test_list_periods_is_bounded_and_contiguous(self):
        periods = list_periods(
            PeriodKind.month,
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 3, 1, tzinfo=UTC),
            utc_offset_minutes=OFFSET,
        )
        self.assertEqual([period.label for period in periods], ["2026-01", "2026-02", "2026-03"])
        with self.assertRaises(PeriodError):
            list_periods(
                PeriodKind.month,
                datetime(2026, 1, 1, tzinfo=UTC),
                datetime(2026, 3, 1, tzinfo=UTC),
                utc_offset_minutes=OFFSET,
                limit=2,
            )

    def test_invalid_period_inputs(self):
        with self.assertRaises(PeriodError):
            week_period(datetime(2026, 1, 1))
        with self.assertRaises(PeriodError):
            month_period(datetime(2026, 1, 1, tzinfo=UTC), utc_offset_minutes=10000)
        with self.assertRaises(PeriodError):
            list_periods(
                PeriodKind.week,
                datetime(2026, 1, 2, tzinfo=UTC),
                datetime(2026, 1, 1, tzinfo=UTC),
                utc_offset_minutes=OFFSET,
            )


class _Adapter:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def list_groups(self):
        return [GroupInfo("synthetic-source", "synthetic-account", GROUP, "Synthetic", 2)]

    def build_snapshot(self, group_id, time_range=None):
        if group_id != GROUP:
            raise KeyError(group_id)
        return replace(self.snapshot, time_range=time_range or self.snapshot.time_range)


class PeriodWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = make_snapshot()
        self.analysis = AnalysisService(default_registry(), self.root / "analysis")
        self.addCleanup(self.analysis.close)
        self.workflow = WorkflowService(_Adapter(self.snapshot), self.analysis)
        self.addCleanup(self.workflow.close)
        self.period = week_period(
            datetime(2026, 1, 1, 12, tzinfo=UTC),
            utc_offset_minutes=OFFSET,
        )

    def test_preview_period_uses_exact_half_open_range(self):
        result = self.workflow.preview_period(GROUP, self.period)
        self.assertEqual(result.period, self.period)
        self.assertEqual(result.preview.time_range, self.period.time_range())
        self.assertEqual(result.to_dict()["period"]["label"], "2026-W01")

    def test_period_actions_list_and_preview(self):
        actions = WorkflowActions(self.workflow)
        listed = actions.dispatch("chatlens_periods", {
            "kind": "month",
            "start": "2026-01-01T00:00:00+08:00",
            "end": "2026-03-01T00:00:00+08:00",
            "utc_offset_minutes": OFFSET,
        })
        self.assertEqual([item["label"] for item in listed["periods"]], ["2026-01", "2026-02"])

        preview = actions.dispatch("chatlens_period_preview", {
            "group_id": GROUP,
            "kind": "week",
            "anchor": "2026-01-01T12:00:00Z",
            "utc_offset_minutes": OFFSET,
            "options": {"consent": False},
        })
        self.assertEqual(preview["period"]["label"], "2026-W01")
        self.assertIn("preview_id", preview["preview"])

    def test_selected_period_can_start_with_consent(self):
        result = self.workflow.preview_period(GROUP, self.period)
        run_id = self.workflow.start(
            result.preview.preview_id,
            options=WorkflowOptions(consent=True),
        )
        record = self.analysis.wait(run_id, timeout=10)
        self.assertEqual(record.status.value, "succeeded")
        self.assertEqual(record.time_range, self.period.time_range())


if __name__ == "__main__":
    unittest.main()
