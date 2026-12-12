"""Deterministic local text embeddings for bounded candidate retrieval.

The CL-07 baseline is dependency-free feature hashing: NFKC normalization,
word and character n-gram features, signed hashing into a fixed number of
dimensions, top-feature selection and L2 normalization. It performs no network
or model download, logs no text, and is deterministic across runs and
platforms. Remote embedding providers can implement ``EmbeddingProvider``
later behind explicit opt-in; CL-07 ships only the local baseline.
"""
from __future__ import annotations

import copy
import hashlib
import http.client
import json
import math
import os
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from analytics.analyzer import Cancellation
from analytics.privacy import redact_text
from analytics.providers.generation import (
    _MAX_BACKOFF_SECONDS,
    _RETRYABLE_STATUSES,
    _NoRedirectHandler,
    _reject_json_constant,
    _retry_after_seconds,
    _sleep_with_cancellation,
    _validate_endpoint,
)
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


class EmbeddingNetworkError(EmbeddingError):
    """Raised when the embedding endpoint cannot be reached or times out."""


class EmbeddingHTTPError(EmbeddingError):
    """Raised when the embedding endpoint returns an HTTP error."""

    def __init__(self, status_code: int) -> None:
        self.status_code = int(status_code)
        self.status = self.status_code
        super().__init__(f"embedding endpoint returned HTTP {self.status_code}")


class EmbeddingResponseError(EmbeddingError):
    """Raised when the embedding response envelope or vectors are invalid."""


EMBEDDING_PROVIDER_PROFILES: dict[str, dict[str, Any]] = {
    "openai-compatible": {
        "provider_id": "openai-compatible",
        "endpoint": "https://api.openai.com/v1/embeddings",
        "model": "text-embedding-3-small",
        "api_key_env": "OPENAI_API_KEY",
        "requires_api_key": True,
    },
    "ollama-local": {
        "provider_id": "ollama-local",
        "endpoint": "http://127.0.0.1:11434/v1/embeddings",
        "model": "nomic-embed-text",
        "api_key_env": "OLLAMA_API_KEY",
        "requires_api_key": False,
    },
}

_LOCAL_EMBEDDING_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MAX_EXTRA_HEADERS = 8
_MAX_HEADER_VALUE_CHARS = 256
_EMBEDDING_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_EMBEDDING_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_RESERVED_EMBEDDING_HEADERS = frozenset({
    "authorization",
    "host",
    "content-length",
    "content-type",
    "x-api-key",
    "x-opencode-session",
})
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


def _normalize_embedding_extra_headers(
    extra_headers: Mapping[str, str] | None,
) -> tuple[tuple[str, str], ...]:
    if extra_headers is None:
        return ()
    if not isinstance(extra_headers, Mapping):
        raise EmbeddingConfigurationError("extra_headers must be a mapping or None")
    if len(extra_headers) > _MAX_EXTRA_HEADERS:
        raise EmbeddingConfigurationError(f"extra_headers may contain at most {_MAX_EXTRA_HEADERS} entries")
    headers: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key, value in extra_headers.items():
        if not isinstance(key, str) or not key.strip():
            raise EmbeddingConfigurationError("extra_headers keys must be non-empty strings")
        if not isinstance(value, str):
            raise EmbeddingConfigurationError("extra_headers values must be strings")
        clean_key = key.strip()
        if _EMBEDDING_CONTROL_CHAR_RE.search(clean_key) or not _EMBEDDING_HEADER_NAME_RE.match(clean_key):
            raise EmbeddingConfigurationError("extra_headers contains an invalid header name")
        clean_value = value.strip()
        if _EMBEDDING_CONTROL_CHAR_RE.search(value) or len(clean_value) > _MAX_HEADER_VALUE_CHARS:
            raise EmbeddingConfigurationError("extra_headers contains an invalid header value")
        lowered = clean_key.lower()
        if lowered in _RESERVED_EMBEDDING_HEADERS:
            raise EmbeddingConfigurationError(f"extra_headers cannot override reserved header: {lowered}")
        if lowered in seen:
            raise EmbeddingConfigurationError(f"extra_headers contains duplicate header: {lowered}")
        seen.add(lowered)
        headers.append((clean_key, clean_value))
    return tuple(headers)


