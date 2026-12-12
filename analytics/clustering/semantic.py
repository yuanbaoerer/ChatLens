"""Conservative semantic clustering over CL-07 candidates and CL-08 decisions.

The engine consumes bounded retrieval candidates, asks the opted-in decision
provider the atomic questions, and forms clusters only from accepted
``semantic_duplicate`` edges. It never merges clusters transitively on bridge
edges: joining a member requires an edge to the cluster's representative.
Conflict/update edges veto automatic duplicate counting and mark affected
clusters for review.

Output contains only evidence IDs, relation names, probabilities, timestamps
and cluster metadata; message text stays local and is redacted before provider
calls by the decision provider.
"""
from __future__ import annotations

import hashlib
import hmac
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from types import MappingProxyType
from typing import Any

from analytics.analyzer import Cancellation
from analytics.models import Snapshot
from analytics.privacy import redact_text
from analytics.providers.decision import (
    DecisionCandidate,
    DecisionCapabilities,
    DecisionPolicy,
    DecisionProvider,
    DecisionQuestion,
    DecisionRelation,
    DecisionStatus,
    evaluate_decision,
)
from analytics.providers.generation import TokenUsage

_REQUIRED_ORDER = (
    DecisionQuestion.same_event,
    DecisionQuestion.equivalent_claims,
    DecisionQuestion.new_material_claim,
    DecisionQuestion.contradiction,
)
_REQUIRED_QUESTIONS = frozenset(_REQUIRED_ORDER)
_FATAL_DECISION_ERRORS = frozenset({
    "DecisionBudgetExceeded",
    "DecisionAuthenticationError",
    "DecisionProviderDisabled",
})


class SemanticClusteringInputError(ValueError):
    """Raised when retrieval output or provider capabilities are invalid."""


class SemanticEdgeStatus(str, Enum):
    accepted = "accepted"
    rejected = "rejected"
    uncertain = "uncertain"
    deferred = "deferred"
    bridge_rejected = "bridge_rejected"


@dataclass(frozen=True)
class SemanticClusteringConfig:
    max_decisions: int = 200
    max_clusters: int = 1000
    max_member_ids: int = 1000
    max_evidence_ids: int = 5000
    max_edges: int = 1000
    decision_timeout: float | None = None
    redact_terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("max_decisions", "max_clusters", "max_member_ids", "max_evidence_ids", "max_edges"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100_000:
                raise ValueError(f"{name} must be an integer between 1 and 100000")
        if self.decision_timeout is not None:
            value = self.decision_timeout
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or value <= 0
            ):
                raise ValueError("decision_timeout must be a positive finite number or None")
        if isinstance(self.redact_terms, str) or not isinstance(self.redact_terms, Sequence):
            raise ValueError("redact_terms must be a sequence of strings")
        cleaned_terms: list[str] = []
        for term in self.redact_terms:
            if not isinstance(term, str):
                raise ValueError("redact_terms must contain only strings")
            stripped = term.strip()
            if not 2 <= len(stripped) <= 64:
                raise ValueError("redact_terms entries must be 2..64 characters")
            if stripped not in cleaned_terms:
                cleaned_terms.append(stripped)
        if len(cleaned_terms) > 200:
            raise ValueError("redact_terms must contain at most 200 entries")
        object.__setattr__(self, "redact_terms", tuple(cleaned_terms))


