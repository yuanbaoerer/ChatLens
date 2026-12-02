"""Four adjudication baselines over frozen labeled pairs.

A deterministic exact-text rule, a local embedding threshold, a Jev-backed
decision policy and an LLM pair judge. Each baseline returns one of three
statuses: ``duplicate``, ``distinct`` or ``uncertain``. Uncertain is never
silently converted into a confident merge or split.

The baselines judge the frozen pairs supplied by the caller. Candidate recall
is measured separately with :func:`analytics.evaluation.evaluate_retrieval`;
combining retrieval and adjudication must use the same frozen candidate set.
"""
from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from analytics.analyzer import Cancellation
from analytics.evaluation.pairs import LabeledPair
from analytics.prompts.judge import (
    JUDGE_PROMPT_VERSION,
    JUDGE_RELATIONS,
    JUDGE_SCHEMA,
    build_judge_messages,
    prompt_hashes,
)
from analytics.privacy import REDACTION_VERSION, redact_text
from analytics.providers.decision import (
    DecisionCandidate,
    DecisionPolicy,
    DecisionProvider,
    DecisionQuestion,
    DecisionRelation,
    DecisionStatus,
    evaluate_decision,
)
from analytics.providers.embedding import (
    EmbeddingError,
    EmbeddingProvider,
    HashingEmbeddingProvider,
    cosine_similarity,
)
from analytics.providers.generation import (
    GenerationProvider,
    GenerationRequest,
    TokenUsage,
)

_REQUIRED_DECISION_QUESTIONS = (
    DecisionQuestion.same_event,
    DecisionQuestion.equivalent_claims,
    DecisionQuestion.new_material_claim,
    DecisionQuestion.contradiction,
)


class PairPredictionStatus(str, Enum):
    duplicate = "duplicate"
    distinct = "distinct"
    uncertain = "uncertain"


@dataclass(frozen=True)
class PairPrediction:
    """One baseline verdict with bounded, text-free metadata."""

    pair_id: str
    status: PairPredictionStatus
    relation: str | None = None
    score: float | None = None
    provider_id: str | None = None
    model_id: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    provider_calls: int = 0
    error_type: str | None = None
    diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.pair_id, str) or not self.pair_id:
            raise ValueError("pair_id must be a non-empty string")
        if not isinstance(self.status, PairPredictionStatus):
            raise TypeError("status must be a PairPredictionStatus")
        if self.relation is not None and not isinstance(self.relation, str):
            raise TypeError("relation must be a string or None")
        if self.score is not None and (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not math.isfinite(float(self.score))
        ):
            raise ValueError("score must be a finite number or None")
        for name in ("provider_id", "model_id", "error_type"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a string or None")
        if not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        if isinstance(self.provider_calls, bool) or not isinstance(self.provider_calls, int) or self.provider_calls < 0:
            raise ValueError("provider_calls must be a non-negative integer")
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        if any(not isinstance(item, str) for item in self.diagnostics):
            raise TypeError("diagnostics must contain strings")

    def to_dict(self) -> dict[str, Any]:
        """Aggregate-safe serialization; no message text or sender data."""
        return {
            "pair_id": self.pair_id,
            "status": self.status.value,
            "relation": self.relation,
            "score": float(self.score) if self.score is not None else None,
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "provider_calls": self.provider_calls,
            "error_type": self.error_type,
            "diagnostics": list(self.diagnostics),
        }


@runtime_checkable
class PairBaseline(Protocol):
    baseline_id: str
    config: Mapping[str, Any]

    def predict(
        self,
        pair: LabeledPair,
        cancellation: Cancellation | None = None,
    ) -> PairPrediction:
        ...


def _normalize_exact(text: str) -> str:
    """Match CL-04 exact text normalization: NFKC and collapsed whitespace."""
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split())


def _bounded_float(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or not 0.0 <= float(value) <= 1.0
    ):
        raise ValueError(f"{name} must be a number between 0 and 1")
    return float(value)


