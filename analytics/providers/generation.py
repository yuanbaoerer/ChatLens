"""Typed generation providers for opt-in, bounded OpenAI-compatible calls.

The module separates the provider contract from analyzer/report logic. It never
logs prompts, responses, endpoints with credentials, or API keys. The real
provider is disabled unless ``enabled=True`` is supplied by the caller.
"""
from __future__ import annotations
import copy

import http.client
import json
import math
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from analytics.analyzer import Cancellation
from analytics.providers.schema import SchemaValidationError, validate_json_schema

DEFAULT_API_KEY_ENV = "CHATLENS_GENERATION_API_KEY"
DEFAULT_MAX_RESPONSE_BYTES = 4_000_000
DEFAULT_MAX_REQUEST_BYTES = 1_000_000
OPENCODE_GO_GENERATION_ENDPOINT = "https://opencode.ai/inference/go/openai/v1/chat/completions"
OPENCODE_ZEN_GENERATION_ENDPOINT = "https://opencode.ai/zen/v1/chat/completions"
OPENCODE_API_KEY_ENV = "OPENCODE_API_KEY"
GENERATION_PROVIDER_PROFILES = MappingProxyType({
    "openai-compatible": MappingProxyType({
        "provider_id": "openai-compatible",
        "endpoint": None,
        "api_key_env": DEFAULT_API_KEY_ENV,
    }),
    "opencode-go": MappingProxyType({
        "provider_id": "opencode-go",
        "endpoint": OPENCODE_GO_GENERATION_ENDPOINT,
        "api_key_env": OPENCODE_API_KEY_ENV,
    }),
    "opencode-zen": MappingProxyType({
        "provider_id": "opencode-zen",
        "endpoint": OPENCODE_ZEN_GENERATION_ENDPOINT,
        "api_key_env": OPENCODE_API_KEY_ENV,
    }),
})
_MAX_RETRY_AFTER_SECONDS = 60.0
_MAX_BACKOFF_SECONDS = 30.0
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
_RESERVED_HEADER_NAMES = frozenset({
    "authorization",
    "content-type",
    "accept",
    "host",
    "content-length",
    "transfer-encoding",
    "user-agent",
})
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


class GenerationError(RuntimeError):
    """Base class for generation provider failures."""


class GenerationConfigurationError(GenerationError):
    """Raised when provider configuration is invalid."""


class ProviderDisabled(GenerationError):
    """Raised when a real provider is used without explicit opt-in."""


class GenerationBudgetExceeded(GenerationError):
    """Raised when a call or token budget would be exceeded."""


class GenerationSchemaError(GenerationError):
    """Raised when model output is not valid structured JSON for the schema."""


class GenerationTimeout(GenerationError):
    """Raised when a provider call exceeds its timeout."""


class GenerationNetworkError(GenerationError):
    """Raised when the provider cannot be reached."""


class GenerationHTTPError(GenerationError):
    """Raised when the provider returns an HTTP error."""

    def __init__(self, status: int) -> None:
        self.status = int(status)
        super().__init__(f"generation endpoint returned HTTP {self.status}")


class GenerationResponseError(GenerationError):
    """Raised when the provider response envelope is malformed."""


class GenerationRequestError(GenerationError):
    """Raised when an outgoing generation request exceeds provider limits."""


def _validate_endpoint(
    endpoint: Any,
    error_cls: type[Exception],
    *,
    label: str,
) -> tuple[str, str]:
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise error_cls("endpoint must be a non-empty URL")
    normalized = endpoint.strip()
    try:
        parsed = urlsplit(normalized)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            raise error_cls("endpoint must use http or https")
        if not parsed.hostname:
            raise error_cls("endpoint must include a host")
        if parsed.username is not None or parsed.password is not None:
            raise error_cls("endpoint must not contain credentials")
        if parsed.fragment:
            raise error_cls("endpoint must not contain a fragment")
        host = parsed.hostname.lower()
        if scheme == "http" and host not in ("localhost", "127.0.0.1", "::1"):
            raise error_cls(f"remote {label} endpoints must use https")
        port = parsed.port
    except ValueError as error:
        raise error_cls("endpoint is not a valid URL") from error
    host_display = f"[{host}]" if ":" in host else host
    if port is not None:
        host_display = f"{host_display}:{port}"
    return normalized, host_display


