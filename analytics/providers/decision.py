"""Typed TypeSafe Jev decision provider for atomic semantic questions.

The real provider is opt-in, sends only redacted candidate snippets (never local
evidence IDs, raw history, images or credentials), and maps every provider
failure to a typed error. ``evaluate_decision`` converts those failures to
``UNCERTAIN`` instead of guessing ``UNRELATED``.

Verified against the official TypeSafe System One contract on 2026-12-01:
``POST https://api.typesafe.ai/v1/systemone`` with ``Authorization: Bearer``,
``model``, ``state`` and named ``questions``; Noul answers are
``{"type": "noul", "noul": 0..1}``. See ``docs/chatlens/05-jev-engine.md``.
"""
from __future__ import annotations
import copy

import http.client
import json
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from analytics.analyzer import Cancellation
from analytics.privacy import REDACTION_VERSION, redact_text
from analytics.providers.generation import (
    OPENCODE_API_KEY_ENV,
    _MAX_BACKOFF_SECONDS,
    _RETRYABLE_STATUSES,
    _NoRedirectHandler,
    _normalize_extra_headers,
    _retry_after_seconds,
    _sleep_with_cancellation,
    _validate_endpoint,
    TokenUsage,
    estimate_tokens,
)

DEFAULT_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
DEFAULT_API_KEY_ENV = "TYPESAFE_API_KEY"
OPENCODE_GO_JEV_ENDPOINT = "https://opencode.ai/inference/go/systemone/v1/systemone"
OPENCODE_ZEN_JEV_ENDPOINT = "https://opencode.ai/zen/v1/systemone"
OPENCODE_INFERENCE_JEV_ENDPOINT = "https://opencode.ai/inference/systemone/v1/systemone"
OPENCODE_DEFAULT_JEV_MODEL = "jev-1.14"
JEV_PROVIDER_PROFILES = MappingProxyType({
    "typesafe": MappingProxyType({
        "provider_id": "typesafe-jev",
        "endpoint": DEFAULT_ENDPOINT,
        "model": DEFAULT_MODEL,
        "api_key_env": DEFAULT_API_KEY_ENV,
    }),
    "opencode-go": MappingProxyType({
        "provider_id": "opencode-go-jev",
        "endpoint": OPENCODE_GO_JEV_ENDPOINT,
        "model": OPENCODE_DEFAULT_JEV_MODEL,
        "api_key_env": OPENCODE_API_KEY_ENV,
    }),
    "opencode-zen": MappingProxyType({
        "provider_id": "opencode-zen-jev",
        "endpoint": OPENCODE_ZEN_JEV_ENDPOINT,
        "model": OPENCODE_DEFAULT_JEV_MODEL,
        "api_key_env": OPENCODE_API_KEY_ENV,
    }),
    "opencode-console": MappingProxyType({
        "provider_id": "opencode-console-jev",
        "endpoint": OPENCODE_INFERENCE_JEV_ENDPOINT,
        "model": OPENCODE_DEFAULT_JEV_MODEL,
        "api_key_env": OPENCODE_API_KEY_ENV,
    }),
    "custom": MappingProxyType({
        "provider_id": "custom-jev",
        "endpoint": None,
        "model": DEFAULT_MODEL,
        "api_key_env": DEFAULT_API_KEY_ENV,
    }),
})
DEFAULT_MAX_REQUEST_BYTES = 1_000_000
DEFAULT_MAX_RESPONSE_BYTES = 1_000_000
DEFAULT_MAX_SNIPPET_CHARS = 500
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BACKOFF = 0.5
QUESTION_VERSION = "jev-atomic-v1"


class DecisionError(RuntimeError):
    """Base class for decision provider failures."""


class DecisionConfigurationError(DecisionError):
    """Raised when provider configuration is invalid."""


class DecisionProviderDisabled(DecisionError):
    """Raised when the real provider is used without explicit opt-in."""


class DecisionAuthenticationError(DecisionError):
    """Raised when no API key is available; the request is never sent."""


class DecisionBudgetExceeded(DecisionError):
    """Raised when a call or token budget would be exceeded."""


class DecisionTimeout(DecisionError):
    """Raised when a decision request exceeds its timeout."""


class DecisionNetworkError(DecisionError):
    """Raised when the decision endpoint cannot be reached."""


class DecisionHTTPError(DecisionError):
    """Raised when the decision endpoint returns an HTTP error."""

    def __init__(self, status: int) -> None:
        self.status = int(status)
        super().__init__(f"decision endpoint returned HTTP {self.status}")


class DecisionRequestError(DecisionError):
    """Raised when an outgoing decision request violates local limits."""


class DecisionResponseError(DecisionError):
    """Raised when a decision response is malformed or incomplete."""


class DecisionQuestion(str, Enum):
    """Atomic questions from the design contract; each is a Noul request."""

    same_event = "same_event"
    equivalent_claims = "equivalent_claims"
    new_material_claim = "new_material_claim"
    contradiction = "contradiction"
    same_meme_template = "same_meme_template"


