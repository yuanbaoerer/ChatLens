"""Synthetic tests for pair, cluster and latency metrics."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from analytics.evaluation import (
    EvaluationSplit,
    LabeledPair,
    PairLabel,
    PairPrediction,
    PairPredictionStatus,
    cluster_purity,
    evaluate_pair_predictions,
    latency_metrics,
)

START = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)


def pair(
    pair_id: str,
    label: PairLabel,
    *,
    left: str | None = None,
    right: str | None = None,
) -> LabeledPair:
    return LabeledPair(
        pair_id=pair_id,
        left_evidence_id=f"{pair_id}-a",
        right_evidence_id=f"{pair_id}-b",
        left_text=left or f"left {pair_id}",
        right_text=right or f"right {pair_id}",
        left_sent_at=START,
        right_sent_at=START + timedelta(days=1),
        label=label,
        split=EvaluationSplit.holdout,
        group_id=f"group-{pair_id}",
    )


def prediction(pair_id: str, status: PairPredictionStatus) -> PairPrediction:
    return PairPrediction(pair_id=pair_id, status=status)


class PairMetricTests(unittest.TestCase):
    def test_binary_metrics_uncertainty_and_false_merges(self):
        pairs = [
            pair("p1", PairLabel.duplicate),
            pair("p2", PairLabel.duplicate),
            pair("p3", PairLabel.same_event_update),
            pair("p4", PairLabel.contradiction),
            pair("p5", PairLabel.unrelated),
            pair("p6", PairLabel.uncertain),
        ]
        predictions = {
            "p1": prediction("p1", PairPredictionStatus.duplicate),
            "p2": prediction("p2", PairPredictionStatus.uncertain),
            "p3": prediction("p3", PairPredictionStatus.duplicate),
            "p4": prediction("p4", PairPredictionStatus.distinct),
            "p5": prediction("p5", PairPredictionStatus.uncertain),
            "p6": prediction("p6", PairPredictionStatus.duplicate),
        }
        metrics = evaluate_pair_predictions(pairs, predictions)
        self.assertEqual(metrics.pair_count, 6)
        self.assertEqual(metrics.decidable_pairs, 5)
        self.assertEqual(metrics.gold_duplicates, 2)
        self.assertEqual(metrics.gold_non_duplicates, 3)
        self.assertEqual(metrics.gold_uncertain, 1)
        self.assertEqual(metrics.true_duplicates, 1)
        self.assertEqual(metrics.false_merges, 1)
        self.assertEqual(metrics.true_distinct, 1)
        self.assertEqual(metrics.false_splits, 0)
        self.assertEqual(metrics.uncertain_on_duplicates, 1)
        self.assertEqual(metrics.uncertain_on_non_duplicates, 1)
        self.assertEqual(metrics.unsafe_merges_on_uncertain, 1)
        self.assertAlmostEqual(metrics.precision, 0.5)
        self.assertAlmostEqual(metrics.recall, 0.5)
        self.assertAlmostEqual(metrics.f1, 0.5)
        self.assertAlmostEqual(metrics.false_merge_rate, 1 / 3)
        self.assertAlmostEqual(metrics.false_merge_rate_on_updates, 1.0)
        self.assertAlmostEqual(metrics.false_merge_rate_on_contradictions, 0.0)
        self.assertEqual(metrics.confusion["duplicate"]["uncertain"], 1)
        self.assertEqual(metrics.confusion["uncertain"]["duplicate"], 1)

    def test_undefined_denominators_are_none(self):
        metrics = evaluate_pair_predictions(
            [pair("u1", PairLabel.uncertain)],
            {"u1": prediction("u1", PairPredictionStatus.distinct)},
        )
        self.assertIsNone(metrics.precision)
        self.assertIsNone(metrics.recall)
        self.assertIsNone(metrics.f1)
        self.assertIsNone(metrics.false_merge_rate)
        self.assertIsNone(metrics.false_merge_rate_on_updates)
        self.assertIsNone(metrics.false_merge_rate_on_contradictions)

    def test_missing_and_unknown_predictions_are_rejected(self):
        pair_item = pair("p1", PairLabel.duplicate)
        with self.assertRaises(ValueError):
            evaluate_pair_predictions([pair_item], {})
        with self.assertRaises(ValueError):
            evaluate_pair_predictions(
                [pair_item],
                {
                    "p1": prediction("p1", PairPredictionStatus.duplicate),
                    "extra": prediction("extra", PairPredictionStatus.distinct),
                },
            )


class ClusterPurityTests(unittest.TestCase):
    def test_weighted_purity_and_coverage(self):
        metrics = cluster_purity(
            [{"a", "b"}, {"c"}],
            [{"a", "b"}, {"c", "d"}],
        )
        self.assertEqual(metrics.predicted_items, 4)
        self.assertEqual(metrics.covered_items, 3)
        self.assertAlmostEqual(metrics.purity, 0.75)
        self.assertAlmostEqual(metrics.coverage, 1.0)

    def test_empty_prediction_has_no_purity(self):
        metrics = cluster_purity([{"a"}], [])
        self.assertIsNone(metrics.purity)
        self.assertIsNone(metrics.coverage)
        self.assertEqual(metrics.gold_items, 1)

    def test_overlapping_clusters_are_rejected(self):
        with self.assertRaises(ValueError):
            cluster_purity([{"a"}, {"a"}], [{"a"}])


class LatencyTests(unittest.TestCase):
    def test_nearest_rank_percentiles(self):
        metrics = latency_metrics([1, 2, 3, 4, 100])
        self.assertEqual(metrics.samples, 5)
        self.assertEqual(metrics.mean_ms, 22)
        self.assertEqual(metrics.p50_ms, 3)
        self.assertEqual(metrics.p95_ms, 100)

    def test_empty_and_invalid_samples(self):
        metrics = latency_metrics([])
        self.assertEqual(metrics.samples, 0)
        self.assertIsNone(metrics.p50_ms)
        with self.assertRaises(ValueError):
            latency_metrics([-1])


if __name__ == "__main__":
    unittest.main()
