"""Synthetic tests for ChatLens desktop provider config and secret protection."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from analytics.provider_config import ProviderSettingsError, ProviderSettingsStore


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


if __name__ == "__main__":
    unittest.main()
