"""Evidence-backed topic labels with counts computed from explicit assignments.

The generation provider only assigns topic labels to evidence IDs inside a
bounded chunk. The code validates every ID, merges identical labels across
chunks, and computes counts as the number of distinct assigned evidence IDs.
The model never supplies counts, quotes or numeric claims.

This is a typed composer, not a service analyzer yet; CL-11/CL-12 own GUI and
full report wiring.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any

from analytics.analyzer import Cancellation, ProgressReporter
from analytics.models import Snapshot
from analytics.prompts import (
    TOPIC_SCHEMA,
    build_topic_messages,
    topic_prompt_hashes,
    topic_prompt_versions,
)
from analytics.privacy import REDACTION_VERSION, redact_text
from analytics.providers.generation import (
    GenerationBudgetExceeded,
    GenerationConfigurationError,
    GenerationError,
    GenerationProvider,
    GenerationRequest,
    ProviderDisabled,
    TokenUsage,
)
from analytics.reporting.context import (
    chunk_evidence_ids,
    chunk_report_items,
    collect_report_items,
)

_DIGIT_RE = re.compile(r"\d")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_ANALYZER_METRIC_KEYS = frozenset({
    "confirmed_duplicate_occurrences",
    "text_duplicate_occurrences",
    "link_duplicate_occurrences",
    "short_phrase_duplicate_occurrences",
    "exact_pairs_excluded",
    "candidates_found",
    "review_required_duplicate_occurrences",
    "messages_analyzed",
    "active_days",
    "unique_senders",
    "clusters",
    "review_required_clusters",
    "bridge_edges",
    "deferred_edges",
    "uncertain_edges",
})
_MAX_LABEL_CHARS = 80


class TopicError(RuntimeError):
    """Base class for topic composition failures."""


class TopicInputError(TopicError):
    """Raised when composer configuration or input is invalid."""


class TopicGroundingError(TopicError):
    """Raised when a provider topic is not grounded in chunk evidence."""


@dataclass(frozen=True)
class TopicConfig:
    max_chunk_tokens: int = 1200
    max_chunks: int = 12
    max_messages_per_chunk: int = 150
    max_message_chars: int = 400
    overlap_messages: int = 1
    max_output_tokens: int = 600
    temperature: float = 0.2
    max_topics: int = 10
    max_evidence_ids_per_topic: int = 50
    max_evidence_ids: int = 5000
    redact_terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name, value, minimum, maximum in (
            ("max_chunk_tokens", self.max_chunk_tokens, 64, 100_000),
            ("max_chunks", self.max_chunks, 1, 1000),
            ("max_messages_per_chunk", self.max_messages_per_chunk, 1, 1000),
            ("max_message_chars", self.max_message_chars, 1, 5000),
            ("overlap_messages", self.overlap_messages, 0, 10),
            ("max_output_tokens", self.max_output_tokens, 1, 100_000),
            ("max_topics", self.max_topics, 1, 50),
            ("max_evidence_ids_per_topic", self.max_evidence_ids_per_topic, 1, 200),
            ("max_evidence_ids", self.max_evidence_ids, 1, 100_000),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise TopicInputError(f"{name} must be between {minimum} and {maximum}")
        if (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not 0.0 <= float(self.temperature) <= 2.0
        ):
            raise TopicInputError("temperature must be between 0 and 2")
        if self.overlap_messages >= self.max_messages_per_chunk:
            raise TopicInputError("overlap_messages must be smaller than max_messages_per_chunk")
        if isinstance(self.redact_terms, str) or not isinstance(self.redact_terms, Sequence):
            raise TopicInputError("redact_terms must be a sequence of strings")
        cleaned: list[str] = []
        for term in self.redact_terms:
            if not isinstance(term, str):
                raise TopicInputError("redact_terms must contain only strings")
            stripped = term.strip()
            if not 2 <= len(stripped) <= 64:
                raise TopicInputError("redact_terms entries must be 2..64 characters")
            if stripped not in cleaned:
                cleaned.append(stripped)
        if len(cleaned) > 200:
            raise TopicInputError("redact_terms must contain at most 200 entries")
        object.__setattr__(self, "redact_terms", tuple(cleaned))


@dataclass(frozen=True)
class TopicResult:
    topics: tuple[Mapping[str, Any], ...]
    coverage: Mapping[str, Any]
    usage: TokenUsage
    diagnostics: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    prompt_versions: Mapping[str, str]
    prompt_hashes: Mapping[str, str] = field(default_factory=dict)
    model_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "topics", tuple(MappingProxyType(dict(item)) for item in self.topics))
        object.__setattr__(self, "coverage", MappingProxyType(dict(self.coverage)))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "prompt_versions", MappingProxyType(dict(self.prompt_versions)))
        object.__setattr__(self, "prompt_hashes", MappingProxyType(dict(self.prompt_hashes)))
        object.__setattr__(self, "model_ids", tuple(self.model_ids))
        if not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")

    def to_dict(self) -> dict[str, Any]:
        return {
            "topics": [dict(item) for item in self.topics],
            "coverage": dict(self.coverage),
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "diagnostics": list(self.diagnostics),
            "evidence_ids": list(self.evidence_ids),
            "prompt_versions": dict(self.prompt_versions),
            "prompt_hashes": dict(self.prompt_hashes),
            "model_ids": list(self.model_ids),
        }


@dataclass
class _TopicState:
    label: str
    evidence_ids: set[str] = field(default_factory=set)
    chunk_indexes: set[int] = field(default_factory=set)
    first_seen: datetime | None = None
    last_seen: datetime | None = None


def _add_usage(left: TokenUsage, right: TokenUsage) -> TokenUsage:
    return TokenUsage(
        left.input_tokens + right.input_tokens,
        left.output_tokens + right.output_tokens,
    )


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def _topic_id(snapshot: Snapshot, key: str) -> str:
    secret = f"topic-analysis:{snapshot.snapshot_id}".encode("utf-8")
    digest = hmac.new(secret, key.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"topic:{digest}"


def _normalize_label(label: Any) -> str:
    if not isinstance(label, str):
        raise TopicGroundingError("topic label must be a string")
    normalized = " ".join(unicodedata.normalize("NFKC", label).split())
    if not normalized:
        raise TopicGroundingError("topic label must not be empty")
    if len(normalized) > _MAX_LABEL_CHARS:
        raise TopicGroundingError("topic label exceeds the length limit")
    if _CONTROL_RE.search(normalized):
        raise TopicGroundingError("topic label contains control characters")
    if _DIGIT_RE.search(normalized):
        raise TopicGroundingError("topic label must not contain numbers")
    if redact_text(normalized, max_chars=len(normalized) + 1) != normalized:
        raise TopicGroundingError("topic label contains a sensitive pattern")
    return normalized


def _stats_block(
    snapshot: Snapshot,
    analyzer_outputs: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    by_kind = Counter(message.kind for message in snapshot.messages)
    stats: dict[str, Any] = {
        "top_level_messages": len(snapshot.messages),
        "forward_child_messages": snapshot.coverage.forward_child_count,
        "by_kind": {kind: by_kind[kind] for kind in sorted(by_kind)},
        "timezone": snapshot.timezone,
        "earliest_at": _iso(snapshot.coverage.earliest_at),
        "latest_at": _iso(snapshot.coverage.latest_at),
    }
    metrics: dict[str, dict[str, Any]] = {}
    for analyzer_id in sorted(analyzer_outputs or {}):
        output = analyzer_outputs[analyzer_id]
        if not isinstance(output, Mapping):
            continue
        coverage = output.get("coverage")
        if not isinstance(coverage, Mapping):
            continue
        selected = {
            key: value
            for key, value in coverage.items()
            if key in _ANALYZER_METRIC_KEYS and isinstance(value, (int, float, bool))
        }
        if selected:
            metrics[str(analyzer_id)] = selected
        if len(metrics) >= 10:
            break
    if metrics:
        stats["analyzer_metrics"] = metrics
    return stats


class TopicComposer:
    """Label topics from bounded chunks and count explicit evidence assignments."""

    def __init__(
        self,
        provider: GenerationProvider,
        config: TopicConfig | None = None,
    ) -> None:
        if not hasattr(provider, "generate"):
            raise TopicInputError("provider must implement generate")
        if config is not None and not isinstance(config, TopicConfig):
            raise TypeError("config must be a TopicConfig or None")
        self.provider = provider
        self.config = config or TopicConfig()

    def compose(
        self,
        snapshot: Snapshot,
        analyzer_outputs: Mapping[str, Mapping[str, Any]] | None = None,
        *,
        cancellation: Cancellation | None = None,
        progress: ProgressReporter | None = None,
    ) -> TopicResult:
        if not isinstance(snapshot, Snapshot):
            raise TypeError("snapshot must be a Snapshot")
        if cancellation is not None:
            cancellation.check()
        items, payload_coverage = collect_report_items(
            snapshot,
            max_message_chars=self.config.max_message_chars,
            redact_terms=self.config.redact_terms,
        )
        if not items:
            diagnostics = ["empty_snapshot" if not snapshot.messages else "no_topic_content"]
            coverage = {
                **payload_coverage,
                "messages_available": 0,
                "messages_included": 0,
                "messages_truncated": 0,
                "chunks_available": 0,
                "chunks_processed": 0,
                "chunks_failed": 0,
                "chunks_truncated": False,
                "messages_assigned": 0,
                "messages_unassigned": 0,
                "topics_found": 0,
                "topics_returned": 0,
                "topics_truncated": 0,
                "evidence_ids_returned": 0,
                "evidence_ids_truncated": 0,
                "provider_calls": 0,
                "redaction": REDACTION_VERSION,
                "prompt_versions": topic_prompt_versions(),
                "analyzer_outputs": sorted(analyzer_outputs or {}),
            }
            return TopicResult(
                topics=(),
                coverage=coverage,
                usage=TokenUsage(),
                diagnostics=tuple(diagnostics),
                evidence_ids=(),
                prompt_versions=topic_prompt_versions(),
                prompt_hashes=topic_prompt_hashes(),
                model_ids=(),
            )

        chunks, chunk_coverage = chunk_report_items(
            items,
            max_chunk_tokens=self.config.max_chunk_tokens,
            max_chunks=self.config.max_chunks,
            max_messages_per_chunk=self.config.max_messages_per_chunk,
            overlap_messages=self.config.overlap_messages,
        )
        stats = _stats_block(snapshot, analyzer_outputs)
        sent_by_id: dict[str, datetime] = {}
        for item in items:
            evidence_id = item.get("evidence_id")
            sent_at = item.get("sent_at")
            if isinstance(evidence_id, str) and isinstance(sent_at, str):
                try:
                    sent_by_id[evidence_id] = datetime.fromisoformat(sent_at)
                except ValueError:
                    continue
        included_ids = {
            item["evidence_id"]
            for chunk in chunks
            for item in chunk
            if isinstance(item.get("evidence_id"), str)
        }

        topics_by_key: dict[str, _TopicState] = {}
        usage = TokenUsage()
        model_ids: list[str] = []
        total_chunks = len(chunks)
        succeeded_chunks = 0
        failed_chunks = 0
        chunk_failure_diagnostics: list[str] = []
        last_chunk_error: GenerationError | None = None

        for chunk_index, chunk in enumerate(chunks):
            if cancellation is not None:
                cancellation.check()
            human_index = chunk_index + 1
            if progress is not None:
                progress(
                    0.20 + 0.65 * (chunk_index / total_chunks),
                    f"extracting topics chunk {human_index}/{total_chunks}",
                )
            try:
                request = GenerationRequest(
                    messages=build_topic_messages(stats, chunk),
                    response_schema=TOPIC_SCHEMA,
                    max_output_tokens=self.config.max_output_tokens,
                    temperature=self.config.temperature,
                    metadata={"purpose": "topics"},
                )
                response = self.provider.generate(request, cancellation)
                usage = _add_usage(usage, response.usage)
                model_ids.append(response.model_id)
                allowed = chunk_evidence_ids(chunk)
                raw_topics = response.output.get("topics")
                if not isinstance(raw_topics, list) or not raw_topics:
                    raise TopicGroundingError("provider returned no topics")
                parsed_topics: list[tuple[str, set[str]]] = []
                for raw_topic in raw_topics:
                    if not isinstance(raw_topic, Mapping):
                        raise TopicGroundingError("topic entry must be a mapping")
                    label = _normalize_label(raw_topic.get("label"))
                    evidence = raw_topic.get("evidence_ids")
                    if not isinstance(evidence, list) or not evidence:
                        raise TopicGroundingError("topic has no evidence IDs")
                    if len(evidence) > 30:
                        raise TopicGroundingError("topic has too many evidence IDs")
                    evidence_ids: set[str] = set()
                    for evidence_id in evidence:
                        if not isinstance(evidence_id, str) or not evidence_id:
                            raise TopicGroundingError("topic evidence IDs must be non-empty strings")
                        if evidence_id not in allowed:
                            raise TopicGroundingError("topic cites evidence outside its chunk")
                        evidence_ids.add(evidence_id)
                    parsed_topics.append((label, evidence_ids))
                for label, evidence_ids in parsed_topics:
                    key = label.casefold()
                    state = topics_by_key.get(key)
                    if state is None:
                        state = _TopicState(label=label)
                        topics_by_key[key] = state
                    state.chunk_indexes.add(chunk_index)
                    for evidence_id in evidence_ids:
                        state.evidence_ids.add(evidence_id)
                        sent_at = sent_by_id.get(evidence_id)
                        if sent_at is not None:
                            if state.first_seen is None or sent_at < state.first_seen:
                                state.first_seen = sent_at
                            if state.last_seen is None or sent_at > state.last_seen:
                                state.last_seen = sent_at
                succeeded_chunks += 1
            except GenerationError as error:
                if (
                    total_chunks == 1
                    or isinstance(
                        error,
                        (GenerationConfigurationError, ProviderDisabled, GenerationBudgetExceeded),
                    )
                ):
                    raise
                failed_chunks += 1
                last_chunk_error = error
                chunk_failure_diagnostics.append(f"chunk_failed:{human_index}:{type(error).__name__}")
            if progress is not None:
                progress(
                    0.20 + 0.65 * (human_index / total_chunks),
                    f"extracting topics chunk {human_index}/{total_chunks}",
                )

        if succeeded_chunks == 0 and last_chunk_error is not None:
            raise last_chunk_error
        ordered = sorted(
            topics_by_key.items(),
            key=lambda item: (-len(item[1].evidence_ids), -len(item[1].chunk_indexes), item[0]),
        )
        shown = ordered[: self.config.max_topics]
        topics_truncated = len(ordered) - len(shown)
        topic_payloads: list[dict[str, Any]] = []
        all_evidence: set[str] = set()
        for key, state in shown:
            all_evidence.update(state.evidence_ids)
            ordered_evidence = sorted(
                state.evidence_ids,
                key=lambda evidence_id: (
                    sent_by_id[evidence_id].timestamp() if evidence_id in sent_by_id else math.inf,
                    evidence_id,
                ),
            )
            shown_evidence = ordered_evidence[: self.config.max_evidence_ids_per_topic]
            topic_payloads.append({
                "topic_id": _topic_id(snapshot, key),
                "label": state.label,
                "count": len(state.evidence_ids),
                "evidence_ids": shown_evidence,
                "evidence_ids_truncated": len(ordered_evidence) - len(shown_evidence),
                "chunk_count": len(state.chunk_indexes),
                "first_seen": _iso(state.first_seen),
                "last_seen": _iso(state.last_seen),
            })
        assigned = {
            evidence_id
            for _, state in shown
            for evidence_id in state.evidence_ids
        }
        messages_assigned = len(assigned & included_ids)
        messages_unassigned = max(0, len(included_ids) - messages_assigned)
        sorted_evidence = sorted(all_evidence)
        evidence_truncated = max(0, len(sorted_evidence) - self.config.max_evidence_ids)
        diagnostics: list[str] = []
        if chunk_coverage["messages_truncated"]:
            diagnostics.append(f"messages_truncated:{chunk_coverage['messages_truncated']}")
        if chunk_coverage["chunks_truncated"]:
            diagnostics.append("chunks_truncated")
        if chunk_coverage["oversized_chunks"]:
            diagnostics.append(f"oversized_chunks:{chunk_coverage['oversized_chunks']}")
        if payload_coverage["messages_payload_truncated"]:
            diagnostics.append(
                f"messages_payload_truncated:{payload_coverage['messages_payload_truncated']}"
            )
        if payload_coverage["forward_truncated"]:
            diagnostics.append(f"forward_truncated:{payload_coverage['forward_truncated']}")
        if payload_coverage["replies_truncated"]:
            diagnostics.append(f"replies_truncated:{payload_coverage['replies_truncated']}")
        if topics_truncated:
            diagnostics.append(f"topics_truncated:{topics_truncated}")
        if evidence_truncated:
            diagnostics.append(f"evidence_ids_truncated:{evidence_truncated}")
        if failed_chunks:
            diagnostics.extend(chunk_failure_diagnostics)
            diagnostics.append(f"partial_chunk_failures:{failed_chunks}/{total_chunks}")
        if not topic_payloads:
            diagnostics.append("no_topics")

        coverage = {
            **payload_coverage,
            **chunk_coverage,
            "chunks_failed": failed_chunks,
            "topics_returned": len(topic_payloads),
            "topics_truncated": topics_truncated,
            "messages_assigned": messages_assigned,
            "messages_unassigned": messages_unassigned,
            "evidence_ids_returned": min(len(sorted_evidence), self.config.max_evidence_ids),
            "evidence_ids_truncated": evidence_truncated,
            "provider_calls": len(chunks),
            "redaction": REDACTION_VERSION,
            "prompt_versions": topic_prompt_versions(),
            "analyzer_outputs": sorted(analyzer_outputs or {}),
        }
        return TopicResult(
            topics=tuple(topic_payloads),
            coverage=coverage,
            usage=usage,
            diagnostics=tuple(diagnostics),
            evidence_ids=tuple(sorted_evidence[: self.config.max_evidence_ids]),
            prompt_versions=topic_prompt_versions(),
            prompt_hashes=topic_prompt_hashes(),
            model_ids=tuple(dict.fromkeys(model_ids)),
        )