class DecisionRelation(str, Enum):
    semantic_duplicate = "semantic_duplicate"
    same_event_with_update = "same_event_with_update"
    contradictory = "contradictory"
    same_meme_template = "same_meme_template"
    unrelated = "unrelated"
    uncertain = "uncertain"


class DecisionStatus(str, Enum):
    answered = "answered"
    uncertain = "uncertain"


_QUESTION_SPECS: dict[DecisionQuestion, tuple[str, str, str]] = {
    DecisionQuestion.same_event: (
        "Do the older and newer messages describe the same specific event, occasion, or activity?",
        "Both messages describe the same specific event or occasion.",
        "Different events, or at least one message is generic.",
    ),
    DecisionQuestion.equivalent_claims: (
        "Do the older and newer messages convey the same informational claim or claims, "
        "ignoring wording differences?",
        "The material claim is the same; this is a paraphrase or repetition.",
        "The claims differ, or a material fact is missing or added.",
    ),
    DecisionQuestion.new_material_claim: (
        "Does the newer message add a material claim, fact, number, or outcome that the "
        "older message does not contain?",
        "The newer message adds material information.",
        "The newer message adds no material information.",
    ),
    DecisionQuestion.contradiction: (
        "Do the older and newer messages contradict each other on a material claim, number, "
        "or negation?",
        "The messages make mutually inconsistent claims.",
        "The messages are compatible, or they are unrelated.",
    ),
    DecisionQuestion.same_meme_template: (
        "Do the two messages use the same meme template or visual joke format?",
        "The same template or visual joke format is used.",
        "Different templates, or no template is evident.",
    ),
}
_REQUIRED_QUESTIONS = frozenset({
    DecisionQuestion.same_event,
    DecisionQuestion.equivalent_claims,
    DecisionQuestion.new_material_claim,
    DecisionQuestion.contradiction,
})


def _normalize_questions(questions: Sequence[DecisionQuestion]) -> tuple[DecisionQuestion, ...]:
    if isinstance(questions, (str, bytes)) or not isinstance(questions, Sequence):
        raise TypeError("questions must be a sequence of DecisionQuestion values")
    result: list[DecisionQuestion] = []
    for question in questions:
        if not isinstance(question, DecisionQuestion):
            raise TypeError("questions must contain DecisionQuestion values")
        if question in result:
            raise ValueError(f"duplicate decision question: {question.value}")
        result.append(question)
    if not result:
        raise ValueError("at least one decision question is required")
    return tuple(result)


def _answer_lookup(answers: Mapping[Any, Any]) -> dict[DecisionQuestion, Any]:
    if not isinstance(answers, Mapping):
        raise DecisionResponseError("decision answers must be a mapping")
    lookup: dict[DecisionQuestion, Any] = {}
    for key, value in answers.items():
        if isinstance(key, DecisionQuestion):
            lookup[key] = value
        elif isinstance(key, str):
            try:
                lookup[DecisionQuestion(key)] = value
            except ValueError:
                continue
    return lookup


def _probability(value: Any, question: DecisionQuestion) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DecisionResponseError(f"answer is not a probability: {question.value}")
    probability = float(value)
    if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
        raise DecisionResponseError(f"answer is outside 0..1: {question.value}")
    return probability


def _validate_answers(
    answers: Mapping[Any, Any],
    questions: Sequence[DecisionQuestion],
) -> dict[DecisionQuestion, float]:
    lookup = _answer_lookup(answers)
    result: dict[DecisionQuestion, float] = {}
    for question in questions:
        if question not in lookup:
            raise DecisionResponseError(f"missing answer for question: {question.value}")
        result[question] = _probability(lookup[question], question)
    return result


def _extract_noul_answers(
    answers: Mapping[Any, Any],
    questions: Sequence[DecisionQuestion],
) -> dict[DecisionQuestion, float]:
    lookup = _answer_lookup(answers)
    result: dict[DecisionQuestion, float] = {}
    for question in questions:
        answer = lookup.get(question)
        if not isinstance(answer, Mapping):
            raise DecisionResponseError(f"missing answer for question: {question.value}")
        answer_type = answer.get("type")
        if answer_type is not None and answer_type != "noul":
            raise DecisionResponseError(f"answer is not a noul: {question.value}")
        result[question] = _probability(answer.get("noul"), question)
    return result


@dataclass(frozen=True)
class DecisionCandidate:
    """One local candidate; IDs stay local and are never sent to the endpoint."""

    candidate_id: str
    older_text: str
    newer_text: str

    def __post_init__(self) -> None:
        for name in ("candidate_id", "older_text", "newer_text"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")


@dataclass(frozen=True)
class DecisionCapabilities:
    provider_id: str
    model_id: str
    version: str
    supported_questions: frozenset[DecisionQuestion]
    supports_vision: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "supported_questions", frozenset(self.supported_questions))
        if any(not isinstance(question, DecisionQuestion) for question in self.supported_questions):
            raise ValueError("supported_questions must contain DecisionQuestion values")

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "version": self.version,
            "supported_questions": sorted(question.value for question in self.supported_questions),
            "supports_vision": self.supports_vision,
        }