def _normalize_redaction_terms(terms: Sequence[str]) -> tuple[str, ...]:
    if isinstance(terms, (str, bytes)) or not isinstance(terms, Sequence):
        raise EmbeddingConfigurationError("redaction_terms must be a sequence of strings")
    cleaned: list[str] = []
    for term in terms:
        if not isinstance(term, str):
            raise EmbeddingConfigurationError("redaction_terms must contain only strings")
        stripped = term.strip()
        if stripped and stripped not in cleaned:
            cleaned.append(stripped)
    return tuple(cleaned)


class OpenAICompatibleEmbeddingProvider:
    """Opt-in OpenAI-compatible embeddings provider using stdlib HTTP."""

    version = "1"

    def __init__(
        self,
        endpoint: str,
        model: str,
        *,
        enabled: bool = False,
        api_key: str | None = None,
        api_key_env: str = "OPENAI_API_KEY",
        timeout: float = 30.0,
        max_batch_size: int = 64,
        max_request_bytes: int = 512_000,
        max_response_bytes: int = 4_000_000,
        dimensions: int = 1536,
        provider_id: str = "openai-compatible",
        extra_headers: Mapping[str, str] | None = None,
        redaction_terms: Sequence[str] = (),
        max_retries: int = 0,
        retry_backoff: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        normalized_endpoint, endpoint_host = _validate_endpoint(
            endpoint,
            EmbeddingConfigurationError,
            label="embedding",
        )
        if not isinstance(model, str) or not model.strip():
            raise EmbeddingConfigurationError("model must be a non-empty string")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise EmbeddingConfigurationError("provider_id must be a non-empty string")
        if not isinstance(enabled, bool):
            raise EmbeddingConfigurationError("enabled must be a boolean")
        if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
            raise EmbeddingConfigurationError("api_key must be a non-empty string or None")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise EmbeddingConfigurationError("api_key_env must be a non-empty string")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise EmbeddingConfigurationError("timeout must be a positive finite number")
        if isinstance(max_batch_size, bool) or not isinstance(max_batch_size, int) or max_batch_size < 1:
            raise EmbeddingConfigurationError("max_batch_size must be a positive integer")
        if isinstance(max_request_bytes, bool) or not isinstance(max_request_bytes, int) or max_request_bytes < 1:
            raise EmbeddingConfigurationError("max_request_bytes must be a positive integer")
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes < 1:
            raise EmbeddingConfigurationError("max_response_bytes must be a positive integer")
        if isinstance(dimensions, bool) or not isinstance(dimensions, int) or dimensions < 1:
            raise EmbeddingConfigurationError("dimensions must be a positive integer")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 10:
            raise EmbeddingConfigurationError("max_retries must be an integer between 0 and 10")
        if (
            isinstance(retry_backoff, bool)
            or not isinstance(retry_backoff, (int, float))
            or not math.isfinite(float(retry_backoff))
            or not 0 <= retry_backoff <= 60
        ):
            raise EmbeddingConfigurationError("retry_backoff must be between 0 and 60 seconds")
        if not callable(sleep):
            raise EmbeddingConfigurationError("sleep must be callable")
        normalized_headers = _normalize_embedding_extra_headers(extra_headers)
        normalized_terms = _normalize_redaction_terms(redaction_terms)
        parsed_host = (urlsplit(normalized_endpoint).hostname or "").lower()

        self._endpoint = normalized_endpoint
        self._endpoint_host = endpoint_host
        self._is_local_endpoint = parsed_host in _LOCAL_EMBEDDING_HOSTS
        self.provider_id = provider_id.strip()
        self.model_id = model.strip()
        self._enabled = enabled
        self._api_key = api_key.strip() if isinstance(api_key, str) else None
        self._api_key_env = api_key_env.strip()
        self._timeout = float(timeout)
        self._max_batch_size = max_batch_size
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._dimensions = dimensions
        self._extra_headers = normalized_headers
        self._redaction_terms = normalized_terms
        self._max_retries = max_retries
        self._retry_backoff = float(retry_backoff)
        self._sleep = sleep
        self._user_agent = "ChatLens/analytics"
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def endpoint_host(self) -> str:
        return self._endpoint_host

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def __repr__(self) -> str:
        return (
            f"OpenAICompatibleEmbeddingProvider(provider_id={self.provider_id!r}, "
            f"model={self.model_id!r}, enabled={self._enabled})"
        )

    def with_redaction_terms(self, terms: Sequence[str]) -> OpenAICompatibleEmbeddingProvider:
        clone = copy.copy(self)
        clone._redaction_terms = _normalize_redaction_terms(terms)
        return clone

    def _api_key_value(self) -> str | None:
        if self._api_key is not None:
            return self._api_key
        value = os.environ.get(self._api_key_env)
        return value.strip() if isinstance(value, str) and value.strip() else None

    def _encode_payload(self, texts: Sequence[str]) -> bytes:
        payload = {"model": self.model_id, "input": list(texts)}
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise EmbeddingInputError("embedding request is not JSON serializable") from error
        if len(body) > self._max_request_bytes:
            raise EmbeddingInputError("embedding request exceeded max_request_bytes")
        return body

    def _post_once(self, body: bytes, api_key: str | None) -> bytes:
        headers = {key: value for key, value in self._extra_headers}
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json"
        headers["User-Agent"] = self._user_agent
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
            raise EmbeddingResponseError("embedding response exceeded max_response_bytes")
        return raw

    def _post_with_retries(
        self,
        body: bytes,
        api_key: str | None,
        cancellation: Cancellation | None,
    ) -> bytes:
        retries = 0
        while True:
            if cancellation is not None:
                cancellation.check()
            try:
                return self._post_once(body, api_key)
            except urllib.error.HTTPError as error:
                status = error.code
                retry_after = _retry_after_seconds(error.headers)
                error.close()
                if status not in _RETRYABLE_STATUSES or retries >= self._max_retries:
                    raise EmbeddingHTTPError(status) from error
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
                    raise EmbeddingNetworkError("embedding request timed out") from error
                raise EmbeddingNetworkError("embedding endpoint is unavailable") from error
            except (TimeoutError, socket.timeout) as error:
                raise EmbeddingNetworkError("embedding request timed out") from error
            except http.client.HTTPException as error:
                raise EmbeddingResponseError("embedding response was truncated") from error
            except OSError as error:
                raise EmbeddingNetworkError("embedding endpoint is unavailable") from error

    @staticmethod
    def _parse_batch_response(raw: bytes, expected_count: int) -> list[tuple[float, ...]]:
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise EmbeddingResponseError("embedding response is not valid JSON") from error
        if not isinstance(body, Mapping):
            raise EmbeddingResponseError("embedding response must be a JSON object")
        data = body.get("data")
        if not isinstance(data, list) or len(data) != expected_count:
            raise EmbeddingResponseError("embedding response data length does not match input count")
        ordered: list[tuple[float, ...] | None] = [None] * expected_count
        expected_dim: int | None = None
        for entry in data:
            if not isinstance(entry, Mapping):
                raise EmbeddingResponseError("embedding data entry must be a JSON object")
            index = entry.get("index")
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < expected_count:
                raise EmbeddingResponseError("embedding data entry has invalid index")
            if ordered[index] is not None:
                raise EmbeddingResponseError("embedding response contains duplicate index")
            raw_embedding = entry.get("embedding")
            if (
                isinstance(raw_embedding, (str, bytes))
                or not isinstance(raw_embedding, Sequence)
                or not raw_embedding
            ):
                raise EmbeddingResponseError("embedding vector must be a non-empty list of numbers")
            floats: list[float] = []
            for component in raw_embedding:
                if isinstance(component, bool) or not isinstance(component, (int, float)):
                    raise EmbeddingResponseError("embedding vector must contain numbers")
                value = float(component)
                if not math.isfinite(value):
                    raise EmbeddingResponseError("embedding vector contains non-finite value")
                floats.append(value)
            if expected_dim is None:
                expected_dim = len(floats)
            elif len(floats) != expected_dim:
                raise EmbeddingResponseError("embedding vectors have inconsistent dimensions")
            norm = math.sqrt(math.fsum(value * value for value in floats))
            if norm > 0.0:
                ordered[index] = tuple(value / norm for value in floats)
            else:
                ordered[index] = tuple(0.0 for _ in floats)
        if any(item is None for item in ordered):
            raise EmbeddingResponseError("embedding response is missing indices")
        return [item for item in ordered if item is not None]

    def embed(
        self,
        texts: Sequence[str],
        cancellation: Cancellation | None = None,
    ) -> EmbeddingBatch:
        if not self._enabled:
            raise EmbeddingConfigurationError(
                "embedding provider is disabled; explicit opt-in is required"
            )
        if cancellation is not None:
            cancellation.check()
        if isinstance(texts, (str, bytes)) or not isinstance(texts, Sequence):
            raise TypeError("texts must be a sequence of strings")
        for text in texts:
            if not isinstance(text, str):
                raise EmbeddingInputError("embedding input must be a string")
        api_key = self._api_key_value()
        if not self._is_local_endpoint and api_key is None:
            raise EmbeddingConfigurationError(
                f"API key is required for non-local embedding endpoint {self.endpoint_host}"
            )
        if not texts:
            return EmbeddingBatch(
                vectors=(),
                provider_id=self.provider_id,
                model_id=self.model_id,
                version=self.version,
                dimensions=self._dimensions,
            )
        redacted = [
            redact_text(text, max_chars=2000, terms=self._redaction_terms)
            for text in texts
        ]
        all_vectors: list[tuple[float, ...]] = []
        expected_dim: int | None = None
        for start in range(0, len(redacted), self._max_batch_size):
            if cancellation is not None:
                cancellation.check()
            chunk = redacted[start : start + self._max_batch_size]
            body = self._encode_payload(chunk)
            raw = self._post_with_retries(body, api_key, cancellation)
            batch_vectors = self._parse_batch_response(raw, len(chunk))
            if batch_vectors:
                batch_dim = len(batch_vectors[0])
                if expected_dim is None:
                    expected_dim = batch_dim
                elif batch_dim != expected_dim:
                    raise EmbeddingResponseError(
                        "embedding vectors have inconsistent dimensions across batches"
                    )
            all_vectors.extend(batch_vectors)
        resolved_dim = expected_dim if expected_dim is not None else self._dimensions
        self._dimensions = resolved_dim
        return EmbeddingBatch(
            vectors=tuple(all_vectors),
            provider_id=self.provider_id,
            model_id=self.model_id,
            version=self.version,
            dimensions=resolved_dim,
        )


def create_embedding_provider(
    profile: str = "openai-compatible",
    *,
    model: str | None = None,
    endpoint: str | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
    provider_id: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    **kwargs: Any,
) -> OpenAICompatibleEmbeddingProvider:
    """Create an opt-in OpenAI-compatible embedding provider from a preset or custom endpoint."""
    if not isinstance(profile, str) or not profile.strip():
        raise EmbeddingConfigurationError("profile must be a non-empty string")
    normalized = profile.strip().lower().replace("_", "-")
    preset = EMBEDDING_PROVIDER_PROFILES.get(normalized)
    if preset is None:
        raise EmbeddingConfigurationError(f"unknown embedding provider profile: {normalized}")
    resolved_endpoint = endpoint if endpoint is not None else preset["endpoint"]
    if resolved_endpoint is None:
        raise EmbeddingConfigurationError(f"endpoint is required for profile: {normalized}")
    resolved_model = model if model is not None else preset["model"]
    resolved_env = api_key_env if api_key_env is not None else preset["api_key_env"]
    resolved_provider_id = provider_id if provider_id is not None else preset["provider_id"]
    return OpenAICompatibleEmbeddingProvider(
        resolved_endpoint,
        resolved_model,
        api_key=api_key,
        api_key_env=resolved_env,
        provider_id=resolved_provider_id,
        extra_headers=extra_headers,
        **kwargs,
    )
