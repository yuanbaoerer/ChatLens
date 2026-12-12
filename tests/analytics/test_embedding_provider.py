"""Synthetic tests for the local hashing embedding baseline."""
from __future__ import annotations

import json
import math
import os
import threading
import time
import unittest
import urllib.error
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from analytics.analyzer import AnalysisCancelled, Cancellation
from analytics.providers import (
    EMBEDDING_PROVIDER_PROFILES,
    EmbeddingConfigurationError,
    EmbeddingHTTPError,
    EmbeddingInputError,
    EmbeddingNetworkError,
    EmbeddingResponseError,
    HashingEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    cosine_similarity,
    create_embedding_provider,
)

class HashingEmbeddingProviderTests(unittest.TestCase):
    def test_vectors_are_deterministic_and_l2_normalized(self):
        provider = HashingEmbeddingProvider(dimensions=128, max_features=32)
        texts = ["周五晚上七点在三里屯集合吃饭", "完全无关的天气预报"]
        first = provider.embed(texts)
        second = provider.embed(texts)
        self.assertEqual(first.vectors, second.vectors)
        self.assertEqual(first.dimensions, 128)
        self.assertEqual(first.provider_id, "local-hashing")
        self.assertTrue(first.model_id.startswith("hashing-d128"))
        for vector in first.vectors:
            self.assertEqual(len(vector), 128)
            self.assertAlmostEqual(math.sqrt(sum(value * value for value in vector)), 1.0, places=12)

    def test_paraphrase_similarity_exceeds_unrelated(self):
        provider = HashingEmbeddingProvider()
        batch = provider.embed([
            "周五晚上七点在三里屯集合吃饭",
            "周五晚上七点在三里屯聚餐吃饭",
            "明天记得带伞和外套还有雨靴",
        ])
        paraphrase = cosine_similarity(batch.vectors[0], batch.vectors[1])
        unrelated = cosine_similarity(batch.vectors[0], batch.vectors[2])
        self.assertGreater(paraphrase, 0.3)
        self.assertGreater(paraphrase, unrelated + 0.2)

    def test_empty_text_is_zero_vector(self):
        batch = HashingEmbeddingProvider(dimensions=32).embed(["   ", ""])
        self.assertEqual(batch.vectors[0], (0.0,) * 32)
        self.assertEqual(cosine_similarity(batch.vectors[0], batch.vectors[1]), 0.0)

    def test_rejects_invalid_configuration(self):
        with self.assertRaises(EmbeddingConfigurationError):
            HashingEmbeddingProvider(dimensions=4)
        with self.assertRaises(EmbeddingConfigurationError):
            HashingEmbeddingProvider(ngram_min=4, ngram_max=2)
        with self.assertRaises(EmbeddingConfigurationError):
            HashingEmbeddingProvider(max_features=1)

    def test_rejects_invalid_input_and_oversized_text(self):
        provider = HashingEmbeddingProvider(max_text_chars=8)
        with self.assertRaises(TypeError):
            provider.embed("not a sequence")
        with self.assertRaises(EmbeddingInputError):
            provider.embed(["ok", 3])
        with self.assertRaises(EmbeddingInputError):
            provider.embed(["123456789"])

    def test_cancellation_is_cooperative(self):
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            HashingEmbeddingProvider().embed(["text"], cancellation)

    def test_batch_metadata_does_not_include_vectors(self):
        batch = HashingEmbeddingProvider(dimensions=16).embed(["synthetic text"])
        payload = batch.to_dict()
        self.assertEqual(payload["count"], 1)
        self.assertNotIn("vectors", payload)



class _EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            server = self.server
            body = json.loads(raw)
            server.requests.append({"headers": dict(self.headers), "body": body})
            if server.redirect_to:
                self.send_response(302)
                self.send_header("Location", server.redirect_to)
                self.end_headers()
                return
            if server.delay:
                time.sleep(server.delay)
            responder = server.responder
            if responder is not None:
                status, payload, extra = responder(body, len(server.requests))
            else:
                status, payload = server.response
                extra = {}
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, _format, *_args):
        pass


