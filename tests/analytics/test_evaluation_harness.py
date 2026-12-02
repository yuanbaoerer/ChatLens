"""Synthetic end-to-end tests for the CL-13 evaluation harness."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from analytics.analyzer import AnalysisCancelled, Cancellation
from analytics.evaluation import (
    DecisionPairBaseline,
    DeterministicPairBaseline,
    EmbeddingPairBaseline,
    EvaluationSplit,
    LLMJudgePairBaseline,
    PairLabel,
    PairPrediction,
    PairPredictionStatus,
    TokenPricing,
    load_evaluation_dataset,
    load_evaluation_dataset_file,
    run_evaluation,
)
from analytics.providers.decision import DecisionQuestion, MockDecisionProvider
from analytics.providers.embedding import HashingEmbeddingProvider
from analytics.providers.generation import MockGenerationProvider

FIXTURE = Path(__file__).with_name("data") / "evaluation_pairs.json"
REQUIRED = (
    DecisionQuestion.same_event,
    DecisionQuestion.equivalent_claims,
    DecisionQuestion.new_material_claim,
    DecisionQuestion.contradiction,
)


def decision_answers(label: PairLabel) -> dict:
    if label is PairLabel.duplicate:
        return {
            DecisionQuestion.same_event: 0.95,
            DecisionQuestion.equivalent_claims: 0.95,
            DecisionQuestion.new_material_claim: 0.0,
            DecisionQuestion.contradiction: 0.0,
        }
    if label is PairLabel.same_event_update:
        return {
            DecisionQuestion.same_event: 0.95,
            DecisionQuestion.equivalent_claims: 0.95,
            DecisionQuestion.new_material_claim: 0.95,
            DecisionQuestion.contradiction: 0.0,
        }
    return {
        DecisionQuestion.same_event: 0.1,
        DecisionQuestion.equivalent_claims: 0.1,
        DecisionQuestion.new_material_claim: 0.1,
        DecisionQuestion.contradiction: 0.1,
    }


def llm_output(label: PairLabel) -> dict:
    if label is PairLabel.duplicate:
        return {"relation": "duplicate", "confidence": 0.95}
    if label is PairLabel.same_event_update:
        return {"relation": "same_event_update", "confidence": 0.9}
    if label is PairLabel.contradiction:
        return {"relation": "contradiction", "confidence": 0.9}
    if label is PairLabel.same_meme_template:
        return {"relation": "same_meme_template", "confidence": 0.9}
    if label is PairLabel.uncertain:
        return {"relation": "uncertain", "confidence": 0.5}
    return {"relation": "unrelated", "confidence": 0.9}


def two_pair_dataset() -> object:
    return load_evaluation_dataset({
        "name": "tiny",
        "version": "1",
        "pairs": [
            {
                "pair_id": "p1",
                "left_evidence_id": "a1",
                "right_evidence_id": "b1",
                "left_text": "同一句话",
                "right_text": "同一句话",
                "left_sent_at": "2026-11-01T09:00:00+08:00",
                "right_sent_at": "2026-11-02T09:00:00+08:00",
                "label": "duplicate",
                "split": "holdout",
                "group_id": "g1",
            },
            {
                "pair_id": "p2",
                "left_evidence_id": "a2",
                "right_evidence_id": "b2",
                "left_text": "完全无关的甲",
                "right_text": "完全无关的乙",
                "left_sent_at": "2026-11-03T09:00:00+08:00",
                "right_sent_at": "2026-11-04T09:00:00+08:00",
                "label": "unrelated",
                "split": "holdout",
                "group_id": "g2",
            },
        ],
    })


class StableBaseline:
    baseline_id = "stable"
    config = {}

    def predict(self, pair, cancellation=None):
        return PairPrediction(
            pair_id=pair.pair_id,
            status=PairPredictionStatus.distinct,
        )


class AlternatingBaseline:
    baseline_id = "alternating"
    config = {}

    def __init__(self):
        self.calls = 0

    def predict(self, pair, cancellation=None):
        self.calls += 1
        status = (
            PairPredictionStatus.duplicate
            if self.calls <= 2
            else PairPredictionStatus.distinct
        )
        return PairPrediction(pair_id=pair.pair_id, status=status)


class BoomBaseline:
    baseline_id = "boom"
    config = {}

    def predict(self, pair, cancellation=None):
        if pair.pair_id == "p1":
            raise ValueError("synthetic failure")
        return PairPrediction(
            pair_id=pair.pair_id,
            status=PairPredictionStatus.distinct,
        )


class HarnessTests(unittest.TestCase):
    def test_four_baselines_share_frozen_holdout_and_aggregate_only(self):
        dataset = load_evaluation_dataset_file(FIXTURE)
        holdout = dataset.pairs_for_split(EvaluationSplit.holdout)
        decision = MockDecisionProvider(
            {pair.pair_id: decision_answers(pair.label) for pair in holdout},
            supported_questions=REQUIRED,
        )
        generation = MockGenerationProvider(
            outputs=[llm_output(pair.label) for pair in holdout]
        )
        report = run_evaluation(
            dataset,
            [
                DeterministicPairBaseline(),
                EmbeddingPairBaseline(HashingEmbeddingProvider()),
                DecisionPairBaseline(decision),
                LLMJudgePairBaseline(generation),
            ],
            split=EvaluationSplit.holdout,
            pricing=TokenPricing(1.0, 2.0),
        )
        self.assertEqual(report.pair_count, 12)
        self.assertEqual(report.message_count, 24)
        self.assertIsNotNone(report.retrieval)
        self.assertEqual(report.retrieval.labeled_pairs, 3)
        self.assertEqual(report.retrieval.retrieved_pairs, 12)
        self.assertEqual(report.retrieval.retrieved_at_k, 9)
        self.assertAlmostEqual(report.retrieval.recall_at_k, 1.0)
        self.assertAlmostEqual(report.retrieval.precision_at_k, 1 / 3)

        by_id = {item.baseline_id: item for item in report.baselines}
        self.assertEqual(len(by_id), 4)
        deterministic = by_id["deterministic"].pair_metrics
        self.assertEqual(deterministic.true_duplicates, 1)
        self.assertEqual(deterministic.false_merges, 0)
        self.assertEqual(deterministic.false_splits, 2)

        jev = by_id["embedding+jev"]
        self.assertEqual(jev.pair_metrics.true_duplicates, 3)
        self.assertEqual(jev.pair_metrics.false_merges, 0)
        self.assertEqual(jev.pair_metrics.gold_uncertain, 1)
        self.assertAlmostEqual(jev.pair_metrics.f1, 1.0)
        self.assertAlmostEqual(jev.cluster_metrics.purity, 1.0)
        self.assertAlmostEqual(jev.cluster_metrics.coverage, 1.0)
        self.assertEqual(jev.provider_calls, 12)

        llm = by_id["embedding+llm"]
        self.assertEqual(llm.pair_metrics.true_duplicates, 3)
        self.assertGreater(llm.usage.total_tokens, 0)
        self.assertGreater(llm.estimated_cost_usd, 0)
        self.assertAlmostEqual(
            llm.estimated_cost_usd_per_1k_messages,
            llm.estimated_cost_usd / 24 * 1000,
        )

        encoded = report.to_json()
        json.loads(encoded)
        self.assertNotIn("停水", encoded)
        self.assertNotIn("hold-msg-exact-a", encoded)
        self.assertNotIn("left_text", encoded)

    def test_repeated_runs_report_consistency(self):
        dataset = two_pair_dataset()
        report = run_evaluation(
            dataset,
            [StableBaseline(), AlternatingBaseline()],
            repeats=2,
        )
        by_id = {item.baseline_id: item for item in report.baselines}
        self.assertEqual(by_id["stable"].repeated_run_consistency, 1.0)
        self.assertEqual(by_id["alternating"].repeated_run_consistency, 0.0)
        self.assertEqual(by_id["stable"].runs, 2)

    def test_partial_failure_is_visible_as_uncertain(self):
        report = run_evaluation(two_pair_dataset(), [BoomBaseline()])
        result = report.baselines[0]
        self.assertEqual(result.errors, {"ValueError": 1})
        self.assertEqual(result.pair_metrics.uncertain_on_duplicates, 1)
        self.assertEqual(result.pair_metrics.pair_count, 2)

    def test_cancellation_propagates(self):
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            run_evaluation(
                two_pair_dataset(),
                [DeterministicPairBaseline()],
                cancellation=cancellation,
            )

    def test_invalid_options_are_rejected(self):
        dataset = two_pair_dataset()
        with self.assertRaises(ValueError):
            run_evaluation(dataset, [StableBaseline()], repeats=0)
        with self.assertRaises(ValueError):
            run_evaluation(dataset, [])
        with self.assertRaises(TypeError):
            run_evaluation(dataset, [StableBaseline()], pricing=object())


if __name__ == "__main__":
    unittest.main()