@dataclass(frozen=True)
class SemanticEdge:
    left_evidence_id: str
    right_evidence_id: str
    similarity: float
    status: SemanticEdgeStatus
    relation: DecisionRelation | None = None
    reason: str | None = None
    scores: Mapping[str, float] = field(default_factory=dict)
    rank: int | None = None
    time_distance_seconds: int | None = None
    provider_id: str | None = None
    model_id: str | None = None
    error_type: str | None = None

    def __post_init__(self) -> None:
        for name in ("left_evidence_id", "right_evidence_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if (
            isinstance(self.similarity, bool)
            or not isinstance(self.similarity, (int, float))
            or not math.isfinite(float(self.similarity))
        ):
            raise ValueError("similarity must be finite")
        if not isinstance(self.status, SemanticEdgeStatus):
            raise TypeError("status must be SemanticEdgeStatus")
        if self.relation is not None and not isinstance(self.relation, DecisionRelation):
            raise TypeError("relation must be DecisionRelation or None")
        if self.reason is not None and not isinstance(self.reason, str):
            raise TypeError("reason must be a string or None")
        if self.rank is not None and (
            isinstance(self.rank, bool) or not isinstance(self.rank, int) or self.rank < 1
        ):
            raise ValueError("rank must be a positive integer or None")
        if self.time_distance_seconds is not None and (
            isinstance(self.time_distance_seconds, bool)
            or not isinstance(self.time_distance_seconds, int)
            or self.time_distance_seconds < 0
        ):
            raise ValueError("time_distance_seconds must be a non-negative integer or None")
        scores: dict[str, float] = {}
        for question, value in self.scores.items():
            if not isinstance(question, str) or not question:
                raise ValueError("score keys must be non-empty strings")
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0.0 <= float(value) <= 1.0
            ):
                raise ValueError("score values must be probabilities")
            scores[question] = float(value)
        object.__setattr__(self, "scores", MappingProxyType(scores))

    def to_dict(self) -> dict[str, Any]:
        return {
            "left_evidence_id": self.left_evidence_id,
            "right_evidence_id": self.right_evidence_id,
            "similarity": self.similarity,
            "status": self.status.value,
            "relation": self.relation.value if self.relation is not None else None,
            "reason": self.reason,
            "scores": dict(self.scores),
            "rank": self.rank,
            "time_distance_seconds": self.time_distance_seconds,
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "error_type": self.error_type,
        }


@dataclass(frozen=True)
class SemanticCluster:
    cluster_id: str
    representative_evidence_id: str
    member_evidence_ids: tuple[str, ...]
    member_ids_truncated: bool
    occurrence_count: int
    unique_sender_count: int
    first_seen: str
    last_seen: str
    edge_count: int
    review_required: bool
    review_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "member_evidence_ids", tuple(self.member_evidence_ids))
        object.__setattr__(self, "review_reasons", tuple(self.review_reasons))
        if not self.cluster_id or not self.representative_evidence_id:
            raise ValueError("cluster identifiers must be non-empty")
        if self.occurrence_count < len(self.member_evidence_ids):
            raise ValueError("occurrence_count cannot be less than returned members")
        if self.occurrence_count < 2:
            raise ValueError("semantic clusters must contain at least two occurrences")
        if self.edge_count < 1:
            raise ValueError("semantic clusters must contain at least one accepted edge")

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "relation": DecisionRelation.semantic_duplicate.value,
            "representative_evidence_id": self.representative_evidence_id,
            "member_evidence_ids": list(self.member_evidence_ids),
            "member_ids_truncated": self.member_ids_truncated,
            "occurrence_count": self.occurrence_count,
            "unique_sender_count": self.unique_sender_count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "edge_count": self.edge_count,
            "review_required": self.review_required,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class SemanticClusteringResult:
    clusters: tuple[SemanticCluster, ...]
    edges: tuple[SemanticEdge, ...]
    coverage: Mapping[str, Any]
    diagnostics: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    provider_id: str | None = None
    model_id: str | None = None
    questions: tuple[str, ...] = ()
    usage: TokenUsage = field(default_factory=TokenUsage)
    repeat_senders: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "clusters", tuple(self.clusters))
        object.__setattr__(self, "edges", tuple(self.edges))
        object.__setattr__(self, "coverage", MappingProxyType(dict(self.coverage)))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        object.__setattr__(self, "questions", tuple(self.questions))
        object.__setattr__(
            self,
            "repeat_senders",
            tuple(MappingProxyType(dict(item)) for item in self.repeat_senders),
        )
        if not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")

    def to_dict(self) -> dict[str, Any]:
        return {
            "clusters": [cluster.to_dict() for cluster in self.clusters],
            "edges": [edge.to_dict() for edge in self.edges],
            "coverage": dict(self.coverage),
            "diagnostics": list(self.diagnostics),
            "evidence_ids": list(self.evidence_ids),
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "questions": list(self.questions),
            "repeat_senders": [dict(item) for item in self.repeat_senders],
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
        }


@dataclass(frozen=True)
class _Evidence:
    text: str
    sender: str
    sent_at: datetime
    top_evidence_id: str
    top_sender: str


@dataclass
class _ClusterState:
    members: list[str]
    representative: str
    review_reasons: set[str] = field(default_factory=set)
    accepted_edges: int = 1


def _add_usage(left: TokenUsage, right: TokenUsage) -> TokenUsage:
    return TokenUsage(
        left.input_tokens + right.input_tokens,
        left.output_tokens + right.output_tokens,
    )