class OpenAICompatibleEmbeddingProviderTests(unittest.TestCase):
    def start_server(
        self,
        response=None,
        *,
        status: int = 200,
        delay: float = 0.0,
        redirect_to: str | None = None,
        responder=None,
    ):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbeddingHandler)
        server.daemon_threads = True
        server.requests = []
        server.response = (status, response)
        server.delay = delay
        server.redirect_to = redirect_to
        server.responder = responder
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

        self.addCleanup(stop)
        return server, f"http://127.0.0.1:{server.server_port}/v1/embeddings"

    def test_disabled_provider_refuses_without_network(self):
        server, endpoint = self.start_server({"data": [{"index": 0, "embedding": [1.0, 0.0]}]})
        provider = OpenAICompatibleEmbeddingProvider(endpoint, "nomic-embed-text", enabled=False)
        self.assertFalse(provider.enabled)
        with self.assertRaises(EmbeddingConfigurationError):
            provider.embed(["synthetic text"])
        self.assertEqual(server.requests, [])

    def test_rejects_remote_plaintext_http_and_invalid_config(self):
        for kwargs in (
            {"endpoint": "http://example.com/v1/embeddings", "model": "m"},
            {"endpoint": "ftp://example.com/v1/embeddings", "model": "m"},
            {"endpoint": "https://user:pass@example.com/v1/embeddings", "model": "m"},
            {"endpoint": "", "model": "m"},
            {"endpoint": "https://example.com/v1/embeddings", "model": ""},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "max_batch_size": 0},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "dimensions": 0},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "extra_headers": {"Authorization": "x"}},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "extra_headers": {"X-Api-Key": "x"}},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "extra_headers": {"X-Opencode-Session": "x"}},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "extra_headers": {"Bad Header": "x"}},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "extra_headers": {"X-Test": "a\nb"}},
            {"endpoint": "https://example.com/v1/embeddings", "model": "m", "extra_headers": {"X-Test": "x" * 257}},
            {
                "endpoint": "https://example.com/v1/embeddings",
                "model": "m",
                "extra_headers": {f"X-H-{i}": "v" for i in range(9)},
            },
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EmbeddingConfigurationError):
                    OpenAICompatibleEmbeddingProvider(**kwargs)

    def test_redirects_are_refused_without_forwarding_credentials(self):
        target, target_endpoint = self.start_server({"data": [{"index": 0, "embedding": [1.0, 0.0]}]})
        redirect, redirect_endpoint = self.start_server({}, redirect_to=target_endpoint)
        provider = OpenAICompatibleEmbeddingProvider(
            redirect_endpoint,
            "nomic-embed-text",
            enabled=True,
            api_key="synthetic-secret",
        )
        with self.assertRaises(EmbeddingHTTPError) as caught:
            provider.embed(["hello"])
        self.assertEqual(caught.exception.status_code, 302)
        self.assertEqual(target.requests, [])
        self.assertEqual(len(redirect.requests), 1)

    def test_local_ollama_works_without_api_key_and_normalizes_vectors(self):
        self.assertIn("ollama-local", EMBEDDING_PROVIDER_PROFILES)
        self.assertIn("openai-compatible", EMBEDDING_PROVIDER_PROFILES)
        server, endpoint = self.start_server({
            "data": [
                {"index": 1, "embedding": [0.0, 0.0, 0.0]},
                {"index": 0, "embedding": [3.0, 4.0, 0.0]},
            ],
        })
        provider = create_embedding_provider(
            "ollama-local",
            endpoint=endpoint,
            enabled=True,
        )
        self.assertEqual(provider.provider_id, "ollama-local")
        self.assertEqual(provider.model_id, "nomic-embed-text")
        self.assertEqual(provider.version, "1")
        self.assertEqual(provider.dimensions, 1536)
        batch = provider.embed(["first text", "second text"])
        self.assertEqual(batch.dimensions, 3)
        self.assertEqual(provider.dimensions, 3)
        self.assertEqual(len(batch.vectors), 2)
        self.assertAlmostEqual(batch.vectors[0][0], 0.6, places=9)
        self.assertAlmostEqual(batch.vectors[0][1], 0.8, places=9)
        self.assertEqual(batch.vectors[1], (0.0, 0.0, 0.0))
        self.assertNotIn("Authorization", server.requests[0]["headers"])

    def test_remote_https_requires_api_key_before_network(self):
        provider = create_embedding_provider("openai-compatible", enabled=True)
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(provider._opener, "open") as opener_mock:
                with self.assertRaises(EmbeddingConfigurationError):
                    provider.embed(["hello"])
                opener_mock.assert_not_called()

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return json.dumps({"data": [{"index": 0, "embedding": [1.0, 2.0]}]}).encode("utf-8")

        captured = []

        def fake_open(req, timeout=None):
            captured.append((req, timeout))
            return FakeResponse()

        with patch.dict(os.environ, {"OPENAI_API_KEY": "env-embed-key"}):
            with patch.object(provider._opener, "open", side_effect=fake_open):
                batch = provider.embed(["hello"])
        self.assertEqual(batch.dimensions, 2)
        self.assertEqual(captured[0][0].get_header("Authorization"), "Bearer env-embed-key")

    def test_redacts_text_and_with_redaction_terms_before_network(self):
        server, endpoint = self.start_server({
            "data": [{"index": 0, "embedding": [1.0, 0.0]}],
        })
        base = OpenAICompatibleEmbeddingProvider(
            endpoint,
            "nomic-embed-text",
            enabled=True,
            api_key="synthetic-secret",
        )
        scoped = base.with_redaction_terms(["Alice"])
        self.assertNotIn("synthetic-secret", repr(scoped))
        batch = scoped.embed([
            "Alice emailed a@example.com or 13800138000 about https://example.com/secret " + ("x" * 2500),
        ])
        self.assertEqual(batch.dimensions, 2)
        sent = server.requests[0]["body"]["input"][0]
        self.assertLessEqual(len(sent), 2000)
        self.assertNotIn("Alice", sent)
        self.assertNotIn("a@example.com", sent)
        self.assertNotIn("13800138000", sent)
        self.assertNotIn("https://example.com/secret", sent)
        self.assertIn("[成员]", sent)

        # Original provider remains untouched by with_redaction_terms
        base.embed(["Alice stays unmasked without terms"])
        self.assertIn("Alice", server.requests[1]["body"]["input"][0])

    def test_batches_inputs_and_handles_retries_and_extra_headers(self):
        calls = [0]

        def responder(body, _count):
            calls[0] += 1
            if calls[0] == 1:
                return 429, {"error": "rate_limit"}, {"Retry-After": "0.25"}
            items = body["input"]
            return (
                200,
                {
                    "data": [
                        {"index": idx, "embedding": [float(idx + 1), 0.0]}
                        for idx in reversed(range(len(items)))
                    ]
                },
                {},
            )

        server, endpoint = self.start_server(responder=responder)
        sleeps: list[float] = []
        provider = OpenAICompatibleEmbeddingProvider(
            endpoint,
            "nomic-embed-text",
            enabled=True,
            max_batch_size=2,
            max_retries=1,
            sleep=sleeps.append,
            extra_headers={"X-Client": "chatlens"},
        )
        batch = provider.embed(["a", "b", "c", "d", "e"])
        self.assertEqual(len(batch.vectors), 5)
        self.assertEqual([len(req["body"]["input"]) for req in server.requests], [2, 2, 2, 1])
        self.assertAlmostEqual(sum(sleeps), 0.25)
        headers = {k.lower(): v for k, v in server.requests[-1]["headers"].items()}
        self.assertEqual(headers["x-client"], "chatlens")

    def test_malformed_and_mismatched_responses_raise_response_error(self):
        bad_payloads = [
            b"not-json",
            {"data": []},
            {"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [1.0]}]},
            {"data": [{"index": 0, "embedding": []}]},
            {"data": [{"index": 0, "embedding": ["x"]}, {"index": 1, "embedding": [1.0]}]},
            {"data": [{"index": 0, "embedding": [1.0, 2.0]}, {"index": 1, "embedding": [1.0]}]},
            b'{"data": [{"index": 0, "embedding": [NaN]}, {"index": 1, "embedding": [1.0]}]}',
        ]
        server, endpoint = self.start_server({})
        provider = OpenAICompatibleEmbeddingProvider(endpoint, "nomic-embed-text", enabled=True)
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                server.response = (200, payload)
                with self.assertRaises(EmbeddingResponseError):
                    provider.embed(["one", "two"])

        # Cross-batch dimension mismatch
        batch_calls = [0]

        def mismatch_responder(_body, _count):
            batch_calls[0] += 1
            dim = 2 if batch_calls[0] == 1 else 3
            return 200, {"data": [{"index": 0, "embedding": [1.0] * dim}]}, {}

        server.responder = mismatch_responder
        batch_provider = OpenAICompatibleEmbeddingProvider(
            endpoint,
            "nomic-embed-text",
            enabled=True,
            max_batch_size=1,
        )
        with self.assertRaises(EmbeddingResponseError):
            batch_provider.embed(["one", "two"])

    def test_limits_errors_and_cancellation(self):
        server, endpoint = self.start_server({"error": "SECRET_BODY"}, status=500)
        provider = OpenAICompatibleEmbeddingProvider(endpoint, "nomic-embed-text", enabled=True)
        with self.assertRaises(EmbeddingHTTPError) as caught:
            provider.embed(["hello"])
        self.assertEqual(caught.exception.status_code, 500)
        self.assertNotIn("SECRET_BODY", str(caught.exception))

        # Oversized request rejected before network
        server.requests.clear()
        tiny_req = OpenAICompatibleEmbeddingProvider(endpoint, "m", enabled=True, max_request_bytes=10)
        with self.assertRaises(EmbeddingInputError):
            tiny_req.embed(["hello world"])
        self.assertEqual(server.requests, [])

        # Oversized response rejected
        server.response = (200, {"data": [{"index": 0, "embedding": [1.0] * 50}]})
        tiny_resp = OpenAICompatibleEmbeddingProvider(endpoint, "m", enabled=True, max_response_bytes=50)
        with self.assertRaises(EmbeddingResponseError):
            tiny_resp.embed(["hello"])

        # Timeout and network errors map to EmbeddingNetworkError
        slow_server, slow_endpoint = self.start_server(
            {"data": [{"index": 0, "embedding": [1.0]}]},
            delay=0.3,
        )
        timeout_provider = OpenAICompatibleEmbeddingProvider(slow_endpoint, "m", enabled=True, timeout=0.05)
        with self.assertRaises(EmbeddingNetworkError):
            timeout_provider.embed(["hello"])

        class BrokenOpener:
            def open(self, _req, timeout=None):
                raise urllib.error.URLError(ConnectionRefusedError("refused"))

        with patch.object(provider, "_opener", BrokenOpener()):
            with self.assertRaises(EmbeddingNetworkError):
                provider.embed(["hello"])

        class BrokenResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                raise IncompleteRead(b"partial", 20)

        with patch.object(provider._opener, "open", return_value=BrokenResponse()):
            with self.assertRaises(EmbeddingResponseError):
                provider.embed(["hello"])

        # Cooperative cancellation
        cancellation = Cancellation()
        cancellation.cancel()
        server.requests.clear()
        with self.assertRaises(AnalysisCancelled):
            provider.embed(["hello"], cancellation)
        self.assertEqual(server.requests, [])

if __name__ == "__main__":
    unittest.main()
