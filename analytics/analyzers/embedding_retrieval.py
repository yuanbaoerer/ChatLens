"""Bounded local embedding retrieval for semantic duplicate candidates.

The analyzer embeds eligible text messages with a deterministic local provider,
retrieves a bounded top-K set of same-time-window neighbours, and emits
candidate pairs only. It never decides duplicates, never emits raw text and
never calls a network service.

Exact normalized duplicates are excluded because ``text.links.duplicates``
owns deterministic exact detection; this is the documented "exact matches
bypass model" rule. Short phrases, blank text and placeholder-only messages are
excluded as well.

Configuration (``AnalysisContext.config``):
- ``min_text_chars``: 1..10000, default 13; shorter text stays with CL-04.
- ``max_text_chars``: 1..100000, default 2000; longer text is truncated and
  counted in coverage.
- ``max_items``: 1..100000, default 1000; extra eligible messages are counted
  as truncated rather than silently dropped.
- ``top_k``: 1..100, default 5.
- ``min_similarity``: 0..1, default 0.25.
- ``time_window_days``: 0..3650, default 30; 0 disables the window.
- ``max_candidates`` / ``max_evidence_ids``: bounded output.
- ``max_comparisons``: posting-list comparison safety cap.
- ``max_postings_per_dimension``: 0..100000, default 128; dimensions that
  appear in more messages are treated as stopword-like and skipped, bounding
  both work and noise. 0 disables the filter.
- ``dimensions`` / ``ngram_min`` / ``ngram_max`` / ``max_features``: local
  hashing baseline; ignored when a provider is injected into the constructor.
"""
from __future__ import annotations

from collections import deque
import heapq
import math
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from analytics.analyzer import (
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    Cancellation,
    ProgressReporter,
)
from analytics.models import Snapshot
from analytics.providers.embedding import (
    EmbeddingBatch,
    EmbeddingError,
    EmbeddingProvider,
    HashingEmbeddingProvider,
)

ANALYZER_ID = "text.embedding.retrieval"
_PLACEHOLDER_TEXT = frozenset({
    "[图片]", "[表情]", "[动画表情]", "[链接]", "[视频]", "[语音]", "[文件]",
    "[位置]", "[名片]", "[红包]", "[转账]", "[小程序]", "[聊天记录]", "[音乐]",
})


def _bounded_int(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")
    return value


def _bounded_float(raw: Mapping[str, Any], key: str, default: float) -> float:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number between 0 and 1")
    result = float(value)
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        raise ValueError(f"{key} must be a number between 0 and 1")
    return result


@dataclass(frozen=True)
class _Config:
    min_text_chars: int = 13
    max_text_chars: int = 2000
    max_items: int = 1000
    top_k: int = 5
    min_similarity: float = 0.25
    time_window_days: int = 30
    max_candidates: int = 5000
    max_evidence_ids: int = 5000
    max_comparisons: int = 2_000_000
    max_postings_per_dimension: int = 128
    dimensions: int = 512
    ngram_min: int = 2
    ngram_max: int = 3
    max_features: int = 64

    @classmethod
    def from_context(cls, context: AnalysisContext) -> "_Config":
        raw = context.config
        min_text_chars = _bounded_int(raw, "min_text_chars", 13, 1, 10_000)
        max_text_chars = _bounded_int(raw, "max_text_chars", 2000, 1, 100_000)
        if min_text_chars > max_text_chars:
            raise ValueError("min_text_chars must not exceed max_text_chars")
        ngram_min = _bounded_int(raw, "ngram_min", 2, 1, 4)
        ngram_max = _bounded_int(raw, "ngram_max", 3, 1, 4)
        if ngram_min > ngram_max:
            raise ValueError("ngram_min must not exceed ngram_max")
        return cls(
            min_text_chars=min_text_chars,
            max_text_chars=max_text_chars,
            max_items=_bounded_int(raw, "max_items", 1000, 1, 100_000),
            top_k=_bounded_int(raw, "top_k", 5, 1, 100),
            min_similarity=_bounded_float(raw, "min_similarity", 0.25),
            time_window_days=_bounded_int(raw, "time_window_days", 30, 0, 3650),
            max_candidates=_bounded_int(raw, "max_candidates", 5000, 1, 100_000),
            max_evidence_ids=_bounded_int(raw, "max_evidence_ids", 5000, 1, 100_000),
            max_comparisons=_bounded_int(raw, "max_comparisons", 2_000_000, 1, 50_000_000),
            max_postings_per_dimension=_bounded_int(
                raw, "max_postings_per_dimension", 128, 0, 100_000
            ),
            dimensions=_bounded_int(raw, "dimensions", 512, 8, 4096),
            ngram_min=ngram_min,
            ngram_max=ngram_max,
            max_features=_bounded_int(raw, "max_features", 64, 8, 1024),
        )


@dataclass(frozen=True)
class _Occurrence:
    evidence_id: str
    text: str
    embedding_text: str
    sent_at: datetime


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split())


