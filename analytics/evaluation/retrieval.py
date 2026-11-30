"""Candidate recall measurement for synthetic or authorized labeled pairs.

Candidate recall is tracked separately from semantic adjudication: a labeled
pair counts as retrieved when it appears in the candidate set with rank <= K.
Because the analyzer emits each unordered pair once with its best directional
rank, this is symmetric candidate Recall@K, not per-query Recall@K.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RetrievalMetrics:
    """Bounded candidate metrics; ``None`` means an undefined denominator."""

    k: int
    labeled_pairs: int
    retrieved_pairs: int
    retrieved_at_k: int
    matched_at_k: int
    recall_at_k: float | None
    precision_at_k: float | None

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "k": self.k,
            "labeled_pairs": self.labeled_pairs,
            "retrieved_pairs": self.retrieved_pairs,
            "retrieved_at_k": self.retrieved_at_k,
            "matched_at_k": self.matched_at_k,
            "recall_at_k": self.recall_at_k,
            "precision_at_k": self.precision_at_k,
        }


def _pair_key(left: Any, right: Any) -> tuple[str, str]:
    if not isinstance(left, str) or not left:
        raise ValueError("pair endpoints must be non-empty strings")
    if not isinstance(right, str) or not right:
        raise ValueError("pair endpoints must be non-empty strings")
    if left == right:
        raise ValueError("pair endpoints must reference distinct messages")
    return (left, right) if left < right else (right, left)


def _candidate_ranks(candidates: Any) -> dict[tuple[str, str], int]:
    if isinstance(candidates, Mapping):
        candidates = candidates.get("candidates", ())
    if isinstance(candidates, (str, bytes)) or not isinstance(candidates, Iterable):
        raise TypeError("candidates must be an iterable or a retrieval output mapping")
    ranks: dict[tuple[str, str], int] = {}
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            raise TypeError("each candidate must be a mapping")
        key = _pair_key(
            candidate.get("left_evidence_id"),
            candidate.get("right_evidence_id"),
        )
        rank = candidate.get("rank")
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            raise ValueError("candidate rank must be a positive integer")
        previous = ranks.get(key)
        if previous is None or rank < previous:
            ranks[key] = rank
    return ranks


def evaluate_retrieval(
    candidates: Any,
    labeled_pairs: Iterable[tuple[str, str]],
    *,
    k: int = 5,
) -> RetrievalMetrics:
    """Measure symmetric candidate recall and labeled precision at ``k``."""
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ValueError("k must be a positive integer")
    if isinstance(labeled_pairs, (str, bytes)) or not isinstance(labeled_pairs, Iterable):
        raise TypeError("labeled_pairs must be an iterable of pairs")
    labels: set[tuple[str, str]] = set()
    for pair in labeled_pairs:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError("labeled pairs must be two-item tuples or lists")
        labels.add(_pair_key(pair[0], pair[1]))

    ranks = _candidate_ranks(candidates)
    retrieved_at_k = sum(1 for rank in ranks.values() if rank <= k)
    matched_at_k = sum(1 for label in labels if ranks.get(label, k + 1) <= k)
    recall = matched_at_k / len(labels) if labels else None
    precision = matched_at_k / retrieved_at_k if retrieved_at_k else None
    return RetrievalMetrics(
        k=k,
        labeled_pairs=len(labels),
        retrieved_pairs=len(ranks),
        retrieved_at_k=retrieved_at_k,
        matched_at_k=matched_at_k,
        recall_at_k=recall,
        precision_at_k=precision,
    )
