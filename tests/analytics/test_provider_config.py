"""Synthetic tests for ChatLens desktop provider config and secret protection."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from analytics.provider_config import (
    ProviderSettingsError,
    ProviderSettingsStore,
    _models_urls,
    _normalize_decision_endpoint,
    _normalize_embedding_endpoint,
)


def _fake_protector(raw: bytes, decrypt: bool = False) -> bytes:
    # Synthetic invertible marker used to verify non-plaintext persistence.
    prefix = b"DPAPI-MOCK:"
    if decrypt:
        if not raw.startswith(prefix):
            raise ValueError("bad blob")
        return raw[len(prefix) :]
    return prefix + raw


class ProviderSettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = self.root / "workspace"

    def test_non_windows_never_writes_plaintext_api_key_to_disk(self):
        if os.name == "nt":
            self.skipTest("tests non-Windows session-only credential behavior")
        secret = "sk-synthetic-session-only-secret-12345"
        store = ProviderSettingsStore(self.workspace, env={})
        status = store.update({
            "generation": {
                "enabled": True,
                "profile": "opencode-zen",
                "model": "qwen3-coder",
                "api_key": secret,
            },
            "decision": {
                "enabled": True,
                "profile": "typesafe",
                "api_key": "jev-secret-key-xyz",
            },
        })
        self.assertEqual(status["persistence_mode"], "session_only")
        self.assertTrue(status["generation"]["ready"])
        self.assertTrue(status["generation"]["has_session_key"])
        self.assertFalse(status["generation"]["has_saved_key"])
        self.assertEqual(status["generation"]["key_source"], "session")
        self.assertTrue(status["decision"]["ready"])
        self.assertEqual(status["available_ai_stages"], ["jev", "objective_roast", "topics"])
        self.assertNotIn(secret, json.dumps(status))
        self.assertNotIn("jev-secret-key-xyz", json.dumps(status))

        raw_disk = (self.workspace / "providers.json").read_text(encoding="utf-8")
        self.assertNotIn(secret, raw_disk)
        self.assertNotIn("jev-secret-key-xyz", raw_disk)
        mode = stat.S_IMODE((self.workspace / "providers.json").stat().st_mode)
        self.assertEqual(mode, 0o600)

        dec_provider, gen_provider = store.build_providers()
        self.assertIsNotNone(dec_provider)
        self.assertIsNotNone(gen_provider)
        self.assertTrue(dec_provider.enabled)
        self.assertTrue(gen_provider.enabled)

    def test_protected_dpapi_roundtrip_persists_across_reopen(self):
        secret = "sk-dpapi-protected-secret-999"
        store = ProviderSettingsStore(
            self.workspace,
            secret_protector=_fake_protector,
            env={},
        )
        status = store.update({
            "generation": {
                "enabled": True,
                "profile": "openai-compatible",
                "endpoint": "https://api.example.invalid/v1/chat/completions",
                "model": "gpt-4o-mini",
                "api_key": secret,
            },
        })
        self.assertEqual(status["persistence_mode"], "dpapi")
        self.assertTrue(status["generation"]["has_saved_key"])
        self.assertEqual(status["generation"]["key_source"], "saved")

        disk_text = (self.workspace / "providers.json").read_text(encoding="utf-8")
        self.assertNotIn(secret, disk_text)

        reopened = ProviderSettingsStore(
            self.workspace,
            secret_protector=_fake_protector,
            env={},
        )
        reopened_status = reopened.public_status()
        self.assertTrue(reopened_status["generation"]["ready"])
        self.assertTrue(reopened_status["generation"]["has_saved_key"])
        _dec, gen = reopened.build_providers()
        self.assertIsNotNone(gen)
        self.assertEqual(gen._api_key_value(), secret)

        cleared = reopened.update({"generation": {"clear_api_key": True}})
        self.assertFalse(cleared["generation"]["has_saved_key"])
        self.assertFalse(cleared["generation"]["ready"])

    def test_environment_variable_and_local_http_readiness(self):
        store = ProviderSettingsStore(
            self.workspace,
            secret_protector=_fake_protector,
            env={"OPENCODE_API_KEY": "env-opencode-key"},
        )
        status = store.update({
            "decision": {
                "enabled": True,
                "profile": "opencode-zen",
            },
            "generation": {
                "enabled": True,
                "profile": "openai-compatible",
                "endpoint": "http://127.0.0.1:11434/v1/chat/completions",
                "model": "local-qwen",
            },
        })
        self.assertTrue(status["decision"]["has_env_key"])
        self.assertEqual(status["decision"]["key_source"], "env")
        self.assertTrue(status["decision"]["ready"])
        self.assertTrue(status["generation"]["ready"])
        dec, gen = store.build_providers()
        self.assertIsNotNone(dec)
        self.assertIsNotNone(gen)

    def test_rejects_insecure_remote_http_and_invalid_inputs(self):
        store = ProviderSettingsStore(self.workspace, env={})
        with self.assertRaises(ProviderSettingsError):
            store.update({
                "generation": {
                    "enabled": True,
                    "profile": "openai-compatible",
                    "endpoint": "http://remote.example.com/v1/chat/completions",
                    "model": "gpt-4o-mini",
                },
            })
        with self.assertRaises(ProviderSettingsError):
            store.update({"generation": {"api_key_env": "123BAD ENV"}})
        with self.assertRaises(ProviderSettingsError):
            store.update({"unknown": {}})

    def test_opencode_go_defaults_endpoint_normalization_and_session_header(self):
        store = ProviderSettingsStore(self.workspace, env={"OPENCODE_API_KEY": "oc-env-key"})
        initial = store.public_status()
        presets = {item["id"]: item for item in initial["presets"]["generation"]}
        self.assertEqual(presets["opencode-go"]["default_model"], "deepseek-v4.1-flash")
        self.assertIn("deepseek-v4.1-flash", presets["opencode-go"]["suggested_models"])
        self.assertIn("glm-5.3", presets["opencode-go"]["suggested_models"])
        self.assertIn("kimi-k3", presets["opencode-go"]["suggested_models"])

        # Switching profile without supplying model picks the new profile's default model,
        # and short base URLs normalize cleanly to /chat/completions.
        status = store.update({
            "generation": {
                "enabled": True,
                "profile": "opencode-go",
                "endpoint": "https://opencode.ai/inference/go",
            },
            "decision": {
                "enabled": True,
                "profile": "opencode-go",
            },
        })
        self.assertEqual(status["generation"]["model"], "deepseek-v4.1-flash")
        self.assertEqual(
            status["generation"]["endpoint"],
            "https://opencode.ai/inference/go/openai/v1/chat/completions",
        )
        self.assertEqual(
            status["decision"]["endpoint"],
            "https://opencode.ai/inference/go/systemone/v1/systemone",
        )
        self.assertIsNone(status["generation"]["session_id"])

        dec, gen = store.build_providers()
        self.assertIsNotNone(dec)
        self.assertIsNotNone(gen)
        gen_headers = {k.lower(): v for k, v in gen._extra_headers}
        dec_headers = {k.lower(): v for k, v in dec._extra_headers}
        self.assertTrue(gen_headers.get("x-opencode-session", "").startswith("ses_chatlens_"))
        self.assertTrue(dec_headers.get("x-opencode-session", "").startswith("ses_chatlens_"))

        # Custom endpoint & session override work and normalize /v1.
        updated = store.update({
            "generation": {
                "endpoint": "https://opencode.ai/zen/go/v1",
                "session_id": "ses_custom_123",
            },
        })
        self.assertEqual(
            updated["generation"]["endpoint"],
            "https://opencode.ai/zen/go/v1/chat/completions",
        )
        self.assertEqual(updated["generation"]["session_id"], "ses_custom_123")
        _dec2, gen2 = store.build_providers()
        self.assertEqual(dict(gen2._extra_headers).get("x-opencode-session"), "ses_custom_123")

        with self.assertRaises(ProviderSettingsError):
            store.update({"generation": {"session_id": "bad\nline"}})

    def test_fetch_models_and_test_provider_with_fallback_and_secret_safety(self):
        seen_requests: list[tuple[str, str, dict[str, str]]] = []
        fail_generation_404 = [False]

        class _Gateway(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                headers = {k.lower(): v for k, v in self.headers.items()}
                seen_requests.append(("GET", self.path, headers))
                if self.path == "/inference/go/openai/v1/models":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/inference/go/v1/models":
                    body = json.dumps({
                        "data": [{"id": "kimi-k2.5"}, {"id": "glm-5"}, {"id": "glm-5"}],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                headers = {k.lower(): v for k, v in self.headers.items()}
                seen_requests.append(("POST", self.path, headers))
                if self.path == "/inference/go/openai/v1/chat/completions":
                    if fail_generation_404[0]:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = json.dumps({
                        "id": "chatcmpl-probe",
                        "model": "glm-5",
                        "choices": [{
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"ok": true}'},
                        }],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                    }).encode("utf-8")
                elif self.path == "/zen/go/v1/systemone":
                    body = json.dumps({
                        "model": "jev-1.14",
                        "answers": {"equivalent_claims": {"type": "noul", "noul": 0.92}},
                        "usage": {"input_tokens": 8},
                    }).encode("utf-8")
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))

        base = f"http://127.0.0.1:{server.server_port}"
        draft_secret = "sk-unsaved-draft-secret-777"
        store = ProviderSettingsStore(self.workspace, env={})

        # Unsaved draft probes /models (falling back from /openai/v1/models to /v1/models)
        # without persisting the draft secret.
        models_res = store.fetch_models("generation", {
            "enabled": False,
            "profile": "opencode-go",
            "endpoint": f"{base}/inference/go",
            "model": "glm-5",
            "api_key": draft_secret,
        })
        self.assertEqual(models_res["models"], ["glm-5", "kimi-k2.5"])
        self.assertTrue(models_res["models_url"].endswith("/inference/go/v1/models"))
        self.assertFalse((self.workspace / "providers.json").exists())
        get_reqs = [item for item in seen_requests if item[0] == "GET"]
        self.assertEqual([item[1] for item in get_reqs], [
            "/inference/go/openai/v1/models",
            "/inference/go/v1/models",
        ])
        self.assertEqual(get_reqs[-1][2]["authorization"], f"Bearer {draft_secret}")
        self.assertTrue(get_reqs[-1][2]["x-opencode-session"].startswith("ses_chatlens_"))

        gen_probe = store.test_provider("generation", {
            "profile": "opencode-go",
            "endpoint": f"{base}/inference/go/openai/v1/chat/completions",
            "model": "glm-5",
            "api_key": draft_secret,
            "session_id": "ses_probe_9",
        })
        self.assertTrue(gen_probe["ok"])
        self.assertEqual(gen_probe["model_id"], "glm-5")
        self.assertTrue(gen_probe["used_session_header"])
        self.assertGreaterEqual(gen_probe["latency_ms"], 1)
        self.assertEqual(seen_requests[-1][2]["x-opencode-session"], "ses_probe_9")

        dec_probe = store.test_provider("decision", {
            "profile": "opencode-go",
            "endpoint": f"{base}/zen/go/v1/systemone",
            "model": "jev-1.14",
            "api_key": draft_secret,
        })
        self.assertTrue(dec_probe["ok"])
        self.assertEqual(dec_probe["model_id"], "jev-1.14")

        fail_generation_404[0] = True
        with self.assertRaises(ProviderSettingsError) as ctx:
            store.test_provider("generation", {
                "profile": "opencode-go",
                "endpoint": f"{base}/inference/go/openai/v1/chat/completions",
                "model": "bad-model",
                "api_key": draft_secret,
            })
        self.assertIn("404", str(ctx.exception))
        self.assertIn("inference/go/openai/v1/chat/completions", str(ctx.exception))
        self.assertIn("拉取模型", str(ctx.exception))
        self.assertNotIn(draft_secret, str(ctx.exception))

    def test_fetch_models_filtering_decision_fallback_and_auth_hints(self):
        self.assertEqual(
            _normalize_decision_endpoint("opencode-go", "https://opencode.ai/inference/go"),
            "https://opencode.ai/inference/go/systemone/v1/systemone",
        )
        self.assertEqual(
            _normalize_decision_endpoint("custom", "https://jev.example.com/v1"),
            "https://jev.example.com/v1/systemone",
        )
        self.assertEqual(
            _models_urls("https://opencode.ai/inference/go/systemone/v1/systemone"),
            (
                "https://opencode.ai/inference/go/systemone/v1/models",
                "https://opencode.ai/inference/go/openai/v1/models",
                "https://opencode.ai/inference/go/v1/models",
            ),
        )

        class _CatalogGateway(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/inference/go/systemone/v1/models":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path in ("/inference/go/openai/v1/models", "/generic/v1/models"):
                    items = (
                        [
                            {"id": "deepseek-v4.1-flash", "type": "chat", "api": {"chat-completions": {}}},
                            {"id": "glm-5.3", "type": "chat", "api": {"chat-completions": {}}},
                            {"id": "gpt-6-luna", "type": "chat", "api": {"responses": {}}},
                            {"id": "claude-haiku-5-5", "type": "chat", "api": {"messages": {}}},
                            {"id": "jev-1.14", "type": "decision", "api": {"systemone": {}}},
                            {"id": "text-embedding-3-small", "type": "embedding", "api": {"embeddings": {}}},
                            {"id": "video-gen-1", "type": "video"},
                        ]
                        if self.path.startswith("/inference/")
                        else [{"id": "custom-model-a"}, {"id": "custom-model-b"}]
                    )
                    body = json.dumps({"data": items}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/filtered/v1/models":
                    items = [
                        {"id": "gpt-6-luna", "api": {"responses": {}}},
                        {"id": "claude-haiku-5-5", "api": {"messages": {}}},
                    ]
                    body = json.dumps({"data": items}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/large/v1/models":
                    items = [
                        {
                            "id": f"model-{index:03d}",
                            "type": "chat",
                            "api": {"chat-completions": {}},
                        }
                        for index in range(250)
                    ]
                    items.append({
                        "id": "embedding-only",
                        "type": "embedding",
                        "api": {"embeddings": {}},
                    })
                    body = json.dumps({"data": items}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/protected/v1/models":
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _CatalogGateway)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))

        base = f"http://127.0.0.1:{server.server_port}"
        store = ProviderSettingsStore(self.workspace, env={})

        # Unauthenticated public /models works and keeps only chat-completions models for generation.
        gen_res = store.fetch_models("generation", {
            "profile": "opencode-go",
            "endpoint": f"{base}/inference/go/openai/v1/chat/completions",
            "model": "deepseek-v4.1-flash",
        })
        self.assertEqual(gen_res["models"], ["deepseek-v4.1-flash", "glm-5.3"])
        self.assertEqual(gen_res["total_catalog_count"], 7)
        self.assertEqual(gen_res["compatible_count"], 2)
        self.assertEqual(gen_res["filtered_out_count"], 5)
        self.assertFalse(gen_res["models_truncated"])

        # Decision falls back from /systemone/v1/models (404) -> /openai/v1/models and filters to systemone.
        dec_res = store.fetch_models("decision", {
            "profile": "opencode-go",
            "endpoint": f"{base}/inference/go",
            "model": "jev-1.14",
        })
        self.assertEqual(dec_res["models"], ["jev-1.14"])
        self.assertTrue(dec_res["models_url"].endswith("/inference/go/openai/v1/models"))
        self.assertEqual(dec_res["total_catalog_count"], 7)
        self.assertEqual(dec_res["compatible_count"], 1)
        self.assertEqual(dec_res["filtered_out_count"], 6)
        self.assertFalse(dec_res["models_truncated"])

        # Generic OpenAI-compatible catalog without api/type keeps every ID untouched.
        generic_res = store.fetch_models("generation", {
            "profile": "openai-compatible",
            "endpoint": f"{base}/generic/v1",
            "model": "custom-model-a",
        })
        self.assertEqual(generic_res["models"], ["custom-model-a", "custom-model-b"])
        self.assertEqual(generic_res["filtered_out_count"], 0)
        self.assertFalse(generic_res["filter_fallback"])

        # Unrecognized protocol fields fall back to the full catalog instead of an empty list.
        fallback_res = store.fetch_models("generation", {
            "profile": "openai-compatible",
            "endpoint": f"{base}/filtered/v1/chat/completions",
            "model": "gpt-6-luna",
        })
        self.assertEqual(fallback_res["models"], ["claude-haiku-5-5", "gpt-6-luna"])
        self.assertEqual(fallback_res["total_catalog_count"], 2)
        self.assertTrue(fallback_res["filter_fallback"])
        self.assertEqual(fallback_res["compatible_count"], 0)

        # Compatible models beyond the display cap stay compatible in the counts;
        # only the returned list is truncated.
        large_res = store.fetch_models("generation", {
            "profile": "openai-compatible",
            "endpoint": f"{base}/large/v1/chat/completions",
            "model": "model-000",
        })
        self.assertEqual(len(large_res["models"]), 200)
        self.assertEqual(large_res["models"][0], "model-000")
        self.assertEqual(large_res["models"][-1], "model-199")
        self.assertEqual(large_res["total_catalog_count"], 251)
        self.assertEqual(large_res["compatible_count"], 250)
        self.assertEqual(large_res["filtered_out_count"], 1)
        self.assertTrue(large_res["models_truncated"])

        # Auth-protected endpoints without a key return an explicit API key hint instead of failing silently.
        with self.assertRaises(ProviderSettingsError) as auth_err:
            store.fetch_models("generation", {
                "profile": "openai-compatible",
                "endpoint": f"{base}/protected/v1/chat/completions",
                "model": "custom-model-a",
            })
        self.assertIn("需要 API Key", str(auth_err.exception))

    def test_budget_defaults_backward_compat_validation_and_build_providers(self):
        # Legacy providers.json without any budget fields loads cleanly with defaults.
        self.workspace.mkdir(parents=True, exist_ok=True)
        legacy_payload = {
            "version": 1,
            "generation": {
                "enabled": True,
                "profile": "openai-compatible",
                "endpoint": "http://127.0.0.1:11434/v1/chat/completions",
                "model": "local-qwen",
                "api_key_env": "CHATLENS_GENERATION_API_KEY",
                "timeout_seconds": 45.0,
                "session_id": None,
                "protected_api_key": None,
            },
            "decision": {
                "enabled": True,
                "profile": "typesafe",
                "endpoint": "https://api.typesafe.ai/v1/systemone",
                "model": "jev-latest",
                "api_key_env": "TYPESAFE_API_KEY",
                "timeout_seconds": 30.0,
                "session_id": None,
                "protected_api_key": None,
            },
        }
        (self.workspace / "providers.json").write_text(json.dumps(legacy_payload), encoding="utf-8")

        store = ProviderSettingsStore(self.workspace, env={"TYPESAFE_API_KEY": "jev-env-key"})
        status = store.public_status()
        self.assertEqual(status["generation"]["max_calls"], 40)
        self.assertEqual(status["generation"]["max_input_tokens"], 240_000)
        self.assertEqual(status["generation"]["max_output_tokens"], 24_000)
        self.assertEqual(status["decision"]["max_calls"], 200)

        # Partial update omitting budget fields preserves defaults; explicit update persists them.
        store.update({"generation": {"model": "local-qwen-2"}})
        updated = store.update({
            "generation": {
                "max_calls": 12,
                "max_input_tokens": 50_000,
                "max_output_tokens": 2048,
            },
            "decision": {"max_calls": 75},
        })
        self.assertEqual(updated["generation"]["max_calls"], 12)
        self.assertEqual(updated["generation"]["max_input_tokens"], 50_000)
        self.assertEqual(updated["generation"]["max_output_tokens"], 2048)
        self.assertEqual(updated["decision"]["max_calls"], 75)

        dec, gen = store.build_providers()
        self.assertIsNotNone(dec)
        self.assertIsNotNone(gen)
        self.assertEqual(dec.budget.max_calls, 75)
        self.assertEqual(gen.budget.max_calls, 12)
        self.assertEqual(gen.budget.max_input_tokens, 50_000)
        self.assertEqual(gen.budget.max_output_tokens, 2048)

        # Out-of-bounds or boolean budget fields are rejected.
        for bad_patch in (
            {"generation": {"max_calls": 0}},
            {"generation": {"max_calls": True}},
            {"generation": {"max_input_tokens": 999}},
            {"generation": {"max_output_tokens": 200_001}},
            {"decision": {"max_calls": 2001}},
            {"decision": {"max_input_tokens": 5000}},
        ):
            with self.subTest(bad_patch=bad_patch), self.assertRaises(ProviderSettingsError):
                store.update(bad_patch)

    def test_json_mode_and_extra_headers_validation_and_forwarding(self):
        seen_headers: list[tuple[str, str, dict[str, str], dict | None]] = []

        class _HeaderGateway(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                headers = {k.lower(): v for k, v in self.headers.items()}
                seen_headers.append(("GET", self.path, headers, None))
                body = json.dumps({"data": [{"id": "local-model"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                headers = {k.lower(): v for k, v in self.headers.items()}
                seen_headers.append(("POST", self.path, headers, payload))
                body = json.dumps({
                    "id": "chatcmpl-hdr",
                    "model": "local-model",
                    "choices": [{
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"ok": true}'},
                    }],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderGateway)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))
        base = f"http://127.0.0.1:{server.server_port}"

        store = ProviderSettingsStore(self.workspace, env={})
        initial = store.public_status()
        self.assertTrue(initial["generation"]["json_mode"])
        self.assertEqual(initial["generation"]["extra_headers"], {})
        self.assertEqual(initial["decision"]["extra_headers"], {})

        status = store.update({
            "generation": {
                "enabled": True,
                "profile": "openai-compatible",
                "endpoint": f"{base}/v1/chat/completions",
                "model": "local-model",
                "json_mode": False,
                "extra_headers": {"X-Custom-Client": "chatlens-test"},
            },
            "decision": {
                "extra_headers": {"X-Dec-Header": "dec-1"},
            },
        })
        self.assertFalse(status["generation"]["json_mode"])
        self.assertEqual(status["generation"]["extra_headers"], {"X-Custom-Client": "chatlens-test"})
        self.assertEqual(status["decision"]["extra_headers"], {"X-Dec-Header": "dec-1"})

        _dec, gen = store.build_providers()
        self.assertIsNotNone(gen)
        self.assertFalse(gen._json_mode)
        self.assertIn(("X-Custom-Client", "chatlens-test"), gen._extra_headers)

        store.fetch_models("generation")
        self.assertEqual(seen_headers[-1][2].get("x-custom-client"), "chatlens-test")
        probe = store.test_provider("generation")
        self.assertTrue(probe["ok"])
        self.assertEqual(seen_headers[-1][2].get("x-custom-client"), "chatlens-test")
        self.assertNotIn("response_format", seen_headers[-1][3])

        for bad_headers in (
            "not-a-mapping",
            {f"X-H-{i}": "val" for i in range(9)},
            {"Bad Header!": "val"},
            {"Authorization": "Bearer override"},
            {"host": "evil.example"},
            {"Content-Length": "123"},
            {"content-type": "text/plain"},
            {"X-API-Key": "secret"},
            {"X-OpenCode-Session": "ses_override"},
            {"X-Dup": "a", "x-dup": "b"},
            {"X-Ctrl": "bad\nval"},
            {"X-Empty": "   "},
            {"X-Long": "a" * 257},
        ):
            with self.subTest(bad_headers=bad_headers), self.assertRaises(ProviderSettingsError):
                store.update({"generation": {"extra_headers": bad_headers}})
        with self.assertRaises(ProviderSettingsError):
            store.update({"generation": {"json_mode": "yes"}})

    def test_embedding_section_persistence_presets_probes_and_builder(self):
        self.assertEqual(
            _normalize_embedding_endpoint("openai-compatible", "https://api.example.com/v1"),
            "https://api.example.com/v1/embeddings",
        )
        self.assertEqual(
            _normalize_embedding_endpoint("ollama-local", "http://127.0.0.1:11434/v1/"),
            "http://127.0.0.1:11434/v1/embeddings",
        )

        seen_posts: list[tuple[str, dict[str, str], dict]] = []

        class _EmbGateway(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({
                        "data": [
                            {"id": "text-embedding-3-small", "type": "embedding", "api": {"embeddings": {}}},
                            {"id": "gpt-4o-mini", "type": "chat", "api": {"chat-completions": {}}},
                        ],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                headers = {k.lower(): v for k, v in self.headers.items()}
                seen_posts.append((self.path, headers, payload))
                if self.path == "/v1/embeddings":
                    body = json.dumps({
                        "data": [{"index": 0, "embedding": [3.0, 4.0]}],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbGateway)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))
        base = f"http://127.0.0.1:{server.server_port}"

        # Legacy providers.json without embedding loads with disabled defaults.
        self.workspace.mkdir(parents=True, exist_ok=True)
        (self.workspace / "providers.json").write_text(
            json.dumps({"version": 1, "generation": {"enabled": False}, "decision": {"enabled": False}}),
            encoding="utf-8",
        )
        store = ProviderSettingsStore(self.workspace, secret_protector=_fake_protector, env={})
        initial = store.public_status()
        self.assertFalse(initial["embedding"]["enabled"])
        self.assertEqual(initial["embedding"]["profile"], "openai-compatible")
        self.assertEqual(initial["embedding"]["endpoint"], "https://api.openai.com/v1/embeddings")
        self.assertEqual(initial["embedding"]["model"], "text-embedding-3-small")
        self.assertEqual(initial["embedding"]["extra_headers"], {})
        self.assertIsNone(store.build_embedding_provider())
        presets = {item["id"]: item for item in initial["presets"]["embedding"]}
        self.assertTrue(presets["openai-compatible"]["requires_api_key"])
        self.assertFalse(presets["ollama-local"]["requires_api_key"])
        self.assertEqual(presets["ollama-local"]["endpoint"], "http://127.0.0.1:11434/v1/embeddings")

        # Switching to ollama-local with local HTTP is ready without API key.
        updated = store.update({
            "embedding": {
                "enabled": True,
                "profile": "ollama-local",
                "endpoint": f"{base}/v1",
                "extra_headers": {"X-Emb": "v1"},
            },
        })
        self.assertTrue(updated["embedding"]["ready"])
        self.assertFalse(updated["embedding"]["requires_api_key"])
        self.assertEqual(updated["embedding"]["endpoint"], f"{base}/v1/embeddings")
        self.assertEqual(updated["embedding"]["model"], "nomic-embed-text")
        self.assertIn("embedding", updated["available_ai_stages"])

        models_res = store.fetch_models("embedding")
        self.assertEqual(models_res["models"], ["text-embedding-3-small"])
        probe = store.test_provider("embedding")
        self.assertTrue(probe["ok"])
        self.assertEqual(probe["kind"], "embedding")
        self.assertEqual(seen_posts[-1][0], "/v1/embeddings")
        self.assertEqual(seen_posts[-1][1].get("x-emb"), "v1")
        self.assertEqual(seen_posts[-1][2]["input"], ["ping"])

        # build_providers() stays a 2-tuple; build_embedding_provider() returns the configured provider.
        pair = store.build_providers()
        self.assertEqual(len(pair), 2)
        emb = store.build_embedding_provider()
        self.assertIsNotNone(emb)
        self.assertTrue(emb.enabled)
        self.assertEqual(emb.model_id, "nomic-embed-text")

        # Remote openai-compatible embedding persists encrypted key via DPAPI.
        secret = "sk-emb-secret-123"
        remote = store.update({
            "embedding": {
                "enabled": True,
                "profile": "openai-compatible",
                "endpoint": "https://api.openai.com/v1",
                "api_key": secret,
            },
        })
        self.assertTrue(remote["embedding"]["ready"])
        self.assertTrue(remote["embedding"]["has_saved_key"])
        self.assertNotIn(secret, (self.workspace / "providers.json").read_text(encoding="utf-8"))
        reopened = ProviderSettingsStore(self.workspace, secret_protector=_fake_protector, env={})
        self.assertTrue(reopened.public_status()["embedding"]["ready"])
        reopened_emb = reopened.build_embedding_provider()
        self.assertIsNotNone(reopened_emb)
        self.assertEqual(reopened_emb._api_key_value(), secret)


if __name__ == "__main__":
    unittest.main()
