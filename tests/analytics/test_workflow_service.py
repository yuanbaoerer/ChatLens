"""Synthetic tests for the GUI workflow facade."""
from __future__ import annotations

import base64
import io
import json
import os
import stat
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

from analytics.adapters.jsonl_adapter import JsonlExportAdapter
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
    TimeRange,
)
from analytics.providers.decision import (
    DecisionBudget,
    DecisionQuestion,
    MockDecisionProvider,
    create_jev_provider,
)
from analytics.providers.embedding import OpenAICompatibleEmbeddingProvider
from analytics.providers.generation import (
    GenerationBudget,
    GenerationError,
    MockGenerationProvider,
    create_generation_provider,
)
from analytics.reporting.export import ExportOptions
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


class _MemberListAdapter(_FakeAdapter):
    def __init__(self, groups, snapshots):
        super().__init__(groups, snapshots)
        self.member_requests = []
        self.list_group_calls = 0

    def list_groups(self):
        self.list_group_calls += 1
        return super().list_groups()

    def list_group_members(self, group_id, time_range=None):
        self.member_requests.append((group_id, time_range))
        if group_id not in {group.group_id for group in self.groups}:
            raise KeyError(group_id)
        return [
            {
                "sender_pseudonym": "u_a",
                "display_name": "Alice",
                "message_count": 2,
                "last_active_at": int(STAMP.timestamp()),
            },
            {
                "sender_pseudonym": "u_b",
                "display_name": "Bob",
                "message_count": 1,
                "last_active_at": None,
            },
        ]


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

    def test_member_list_cache_ttl_and_direct_adapter_path(self):
        now = [STAMP]
        adapter = _MemberListAdapter(self.groups, self.snapshots)
        workflow = WorkflowService(
            adapter,
            self.analysis,
            clock=lambda: now[0],
            member_cache_ttl_seconds=10,
            max_member_cache_entries=2,
        )

        first = workflow.list_group_members("g1")
        self.assertEqual(len(adapter.member_requests), 1)
        self.assertEqual(adapter.list_group_calls, 0)

        second = workflow.list_group_members("g1")
        self.assertEqual(len(adapter.member_requests), 1)
        second[0]["display_name"] = "Mutated"
        third = workflow.list_group_members("g1")
        self.assertEqual(third[0]["display_name"], "Alice")

        now[0] = STAMP + timedelta(seconds=10)
        workflow.list_group_members("g1")
        self.assertEqual(len(adapter.member_requests), 2)

        window = TimeRange(STAMP, STAMP + timedelta(days=1))
        workflow.list_group_members("g1", window)
        self.assertEqual(len(adapter.member_requests), 3)
        self.assertEqual(adapter.list_group_calls, 0)

        with self.assertRaises(WorkflowError):
            workflow.list_group_members("missing")

    def test_member_list_cache_can_be_disabled(self):
        adapter = _MemberListAdapter(self.groups, self.snapshots)
        workflow = WorkflowService(
            adapter,
            self.analysis,
            member_cache_ttl_seconds=0,
        )
        workflow.list_group_members("g1")
        workflow.list_group_members("g1")
        self.assertEqual(len(adapter.member_requests), 2)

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
        with self.assertRaisesRegex(WorkflowError, "completed or partial"):
            workflow.generate_banter(run_id, style="playful")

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
            actions.dispatch("chatlens_groups", [])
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
            WorkflowService(self.adapter, self.analysis, member_cache_ttl_seconds=-1)
        with self.assertRaises(ValueError):
            WorkflowService(self.adapter, self.analysis, max_member_cache_entries=0)
        with self.assertRaises(ValueError):
            WorkflowOptions(ai_stages=("unknown",))
        with self.assertRaises(ValueError):
            WorkflowOptions(ai_stages=("topics", "topics"))
        with self.assertRaises(ValueError):
            WorkflowOptions(consent="yes")
        actions = WorkflowActions(self.workflow)
        with self.assertRaises(WorkflowError):
            actions.dispatch("chatlens_preview", {"group_id": ""})

    def test_ai_stages_report_evidence_export_and_delete(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-ai",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-ai",
            message_id="m-1",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="text",
            text="Quarterly release readiness review starts tomorrow morning in conference room.",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-ai",
            message_id="m-2",
            sender_pseudonym="u_b",
            sent_at=STAMP + timedelta(seconds=30),
            kind="text",
            text="Quarterly release readiness review starts tomorrow morning in conference room!",
        ))
        snapshot = builder.build()
        adapter = _FakeAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g-ai", "AI Group", 2)],
            {"g-ai": snapshot},
        )
        decision = MockDecisionProvider(responder=lambda _c, _q: {
            DecisionQuestion.same_event: 0.96,
            DecisionQuestion.equivalent_claims: 0.96,
            DecisionQuestion.new_material_claim: 0.04,
            DecisionQuestion.contradiction: 0.01,
            DecisionQuestion.same_meme_template: 0.02,
        })

        def gen_responder(request):
            if request.metadata.get("purpose") == "topics":
                return {"topics": [{"label": "Release readiness", "evidence_ids": ["m-1"]}]}
            stage = request.metadata.get("stage")
            user_text = request.messages[1].content
            if stage == "chunk":
                return {
                    "summary": "Members discussed readiness review.",
                    "evidence_ids": ["m-1"],
                }
            if stage == "facts":
                facts_raw = user_text.split("DETERMINISTIC FACTS (canonical ground truth):\n", 1)[1].split("\n\nCHUNK SUMMARIES", 1)[0]
                facts = json.loads(facts_raw)
                return {
                    "objective": "Group discussed release readiness.",
                    "topics": [{"label": "Release review", "evidence_ids": ["m-1"]}],
                    "claims": [{"text": "Messages repeated the readiness notice.", "fact_ids": [facts[0]["id"]], "evidence_ids": ["m-1"]}],
                }
            return {"roast": "Same announcement, fresh punctuation."}

        generation = MockGenerationProvider(responder=gen_responder)
        workflow = WorkflowService(
            adapter,
            self.analysis,
            decision_provider=decision,
            generation_provider=generation,
            utc_offset_minutes=480,
        )
        options = WorkflowOptions(
            consent=True,
            ai_stages=("jev", "objective_roast", "topics"),
        )
        preview = workflow.preview("g-ai", options=options)
        self.assertEqual(set(preview.consent.available_ai_stages), {"jev", "objective_roast", "topics"})
        self.assertFalse(preview.consent.network_required)
        self.assertGreater(preview.consent.estimated_calls, 0)

        actions = WorkflowActions(workflow)
        run_id = actions.dispatch("chatlens_start", {
            "preview_id": preview.preview_id,
            "options": options.to_dict(),
        })["run_id"]
        record = self.analysis.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)

        report_payload = actions.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(report_payload["sections"]["jev"]["status"], "available")
        self.assertEqual(report_payload["sections"]["objective_roast"]["status"], "available")
        self.assertEqual(report_payload["sections"]["topics"]["status"], "available")
        self.assertEqual(report_payload["repetition"]["by_type"]["semantic"]["confirmed_duplicate_occurrences"], 1)

        evidence_payload = actions.dispatch("chatlens_evidence", {
            "run_id": run_id,
            "evidence_ids": ["m-2"],
            "context_window": 1,
            "redact": True,
        })
        self.assertTrue(evidence_payload["records"][0]["found"])
        self.assertEqual(evidence_payload["records"][0]["context_before"][0]["evidence_id"], "m-1")

        export_preview = actions.dispatch("chatlens_export_preview", {
            "run_id": run_id,
            "format": "html",
        })
        self.assertTrue(export_preview["redact"])
        exported = actions.dispatch("chatlens_export_report", {
            "run_id": run_id,
            "format": "html",
            "save": True,
        })
        self.assertEqual(exported["relative_path"], "report.html")
        saved_file = self.analysis.run_workspace(run_id) / "report.html"
        self.assertTrue(saved_file.is_file())

        deleted = actions.dispatch("chatlens_delete_run", {"run_id": run_id})
        self.assertTrue(deleted["deleted"])
        self.assertFalse(self.analysis.run_workspace(run_id).exists())
        with self.assertRaises(WorkflowRunNotFound):
            workflow.status(run_id)

    def test_opencode_go_http_workflow_and_partial_ai_failure(self):
        jev_requests: list[dict] = []
        gen_requests: list[dict] = []

        class _MockGateway(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                headers = {k.lower(): v for k, v in self.headers.items()}
                if self.path.endswith("/systemone"):
                    jev_requests.append({"headers": headers, "body": body})
                    payload = {
                        "model": "jev-1.14",
                        "answers": {
                            q: {"noul": 0.96 if q in ("same_event", "equivalent_claims") else 0.02}
                            for q in body["questions"]
                        },
                        "usage": {"input_tokens": 64},
                    }
                else:
                    gen_requests.append({"headers": headers, "body": body})
                    payload = {
                        "model": "opencode-go/kimi-k3",
                        "choices": [{"message": {"content": json.dumps({
                            "topics": [{"label": "Schedule update", "evidence_ids": ["m-oc-1"]}]
                        })}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, _format, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _MockGateway)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))

        base = f"http://127.0.0.1:{server.server_port}"
        jev = create_jev_provider(
            "opencode-go",
            endpoint=f"{base}/zen/go/v1/systemone",
            api_key="oc-key",
            session_id="sess-go-1",
            enabled=True,
        )
        gen = create_generation_provider(
            "opencode-go",
            endpoint=f"{base}/inference/go/v1/chat/completions",
            model="opencode-go/kimi-k3",
            api_key="oc-key",
            session_id="sess-go-1",
            enabled=True,
        )

        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-oc",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-oc",
            message_id="m-oc-1",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="text",
            text="Please contact 13800138000 for the Friday release schedule details.",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-oc",
            message_id="m-oc-2",
            sender_pseudonym="u_b",
            sent_at=STAMP + timedelta(seconds=20),
            kind="text",
            text="Please contact a@example.com for the Friday release schedule details now.",
        ))
        adapter = _FakeAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g-oc", "OpenCode Group", 2)],
            {"g-oc": builder.build()},
        )
        workflow = WorkflowService(
            adapter,
            self.analysis,
            decision_provider=jev,
            generation_provider=gen,
            utc_offset_minutes=480,
        )
        options = WorkflowOptions(consent=True, ai_stages=("jev", "topics"))
        preview = workflow.preview("g-oc", options=options)
        self.assertTrue(preview.consent.network_required)
        self.assertIn(f"127.0.0.1:{server.server_port}", preview.consent.destination)
        self.assertIn("pseudonymization_is_not_anonymization", preview.consent.warnings)

        run_id = workflow.start(preview.preview_id, options=options)
        record = self.analysis.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)
        self.assertEqual(len(jev_requests), 1)
        self.assertEqual(len(gen_requests), 1)
        self.assertEqual(jev_requests[0]["headers"]["x-opencode-session"], "sess-go-1")
        self.assertNotIn("13800138000", json.dumps(jev_requests[0]["body"]))
        self.assertNotIn("a@example.com", json.dumps(jev_requests[0]["body"]))

        report = workflow.report(run_id)
        self.assertEqual(report.sections["jev"].status, "available")
        self.assertEqual(report.sections["topics"].status, "available")
        self.assertEqual(report.sections["objective_roast"].status, "disabled")

        # Partial AI failure keeps deterministic sections available.
        def failing_gen(_req):
            raise GenerationError("upstream outage")

        partial_workflow = WorkflowService(
            adapter,
            self.analysis,
            generation_provider=MockGenerationProvider(responder=failing_gen),
            utc_offset_minutes=480,
        )
        partial_opts = WorkflowOptions(consent=True, ai_stages=("topics",))
        p_preview = partial_workflow.preview("g-oc", options=partial_opts)
        p_run_id = partial_workflow.start(p_preview.preview_id, options=partial_opts)
        p_record = self.analysis.wait(p_run_id, timeout=10)
        self.assertEqual(p_record.status, RunStatus.partial)
        p_report = partial_workflow.report(p_run_id)
        self.assertEqual(p_report.sections["topics"].status, "failed")
        self.assertEqual(p_report.sections["topics"].error_type, "GenerationError")
        self.assertEqual(p_report.sections["activity"].status, "available")

    def test_media_root_auto_forwarding_and_active_delete_refusal(self):
        export_dir = self.root / "export"
        assets_dir = export_dir / "assets"
        assets_dir.mkdir(parents=True)
        img1 = Image.new("RGB", (64, 64), color=(10, 20, 30))
        for x in range(32):
            for y in range(64):
                img1.putpixel((x, y), (220, 220, 220))
        img1.save(assets_dir / "a.png")
        img2 = img1.resize((48, 48))
        img2.save(assets_dir / "b.png")

        jsonl_path = export_dir / "group.jsonl"
        rows = [
            {"metadata": {"application": "Moect", "version": "1.3.2", "session": "g-media@chatroom", "name": "Media", "time_zone": "Asia/Shanghai"}},
            {"local_id": 1, "server_id": "s1", "shard": 0, "type": 3, "kind": "image", "create_time": 1767225600, "sender_wxid": "wx1", "sender": "A", "text": "[图片]", "resources": [{"kind": "image", "path": "assets/a.png", "status": "available", "role": "main", "quality": "original"}]},
            {"local_id": 2, "server_id": "s2", "shard": 0, "type": 3, "kind": "image", "create_time": 1767225660, "sender_wxid": "wx2", "sender": "B", "text": "[图片]", "resources": [{"kind": "image", "path": "assets/b.png", "status": "available", "role": "main", "quality": "original"}]},
        ]
        jsonl_path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

        adapter = JsonlExportAdapter(jsonl_path, approved_root=export_dir)
        workflow = WorkflowService(adapter, self.analysis)
        preview = workflow.preview("g-media@chatroom", options=WorkflowOptions(consent=True))
        run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        record = self.analysis.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)
        report = workflow.report(run_id)
        self.assertEqual(report.repetition["separate_counts"]["near_duplicate_candidates"], 1)
        self.assertTrue(workflow.delete_run(run_id))
        self.assertTrue(jsonl_path.exists())

        # Active run deletion is refused.
        started = threading.Event()
        release = threading.Event()
        slow = SyntheticAnalyzer("slow.stage", result=AnalysisResult(output={}), started=started, release=release)
        slow_service = AnalysisService(AnalyzerRegistry((slow,)), self.root / "slow-del")
        self.addCleanup(slow_service.close)
        slow_wf = WorkflowService(adapter, slow_service)
        p2 = slow_wf.preview("g-media@chatroom", options=WorkflowOptions(consent=True))
        r2 = slow_wf.start(p2.preview_id, options=WorkflowOptions(consent=True))
        self.assertTrue(started.wait(2))
        try:
            with self.assertRaises(WorkflowError):
                slow_wf.delete_run(r2)
        finally:
            release.set()
        slow_service.wait(r2, timeout=5)
        self.assertTrue(slow_wf.delete_run(r2))

    def test_group_ordering_member_list_and_member_focus_workflow(self):
        groups = [
            GroupInfo("synthetic-source", "synthetic-account", "g-none-b", "Beta", 1, last_active_at=None),
            GroupInfo("synthetic-source", "synthetic-account", "g-old", "Alpha", 2, last_active_at=100),
            GroupInfo("synthetic-source", "synthetic-account", "g-new", "Zeta", 2, last_active_at=500),
            GroupInfo("synthetic-source", "synthetic-account", "g-none-a", "Aardvark", 1, last_active_at=None),
        ]
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-new",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-new",
            message_id="m-1",
            sender_pseudonym="u_other",
            sent_at=STAMP,
            kind="text",
            text="Quarterly architecture review starts tomorrow at ten.",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-new",
            message_id="m-2",
            sender_pseudonym="u_alice",
            sent_at=STAMP + timedelta(minutes=1),
            kind="text",
            text="Quarterly architecture review starts tomorrow at ten.",
        ))
        snap = builder.build()
        adapter = _FakeAdapter(groups, {"g-new": snap})
        workflow = WorkflowService(adapter, self.analysis)
        actions = WorkflowActions(workflow)

        ordered = workflow.list_groups()
        self.assertEqual(
            [item.group_id for item in ordered],
            ["g-new", "g-old", "g-none-a", "g-none-b"],
        )

        with self.assertRaises(ValueError):
            WorkflowOptions(consent=True, focus_senders=("system",))
        with self.assertRaises(ValueError):
            WorkflowOptions(consent=True, focus_senders=("",))

        members_res = actions.dispatch("chatlens_group_members", {"group_id": "g-new"})
        self.assertEqual(members_res["group_id"], "g-new")
        self.assertEqual(len(members_res["members"]), 2)

        preview = actions.dispatch(
            "chatlens_preview",
            {
                "group_id": "g-new",
                "options": {"consent": False, "focus_senders": ["u_alice"]},
            },
        )
        with self.assertRaises(WorkflowConsentRequired):
            actions.dispatch(
                "chatlens_start",
                {
                    "preview_id": preview["preview_id"],
                    "options": {"consent": True, "focus_senders": ["u_other"]},
                },
            )
        run_id = actions.dispatch(
            "chatlens_start",
            {
                "preview_id": preview["preview_id"],
                "options": {"consent": True, "focus_senders": ["u_alice"]},
            },
        )["run_id"]
        self.analysis.wait(run_id, timeout=10)

        report = actions.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(report["member_focus"]["selected_senders"], ["u_alice"])
        self.assertEqual(report["member_focus"]["summary"]["group_repeat_messages"], 1)

        re_focused = actions.dispatch(
            "chatlens_member_focus",
            {"run_id": run_id, "focus_senders": ["u_other", "u_alice"]},
        )
        self.assertEqual(re_focused["focus_senders"], ["u_other", "u_alice"])
        self.assertEqual(re_focused["member_focus"]["summary"]["internal_duplicate_messages"], 1)

        cleared = actions.dispatch(
            "chatlens_member_focus",
            {"run_id": run_id, "focus_senders": []},
        )
        self.assertIsNone(cleared["member_focus"])

    def test_report_reuses_cached_member_focus_without_snapshot_rebuild(self):
        groups = [GroupInfo("synthetic-source", "synthetic-account", "g-cache", "Cache", 2)]
        snap = make_snapshot("g-cache", missing=False)
        workflow = WorkflowService(_FakeAdapter(groups, {"g-cache": snap}), self.analysis)
        actions = WorkflowActions(workflow)
        preview = actions.dispatch(
            "chatlens_preview",
            {"group_id": "g-cache", "options": {"consent": False, "focus_senders": ["u_a"]}},
        )
        run_id = actions.dispatch(
            "chatlens_start",
            {
                "preview_id": preview["preview_id"],
                "options": {"consent": True, "focus_senders": ["u_a"]},
            },
        )["run_id"]
        self.analysis.wait(run_id, timeout=10)

        first = actions.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(first["member_focus"]["selected_senders"], ["u_a"])
        cache_path = self.analysis.run_workspace(run_id) / "member-focus-cache.json"
        cache_payload = json.loads(cache_path.read_text(encoding="utf-8"))
        self.assertEqual(cache_payload["snapshot_id"], snap.snapshot_id)
        self.assertEqual(cache_payload["focus_senders"], ["u_a"])

        class _NoRebuildAdapter(_FakeAdapter):
            def build_snapshot(self, group_id, time_range=None):
                raise AssertionError("cached member focus must not rebuild the snapshot")

        restarted_adapter = _NoRebuildAdapter(groups, {})
        restarted = WorkflowService(restarted_adapter, self.analysis)
        restarted_report = restarted.report(run_id)
        self.assertIsNotNone(restarted_report.member_focus)
        self.assertEqual(restarted_report.member_focus["selected_senders"], ["u_a"])
        self.assertNotIn(
            "member_focus_unavailable:snapshot_unavailable",
            restarted_report.limitations,
        )
        self.assertEqual(restarted_adapter.requests, [])

        updated = actions.dispatch(
            "chatlens_member_focus",
            {"run_id": run_id, "focus_senders": ["u_b"]},
        )
        self.assertEqual(updated["member_focus"]["selected_senders"], ["u_b"])
        updated_cache = json.loads(cache_path.read_text(encoding="utf-8"))
        self.assertEqual(updated_cache["focus_senders"], ["u_b"])
        restarted_again = WorkflowService(_NoRebuildAdapter(groups, {}), self.analysis)
        self.assertEqual(
            restarted_again.report(run_id).member_focus["selected_senders"],
            ["u_b"],
        )

        actions.dispatch("chatlens_member_focus", {"run_id": run_id, "focus_senders": []})
        self.assertFalse(cache_path.exists())

    def test_report_cache_reuses_composition_and_invalidates_on_quote_and_focus(self):
        preview = self.workflow.preview("g1")
        run_id = self.workflow.start(
            preview.preview_id,
            options=WorkflowOptions(consent=True),
        )
        self.analysis.wait(run_id, timeout=10)

        first = self.workflow.report(run_id)
        self.assertIs(self.workflow.report(run_id), first)

        self.workflow.save_quotes(run_id, ["m-1"])
        with_quotes = self.workflow.report(run_id)
        self.assertIsNot(first, with_quotes)
        self.assertEqual(len(with_quotes.selected_quotes), 1)
        self.assertIs(self.workflow.report(run_id), with_quotes)

        self.workflow.set_member_focus(run_id, ["u_a"])
        focused = self.workflow.report(run_id)
        self.assertIsNot(with_quotes, focused)
        self.assertIsNotNone(focused.member_focus)
        self.assertIs(self.workflow.report(run_id), focused)

    def test_member_focus_limitation_when_snapshot_rebuild_fails(self):
        groups = [GroupInfo("synthetic-source", "synthetic-account", "g-focus", "Focus", 2)]
        snap = make_snapshot("g-focus", missing=False)
        workflow = WorkflowService(_FakeAdapter(groups, {"g-focus": snap}), self.analysis)
        actions = WorkflowActions(workflow)
        preview = actions.dispatch(
            "chatlens_preview",
            {"group_id": "g-focus", "options": {"consent": False, "focus_senders": ["u_a"]}},
        )
        run_id = actions.dispatch(
            "chatlens_start",
            {
                "preview_id": preview["preview_id"],
                "options": {"consent": True, "focus_senders": ["u_a"]},
            },
        )["run_id"]
        self.analysis.wait(run_id, timeout=10)

        class _BrokenAdapter(_FakeAdapter):
            def build_snapshot(self, group_id, time_range=None):
                raise WorkflowError("archive changed")

        broken = WorkflowService(_BrokenAdapter(groups, {}), self.analysis)
        report = broken.report(run_id)
        self.assertIsNone(report.member_focus)
        self.assertIn("member_focus_unavailable:snapshot_unavailable", report.limitations)

    def test_non_terminal_report_is_not_cached_and_status_change_invalidates_cache(self):
        started = threading.Event()
        release = threading.Event()
        slow = SyntheticAnalyzer(
            "slow.stage",
            result=AnalysisResult(output={"ok": True}, evidence_ids=()),
            started=started,
            release=release,
        )
        service = AnalysisService(AnalyzerRegistry((slow,)), self.root / "slow-cache")
        self.addCleanup(service.close)
        workflow = WorkflowService(self.adapter, service)
        preview = workflow.preview("g1", options=WorkflowOptions(consent=True))
        run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.assertTrue(started.wait(2))
        try:
            running_report = workflow.report(run_id)
            self.assertEqual(running_report.run_status, "running")
            self.assertEqual(len(workflow._report_cache), 0)
        finally:
            release.set()
        record = service.wait(run_id, timeout=5)
        self.assertEqual(record.status, RunStatus.succeeded)
        finished_report = workflow.report(run_id)
        self.assertEqual(finished_report.run_status, "succeeded")
        self.assertEqual(len(workflow._report_cache), 1)
        self.assertIs(workflow.report(run_id), finished_report)

    def test_run_ai_requests_evicted_with_run_snapshots_and_cleared_on_close(self):
        workflow = WorkflowService(self.adapter, self.analysis, max_snapshot_cache=2)
        run_ids: list[str] = []
        for _ in range(3):
            preview = workflow.preview("g1", options=WorkflowOptions(consent=True))
            run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
            self.analysis.wait(run_id, timeout=10)
            run_ids.append(run_id)
        self.assertEqual(len(workflow._run_snapshots), 2)
        self.assertEqual(len(workflow._run_ai_requests), 2)
        self.assertNotIn(run_ids[0], workflow._run_ai_requests)
        self.assertIn(run_ids[1], workflow._run_ai_requests)
        self.assertIn(run_ids[2], workflow._run_ai_requests)
        workflow.close()
        self.assertEqual(workflow._run_ai_requests, {})

    def test_provider_budgets_isolated_per_run_and_jev_redacts_member_terms(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-jev-redact",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-jev-redact",
            message_id="m-1",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="text",
            text="Alice scheduled the quarterly release readiness review for Friday morning.",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-jev-redact",
            message_id="m-2",
            sender_pseudonym="u_b",
            sent_at=STAMP + timedelta(seconds=30),
            kind="text",
            text="Bob said Alice scheduled the quarterly release readiness review for Friday morning!",
        ))
        snapshot = builder.build()
        adapter = _FakeAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g-jev-redact", "Jev Group", 2)],
            {"g-jev-redact": snapshot},
        )
        seen_candidates: list[tuple[str, str]] = []

        def jev_responder(candidate, _questions):
            seen_candidates.append((candidate.older_text, candidate.newer_text))
            return {
                DecisionQuestion.same_event: 0.96,
                DecisionQuestion.equivalent_claims: 0.96,
                DecisionQuestion.new_material_claim: 0.04,
                DecisionQuestion.contradiction: 0.01,
                DecisionQuestion.same_meme_template: 0.02,
            }

        decision = MockDecisionProvider(
            responder=jev_responder,
            budget=DecisionBudget(max_calls=1),
        )
        generation = MockGenerationProvider(
            responder=lambda _req: {
                "topics": [{"label": "Release readiness", "evidence_ids": ["m-1"]}]
            },
            budget=GenerationBudget(max_calls=1, max_input_tokens=50_000, max_output_tokens=4000),
        )
        workflow = WorkflowService(
            adapter,
            self.analysis,
            decision_provider=decision,
            generation_provider=generation,
            redact_terms=("Alice", "Bob"),
            utc_offset_minutes=480,
        )
        options = WorkflowOptions(consent=True, ai_stages=("jev", "topics"))
        first_preview = workflow.preview("g-jev-redact", options=options)
        first_run = workflow.start(first_preview.preview_id, options=options)
        first_record = self.analysis.wait(first_run, timeout=10)
        self.assertEqual(first_record.status, RunStatus.succeeded)
        self.assertEqual(len(seen_candidates), 1)
        older_sent, newer_sent = seen_candidates[0]
        self.assertNotIn("Alice", older_sent)
        self.assertNotIn("Alice", newer_sent)
        self.assertNotIn("Bob", newer_sent)
        self.assertIn("[成员]", older_sent)
        self.assertIn("[成员]", newer_sent)

        # Second run on the same WorkflowService gets fresh per-run budgets and succeeds.
        second_preview = workflow.preview("g-jev-redact", options=options)
        second_run = workflow.start(second_preview.preview_id, options=options)
        second_record = self.analysis.wait(second_run, timeout=10)
        self.assertEqual(second_record.status, RunStatus.succeeded)

    def test_export_report_to_restricts_posix_file_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX permissions check")
        preview = self.workflow.preview("g1")
        run_id = self.workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.analysis.wait(run_id, timeout=10)
        export_dir = self.root / "exports-perms"
        res = self.workflow.export_report_to(run_id, export_dir, format="json")
        mode = stat.S_IMODE(Path(res["path"]).stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_report_cache_hit_skips_list_groups(self):
        class _CountingAdapter(_FakeAdapter):
            def __init__(self, groups, snapshots):
                super().__init__(groups, snapshots)
                self.list_groups_calls = 0

            def list_groups(self):
                self.list_groups_calls += 1
                return super().list_groups()

        snap = make_snapshot("g1", missing=False)
        adapter = _CountingAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g1", "Cached Group Name", 2)],
            {"g1": snap},
        )
        workflow = WorkflowService(adapter, self.analysis)
        preview = workflow.preview("g1")
        run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.analysis.wait(run_id, timeout=10)
        calls_before_report = adapter.list_groups_calls

        first = workflow.report(run_id)
        self.assertEqual(first.group_name, "Cached Group Name")
        self.assertEqual(adapter.list_groups_calls, calls_before_report + 1)

        second = workflow.report(run_id)
        third = workflow.report(run_id)
        self.assertIs(second, first)
        self.assertIs(third, first)
        self.assertEqual(adapter.list_groups_calls, calls_before_report + 1)

    def test_export_preview_caches_png_preview_and_honors_options(self):
        preview = self.workflow.preview("g1")
        run_id = self.workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.analysis.wait(run_id, timeout=10)
        actions = WorkflowActions(self.workflow)

        with mock.patch(
            "analytics.reporting.export.export_report_png",
            side_effect=AssertionError("PNG should not render when render_preview is False"),
        ):
            fast = actions.dispatch(
                "chatlens_export_preview",
                {
                    "run_id": run_id,
                    "format": "png",
                    "options": {
                        "include_canonical_urls": True,
                        "title": "Synthetic Title",
                        "redact_terms": ["alpha"],
                    },
                },
            )
        self.assertIsNone(fast["preview_data_url"])
        self.assertIn("canonical_urls_included", fast["warnings"])

        with mock.patch(
            "analytics.reporting.export.export_report_png",
            wraps=__import__("analytics.reporting.export", fromlist=["export_report_png"]).export_report_png,
        ) as spy_render:
            first = actions.dispatch(
                "chatlens_export_preview",
                {
                    "run_id": run_id,
                    "format": "png",
                    "render_preview": True,
                    "options": {"title": "Synthetic Title"},
                },
            )
            second = actions.dispatch(
                "chatlens_export_preview",
                {
                    "run_id": run_id,
                    "format": "png",
                    "render_preview": True,
                    "options": {"title": "Synthetic Title"},
                },
            )
            self.assertEqual(spy_render.call_count, 1)
            self.assertEqual(first["preview_data_url"], second["preview_data_url"])
            self.assertTrue(first["preview_data_url"].startswith("data:image/png;base64,"))

            # Mutating quotes invalidates the PNG preview cache.
            self.workflow.save_quotes(run_id, ["m-1"])
            third = actions.dispatch(
                "chatlens_export_preview",
                {
                    "run_id": run_id,
                    "format": "png",
                    "render_preview": True,
                    "options": {"title": "Synthetic Title"},
                },
            )
            self.assertEqual(spy_render.call_count, 2)
            self.assertTrue(third["preview_data_url"].startswith("data:image/png;base64,"))

    def test_media_preview_returns_thumbnail_and_fails_closed_without_leaking_paths(self):
        media_root = self.root / "approved-media"
        (media_root / "images").mkdir(parents=True)
        ok_path = media_root / "images" / "ok.png"
        Image.new("RGBA", (400, 200), color=(20, 120, 220, 180)).save(ok_path, format="PNG")
        corrupt_path = media_root / "images" / "corrupt.png"
        corrupt_path.write_bytes(b"not-a-valid-png")
        outside_path = self.root / "outside.png"
        Image.new("RGB", (64, 64), color=(255, 0, 0)).save(outside_path, format="PNG")

        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media",
            message_id="m-ok",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="image",
            text="",
            media_refs=(
                MediaRef(
                    media_id="thumb-skip",
                    kind="image",
                    relative_path="images/missing-thumb.png",
                    role=MediaRole.thumbnail,
                    status=MediaStatus.readable,
                ),
                MediaRef(
                    media_id="main-ok",
                    kind="image",
                    relative_path="images/ok.png",
                    role=MediaRole.main,
                    status=MediaStatus.readable,
                ),
            ),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media",
            message_id="m-fwd",
            sender_pseudonym="u_b",
            sent_at=STAMP + timedelta(seconds=5),
            kind="chatrecord",
            text="",
            forward_children=(
                ForwardChild(
                    child_id="m-fwd/f0",
                    sender_pseudonym="u_c",
                    sent_at=STAMP + timedelta(seconds=5),
                    kind="emoji",
                    text="",
                    media_refs=(
                        MediaRef(
                            media_id="fwd-ok",
                            kind="emoji",
                            relative_path="images/ok.png",
                            role=MediaRole.main,
                            status=MediaStatus.readable,
                        ),
                    ),
                ),
            ),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media",
            message_id="m-outside",
            sender_pseudonym="u_a",
            sent_at=STAMP + timedelta(seconds=10),
            kind="image",
            text="",
            media_refs=(
                MediaRef(
                    media_id="outside",
                    kind="image",
                    relative_path="../outside.png",
                    role=MediaRole.main,
                    status=MediaStatus.readable,
                ),
            ),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media",
            message_id="m-missing",
            sender_pseudonym="u_a",
            sent_at=STAMP + timedelta(seconds=15),
            kind="image",
            text="",
            media_refs=(
                MediaRef(
                    media_id="missing",
                    kind="image",
                    relative_path="images/absent.png",
                    role=MediaRole.main,
                    status=MediaStatus.readable,
                ),
            ),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media",
            message_id="m-corrupt",
            sender_pseudonym="u_a",
            sent_at=STAMP + timedelta(seconds=20),
            kind="image",
            text="",
            media_refs=(
                MediaRef(
                    media_id="corrupt",
                    kind="image",
                    relative_path="images/corrupt.png",
                    role=MediaRole.main,
                    status=MediaStatus.readable,
                ),
            ),
        ))
        snap = builder.build()

        class _MediaAdapter(_FakeAdapter):
            def __init__(self, groups, snapshots, root_path):
                super().__init__(groups, snapshots)
                self.approved_root = root_path

        media_adapter = _MediaAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g-media", "Media", 5)],
            {"g-media": snap},
            media_root,
        )
        workflow = WorkflowService(media_adapter, self.analysis)
        actions = WorkflowActions(workflow)
        preview = workflow.preview("g-media")
        run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.analysis.wait(run_id, timeout=10)

        res_ok = actions.dispatch("chatlens_media_preview", {"run_id": run_id, "evidence_id": "m-ok"})
        self.assertTrue(res_ok["available"])
        self.assertEqual(res_ok["mime"], "image/png")
        self.assertEqual(res_ok["width"], 256)
        self.assertEqual(res_ok["height"], 128)
        self.assertIsNone(res_ok["reason"])
        self.assertTrue(res_ok["data_url"].startswith("data:image/png;base64,"))
        self.assertNotIn(str(media_root), json.dumps(res_ok))
        raw_png = base64.b64decode(res_ok["data_url"].split(",", 1)[1])
        with Image.open(io.BytesIO(raw_png)) as thumb:
            self.assertEqual(thumb.size, (256, 128))

        res_fwd = actions.dispatch("chatlens_media_preview", {"run_id": run_id, "evidence_id": "m-fwd/f0"})
        self.assertTrue(res_fwd["available"])

        for bad_id in ("m-outside", "m-missing", "m-corrupt", "unknown-eid"):
            res_bad = actions.dispatch("chatlens_media_preview", {"run_id": run_id, "evidence_id": bad_id})
            self.assertFalse(res_bad["available"])
            self.assertIsNone(res_bad["data_url"])
            self.assertEqual(res_bad["reason"], "media_unavailable")
            serialized = json.dumps(res_bad)
            self.assertNotIn(str(media_root), serialized)
            self.assertNotIn(str(outside_path), serialized)

        no_root_workflow = WorkflowService(
            _FakeAdapter(
                [GroupInfo("synthetic-source", "synthetic-account", "g-media", "Media", 5)],
                {"g-media": snap},
            ),
            self.analysis,
        )
        no_root_res = no_root_workflow.media_preview(run_id, "m-ok")
        self.assertFalse(no_root_res["available"])
        self.assertEqual(no_root_res["reason"], "media_root_unavailable")

    def test_embedding_stage_opt_in_consent_override_and_offline_default(self):
        posted_inputs: list[list[str]] = []

        class _EmbHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                texts = list(payload.get("input") or [])
                posted_inputs.append(texts)
                data = [
                    {"index": idx, "embedding": [1.0, float(idx + 1)]}
                    for idx in range(len(texts))
                ]
                body = json.dumps({"data": data}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))
        endpoint = f"http://127.0.0.1:{server.server_port}/v1/embeddings"

        snap = make_snapshot(
            "g-emb",
            missing=False,
            text="This message mentions secretword and is long enough for retrieval.",
        )
        adapter = _FakeAdapter(
            [GroupInfo("synthetic-source", "synthetic-account", "g-emb", "EmbGroup", 4)],
            {"g-emb": snap},
        )
        emb_provider = OpenAICompatibleEmbeddingProvider(
            endpoint,
            "text-embedding-3-small",
            enabled=True,
        )
        workflow = WorkflowService(
            adapter,
            self.analysis,
            embedding_provider=emb_provider,
            redact_terms=("secretword",),
        )

        # Default offline run (without "embedding" in ai_stages) never calls the remote endpoint.
        offline_preview = workflow.preview("g-emb")
        self.assertIn("embedding", offline_preview.consent.available_ai_stages)
        self.assertFalse(offline_preview.consent.network_required)
        self.assertEqual(offline_preview.consent.destination, "local_device")
        self.assertEqual(offline_preview.consent.providers, ())
        offline_run = workflow.start(
            offline_preview.preview_id,
            options=WorkflowOptions(consent=True),
        )
        offline_record = self.analysis.wait(offline_run, timeout=5)
        self.assertEqual(offline_record.status, RunStatus.succeeded)
        self.assertEqual(posted_inputs, [])

        # Opt-in embedding preview & run uses OpenAICompatibleEmbeddingProvider with redaction.
        opt_in_opts = WorkflowOptions(consent=True, ai_stages=("embedding",))
        emb_preview = workflow.preview("g-emb", options=opt_in_opts)
        self.assertTrue(emb_preview.consent.network_required)
        self.assertEqual(emb_preview.consent.providers, ("openai-compatible:text-embedding-3-small",))
        self.assertIn(f"127.0.0.1:{server.server_port}", emb_preview.consent.destination)
        self.assertIn("redacted_text_snippets", emb_preview.consent.data_categories)
        self.assertEqual(emb_preview.consent.estimated_calls, 1)
        self.assertGreater(emb_preview.consent.estimated_input_tokens, 0)

        emb_run = workflow.start(emb_preview.preview_id, options=opt_in_opts)
        emb_record = self.analysis.wait(emb_run, timeout=5)
        self.assertEqual(emb_record.status, RunStatus.succeeded)
        self.assertTrue(posted_inputs)
        flattened = "\n".join(text for batch in posted_inputs for text in batch)
        self.assertNotIn("secretword", flattened)
        emb_stage = next(
            stage for stage in emb_record.stages if stage.analyzer_id == "text.embedding.retrieval"
        )
        self.assertEqual(emb_stage.output["config"]["embedding"]["model_id"], "text-embedding-3-small")


if __name__ == "__main__":
    unittest.main()
