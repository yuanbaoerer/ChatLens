"""Aggregate metrics for frozen-pair adjudication and semantic clusters.

All rates return ``None`` for undefined denominators. Gold ``uncertain`` pairs
stay out of precision/recall denominators and are reported separately; an
unsafe merge on one is still counted. This keeps "not enough evidence" from
being scored as a correct split while preserving visibility of risky merges.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from analytics.evaluation.baselines import PairPrediction, PairPredictionStatus
from analytics.evaluation.pairs import LabeledPair, PairLabel

_STATUSES = tuple(status.value for status in PairPredictionStatus)


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _f1(precision: float | None, recall: float | None) -> float | None:
    if precision is None or recall is None or precision + recall == 0:
        return None
    return 2 * precision * recall / (precision + recall)


@dataclass(frozen=True)
class PairMetrics:
    """Binary duplicate quality plus label-level confusion and false merges."""

    pair_count: int
    decidable_pairs: int
    gold_duplicates: int
    gold_non_duplicates: int
    gold_uncertain: int
    true_duplicates: int
    false_merges: int
    true_distinct: int
    false_splits: int
    uncertain_on_duplicates: int
    uncertain_on_non_duplicates: int
    unsafe_merges_on_uncertain: int
    precision: float | None
    recall: float | None
    f1: float | None
    false_merge_rate: float | None
    false_merge_rate_on_updates: float | None
    false_merge_rate_on_contradictions: float | None
    confusion: Mapping[str, Mapping[str, int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "confusion",
            {
                label: dict(counts)
                for label, counts in self.confusion.items()
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair_count": self.pair_count,
            "decidable_pairs": self.decidable_pairs,
            "gold_duplicates": self.gold_duplicates,
            "gold_non_duplicates": self.gold_non_duplicates,
            "gold_uncertain": self.gold_uncertain,
            "true_duplicates": self.true_duplicates,
            "false_merges": self.false_merges,
            "true_distinct": self.true_distinct,
            "false_splits": self.false_splits,
            "uncertain_on_duplicates": self.uncertain_on_duplicates,
            "uncertain_on_non_duplicates": self.uncertain_on_non_duplicates,
            "unsafe_merges_on_uncertain": self.unsafe_merges_on_uncertain,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
            "false_merge_rate": self.false_merge_rate,
            "false_merge_rate_on_updates": self.false_merge_rate_on_updates,
            "false_merge_rate_on_contradictions": self.false_merge_rate_on_contradictions,
            "confusion": {
                label: dict(self.confusion[label])
                for label in sorted(self.confusion)
            },
        }


def _prediction_map(
    predictions: Mapping[str, PairPrediction] | Iterable[PairPrediction],
) -> dict[str, PairPrediction]:
    if isinstance(predictions, Mapping):
        items = predictions.items()
        result: dict[str, PairPrediction] = {}
        for key, value in items:
            if not isinstance(key, str) or not key:
                raise ValueError("prediction keys must be non-empty strings")
            if not isinstance(value, PairPrediction):
                raise TypeError("prediction values must be PairPrediction")
            if value.pair_id != key:
                raise ValueError("prediction pair_id does not match its mapping key")
            result[key] = value
        return result
    result = {}
    for value in predictions:
        if not isinstance(value, PairPrediction):
            raise TypeError("predictions must contain PairPrediction values")
        if value.pair_id in result:
            raise ValueError(f"duplicate prediction for pair: {value.pair_id}")
        result[value.pair_id] = value
    return result


def evaluate_pair_predictions(
    pairs: Iterable[LabeledPair],
    predictions: Mapping[str, PairPrediction] | Iterable[PairPrediction],
) -> PairMetrics:
    """Score duplicate/different/uncertain predictions against gold labels."""
    selected = list(pairs)
    if not selected:
        raise ValueError("pairs must not be empty")
    if any(not isinstance(pair, LabeledPair) for pair in selected):
        raise TypeError("pairs must contain LabeledPair values")
    lookup = _prediction_map(predictions)
    expected = {pair.pair_id for pair in selected}
    missing = expected - set(lookup)
    if missing:
        raise ValueError(f"missing predictions for pairs: {sorted(missing)[:5]}")
    extra = set(lookup) - expected
    if extra:
        raise ValueError(f"predictions for unknown pairs: {sorted(extra)[:5]}")

    confusion: dict[str, dict[str, int]] = {
        label.value: {status: 0 for status in _STATUSES}
        for label in PairLabel
    }
    gold_duplicates = 0
    gold_non_duplicates = 0
    gold_uncertain = 0
    true_duplicates = 0
    false_merges = 0
    true_distinct = 0
    false_splits = 0
    uncertain_on_duplicates = 0
    uncertain_on_non_duplicates = 0
    unsafe_merges_on_uncertain = 0
    update_total = 0
    update_merges = 0
    contradiction_total = 0
    contradiction_merges = 0

    for pair in selected:
        prediction = lookup[pair.pair_id]
        status = prediction.status
        confusion[pair.label.value][status.value] += 1
        if pair.label is PairLabel.uncertain:
            gold_uncertain += 1
            if status is PairPredictionStatus.duplicate:
                unsafe_merges_on_uncertain += 1
            continue
        if pair.label is PairLabel.duplicate:
            gold_duplicates += 1
            if status is PairPredictionStatus.duplicate:
                true_duplicates += 1
            elif status is PairPredictionStatus.distinct:
                false_splits += 1
            else:
                uncertain_on_duplicates += 1
            continue
        gold_non_duplicates += 1
        if status is PairPredictionStatus.duplicate:
            false_merges += 1
        elif status is PairPredictionStatus.distinct:
            true_distinct += 1
        else:
            uncertain_on_non_duplicates += 1
        if pair.label is PairLabel.same_event_update:
            update_total += 1
            if status is PairPredictionStatus.duplicate:
                update_merges += 1
        elif pair.label is PairLabel.contradiction:
            contradiction_total += 1
            if status is PairPredictionStatus.duplicate:
                contradiction_merges += 1

    precision = _rate(true_duplicates, true_duplicates + false_merges)
    recall = _rate(true_duplicates, gold_duplicates)
    return PairMetrics(
        pair_count=len(selected),
        decidable_pairs=gold_duplicates + gold_non_duplicates,
        gold_duplicates=gold_duplicates,
        gold_non_duplicates=gold_non_duplicates,
        gold_uncertain=gold_uncertain,
        true_duplicates=true_duplicates,
        false_merges=false_merges,
        true_distinct=true_distinct,
        false_splits=false_splits,
        uncertain_on_duplicates=uncertain_on_duplicates,
        uncertain_on_non_duplicates=uncertain_on_non_duplicates,
        unsafe_merges_on_uncertain=unsafe_merges_on_uncertain,
        precision=precision,
        recall=recall,
        f1=_f1(precision, recall),
        false_merge_rate=_rate(false_merges, gold_non_duplicates),
        false_merge_rate_on_updates=_rate(update_merges, update_total),
        false_merge_rate_on_contradictions=_rate(
            contradiction_merges,
            contradiction_total,
        ),
        confusion=confusion,
    )


def _components(
    edges: Iterable[tuple[str, str]],
) -> tuple[frozenset[str], ...]:
    adjacency: dict[str, set[str]] = {}
    for left, right in edges:
        if not isinstance(left, str) or not left or not isinstance(right, str) or not right:
            raise ValueError("cluster endpoints must be non-empty strings")
        if left == right:
            raise ValueError("cluster endpoints must be distinct")
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
    seen: set[str] = set()
    components: list[frozenset[str]] = []
    for start in sorted(adjacency):
        if start in seen:
            continue
        stack = [start]
        seen.add(start)
        members: set[str] = set()
        while stack:
            current = stack.pop()
            members.add(current)
            for neighbour in sorted(adjacency[current]):
                if neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        components.append(frozenset(members))
    return tuple(components)


def duplicate_components(
    pairs: Iterable[LabeledPair],
    predictions: Mapping[str, PairPrediction] | Iterable[PairPrediction] | None = None,
    *,
    source: str = "predicted",
) -> tuple[frozenset[str], ...]:
    """Build connected components from gold or predicted duplicate edges."""
    selected = list(pairs)
    if source == "gold":
        edges = [
            (pair.left_evidence_id, pair.right_evidence_id)
            for pair in selected
            if pair.label is PairLabel.duplicate
        ]
        return _components(edges)
    if source == "predicted":
        if predictions is None:
            raise ValueError("predictions are required for the predicted source")
        lookup = _prediction_map(predictions)
        edges = [
            (pair.left_evidence_id, pair.right_evidence_id)
            for pair in selected
            if lookup[pair.pair_id].status is PairPredictionStatus.duplicate
        ]
        return _components(edges)
    raise ValueError("source must be 'gold' or 'predicted'")


@dataclass(frozen=True)
class ClusterPurityMetrics:
    gold_clusters: int
    predicted_clusters: int
    gold_items: int
    predicted_items: int
    covered_items: int
    purity: float | None
    coverage: float | None

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "gold_clusters": self.gold_clusters,
            "predicted_clusters": self.predicted_clusters,
            "gold_items": self.gold_items,
            "predicted_items": self.predicted_items,
            "covered_items": self.covered_items,
            "purity": self.purity,
            "coverage": self.coverage,
        }


def cluster_purity(
    gold_clusters: Iterable[Iterable[str]],
    predicted_clusters: Iterable[Iterable[str]],
) -> ClusterPurityMetrics:
    """Weighted cluster purity; predicted items without a gold cluster count wrong."""
    gold: list[frozenset[str]] = []
    gold_member: dict[str, int] = {}
    for index, raw in enumerate(gold_clusters):
        members = frozenset(raw)
        if not members:
            raise ValueError("gold clusters must not be empty")
        for item in members:
            if not isinstance(item, str) or not item:
                raise ValueError("cluster members must be non-empty strings")
            if item in gold_member:
                raise ValueError(f"gold item appears in multiple clusters: {item}")
            gold_member[item] = index
        gold.append(members)
    predicted: list[frozenset[str]] = []
    predicted_items: set[str] = set()
    for raw in predicted_clusters:
        members = frozenset(raw)
        if not members:
            raise ValueError("predicted clusters must not be empty")
        for item in members:
            if not isinstance(item, str) or not item:
                raise ValueError("cluster members must be non-empty strings")
            if item in predicted_items:
                raise ValueError(f"predicted item appears in multiple clusters: {item}")
            predicted_items.add(item)
        predicted.append(members)
    gold_items = set(gold_member)
    if not predicted_items:
        return ClusterPurityMetrics(
            gold_clusters=len(gold),
            predicted_clusters=0,
            gold_items=len(gold_items),
            predicted_items=0,
            covered_items=0,
            purity=None,
            coverage=None,
        )
    correct = 0
    for members in predicted:
        overlap: dict[int, int] = {}
        for item in members:
            index = gold_member.get(item)
            if index is not None:
                overlap[index] = overlap.get(index, 0) + 1
        correct += max(overlap.values()) if overlap else 0
    covered = len(predicted_items & gold_items)
    return ClusterPurityMetrics(
        gold_clusters=len(gold),
        predicted_clusters=len(predicted),
        gold_items=len(gold_items),
        predicted_items=len(predicted_items),
        covered_items=covered,
        purity=correct / len(predicted_items),
        coverage=_rate(covered, len(gold_items)),
    )


def cluster_quality(
    pairs: Iterable[LabeledPair],
    predictions: Mapping[str, PairPrediction] | Iterable[PairPrediction],
) -> ClusterPurityMetrics:
    """Compare gold and predicted duplicate connected components."""
    selected = list(pairs)
    return cluster_purity(
        duplicate_components(selected, source="gold"),
        duplicate_components(selected, predictions, source="predicted"),
    )


@dataclass(frozen=True)
class LatencyMetrics:
    samples: int
    mean_ms: float | None
    p50_ms: float | None
    p95_ms: float | None

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "samples": self.samples,
            "mean_ms": self.mean_ms,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
        }


def _percentile(ordered: list[float], fraction: float) -> float | None:
    if not ordered:
        return None
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[min(index, len(ordered) - 1)]


def latency_metrics(samples_ms: Iterable[float]) -> LatencyMetrics:
    values: list[float] = []
    for value in samples_ms:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or value < 0
        ):
            raise ValueError("latency samples must be non-negative finite numbers")
        values.append(float(value))
    if not values:
        return LatencyMetrics(samples=0, mean_ms=None, p50_ms=None, p95_ms=None)
    ordered = sorted(values)
    return LatencyMetrics(
        samples=len(ordered),
        mean_ms=sum(ordered) / len(ordered),
        p50_ms=_percentile(ordered, 0.50),
        p95_ms=_percentile(ordered, 0.95),
    )
