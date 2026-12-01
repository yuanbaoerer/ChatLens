"""Deterministic evaluation harness for the four CL-13 baselines.

The harness runs each baseline over exactly the same frozen pairs, records
partial failures as ``uncertain`` predictions, and emits aggregate-only JSON.
It never serializes message text, evidence IDs, sender data or provider
payloads. Repeated runs are optional and reported as a consistency rate.
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Callable

from analytics.analyzer import AnalysisCancelled, Cancellation
from analytics.evaluation.baselines import (
    PairBaseline,
    PairPrediction,
    PairPredictionStatus,
)
from analytics.evaluation.metrics import (
    ClusterPurityMetrics,
    LatencyMetrics,
    PairMetrics,
    cluster_quality,
    evaluate_pair_predictions,
    latency_metrics,
)
from analytics.evaluation.pairs import EvaluationDataset, EvaluationSplit
from analytics.evaluation.retrieval import RetrievalMetrics, evaluate_retrieval
from analytics.providers.generation import TokenUsage


@dataclass(frozen=True)
class TokenPricing:
    """Optional caller-supplied prices; no vendor prices are hardcoded."""

    input_usd_per_million: float
    output_usd_per_million: float

    def __post_init__(self) -> None:
        for name in ("input_usd_per_million", "output_usd_per_million"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative finite number")

    def cost_usd(self, usage: TokenUsage) -> float:
        return (
            usage.input_tokens * float(self.input_usd_per_million) / 1_000_000
            + usage.output_tokens * float(self.output_usd_per_million) / 1_000_000
        )


@dataclass(frozen=True)
class BaselineEvaluation:
    baseline_id: str
    config: Mapping[str, Any]
    pair_metrics: PairMetrics
    cluster_metrics: ClusterPurityMetrics
    latency: LatencyMetrics
    runs: int
    repeated_run_consistency: float | None
    provider_calls: int
    usage: TokenUsage
    calls_per_1k_messages: float | None
    input_tokens_per_1k_messages: float | None
    output_tokens_per_1k_messages: float | None
    estimated_cost_usd: float | None
    estimated_cost_usd_per_1k_messages: float | None
    errors: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "config", dict(self.config))
        object.__setattr__(self, "errors", dict(self.errors))

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_id": self.baseline_id,
            "config": dict(self.config),
            "pair_metrics": self.pair_metrics.to_dict(),
            "cluster_metrics": self.cluster_metrics.to_dict(),
            "latency": self.latency.to_dict(),
            "runs": self.runs,
            "repeated_run_consistency": self.repeated_run_consistency,
            "provider_calls": self.provider_calls,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "calls_per_1k_messages": self.calls_per_1k_messages,
            "input_tokens_per_1k_messages": self.input_tokens_per_1k_messages,
            "output_tokens_per_1k_messages": self.output_tokens_per_1k_messages,
            "estimated_cost_usd": self.estimated_cost_usd,
            "estimated_cost_usd_per_1k_messages": self.estimated_cost_usd_per_1k_messages,
            "errors": {key: self.errors[key] for key in sorted(self.errors)},
        }


@dataclass(frozen=True)
class EvaluationReport:
    split: EvaluationSplit
    retrieval: RetrievalMetrics | None
    pair_count: int
    message_count: int
    dataset: Mapping[str, Any]
    baselines: tuple[BaselineEvaluation, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "dataset", dict(self.dataset))
        object.__setattr__(self, "baselines", tuple(self.baselines))

    def to_dict(self) -> dict[str, Any]:
        return {
            "split": self.split.value,
            "dataset": dict(self.dataset),
            "pair_count": self.pair_count,
            "message_count": self.message_count,
            "retrieval": self.retrieval.to_dict() if self.retrieval is not None else None,
            "baselines": [baseline.to_dict() for baseline in self.baselines],
        }

    def to_json(self) -> str:
        """Deterministic, aggregate-only JSON; safe to publish for synthetic data."""
        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )


def _per_1k(value: int, messages: int) -> float | None:
    return value / messages * 1000 if messages else None


def _run_once(
    baseline: PairBaseline,
    pairs: Sequence[Any],
    cancellation: Cancellation | None,
    clock: Callable[[], float],
) -> tuple[dict[str, PairPrediction], list[float]]:
    predictions: dict[str, PairPrediction] = {}
    latencies: list[float] = []
    for pair in pairs:
        started = clock()
        try:
            prediction = baseline.predict(pair, cancellation)
            if not isinstance(prediction, PairPrediction):
                raise TypeError("baseline returned a non-PairPrediction value")
            if prediction.pair_id != pair.pair_id:
                raise ValueError("baseline returned a prediction for the wrong pair")
        except AnalysisCancelled:
            raise
        except Exception as error:  # Partial provider failures stay visible.
            prediction = PairPrediction(
                pair_id=pair.pair_id,
                status=PairPredictionStatus.uncertain,
                relation="baseline_error",
                error_type=type(error).__name__,
                diagnostics=("exception",),
            )
        latencies.append(max(0.0, (clock() - started) * 1000.0))
        predictions[pair.pair_id] = prediction
    return predictions, latencies


def _consistency(
    runs: Sequence[Mapping[str, PairPrediction]],
) -> float | None:
    if len(runs) < 2:
        return None
    pair_ids = sorted(runs[0])
    if not pair_ids:
        return None
    stable = sum(
        1
        for pair_id in pair_ids
        if len({run[pair_id].status for run in runs}) == 1
    )
    return stable / len(pair_ids)


def run_evaluation(
    dataset: EvaluationDataset,
    baselines: Sequence[PairBaseline],
    *,
    split: EvaluationSplit = EvaluationSplit.holdout,
    k: int = 5,
    repeats: int = 1,
    pricing: TokenPricing | None = None,
    cancellation: Cancellation | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> EvaluationReport:
    """Run every baseline on the same frozen pairs and aggregate metrics."""
    if not isinstance(dataset, EvaluationDataset):
        raise TypeError("dataset must be an EvaluationDataset")
    if isinstance(baselines, (str, bytes)) or not isinstance(baselines, Sequence):
        raise TypeError("baselines must be a sequence")
    if not baselines:
        raise ValueError("at least one baseline is required")
    if len(baselines) > 16:
        raise ValueError("at most 16 baselines are supported")
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ValueError("k must be a positive integer")
    if isinstance(repeats, bool) or not isinstance(repeats, int) or not 1 <= repeats <= 10:
        raise ValueError("repeats must be an integer between 1 and 10")
    if pricing is not None and not isinstance(pricing, TokenPricing):
        raise TypeError("pricing must be a TokenPricing or None")
    if not isinstance(split, EvaluationSplit):
        raise TypeError("split must be an EvaluationSplit")
    if not callable(clock):
        raise TypeError("clock must be callable")

    pairs = dataset.pairs_for_split(split)
    if not pairs:
        raise ValueError(f"dataset has no pairs in split: {split.value}")
    seen_ids: set[str] = set()
    for baseline in baselines:
        if not isinstance(baseline, PairBaseline):
            raise TypeError("baselines must implement predict()")
        if not isinstance(baseline.baseline_id, str) or not baseline.baseline_id:
            raise ValueError("baseline_id must be a non-empty string")
        if baseline.baseline_id in seen_ids:
            raise ValueError(f"duplicate baseline_id: {baseline.baseline_id}")
        seen_ids.add(baseline.baseline_id)

    candidates = dataset.candidates(split)
    retrieval = (
        evaluate_retrieval(candidates, dataset.duplicate_pairs(split), k=k)
        if candidates
        else None
    )
    message_count = dataset.message_count(split)
    baseline_results: list[BaselineEvaluation] = []

    for baseline in baselines:
        runs: list[dict[str, PairPrediction]] = []
        latencies: list[float] = []
        for _ in range(repeats):
            predictions, elapsed = _run_once(
                baseline,
                pairs,
                cancellation,
                clock,
            )
            runs.append(predictions)
            latencies.extend(elapsed)
        primary = runs[0]
        pair_metrics = evaluate_pair_predictions(pairs, primary)
        cluster_metrics = cluster_quality(pairs, primary)
        usage = TokenUsage(
            sum(prediction.usage.input_tokens for run in runs for prediction in run.values()),
            sum(prediction.usage.output_tokens for run in runs for prediction in run.values()),
        )
        calls = sum(
            prediction.provider_calls
            for run in runs
            for prediction in run.values()
        )
        error_counts: dict[str, int] = {}
        for run in runs:
            for prediction in run.values():
                if prediction.error_type:
                    error_counts[prediction.error_type] = (
                        error_counts.get(prediction.error_type, 0) + 1
                    )
        estimated_cost = pricing.cost_usd(usage) if pricing is not None else None
        estimated_cost_per_1k = (
            estimated_cost / message_count * 1000
            if estimated_cost is not None and message_count
            else None
        )
        baseline_results.append(BaselineEvaluation(
            baseline_id=baseline.baseline_id,
            config=baseline.config,
            pair_metrics=pair_metrics,
            cluster_metrics=cluster_metrics,
            latency=latency_metrics(latencies),
            runs=repeats,
            repeated_run_consistency=_consistency(runs),
            provider_calls=calls,
            usage=usage,
            calls_per_1k_messages=_per_1k(calls, message_count),
            input_tokens_per_1k_messages=_per_1k(usage.input_tokens, message_count),
            output_tokens_per_1k_messages=_per_1k(usage.output_tokens, message_count),
            estimated_cost_usd=estimated_cost,
            estimated_cost_usd_per_1k_messages=estimated_cost_per_1k,
            errors=error_counts,
        ))

    return EvaluationReport(
        split=split,
        retrieval=retrieval,
        pair_count=len(pairs),
        message_count=message_count,
        dataset=dataset.to_metadata(),
        baselines=tuple(baseline_results),
    )


def export_evaluation_report(report: EvaluationReport) -> str:
    """Serialize aggregate metrics; the caller decides where it is safe to store."""
    if not isinstance(report, EvaluationReport):
        raise TypeError("report must be an EvaluationReport")
    return report.to_json()
