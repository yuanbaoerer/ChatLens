"""Synthetic tests for CL-12 report composition, denominators and evidence drill-down."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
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
from analytics.reporting.member_focus import compute_member_focus
from analytics.reporting.report import (
    REPORT_VERSION,
    ReportComposer,
    _build_media_path_index,
    _representative_media_path,
    lookup_evidence,
)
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

            diagnostic = "partial_chunk_failures:1/2"
            for analyzer_id, affected, unaffected in (
                ("narrative.summary", "objective_roast", "topics"),
                ("narrative.topics", "topics", "objective_roast"),
            ):
                with self.subTest(analyzer_id=analyzer_id):
                    partial_record = replace(record, stages=tuple(
                        replace(stage, diagnostics=(*stage.diagnostics, diagnostic))
                        if stage.analyzer_id == analyzer_id else stage
                        for stage in record.stages
                    ))
                    partial_report = ReportComposer().compose(partial_record, snapshot=snapshot)
                    self.assertEqual(partial_report.run_status, RunStatus.succeeded.value)
                    self.assertEqual(partial_report.sections[affected].status, "partial")
                    self.assertEqual(partial_report.sections[affected].reason, "partial_coverage")
                    self.assertIn(diagnostic, partial_report.sections[affected].diagnostics)
                    self.assertEqual(partial_report.sections[unaffected].status, "available")
                    self.assertEqual(partial_report.narrative, report.narrative)
                    self.assertEqual(partial_report.topics, report.topics)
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

    def test_member_focus_group_context_overlap_and_short_phrases(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-focus",
            timezone_name="Asia/Shanghai",
        )
        # Cluster 1: other -> bob -> bob (bob repeats unselected other, then self-repeats)
        for idx, (sender, offset) in enumerate((("u_other", 0), ("u_bob", 1), ("u_bob", 2)), start=1):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-focus",
                message_id=f"c1-{idx}",
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(minutes=offset),
                kind="text",
                text="Weekly release sync moves to Friday afternoon at three.",
            ))
        # Cluster 2: alice -> bob (cross-member shared meme within selected)
        meme_hash = "d" * 64
        for idx, (sender, offset) in enumerate((("u_alice", 10), ("u_bob", 11)), start=1):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-focus",
                message_id=f"c2-{idx}",
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(minutes=offset),
                kind="image",
                text="",
                media_refs=(MediaRef(
                    media_id=f"mf-{idx}",
                    kind="image",
                    content_hash=meme_hash,
                    role=MediaRole.main,
                    quality=MediaQuality.original,
                    status=MediaStatus.readable,
                ),),
            ))
        # Short phrase cluster: other -> alice -> bob (kept separate from main duplicate_rate)
        for idx, (sender, offset) in enumerate((("u_other", 20), ("u_alice", 21), ("u_bob", 22)), start=1):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-focus",
                message_id=f"s1-{idx}",
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(minutes=offset),
                kind="text",
                text="收到",
            ))
        snapshot = builder.build()

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = AnalysisService(default_registry(), Path(tmp) / "ws")
        self.addCleanup(service.close)
        run_id = service.submit(snapshot)
        record = service.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)

        report = ReportComposer().compose(
            record,
            snapshot=snapshot,
            focus_senders=("u_alice", "u_bob"),
        )
        focus = report.member_focus
        self.assertIsNotNone(focus)
        summary = focus["summary"]
        self.assertEqual(summary["selected_member_count"], 2)
        self.assertEqual(summary["selected_top_level_messages"], 6)
        self.assertEqual(summary["selected_analyzed_messages"], 6)
        # c1-2 (bob after other), c1-3 (bob after other, bob), c2-2 (bob after alice) => 3 group repeats
        self.assertEqual(summary["group_repeat_messages"], 3)
        self.assertAlmostEqual(summary["group_duplicate_rate"], 3 / 6)
        self.assertEqual(summary["repeated_others_messages"], 1)
        self.assertEqual(summary["repeated_within_selected_messages"], 2)
        # Internal within-selected clusters: c1 (bob, bob -> 1 internal dupe) + c2 (alice, bob -> 1 internal dupe) => 2
        self.assertEqual(summary["internal_duplicate_messages"], 2)
        self.assertEqual(summary["shared_clusters"], 2)
        self.assertEqual(summary["cross_member_shared_clusters"], 1)
        self.assertEqual(summary["short_phrase_repeats"], 2)
        self.assertEqual(report.report_version, "cl-12-v2")
        payload = report.to_dict()
        self.assertEqual(payload["report_version"], "cl-12-v2")
        self.assertFalse(payload["member_focus"]["summary"]["clusters_truncated"])

        by_member = {item["sender_pseudonym"]: item for item in focus["members"]}
        self.assertEqual(by_member["u_bob"]["group_repeat_count"], 3)
        self.assertEqual(by_member["u_bob"]["self_repeat_count"], 1)
        self.assertEqual(by_member["u_bob"]["with_selected_repeat_count"], 1)
        self.assertEqual(by_member["u_bob"]["against_others_repeat_count"], 1)
        self.assertEqual(by_member["u_bob"]["by_kind"]["text"], 2)
        self.assertEqual(by_member["u_bob"]["by_kind"]["media"], 1)
        self.assertEqual(by_member["u_bob"]["short_phrase_repeats"], 1)
        self.assertEqual(by_member["u_alice"]["group_repeat_count"], 0)
        self.assertEqual(by_member["u_alice"]["short_phrase_repeats"], 1)

        pair, = focus["pairwise_overlap"]
        self.assertEqual((pair["left_sender"], pair["right_sender"]), ("u_alice", "u_bob"))
        self.assertEqual(pair["shared_clusters"], 1)
        self.assertEqual(pair["shared_occurrences"], 2)
        self.assertEqual(pair["by_kind"]["media"], 1)
        self.assertEqual(focus["clusters"][0]["scope"], "within_selected")

        # Single-member focus on u_bob still captures full-group context (repeating u_other).
        single_report = ReportComposer().compose(record, snapshot=snapshot, focus_senders=("u_bob",))
        single_summary = single_report.member_focus["summary"]
        self.assertEqual(single_summary["group_repeat_messages"], 3)
        self.assertEqual(single_summary["repeated_others_messages"], 2)
        self.assertEqual(single_summary["repeated_within_selected_messages"], 1)
        self.assertEqual(single_summary["internal_duplicate_messages"], 1)
        self.assertEqual(single_report.member_focus["pairwise_overlap"], [])

    def test_member_focus_rolls_forwarded_child_duplicates_up_to_owner(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-forward-focus",
            timezone_name="Asia/Shanghai",
        )
        duplicate_text = "Forwarded release checklist stays unchanged across every copy."
        unique_first = "Only in the first forwarded bundle."
        unique_second = "Only in the second forwarded bundle."

        def add_forward(message_id: str, sender: str, offset: int, texts: list[str]) -> None:
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-forward-focus",
                message_id=message_id,
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(minutes=offset),
                kind="chatrecord",
                text="Thread",
                forward_children=tuple(
                    ForwardChild(
                        child_id=f"{message_id}/f{index}",
                        sender_pseudonym="u_original_author",
                        sent_at=STAMP + timedelta(minutes=offset),
                        kind="text",
                        text=text,
                    )
                    for index, text in enumerate(texts)
                ),
            ))

        # The first bundle repeats the same child text twice internally; the
        # second bundle repeats it once. Repetition must be counted per bundle,
        # not per child evidence ID.
        add_forward("fwd-a", "u_a", 0, [duplicate_text, duplicate_text, unique_first])
        add_forward("fwd-b", "u_b", 1, [duplicate_text, unique_second])
        snapshot = builder.build()

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = AnalysisService(default_registry(), Path(tmp) / "ws")
        self.addCleanup(service.close)
        run_id = service.submit(snapshot)
        record = service.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)

        report = ReportComposer().compose(
            record,
            snapshot=snapshot,
            focus_senders=("u_a", "u_b"),
        )
        focus = report.member_focus
        self.assertIsNotNone(focus)
        summary = focus["summary"]
        self.assertEqual(summary["selected_analyzed_messages"], 2)
        self.assertEqual(summary["group_repeat_messages"], 1)
        self.assertAlmostEqual(summary["group_duplicate_rate"], 0.5)
        self.assertEqual(summary["repeated_within_selected_messages"], 1)
        self.assertEqual(summary["repeated_others_messages"], 0)
        self.assertEqual(summary["shared_clusters"], 1)
        self.assertEqual(summary["internal_duplicate_messages"], 1)
        self.assertEqual(summary["by_kind"]["text"], 1)

        by_member = {item["sender_pseudonym"]: item for item in focus["members"]}
        self.assertEqual(by_member["u_a"]["group_repeat_count"], 0)
        self.assertEqual(by_member["u_b"]["group_repeat_count"], 1)
        self.assertEqual(by_member["u_b"]["analyzed_messages"], 1)
        self.assertEqual(by_member["u_b"]["with_selected_repeat_count"], 1)
        self.assertEqual(by_member["u_b"]["against_others_repeat_count"], 0)
        self.assertIn("fwd-b/f0", by_member["u_b"]["sample_evidence_ids"])

        pair, = focus["pairwise_overlap"]
        self.assertEqual((pair["left_sender"], pair["right_sender"]), ("u_a", "u_b"))
        self.assertEqual(pair["shared_clusters"], 1)
        self.assertEqual(pair["shared_occurrences"], 2)
        self.assertIn("fwd-a/f0", pair["sample_evidence_ids"])
        self.assertIn("fwd-b/f0", pair["sample_evidence_ids"])

        cluster = focus["clusters"][0]
        self.assertEqual(cluster["occurrence_count"], 3)
        self.assertEqual(cluster["selected_occurrence_count"], 2)
        self.assertEqual(cluster["selected_repeat_count"], 1)
        self.assertEqual(cluster["selected_senders"], ["u_a", "u_b"])
        self.assertEqual(cluster["unique_sender_count"], 2)
        self.assertIn("fwd-b/f0", cluster["sample_evidence_ids"])

    def test_member_focus_maps_nested_forward_child_evidence(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-nested-focus",
            timezone_name="Asia/Shanghai",
        )

        def add_nested_forward(message_id: str, sender: str, offset: int, nested_id: str) -> None:
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-nested-focus",
                message_id=message_id,
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(minutes=offset),
                kind="chatrecord",
                text="Thread",
                forward_children=(
                    ForwardChild(
                        child_id=f"{message_id}/outer",
                        sender_pseudonym="u_original_author",
                        sent_at=STAMP + timedelta(minutes=offset),
                        kind="chatrecord",
                        text="",
                        forward_children=(
                            ForwardChild(
                                child_id=nested_id,
                                sender_pseudonym="u_original_author",
                                sent_at=STAMP + timedelta(minutes=offset),
                                kind="text",
                                text="Nested forwarded duplicate text.",
                            ),
                        ),
                    ),
                ),
            ))

        add_nested_forward("nested-a", "u_a", 0, "nested-a/outer/inner")
        add_nested_forward("nested-b", "u_b", 1, "nested-b/outer/inner")
        snapshot = builder.build()
        cluster = {
            "cluster_id": "nested-cluster",
            "representative_evidence_id": "nested-a/outer/inner",
            "member_evidence_ids": ["nested-a/outer/inner", "nested-b/outer/inner"],
            "occurrence_count": 2,
            "unique_sender_count": 1,
            "first_seen": None,
            "last_seen": None,
        }

        focus = compute_member_focus(
            snapshot,
            duplicate_clusters={"text": (cluster,)},
            short_phrase_clusters=(),
            focus_senders=("u_a", "u_b"),
            eligible_top_ids=set(),
            analyzed_top_ids=set(),
        )
        summary = focus["summary"]
        self.assertEqual(summary["selected_analyzed_messages"], 2)
        self.assertEqual(summary["group_repeat_messages"], 1)
        self.assertEqual(summary["shared_clusters"], 1)

        by_member = {item["sender_pseudonym"]: item for item in focus["members"]}
        self.assertEqual(by_member["u_a"]["group_repeat_count"], 0)
        self.assertEqual(by_member["u_b"]["group_repeat_count"], 1)
        self.assertIn("nested-b/outer/inner", by_member["u_b"]["sample_evidence_ids"])
        self.assertEqual(focus["clusters"][0]["unique_sender_count"], 2)

    def test_member_focus_reports_cluster_truncation(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-cluster-limit",
            timezone_name="Asia/Shanghai",
        )
        for index, sender in enumerate(("u_a", "u_b")):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-cluster-limit",
                message_id=f"cluster-limit-{index}",
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(seconds=index),
                kind="text",
                text=f"cluster limit message {index}",
            ))
        snapshot = builder.build()
        clusters = tuple(
            {
                "cluster_id": f"limit-cluster-{index:02d}",
                "representative_evidence_id": "cluster-limit-0",
                "member_evidence_ids": ["cluster-limit-0", "cluster-limit-1"],
                "occurrence_count": 2,
                "unique_sender_count": 2,
                "first_seen": None,
                "last_seen": None,
            }
            for index in range(21)
        )

        focus = compute_member_focus(
            snapshot,
            duplicate_clusters={"text": clusters},
            short_phrase_clusters=(),
            focus_senders=("u_a", "u_b"),
            eligible_top_ids=set(),
            analyzed_top_ids=set(),
        )
        self.assertTrue(focus["summary"]["clusters_truncated"])
        self.assertEqual(len(focus["clusters"]), 20)

    def test_member_focus_reports_pairwise_limits(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-pairwise",
            timezone_name="Asia/Shanghai",
        )
        senders = [f"u_member_{idx}" for idx in range(11)]
        for idx, sender in enumerate(senders):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-pairwise",
                message_id=f"p-{idx}",
                sender_pseudonym=sender,
                sent_at=STAMP + timedelta(seconds=idx),
                kind="text",
                text="same pairwise text",
            ))
        snapshot = builder.build()

        skipped = compute_member_focus(
            snapshot,
            duplicate_clusters={},
            short_phrase_clusters=(),
            focus_senders=tuple(senders),
            eligible_top_ids=set(),
            analyzed_top_ids=set(),
        )
        self.assertTrue(skipped["summary"]["pairwise_skipped"])
        self.assertFalse(skipped["summary"]["pairwise_truncated"])
        self.assertEqual(skipped["pairwise_overlap"], [])

        cluster = {
            "cluster_id": "pairwise-cluster",
            "representative_evidence_id": "p-0",
            "member_evidence_ids": [f"p-{idx}" for idx in range(9)],
            "occurrence_count": 9,
            "unique_sender_count": 9,
            "first_seen": None,
            "last_seen": None,
        }
        truncated = compute_member_focus(
            snapshot,
            duplicate_clusters={"text": (cluster,)},
            short_phrase_clusters=(),
            focus_senders=tuple(senders[:9]),
            eligible_top_ids=set(),
            analyzed_top_ids=set(),
        )
        self.assertFalse(truncated["summary"]["pairwise_skipped"])
        self.assertTrue(truncated["summary"]["pairwise_truncated"])
        self.assertEqual(len(truncated["pairwise_overlap"]), 30)

    def test_media_path_index_maps_top_level_and_nested_forward_children(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media-index",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media-index",
            message_id="m-top-img",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="image",
            text="",
            media_refs=(
                MediaRef(
                    media_id="m-top-thumb",
                    kind="image",
                    relative_path="thumbs/top.jpg",
                    role=MediaRole.thumbnail,
                    quality=MediaQuality.thumbnail,
                    status=MediaStatus.readable,
                ),
                MediaRef(
                    media_id="m-top-main",
                    kind="image",
                    relative_path="media/top.png",
                    role=MediaRole.main,
                    quality=MediaQuality.original,
                    status=MediaStatus.readable,
                ),
            ),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media-index",
            message_id="m-fwd-wrap",
            sender_pseudonym="u_b",
            sent_at=STAMP + timedelta(seconds=5),
            kind="chatrecord",
            text="Bundle",
            forward_children=(
                ForwardChild(
                    child_id="m-fwd-wrap/f0",
                    sender_pseudonym="u_c",
                    sent_at=STAMP + timedelta(seconds=5),
                    kind="chatrecord",
                    text="",
                    forward_children=(
                        ForwardChild(
                            child_id="m-fwd-wrap/f0/inner",
                            sender_pseudonym="u_c",
                            sent_at=STAMP + timedelta(seconds=5),
                            kind="emoji",
                            text="",
                            media_refs=(
                                MediaRef(
                                    media_id="inner-thumb",
                                    kind="emoji",
                                    relative_path="thumbs/inner.png",
                                    role=MediaRole.thumbnail,
                                    quality=MediaQuality.thumbnail,
                                    status=MediaStatus.readable,
                                ),
                                MediaRef(
                                    media_id="inner-main",
                                    kind="emoji",
                                    relative_path="media/inner.gif",
                                    role=MediaRole.main,
                                    quality=MediaQuality.original,
                                    status=MediaStatus.readable,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-media-index",
            message_id="m-thumb-only",
            sender_pseudonym="u_a",
            sent_at=STAMP + timedelta(seconds=10),
            kind="image",
            text="",
            media_refs=(
                MediaRef(
                    media_id="thumb-only",
                    kind="image",
                    relative_path="thumbs/only.jpg",
                    role=MediaRole.thumbnail,
                    quality=MediaQuality.thumbnail,
                    status=MediaStatus.readable,
                ),
            ),
        ))
        snapshot = builder.build()

        index = _build_media_path_index(snapshot)
        self.assertEqual(index, {
            "m-top-img": "media/top.png",
            "m-fwd-wrap/f0/inner": "media/inner.gif",
        })
        self.assertEqual(_build_media_path_index(None), {})
        for eid in ("m-top-img", "m-fwd-wrap/f0/inner", "m-thumb-only", "missing"):
            self.assertEqual(index.get(eid), _representative_media_path(snapshot, eid))

        fake_media = SyntheticAnalyzer(
            "media.duplicates",
            result=AnalysisResult(
                output={
                    "clusters": [
                        {
                            "cluster_id": "mc-1",
                            "relation": "exact_duplicate",
                            "media_kinds": ["image"],
                            "occurrence_count": 2,
                            "unique_sender_count": 2,
                            "representative_evidence_id": "m-top-img",
                            "member_evidence_ids": ["m-top-img", "m-thumb-only"],
                        },
                        {
                            "cluster_id": "mc-2",
                            "relation": "exact_duplicate",
                            "media_kinds": ["emoji"],
                            "occurrence_count": 2,
                            "unique_sender_count": 1,
                            "representative_evidence_id": "m-fwd-wrap/f0/inner",
                            "member_evidence_ids": ["m-fwd-wrap/f0/inner"],
                        },
                    ],
                    "candidates": [],
                    "coverage": {"eligible": 2, "analyzed": 2, "exact_clusters": 2},
                },
                evidence_ids=("m-top-img", "m-fwd-wrap/f0/inner"),
            ),
        )
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = AnalysisService(AnalyzerRegistry((fake_media,)), tmp / "ws-index")
        self.addCleanup(service.close)
        run_id = service.submit(snapshot)
        record = service.wait(run_id, timeout=10)
        report = ReportComposer().compose(record, snapshot=snapshot)
        by_cluster = {item["cluster_id"]: item["thumbnail_relative_path"] for item in report.memes}
        self.assertEqual(by_cluster["mc-1"], "media/top.png")
        self.assertEqual(by_cluster["mc-2"], "media/inner.gif")


if __name__ == "__main__":
    unittest.main()
