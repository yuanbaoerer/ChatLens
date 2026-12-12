"""Desktop provider configuration store with Windows DPAPI credential protection.

Stores endpoint, profile, model, session and timeout preferences in
``providers.json`` under the private ChatLens analysis workspace. On Windows, API
keys are encrypted using current-user DPAPI (``CryptProtectData``). On
non-Windows hosts without a custom secret protector, GUI-supplied keys remain in
process memory only and are never written in plaintext to disk; environment
variables remain supported everywhere.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from ctypes import wintypes
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from analytics.privacy import ensure_private_directory, ensure_private_file
from analytics.providers.decision import (
    DEFAULT_API_KEY_ENV as DEFAULT_JEV_API_KEY_ENV,
    DEFAULT_MODEL as DEFAULT_JEV_MODEL,
    JEV_PROVIDER_PROFILES,
    DecisionBudget,
    DecisionCandidate,
    DecisionConfigurationError,
    DecisionError,
    DecisionHTTPError,
    DecisionProvider,
    DecisionQuestion,
    create_jev_provider,
)
from analytics.providers.generation import (
    DEFAULT_API_KEY_ENV as DEFAULT_GENERATION_API_KEY_ENV,
    GENERATION_PROVIDER_PROFILES,
    GenerationBudget,
    GenerationConfigurationError,
    GenerationError,
    GenerationHTTPError,
    GenerationMessage,
    GenerationProvider,
    GenerationRequest,
    _NoRedirectHandler,
    _validate_endpoint,
    create_generation_provider,
)
from analytics.providers.embedding import (
    EMBEDDING_PROVIDER_PROFILES,
    EmbeddingConfigurationError,
    EmbeddingError,
    EmbeddingHTTPError,
    OpenAICompatibleEmbeddingProvider,
    create_embedding_provider,
)

_PROVIDERS_FILE = "providers.json"
_DPAPI_ENTROPY = b"ChatLens provider credential v1"
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DEFAULT_GENERATION_MODEL = "gpt-4o-mini"
_MAX_MODELS_RESPONSE_BYTES = 1_000_000
_MAX_MODELS_COUNT = 200
_EXTRA_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_FORBIDDEN_EXTRA_HEADERS = frozenset({
    "authorization",
    "host",
    "content-length",
    "content-type",
    "x-api-key",
    "x-opencode-session",
})
_MAX_EXTRA_HEADERS = 8
_MAX_EXTRA_HEADER_VALUE_CHARS = 256
_GENERATION_BUDGET_BOUNDS: dict[str, tuple[int, int, int]] = {
    "max_calls": (40, 1, 500),
    "max_input_tokens": (240_000, 1000, 2_000_000),
    "max_output_tokens": (24_000, 256, 200_000),
}
_DECISION_BUDGET_BOUNDS: dict[str, tuple[int, int, int]] = {
    "max_calls": (200, 1, 2000),
}


def _budget_bounds(kind: str) -> dict[str, tuple[int, int, int]]:
    if kind == "generation":
        return _GENERATION_BUDGET_BOUNDS
    if kind == "decision":
        return _DECISION_BUDGET_BOUNDS
    return {}


def _bounded_int_or_default(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        return default
    return value

_GENERATION_PROFILE_MODELS: dict[str, tuple[str, tuple[str, ...]]] = {
    "openai-compatible": ("gpt-4o-mini", ("gpt-4o-mini", "gpt-4.1-mini", "deepseek-chat")),
    "opencode-go": (
        "deepseek-v4.1-flash",
        (
            "deepseek-v4.1-flash",
            "deepseek-v4-pro",
            "glm-5.4",
            "glm-5.3",
            "glm-5.3-flash",
            "kimi-k3.1-pro",
            "kimi-k3",
            "minimax-m4",
            "minimax-m3.1-flash",
            "mimo-v2.6-pro",
            "mimo-v2.6-flash",
        ),
    ),
    "opencode-zen": (
        "deepseek-v4.1-flash",
        (
            "deepseek-v4.1-flash",
            "deepseek-v4.1-flash-free",
            "deepseek-v4-pro",
            "glm-5.3",
            "glm-5.3-flash",
            "kimi-k3.1-pro",
            "kimi-k3",
            "qwen3.8-max",
            "minimax-m3",
            "big-pickle",
        ),
    ),
}
_DECISION_PROFILE_MODELS: dict[str, tuple[str, ...]] = {
    "typesafe": ("jev-latest", "jev-1.14"),
    "opencode-go": ("jev-1.14", "gemini-decision-1", "gpt-6-luna-decision"),
    "opencode-zen": ("jev-1.14", "jev-1.13", "jev-1.13-free", "gemini-decision-1", "gpt-6-luna-decision"),
    "opencode-console": ("jev-1.14", "jev-1.13", "jev-1.13-free", "gemini-decision-1", "gpt-6-luna-decision"),
    "custom": ("jev-latest", "jev-1.14"),
}
_EMBEDDING_PROFILE_MODELS: dict[str, tuple[str, tuple[str, ...]]] = {
    "openai-compatible": (
        "text-embedding-3-small",
        ("text-embedding-3-small", "text-embedding-3-large", "BAAI/bge-m3"),
    ),
    "ollama-local": (
        "nomic-embed-text",
        ("nomic-embed-text", "bge-m3", "mxbai-embed-large"),
    ),
}

SecretProtector = Callable[[bytes, bool], bytes]


class ProviderSettingsError(ValueError):
    """Raised when provider settings are invalid or unsafe."""


def _dpapi_protect(value: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise ProviderSettingsError("DPAPI secret protection requires Windows")

    class _Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    func.argtypes = [
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Blob),
    ]
    func.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p

    source_buf = ctypes.create_string_buffer(value)
    source = _Blob(len(value), ctypes.cast(source_buf, ctypes.POINTER(ctypes.c_ubyte)))
    entropy_buf = ctypes.create_string_buffer(_DPAPI_ENTROPY)
    entropy = _Blob(len(_DPAPI_ENTROPY), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_ubyte)))
    output = _Blob()
    if not func(
        ctypes.byref(source),
        None,
        ctypes.byref(entropy),
        None,
        None,
        1,
        ctypes.byref(output),
    ):
        raise ProviderSettingsError(
            "saved provider key could not be decrypted; please re-enter it"
            if decrypt
            else "failed to protect provider key with Windows DPAPI"
        )
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def _default_generation_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "profile": "openai-compatible",
        "endpoint": None,
        "model": _DEFAULT_GENERATION_MODEL,
        "api_key_env": DEFAULT_GENERATION_API_KEY_ENV,
        "timeout_seconds": 60.0,
        "json_mode": True,
        "extra_headers": {},
        "max_calls": _GENERATION_BUDGET_BOUNDS["max_calls"][0],
        "max_input_tokens": _GENERATION_BUDGET_BOUNDS["max_input_tokens"][0],
        "max_output_tokens": _GENERATION_BUDGET_BOUNDS["max_output_tokens"][0],
        "session_id": None,
        "protected_api_key": None,
    }


def _default_decision_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "profile": "typesafe",
        "endpoint": JEV_PROVIDER_PROFILES["typesafe"]["endpoint"],
        "model": DEFAULT_JEV_MODEL,
        "api_key_env": DEFAULT_JEV_API_KEY_ENV,
        "timeout_seconds": 30.0,
        "extra_headers": {},
        "max_calls": _DECISION_BUDGET_BOUNDS["max_calls"][0],
        "session_id": None,
        "protected_api_key": None,
    }


def _default_embedding_config() -> dict[str, Any]:
    preset = EMBEDDING_PROVIDER_PROFILES["openai-compatible"]
    return {
        "enabled": False,
        "profile": "openai-compatible",
        "endpoint": preset["endpoint"],
        "model": preset["model"],
        "api_key_env": preset["api_key_env"],
        "timeout_seconds": 30.0,
        "extra_headers": {},
        "protected_api_key": None,
    }


def _generation_default_model(profile: str) -> str:
    entry = _GENERATION_PROFILE_MODELS.get(profile)
    return entry[0] if entry is not None else _DEFAULT_GENERATION_MODEL


def _generation_presets() -> list[dict[str, Any]]:
    labels = {
        "openai-compatible": "OpenAI 兼容接口",
        "opencode-go": "OpenCode Go",
        "opencode-zen": "OpenCode Zen",
    }
    return [
        {
            "id": key,
            "label": labels.get(key, key),
            "endpoint": preset["endpoint"],
            "default_model": _generation_default_model(key),
            "suggested_models": list(
                (_GENERATION_PROFILE_MODELS.get(key) or (_DEFAULT_GENERATION_MODEL, ()))[1]
            ),
            "api_key_env": preset["api_key_env"],
            "requires_endpoint": preset["endpoint"] is None,
        }
        for key, preset in GENERATION_PROVIDER_PROFILES.items()
    ]


def _decision_presets() -> list[dict[str, Any]]:
    labels = {
        "typesafe": "TypeSafe 官方 Jev",
        "opencode-zen": "OpenCode Zen Jev",
        "opencode-go": "OpenCode Go Jev",
        "opencode-console": "OpenCode Console Jev",
        "custom": "自定义 System One 端点",
    }
    return [
        {
            "id": key,
            "label": labels.get(key, key),
            "endpoint": preset["endpoint"],
            "default_model": preset["model"],
            "suggested_models": list(_DECISION_PROFILE_MODELS.get(key, (preset["model"],))),
            "api_key_env": preset["api_key_env"],
            "requires_endpoint": preset["endpoint"] is None,
        }
        for key, preset in JEV_PROVIDER_PROFILES.items()
    ]


def _embedding_presets() -> list[dict[str, Any]]:
    labels = {
        "openai-compatible": "OpenAI 兼容接口",
        "ollama-local": "本地 Ollama",
    }
    return [
        {
            "id": key,
            "label": labels.get(key, key),
            "endpoint": preset["endpoint"],
            "default_model": preset["model"],
            "suggested_models": list(
                (_EMBEDDING_PROFILE_MODELS.get(key) or (preset["model"], ()))[1]
            ),
            "api_key_env": preset["api_key_env"],
            "requires_endpoint": preset.get("endpoint") is None,
            "requires_api_key": bool(preset.get("requires_api_key", True)),
        }
        for key, preset in EMBEDDING_PROVIDER_PROFILES.items()
    ]


def _is_local_http(endpoint: str | None) -> bool:
    if not isinstance(endpoint, str) or not endpoint.strip():
        return False
    try:
        parsed = urlsplit(endpoint.strip())
    except ValueError:
        return False
    return parsed.scheme.lower() == "http" and (parsed.hostname or "").lower() in _LOCAL_HOSTS


def _normalize_generation_endpoint(profile: str, endpoint: str | None) -> str | None:
    if endpoint is None or not isinstance(endpoint, str):
        return None
    cleaned = endpoint.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return cleaned
    if not parsed.scheme or not parsed.netloc:
        return cleaned
    path = parsed.path.rstrip("/")
    new_path: str | None = None
    if path.endswith("/inference/go"):
        new_path = f"{path}/openai/v1/chat/completions"
    elif path.endswith(("/openai/v1", "/zen/go/v1", "/zen/v1", "/v1")):
        new_path = f"{path}/chat/completions"
    elif not path and profile == "opencode-go" and (parsed.hostname or "").lower() == "opencode.ai":
        new_path = "/inference/go/openai/v1/chat/completions"
    if new_path is None:
        return cleaned
    return urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))


def _normalize_decision_endpoint(profile: str, endpoint: str | None) -> str | None:
    if endpoint is None or not isinstance(endpoint, str):
        return None
    cleaned = endpoint.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return cleaned
    if not parsed.scheme or not parsed.netloc:
        return cleaned
    path = parsed.path.rstrip("/")
    new_path: str | None = None
    if path.endswith("/inference/go"):
        new_path = f"{path}/systemone/v1/systemone"
    elif path.endswith(("/systemone/v1", "/zen/go/v1", "/zen/v1", "/v1")):
        new_path = f"{path}/systemone"
    elif not path and (parsed.hostname or "").lower() == "opencode.ai":
        if profile == "opencode-go":
            new_path = "/inference/go/systemone/v1/systemone"
        elif profile == "opencode-zen":
            new_path = "/zen/v1/systemone"
        elif profile == "opencode-console":
            new_path = "/inference/systemone/v1/systemone"
    if new_path is None:
        return cleaned
    return urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))



def _normalize_embedding_endpoint(profile: str, endpoint: str | None) -> str | None:
    if endpoint is None or not isinstance(endpoint, str):
        return None
    cleaned = endpoint.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return cleaned
    if not parsed.scheme or not parsed.netloc:
        return cleaned
    path = parsed.path.rstrip("/")
    new_path: str | None = None
    if path.endswith("/inference/go"):
        new_path = f"{path}/openai/v1/embeddings"
    elif path.endswith(("/openai/v1", "/zen/go/v1", "/zen/v1", "/v1")):
        new_path = f"{path}/embeddings"
    elif not path and profile == "ollama-local":
        new_path = "/v1/embeddings"
    if new_path is None:
        return cleaned
    return urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))


def _normalize_extra_headers_map(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ProviderSettingsError("extra_headers must be a mapping")
    if len(value) > _MAX_EXTRA_HEADERS:
        raise ProviderSettingsError(f"extra_headers may contain at most {_MAX_EXTRA_HEADERS} entries")
    cleaned: dict[str, str] = {}
    seen_lower: set[str] = set()
    for raw_key, raw_val in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ProviderSettingsError("extra_headers keys must be non-empty strings")
        if not isinstance(raw_val, str):
            raise ProviderSettingsError("extra_headers values must be strings")
        key = raw_key.strip()
        if not _EXTRA_HEADER_NAME_RE.match(key):
            raise ProviderSettingsError(
                "extra_headers header names must be 1-64 alphanumeric or '-' characters"
            )
        lower = key.lower()
        if lower in _FORBIDDEN_EXTRA_HEADERS:
            raise ProviderSettingsError(f"extra_headers cannot override reserved header: {lower}")
        if lower in seen_lower:
            raise ProviderSettingsError(f"extra_headers contains duplicate header: {lower}")
        if _CONTROL_CHAR_RE.search(raw_val):
            raise ProviderSettingsError("extra_headers values must not contain control characters")
        val = raw_val.strip()
        if not val or len(val) > _MAX_EXTRA_HEADER_VALUE_CHARS:
            raise ProviderSettingsError(
                f"extra_headers values must be 1-{_MAX_EXTRA_HEADER_VALUE_CHARS} characters"
            )
        seen_lower.add(lower)
        cleaned[key] = val
    return cleaned

def _models_urls(endpoint: str) -> tuple[str, ...]:
    parsed = urlsplit(endpoint.strip())
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        base = path[:-len("/chat/completions")]
    elif path.endswith("/responses"):
        base = path[:-len("/responses")]
    elif path.endswith("/systemone"):
        base = path[:-len("/systemone")]
    elif path.endswith("/embeddings"):
        base = path[:-len("/embeddings")]
    else:
        base = path
    prefixes = [base]
    if base.endswith("/openai/v1"):
        prefixes.append(f"{base[:-len('/openai/v1')]}/v1")
    elif base.endswith("/systemone/v1"):
        root = base[:-len("/systemone/v1")]
        prefixes.append(f"{root}/openai/v1")
        prefixes.append(f"{root}/v1")
    elif not base:
        prefixes[0] = "/v1"
    urls: list[str] = []
    for prefix in prefixes:
        candidate = urlunsplit((parsed.scheme, parsed.netloc, f"{prefix}/models", "", ""))
        if candidate not in urls:
            urls.append(candidate)
    return tuple(urls)


def _is_compatible_model_item(kind: str, item: Any) -> bool:
    if not isinstance(item, Mapping):
        return True
    api = item.get("api")
    if isinstance(api, Mapping) and api:
        if kind == "generation":
            return "chat-completions" in api
        if kind == "embedding":
            return "embeddings" in api
        return "systemone" in api
    item_type = item.get("type")
    if isinstance(item_type, str) and item_type.strip():
        normalized_type = item_type.strip().lower()
        if kind == "generation":
            return normalized_type in ("chat", "text", "completion")
        if kind == "embedding":
            return normalized_type in ("embedding", "embeddings")
        return normalized_type == "decision"
    return True


def _normalize_session_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProviderSettingsError("session_id must be a string or None")
    clean = value.strip()
    if not clean:
        return None
    if len(clean) > 128 or _CONTROL_CHAR_RE.search(clean):
        raise ProviderSettingsError("session_id must be at most 128 characters without control characters")
    return clean


def _http_error_hint(kind: str, profile: str, status: int) -> str:
    if status in (401, 403):
        return (
            f"鉴权失败（HTTP {status}）：请检查 API Key、环境变量或 OpenCode Session 是否有效。"
        )
    if status == 404:
        if profile == "opencode-go":
            if kind == "generation":
                return (
                    "接口或模型未找到（HTTP 404）：请先点击「拉取模型」核对当前套餐支持的 chat-completions 兼容模型 ID，"
                    "或核对 Endpoint 为 https://opencode.ai/inference/go/openai/v1/chat/completions。"
                )
            return (
                "接口或模型未找到（HTTP 404）：请先点击「拉取模型」核对当前支持的 Jev 模型 ID（如 jev-1.14），"
                "或核对 Endpoint 为 https://opencode.ai/inference/go/systemone/v1/systemone。"
            )
        return "接口地址或模型未找到（HTTP 404）：请先点击「拉取模型」核对兼容模型 ID 与 Endpoint 完整路径。"
    if status == 429:
        return "请求频率受限（HTTP 429）：请稍后重试或检查套餐额度。"
    return f"服务端返回 HTTP {status}"


class ProviderSettingsStore:
    """Thread-safe store for Jev and LLM provider preferences and protected keys."""

    def __init__(
        self,
        workspace: Path | str,
        *,
        secret_protector: SecretProtector | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._workspace = Path(workspace).expanduser().resolve()
        self._protector: SecretProtector | None = (
            secret_protector
            if secret_protector is not None
            else (_dpapi_protect if os.name == "nt" else None)
        )
        self._env = env if env is not None else os.environ
        self._lock = threading.RLock()
        self._session_keys: dict[str, str] = {}
        self._default_opencode_session = f"ses_chatlens_{uuid.uuid4().hex[:16]}"
        self._generation = _default_generation_config()
        self._decision = _default_decision_config()
        self._embedding = _default_embedding_config()
        self._loaded = False

    @property
    def persistence_mode(self) -> str:
        return "dpapi" if self._protector is not None else "session_only"

    def _path(self) -> Path:
        return self._workspace / _PROVIDERS_FILE

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        path = self._path()
        self._loaded = True
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, Mapping):
            return
        if isinstance(raw.get("generation"), Mapping):
            self._generation = self._sanitize_loaded_section("generation", raw["generation"])
        if isinstance(raw.get("decision"), Mapping):
            self._decision = self._sanitize_loaded_section("decision", raw["decision"])
        if isinstance(raw.get("embedding"), Mapping):
            self._embedding = self._sanitize_loaded_section("embedding", raw["embedding"])

    def _sanitize_loaded_section(self, kind: str, data: Mapping[str, Any]) -> dict[str, Any]:
        if kind == "generation":
            defaults = _default_generation_config()
            profiles: Mapping[str, Mapping[str, Any]] = GENERATION_PROVIDER_PROFILES
        elif kind == "decision":
            defaults = _default_decision_config()
            profiles = JEV_PROVIDER_PROFILES
        else:
            defaults = _default_embedding_config()
            profiles = EMBEDDING_PROVIDER_PROFILES
        profile = str(data.get("profile") or defaults["profile"]).strip().lower().replace("_", "-")
        if profile not in profiles:
            profile = defaults["profile"]
        preset = profiles[profile]
        endpoint = data.get("endpoint")
        if endpoint is not None and (not isinstance(endpoint, str) or not endpoint.strip()):
            endpoint = preset["endpoint"]
        if isinstance(endpoint, str):
            endpoint = endpoint.strip()
            if kind == "generation":
                endpoint = _normalize_generation_endpoint(profile, endpoint)
            elif kind == "decision":
                endpoint = _normalize_decision_endpoint(profile, endpoint)
            else:
                endpoint = _normalize_embedding_endpoint(profile, endpoint)
        else:
            endpoint = preset["endpoint"]
        if kind == "generation":
            default_model = _generation_default_model(profile)
        elif kind == "decision":
            default_model = preset.get("model") or DEFAULT_JEV_MODEL
        else:
            default_model = preset.get("model") or "text-embedding-3-small"
        model = str(data.get("model") or "").strip() or default_model
        api_key_env = str(data.get("api_key_env") or "").strip()
        if not _ENV_NAME_RE.match(api_key_env):
            api_key_env = preset["api_key_env"]
        max_timeout = 180.0 if kind == "generation" else 120.0
        timeout = data.get("timeout_seconds", defaults["timeout_seconds"])
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 5.0 <= float(timeout) <= max_timeout:
            timeout = defaults["timeout_seconds"]
        try:
            extra_headers = _normalize_extra_headers_map(data.get("extra_headers"))
        except ProviderSettingsError:
            extra_headers = {}
        protected = data.get("protected_api_key")
        if not isinstance(protected, str) or not protected.strip():
            protected = None
        sanitized: dict[str, Any] = {
            "enabled": bool(data.get("enabled") is True),
            "profile": profile,
            "endpoint": endpoint,
            "model": model,
            "api_key_env": api_key_env,
            "timeout_seconds": float(timeout),
            "extra_headers": extra_headers,
            "protected_api_key": protected,
        }
        if kind == "generation":
            raw_json_mode = data.get("json_mode", True)
            sanitized["json_mode"] = raw_json_mode if isinstance(raw_json_mode, bool) else True
        if kind in ("generation", "decision"):
            try:
                session_id = _normalize_session_id(data.get("session_id"))
            except ProviderSettingsError:
                session_id = None
            sanitized["session_id"] = session_id
        for key, (default_val, minimum, maximum) in _budget_bounds(kind).items():
            sanitized[key] = _bounded_int_or_default(data.get(key), default_val, minimum, maximum)
        return sanitized

    def _write_locked(self) -> None:
        ensure_private_directory(self._workspace, exist_ok=True)
        path = self._path()
        temporary = path.with_name(path.name + ".tmp")
        payload = {
            "version": 1,
            "generation": dict(self._generation),
            "decision": dict(self._decision),
            "embedding": dict(self._embedding),
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)

    def _resolve_key(self, kind: str, cfg: Mapping[str, Any]) -> tuple[str | None, str, str | None]:
        protected = cfg.get("protected_api_key")
        if isinstance(protected, str) and protected and self._protector is not None:
            try:
                raw = base64.b64decode(protected.encode("ascii"), validate=True)
                plain = self._protector(raw, True).decode("utf-8").strip()
                if plain:
                    return plain, "saved", None
            except Exception:
                return None, "none", "saved_key_unreadable"
        session_key = self._session_keys.get(kind)
        if isinstance(session_key, str) and session_key:
            return session_key, "session", None
        env_name = str(cfg.get("api_key_env") or "")
        env_val = self._env.get(env_name) if env_name else None
        if isinstance(env_val, str) and env_val.strip():
            return env_val.strip(), "env", None
        return None, "none", None

    def _effective_session_id(self, cfg: Mapping[str, Any]) -> str | None:
        configured = cfg.get("session_id")
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        if str(cfg.get("profile") or "").startswith("opencode-"):
            return self._default_opencode_session
        return None

    def _validate_section(self, kind: str, cfg: Mapping[str, Any], api_key: str | None) -> str:
        profile = cfg["profile"]
        endpoint = cfg.get("endpoint")
        model = cfg["model"]
        api_key_env = cfg["api_key_env"]
        timeout = cfg["timeout_seconds"]
        enabled = bool(cfg.get("enabled"))
        extra_headers = cfg.get("extra_headers") or None
        session_id = self._effective_session_id(cfg) if kind in ("generation", "decision") else None
        try:
            if kind == "generation":
                provider = create_generation_provider(
                    profile,
                    model=model,
                    endpoint=endpoint,
                    api_key=api_key,
                    api_key_env=api_key_env,
                    timeout=timeout,
                    enabled=enabled,
                    json_mode=bool(cfg.get("json_mode", True)),
                    extra_headers=extra_headers,
                    session_id=session_id,
                    max_retries=2,
                )
                return provider.endpoint_host
            if kind == "embedding":
                emb_provider = create_embedding_provider(
                    profile,
                    model=model,
                    endpoint=endpoint,
                    api_key=api_key,
                    api_key_env=api_key_env,
                    timeout=timeout,
                    enabled=enabled,
                    extra_headers=extra_headers,
                    max_retries=2,
                )
                return emb_provider.endpoint_host
            dec_provider = create_jev_provider(
                profile,
                model=model,
                endpoint=endpoint,
                api_key=api_key,
                api_key_env=api_key_env,
                timeout=timeout,
                enabled=enabled,
                extra_headers=extra_headers,
                session_id=session_id,
                max_retries=2,
            )
            return dec_provider.endpoint_host
        except (
            GenerationConfigurationError,
            DecisionConfigurationError,
            EmbeddingConfigurationError,
        ) as error:
            raise ProviderSettingsError(str(error)) from error

    def _merge_section(
        self,
        kind: str,
        current: Mapping[str, Any],
        patch: Mapping[str, Any],
        *,
        allow_persist_encrypt: bool = True,
    ) -> tuple[dict[str, Any], str | None, bool]:
        budget_bounds = _budget_bounds(kind)
        allowed_keys = {
            "enabled",
            "profile",
            "endpoint",
            "model",
            "api_key_env",
            "timeout_seconds",
            "extra_headers",
            "api_key",
            "clear_api_key",
            *budget_bounds.keys(),
        }
        if kind in ("generation", "decision"):
            allowed_keys.add("session_id")
        if kind == "generation":
            allowed_keys.add("json_mode")
        unknown = set(patch) - allowed_keys
        if unknown:
            raise ProviderSettingsError(f"unknown {kind} provider fields")

        if kind == "generation":
            profiles: Mapping[str, Mapping[str, Any]] = GENERATION_PROVIDER_PROFILES
        elif kind == "decision":
            profiles = JEV_PROVIDER_PROFILES
        else:
            profiles = EMBEDDING_PROVIDER_PROFILES
        old_profile = current["profile"]
        profile = patch.get("profile", old_profile)
        if not isinstance(profile, str) or not profile.strip():
            raise ProviderSettingsError("profile must be a non-empty string")
        profile = profile.strip().lower().replace("_", "-")
        if profile not in profiles:
            raise ProviderSettingsError(f"unsupported {kind} profile: {profile}")
        old_preset = profiles[old_profile]
        new_preset = profiles[profile]

        enabled = patch.get("enabled", current["enabled"])
        if not isinstance(enabled, bool):
            raise ProviderSettingsError("enabled must be a boolean")

        if "endpoint" in patch:
            raw_ep = patch["endpoint"]
            if raw_ep is None or (isinstance(raw_ep, str) and not raw_ep.strip()):
                endpoint = new_preset["endpoint"]
            elif isinstance(raw_ep, str):
                endpoint = raw_ep.strip()
            else:
                raise ProviderSettingsError("endpoint must be a URL string or None")
        elif profile != old_profile and (
            current.get("endpoint") is None or current.get("endpoint") == old_preset["endpoint"]
        ):
            endpoint = new_preset["endpoint"]
        else:
            endpoint = current.get("endpoint")
        if kind == "generation" and isinstance(endpoint, str):
            endpoint = _normalize_generation_endpoint(profile, endpoint)
        elif kind == "decision" and isinstance(endpoint, str):
            endpoint = _normalize_decision_endpoint(profile, endpoint)
        elif kind == "embedding" and isinstance(endpoint, str):
            endpoint = _normalize_embedding_endpoint(profile, endpoint)

        if kind == "generation":
            old_default_model = _generation_default_model(old_profile)
            new_default_model = _generation_default_model(profile)
        else:
            old_default_model = old_preset.get("model")
            new_default_model = new_preset.get("model")
        if "model" in patch:
            raw_model = patch["model"]
            if not isinstance(raw_model, str) or not raw_model.strip():
                raise ProviderSettingsError("model must be a non-empty string")
            model = raw_model.strip()
        elif profile != old_profile and current.get("model") == old_default_model and new_default_model:
            model = new_default_model
        else:
            model = current["model"]

        if "api_key_env" in patch:
            raw_env = patch["api_key_env"]
            if not isinstance(raw_env, str) or not _ENV_NAME_RE.match(raw_env.strip()):
                raise ProviderSettingsError("api_key_env must be a valid environment variable name")
            api_key_env = raw_env.strip()
        elif profile != old_profile and current.get("api_key_env") == old_preset["api_key_env"]:
            api_key_env = new_preset["api_key_env"]
        else:
            api_key_env = current["api_key_env"]

        max_timeout = 180.0 if kind == "generation" else 120.0
        timeout = patch.get("timeout_seconds", current["timeout_seconds"])
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 5.0 <= float(timeout) <= max_timeout
        ):
            raise ProviderSettingsError(f"timeout_seconds must be between 5 and {int(max_timeout)}")
        budget_values: dict[str, int] = {}
        for key, (default_val, minimum, maximum) in budget_bounds.items():
            raw_budget = patch.get(key, current.get(key, default_val))
            if isinstance(raw_budget, bool) or not isinstance(raw_budget, int) or not minimum <= raw_budget <= maximum:
                raise ProviderSettingsError(f"{key} must be an integer between {minimum} and {maximum}")
            budget_values[key] = raw_budget


        if "extra_headers" in patch:
            extra_headers = _normalize_extra_headers_map(patch["extra_headers"])
        else:
            extra_headers = _normalize_extra_headers_map(current.get("extra_headers"))

        json_mode: bool | None = None
        if kind == "generation":
            raw_json_mode = patch.get("json_mode", current.get("json_mode", True))
            if not isinstance(raw_json_mode, bool):
                raise ProviderSettingsError("json_mode must be a boolean")
            json_mode = raw_json_mode

        session_id: str | None = None
        if kind in ("generation", "decision"):
            if "session_id" in patch:
                session_id = _normalize_session_id(patch["session_id"])
            else:
                session_id = _normalize_session_id(current.get("session_id"))
        clear_key = patch.get("clear_api_key", False)
        if not isinstance(clear_key, bool):
            raise ProviderSettingsError("clear_api_key must be a boolean")

        new_api_key: str | None = None
        if "api_key" in patch and patch["api_key"] is not None:
            raw_key = patch["api_key"]
            if not isinstance(raw_key, str):
                raise ProviderSettingsError("api_key must be a string or None")
            stripped_key = raw_key.strip()
            if stripped_key:
                new_api_key = stripped_key

        protected = current.get("protected_api_key")
        if allow_persist_encrypt:
            if clear_key:
                protected = None
            elif new_api_key is not None:
                if self._protector is not None:
                    encrypted = self._protector(new_api_key.encode("utf-8"), False)
                    protected = base64.b64encode(encrypted).decode("ascii")
                else:
                    protected = None

        next_cfg: dict[str, Any] = {
            "enabled": enabled,
            "profile": profile,
            "endpoint": endpoint,
            "model": model,
            "api_key_env": api_key_env,
            "timeout_seconds": float(timeout),
            "extra_headers": extra_headers,
            **budget_values,
            "protected_api_key": protected,
        }
        if json_mode is not None:
            next_cfg["json_mode"] = json_mode
        if kind in ("generation", "decision"):
            next_cfg["session_id"] = session_id

        validation_key = new_api_key
        if validation_key is None and not clear_key:
            validation_key, _src, _err = self._resolve_key(kind, next_cfg)
        if enabled or next_cfg["endpoint"] is not None:
            self._validate_section(kind, next_cfg, validation_key)

        return next_cfg, new_api_key, clear_key

    def _effective_config_and_key(
        self,
        kind: str,
        draft: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        if kind not in ("generation", "decision", "embedding"):
            raise ProviderSettingsError("kind must be 'generation', 'decision', or 'embedding'")
        with self._lock:
            self._ensure_loaded()
            if kind == "generation":
                current = dict(self._generation)
            elif kind == "decision":
                current = dict(self._decision)
            else:
                current = dict(self._embedding)
            if draft is not None:
                if not isinstance(draft, Mapping):
                    raise ProviderSettingsError("config must be a mapping")
                merged, new_key, clear_key = self._merge_section(
                    kind,
                    current,
                    draft,
                    allow_persist_encrypt=False,
                )
            else:
                merged = current
                new_key, clear_key = None, False

            if new_key is not None:
                resolved_key = new_key
            elif clear_key:
                env_name = str(merged.get("api_key_env") or "")
                env_val = self._env.get(env_name) if env_name else None
                resolved_key = env_val.strip() if isinstance(env_val, str) and env_val.strip() else None
            else:
                resolved_key, _src, _err = self._resolve_key(kind, current)
            return merged, resolved_key

    def update(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and update generation, decision, and/or embedding provider configuration."""
        if not isinstance(payload, Mapping):
            raise ProviderSettingsError("payload must be a mapping")
        unknown = set(payload) - {"generation", "decision", "embedding"}
        if unknown:
            raise ProviderSettingsError("unknown provider settings sections")
        with self._lock:
            self._ensure_loaded()
            next_gen = dict(self._generation)
            next_dec = dict(self._decision)
            next_emb = dict(self._embedding)
            gen_key_update: tuple[str | None, bool] = (None, False)
            dec_key_update: tuple[str | None, bool] = (None, False)
            emb_key_update: tuple[str | None, bool] = (None, False)

            if "generation" in payload and payload["generation"] is not None:
                if not isinstance(payload["generation"], Mapping):
                    raise ProviderSettingsError("generation settings must be a mapping")
                next_gen, new_key, clear_key = self._merge_section("generation", self._generation, payload["generation"])
                gen_key_update = (new_key, clear_key)

            if "decision" in payload and payload["decision"] is not None:
                if not isinstance(payload["decision"], Mapping):
                    raise ProviderSettingsError("decision settings must be a mapping")
                next_dec, new_key, clear_key = self._merge_section("decision", self._decision, payload["decision"])
                dec_key_update = (new_key, clear_key)

            if "embedding" in payload and payload["embedding"] is not None:
                if not isinstance(payload["embedding"], Mapping):
                    raise ProviderSettingsError("embedding settings must be a mapping")
                next_emb, new_key, clear_key = self._merge_section("embedding", self._embedding, payload["embedding"])
                emb_key_update = (new_key, clear_key)

            self._generation = next_gen
            self._decision = next_dec
            self._embedding = next_emb

            for kind, (new_key, clear_key) in (
                ("generation", gen_key_update),
                ("decision", dec_key_update),
                ("embedding", emb_key_update),
            ):
                if clear_key:
                    self._session_keys.pop(kind, None)
                elif new_key is not None:
                    if self._protector is None:
                        self._session_keys[kind] = new_key
                    else:
                        self._session_keys.pop(kind, None)

            self._write_locked()
            return self.public_status()

    def fetch_models(
        self,
        kind: str,
        draft: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Query an OpenAI-compatible ``/models`` endpoint without persisting secrets."""
        cfg, resolved_key = self._effective_config_and_key(kind, draft)
        endpoint = cfg.get("endpoint")
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise ProviderSettingsError(f"endpoint is required for profile: {cfg.get('profile')}")
        normalized_ep, host = _validate_endpoint(endpoint, ProviderSettingsError, label=kind)

        headers: dict[str, str] = {}
        extra_headers = cfg.get("extra_headers")
        if isinstance(extra_headers, Mapping):
            for h_key, h_val in extra_headers.items():
                if isinstance(h_key, str) and isinstance(h_val, str):
                    headers[h_key] = h_val
        headers["Accept"] = "application/json"
        headers["User-Agent"] = "ChatLens/1.0"
        if resolved_key:
            headers["Authorization"] = f"Bearer {resolved_key}"
        session_id = self._effective_session_id(cfg) if kind in ("generation", "decision") else None
        if session_id is not None:
            headers["x-opencode-session"] = session_id

        timeout = min(float(cfg.get("timeout_seconds", 60.0)), 15.0)
        opener = urllib.request.build_opener(_NoRedirectHandler())
        candidates = _models_urls(normalized_ep)
        raw: bytes | None = None
        selected_url = candidates[0]
        last_http_error: int | None = None

        for idx, candidate_url in enumerate(candidates):
            selected_url = candidate_url
            request = urllib.request.Request(candidate_url, headers=headers, method="GET")
            try:
                with opener.open(request, timeout=timeout) as response:
                    raw = response.read(_MAX_MODELS_RESPONSE_BYTES + 1)
                break
            except urllib.error.HTTPError as error:
                last_http_error = int(error.code)
                if error.code == 404 and idx + 1 < len(candidates):
                    continue
                if error.code in (401, 403) and not resolved_key:
                    raise ProviderSettingsError(
                        "该端点拉取模型列表需要 API Key（HTTP 401/403），请先填写 API Key 或配置环境变量后再拉取。"
                    ) from error
                raise ProviderSettingsError(
                    _http_error_hint(kind, str(cfg.get("profile") or ""), int(error.code))
                ) from error
            except TimeoutError as error:
                raise ProviderSettingsError("拉取模型列表超时") from error
            except (urllib.error.URLError, OSError) as error:
                raise ProviderSettingsError("无法连接模型列表接口") from error

        if raw is None:
            status_code = last_http_error or 404
            raise ProviderSettingsError(
                _http_error_hint(kind, str(cfg.get("profile") or ""), status_code)
            )
        if len(raw) > _MAX_MODELS_RESPONSE_BYTES:
            raise ProviderSettingsError("模型列表响应体积超出限制")

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise ProviderSettingsError("模型列表返回不是有效的 JSON") from error

        items: Any = None
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, Mapping):
            items = payload.get("data")
            if items is None:
                items = payload.get("models")
        if not isinstance(items, list):
            raise ProviderSettingsError("模型列表响应缺少 data/models 数组")

        compatible_ids: set[str] = set()
        seen_all: set[str] = set()
        for item in items:
            model_id: Any = None
            if isinstance(item, str):
                model_id = item
            elif isinstance(item, Mapping):
                model_id = item.get("id") or item.get("name")
            if isinstance(model_id, str):
                cleaned_id = model_id.strip()
                if not cleaned_id:
                    continue
                seen_all.add(cleaned_id)
                if _is_compatible_model_item(kind, item):
                    compatible_ids.add(cleaned_id)
        total_catalog_count = len(seen_all)
        compatible_count = len(compatible_ids)
        filtered_out_count = max(0, total_catalog_count - compatible_count)
        filter_fallback = total_catalog_count > 0 and compatible_count == 0
        if filter_fallback:
            # Unknown catalog shape: keep models visible instead of silently
            # presenting an empty list the user cannot pick from.
            visible_count = total_catalog_count
            models = sorted(seen_all)[:_MAX_MODELS_COUNT]
        else:
            visible_count = compatible_count
            models = sorted(compatible_ids)[:_MAX_MODELS_COUNT]
        models_truncated = visible_count > _MAX_MODELS_COUNT
        return {
            "models": models,
            "endpoint_host": host,
            "models_url": selected_url,
            "total_catalog_count": total_catalog_count,
            "compatible_count": compatible_count,
            "filtered_out_count": filtered_out_count,
            "filter_fallback": filter_fallback,
            "models_truncated": models_truncated,
        }

    def test_provider(
        self,
        kind: str,
        draft: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a tiny, synthetic connectivity probe using saved or unsaved settings."""
        cfg, resolved_key = self._effective_config_and_key(kind, draft)
        profile = str(cfg.get("profile") or "")
        endpoint = cfg.get("endpoint")
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise ProviderSettingsError(f"endpoint is required for profile: {profile}")
        normalized_ep, host = _validate_endpoint(endpoint, ProviderSettingsError, label=kind)

        require_key = kind == "decision" or not _is_local_http(normalized_ep)
        if require_key and not resolved_key:
            raise ProviderSettingsError("请先填写 API Key 或配置环境变量，再测试连接")

        session_id = self._effective_session_id(cfg) if kind in ("generation", "decision") else None
        extra_headers = cfg.get("extra_headers") or None
        timeout = min(float(cfg.get("timeout_seconds", 60.0)), 20.0)
        started = time.monotonic()

        if kind == "generation":
            try:
                provider = create_generation_provider(
                    profile,
                    model=str(cfg["model"]),
                    endpoint=normalized_ep,
                    api_key=resolved_key,
                    api_key_env=str(cfg["api_key_env"]),
                    timeout=timeout,
                    enabled=True,
                    json_mode=bool(cfg.get("json_mode", True)),
                    extra_headers=extra_headers,
                    session_id=session_id,
                    max_retries=0,
                )
                probe = provider.generate(GenerationRequest(
                    messages=(
                        GenerationMessage("system", "Return compact JSON only."),
                        GenerationMessage("user", 'Reply with {"ok": true}.'),
                    ),
                    response_schema={
                        "type": "object",
                        "required": ["ok"],
                        "additionalProperties": False,
                        "properties": {"ok": {"type": "boolean"}},
                    },
                    max_output_tokens=24,
                    temperature=0.0,
                ))
            except GenerationHTTPError as error:
                raise ProviderSettingsError(_http_error_hint(kind, profile, error.status)) from error
            except GenerationError as error:
                raise ProviderSettingsError(str(error)) from error
            latency_ms = max(1, int(round((time.monotonic() - started) * 1000)))
            return {
                "ok": True,
                "kind": kind,
                "endpoint_host": host,
                "model_id": probe.model_id,
                "latency_ms": latency_ms,
                "used_session_header": session_id is not None,
            }

        if kind == "embedding":
            try:
                emb_provider = create_embedding_provider(
                    profile,
                    model=str(cfg["model"]),
                    endpoint=normalized_ep,
                    api_key=resolved_key,
                    api_key_env=str(cfg["api_key_env"]),
                    timeout=timeout,
                    enabled=True,
                    extra_headers=extra_headers,
                    max_retries=0,
                )
                batch = emb_provider.embed(["ping"])
            except EmbeddingHTTPError as error:
                raise ProviderSettingsError(_http_error_hint(kind, profile, error.status_code)) from error
            except EmbeddingError as error:
                raise ProviderSettingsError(str(error)) from error
            latency_ms = max(1, int(round((time.monotonic() - started) * 1000)))
            return {
                "ok": True,
                "kind": kind,
                "endpoint_host": host,
                "model_id": batch.model_id,
                "latency_ms": latency_ms,
                "used_session_header": False,
            }

        try:
            jev = create_jev_provider(
                profile,
                model=str(cfg["model"]),
                endpoint=normalized_ep,
                api_key=resolved_key,
                api_key_env=str(cfg["api_key_env"]),
                timeout=timeout,
                enabled=True,
                extra_headers=extra_headers,
                session_id=session_id,
                max_retries=0,
            )
            probe = jev.evaluate(
                DecisionCandidate(
                    candidate_id="probe",
                    older_text="Meeting starts at 3pm.",
                    newer_text="Meeting starts at 3pm.",
                ),
                (DecisionQuestion.equivalent_claims,),
                timeout=timeout,
            )
        except DecisionHTTPError as error:
            raise ProviderSettingsError(_http_error_hint(kind, profile, error.status)) from error
        except DecisionError as error:
            raise ProviderSettingsError(str(error)) from error

        latency_ms = max(1, int(round((time.monotonic() - started) * 1000)))
        return {
            "ok": True,
            "kind": kind,
            "endpoint_host": host,
            "model_id": probe.model_id,
            "latency_ms": latency_ms,
            "used_session_header": session_id is not None,
        }

    def test_connection(
        self,
        kind: str,
        draft: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Alias for ``test_provider``."""
        return self.test_provider(kind, draft)

    def _section_status(self, kind: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
        resolved_key, key_source, key_error = self._resolve_key(kind, cfg)
        endpoint = cfg.get("endpoint")
        endpoint_host: str | None = None
        config_error = key_error
        if endpoint:
            try:
                endpoint_host = self._validate_section(kind, cfg, resolved_key)
            except ProviderSettingsError as error:
                config_error = config_error or str(error)
        elif cfg.get("enabled"):
            config_error = config_error or f"endpoint is required for profile: {cfg.get('profile')}"

        has_saved = bool(cfg.get("protected_api_key")) and key_error is None
        has_session = bool(self._session_keys.get(kind))
        env_name = str(cfg.get("api_key_env") or "")
        env_val = self._env.get(env_name) if env_name else None
        has_env = isinstance(env_val, str) and bool(env_val.strip())

        profile = str(cfg.get("profile") or "")
        if kind in ("generation", "embedding"):
            has_auth = bool(resolved_key) or _is_local_http(endpoint)
            if isinstance(endpoint, str) and endpoint.strip():
                requires_api_key = not _is_local_http(endpoint)
            elif kind == "embedding":
                preset = EMBEDDING_PROVIDER_PROFILES.get(profile) or {}
                requires_api_key = bool(preset.get("requires_api_key", True))
            else:
                requires_api_key = True
        else:
            has_auth = bool(resolved_key)
            requires_api_key = True
        ready = bool(cfg.get("enabled") and endpoint_host and has_auth and config_error is None)

        if kind == "generation":
            default_model = _generation_default_model(profile)
            suggested_models = list(
                (_GENERATION_PROFILE_MODELS.get(profile) or (_DEFAULT_GENERATION_MODEL, ()))[1]
            )
        elif kind == "decision":
            preset = JEV_PROVIDER_PROFILES.get(profile) or {}
            default_model = str(preset.get("model") or DEFAULT_JEV_MODEL)
            suggested_models = list(_DECISION_PROFILE_MODELS.get(profile, (default_model,)))
        else:
            preset = EMBEDDING_PROVIDER_PROFILES.get(profile) or {}
            default_model = str(preset.get("model") or "text-embedding-3-small")
            suggested_models = list(
                (_EMBEDDING_PROFILE_MODELS.get(profile) or (default_model, ()))[1]
            )

        status_payload: dict[str, Any] = {
            "enabled": bool(cfg.get("enabled")),
            "profile": cfg.get("profile"),
            "endpoint": endpoint,
            "endpoint_host": endpoint_host,
            "model": cfg.get("model"),
            "api_key_env": env_name,
            "timeout_seconds": float(cfg.get("timeout_seconds", 60.0 if kind == "generation" else 30.0)),
            "extra_headers": dict(cfg.get("extra_headers") or {}),
            "has_saved_key": has_saved,
            "has_session_key": has_session,
            "has_env_key": has_env,
            "key_source": key_source,
            "key_persistence": self.persistence_mode,
            "ready": ready,
            "requires_api_key": requires_api_key,
            "issues": [config_error] if config_error else [],
            "default_model": default_model,
            "suggested_models": suggested_models,
            "error": config_error,
        }
        if kind in ("generation", "decision"):
            status_payload["session_id"] = cfg.get("session_id")
        if kind == "generation":
            status_payload["json_mode"] = bool(cfg.get("json_mode", True))
        for key, (default_val, minimum, maximum) in _budget_bounds(kind).items():
            status_payload[key] = _bounded_int_or_default(cfg.get(key), default_val, minimum, maximum)
        return status_payload

    def public_status(self) -> dict[str, Any]:
        """Return non-secret status for UI rendering and consent previews."""
        with self._lock:
            self._ensure_loaded()
            gen_status = self._section_status("generation", self._generation)
            dec_status = self._section_status("decision", self._decision)
            emb_status = self._section_status("embedding", self._embedding)
            available: list[str] = []
            if dec_status["ready"]:
                available.append("jev")
            if gen_status["ready"]:
                available.extend(("objective_roast", "topics"))
            if emb_status["ready"]:
                available.append("embedding")
            return {
                "persistence_mode": self.persistence_mode,
                "generation": gen_status,
                "decision": dec_status,
                "embedding": emb_status,
                "available_ai_stages": available,
                "presets": {
                    "generation": _generation_presets(),
                    "decision": _decision_presets(),
                    "embedding": _embedding_presets(),
                },
            }

    def build_providers(self) -> tuple[DecisionProvider | None, GenerationProvider | None]:
        """Instantiate enabled and ready DecisionProvider and GenerationProvider."""
        with self._lock:
            self._ensure_loaded()
            decision_provider: DecisionProvider | None = None
            generation_provider: GenerationProvider | None = None

            dec_status = self._section_status("decision", self._decision)
            if dec_status["ready"]:
                dec_key, _src, _err = self._resolve_key("decision", self._decision)
                decision_budget = DecisionBudget(
                    max_calls=_bounded_int_or_default(
                        self._decision.get("max_calls"),
                        *_DECISION_BUDGET_BOUNDS["max_calls"],
                    ),
                )
                decision_provider = create_jev_provider(
                    self._decision["profile"],
                    endpoint=self._decision["endpoint"],
                    model=self._decision["model"],
                    api_key=dec_key,
                    api_key_env=self._decision["api_key_env"],
                    timeout=self._decision["timeout_seconds"],
                    enabled=True,
                    extra_headers=self._decision.get("extra_headers") or None,
                    session_id=self._effective_session_id(self._decision),
                    max_retries=2,
                    budget=decision_budget,
                )

            gen_status = self._section_status("generation", self._generation)
            if gen_status["ready"]:
                gen_key, _src, _err = self._resolve_key("generation", self._generation)
                generation_budget = GenerationBudget(
                    max_calls=_bounded_int_or_default(
                        self._generation.get("max_calls"),
                        *_GENERATION_BUDGET_BOUNDS["max_calls"],
                    ),
                    max_input_tokens=_bounded_int_or_default(
                        self._generation.get("max_input_tokens"),
                        *_GENERATION_BUDGET_BOUNDS["max_input_tokens"],
                    ),
                    max_output_tokens=_bounded_int_or_default(
                        self._generation.get("max_output_tokens"),
                        *_GENERATION_BUDGET_BOUNDS["max_output_tokens"],
                    ),
                )
                generation_provider = create_generation_provider(
                    self._generation["profile"],
                    endpoint=self._generation["endpoint"],
                    model=self._generation["model"],
                    api_key=gen_key,
                    api_key_env=self._generation["api_key_env"],
                    timeout=self._generation["timeout_seconds"],
                    enabled=True,
                    json_mode=bool(self._generation.get("json_mode", True)),
                    extra_headers=self._generation.get("extra_headers") or None,
                    session_id=self._effective_session_id(self._generation),
                    max_retries=2,
                    budget=generation_budget,
                )
            return decision_provider, generation_provider

    def build_embedding_provider(self) -> OpenAICompatibleEmbeddingProvider | None:
        """Instantiate an enabled and ready OpenAICompatibleEmbeddingProvider."""
        with self._lock:
            self._ensure_loaded()
            emb_status = self._section_status("embedding", self._embedding)
            if not emb_status["ready"]:
                return None
            emb_key, _src, _err = self._resolve_key("embedding", self._embedding)
            return create_embedding_provider(
                self._embedding["profile"],
                endpoint=self._embedding["endpoint"],
                model=self._embedding["model"],
                api_key=emb_key,
                api_key_env=self._embedding["api_key_env"],
                timeout=self._embedding["timeout_seconds"],
                enabled=True,
                extra_headers=self._embedding.get("extra_headers") or None,
                max_retries=2,
            )