@dataclass(frozen=True)
class DecisionResponse:
    candidate_id: str
    answers: Mapping[DecisionQuestion, float]
    provider_id: str
    model_id: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        lookup = _answer_lookup(self.answers)
        normalized = _validate_answers(lookup, tuple(lookup.keys()))
        object.__setattr__(self, "answers", MappingProxyType(normalized))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        if not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        for name in ("candidate_id", "provider_id", "model_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "answers": {question.value: value for question, value in self.answers.items()},
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class DecisionEvaluation:
    candidate_id: str
    status: DecisionStatus
    relation: DecisionRelation
    answers: Mapping[DecisionQuestion, float] = field(default_factory=dict)
    provider_id: str | None = None
    model_id: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    diagnostics: tuple[str, ...] = ()
    error_type: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, DecisionStatus):
            raise TypeError("status must be DecisionStatus")
        if not isinstance(self.relation, DecisionRelation):
            raise TypeError("relation must be DecisionRelation")
        lookup = _answer_lookup(self.answers)
        normalized = _validate_answers(lookup, tuple(lookup.keys()))
        object.__setattr__(self, "answers", MappingProxyType(normalized))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        if not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        if self.error_type is not None and not isinstance(self.error_type, str):
            raise TypeError("error_type must be a string or None")

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "status": self.status.value,
            "relation": self.relation.value,
            "answers": {question.value: value for question, value in self.answers.items()},
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "diagnostics": list(self.diagnostics),
            "error_type": self.error_type,
        }


@dataclass(frozen=True)
class DecisionPolicy:
    """Deterministic composition of atomic answers.

    Thresholds are starting points from the design contract, not calibrated
    values. Contradiction or a material update vetoes duplicate auto-merge.
    """

    version: str = "1"
    duplicate_threshold: float = 0.90
    uncertain_lower: float = 0.60
    veto_threshold: float = 0.60
    same_event_threshold: float = 0.90
    meme_threshold: float = 0.90
    unrelated_threshold: float = 0.30

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("version must be a non-empty string")
        for name in (
            "duplicate_threshold",
            "uncertain_lower",
            "veto_threshold",
            "same_event_threshold",
            "meme_threshold",
            "unrelated_threshold",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0.0 <= float(value) <= 1.0
            ):
                raise ValueError(f"{name} must be between 0 and 1")
        if self.unrelated_threshold > self.uncertain_lower:
            raise ValueError("unrelated_threshold must not exceed uncertain_lower")
        if self.uncertain_lower > self.duplicate_threshold:
            raise ValueError("uncertain_lower must not exceed duplicate_threshold")

    def compose(
        self,
        answers: Mapping[DecisionQuestion, float],
        questions: Sequence[DecisionQuestion],
    ) -> DecisionRelation:
        requested = frozenset(questions)
        if not _REQUIRED_QUESTIONS <= requested:
            return DecisionRelation.uncertain
        try:
            lookup = _answer_lookup(answers)
            values = _validate_answers(lookup, tuple(_REQUIRED_QUESTIONS))
        except DecisionResponseError:
            return DecisionRelation.uncertain
        meme = (
            lookup.get(DecisionQuestion.same_meme_template)
            if DecisionQuestion.same_meme_template in requested
            else None
        )
        if meme is not None:
            if (
                isinstance(meme, bool)
                or not isinstance(meme, (int, float))
                or not math.isfinite(float(meme))
                or not 0.0 <= float(meme) <= 1.0
            ):
                return DecisionRelation.uncertain
            meme = float(meme)
        if values[DecisionQuestion.contradiction] >= self.veto_threshold:
            return DecisionRelation.contradictory
        if meme is not None and meme >= self.meme_threshold:
            return DecisionRelation.same_meme_template
        if (
            values[DecisionQuestion.equivalent_claims] >= self.duplicate_threshold
            and values[DecisionQuestion.new_material_claim] < self.veto_threshold
        ):
            return DecisionRelation.semantic_duplicate
        if (
            values[DecisionQuestion.same_event] >= self.same_event_threshold
            and values[DecisionQuestion.new_material_claim] >= self.veto_threshold
        ):
            return DecisionRelation.same_event_with_update
        if max(values.values()) >= self.uncertain_lower:
            return DecisionRelation.uncertain
        if meme is not None and meme >= self.uncertain_lower:
            return DecisionRelation.uncertain
        if (
            all(value <= self.unrelated_threshold for value in values.values())
            and (meme is None or meme <= self.unrelated_threshold)
        ):
            return DecisionRelation.unrelated
        return DecisionRelation.uncertain

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "duplicate_threshold": self.duplicate_threshold,
            "uncertain_lower": self.uncertain_lower,
            "veto_threshold": self.veto_threshold,
            "same_event_threshold": self.same_event_threshold,
            "meme_threshold": self.meme_threshold,
            "unrelated_threshold": self.unrelated_threshold,
        }