def _cluster_id(snapshot: Snapshot, members: Iterable[str]) -> str:
    secret = f"semantic-clustering:{snapshot.snapshot_id}".encode("utf-8")
    payload = "\x1f".join(sorted(members)).encode("utf-8")
    digest = hmac.new(secret, payload, hashlib.sha256).hexdigest()[:24]
    return f"sem:{digest}"


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _evidence_map(snapshot: Snapshot) -> dict[str, _Evidence]:
    result: dict[str, _Evidence] = {}
    for message in snapshot.messages:
        stack = [
            (
                message.message_id,
                message.text,
                message.sender_pseudonym,
                message.sent_at,
                message.forward_children,
            )
        ]
        while stack:
            evidence_id, text, sender, sent_at, children = stack.pop()
            if evidence_id in result:
                raise SemanticClusteringInputError(f"duplicate evidence ID: {evidence_id}")
            result[evidence_id] = _Evidence(
                text=text,
                sender=sender,
                sent_at=sent_at,
                top_evidence_id=message.message_id,
                top_sender=message.sender_pseudonym,
            )
            for child in reversed(children):
                stack.append((
                    child.child_id,
                    child.text,
                    child.sender_pseudonym,
                    child.sent_at or sent_at,
                    child.forward_children,
                ))
    return result


def _candidate_pairs(retrieval_output: Any) -> list[tuple[str, str, float, int | None]]:
    if not isinstance(retrieval_output, Mapping):
        raise SemanticClusteringInputError("retrieval output must be a mapping")
    raw = retrieval_output.get("candidates")
    if raw is None:
        raise SemanticClusteringInputError("retrieval output has no candidates")
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
        raise SemanticClusteringInputError("retrieval candidates must be an iterable")
    pairs: dict[tuple[str, str], tuple[float, int | None]] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            raise SemanticClusteringInputError("each retrieval candidate must be a mapping")
        left = item.get("left_evidence_id")
        right = item.get("right_evidence_id")
        if not isinstance(left, str) or not left or not isinstance(right, str) or not right:
            raise SemanticClusteringInputError("candidate evidence IDs must be non-empty strings")
        if left == right:
            raise SemanticClusteringInputError("candidate endpoints must be distinct")
        similarity = item.get("similarity", 0.0)
        if (
            isinstance(similarity, bool)
            or not isinstance(similarity, (int, float))
            or not math.isfinite(float(similarity))
        ):
            raise SemanticClusteringInputError("candidate similarity must be finite")
        rank = item.get("rank")
        if rank is not None and (
            isinstance(rank, bool) or not isinstance(rank, int) or rank < 1
        ):
            raise SemanticClusteringInputError("candidate rank must be a positive integer or None")
        key = (left, right) if left < right else (right, left)
        previous = pairs.get(key)
        if previous is None or float(similarity) > previous[0]:
            pairs[key] = (float(similarity), rank)
    return [
        (left, right, similarity, rank)
        for (left, right), (similarity, rank) in sorted(
            pairs.items(),
            key=lambda item: (-item[1][0], item[0][0], item[0][1]),
        )
    ]


