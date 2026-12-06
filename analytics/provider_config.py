"""Desktop provider configuration store with Windows DPAPI credential protection.

Stores endpoint, profile, model and timeout preferences in ``providers.json``
under the private ChatLens analysis workspace. On Windows, API keys are
encrypted using current-user DPAPI (``CryptProtectData``). On non-Windows hosts
without a custom secret protector, GUI-supplied keys remain in process memory
only and are never written in plaintext to disk; environment variables remain
supported everywhere.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import threading
from collections.abc import Callable, Mapping
from ctypes import wintypes
from pathlib import Path
from typing import Any

from analytics.privacy import ensure_private_directory, ensure_private_file
from analytics.providers.decision import (
    DEFAULT_API_KEY_ENV as DEFAULT_JEV_API_KEY_ENV,
    DEFAULT_MODEL as DEFAULT_JEV_MODEL,
    JEV_PROVIDER_PROFILES,
    DecisionConfigurationError,
    DecisionProvider,
    create_jev_provider,
)
from analytics.providers.generation import (
    DEFAULT_API_KEY_ENV as DEFAULT_GENERATION_API_KEY_ENV,
    GENERATION_PROVIDER_PROFILES,
    GenerationConfigurationError,
    GenerationProvider,
    create_generation_provider,
)

_PROVIDERS_FILE = "providers.json"
_DPAPI_ENTROPY = b"ChatLens provider credential v1"
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DEFAULT_GENERATION_MODEL = "gpt-4o-mini"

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
        "protected_api_key": None,
    }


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
            "default_model": _DEFAULT_GENERATION_MODEL,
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
            "api_key_env": preset["api_key_env"],
            "requires_endpoint": preset["endpoint"] is None,
        }
        for key, preset in JEV_PROVIDER_PROFILES.items()
    ]


def _is_local_http(endpoint: str | None) -> bool:
    if not isinstance(endpoint, str) or not endpoint.strip():
        return False
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(endpoint.strip())
    except ValueError:
        return False
    return parsed.scheme.lower() == "http" and (parsed.hostname or "").lower() in _LOCAL_HOSTS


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
        self._generation = _default_generation_config()
        self._decision = _default_decision_config()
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

    def _sanitize_loaded_section(self, kind: str, data: Mapping[str, Any]) -> dict[str, Any]:
        defaults = _default_generation_config() if kind == "generation" else _default_decision_config()
        profiles = GENERATION_PROVIDER_PROFILES if kind == "generation" else JEV_PROVIDER_PROFILES
        profile = str(data.get("profile") or defaults["profile"]).strip().lower().replace("_", "-")
        if profile not in profiles:
            profile = defaults["profile"]
        preset = profiles[profile]
        endpoint = data.get("endpoint")
        if endpoint is not None and (not isinstance(endpoint, str) or not endpoint.strip()):
            endpoint = preset["endpoint"]
        model = str(data.get("model") or "").strip() or (
            preset.get("model") or _DEFAULT_GENERATION_MODEL
        )
        api_key_env = str(data.get("api_key_env") or "").strip()
        if not _ENV_NAME_RE.match(api_key_env):
            api_key_env = preset["api_key_env"]
        timeout = data.get("timeout_seconds", defaults["timeout_seconds"])
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 5.0 <= float(timeout) <= 180.0:
            timeout = defaults["timeout_seconds"]
        protected = data.get("protected_api_key")
        if not isinstance(protected, str) or not protected.strip():
            protected = None
        return {
            "enabled": bool(data.get("enabled") is True),
            "profile": profile,
            "endpoint": endpoint.strip() if isinstance(endpoint, str) else preset["endpoint"],
            "model": model,
            "api_key_env": api_key_env,
            "timeout_seconds": float(timeout),
            "protected_api_key": protected,
        }

    def _write_locked(self) -> None:
        ensure_private_directory(self._workspace, exist_ok=True)
        path = self._path()
        temporary = path.with_name(path.name + ".tmp")
        payload = {
            "version": 1,
            "generation": dict(self._generation),
            "decision": dict(self._decision),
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

    def _validate_section(self, kind: str, cfg: Mapping[str, Any], api_key: str | None) -> str:
        profile = cfg["profile"]
        endpoint = cfg.get("endpoint")
        model = cfg["model"]
        api_key_env = cfg["api_key_env"]
        timeout = cfg["timeout_seconds"]
        enabled = bool(cfg.get("enabled"))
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
                    max_retries=2,
                )
                return provider.endpoint_host
            provider = create_jev_provider(
                profile,
                model=model,
                endpoint=endpoint,
                api_key=api_key,
                api_key_env=api_key_env,
                timeout=timeout,
                enabled=enabled,
                max_retries=2,
            )
            return provider.endpoint_host
        except (GenerationConfigurationError, DecisionConfigurationError) as error:
            raise ProviderSettingsError(str(error)) from error

    def _merge_section(
        self,
        kind: str,
        current: Mapping[str, Any],
        patch: Mapping[str, Any],
    ) -> tuple[dict[str, Any], str | None, bool]:
        allowed_keys = {
            "enabled",
            "profile",
            "endpoint",
            "model",
            "api_key_env",
            "timeout_seconds",
            "api_key",
            "clear_api_key",
        }
        unknown = set(patch) - allowed_keys
        if unknown:
            raise ProviderSettingsError(f"unknown {kind} provider fields")

        profiles = GENERATION_PROVIDER_PROFILES if kind == "generation" else JEV_PROVIDER_PROFILES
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

        if "model" in patch:
            raw_model = patch["model"]
            if not isinstance(raw_model, str) or not raw_model.strip():
                raise ProviderSettingsError("model must be a non-empty string")
            model = raw_model.strip()
        elif profile != old_profile and kind == "decision" and current.get("model") == old_preset.get("model"):
            model = new_preset["model"]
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
        if clear_key:
            protected = None
        elif new_api_key is not None:
            if self._protector is not None:
                encrypted = self._protector(new_api_key.encode("utf-8"), False)
                protected = base64.b64encode(encrypted).decode("ascii")
            else:
                protected = None

        next_cfg = {
            "enabled": enabled,
            "profile": profile,
            "endpoint": endpoint,
            "model": model,
            "api_key_env": api_key_env,
            "timeout_seconds": float(timeout),
            "protected_api_key": protected,
        }

        validation_key = new_api_key
        if validation_key is None and not clear_key:
            validation_key, _src, _err = self._resolve_key(kind, next_cfg)
        if enabled or next_cfg["endpoint"] is not None:
            self._validate_section(kind, next_cfg, validation_key)

        return next_cfg, new_api_key, clear_key

    def update(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and update generation and/or decision provider configuration."""
        if not isinstance(payload, Mapping):
            raise ProviderSettingsError("payload must be a mapping")
        unknown = set(payload) - {"generation", "decision"}
        if unknown:
            raise ProviderSettingsError("unknown provider settings sections")
        with self._lock:
            self._ensure_loaded()
            next_gen = dict(self._generation)
            next_dec = dict(self._decision)
            gen_key_update: tuple[str | None, bool] = (None, False)
            dec_key_update: tuple[str | None, bool] = (None, False)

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

            self._generation = next_gen
            self._decision = next_dec

            for kind, (new_key, clear_key) in (
                ("generation", gen_key_update),
                ("decision", dec_key_update),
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

        if kind == "generation":
            has_auth = bool(resolved_key) or _is_local_http(endpoint)
        else:
            has_auth = bool(resolved_key)
        ready = bool(cfg.get("enabled") and endpoint_host and has_auth and config_error is None)

        return {
            "enabled": bool(cfg.get("enabled")),
            "profile": cfg.get("profile"),
            "endpoint": endpoint,
            "endpoint_host": endpoint_host,
            "model": cfg.get("model"),
            "api_key_env": env_name,
            "timeout_seconds": float(cfg.get("timeout_seconds", 60.0)),
            "has_saved_key": has_saved,
            "has_session_key": has_session,
            "has_env_key": has_env,
            "key_source": key_source,
            "ready": ready,
            "error": config_error,
        }

    def public_status(self) -> dict[str, Any]:
        """Return non-secret status for UI rendering and consent previews."""
        with self._lock:
            self._ensure_loaded()
            gen_status = self._section_status("generation", self._generation)
            dec_status = self._section_status("decision", self._decision)
            available: list[str] = []
            if dec_status["ready"]:
                available.append("jev")
            if gen_status["ready"]:
                available.extend(("objective_roast", "topics"))
            return {
                "persistence_mode": self.persistence_mode,
                "generation": gen_status,
                "decision": dec_status,
                "available_ai_stages": available,
                "presets": {
                    "generation": _generation_presets(),
                    "decision": _decision_presets(),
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
                decision_provider = create_jev_provider(
                    self._decision["profile"],
                    endpoint=self._decision["endpoint"],
                    model=self._decision["model"],
                    api_key=dec_key,
                    api_key_env=self._decision["api_key_env"],
                    timeout=self._decision["timeout_seconds"],
                    enabled=True,
                    max_retries=2,
                )

            gen_status = self._section_status("generation", self._generation)
            if gen_status["ready"]:
                gen_key, _src, _err = self._resolve_key("generation", self._generation)
                generation_provider = create_generation_provider(
                    self._generation["profile"],
                    endpoint=self._generation["endpoint"],
                    model=self._generation["model"],
                    api_key=gen_key,
                    api_key_env=self._generation["api_key_env"],
                    timeout=self._generation["timeout_seconds"],
                    enabled=True,
                    max_retries=2,
                )

            return decision_provider, generation_provider