@dataclass
class _DecisionReservation:
    budget: "DecisionBudget"
    input_tokens: int
    released: bool = False


class DecisionBudget:
    """Thread-safe call/token budget shared by decision calls in one run."""

    def __init__(
        self,
        *,
        max_calls: int | None = None,
        max_input_tokens: int | None = None,
        max_total_tokens: int | None = None,
    ) -> None:
        for name, value in (
            ("max_calls", max_calls),
            ("max_input_tokens", max_input_tokens),
            ("max_total_tokens", max_total_tokens),
        ):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError(f"{name} must be a positive integer or None")
        self.max_calls = max_calls
        self.max_input_tokens = max_input_tokens
        self.max_total_tokens = max_total_tokens
        self._lock = threading.RLock()
        self._calls = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._reserved_input_tokens = 0

    def begin_call(self, estimated_input_tokens: int) -> _DecisionReservation:
        if (
            isinstance(estimated_input_tokens, bool)
            or not isinstance(estimated_input_tokens, int)
            or estimated_input_tokens < 0
        ):
            raise ValueError("estimated_input_tokens must be a non-negative integer")
        with self._lock:
            if self.max_calls is not None and self._calls + 1 > self.max_calls:
                raise DecisionBudgetExceeded("decision call budget exceeded")
            if (
                self.max_input_tokens is not None
                and self._input_tokens + self._reserved_input_tokens + estimated_input_tokens
                > self.max_input_tokens
            ):
                raise DecisionBudgetExceeded("decision input token budget exceeded")
            if (
                self.max_total_tokens is not None
                and self._input_tokens
                + self._output_tokens
                + self._reserved_input_tokens
                + estimated_input_tokens
                > self.max_total_tokens
            ):
                raise DecisionBudgetExceeded("decision total token budget exceeded")
            self._calls += 1
            self._reserved_input_tokens += estimated_input_tokens
            return _DecisionReservation(self, estimated_input_tokens)

    def _consume(self, reservation: _DecisionReservation) -> None:
        if not isinstance(reservation, _DecisionReservation) or reservation.budget is not self:
            raise ValueError("reservation belongs to a different budget")
        if reservation.released:
            raise ValueError("reservation is already released")
        self._reserved_input_tokens -= reservation.input_tokens
        reservation.released = True

    def release(self, reservation: _DecisionReservation) -> None:
        with self._lock:
            if not isinstance(reservation, _DecisionReservation) or reservation.budget is not self:
                raise ValueError("reservation belongs to a different budget")
            if reservation.released:
                return
            self._reserved_input_tokens -= reservation.input_tokens
            reservation.released = True

    def record(self, usage: TokenUsage, *, reservation: _DecisionReservation | None = None) -> None:
        if not isinstance(usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        with self._lock:
            if reservation is not None:
                self._consume(reservation)
            self._input_tokens += usage.input_tokens
            self._output_tokens += usage.output_tokens
            if self.max_input_tokens is not None and self._input_tokens > self.max_input_tokens:
                raise DecisionBudgetExceeded("decision input token budget exceeded")
            if (
                self.max_total_tokens is not None
                and self._input_tokens + self._output_tokens > self.max_total_tokens
            ):
                raise DecisionBudgetExceeded("decision total token budget exceeded")

    def fresh_copy(self) -> "DecisionBudget":
        return DecisionBudget(
            max_calls=self.max_calls,
            max_input_tokens=self.max_input_tokens,
            max_total_tokens=self.max_total_tokens,
        )

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "calls": self._calls,
                "input_tokens": self._input_tokens,
                "output_tokens": self._output_tokens,
                "total_tokens": self._input_tokens + self._output_tokens,
                "reserved_input_tokens": self._reserved_input_tokens,
            }


@runtime_checkable
class DecisionProvider(Protocol):
    provider_id: str
    version: str

    def capabilities(self) -> DecisionCapabilities:
        ...

    def evaluate(
        self,
        candidate: DecisionCandidate,
        questions: Sequence[DecisionQuestion],
        *,
        timeout: float | None = None,
        cancellation: Cancellation | None = None,
    ) -> DecisionResponse:
        ...