class SemanticClusterer:
    """Compose retrieval candidates with decision answers and safe clusters."""

    def __init__(
        self,
        provider: DecisionProvider,
        policy: DecisionPolicy | None = None,
        config: SemanticClusteringConfig | None = None,
    ) -> None:
        if not callable(getattr(provider, "capabilities", None)) or not callable(
            getattr(provider, "evaluate", None)
        ):
            raise TypeError("provider must implement capabilities() and evaluate()")
        if policy is not None and not isinstance(policy, DecisionPolicy):
            raise TypeError("policy must be a DecisionPolicy or None")
        if config is not None and not isinstance(config, SemanticClusteringConfig):
            raise TypeError("config must be a SemanticClusteringConfig or None")
        self.provider = provider
        self.policy = policy or DecisionPolicy()
        self.config = config or SemanticClusteringConfig()

    def run(
        self,
        snapshot: Snapshot,
        retrieval_output: Mapping[str, Any],
        *,
        cancellation: Cancellation | None = None,
    ) -> SemanticClusteringResult:
        if not isinstance(snapshot, Snapshot):
            raise TypeError("snapshot must be a Snapshot")
        if cancellation is not None:
            cancellation.check()
        capabilities = self.provider.capabilities()
        if not isinstance(capabilities, DecisionCapabilities):
            raise SemanticClusteringInputError("provider capabilities are invalid")
        if not _REQUIRED_QUESTIONS <= capabilities.supported_questions:
            raise SemanticClusteringInputError("provider does not support all required atomic questions")
        questions = list(_REQUIRED_ORDER)
        if DecisionQuestion.same_meme_template in capabilities.supported_questions:
            questions.append(DecisionQuestion.same_meme_template)
        questions = tuple(questions)

        evidence = _evidence_map(snapshot)
        pairs = _candidate_pairs(retrieval_output)
        selected = pairs[: self.config.max_decisions]
        candidates_truncated = len(pairs) - len(selected)

        clusters: list[_ClusterState] = []
        node_cluster: dict[str, int] = {}
        edges: list[SemanticEdge] = []
        by_relation: dict[str, int] = {}
        decisions = 0
        unknown_evidence = 0
        empty_text = 0
        uncertain_edges = 0
        rejected_edges = 0
        deferred_edges = 0
        bridge_edges = 0
        cluster_limit = 0
        skipped_after_fatal_error = 0
        fatal_error_type: str | None = None
        usage = TokenUsage()

        for index, (left, right, similarity, rank) in enumerate(selected):
            if cancellation is not None:
                cancellation.check()
            left_item = evidence.get(left)
            right_item = evidence.get(right)
            if left_item is None or right_item is None:
                unknown_evidence += 1
                edges.append(SemanticEdge(
                    left_evidence_id=left,
                    right_evidence_id=right,
                    similarity=similarity,
                    status=SemanticEdgeStatus.rejected,
                    reason="unknown_evidence",
                    rank=rank,
                ))
                continue
            if not left_item.text.strip() or not right_item.text.strip():
                empty_text += 1
                edges.append(SemanticEdge(
                    left_evidence_id=left,
                    right_evidence_id=right,
                    similarity=similarity,
                    status=SemanticEdgeStatus.rejected,
                    reason="empty_text",
                    rank=rank,
                ))
                continue
            if (left_item.sent_at, left) <= (right_item.sent_at, right):
                older, newer = left_item, right_item
            else:
                older, newer = right_item, left_item
            older_text = (
                redact_text(
                    older.text,
                    max_chars=max(2000, len(older.text) * 2),
                    terms=self.config.redact_terms,
                )
                if self.config.redact_terms
                else older.text
            )
            newer_text = (
                redact_text(
                    newer.text,
                    max_chars=max(2000, len(newer.text) * 2),
                    terms=self.config.redact_terms,
                )
                if self.config.redact_terms
                else newer.text
            )
            if not older_text.strip() or not newer_text.strip():
                empty_text += 1
                edges.append(SemanticEdge(
                    left_evidence_id=left,
                    right_evidence_id=right,
                    similarity=similarity,
                    status=SemanticEdgeStatus.rejected,
                    reason="empty_text",
                    rank=rank,
                ))
                continue
            evaluation = evaluate_decision(
                self.provider,
                DecisionCandidate(
                    candidate_id=f"{left}\x1f{right}",
                    older_text=older_text,
                    newer_text=newer_text,
                ),
                questions,
                policy=self.policy,
                timeout=self.config.decision_timeout,
                cancellation=cancellation,
            )
            decisions += 1
            usage = _add_usage(usage, evaluation.usage)
            scores = {
                question.value: value for question, value in evaluation.answers.items()
            }
            time_distance = int(round(abs((left_item.sent_at - right_item.sent_at).total_seconds())))
            base = {
                "left_evidence_id": left,
                "right_evidence_id": right,
                "similarity": similarity,
                "rank": rank,
                "time_distance_seconds": time_distance,
                "scores": scores,
                "provider_id": evaluation.provider_id,
                "model_id": evaluation.model_id,
                "error_type": evaluation.error_type,
            }
            if evaluation.status is DecisionStatus.uncertain:
                uncertain_edges += 1
                edges.append(SemanticEdge(
                    **base,
                    status=SemanticEdgeStatus.uncertain,
                    relation=DecisionRelation.uncertain,
                    reason=evaluation.error_type or "policy_uncertain",
                ))
                if evaluation.error_type in _FATAL_DECISION_ERRORS:
                    fatal_error_type = evaluation.error_type
                    skipped_after_fatal_error = len(selected) - (index + 1)
                    break
                continue
            relation = evaluation.relation
            by_relation[relation.value] = by_relation.get(relation.value, 0) + 1
            if relation is DecisionRelation.semantic_duplicate:
                status, reason = self._join(
                    left,
                    right,
                    clusters,
                    node_cluster,
                )
                if status is SemanticEdgeStatus.deferred:
                    deferred_edges += 1
                    if reason == "cluster_limit":
                        cluster_limit += 1
                elif status is SemanticEdgeStatus.bridge_rejected:
                    bridge_edges += 1
                edges.append(SemanticEdge(
                    **base,
                    status=status,
                    relation=relation,
                    reason=reason,
                ))
                continue
            if relation is DecisionRelation.same_event_with_update:
                reason = "update_veto"
            elif relation is DecisionRelation.contradictory:
                reason = "conflict_veto"
            elif relation is DecisionRelation.same_meme_template:
                reason = "template_relation"
            else:
                reason = "unrelated"
            rejected_edges += 1
            if relation in (DecisionRelation.same_event_with_update, DecisionRelation.contradictory):
                left_cluster = node_cluster.get(left)
                right_cluster = node_cluster.get(right)
                if left_cluster is not None and left_cluster == right_cluster:
                    clusters[left_cluster].review_reasons.add(reason)
            edges.append(SemanticEdge(
                **base,
                status=SemanticEdgeStatus.rejected,
                relation=relation,
                reason=reason,
            ))

        finalized = [
            self._finalize_cluster(cluster, evidence, snapshot)
            for cluster in clusters
        ]
        finalized.sort(key=lambda cluster: (cluster.first_seen, cluster.cluster_id))
        confirmed_occurrences = sum(
            cluster.occurrence_count - 1
            for cluster in finalized
            if not cluster.review_required
        )
        review_occurrences = sum(
            cluster.occurrence_count - 1
            for cluster in finalized
            if cluster.review_required
        )
        edges_truncated = max(0, len(edges) - self.config.max_edges)
        returned_edges = edges[: self.config.max_edges]
        referenced: set[str] = set()
        for edge in edges:
            referenced.add(edge.left_evidence_id)
            referenced.add(edge.right_evidence_id)
        for cluster in finalized:
            referenced.update(cluster.member_evidence_ids)
        sorted_evidence = sorted(referenced)
        evidence_truncated = max(0, len(sorted_evidence) - self.config.max_evidence_ids)

        diagnostics: list[str] = []
        if candidates_truncated:
            diagnostics.append(f"candidates_truncated:{candidates_truncated}")
        if edges_truncated:
            diagnostics.append(f"edges_truncated:{edges_truncated}")
        if cluster_limit:
            diagnostics.append(f"cluster_limit:{cluster_limit}")
        if evidence_truncated:
            diagnostics.append(f"evidence_ids_truncated:{evidence_truncated}")
        review_clusters = sum(1 for cluster in finalized if cluster.review_required)
        repeat_seen: set[tuple[str, str]] = set()
        repeat_counts: dict[str, int] = {}
        repeat_samples: dict[str, list[str]] = {}
        for state in clusters:
            if state.review_reasons:
                continue
            ordered_members = sorted(state.members, key=lambda item: (evidence[item].sent_at, item))
            for member_id in ordered_members:
                if member_id == state.representative:
                    continue
                ev = evidence[member_id]
                sender = ev.top_sender
                if not sender or sender == "system":
                    continue
                dedup = (sender, ev.top_evidence_id)
                if dedup in repeat_seen:
                    continue
                repeat_seen.add(dedup)
                repeat_counts[sender] = repeat_counts.get(sender, 0) + 1
                bucket = repeat_samples.setdefault(sender, [])
                if member_id not in bucket and len(bucket) < 8:
                    bucket.append(member_id)
        repeat_senders = tuple(
            {
                "sender": sender,
                "semantic_repeats": count,
                "sample_evidence_ids": repeat_samples.get(sender, []),
            }
            for sender, count in sorted(
                repeat_counts.items(),
                key=lambda item: (-item[1], item[0]),
            )[:50]
        )
        if review_clusters:
            diagnostics.append(f"review_required_clusters:{review_clusters}")
        if fatal_error_type is not None:
            diagnostics.append(f"decision_stopped:{fatal_error_type}")

        coverage = {
            "candidates_received": len(pairs),
            "candidates_selected": len(selected),
            "candidates_truncated": candidates_truncated,
            "decisions": decisions,
            "skipped_after_fatal_error": skipped_after_fatal_error,
            "unknown_evidence": unknown_evidence,
            "empty_text": empty_text,
            "uncertain_edges": uncertain_edges,
            "rejected_edges": rejected_edges,
            "deferred_edges": deferred_edges,
            "bridge_edges": bridge_edges,
            "cluster_limit": cluster_limit,
            "by_relation": {key: by_relation[key] for key in sorted(by_relation)},
            "clusters": len(finalized),
            "review_required_clusters": review_clusters,
            "confirmed_duplicate_occurrences": confirmed_occurrences,
            "review_required_duplicate_occurrences": review_occurrences,
            "edges_returned": len(returned_edges),
            "edges_truncated": edges_truncated,
            "evidence_ids_returned": min(len(sorted_evidence), self.config.max_evidence_ids),
            "evidence_ids_truncated": evidence_truncated,
            "questions": [question.value for question in questions],
            "policy_version": self.policy.version,
        }
        return SemanticClusteringResult(
            clusters=tuple(finalized),
            edges=tuple(returned_edges),
            coverage=coverage,
            diagnostics=tuple(diagnostics),
            evidence_ids=tuple(sorted_evidence[: self.config.max_evidence_ids]),
            provider_id=capabilities.provider_id,
            model_id=capabilities.model_id,
            questions=tuple(question.value for question in questions),
            usage=usage,
            repeat_senders=repeat_senders,
        )

    def _join(
        self,
        left: str,
        right: str,
        clusters: list[_ClusterState],
        node_cluster: dict[str, int],
    ) -> tuple[SemanticEdgeStatus, str | None]:
        left_cluster = node_cluster.get(left)
        right_cluster = node_cluster.get(right)
        if left_cluster is None and right_cluster is None:
            if len(clusters) >= self.config.max_clusters:
                return SemanticEdgeStatus.deferred, "cluster_limit"
            state = _ClusterState(
                members=[left, right],
                representative=left,
            )
            clusters.append(state)
            index = len(clusters) - 1
            node_cluster[left] = index
            node_cluster[right] = index
            return SemanticEdgeStatus.accepted, None
        if left_cluster is None or right_cluster is None:
            index = left_cluster if left_cluster is not None else right_cluster
            assert index is not None
            cluster = clusters[index]
            attached = left if left_cluster is None else right
            existing = right if left_cluster is None else left
            if existing != cluster.representative:
                return SemanticEdgeStatus.deferred, "representative_required"
            cluster.members.append(attached)
            cluster.accepted_edges += 1
            node_cluster[attached] = index
            return SemanticEdgeStatus.accepted, None
        if left_cluster == right_cluster:
            clusters[left_cluster].accepted_edges += 1
            return SemanticEdgeStatus.accepted, None
        clusters[left_cluster].review_reasons.add("cross_cluster_bridge")
        clusters[right_cluster].review_reasons.add("cross_cluster_bridge")
        return SemanticEdgeStatus.bridge_rejected, "cross_cluster_bridge"

    def _finalize_cluster(
        self,
        state: _ClusterState,
        evidence: Mapping[str, _Evidence],
        snapshot: Snapshot,
    ) -> SemanticCluster:
        ordered = sorted(state.members, key=lambda item: (evidence[item].sent_at, item))
        member_ids = tuple(ordered[: self.config.max_member_ids])
        truncated = len(ordered) > self.config.max_member_ids
        first_seen = min(evidence[item].sent_at for item in ordered)
        last_seen = max(evidence[item].sent_at for item in ordered)
        return SemanticCluster(
            cluster_id=_cluster_id(snapshot, ordered),
            representative_evidence_id=state.representative,
            member_evidence_ids=member_ids,
            member_ids_truncated=truncated,
            occurrence_count=len(ordered),
            unique_sender_count=len({evidence[item].sender for item in ordered}),
            first_seen=_iso(first_seen),
            last_seen=_iso(last_seen),
            edge_count=state.accepted_edges,
            review_required=bool(state.review_reasons),
            review_reasons=tuple(sorted(state.review_reasons)),
        )


def cluster_semantics(
    snapshot: Snapshot,
    retrieval_output: Mapping[str, Any],
    provider: DecisionProvider,
    *,
    policy: DecisionPolicy | None = None,
    config: SemanticClusteringConfig | None = None,
    cancellation: Cancellation | None = None,
) -> SemanticClusteringResult:
    """Convenience wrapper around :class:`SemanticClusterer`."""
    return SemanticClusterer(provider, policy=policy, config=config).run(
        snapshot,
        retrieval_output,
        cancellation=cancellation,
    )
