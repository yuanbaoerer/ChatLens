"""Synthetic tests for candidate recall measurement."""
from __future__ import annotations

import unittest

from analytics.evaluation import evaluate_retrieval


class RetrievalEvaluationTests(unittest.TestCase):
    def test_recall_and_precision_at_k(self):
        candidates = [
            {"left_evidence_id": "a", "right_evidence_id": "b", "rank": 1},
            {"left_evidence_id": "c", "right_evidence_id": "d", "rank": 3},
            {"left_evidence_id": "e", "right_evidence_id": "f", "rank": 2},
        ]
        metrics = evaluate_retrieval(candidates, [("b", "a"), ("c", "d")], k=2)
        self.assertEqual(metrics.labeled_pairs, 2)
        self.assertEqual(metrics.retrieved_pairs, 3)
        self.assertEqual(metrics.retrieved_at_k, 2)
        self.assertEqual(metrics.matched_at_k, 1)
        self.assertEqual(metrics.recall_at_k, 0.5)
        self.assertEqual(metrics.precision_at_k, 0.5)

        wide = evaluate_retrieval(candidates, [("b", "a"), ("c", "d")], k=3)
        self.assertEqual(wide.recall_at_k, 1.0)
        self.assertAlmostEqual(wide.precision_at_k, 2 / 3)

    def test_undefined_denominators_are_none(self):
        self.assertIsNone(evaluate_retrieval([], [], k=5).recall_at_k)
        metrics = evaluate_retrieval([], [("a", "b")], k=5)
        self.assertEqual(metrics.recall_at_k, 0.0)
        self.assertIsNone(metrics.precision_at_k)

    def test_accepts_output_mapping_and_deduplicates_pairs(self):
        output = {
            "candidates": [
                {"left_evidence_id": "a", "right_evidence_id": "b", "rank": 2},
                {"left_evidence_id": "a", "right_evidence_id": "b", "rank": 1},
            ],
        }
        metrics = evaluate_retrieval(output, [("a", "b")], k=1)
        self.assertEqual(metrics.retrieved_pairs, 1)
        self.assertEqual(metrics.recall_at_k, 1.0)

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_retrieval([], [("a", "a")], k=5)
        with self.assertRaises(ValueError):
            evaluate_retrieval(
                [{"left_evidence_id": "a", "right_evidence_id": "b", "rank": 0}],
                [],
                k=5,
            )
        with self.assertRaises(ValueError):
            evaluate_retrieval([], [], k=0)
        with self.assertRaises(TypeError):
            evaluate_retrieval(
                [{"left_evidence_id": "a", "right_evidence_id": "b", "rank": 1}],
                "ab",
                k=5,
            )


if __name__ == "__main__":
    unittest.main()