class MockDecisionProvider:
    """Deterministic, network-free provider for tests and local rule-only mode."""

    provider_id = "mock"
    version = "1"

    def __init__(
        self,
        answers: Mapping[str, Mapping[DecisionQuestion, float]] | None = None,
        *,
        responder: Callable[[DecisionCandidate, tuple[DecisionQuestion, ...]], Mapping[Any, Any]] | None = None,
        model_id: str = "mock-jev-v1",
        supported_questions: Sequence[DecisionQuestion] | None = None,
        budget: DecisionBudget | None = None,
        usage: TokenUsage | None = None,
    ) -> None:
        if answers is not None and responder is not None:
            raise ValueError("provide answers or responder, not both")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("model_id must be a non-empty string")
        self.model_id = model_id.strip()
        self._answers = {
            str(candidate_id): dict(values)
            for candidate_id, values in (answers or {}).items()
        }
        self._responder = responder
        if supported_questions is not None:
            if isinstance(supported_questions, (str, bytes)) or not isinstance(supported_questions, Sequence):
                raise TypeError("supported_questions must be a sequence of DecisionQuestion values")
            if any(not isinstance(question, DecisionQuestion) for question in supported_questions):
                raise TypeError("supported_questions must contain DecisionQuestion values")
        self._supported = frozenset(
            DecisionQuestion if supported_questions is None else supported_questions
        )
        if budget is not None and not isinstance(budget, DecisionBudget):
            raise TypeError("budget must be a DecisionBudget or None")
        self._budget = budget
        self._usage = usage or TokenUsage(1, 1)
        if not isinstance(self._usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        self._calls = 0
        self._lock = threading.Lock()

    @property
    def calls(self) -> int:
        with self._lock:
            return self._calls

    @property
    def budget(self) -> DecisionBudget | None:
        return self._budget

    def with_fresh_budget(self) -> "MockDecisionProvider":
        if self._budget is None:
            return self
        clone = copy.copy(self)
        clone._budget = self._budget.fresh_copy()
        return clone

    def capabilities(self) -> DecisionCapabilities:
        return DecisionCapabilities(
            provider_id=self.provider_id,
            model_id=self.model_id,
            version=self.version,
            supported_questions=self._supported,
            supports_vision=False,
        )

    def evaluate(
        self,
        candidate: DecisionCandidate,
        questions: Sequence[DecisionQuestion],
        *,
        timeout: float | None = None,
        cancellation: Cancellation | None = None,
    ) -> DecisionResponse:
        if not isinstance(candidate, DecisionCandidate):
            raise TypeError("candidate must be a DecisionCandidate")
        questions = _normalize_questions(questions)
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive finite number or None")
        if cancellation is not None:
            cancellation.check()
        estimated_input = sum(
            estimate_tokens(text) for text in (candidate.older_text, candidate.newer_text)
        ) + 8 * len(questions)
        reservation = None
        if self._budget is not None:
            reservation = self._budget.begin_call(estimated_input)
        try:
            with self._lock:
                self._calls += 1
            if self._responder is not None:
                raw = self._responder(candidate, questions)
            else:
                raw = self._answers.get(candidate.candidate_id)
                if raw is None:
                    raise DecisionResponseError("mock provider has no answers for this candidate")
            answers = _validate_answers(raw, questions)
            if cancellation is not None:
                cancellation.check()
            if self._budget is not None:
                self._budget.record(self._usage, reservation=reservation)
            return DecisionResponse(
                candidate_id=candidate.candidate_id,
                answers=answers,
                provider_id=self.provider_id,
                model_id=self.model_id,
                usage=self._usage,
                diagnostics=("mock", f"questions:{QUESTION_VERSION}"),
            )
        except BaseException:
            if self._budget is not None and reservation is not None:
                self._budget.release(reservation)
            raise


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number: {value}")


def _validate_timeout(timeout: float | None) -> float:
    if timeout is None:
        raise ValueError("timeout must not be None")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(float(timeout))
        or timeout <= 0
    ):
        raise ValueError("timeout must be a positive finite number")
    return float(timeout)


