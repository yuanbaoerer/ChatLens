"""Deterministic local text embeddings for bounded candidate retrieval.

The CL-07 baseline is dependency-free feature hashing: NFKC normalization,
word and character n-gram features, signed hashing into a fixed number of
dimensions, top-feature selection and L2 normalization. It performs no network
or model download, logs no text, and is deterministic across runs and
platforms. Remote embedding providers can implement ``EmbeddingProvider``
later behind explicit opt-in; CL-07 ships only the local baseline.
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from analytics.analyzer import Cancellation

_MAX_DIMENSIONS = 4096
_MAX_NGRAM = 4
_MAX_TEXT_CHARS = 100_000
_MAX_FEATURES = 1024
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class EmbeddingError(RuntimeError):
    """Base class for embedding provider failures."""


class EmbeddingConfigurationError(EmbeddingError):
    """Raised when provider configuration is invalid."""


class EmbeddingInputError(EmbeddingError):
    """Raised when embedding input violates the provider contract."""


@dataclass(frozen=True)
class EmbeddingBatch:
    """Vectors in input order plus provider metadata; vectors are never logged."""

    vectors: tuple[tuple[float, ...], ...]
    provider_id: str
    model_id: str
    version: str
    dimensions: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "vectors",
            tuple(tuple(float(value) for value in vector) for vector in self.vectors),
        )
        for name in ("provider_id", "model_id", "version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if isinstance(self.dimensions, bool) or not isinstance(self.dimensions, int) or self.dimensions < 1:
            raise ValueError("dimensions must be a positive integer")
        for vector in self.vectors:
            if len(vector) != self.dimensions:
                raise ValueError("embedding vector length does not match dimensions")
            if any(not math.isfinite(value) for value in vector):
                raise ValueError("embedding vectors must contain finite values")

    def to_dict(self) -> dict[str, Any]:
        """Metadata only: raw vectors stay in memory and out of reports."""
        return {
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "version": self.version,
            "dimensions": self.dimensions,
            "count": len(self.vectors),
        }


@runtime_checkable
class EmbeddingProvider(Protocol):
    provider_id: str
    model_id: str
    version: str
    dimensions: int

    def embed(
        self,
        texts: Sequence[str],
        cancellation: Cancellation | None = None,
    ) -> EmbeddingBatch:
        ...


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Return a bounded cosine similarity; zero vectors yield 0.0."""
    if len(left) != len(right):
        raise ValueError("vectors must have the same length")
    if not left:
        return 0.0
    dot = math.fsum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(math.fsum(value * value for value in left))
    right_norm = math.sqrt(math.fsum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (left_norm * right_norm)))


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _bounded_int(name: str, value: Any, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise EmbeddingConfigurationError(
            f"{name} must be an integer between {minimum} and {maximum}"
        )
    return value


class HashingEmbeddingProvider:
    """Deterministic, network-free local baseline using signed feature hashing."""

    provider_id = "local-hashing"
    version = "1"

    def __init__(
        self,
        *,
        dimensions: int = 512,
        ngram_min: int = 2,
        ngram_max: int = 3,
        max_text_chars: int = 4000,
        max_features: int = 64,
    ) -> None:
        self.dimensions = _bounded_int("dimensions", dimensions, 8, _MAX_DIMENSIONS)
        self.ngram_min = _bounded_int("ngram_min", ngram_min, 1, _MAX_NGRAM)
        self.ngram_max = _bounded_int("ngram_max", ngram_max, 1, _MAX_NGRAM)
        if self.ngram_min > self.ngram_max:
            raise EmbeddingConfigurationError("ngram_min must not exceed ngram_max")
        self.max_text_chars = _bounded_int("max_text_chars", max_text_chars, 1, _MAX_TEXT_CHARS)
        self.max_features = _bounded_int("max_features", max_features, 8, _MAX_FEATURES)
        self.model_id = (
            f"hashing-d{self.dimensions}-n{self.ngram_min}-{self.ngram_max}"
            f"-f{self.max_features}-v1"
        )

    def __repr__(self) -> str:
        return (
            f"HashingEmbeddingProvider(dimensions={self.dimensions}, "
            f"ngrams={self.ngram_min}-{self.ngram_max}, max_features={self.max_features})"
        )

    def _features(self, text: str) -> dict[str, int]:
        features: dict[str, int] = {}
        for token in _TOKEN_RE.findall(_normalize(text)):
            word = "w:" + token
            features[word] = features.get(word, 0) + 1
            padded = f"\x02{token}\x03"
            for size in range(self.ngram_min, self.ngram_max + 1):
                if len(padded) < size:
                    continue
                for start in range(len(padded) - size + 1):
                    gram = "c:" + padded[start:start + size]
                    features[gram] = features.get(gram, 0) + 1
        return features

    def _hash(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "little")
        return value % self.dimensions, (1.0 if value & (1 << 63) else -1.0)

    def _vector(self, text: str) -> tuple[float, ...]:
        counts = self._features(text)
        if not counts:
            return (0.0,) * self.dimensions
        weights: dict[int, float] = {}
        for feature, count in counts.items():
            index, sign = self._hash(feature)
            weights[index] = weights.get(index, 0.0) + sign * (1.0 + math.log(count))
        if len(weights) > self.max_features:
            kept = sorted(weights.items(), key=lambda item: (-abs(item[1]), item[0]))
            weights = dict(kept[:self.max_features])
        norm = math.sqrt(math.fsum(value * value for value in weights.values()))
        if norm == 0.0:
            return (0.0,) * self.dimensions
        vector = [0.0] * self.dimensions
        for index, value in weights.items():
            vector[index] = value / norm
        return tuple(vector)

    def embed(
        self,
        texts: Sequence[str],
        cancellation: Cancellation | None = None,
    ) -> EmbeddingBatch:
        if isinstance(texts, (str, bytes)) or not isinstance(texts, Sequence):
            raise TypeError("texts must be a sequence of strings")
        vectors: list[tuple[float, ...]] = []
        for text in texts:
            if cancellation is not None:
                cancellation.check()
            if not isinstance(text, str):
                raise EmbeddingInputError("embedding input must be a string")
            if len(text) > self.max_text_chars:
                raise EmbeddingInputError("embedding input exceeded max_text_chars")
            vectors.append(self._vector(text))
        return EmbeddingBatch(
            vectors=tuple(vectors),
            provider_id=self.provider_id,
            model_id=self.model_id,
            version=self.version,
            dimensions=self.dimensions,
        )
