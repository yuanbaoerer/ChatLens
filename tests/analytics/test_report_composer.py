"""Synthetic tests for CL-12 report composition, denominators and evidence drill-down."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from analytics.analysis_service import AnalysisService
from analytics.analysis_store import RunStatus
from analytics.analyzer import AnalysisContext, AnalysisResult, AnalyzerRegistry, default_registry
from analytics.analyzers.ai_stages import (
    SemanticDecisionAnalyzer,
    SummaryAnalyzer,
    TopicAnalyzer,
)
from analytics.models import (
    ForwardChild,
    LinkMeta,
    LocalEvidenceLocator,
    MediaQuality,
    MediaRef,
    MediaRole,
    MediaStatus,
    Message,
    QuoteRef,
)
from analytics.providers.decision import DecisionQuestion, MockDecisionProvider
from analytics.providers.generation import MockGenerationProvider
from analytics.reporting.report import REPORT_VERSION, ReportComposer, lookup_evidence
from analytics.snapshot import SnapshotBuilder
from tests.analytics.analysis_fakes import SyntheticAnalyzer

STAMP = datetime(2026, 2, 1, 10, 0, 0, tzinfo=timezone.utc)


def _between(text: str, tag: str) -> Any:
    start_marker = f"<{tag}>\n"
    end_marker = f"\n</{tag}>"
    return json.loads(text.split(start_marker, 1)[1].split(end_marker, 1)[0])


def _summary_responder(request):
    stage = request.metadata.get("stage")
    user_text = request.messages[1].content
    if stage == "chunk":
        items = _between(user_text, "chat_data")
        evidence_id = items[0]["evidence_id"]
        return {
            "summary": "Members shared repeated updates and links.",
            "evidence_ids": [evidence_id],
        }
    if stage == "facts":
        facts_raw = user_text.split("DETERMINISTIC FACTS (canonical ground truth):\n", 1)[1].split("\n\nCHUNK SUMMARIES", 1)[0]
        facts = json.loads(facts_raw)
        chunks = _between(user_text, "chunk_summaries")
        evidence_id = chunks[0]["evidence_ids"][0]
        fact_id = facts[0]["id"]
        return {
            "objective": "Group discussed release plans and repeated links.",
            "topics": [{"label": "Release plan", "evidence_ids": [evidence_id]}],
            "claims": [{"text": "Group exchanged repeated messages.", "fact_ids": [fact_id], "evidence_ids": [evidence_id]}],
        }
    return {"roast": "Another day of broadcasting the exact same announcement."}


def _topic_responder(request):
    items = _between(request.messages[1].content, "chat_data")
    return {
        "topics": [{"label": "Release coordination", "evidence_ids": [items[0]["evidence_id"]]}]
    }


class ReportComposerTests(unittest.TestCase):
    def _build_rich_snapshot(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            timezone_name="Asia/Shanghai",
        )
        h_same = "a" * 64
        h_template = "b" * 64
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-text-1",
            sender_pseudonym="u_alice",
            sent_at=STAMP,
            kind="text",
            text="Quarterly architecture review starts tomorrow at ten in room A.",
            local_evidence=LocalEvidenceLocator("sqlite", "message_0.db", shard=0, local_id=1, server_id="s-1"),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-text-2",
            sender_pseudonym="u_bob",
            sent_at=STAMP + timedelta(minutes=1),
            kind="text",
            text="Quarterly architecture review starts tomorrow at ten in room A.",
            reply_to=QuoteRef("m-text-1", "u_alice", "text", "Quarterly architecture review"),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-short-1",
            sender_pseudonym="u_alice",
            sent_at=STAMP + timedelta(minutes=2),
            kind="text",
            text="收到",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-short-2",
            sender_pseudonym="u_bob",
            sent_at=STAMP + timedelta(minutes=3),
            kind="text",
            text="收到",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-link-1",
            sender_pseudonym="u_alice",
            sent_at=STAMP + timedelta(minutes=4),
            kind="link",
            text="https://example.com/post?utm_source=chat",
            link_meta=LinkMeta(url="https://example.com/post?utm_source=chat", title="Guide"),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-link-2",
            sender_pseudonym="u_carol",
            sent_at=STAMP + timedelta(minutes=5),
            kind="link",
            text="https://example.com/post?fbclid=xyz",
            link_meta=LinkMeta(url="https://example.com/post?fbclid=xyz", title="Guide Copy"),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-img-1",
            sender_pseudonym="u_alice",
            sent_at=STAMP + timedelta(minutes=6),
            kind="image",
            text="",
            media_refs=(MediaRef(
                media_id="med-1",
                kind="image",
                relative_path="assets/meme1.png",
                content_hash=h_same,
                role=MediaRole.main,
                quality=MediaQuality.original,
                status=MediaStatus.readable,
            ),),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-img-2",
            sender_pseudonym="u_bob",
            sent_at=STAMP + timedelta(minutes=7),
            kind="image",
            text="",
            media_refs=(MediaRef(
                media_id="med-2",
                kind="image",
                relative_path="assets/meme1_copy.png",
                content_hash=h_same,
                role=MediaRole.main,
                quality=MediaQuality.original,
                status=MediaStatus.readable,
            ),),
        ))
        # Same meme template with different captions must NOT be counted as confirmed duplicate.
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-tpl-1",
            sender_pseudonym="u_alice",
            sent_at=STAMP + timedelta(minutes=8),
            kind="image",
            text="Monday mood",
            media_refs=(MediaRef(
                media_id="med-3",
                kind="image",
                relative_path="assets/tpl.png",
                content_hash=h_template,
                role=MediaRole.main,
                quality=MediaQuality.original,
                status=MediaStatus.readable,
            ),),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-tpl-2",
            sender_pseudonym="u_bob",
            sent_at=STAMP + timedelta(minutes=9),
            kind="image",
            text="Friday mood",
            media_refs=(MediaRef(
                media_id="med-4",
                kind="image",
                relative_path="assets/tpl2.png",
                content_hash=h_template,
                role=MediaRole.main,
                quality=MediaQuality.original,
                status=MediaStatus.readable,
            ),),
        ))
        # Semantic paraphrase + same-event update
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-sem-1",
            sender_pseudonym="u_alice",
            sent_at=STAMP + timedelta(minutes=10),
            kind="text",
            text="Deployment schedule confirmed for Friday afternoon release window.",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-sem-2",
            sender_pseudonym="u_bob",
            sent_at=STAMP + timedelta(minutes=11),
            kind="text",
            text="Deployment schedule confirmed for Friday afternoon release window today.",
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-rich",
            message_id="m-sem-3",
            sender_pseudonym="u_carol",
            sent_at=STAMP + timedelta(minutes=12),
            kind="text",
            text="Deployment schedule confirmed for Friday afternoon release window delayed to Saturday.",
            forward_children=(ForwardChild(
                child_id="m-sem-3/f0",
                sender_pseudonym="u_dave",
                sent_at=STAMP + timedelta(minutes=12),
                kind="text",
                text="Forward update note",
            ),),
        ))
        return builder.build()

    def test_full_report_composition_denominators_and_evidence(self):
        snapshot = self._build_rich_snapshot()
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        if True:
            def decide(candidate, _questions):
                if "delayed" in candidate.newer_text or "delayed" in candidate.older_text:
                    return {
                        DecisionQuestion.same_event: 0.95,
                        DecisionQuestion.equivalent_claims: 0.40,
                        DecisionQuestion.new_material_claim: 0.92,
                        DecisionQuestion.contradiction: 0.05,
                        DecisionQuestion.same_meme_template: 0.02,
                    }
                return {
                    DecisionQuestion.same_event: 0.95,
                    DecisionQuestion.equivalent_claims: 0.96,
                    DecisionQuestion.new_material_claim: 0.04,
                    DecisionQuestion.contradiction: 0.02,
                    DecisionQuestion.same_meme_template: 0.02,
                }

            decision_provider = MockDecisionProvider(responder=decide)
            generation_provider = MockGenerationProvider(responder=_summary_responder)
            topic_provider = MockGenerationProvider(responder=_topic_responder)

            service = AnalysisService(default_registry(), Path(tmp) / "ws")
            self.addCleanup(service.close)
            run_id = service.submit(
                snapshot,
                AnalysisContext(config_version="cl-12-test"),
                extra_analyzers=(
                    SemanticDecisionAnalyzer(decision_provider),
                    SummaryAnalyzer(generation_provider),
                    TopicAnalyzer(topic_provider),
                ),
            )
            record = service.wait(run_id, timeout=10)
            self.assertEqual(record.status, RunStatus.succeeded)

            report = ReportComposer().compose(record, snapshot=snapshot, group_name="Engineering")
            self.assertEqual(report.report_version, REPORT_VERSION)
            self.assertEqual(report.group_name, "Engineering")
            self.assertEqual(report.sections["jev"].status, "available")
            self.assertEqual(report.sections["objective_roast"].status, "available")
            self.assertEqual(report.sections["topics"].status, "available")
            self.assertTrue(report.narrative["quotes"])
            self.assertIn(
                report.narrative["quotes"][0]["text"],
                next(
                    message.text
                    for message in snapshot.messages
                    if message.message_id == report.narrative["quotes"][0]["evidence_id"]
                ),
            )

            rep = report.repetition
            # Confirmed top-level dupes: m-text-2, m-link-2, m-img-2, m-sem-2 = 4.
            # Template (m-tpl-2), short phrase (m-short-2), and update (m-sem-3) are excluded.
            self.assertEqual(rep["overall"]["confirmed_duplicate_messages"], 4)
            self.assertEqual(rep["overall"]["eligible_messages"], 13)
            self.assertEqual(rep["overall"]["analyzed_messages"], 13)
            self.assertAlmostEqual(rep["overall"]["duplicate_rate"], 4 / 13)

            self.assertEqual(rep["separate_counts"]["short_phrase_duplicate_occurrences"], 1)
            self.assertEqual(rep["separate_counts"]["meme_template_clusters"], 1)
            self.assertEqual(rep["separate_counts"]["same_event_update_count"], 2)
            self.assertEqual(rep["by_type"]["media"]["confirmed_duplicate_occurrences"], 1)
            self.assertEqual(rep["by_type"]["text"]["confirmed_duplicate_occurrences"], 1)
            self.assertEqual(rep["by_type"]["link"]["confirmed_duplicate_occurrences"], 1)
            self.assertEqual(rep["by_type"]["semantic"]["confirmed_duplicate_occurrences"], 1)

            # High-frequency memes include both exact_duplicate and same_meme_template with reuse_frequency=2
            self.assertEqual(len(report.memes), 2)
            self.assertEqual(report.memes[0]["reuse_frequency"], 2)
            self.assertIsNotNone(report.memes[0]["thumbnail_relative_path"])

            # Evidence drill-down: top-level, forward child, missing, and redaction
            records = lookup_evidence(
                snapshot,
                ["m-text-2", "m-sem-3/f0", "missing-id"],
                context_window=1,
                redact=False,
            )
            self.assertTrue(records[0].found)
            self.assertEqual(records[0].record_type, "message")
            self.assertEqual(len(records[0].context_before), 1)
            self.assertEqual(records[0].context_before[0]["evidence_id"], "m-text-1")
            self.assertTrue(records[1].found)
            self.assertEqual(records[1].record_type, "forward_child")
            self.assertEqual(records[1].parent_message_id, "m-sem-3")
            self.assertFalse(records[2].found)

            redacted = lookup_evidence(snapshot, ["m-text-1", "m-link-1", "m-img-1"], redact=True)
            self.assertIsNone(redacted[0].local_locator)
            self.assertEqual(redacted[1].link_meta["url"], "[链接]")
            self.assertIsNone(redacted[2].media_refs[0]["relative_path"])

    def test_zero_denominators_and_partial_failures(self):
        empty_snapshot = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-empty",
            timezone_name="Asia/Shanghai",
        ).build()

        class FailingAnalyzer(SyntheticAnalyzer):
            def run(self, snapshot, context, cancellation, progress):
                raise RuntimeError("boom")

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        if True:
            service = AnalysisService(default_registry(), Path(tmp) / "ws")
            self.addCleanup(service.close)
            failing = FailingAnalyzer(
                "narrative.summary",
                result=AnalysisResult(),
            )
            run_id = service.submit(empty_snapshot, extra_analyzers=(failing,))
            record = service.wait(run_id, timeout=10)
            self.assertEqual(record.status, RunStatus.partial)

            report = ReportComposer().compose(
                record,
                snapshot=empty_snapshot,
                disabled_ai_stages=("jev", "topics"),
            )
            self.assertEqual(report.coverage["status"], "empty")
            self.assertIsNone(report.coverage["media_coverage_ratio"])
            self.assertIsNone(report.repetition["overall"]["duplicate_rate"])
            self.assertIsNone(report.repetition["by_type"]["media"]["duplicate_rate"])
            self.assertIsNone(report.repetition["by_type"]["text"]["duplicate_rate"])
            self.assertEqual(report.sections["objective_roast"].status, "failed")
            self.assertEqual(report.sections["objective_roast"].error_type, "RuntimeError")
            self.assertEqual(report.sections["jev"].status, "disabled")
            self.assertEqual(report.sections["topics"].status, "disabled")

            no_snap_report = ReportComposer().compose(record, snapshot=None)
            self.assertIsNone(no_snap_report.repetition["overall"]["duplicate_rate"])
            self.assertIn("overall_rate_requires_snapshot", no_snap_report.diagnostics)

    def test_forward_bundle_repeaters_and_banter_seeding(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-forwards",
            timezone_name="Asia/Shanghai",
        )
        for idx, (sender, offset) in enumerate((("u_alice", 0), ("u_bob", 5)), start=1):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-forwards",
                message_id=f"fwd-{idx}",
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(minutes=offset),
                kind="chatrecord",
                text=f"Thread {idx}",
                forward_children=(ForwardChild(
                    child_id=f"fwd-{idx}/f0",
                    sender_pseudonym="u_origin",
                    sent_at=STAMP,
                    kind="text",
                    text="Important forwarded schedule item inside bundle.",
                ),),
            ))
        snapshot = builder.build()

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = AnalysisService(default_registry(), Path(tmp) / "ws")
        self.addCleanup(service.close)
        provider = MockGenerationProvider(responder=_summary_responder)
        run_id = service.submit(
            snapshot,
            extra_analyzers=(SummaryAnalyzer(provider),),
        )
        record = service.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)

        report = ReportComposer().compose(record, snapshot=snapshot)
        self.assertEqual(report.repetition["by_type"]["forward"]["confirmed_duplicate_occurrences"], 1)
        self.assertEqual(len(report.duplicate_clusters["forwards"]), 1)
        self.assertEqual(len(report.duplicate_clusters["text"]), 0)
        self.assertEqual(len(report.repeaters), 1)
        self.assertEqual(report.repeaters[0]["sender_pseudonym"], "u_bob")
        self.assertEqual(report.repeaters[0]["by_kind"]["forward"], 1)
        self.assertEqual(report.banter["active_key"], "group:playful")
        self.assertIn("group:playful", report.banter["entries"])


if __name__ == "__main__":
    unittest.main()
