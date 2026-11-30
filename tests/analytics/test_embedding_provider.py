"""Synthetic tests for the local hashing embedding baseline."""
from __future__ import annotations

import math
import unittest

from analytics.analyzer import AnalysisCancelled, Cancellation
from analytics.providers.embedding import (
    EmbeddingConfigurationError,
    EmbeddingInputError,
    HashingEmbeddingProvider,
    cosine_similarity,
)


class HashingEmbeddingProviderTests(unittest.TestCase):
    def test_vectors_are_deterministic_and_l2_normalized(self):
        provider = HashingEmbeddingProvider(dimensions=128, max_features=32)
        texts = ["周五晚上七点在三里屯集合吃饭", "完全无关的天气预报"]
        first = provider.embed(texts)
        second = provider.embed(texts)
        self.assertEqual(first.vectors, second.vectors)
        self.assertEqual(first.dimensions, 128)
        self.assertEqual(first.provider_id, "local-hashing")
        self.assertTrue(first.model_id.startswith("hashing-d128"))
        for vector in first.vectors:
            self.assertEqual(len(vector), 128)
            self.assertAlmostEqual(math.sqrt(sum(value * value for value in vector)), 1.0, places=12)

    def test_paraphrase_similarity_exceeds_unrelated(self):
        provider = HashingEmbeddingProvider()
        batch = provider.embed([
            "周五晚上七点在三里屯集合吃饭",
            "周五晚上七点在三里屯聚餐吃饭",
            "明天记得带伞和外套还有雨靴",
        ])
        paraphrase = cosine_similarity(batch.vectors[0], batch.vectors[1])
        unrelated = cosine_similarity(batch.vectors[0], batch.vectors[2])
        self.assertGreater(paraphrase, 0.3)
        self.assertGreater(paraphrase, unrelated + 0.2)

    def test_empty_text_is_zero_vector(self):
        batch = HashingEmbeddingProvider(dimensions=32).embed(["   ", ""])
        self.assertEqual(batch.vectors[0], (0.0,) * 32)
        self.assertEqual(cosine_similarity(batch.vectors[0], batch.vectors[1]), 0.0)

    def test_rejects_invalid_configuration(self):
        with self.assertRaises(EmbeddingConfigurationError):
            HashingEmbeddingProvider(dimensions=4)
        with self.assertRaises(EmbeddingConfigurationError):
            HashingEmbeddingProvider(ngram_min=4, ngram_max=2)
        with self.assertRaises(EmbeddingConfigurationError):
            HashingEmbeddingProvider(max_features=1)

    def test_rejects_invalid_input_and_oversized_text(self):
        provider = HashingEmbeddingProvider(max_text_chars=8)
        with self.assertRaises(TypeError):
            provider.embed("not a sequence")
        with self.assertRaises(EmbeddingInputError):
            provider.embed(["ok", 3])
        with self.assertRaises(EmbeddingInputError):
            provider.embed(["123456789"])

    def test_cancellation_is_cooperative(self):
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            HashingEmbeddingProvider().embed(["text"], cancellation)

    def test_batch_metadata_does_not_include_vectors(self):
        batch = HashingEmbeddingProvider(dimensions=16).embed(["synthetic text"])
        payload = batch.to_dict()
        self.assertEqual(payload["count"], 1)
        self.assertNotIn("vectors", payload)


if __name__ == "__main__":
    unittest.main()