def _iter_occurrences(snapshot: Snapshot):
    """Yield message and forward-child text in deterministic pre-order."""
    for message in snapshot.messages:
        stack = [
            (
                message.message_id,
                message.kind,
                message.text,
                message.sent_at,
                message.forward_children,
            )
        ]
        while stack:
            evidence_id, kind, text, sent_at, children = stack.pop()
            yield evidence_id, kind, text, sent_at
            for child in reversed(children):
                stack.append((
                    child.child_id,
                    child.kind,
                    child.text,
                    child.sent_at or sent_at,
                    child.forward_children,
                ))


def _validate_provider(provider: EmbeddingProvider) -> None:
    for name in ("provider_id", "model_id", "version"):
        value = getattr(provider, name, None)
        if not isinstance(value, str) or not value.strip():
            raise TypeError(f"embedding provider {name} must be a non-empty string")
    dimensions = getattr(provider, "dimensions", None)
    if isinstance(dimensions, bool) or not isinstance(dimensions, int) or dimensions < 1:
        raise TypeError("embedding provider dimensions must be a positive integer")
    if not callable(getattr(provider, "embed", None)):
        raise TypeError("embedding provider must implement embed")


class EmbeddingRetrievalAnalyzer(Analyzer):
    """Local top-K embedding candidates with explicit bounds and coverage."""

    analyzer_id = ANALYZER_ID
    version = "1"
    prerequisites = ("text.links.duplicates",)
    supported_message_types = frozenset()
    estimated_workload = 6

    def __init__(self, provider: EmbeddingProvider | None = None) -> None:
        if provider is not None:
            _validate_provider(provider)
        self._provider = provider
        # The default local hashing provider is deterministic; an injected
        # provider may be remote or model-backed, so do not cache it.
        self.cacheable = provider is None

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        config = _Config.from_context(context)
        provider = self._provider
        if provider is None:
            provider = HashingEmbeddingProvider(
                dimensions=config.dimensions,
                ngram_min=config.ngram_min,
                ngram_max=config.ngram_max,
                max_text_chars=config.max_text_chars,
                max_features=config.max_features,
            )

        expected_owners = len(snapshot.messages) + snapshot.coverage.forward_child_count
        owners_scanned = 0
        text_eligible = 0
        blank = 0
        placeholder = 0
        short = 0
        items_truncated = 0
        item_buffer: deque[_Occurrence] = deque(maxlen=config.max_items)

        for evidence_id, kind, text, sent_at in _iter_occurrences(snapshot):
            owners_scanned += 1
            if owners_scanned % 64 == 0:
                cancellation.check()
                if expected_owners:
                    progress(min(0.35, 0.35 * owners_scanned / expected_owners), "scanning text")
            if kind != "text":
                continue
            text_eligible += 1
            normalized = _normalize_text(text)
            if not normalized:
                blank += 1
                continue
            if normalized in _PLACEHOLDER_TEXT:
                placeholder += 1
                continue
            if len(normalized) < config.min_text_chars:
                short += 1
                continue
            if len(item_buffer) >= config.max_items:
                items_truncated += 1
            item_buffer.append(_Occurrence(
                evidence_id=evidence_id,
                text=normalized,
                embedding_text=normalized[:config.max_text_chars],
                sent_at=sent_at,
            ))
        items = list(item_buffer)
        text_truncated = sum(1 for item in items if len(item.text) > config.max_text_chars)
        cancellation.check()
        progress(0.35, "embedding unique texts")

        exact_groups: dict[str, int] = {}
        for item in items:
            exact_groups[item.text] = exact_groups.get(item.text, 0) + 1
        exact_group_count = sum(1 for count in exact_groups.values() if count > 1)
        exact_pairs_excluded = sum(
            count * (count - 1) // 2 for count in exact_groups.values() if count > 1
        )

        batch: EmbeddingBatch | None = None
        vectors: list[tuple[float, ...]] = []
        if items:
            unique_texts = list(dict.fromkeys(item.embedding_text for item in items))
            batch = provider.embed(unique_texts, cancellation)
            if not isinstance(batch, EmbeddingBatch):
                raise EmbeddingError("embedding provider must return an EmbeddingBatch")
            if len(batch.vectors) != len(unique_texts):
                raise EmbeddingError("embedding provider returned the wrong vector count")
            by_text = dict(zip(unique_texts, batch.vectors))
            vectors = [by_text[item.embedding_text] for item in items]
        cancellation.check()
        progress(0.6, "retrieving embedding candidates")

        pair_map: dict[tuple[str, str], dict[str, Any]] = {}
        comparisons = 0
        comparisons_truncated = False
        skipped_dimensions = 0
        sparse_zero_vectors = 0
        if items:
            (
                pair_map,
                comparisons,
                comparisons_truncated,
                skipped_dimensions,
                sparse_zero_vectors,
            ) = self._retrieve(
                items,
                vectors,
                config,
                cancellation,
                progress,
            )
        progress(0.95, "finalizing embedding candidates")

        ordered = sorted(
            pair_map.values(),
            key=lambda candidate: (
                -candidate["similarity"],
                candidate["left_evidence_id"],
                candidate["right_evidence_id"],
            ),
        )
        candidates = ordered[:config.max_candidates]
        candidates_truncated = len(ordered) - len(candidates)

        analyzed_ids = sorted({item.evidence_id for item in items})
        evidence_truncated = max(0, len(analyzed_ids) - config.max_evidence_ids)
        zero_vectors = sum(1 for vector in vectors if not any(vector))

        diagnostics: list[str] = []
        if items_truncated:
            diagnostics.append(f"items_truncated:{items_truncated}")
        if comparisons_truncated:
            diagnostics.append("comparisons_truncated")
        if candidates_truncated:
            diagnostics.append(f"candidates_truncated:{candidates_truncated}")
        if evidence_truncated:
            diagnostics.append(f"evidence_ids_truncated:{evidence_truncated}")
        if zero_vectors:
            diagnostics.append(f"zero_vectors:{zero_vectors}")
        if sparse_zero_vectors:
            diagnostics.append(f"sparse_zero_vectors:{sparse_zero_vectors}")

        embedding_meta: dict[str, Any] = {
            "provider_id": provider.provider_id,
            "model_id": provider.model_id,
            "version": provider.version,
            "dimensions": batch.dimensions if batch is not None else provider.dimensions,
        }
        if self._provider is None:
            embedding_meta.update({
                "ngram_min": config.ngram_min,
                "ngram_max": config.ngram_max,
                "max_features": config.max_features,
            })

        coverage = {
            "top_level_messages": len(snapshot.messages),
            "owners_scanned": owners_scanned,
            "text_eligible": text_eligible,
            "text_analyzed": len(items),
            "text_blank": blank,
            "text_placeholder": placeholder,
            "text_short": short,
            "text_truncated": text_truncated,
            "items_truncated": items_truncated,
            "unique_texts": len({item.embedding_text for item in items}),
            "zero_vectors": zero_vectors,
            "sparse_zero_vectors": sparse_zero_vectors,
            "skipped_dimensions": skipped_dimensions,
            "exact_groups": exact_group_count,
            "exact_pairs_excluded": exact_pairs_excluded,
            "comparisons": comparisons,
            "comparisons_truncated": comparisons_truncated,
            "candidates_found": len(ordered),
            "candidates_returned": len(candidates),
            "candidates_truncated": candidates_truncated,
            "evidence_ids_returned": min(len(analyzed_ids), config.max_evidence_ids),
            "evidence_ids_truncated": evidence_truncated,
        }
        output = {
            "analyzer": self.analyzer_id,
            "version": self.version,
            "config": {
                "min_text_chars": config.min_text_chars,
                "max_text_chars": config.max_text_chars,
                "max_items": config.max_items,
                "top_k": config.top_k,
                "min_similarity": config.min_similarity,
                "time_window_days": config.time_window_days,
                "max_candidates": config.max_candidates,
                "max_evidence_ids": config.max_evidence_ids,
                "max_comparisons": config.max_comparisons,
                "max_postings_per_dimension": config.max_postings_per_dimension,
                "embedding": embedding_meta,
            },
            "coverage": coverage,
            "candidates": candidates,
        }
        return AnalysisResult(
            output=output,
            evidence_ids=tuple(analyzed_ids[:config.max_evidence_ids]),
            diagnostics=tuple(diagnostics),
        )

    @staticmethod
    def _retrieve(
        items: list[_Occurrence],
        vectors: list[tuple[float, ...]],
        config: _Config,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> tuple[dict[tuple[str, str], dict[str, Any]], int, bool, int, int]:
        full_sparse = [
            [(dimension, value) for dimension, value in enumerate(vector) if value]
            for vector in vectors
        ]
        postings: dict[int, list[tuple[int, float]]] = {}
        for index, entries in enumerate(full_sparse):
            for dimension, value in entries:
                postings.setdefault(dimension, []).append((index, value))
        skipped_dimensions = 0
        if config.max_postings_per_dimension:
            kept = {
                dimension: entries
                for dimension, entries in postings.items()
                if len(entries) <= config.max_postings_per_dimension
            }
            skipped_dimensions = len(postings) - len(kept)
            postings = kept
        sparse = [
            [(dimension, value) for dimension, value in entries if dimension in postings]
            for entries in full_sparse
        ]
        norms = [
            math.sqrt(math.fsum(value * value for dimension, value in entries))
            for entries in sparse
        ]
        sparse_zero_vectors = sum(1 for norm in norms if norm == 0.0)

        pair_map: dict[tuple[str, str], dict[str, Any]] = {}
        comparisons = 0
        last_check = 0
        truncated = False
        window_seconds = config.time_window_days * 86400
        total = len(items)

        for index, item in enumerate(items):
            if index % 32 == 0:
                cancellation.check()
            if norms[index] == 0.0:
                continue
            scores: dict[int, float] = {}
            for dimension, weight in sparse[index]:
                entries = postings[dimension]
                comparisons += len(entries)
                if comparisons - last_check >= 250_000:
                    last_check = comparisons
                    cancellation.check()
                if comparisons > config.max_comparisons:
                    truncated = True
                    break
                for other_index, other_weight in entries:
                    if other_index == index:
                        continue
                    scores[other_index] = scores.get(other_index, 0.0) + weight * other_weight
            if truncated:
                break
            filtered: list[tuple[int, float]] = []
            for other_index, dot in scores.items():
                if items[other_index].text == item.text:
                    continue
                if window_seconds:
                    distance = abs((items[other_index].sent_at - item.sent_at).total_seconds())
                    if distance > window_seconds:
                        continue
                similarity = dot / (norms[index] * norms[other_index])
                if similarity < config.min_similarity:
                    continue
                filtered.append((other_index, similarity))
            best = heapq.nsmallest(
                config.top_k,
                filtered,
                key=lambda pair: (-pair[1], items[pair[0]].evidence_id),
            )
            for rank, (other_index, similarity) in enumerate(best, start=1):
                other = items[other_index]
                if (item.sent_at, item.evidence_id) <= (other.sent_at, other.evidence_id):
                    left, right = item, other
                else:
                    left, right = other, item
                key = (left.evidence_id, right.evidence_id)
                rounded = round(similarity, 6)
                distance = int(round(abs((other.sent_at - item.sent_at).total_seconds())))
                existing = pair_map.get(key)
                if existing is None:
                    pair_map[key] = {
                        "left_evidence_id": key[0],
                        "right_evidence_id": key[1],
                        "similarity": rounded,
                        "rank": rank,
                        "time_distance_seconds": distance,
                    }
                else:
                    if rounded > existing["similarity"]:
                        existing["similarity"] = rounded
                    if rank < existing["rank"]:
                        existing["rank"] = rank
                    if distance < existing["time_distance_seconds"]:
                        existing["time_distance_seconds"] = distance
            if index % 64 == 0 and total:
                progress(0.6 + 0.35 * (index + 1) / total, "retrieving embedding candidates")
        return pair_map, comparisons, truncated, skipped_dimensions, sparse_zero_vectors