def _bounded_positive_int(name: str, value: Any, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer between 1 and {maximum}")
    return value


class DeterministicPairBaseline:
    """CL-04-style exact normalized text equality; no provider calls."""

    baseline_id = "deterministic"

    def __init__(self) -> None:
        self.config: Mapping[str, Any] = {"normalization": "nfkc-whitespace-v1"}

    def predict(
        self,
        pair: LabeledPair,
        cancellation: Cancellation | None = None,
    ) -> PairPrediction:
        if not isinstance(pair, LabeledPair):
            raise TypeError("pair must be a LabeledPair")
        if cancellation is not None:
            cancellation.check()
        left = _normalize_exact(pair.left_text)
        right = _normalize_exact(pair.right_text)
        if not left or not right:
            return PairPrediction(
                pair_id=pair.pair_id,
                status=PairPredictionStatus.uncertain,
                relation="empty_text",
                error_type="EmptyText",
            )
        if left == right:
            return PairPrediction(
                pair_id=pair.pair_id,
                status=PairPredictionStatus.duplicate,
                relation="exact_text",
                score=1.0,
            )
        return PairPrediction(
            pair_id=pair.pair_id,
            status=PairPredictionStatus.distinct,
            relation="none",
            score=0.0,
        )


class EmbeddingPairBaseline:
    """CL-07 embedding similarity with one explicit threshold."""

    baseline_id = "embedding"

    def __init__(
        self,
        provider: EmbeddingProvider | None = None,
        *,
        min_similarity: float = 0.75,
        max_text_chars: int = 2000,
    ) -> None:
        self._provider = provider or HashingEmbeddingProvider()
        for name in ("provider_id", "model_id", "version"):
            value = getattr(self._provider, name, None)
            if not isinstance(value, str) or not value.strip():
                raise TypeError(f"embedding provider {name} must be a non-empty string")
        if not callable(getattr(self._provider, "embed", None)):
            raise TypeError("embedding provider must implement embed")
        self.min_similarity = _bounded_float("min_similarity", min_similarity)
        self.max_text_chars = _bounded_positive_int("max_text_chars", max_text_chars, 100_000)
        self._cache: dict[str, tuple[float, ...]] = {}
        self.config: Mapping[str, Any] = {
            "min_similarity": self.min_similarity,
            "max_text_chars": self.max_text_chars,
            "provider_id": self._provider.provider_id,
            "model_id": self._provider.model_id,
        }

    def _vector(
        self,
        text: str,
        cancellation: Cancellation | None,
    ) -> tuple[tuple[float, ...], bool]:
        bounded = _normalize_exact(text)[: self.max_text_chars]
        cached = self._cache.get(bounded)
        if cached is not None:
            return cached, False
        if cancellation is not None:
            cancellation.check()
        batch = self._provider.embed([bounded], cancellation)
        if len(batch.vectors) != 1:
            raise EmbeddingError("embedding provider returned the wrong vector count")
        vector = batch.vectors[0]
        self._cache[bounded] = vector
        return vector, True

    def predict(
        self,
        pair: LabeledPair,
        cancellation: Cancellation | None = None,
    ) -> PairPrediction:
        if not isinstance(pair, LabeledPair):
            raise TypeError("pair must be a LabeledPair")
        if cancellation is not None:
            cancellation.check()
        left_vector, left_called = self._vector(pair.left_text, cancellation)
        right_vector, right_called = self._vector(pair.right_text, cancellation)
        diagnostics: list[str] = []
        if len(pair.left_text) > self.max_text_chars or len(pair.right_text) > self.max_text_chars:
            diagnostics.append("text_truncated")
        if not any(left_vector) or not any(right_vector):
            return PairPrediction(
                pair_id=pair.pair_id,
                status=PairPredictionStatus.uncertain,
                relation="zero_vector",
                provider_id=self._provider.provider_id,
                model_id=self._provider.model_id,
                provider_calls=int(left_called) + int(right_called),
                error_type="ZeroVector",
                diagnostics=tuple(diagnostics),
            )
        score = cosine_similarity(left_vector, right_vector)
        duplicate = score >= self.min_similarity
        return PairPrediction(
            pair_id=pair.pair_id,
            status=(
                PairPredictionStatus.duplicate
                if duplicate
                else PairPredictionStatus.distinct
            ),
            relation="embedding_threshold" if duplicate else "none",
            score=score,
            provider_id=self._provider.provider_id,
            model_id=self._provider.model_id,
            provider_calls=int(left_called) + int(right_called),
            diagnostics=tuple(diagnostics),
        )


class DecisionPairBaseline:
    """CL-08/CL-09 Jev atomic questions composed by ``DecisionPolicy``."""

    baseline_id = "embedding+jev"

    def __init__(
        self,
        provider: DecisionProvider,
        *,
        policy: DecisionPolicy | None = None,
        timeout: float | None = None,
    ) -> None:
        if not callable(getattr(provider, "capabilities", None)) or not callable(
            getattr(provider, "evaluate", None)
        ):
            raise TypeError("provider must implement capabilities() and evaluate()")
        capabilities = provider.capabilities()
        if not _REQUIRED_DECISION_QUESTIONS_SET <= capabilities.supported_questions:
            raise ValueError("decision provider does not support all required atomic questions")
        self._provider = provider
        self.policy = policy or DecisionPolicy()
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive finite number or None")
        self.timeout = timeout
        self.questions = tuple(
            question
            for question in (
                *_REQUIRED_DECISION_QUESTIONS,
                DecisionQuestion.same_meme_template,
            )
            if question in capabilities.supported_questions
        )
        self.config: Mapping[str, Any] = {
            "policy": self.policy.to_dict(),
            "questions": [question.value for question in self.questions],
            "timeout": self.timeout,
        }

    def predict(
        self,
        pair: LabeledPair,
        cancellation: Cancellation | None = None,
    ) -> PairPrediction:
        if not isinstance(pair, LabeledPair):
            raise TypeError("pair must be a LabeledPair")
        older_text, newer_text = pair.ordered_texts()
        evaluation = evaluate_decision(
            self._provider,
            DecisionCandidate(
                candidate_id=pair.pair_id,
                older_text=older_text,
                newer_text=newer_text,
            ),
            self.questions,
            policy=self.policy,
            timeout=self.timeout,
            cancellation=cancellation,
        )
        if evaluation.status is DecisionStatus.uncertain:
            status = PairPredictionStatus.uncertain
        elif evaluation.relation is DecisionRelation.semantic_duplicate:
            status = PairPredictionStatus.duplicate
        else:
            status = PairPredictionStatus.distinct
        equivalent = evaluation.answers.get(DecisionQuestion.equivalent_claims)
        return PairPrediction(
            pair_id=pair.pair_id,
            status=status,
            relation=evaluation.relation.value,
            score=float(equivalent) if equivalent is not None else None,
            provider_id=evaluation.provider_id,
            model_id=evaluation.model_id,
            usage=evaluation.usage,
            provider_calls=1,
            error_type=evaluation.error_type,
            diagnostics=evaluation.diagnostics,
        )


class LLMJudgePairBaseline:
    """CL-13 LLM judge with redaction, schema validation and a confidence floor."""

    baseline_id = "embedding+llm"

    def __init__(
        self,
        provider: GenerationProvider,
        *,
        min_confidence: float = 0.60,
        max_snippet_chars: int = 500,
        redaction_terms: Sequence[str] = (),
        redact: bool = True,
        max_output_tokens: int = 64,
    ) -> None:
        if not callable(getattr(provider, "generate", None)):
            raise TypeError("provider must implement generate()")
        if isinstance(redaction_terms, str) or not isinstance(redaction_terms, Sequence):
            raise TypeError("redaction_terms must be a sequence of strings")
        if any(not isinstance(term, str) for term in redaction_terms):
            raise TypeError("redaction_terms must contain strings")
        if not isinstance(redact, bool):
            raise TypeError("redact must be a boolean")
        self._provider = provider
        self.min_confidence = _bounded_float("min_confidence", min_confidence)
        self.max_snippet_chars = _bounded_positive_int(
            "max_snippet_chars",
            max_snippet_chars,
            10_000,
        )
        self.max_output_tokens = _bounded_positive_int(
            "max_output_tokens",
            max_output_tokens,
            4096,
        )
        self._redaction_terms = tuple(redaction_terms)
        self._redact = redact
        self.config: Mapping[str, Any] = {
            "min_confidence": self.min_confidence,
            "max_snippet_chars": self.max_snippet_chars,
            "redact": self._redact,
            "redaction_version": REDACTION_VERSION if self._redact else None,
            "prompt_version": JUDGE_PROMPT_VERSION,
            "prompt_hashes": prompt_hashes(),
            "provider_id": getattr(provider, "provider_id", None),
            "model_id": getattr(provider, "model_id", None),
        }

    def _snippet(self, text: str) -> str:
        if not self._redact:
            return " ".join(text.split())[: self.max_snippet_chars]
        return redact_text(
            text,
            max_chars=self.max_snippet_chars,
            terms=self._redaction_terms,
        )

    def predict(
        self,
        pair: LabeledPair,
        cancellation: Cancellation | None = None,
    ) -> PairPrediction:
        if not isinstance(pair, LabeledPair):
            raise TypeError("pair must be a LabeledPair")
        older, newer = pair.ordered_texts()
        older_snippet = self._snippet(older)
        newer_snippet = self._snippet(newer)
        if not older_snippet or not newer_snippet:
            return PairPrediction(
                pair_id=pair.pair_id,
                status=PairPredictionStatus.uncertain,
                relation="empty_after_redaction",
                provider_id=getattr(self._provider, "provider_id", None),
                model_id=getattr(self._provider, "model_id", None),
                error_type="EmptyAfterRedaction",
            )
        request = GenerationRequest(
            messages=build_judge_messages(older_snippet, newer_snippet),
            response_schema=JUDGE_SCHEMA,
            max_output_tokens=self.max_output_tokens,
            temperature=0.0,
            metadata={
                "purpose": "cl-13-pair-judge",
                "prompt_version": JUDGE_PROMPT_VERSION,
            },
        )
        response = self._provider.generate(request, cancellation)
        relation = response.output.get("relation")
        confidence = response.output.get("confidence")
        if relation not in JUDGE_RELATIONS:
            return self._uncertain(
                pair,
                response,
                "invalid_relation",
                "InvalidRelation",
            )
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not math.isfinite(float(confidence))
            or not 0.0 <= float(confidence) <= 1.0
        ):
            return self._uncertain(
                pair,
                response,
                "invalid_confidence",
                "InvalidConfidence",
            )
        confidence = float(confidence)
        diagnostics = response.diagnostics + (f"prompt:{JUDGE_PROMPT_VERSION}",)
        if relation == "duplicate":
            if confidence < self.min_confidence:
                return PairPrediction(
                    pair_id=pair.pair_id,
                    status=PairPredictionStatus.uncertain,
                    relation="low_confidence_duplicate",
                    score=confidence,
                    provider_id=response.provider_id,
                    model_id=response.model_id,
                    usage=response.usage,
                    provider_calls=1,
                    error_type="LowConfidence",
                    diagnostics=diagnostics,
                )
            status = PairPredictionStatus.duplicate
        elif relation == "uncertain":
            status = PairPredictionStatus.uncertain
        else:
            status = PairPredictionStatus.distinct
        return PairPrediction(
            pair_id=pair.pair_id,
            status=status,
            relation=relation,
            score=confidence,
            provider_id=response.provider_id,
            model_id=response.model_id,
            usage=response.usage,
            provider_calls=1,
            diagnostics=diagnostics,
        )

    def _uncertain(
        self,
        pair: LabeledPair,
        response: Any,
        relation: str,
        error_type: str,
    ) -> PairPrediction:
        return PairPrediction(
            pair_id=pair.pair_id,
            status=PairPredictionStatus.uncertain,
            relation=relation,
            provider_id=getattr(response, "provider_id", None),
            model_id=getattr(response, "model_id", None),
            usage=getattr(response, "usage", TokenUsage()),
            provider_calls=1,
            error_type=error_type,
            diagnostics=getattr(response, "diagnostics", ()),
        )


_REQUIRED_DECISION_QUESTIONS_SET = frozenset(_REQUIRED_DECISION_QUESTIONS)


def predict_pair(
    baseline: PairBaseline,
    pair: LabeledPair,
    cancellation: Cancellation | None = None,
) -> PairPrediction:
    """Typed convenience wrapper for one judgment."""
    if not isinstance(baseline, PairBaseline):
        raise TypeError("baseline must implement predict()")
    if not isinstance(pair, LabeledPair):
        raise TypeError("pair must be a LabeledPair")
    return baseline.predict(pair, cancellation)


BaselineFactory = Callable[[], PairBaseline]
