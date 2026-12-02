"""Synthetic tests for labeled pair datasets and split leakage checks."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from analytics.evaluation import (
    EvaluationDatasetError,
    EvaluationSplit,
    PairLabel,
    load_evaluation_dataset,
    load_evaluation_dataset_file,
)

FIXTURE = Path(__file__).with_name("data") / "evaluation_pairs.json"


class EvaluationDatasetTests(unittest.TestCase):
    def raw(self) -> dict:
        return json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_fixture_loads_with_separate_calibration_and_holdout(self):
        dataset = load_evaluation_dataset_file(FIXTURE)
        self.assertEqual(dataset.name, "chatlens-cl-13-synthetic")
        self.assertEqual(len(dataset.pairs_for_split(EvaluationSplit.calibration)), 10)
        self.assertEqual(len(dataset.pairs_for_split(EvaluationSplit.holdout)), 12)
        self.assertEqual(dataset.message_count(EvaluationSplit.holdout), 24)
        self.assertEqual(len(dataset.duplicate_pairs(EvaluationSplit.holdout)), 3)
        holdout = dataset.pairs_for_split(EvaluationSplit.holdout)
        self.assertTrue(all(pair.split is EvaluationSplit.holdout for pair in holdout))
        self.assertTrue(any(pair.label is PairLabel.contradiction for pair in holdout))
        self.assertTrue(any(pair.label is PairLabel.uncertain for pair in holdout))
        metadata = dataset.to_metadata()
        self.assertEqual(metadata["splits"]["holdout"]["pairs"], 12)
        self.assertNotIn("left_text", json.dumps(metadata))
        self.assertEqual(len(dataset.candidates(EvaluationSplit.holdout)), 12)

    def test_group_leak_between_splits_is_rejected(self):
        raw = self.raw()
        raw["pairs"][-1]["group_id"] = raw["pairs"][0]["group_id"]
        with self.assertRaises(EvaluationDatasetError):
            load_evaluation_dataset(raw)

    def test_duplicate_pair_and_unknown_fields_are_rejected(self):
        raw = self.raw()
        duplicate = copy.deepcopy(raw["pairs"][0])
        duplicate["pair_id"] = "different-id"
        raw["pairs"].append(duplicate)
        with self.assertRaises(EvaluationDatasetError):
            load_evaluation_dataset(raw)

        raw = self.raw()
        raw["pairs"][0]["unknown"] = True
        with self.assertRaises(EvaluationDatasetError):
            load_evaluation_dataset(raw)

    def test_naive_timestamp_is_rejected(self):
        raw = self.raw()
        raw["pairs"][0]["left_sent_at"] = "2026-11-02T15:00:00"
        with self.assertRaises(EvaluationDatasetError):
            load_evaluation_dataset(raw)

    def test_invalid_json_file_is_rejected(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = root / "bad.json"
        target.write_text("{not json", encoding="utf-8")
        with self.assertRaises(EvaluationDatasetError):
            load_evaluation_dataset_file(target)

    def test_ordered_texts_use_timestamps(self):
        dataset = load_evaluation_dataset_file(FIXTURE)
        pair = dataset.pairs_for_split(EvaluationSplit.holdout)[0]
        older, newer = pair.ordered_texts()
        self.assertEqual(older, "明天九点楼下集合")
        self.assertEqual(newer, "明天九点楼下集合 ")


if __name__ == "__main__":
    unittest.main()