def _normalize_extra_headers(
    extra_headers: Mapping[str, str] | None,
    session_id: str | None,
    error_cls: type[Exception],
) -> tuple[tuple[str, str], ...]:
    headers: list[tuple[str, str]] = []
    seen: set[str] = set()
    if extra_headers is not None:
        if not isinstance(extra_headers, Mapping):
            raise error_cls("extra_headers must be a mapping or None")
        for key, value in extra_headers.items():
            if not isinstance(key, str) or not key.strip():
                raise error_cls("extra_headers keys must be non-empty strings")
            if not isinstance(value, str):
                raise error_cls("extra_headers values must be strings")
            clean_key = key.strip()
            if _CONTROL_CHAR_RE.search(clean_key) or not _HEADER_NAME_RE.match(clean_key):
                raise error_cls("extra_headers contains an invalid header name")
            if _CONTROL_CHAR_RE.search(value):
                raise error_cls("extra_headers contains control characters")
            lowered = clean_key.lower()
            if lowered in _RESERVED_HEADER_NAMES:
                raise error_cls(f"extra_headers cannot override reserved header: {lowered}")
            if lowered in seen:
                raise error_cls(f"extra_headers contains duplicate header: {lowered}")
            seen.add(lowered)
            headers.append((clean_key, value.strip()))
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise error_cls("session_id must be a non-empty string or None")
        clean_session = session_id.strip()
        if len(clean_session) > 256 or _CONTROL_CHAR_RE.search(clean_session):
            raise error_cls("session_id must be at most 256 characters without control characters")
        if "x-opencode-session" in seen:
            raise error_cls("duplicate x-opencode-session header")
        headers.append(("x-opencode-session", clean_session))
    return tuple(headers)


def _retry_after_seconds(headers: Any) -> float | None:
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or not 0.0 <= value <= _MAX_RETRY_AFTER_SECONDS:
        return None
    return value


def _sleep_with_cancellation(
    delay: float,
    cancellation: Cancellation | None,
    sleep: Callable[[float], None],
) -> None:
    remaining = max(0.0, float(delay))
    while remaining > 0:
        if cancellation is not None:
            cancellation.check()
        chunk = min(remaining, 0.25)
        sleep(chunk)
        remaining -= chunk
    if cancellation is not None:
        cancellation.check()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so bearer credentials cannot be forwarded to a new host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def estimate_tokens(text: str) -> int:
    """Conservative dependency-free token estimate for preflight budgeting.

    The UTF-8 byte length is a safe upper bound for byte-level BPE tokenizers
    and avoids the several-fold underestimation of CJK text by ``len/4``.
    """
    return max(1, len(str(text or "").encode("utf-8")))


@dataclass(frozen=True)
class GenerationMessage:
    role: str
    content: str

    def __post_init__(self) -> None:
        if not isinstance(self.role, str) or self.role not in ("system", "user", "assistant"):
            raise ValueError("message role must be system, user or assistant")
        if not isinstance(self.content, str) or not self.content:
            raise ValueError("message content must be a non-empty string")

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class GenerationRequest:
    messages: tuple[GenerationMessage, ...]
    response_schema: Mapping[str, Any] | None = None
    max_output_tokens: int | None = None
    temperature: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))
        if not self.messages or any(not isinstance(item, GenerationMessage) for item in self.messages):
            raise ValueError("messages must contain GenerationMessage values")
        if self.response_schema is not None:
            if not isinstance(self.response_schema, Mapping):
                raise TypeError("response_schema must be a mapping or None")
            object.__setattr__(self, "response_schema", MappingProxyType(dict(self.response_schema)))
        if self.max_output_tokens is not None:
            if (
                isinstance(self.max_output_tokens, bool)
                or not isinstance(self.max_output_tokens, int)
                or self.max_output_tokens < 1
            ):
                raise ValueError("max_output_tokens must be a positive integer or None")
        if self.temperature is not None:
            if (
                isinstance(self.temperature, bool)
                or not isinstance(self.temperature, (int, float))
                or not 0.0 <= float(self.temperature) <= 2.0
            ):
                raise ValueError("temperature must be between 0 and 2 or None")
        if not isinstance(self.metadata, Mapping):
            raise TypeError("metadata must be a mapping")
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    def estimated_input_tokens(self) -> int:
        return sum(estimate_tokens(message.content) + 4 for message in self.messages)

    def provider_messages(self) -> list[dict[str, str]]:
        return [message.to_dict() for message in self.messages]


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class GenerationResponse:
    output: Mapping[str, Any]
    provider_id: str
    model_id: str
    usage: TokenUsage
    finish_reason: str | None = None
    diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.output, Mapping):
            raise TypeError("generation output must be a mapping")
        object.__setattr__(self, "output", MappingProxyType(dict(self.output)))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))

    def to_dict(self) -> dict[str, Any]:
        return {
            "output": dict(self.output),
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "finish_reason": self.finish_reason,
            "diagnostics": list(self.diagnostics),
        }