class TypeSafeJevProvider:
    """Opt-in System One decision provider (TypeSafe / OpenCode / custom) using Noul questions."""

    provider_id = "typesafe-jev"
    version = "1"

    def __init__(
        self,
        endpoint: str = DEFAULT_ENDPOINT,
        model: str = DEFAULT_MODEL,
        *,
        enabled: bool = False,
        api_key: str | None = None,
        api_key_env: str = DEFAULT_API_KEY_ENV,
        timeout: float = 30.0,
        max_concurrency: int = 4,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff: float = DEFAULT_RETRY_BACKOFF,
        budget: DecisionBudget | None = None,
        max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_snippet_chars: int = DEFAULT_MAX_SNIPPET_CHARS,
        redaction_terms: Sequence[str] = (),
        user_agent: str = "ChatLens/analytics",
        provider_id: str = "typesafe-jev",
        extra_headers: Mapping[str, str] | None = None,
        session_id: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        endpoint, endpoint_host = _validate_endpoint(
            endpoint,
            DecisionConfigurationError,
            label="decision",
        )
        if not isinstance(model, str) or not model.strip():
            raise DecisionConfigurationError("model must be a non-empty string")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise DecisionConfigurationError("provider_id must be a non-empty string")
        if not isinstance(enabled, bool):
            raise DecisionConfigurationError("enabled must be a boolean")
        if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
            raise DecisionConfigurationError("api_key must be a non-empty string or None")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise DecisionConfigurationError("api_key_env must be a non-empty string")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise DecisionConfigurationError("timeout must be a positive finite number")
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
            raise DecisionConfigurationError("max_concurrency must be a positive integer")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 10:
            raise DecisionConfigurationError("max_retries must be an integer between 0 and 10")
        if (
            isinstance(retry_backoff, bool)
            or not isinstance(retry_backoff, (int, float))
            or not math.isfinite(float(retry_backoff))
            or not 0 <= retry_backoff <= 60
        ):
            raise DecisionConfigurationError("retry_backoff must be between 0 and 60 seconds")
        for name, value in (
            ("max_request_bytes", max_request_bytes),
            ("max_response_bytes", max_response_bytes),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise DecisionConfigurationError(f"{name} must be a positive integer")
        if (
            isinstance(max_snippet_chars, bool)
            or not isinstance(max_snippet_chars, int)
            or not 1 <= max_snippet_chars <= 10_000
        ):
            raise DecisionConfigurationError("max_snippet_chars must be an integer between 1 and 10000")
        if isinstance(redaction_terms, str) or not isinstance(redaction_terms, Sequence):
            raise DecisionConfigurationError("redaction_terms must be a sequence of strings")
        if any(not isinstance(term, str) for term in redaction_terms):
            raise DecisionConfigurationError("redaction_terms must contain strings")
        if budget is not None and not isinstance(budget, DecisionBudget):
            raise DecisionConfigurationError("budget must be a DecisionBudget or None")
        if not isinstance(user_agent, str) or not user_agent.strip():
            raise DecisionConfigurationError("user_agent must be a non-empty string")
        if not callable(sleep):
            raise DecisionConfigurationError("sleep must be callable")
        normalized_headers = _normalize_extra_headers(
            extra_headers,
            session_id,
            DecisionConfigurationError,
        )
        self._endpoint = endpoint
        self._endpoint_host = endpoint_host
        self.provider_id = provider_id.strip()
        self.model_id = model.strip()
        self._enabled = enabled
        self._api_key = api_key.strip() if isinstance(api_key, str) else None
        self._api_key_env = api_key_env.strip()
        self._timeout = float(timeout)
        self._max_retries = max_retries
        self._retry_backoff = float(retry_backoff)
        self._budget = budget
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._max_snippet_chars = max_snippet_chars
        self._redaction_terms = tuple(redaction_terms)
        self._user_agent = user_agent.strip()
        self._extra_headers = normalized_headers
        self._sleep = sleep
        self._semaphore = threading.BoundedSemaphore(max_concurrency)
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def endpoint_host(self) -> str:
        return self._endpoint_host

    @property
    def budget(self) -> DecisionBudget | None:
        return self._budget

    def with_fresh_budget(
        self,
        *,
        redaction_terms: Sequence[str] | None = None,
    ) -> "TypeSafeJevProvider":
        extra_terms: list[str] = list(self._redaction_terms)
        changed_terms = False
        if redaction_terms is not None:
            if isinstance(redaction_terms, str) or not isinstance(redaction_terms, Sequence):
                raise DecisionConfigurationError("redaction_terms must be a sequence of strings")
            for term in redaction_terms:
                if not isinstance(term, str):
                    raise DecisionConfigurationError("redaction_terms must contain strings")
                if term not in extra_terms:
                    extra_terms.append(term)
                    changed_terms = True
        if self._budget is None and not changed_terms:
            return self
        clone = copy.copy(self)
        if self._budget is not None:
            clone._budget = self._budget.fresh_copy()
        if changed_terms:
            clone._redaction_terms = tuple(extra_terms)
        return clone

    def __repr__(self) -> str:
        return (
            f"TypeSafeJevProvider(provider_id={self.provider_id!r}, "
            f"model={self.model_id!r}, enabled={self._enabled})"
        )

    def capabilities(self) -> DecisionCapabilities:
        return DecisionCapabilities(
            provider_id=self.provider_id,
            model_id=self.model_id,
            version=self.version,
            supported_questions=frozenset(DecisionQuestion),
            supports_vision=False,
        )

    def _api_key_value(self) -> str | None:
        if self._api_key is not None:
            return self._api_key
        value = os.environ.get(self._api_key_env)
        return value.strip() if isinstance(value, str) and value.strip() else None

    def _payload(
        self,
        candidate: DecisionCandidate,
        questions: Sequence[DecisionQuestion],
    ) -> tuple[dict[str, Any], bool]:
        older = redact_text(
            candidate.older_text,
            max_chars=self._max_snippet_chars,
            terms=self._redaction_terms,
        )
        newer = redact_text(
            candidate.newer_text,
            max_chars=self._max_snippet_chars,
            terms=self._redaction_terms,
        )
        if not older or not newer:
            raise DecisionRequestError("candidate text is empty after redaction")
        truncated = (
            len(candidate.older_text) > self._max_snippet_chars
            or len(candidate.newer_text) > self._max_snippet_chars
        )
        payload_questions: dict[str, Any] = {}
        for question in questions:
            instructions, true_meaning, false_meaning = _QUESTION_SPECS[question]
            payload_questions[question.value] = {
                "type": "noul",
                "instructions": instructions,
                "criteria": {"true": true_meaning, "false": false_meaning},
            }
        return {
            "model": self.model_id,
            "state": {"older_message": older, "newer_message": newer},
            "questions": payload_questions,
        }, truncated

    def _encode_payload(self, payload: Mapping[str, Any]) -> bytes:
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise DecisionRequestError("decision request is not JSON serializable") from error
        if len(body) > self._max_request_bytes:
            raise DecisionRequestError("decision request exceeded the size limit")
        return body

    def _post_once(
        self,
        body: bytes,
        timeout: float,
        api_key: str,
        cancellation: Cancellation | None,
    ) -> bytes:
        headers = {key: value for key, value in self._extra_headers}
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json"
        headers["Authorization"] = f"Bearer {api_key}"
        headers["User-Agent"] = self._user_agent
        request = urllib.request.Request(
            self._endpoint,
            data=body,
            headers=headers,
            method="POST",
        )
        with self._semaphore:
            if cancellation is not None:
                cancellation.check()
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read(self._max_response_bytes + 1)
        if len(raw) > self._max_response_bytes:
            raise DecisionResponseError("decision response exceeded the size limit")
        return raw

    def _post_with_retries(
        self,
        body: bytes,
        timeout: float,
        api_key: str,
        cancellation: Cancellation | None,
    ) -> tuple[bytes, int]:
        retries = 0
        while True:
            if cancellation is not None:
                cancellation.check()
            try:
                return self._post_once(body, timeout, api_key, cancellation), retries
            except urllib.error.HTTPError as error:
                status = error.code
                retry_after = _retry_after_seconds(error.headers)
                error.close()
                if status not in _RETRYABLE_STATUSES or retries >= self._max_retries:
                    raise DecisionHTTPError(status) from error
                retries += 1
                if retry_after is not None:
                    delay = retry_after
                else:
                    delay = min(
                        _MAX_BACKOFF_SECONDS,
                        self._retry_backoff * (2 ** (retries - 1)),
                    )
                _sleep_with_cancellation(delay, cancellation, self._sleep)
            except (TimeoutError, socket.timeout) as error:
                raise DecisionTimeout("decision request timed out") from error
            except urllib.error.URLError as error:
                if isinstance(error.reason, (TimeoutError, socket.timeout)):
                    raise DecisionTimeout("decision request timed out") from error
                raise DecisionNetworkError("decision endpoint is unavailable") from error
            except http.client.HTTPException as error:
                raise DecisionResponseError("decision response was truncated") from error
            except OSError as error:
                raise DecisionNetworkError("decision endpoint is unavailable") from error

    def _parse_response(
        self,
        raw: bytes,
        questions: Sequence[DecisionQuestion],
        estimated_input_tokens: int,
    ) -> tuple[dict[DecisionQuestion, float], str, TokenUsage, tuple[str, ...]]:
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise DecisionResponseError("decision response is not valid JSON") from error
        if not isinstance(body, Mapping):
            raise DecisionResponseError("decision response must be a JSON object")
        answers_raw = body.get("answers")
        if not isinstance(answers_raw, Mapping):
            raise DecisionResponseError("decision response has no answers")
        answers = _extract_noul_answers(answers_raw, questions)
        model_id = body.get("model")
        if not isinstance(model_id, str) or not model_id.strip():
            model_id = self.model_id
        else:
            model_id = model_id.strip()
        usage_raw = body.get("usage")
        usage: TokenUsage | None = None
        estimated = False
        if isinstance(usage_raw, Mapping):
            input_tokens = usage_raw.get("input_tokens")
            has_output = "output_tokens" in usage_raw and usage_raw.get("output_tokens") is not None
            output_tokens = usage_raw.get("output_tokens", 0) if not has_output else usage_raw.get("output_tokens")
            if (
                isinstance(input_tokens, int)
                and not isinstance(input_tokens, bool)
                and input_tokens >= 0
                and isinstance(output_tokens, int)
                and not isinstance(output_tokens, bool)
                and output_tokens >= 0
            ):
                usage = TokenUsage(input_tokens, output_tokens)
            else:
                estimated = True
        else:
            estimated = True
        if usage is None:
            usage = TokenUsage(estimated_input_tokens, 0)
        diagnostics = ("usage_estimated",) if estimated else ()
        return answers, model_id, usage, diagnostics

    def evaluate(
        self,
        candidate: DecisionCandidate,
        questions: Sequence[DecisionQuestion],
        *,
        timeout: float | None = None,
        cancellation: Cancellation | None = None,
    ) -> DecisionResponse:
        if not self._enabled:
            raise DecisionProviderDisabled("decision provider is disabled; explicit opt-in is required")
        if not isinstance(candidate, DecisionCandidate):
            raise TypeError("candidate must be a DecisionCandidate")
        questions = _normalize_questions(questions)
        request_timeout = self._timeout if timeout is None else _validate_timeout(timeout)
        if cancellation is not None:
            cancellation.check()
        api_key = self._api_key_value()
        if api_key is None:
            raise DecisionAuthenticationError("decision API key is not configured")
        payload, truncated = self._payload(candidate, questions)
        body = self._encode_payload(payload)
        estimated_input = max(1, len(body))
        reservation = None
        if self._budget is not None:
            reservation = self._budget.begin_call(estimated_input)
        try:
            raw, retries = self._post_with_retries(
                body,
                request_timeout,
                api_key,
                cancellation,
            )
            answers, model_id, usage, diagnostics = self._parse_response(
                raw,
                questions,
                estimated_input,
            )
            if self._budget is not None:
                self._budget.record(usage, reservation=reservation)
            extra: list[str] = []
            if retries:
                extra.append(f"retries:{retries}")
            if truncated:
                extra.append("snippet_truncated")
            extra.append(f"questions:{QUESTION_VERSION}")
            extra.append(f"redaction:{REDACTION_VERSION}")
            return DecisionResponse(
                candidate_id=candidate.candidate_id,
                answers=answers,
                provider_id=self.provider_id,
                model_id=model_id,
                usage=usage,
                diagnostics=tuple(extra) + diagnostics,
            )
        except BaseException:
            if self._budget is not None and reservation is not None:
                self._budget.release(reservation)
            raise


def evaluate_decision(
    provider: DecisionProvider,
    candidate: DecisionCandidate,
    questions: Sequence[DecisionQuestion],
    *,
    policy: DecisionPolicy | None = None,
    timeout: float | None = None,
    cancellation: Cancellation | None = None,
) -> DecisionEvaluation:
    """Evaluate one candidate; provider failures become ``UNCERTAIN``, never ``UNRELATED``."""
    if not isinstance(candidate, DecisionCandidate):
        raise TypeError("candidate must be a DecisionCandidate")
    questions = _normalize_questions(questions)
    try:
        response = provider.evaluate(
            candidate,
            questions,
            timeout=timeout,
            cancellation=cancellation,
        )
    except DecisionError as error:
        return DecisionEvaluation(
            candidate_id=candidate.candidate_id,
            status=DecisionStatus.uncertain,
            relation=DecisionRelation.uncertain,
            answers={},
            provider_id=getattr(provider, "provider_id", None),
            model_id=None,
            usage=TokenUsage(),
            diagnostics=(f"provider_error:{type(error).__name__}",),
            error_type=type(error).__name__,
        )
    selected = policy or DecisionPolicy()
    relation = selected.compose(response.answers, questions)
    status = DecisionStatus.answered if relation is not DecisionRelation.uncertain else DecisionStatus.uncertain
    return DecisionEvaluation(
        candidate_id=candidate.candidate_id,
        status=status,
        relation=relation,
        answers=response.answers,
        provider_id=response.provider_id,
        model_id=response.model_id,
        usage=response.usage,
        diagnostics=response.diagnostics + (f"policy:{selected.version}",),
    )


def create_jev_provider(
    profile: str = "typesafe",
    *,
    endpoint: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
    provider_id: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    session_id: str | None = None,
    **kwargs: Any,
) -> TypeSafeJevProvider:
    """Create a Jev decision provider from a preset profile or custom HTTPS endpoint."""
    if not isinstance(profile, str) or not profile.strip():
        raise DecisionConfigurationError("profile must be a non-empty string")
    normalized = profile.strip().lower().replace("_", "-")
    preset = JEV_PROVIDER_PROFILES.get(normalized)
    if preset is None:
        raise DecisionConfigurationError(f"unknown decision provider profile: {normalized}")
    resolved_endpoint = endpoint if endpoint is not None else preset["endpoint"]
    if resolved_endpoint is None:
        raise DecisionConfigurationError(f"endpoint is required for profile: {normalized}")
    resolved_model = model if model is not None else preset["model"]
    resolved_env = api_key_env if api_key_env is not None else preset["api_key_env"]
    resolved_provider_id = provider_id if provider_id is not None else preset["provider_id"]
    return TypeSafeJevProvider(
        resolved_endpoint,
        resolved_model,
        api_key=api_key,
        api_key_env=resolved_env,
        provider_id=resolved_provider_id,
        extra_headers=extra_headers,
        session_id=session_id,
        **kwargs,
    )
