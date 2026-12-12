"""Synthetic tests for bounded embedding retrieval and candidate recall."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analytics.analysis_service import AnalysisService
from analytics.analysis_store import RunStatus, StageStatus
from analytics.analyzer import (
    AnalysisCancelled,
    AnalysisContext,
    Cancellation,
    ProgressReporter,
    default_registry,
)
from analytics.analyzers.embedding_retrieval import EmbeddingRetrievalAnalyzer
from analytics.evaluation import evaluate_retrieval
from analytics.models import ForwardChild, Message
from analytics.providers.embedding import EmbeddingBatch
from analytics.snapshot import SnapshotBuilder

STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
ANALYZER_ID = "text.embedding.retrieval"


class _TableEmbeddingProvider:
    provider_id = "fake"
    model_id = "fake-v1"
    version = "1"

    def __init__(self, vectors: dict[str, tuple[float, ...]], dimensions: int = 4) -> None:
        self.vectors = vectors
        self.dimensions = dimensions

    def embed(self, texts, cancellation=None):
        if cancellation is not None:
            cancellation.check()
        return EmbeddingBatch(
            vectors=tuple(self.vectors[text] for text in texts),
            provider_id=self.provider_id,
            model_id=self.model_id,
            version=self.version,
            dimensions=self.dimensions,
        )


class EmbeddingRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            timezone_name="Asia/Shanghai",
        )
        self.counter = 0

    def add(
        self,
        text: str,
        *,
        offset: int = 0,
        kind: str = "text",
        message_id: str | None = None,
        children: tuple[ForwardChild, ...] = (),
    ) -> str:
        self.counter += 1
        message_id = message_id or f"msg-{self.counter}"
        self.builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            message_id=message_id,
            sender_pseudonym="u_a",
            sent_at=STAMP + timedelta(seconds=offset),
            kind=kind,
            text=text,
            forward_children=children,
        ))
        return message_id

    def run_analyzer(
        self,
        *,
        config: dict | None = None,
        provider=None,
        cancellation: Cancellation | None = None,
    ):
        analyzer = EmbeddingRetrievalAnalyzer(provider)
        progress: list[float] = []
        result = analyzer.run(
            self.builder.build(),
            AnalysisContext(config=config or {}),
            cancellation or Cancellation(),
            ProgressReporter(lambda value, message: progress.append(value)),
        )
        return result, progress

    @staticmethod
    def pair(left: str, right: str) -> tuple[str, str]:
        return (left, right) if left < right else (right, left)

    def candidate_pairs(self, result) -> set[tuple[str, str]]:
        return {
            self.pair(item["left_evidence_id"], item["right_evidence_id"])
            for item in result.output["candidates"]
        }

    def test_local_baseline_retrieves_semantics_and_excludes_exact_and_short(self):
        first = self.add("周五晚上七点在三里屯集合吃饭", offset=0)
        second = self.add("周五晚上七点在三里屯聚餐吃饭", offset=60)
        unrelated = self.add("明天记得带伞和外套还有雨靴", offset=120)
        exact_first = self.add("周四下午三点在国贸喝咖啡聊天", offset=180)
        exact_second = self.add("周四下午三点在国贸喝咖啡聊天", offset=240)
        self.add("好的", offset=300)
        self.add("", offset=360)
        self.add("[图片]", offset=420)
        self.add("链接标题文字", offset=480, kind="link")
        child = ForwardChild(
            child_id="parent/f0",
            sender_pseudonym="u_child",
            sent_at=STAMP + timedelta(seconds=600),
            kind="text",
            text="周五晚上七点在三里屯一起聚餐",
        )
        self.add("Thread", offset=540, kind="chatrecord", children=(child,))

        result, progress = self.run_analyzer()
        output = result.output
        candidates = self.candidate_pairs(result)

        self.assertIn(self.pair(first, second), candidates)
        self.assertIn(self.pair(first, child.child_id), candidates)
        self.assertNotIn(self.pair(first, unrelated), candidates)
        self.assertNotIn(self.pair(exact_first, exact_second), candidates)
        self.assertEqual(output["coverage"]["exact_pairs_excluded"], 1)
        self.assertEqual(output["coverage"]["text_short"], 1)
        self.assertEqual(output["coverage"]["text_blank"], 1)
        self.assertEqual(output["coverage"]["text_placeholder"], 1)
        self.assertEqual(output["config"]["embedding"]["provider_id"], "local-hashing")
        self.assertTrue(progress)
        self.assertEqual(progress, sorted(progress))

        payload = json.dumps(dict(output), ensure_ascii=False)
        for text in (
            "周五晚上七点在三里屯集合吃饭",
            "周五晚上七点在三里屯聚餐吃饭",
            "明天记得带伞和外套还有雨靴",
            "周四下午三点在国贸喝咖啡聊天",
        ):
            self.assertNotIn(text, payload)

    def test_time_window_excludes_distant_repeat_and_recall_detects_it(self):
        early = self.add("下周三下午两点在望京开会讨论预算", offset=86400)
        late = self.add(
            "下周三下午两点望京开会讨论预算",
            offset=86400 + 40 * 86400,
        )

        default_result, _ = self.run_analyzer()
        self.assertNotIn(self.pair(early, late), self.candidate_pairs(default_result))
        default_metrics = evaluate_retrieval(
            default_result.output,
            [(early, late)],
            k=5,
        )
        self.assertEqual(default_metrics.recall_at_k, 0.0)

        wide_result, _ = self.run_analyzer(config={"time_window_days": 60})
        self.assertIn(self.pair(early, late), self.candidate_pairs(wide_result))
        wide_metrics = evaluate_retrieval(wide_result.output, [(early, late)], k=5)
        self.assertEqual(wide_metrics.recall_at_k, 1.0)
        self.assertEqual(wide_metrics.matched_at_k, 1)

        unlimited_result, _ = self.run_analyzer(config={"time_window_days": 0})
        self.assertIn(self.pair(early, late), self.candidate_pairs(unlimited_result))

    def test_injected_provider_controls_ranking_and_bounds(self):
        provider = _TableEmbeddingProvider({
            "alpha unique phrase one": (1.0, 0.0, 0.0, 0.0),
            "beta unique phrase two": (0.8, 0.6, 0.0, 0.0),
            "gamma unrelated phrase": (0.0, 0.0, 1.0, 0.0),
            "delta unrelated phrase": (0.0, 0.0, 0.0, 1.0),
        })
        first = self.add("alpha unique phrase one", offset=0)
        second = self.add("beta unique phrase two", offset=60)
        self.add("gamma unrelated phrase", offset=120)
        self.add("delta unrelated phrase", offset=180)

        result, _ = self.run_analyzer(
            config={
                "min_text_chars": 1,
                "time_window_days": 0,
                "top_k": 1,
                "min_similarity": 0.1,
            },
            provider=provider,
        )
        self.assertEqual(len(result.output["candidates"]), 1)
        candidate = result.output["candidates"][0]
        self.assertEqual(
            (candidate["left_evidence_id"], candidate["right_evidence_id"]),
            self.pair(first, second),
        )
        self.assertEqual(candidate["rank"], 1)
        self.assertAlmostEqual(candidate["similarity"], 0.8, places=6)

    def test_output_is_bounded_by_max_candidates(self):
        for index in range(4):
            self.add(f"项目预算讨论会议记录第{index}版", offset=index * 60)
        result, _ = self.run_analyzer(config={
            "top_k": 1,
            "max_candidates": 1,
            "min_similarity": 0.0,
            "time_window_days": 0,
        })
        coverage = result.output["coverage"]
        self.assertEqual(coverage["candidates_returned"], 1)
        self.assertGreater(coverage["candidates_found"], 1)
        self.assertGreater(coverage["candidates_truncated"], 0)
        self.assertEqual(len(result.output["candidates"]), 1)

    def test_item_and_comparison_bounds_are_reported(self):
        for index in range(3):
            self.add(f"项目预算讨论会议记录第{index}版", offset=index * 60)
        item_result, _ = self.run_analyzer(config={
            "max_items": 1,
            "min_similarity": 0.0,
            "time_window_days": 0,
        })
        self.assertEqual(item_result.output["coverage"]["text_analyzed"], 1)
        self.assertEqual(item_result.output["coverage"]["items_truncated"], 2)
        self.assertIn("items_truncated:2", item_result.diagnostics)

        # When truncated, the most recent max_items eligible occurrences are kept in order.
        recent_provider = _TableEmbeddingProvider({
            "oldest item should be dropped": (1.0, 0.0, 0.0, 0.0),
            "middle item kept in window": (1.0, 0.0, 0.0, 0.0),
            "newest item kept in window": (1.0, 0.0, 0.0, 0.0),
        })
        recent_builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic-recent@chatroom",
            timezone_name="Asia/Shanghai",
        )
        for idx, text in enumerate((
            "oldest item should be dropped",
            "middle item kept in window",
            "newest item kept in window",
        )):
            recent_builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="synthetic-recent@chatroom",
                message_id=f"recent-{idx}",
                sender_pseudonym="u_a",
                sent_at=STAMP + timedelta(seconds=idx * 60),
                kind="text",
                text=text,
            ))
        recent_result = EmbeddingRetrievalAnalyzer(provider=recent_provider).run(
            recent_builder.build(),
            AnalysisContext(config={"max_items": 2, "min_similarity": 0.5, "time_window_days": 0}),
            Cancellation(),
            ProgressReporter(lambda _v, _m: None),
        )
        self.assertEqual(recent_result.output["coverage"]["text_analyzed"], 2)
        self.assertEqual(recent_result.output["coverage"]["items_truncated"], 1)
        self.assertIn("items_truncated:1", recent_result.diagnostics)
        self.assertEqual(recent_result.evidence_ids, ("recent-1", "recent-2"))
        self.assertEqual(len(recent_result.output["candidates"]), 1)
        cand = recent_result.output["candidates"][0]
        self.assertEqual((cand["left_evidence_id"], cand["right_evidence_id"]), ("recent-1", "recent-2"))

        comparison_result, _ = self.run_analyzer(config={
            "max_comparisons": 1,
            "min_similarity": 0.0,
            "time_window_days": 0,
        })
        self.assertTrue(comparison_result.output["coverage"]["comparisons_truncated"])
        self.assertIn("comparisons_truncated", comparison_result.diagnostics)

    def test_high_frequency_dimensions_are_skipped(self):
        provider = _TableEmbeddingProvider({
            "alpha unique phrase one": (1.0, 0.0),
            "beta unique phrase two": (1.0, 0.0),
        }, dimensions=2)
        self.add("alpha unique phrase one", offset=0)
        self.add("beta unique phrase two", offset=60)
        result, _ = self.run_analyzer(
            config={
                "min_text_chars": 1,
                "max_postings_per_dimension": 1,
                "min_similarity": 0.0,
                "time_window_days": 0,
            },
            provider=provider,
        )
        coverage = result.output["coverage"]
        self.assertEqual(coverage["skipped_dimensions"], 1)
        self.assertEqual(coverage["sparse_zero_vectors"], 2)
        self.assertEqual(result.output["candidates"], [])
        self.assertIn("sparse_zero_vectors:2", result.diagnostics)

    def test_configuration_validation(self):
        for config in (
            {"min_text_chars": 20, "max_text_chars": 10},
            {"top_k": 0},
            {"min_similarity": 1.5},
            {"time_window_days": -1},
            {"dimensions": 4},
            {"ngram_min": 3, "ngram_max": 2},
        ):
            with self.subTest(config=config):
                with self.assertRaises(ValueError):
                    self.run_analyzer(config=config)

    def test_cancellation_is_cooperative(self):
        self.add("周五晚上七点在三里屯集合吃饭")
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            self.run_analyzer(cancellation=cancellation)

    def test_analysis_is_deterministic(self):
        self.add("周五晚上七点在三里屯集合吃饭", offset=0)
        self.add("周五晚上七点在三里屯聚餐吃饭", offset=60)
        first, _ = self.run_analyzer()
        second, _ = self.run_analyzer()
        self.assertEqual(
            json.dumps(first.to_dict(), ensure_ascii=False, sort_keys=True),
            json.dumps(second.to_dict(), ensure_ascii=False, sort_keys=True),
        )

    def test_default_registry_runs_retrieval_stage(self):
        self.add("周五晚上七点在三里屯集合吃饭", offset=0)
        self.add("周五晚上七点在三里屯聚餐吃饭", offset=60)
        snapshot = self.builder.build()
        workspace = self.root / "workspace"
        with AnalysisService(default_registry(), workspace) as service:
            run_id = service.submit(snapshot)
            record = service.wait(run_id, timeout=10)
        self.assertEqual(record.status, RunStatus.succeeded)
        stage = next(stage for stage in record.stages if stage.analyzer_id == ANALYZER_ID)
        self.assertEqual(stage.status, StageStatus.succeeded)
        self.assertTrue(stage.output["candidates"])


if __name__ == "__main__":
    unittest.main()
