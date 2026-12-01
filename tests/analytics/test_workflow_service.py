"""Synthetic tests for the GUI workflow facade."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analytics.analysis_service import AnalysisService
from analytics.analysis_store import RunStatus, StageStatus
from analytics.analyzer import AnalysisResult, AnalyzerRegistry, default_registry
from analytics.models import (
    ForwardChild,
    GroupInfo,
    MediaRef,
    MediaRole,
    MediaStatus,
    Message,
)
from analytics.service import (
    WorkflowActions,
    WorkflowConsentRequired,
    WorkflowError,
    WorkflowOptions,
    WorkflowPreviewExpired,
    WorkflowRunNotFound,
    WorkflowService,
    WorkflowUnavailable,
)
from analytics.snapshot import SnapshotBuilder
from tests.analytics.analysis_fakes import SyntheticAnalyzer

STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


class _FakeAdapter:
    def __init__(self, groups, snapshots):
        self.groups = list(groups)
        self.snapshots = dict(snapshots)
        self.requests = []

    def list_groups(self):
        return list(self.groups)

    def build_snapshot(self, group_id, time_range=None):
        self.requests.append((group_id, time_range))
        return self.snapshots[group_id]

    def iter_messages(self, group_id, time_range=None):
        raise NotImplementedError

    def page_messages(self, group_id, time_range=None, *, limit=100, after=None):
        raise NotImplementedError


def make_snapshot(group_id: str = "g1", *, missing: bool = True, text: str = "alpha private text"):
    builder = SnapshotBuilder(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id=group_id,
        timezone_name="Asia/Shanghai",
    )
    builder.add_message(Message(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id=group_id,
        message_id="m-1",
        sender_pseudonym="u_a",
        sent_at=STAMP,
        kind="text",
        text=text,
    ))
    builder.add_message(Message(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id=group_id,
        message_id="m-2",
        sender_pseudonym="u_b",
        sent_at=STAMP + timedelta(seconds=60),
        kind="image",
        text="",
        media_refs=(MediaRef(
            media_id="media-1",
            kind="image",
            status=MediaStatus.readable,
            relative_path="media/1.jpg",
            role=MediaRole.main,
        ),),
    ))
    if missing:
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id=group_id,
            message_id="m-3",
            sender_pseudonym="u_c",
            sent_at=STAMP + timedelta(seconds=120),
            kind="image",
            text="",
            media_refs=(MediaRef(
                media_id="media-2",
                kind="image",
                status=MediaStatus.missing,
                reason="missing_file",
                role=MediaRole.main,
            ),),
        ))
    child = ForwardChild(
        child_id="m-4/f0",
        sender_pseudonym="u_child",
        sent_at=STAMP + timedelta(seconds=180),
        kind="text",
        text="forward child",
    )
    builder.add_message(Message(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id=group_id,
        message_id="m-4",
        sender_pseudonym="u_parent",
        sent_at=STAMP + timedelta(seconds=180),
        kind="chatrecord",
        text="Thread",
        forward_children=(child,),
    ))
    return builder.build()


class WorkflowServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.analysis = AnalysisService(default_registry(), self.root / "analysis")
        self.addCleanup(self.analysis.close)
        self.snapshots = {
            "g1": make_snapshot("g1"),
            "g2": make_snapshot("g2", missing=False),
        }
        self.groups = [
            GroupInfo("synthetic-source", "synthetic-account", "g1", "Zeta", 4),
            GroupInfo("synthetic-source", "synthetic-account", "g2", "Alpha", 3),
        ]
        self.adapter = _FakeAdapter(self.groups, self.snapshots)
        self.workflow = WorkflowService(
            self.adapter,
            self.analysis,
            preview_ttl_seconds=60,
            max_previews=2,
        )

    def test_groups_and_preview_quality(self):
        groups = self.workflow.list_groups()
        self.assertEqual([group.display_name for group in groups], ["Alpha", "Zeta"])
        preview = self.workflow.preview("g1")
        coverage = preview.coverage

        self.assertEqual(preview.group.group_id, "g1")
        self.assertEqual(coverage.status, "partial")
        self.assertEqual(coverage.total_top_level, 4)
        self.assertEqual(coverage.forward_child_count, 1)
        self.assertEqual(coverage.by_kind["image"], 2)
        self.assertEqual(coverage.media_totals["eligible"], 2)
        self.assertEqual(coverage.media_totals["readable"], 1)
        self.assertEqual(coverage.media_totals["missing"], 1)
        self.assertEqual(coverage.media_coverage_ratio, 0.5)
        self.assertIn("missing_media", coverage.flags)
        self.assertTrue(preview.consent.required)
        self.assertFalse(preview.consent.network_required)
        self.assertEqual(preview.consent.destination, "local_device")
        self.assertEqual(preview.consent.available_ai_stages, ())
        payload = json.dumps(preview.to_dict(), ensure_ascii=False)
        self.assertNotIn("alpha private text", payload)
        self.assertNotIn("forward child", payload)

    def test_good_and_empty_coverage(self):
        good = self.workflow.preview("g2").coverage
        self.assertEqual(good.status, "good")
        self.assertEqual(good.flags, ())
        self.assertEqual(good.media_coverage_ratio, 1.0)

        empty = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g3",
            timezone_name="Asia/Shanghai",
        ).build()
        adapter = _FakeAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g3", "Empty", 0)],
            {"g3": empty},
        )
        preview = WorkflowService(adapter, self.analysis).preview("g3").coverage
        self.assertEqual(preview.status, "empty")
        self.assertIn("no_messages", preview.flags)
        self.assertIsNone(preview.media_coverage_ratio)

    def test_start_requires_consent_and_rejects_unavailable_ai(self):
        preview = self.workflow.preview("g1")
        with self.assertRaises(WorkflowConsentRequired):
            self.workflow.start(preview.preview_id)

        ai_preview = self.workflow.preview(
            "g1",
            options=WorkflowOptions(ai_stages=("topics",)),
        )
        self.assertIn("requested_ai_stages_unavailable", ai_preview.consent.warnings)
        with self.assertRaises(WorkflowUnavailable):
            self.workflow.start(
                ai_preview.preview_id,
                options=WorkflowOptions(consent=True, ai_stages=("topics",)),
            )

    def test_start_runs_background_and_passes_forward_option(self):
        preview = self.workflow.preview(
            "g1",
            options=WorkflowOptions(consent=True, include_forward_children=True),
        )
        run_id = self.workflow.start(
            preview.preview_id,
            options=WorkflowOptions(consent=True, include_forward_children=True),
        )
        record = self.analysis.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)
        activity = next(stage for stage in record.stages if stage.analyzer_id == "activity.stats")
        self.assertEqual(activity.status, StageStatus.succeeded)
        self.assertEqual(activity.output["activity"]["messages_analyzed"], 5)
        view = self.workflow.status(run_id)
        self.assertEqual(view.status, RunStatus.succeeded)
        self.assertEqual(view.progress, 1.0)
        self.assertIsNone(view.current_stage)
        self.assertFalse(view.can_cancel)
        with self.assertRaises(WorkflowPreviewExpired):
            self.workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))

    def test_preview_expiry_and_cache_bound(self):
        now = [datetime(2026, 1, 2, tzinfo=timezone.utc)]
        workflow = WorkflowService(
            self.adapter,
            self.analysis,
            preview_ttl_seconds=60,
            max_previews=1,
            clock=lambda: now[0],
        )
        first = workflow.preview("g1")
        workflow.preview("g2")
        with self.assertRaises(WorkflowPreviewExpired):
            workflow.start(first.preview_id, options=WorkflowOptions(consent=True))

        current = workflow.preview("g1")
        now[0] += timedelta(seconds=61)
        with self.assertRaises(WorkflowPreviewExpired):
            workflow.start(current.preview_id, options=WorkflowOptions(consent=True))

    def test_cancel_running_analysis(self):
        started = threading.Event()
        release = threading.Event()
        analyzer = SyntheticAnalyzer(
            "slow.analyzer",
            result=AnalysisResult(output={"analyzer": "slow.analyzer"}, evidence_ids=()),
            started=started,
            release=release,
        )
        service = AnalysisService(AnalyzerRegistry((analyzer,)), self.root / "slow")
        self.addCleanup(service.close)
        workflow = WorkflowService(self.adapter, service)
        preview = workflow.preview("g1", options=WorkflowOptions(consent=True))
        run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.assertTrue(started.wait(2))
        try:
            self.assertTrue(workflow.cancel(run_id))
        finally:
            release.set()
        record = service.wait(run_id, timeout=5)
        self.assertEqual(record.status, RunStatus.cancelled)
        self.assertFalse(workflow.status(run_id).can_cancel)

    def test_actions_dispatch(self):
        actions = WorkflowActions(self.workflow)
        groups = actions.dispatch("chatlens_groups")
        self.assertEqual([group["display_name"] for group in groups["groups"]], ["Alpha", "Zeta"])

        start = (STAMP + timedelta(seconds=1)).isoformat()
        end = (STAMP + timedelta(days=1)).isoformat()
        preview = actions.dispatch("chatlens_preview", {
            "group_id": "g1",
            "start": start,
            "end": end,
            "options": {"consent": True, "include_forward_children": False},
        })
        self.assertIn("preview_id", preview)
        self.assertEqual(preview["coverage"]["status"], "partial")
        requested = self.adapter.requests[-1][1]
        self.assertEqual(requested.start, datetime.fromisoformat(start))
        self.assertEqual(requested.end, datetime.fromisoformat(end))

        alias = actions.dispatch("chatlens_coverage", {"group_id": "g1"})
        self.assertEqual(alias["group"]["group_id"], "g1")

        started = actions.dispatch("chatlens_start", {
            "preview_id": preview["preview_id"],
            "options": {"consent": True},
        })
        run_id = started["run_id"]
        self.analysis.wait(run_id, timeout=10)
        status = actions.dispatch("chatlens_status", {"run_id": run_id})
        self.assertEqual(status["status"], "succeeded")
        runs = actions.dispatch("chatlens_runs", {"limit": 5})
        self.assertIn(run_id, [run["run_id"] for run in runs["runs"]])
        with self.assertRaises(WorkflowError):
            actions.dispatch("chatlens_unknown", {})
        with self.assertRaises(WorkflowError):
            actions.dispatch("chatlens_preview", {"group_id": "g1", "options": {"unknown": 1}})

    def test_unknown_run_and_group_errors(self):
        with self.assertRaises(WorkflowRunNotFound):
            self.workflow.status("missing")
        with self.assertRaises(WorkflowRunNotFound):
            self.workflow.cancel("missing")
        with self.assertRaises(WorkflowError):
            self.workflow.preview("missing")

    def test_snapshot_group_mismatch_is_rejected(self):
        adapter = _FakeAdapter(self.groups, {"g1": self.snapshots["g2"]})
        workflow = WorkflowService(adapter, self.analysis)
        with self.assertRaises(WorkflowError):
            workflow.preview("g1")

    def test_configuration_validation(self):
        with self.assertRaises(ValueError):
            WorkflowService(self.adapter, self.analysis, preview_ttl_seconds=0)
        with self.assertRaises(ValueError):
            WorkflowService(self.adapter, self.analysis, max_previews=0)
        with self.assertRaises(ValueError):
            WorkflowOptions(ai_stages=("unknown",))
        with self.assertRaises(ValueError):
            WorkflowOptions(ai_stages=("topics", "topics"))
        with self.assertRaises(ValueError):
            WorkflowOptions(consent="yes")
        actions = WorkflowActions(self.workflow)
        with self.assertRaises(WorkflowError):
            actions.dispatch("chatlens_preview", {"group_id": ""})


if __name__ == "__main__":
    unittest.main()