@dataclass
class _BudgetReservation:
    budget: "GenerationBudget"
    input_tokens: int
    output_tokens: int
    released: bool = False


class GenerationBudget:
    """Thread-safe call/token budget shared by provider calls in one run."""

    def __init__(
        self,
        *,
        max_calls: int | None = None,
        max_input_tokens: int | None = None,
        max_output_tokens: int | None = None,
        max_total_tokens: int | None = None,
    ) -> None:
        for name, value in (
            ("max_calls", max_calls),
            ("max_input_tokens", max_input_tokens),
            ("max_output_tokens", max_output_tokens),
            ("max_total_tokens", max_total_tokens),
        ):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError(f"{name} must be a positive integer or None")
        self.max_calls = max_calls
        self.max_input_tokens = max_input_tokens
        self.max_output_tokens = max_output_tokens
        self.max_total_tokens = max_total_tokens
        self._lock = threading.RLock()
        self._calls = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._reserved_input_tokens = 0
        self._reserved_output_tokens = 0

    @property
    def requires_output_limit(self) -> bool:
        """Whether a provider must supply max_output_tokens for preflight safety."""
        return self.max_output_tokens is not None or self.max_total_tokens is not None

    def begin_call(
        self,
        estimated_input_tokens: int,
        requested_output_tokens: int = 0,
    ) -> _BudgetReservation:
        if (
            isinstance(estimated_input_tokens, bool)
            or not isinstance(estimated_input_tokens, int)
            or estimated_input_tokens < 0
        ):
            raise ValueError("estimated_input_tokens must be a non-negative integer")
        if (
            isinstance(requested_output_tokens, bool)
            or not isinstance(requested_output_tokens, int)
            or requested_output_tokens < 0
        ):
            raise ValueError("requested_output_tokens must be a non-negative integer")
        with self._lock:
            if self.max_calls is not None and self._calls + 1 > self.max_calls:
                raise GenerationBudgetExceeded("generation call budget exceeded")
            if (
                self.max_input_tokens is not None
                and self._input_tokens
                + self._reserved_input_tokens
                + estimated_input_tokens
                > self.max_input_tokens
            ):
                raise GenerationBudgetExceeded("generation input token budget exceeded")
            if (
                self.max_output_tokens is not None
                and self._output_tokens
                + self._reserved_output_tokens
                + requested_output_tokens
                > self.max_output_tokens
            ):
                raise GenerationBudgetExceeded("generation output token budget exceeded")
            if self.max_total_tokens is not None and (
                self._input_tokens
                + self._output_tokens
                + self._reserved_input_tokens
                + self._reserved_output_tokens
                + estimated_input_tokens
                + requested_output_tokens
                > self.max_total_tokens
            ):
                raise GenerationBudgetExceeded("generation total token budget exceeded")
            self._calls += 1
            self._reserved_input_tokens += estimated_input_tokens
            self._reserved_output_tokens += requested_output_tokens
            return _BudgetReservation(self, estimated_input_tokens, requested_output_tokens)

    def _consume(self, reservation: _BudgetReservation) -> None:
        if not isinstance(reservation, _BudgetReservation) or reservation.budget is not self:
            raise ValueError("reservation belongs to a different budget")
        if reservation.released:
            raise ValueError("reservation is already released")
        self._reserved_input_tokens -= reservation.input_tokens
        self._reserved_output_tokens -= reservation.output_tokens
        reservation.released = True

    def release(self, reservation: _BudgetReservation) -> None:
        with self._lock:
            if not isinstance(reservation, _BudgetReservation) or reservation.budget is not self:
                raise ValueError("reservation belongs to a different budget")
            if reservation.released:
                return
            self._reserved_input_tokens -= reservation.input_tokens
            self._reserved_output_tokens -= reservation.output_tokens
            reservation.released = True

    def record(
        self,
        usage: TokenUsage,
        *,
        reservation: _BudgetReservation | None = None,
    ) -> None:
        if not isinstance(usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        with self._lock:
            if reservation is not None:
                self._consume(reservation)
            self._input_tokens += usage.input_tokens
            self._output_tokens += usage.output_tokens
            if self.max_input_tokens is not None and self._input_tokens > self.max_input_tokens:
                raise GenerationBudgetExceeded("generation input token budget exceeded")
            if self.max_output_tokens is not None and self._output_tokens > self.max_output_tokens:
                raise GenerationBudgetExceeded("generation output token budget exceeded")
            if self.max_total_tokens is not None and self._input_tokens + self._output_tokens > self.max_total_tokens:
                raise GenerationBudgetExceeded("generation total token budget exceeded")

    def fresh_copy(self) -> "GenerationBudget":
        return GenerationBudget(
            max_calls=self.max_calls,
            max_input_tokens=self.max_input_tokens,
            max_output_tokens=self.max_output_tokens,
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
                "reserved_output_tokens": self._reserved_output_tokens,
            }


@runtime_checkable
class GenerationProvider(Protocol):
    provider_id: str
    model_id: str
    version: str

    def generate(
        self,
        request: GenerationRequest,
        cancellation: Cancellation | None = None,
    ) -> GenerationResponse:
        ...


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number: {value}")


def _validate_output(output: Any, schema: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(output, Mapping):
        raise GenerationSchemaError("generation output must be a JSON object")
    try:
        json.dumps(dict(output), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise GenerationSchemaError("generation output is not JSON serializable") from error
    if schema is not None:
        try:
            validate_json_schema(output, schema)
        except SchemaValidationError as error:
            raise GenerationSchemaError(str(error)) from error
    return output


class MockGenerationProvider:
    """Deterministic, network-free provider for tests and CLI/no-cloud mode."""

    provider_id = "mock"
    version = "1"

    def __init__(
        self,
        outputs: Iterable[Mapping[str, Any]] | None = None,
        *,
        responder: Callable[[GenerationRequest], Mapping[str, Any]] | None = None,
        usage: TokenUsage | None = None,
        model_id: str = "mock-v1",
        budget: GenerationBudget | None = None,
    ) -> None:
        if outputs is not None and responder is not None:
            raise ValueError("provide outputs or responder, not both")
        self._outputs = list(outputs or ())
        if any(not isinstance(item, Mapping) for item in self._outputs):
            raise TypeError("outputs must contain mappings")
        self._responder = responder
        self._usage = usage or TokenUsage(1, 1)
        if not isinstance(self._usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")
        self.model_id = str(model_id)
        self.budget = budget
        self._index = 0
        self._calls = 0
        self._lock = threading.Lock()

    @property
    def calls(self) -> int:
        with self._lock:
            return self._calls

    def with_fresh_budget(self) -> "MockGenerationProvider":
        if self.budget is None:
            return self
        clone = copy.copy(self)
        clone.budget = self.budget.fresh_copy()
        return clone

    def generate(
        self,
        request: GenerationRequest,
        cancellation: Cancellation | None = None,
    ) -> GenerationResponse:
        if cancellation is not None:
            cancellation.check()
        if (
            self.budget is not None
            and self.budget.requires_output_limit
            and request.max_output_tokens is None
        ):
            raise GenerationBudgetExceeded(
                "max_output_tokens is required when an output or total token budget is set"
            )
        reservation = None
        try:
            if self.budget is not None:
                reservation = self.budget.begin_call(
                    request.estimated_input_tokens(),
                    request.max_output_tokens or 0,
                )
            with self._lock:
                self._calls += 1
                if self._responder is not None:
                    output = self._responder(request)
                elif self._index < len(self._outputs):
                    output = self._outputs[self._index]
                    self._index += 1
                else:
                    raise GenerationError("mock generation outputs were exhausted")
            if cancellation is not None:
                cancellation.check()
            mapping = _validate_output(output, request.response_schema)
            if self.budget is not None:
                self.budget.record(self._usage, reservation=reservation)
            return GenerationResponse(
                output=mapping,
                provider_id=self.provider_id,
                model_id=self.model_id,
                usage=self._usage,
                finish_reason="stop",
                diagnostics=("mock",),
            )
        except BaseException:
            if self.budget is not None and reservation is not None:
                self.budget.release(reservation)
            raise


class OpenAICompatibleGenerationProvider:
    """Opt-in OpenAI-compatible chat-completions provider using stdlib HTTP."""

    provider_id = "openai-compatible"
    version = "1"

    def __init__(
        self,
        endpoint: str,
        model: str,
        *,
        enabled: bool = False,
        api_key: str | None = None,
        api_key_env: str = DEFAULT_API_KEY_ENV,
        timeout: float = 30.0,
        max_concurrency: int = 4,
        budget: GenerationBudget | None = None,
        json_mode: bool = True,
        max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        user_agent: str = "ChatLens/analytics",
        provider_id: str = "openai-compatible",
        extra_headers: Mapping[str, str] | None = None,
        session_id: str | None = None,
        max_retries: int = 0,
        retry_backoff: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        endpoint, endpoint_host = _validate_endpoint(
            endpoint,
            GenerationConfigurationError,
            label="generation",
        )
        if not isinstance(model, str) or not model.strip():
            raise GenerationConfigurationError("model must be a non-empty string")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise GenerationConfigurationError("provider_id must be a non-empty string")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise GenerationConfigurationError("timeout must be a positive finite number")
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
            raise GenerationConfigurationError("max_concurrency must be a positive integer")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 10:
            raise GenerationConfigurationError("max_retries must be an integer between 0 and 10")
        if (
            isinstance(retry_backoff, bool)
            or not isinstance(retry_backoff, (int, float))
            or not math.isfinite(float(retry_backoff))
            or not 0 <= retry_backoff <= 60
        ):
            raise GenerationConfigurationError("retry_backoff must be between 0 and 60 seconds")
        if isinstance(max_request_bytes, bool) or not isinstance(max_request_bytes, int) or max_request_bytes < 1:
            raise GenerationConfigurationError("max_request_bytes must be a positive integer")
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes < 1:
            raise GenerationConfigurationError("max_response_bytes must be a positive integer")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise GenerationConfigurationError("api_key_env must be a non-empty string")
        if not isinstance(user_agent, str) or not user_agent.strip():
            raise GenerationConfigurationError("user_agent must be a non-empty string")
        if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
            raise GenerationConfigurationError("api_key must be a non-empty string or None")
        if budget is not None and not isinstance(budget, GenerationBudget):
            raise GenerationConfigurationError("budget must be a GenerationBudget or None")
        if not isinstance(enabled, bool):
            raise GenerationConfigurationError("enabled must be a boolean")
        if not callable(sleep):
            raise GenerationConfigurationError("sleep must be callable")
        normalized_headers = _normalize_extra_headers(
            extra_headers,
            session_id,
            GenerationConfigurationError,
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
        self._json_mode = bool(json_mode)
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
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
    def budget(self) -> GenerationBudget | None:
        return self._budget

    def with_fresh_budget(self) -> "OpenAICompatibleGenerationProvider":
        if self._budget is None:
            return self
        clone = copy.copy(self)
        clone._budget = self._budget.fresh_copy()
        return clone

    def __repr__(self) -> str:
        return (
            f"OpenAICompatibleGenerationProvider(provider_id={self.provider_id!r}, "
            f"model={self.model_id!r}, enabled={self._enabled})"
        )

    def _api_key_value(self) -> str | None:
        if self._api_key is not None:
            return self._api_key
        value = os.environ.get(self._api_key_env)
        return value.strip() if isinstance(value, str) and value.strip() else None

    def _payload(self, request: GenerationRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": request.provider_messages(),
            "stream": False,
        }
        if request.temperature is not None:
            payload["temperature"] = float(request.temperature)
        if request.max_output_tokens is not None:
            payload["max_tokens"] = request.max_output_tokens
        if self._json_mode and request.response_schema is not None:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _encode_payload(self, payload: Mapping[str, Any]) -> bytes:
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise GenerationRequestError("generation request is not JSON serializable") from error
        if len(body) > self._max_request_bytes:
            raise GenerationRequestError("generation request exceeded the size limit")
        return body

    def _post_once(self, body: bytes) -> bytes:
        headers = {key: value for key, value in self._extra_headers}
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json"
        headers["User-Agent"] = self._user_agent
        api_key = self._api_key_value()
        if api_key is not None:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(
            self._endpoint,
            data=body,
            headers=headers,
            method="POST",
        )
        with self._opener.open(request, timeout=self._timeout) as response:
            raw = response.read(self._max_response_bytes + 1)
        if len(raw) > self._max_response_bytes:
            raise GenerationResponseError("generation response exceeded the size limit")
        return raw

    def _post_with_retries(
        self,
        body: bytes,
        cancellation: Cancellation | None,
    ) -> tuple[bytes, int]:
        retries = 0
        while True:
            if cancellation is not None:
                cancellation.check()
            try:
                return self._post_once(body), retries
            except urllib.error.HTTPError as error:
                status = error.code
                retry_after = _retry_after_seconds(error.headers)
                error.close()
                if status not in _RETRYABLE_STATUSES or retries >= self._max_retries:
                    raise GenerationHTTPError(status) from error
                retries += 1
                if retry_after is not None:
                    delay = retry_after
                else:
                    delay = min(
                        _MAX_BACKOFF_SECONDS,
                        self._retry_backoff * (2 ** (retries - 1)),
                    )
                _sleep_with_cancellation(delay, cancellation, self._sleep)
            except urllib.error.URLError as error:
                if isinstance(error.reason, (TimeoutError, socket.timeout)):
                    raise GenerationTimeout("generation request timed out") from error
                raise GenerationNetworkError("generation endpoint is unavailable") from error
            except (TimeoutError, socket.timeout) as error:
                raise GenerationTimeout("generation request timed out") from error
            except http.client.HTTPException as error:
                raise GenerationResponseError("generation response was truncated") from error
            except OSError as error:
                raise GenerationNetworkError("generation endpoint is unavailable") from error

    def _parse_envelope(
        self,
        raw: bytes,
        request: GenerationRequest,
    ) -> tuple[str, TokenUsage, bool, str | None, str]:
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise GenerationResponseError("generation response is not valid JSON") from error
        if not isinstance(body, Mapping):
            raise GenerationResponseError("generation response must be a JSON object")
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise GenerationResponseError("generation response has no choices")
        first = choices[0]
        message = first.get("message")
        if not isinstance(message, Mapping) or not isinstance(message.get("content"), str):
            raise GenerationResponseError("generation response has no message content")
        content = message["content"]
        usage = body.get("usage")
        usage_estimated = False
        input_tokens = 0
        output_tokens = 0
        if isinstance(usage, Mapping):
            if "prompt_tokens" in usage:
                value = usage["prompt_tokens"]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise GenerationResponseError("generation response has invalid usage")
                input_tokens = value
            else:
                input_tokens = request.estimated_input_tokens()
                usage_estimated = True
            if "completion_tokens" in usage:
                value = usage["completion_tokens"]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise GenerationResponseError("generation response has invalid usage")
                output_tokens = value
            else:
                output_tokens = estimate_tokens(content)
                usage_estimated = True
        else:
            # Local OpenAI-compatible servers may omit usage. Account with a
            # conservative estimate rather than silently bypassing token budgets.
            input_tokens = request.estimated_input_tokens()
            output_tokens = estimate_tokens(content)
            usage_estimated = True
        finish_reason = first.get("finish_reason")
        if finish_reason is not None and not isinstance(finish_reason, str):
            raise GenerationResponseError("generation response has invalid finish_reason")
        model_id = body.get("model")
        if not isinstance(model_id, str) or not model_id:
            model_id = self.model_id
        return content, TokenUsage(input_tokens, output_tokens), usage_estimated, finish_reason, model_id

    @staticmethod
    def _parse_content(content: str) -> Mapping[str, Any]:
        try:
            output = json.loads(content, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError) as error:
            raise GenerationSchemaError("generation content is not valid JSON") from error
        if not isinstance(output, Mapping):
            raise GenerationSchemaError("generation content must be a JSON object")
        return output

    def generate(
        self,
        request: GenerationRequest,
        cancellation: Cancellation | None = None,
    ) -> GenerationResponse:
        if not self._enabled:
            raise ProviderDisabled("generation provider is disabled; explicit opt-in is required")
        if cancellation is not None:
            cancellation.check()
        if (
            self._budget is not None
            and self._budget.requires_output_limit
            and request.max_output_tokens is None
        ):
            raise GenerationBudgetExceeded(
                "max_output_tokens is required when an output or total token budget is set"
            )
        body = self._encode_payload(self._payload(request))
        reservation = None
        if self._budget is not None:
            reservation = self._budget.begin_call(
                request.estimated_input_tokens(),
                request.max_output_tokens or 0,
            )
        try:
            with self._semaphore:
                if cancellation is not None:
                    cancellation.check()
                raw, retries = self._post_with_retries(body, cancellation)
                content, usage, usage_estimated, finish_reason, model_id = self._parse_envelope(raw, request)
                if self._budget is not None:
                    self._budget.record(usage, reservation=reservation)
                if cancellation is not None:
                    cancellation.check()
                output = _validate_output(self._parse_content(content), request.response_schema)
                diagnostics = []
                if retries:
                    diagnostics.append(f"retries:{retries}")
                if self._json_mode and request.response_schema:
                    diagnostics.append("json_mode")
                if usage_estimated:
                    diagnostics.append("usage_estimated")
                return GenerationResponse(
                    output=output,
                    provider_id=self.provider_id,
                    model_id=model_id,
                    usage=usage,
                    finish_reason=finish_reason,
                    diagnostics=tuple(diagnostics),
                )
        except BaseException:
            if self._budget is not None and reservation is not None:
                self._budget.release(reservation)
            raise


def create_generation_provider(
    profile: str = "openai-compatible",
    *,
    model: str,
    endpoint: str | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
    provider_id: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    session_id: str | None = None,
    **kwargs: Any,
) -> OpenAICompatibleGenerationProvider:
    """Create a typed generation provider from a named preset or custom endpoint."""
    if not isinstance(profile, str) or not profile.strip():
        raise GenerationConfigurationError("profile must be a non-empty string")
    normalized = profile.strip().lower().replace("_", "-")
    preset = GENERATION_PROVIDER_PROFILES.get(normalized)
    if preset is None:
        raise GenerationConfigurationError(f"unknown generation provider profile: {normalized}")
    resolved_endpoint = endpoint if endpoint is not None else preset["endpoint"]
    if resolved_endpoint is None:
        raise GenerationConfigurationError(f"endpoint is required for profile: {normalized}")
    resolved_env = api_key_env if api_key_env is not None else preset["api_key_env"]
    resolved_provider_id = provider_id if provider_id is not None else preset["provider_id"]
    return OpenAICompatibleGenerationProvider(
        resolved_endpoint,
        model,
        api_key=api_key,
        api_key_env=resolved_env,
        provider_id=resolved_provider_id,
        extra_headers=extra_headers,
        session_id=session_id,
        **kwargs,
    )
